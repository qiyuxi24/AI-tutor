"""即时通讯核心 API 路由（`/api/v1/im/*`，`im-core` 18 个端点）。

接口清单：
  GET    /im/users/search                       - 搜索活跃非系统用户（含好友/申请/隐私状态，限流）
  GET    /im/settings                           - 读取个人陌生人隐私设置
  PATCH  /im/settings                           - 更新个人陌生人隐私设置
  GET    /im/friends                            - 列出好友与既有私聊会话 ID
  GET    /im/friend-requests                    - 列出待处理收/发好友申请与未处理计数
  POST   /im/friend-requests                    - 发起好友申请（双向自动成友 / 60s 冷却 / 限流）
  POST   /im/friend-requests/{request_id}/accept - 同意好友申请
  POST   /im/friend-requests/{request_id}/reject - 拒绝好友申请
  DELETE /im/friends/{friend_user_id}           - 双向删除好友（不删历史 DM）
  GET    /im/conversations                      - 列出会话（读期自动对齐 library_group）
  POST   /im/conversations/dm                   - 幂等创建/打开 1v1 私聊（陌生人隐私门禁）
  POST   /im/conversations/group                - 创建自建群（陌生人隐私原子拦截 / 限流）
  POST   /im/conversations/library/{library_id} - 幂等进入/开启知识库协作群
  GET    /im/conversations/{conv_id}            - 获取会话详情与实时成员列表
  PATCH  /im/conversations/{conv_id}            - 自建群群主改名
  POST   /im/conversations/{conv_id}/members    - 自建群拉人（陌生人隐私原子拦截）
  DELETE /im/conversations/{conv_id}/members/{member_user_id} - 主动退群（含确定性继承/解散）或群主踢人
  DELETE /im/conversations/{conv_id}            - 群主解散自建群
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core.auth import get_current_user
from app.core.error_codes import ErrorCode, log_error
from app.core.im.store import (
    ImError,
    ImPrivacyBlockedError,
    ImRateLimitedError,
    im_store,
)
from app.core.rate_limiter import (
    RateLimiter,
    im_friend_req_limiter,
    im_group_create_limiter,
    im_search_limiter,
)

router = APIRouter(prefix="/im", tags=["im"])


# ══════════════════════════════════════════════════════════════════
#  请求模型
# ══════════════════════════════════════════════════════════════════


class UpdateImSettingsRequest(BaseModel):
    allow_stranger_dm: Optional[bool] = None
    allow_stranger_group_invite: Optional[bool] = None


class CreateFriendRequestBody(BaseModel):
    target_user_id: Optional[int] = None
    target_username: Optional[str] = None
    note: Optional[str] = ""


class OpenDmRequest(BaseModel):
    target_user_id: Optional[int] = None
    target_username: Optional[str] = None


class CreateGroupRequest(BaseModel):
    name: str
    member_user_ids: list[int] = Field(default_factory=list)
    member_usernames: list[str] = Field(default_factory=list)


class RenameGroupRequest(BaseModel):
    name: str


class AddGroupMembersRequest(BaseModel):
    user_ids: list[int] = Field(default_factory=list)
    usernames: list[str] = Field(default_factory=list)


# ══════════════════════════════════════════════════════════════════
#  统一错误映射与限流辅助
# ══════════════════════════════════════════════════════════════════


def _check_rate_limit(limiter: RateLimiter, user_id: int) -> None:
    rate_key = f"u:{user_id}"
    if not limiter.is_allowed(rate_key):
        retry_after = max(1, limiter.get_retry_after(rate_key))
        msg = log_error(
            ErrorCode.IM_RATE_LIMITED,
            detail=f"rate limit exceeded (retry_after={retry_after}s)",
            context={"user_id": user_id},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=msg,
            headers={"Retry-After": str(retry_after)},
        )


def _handle_im_error(exc: ImError, *, user_id: int) -> JSONResponse:
    """将领域异常转换为带标准错误码的响应（隐私拦截保留结构化 `blocked_users`）。"""
    msg = log_error(exc.error_code, detail=exc.detail, context={"user_id": user_id})
    if isinstance(exc, ImPrivacyBlockedError):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": msg, "blocked_users": exc.blocked_users},
        )
    if isinstance(exc, ImRateLimitedError):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=msg,
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    raise HTTPException(status_code=exc.status_code, detail=msg) from exc


# ══════════════════════════════════════════════════════════════════
#  1-3. 用户搜索与隐私设置
# ══════════════════════════════════════════════════════════════════


@router.get("/users/search")
def search_im_users(
    q: str = Query(default=""),
    limit: int = Query(default=20, ge=1, le=20),
    user_id: int = Depends(get_current_user),
):
    """搜索活跃非系统用户（自动排除自己，附好友/申请/隐私状态）。"""
    _check_rate_limit(im_search_limiter, user_id)
    try:
        return im_store.search_users(user_id, q, limit=limit)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.get("/settings")
def get_im_settings(user_id: int = Depends(get_current_user)):
    """获取当前用户陌生人隐私设置。"""
    return im_store.get_settings(user_id)


@router.patch("/settings")
def patch_im_settings(
    req: UpdateImSettingsRequest,
    user_id: int = Depends(get_current_user),
):
    """更新当前用户陌生人隐私设置（未传字段保持原值）。"""
    return im_store.update_settings(
        user_id,
        allow_stranger_dm=req.allow_stranger_dm,
        allow_stranger_group_invite=req.allow_stranger_group_invite,
    )


# ══════════════════════════════════════════════════════════════════
#  4-9. 好友体系
# ══════════════════════════════════════════════════════════════════


@router.get("/friends")
def list_im_friends(user_id: int = Depends(get_current_user)):
    """列出好友列表（按 username ASC，附既有 DM 会话 ID）。"""
    return im_store.list_friends(user_id)


@router.get("/friend-requests")
def list_im_friend_requests(user_id: int = Depends(get_current_user)):
    """列出待处理的收到/发出好友申请及未处理数。"""
    return im_store.list_friend_requests(user_id)


@router.post("/friend-requests")
def create_im_friend_request(
    req: CreateFriendRequestBody,
    response: Response,
    user_id: int = Depends(get_current_user),
):
    """发起好友申请（双向申请自动成友返回 200，新建待处理返回 201，拒绝 60s 内冷却返回 429）。"""
    _check_rate_limit(im_friend_req_limiter, user_id)
    try:
        body, status_code = im_store.send_friend_request(
            user_id,
            target_user_id=req.target_user_id,
            target_username=req.target_username,
            note=req.note or "",
        )
        response.status_code = status_code
        return body
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.post("/friend-requests/{request_id}/accept")
def accept_im_friend_request(
    request_id: str,
    user_id: int = Depends(get_current_user),
):
    """同意好友申请并原子写入好友关系。"""
    try:
        return im_store.accept_friend_request(user_id, request_id)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.post("/friend-requests/{request_id}/reject")
def reject_im_friend_request(
    request_id: str,
    user_id: int = Depends(get_current_user),
):
    """拒绝好友申请。"""
    try:
        return im_store.reject_friend_request(user_id, request_id)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.delete("/friends/{friend_user_id}")
def delete_im_friend(
    friend_user_id: int,
    user_id: int = Depends(get_current_user),
):
    """双向删除好友（幂等，不删除历史 DM 会话）。"""
    return im_store.delete_friend(user_id, friend_user_id)


# ══════════════════════════════════════════════════════════════════
#  10-18. 三类会话（dm / group / library_group）
# ══════════════════════════════════════════════════════════════════


@router.get("/conversations")
def list_im_conversations(
    type: str = Query(default="all"),
    user_id: int = Depends(get_current_user),
):
    """列出会话列表（读期自动对齐 `library_group`，附 `current_user_id` / 未读总数 / 待处理好友数）。"""
    try:
        return im_store.list_conversations(user_id, conv_type=type)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


# 静态子路径必须在 `/conversations/{conv_id}` 之前注册
@router.post("/conversations/dm")
def open_im_dm(
    req: OpenDmRequest,
    response: Response,
    user_id: int = Depends(get_current_user),
):
    """幂等打开或创建 1v1 私聊会话（新建时强检陌生人私聊开关 E-IM-003）。"""
    try:
        conv, created = im_store.open_dm(
            user_id,
            target_user_id=req.target_user_id,
            target_username=req.target_username,
        )
        response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return {"conversation": conv}
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.post("/conversations/group", status_code=status.HTTP_201_CREATED)
def create_im_group(
    req: CreateGroupRequest,
    user_id: int = Depends(get_current_user),
):
    """创建自建群（陌生人拉群隐私整次原子拦截 E-IM-004 + 限流）。"""
    _check_rate_limit(im_group_create_limiter, user_id)
    try:
        return im_store.create_group(
            user_id,
            name=req.name,
            member_user_ids=req.member_user_ids,
            member_usernames=req.member_usernames,
        )
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.post("/conversations/library/{library_id}")
def open_im_library_group(
    library_id: str,
    user_id: int = Depends(get_current_user),
):
    """幂等获取/开启知识库唯一协作群（实时以 knowledge.db 判权，拒绝 public_viewer）。"""
    try:
        return im_store.open_library_group(user_id, library_id)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.get("/conversations/{conv_id}")
def get_im_conversation(
    conv_id: str,
    user_id: int = Depends(get_current_user),
):
    """获取单个会话详情与成员列表（`library_group` 实时查 knowledge.db）。"""
    try:
        return im_store.get_conversation_detail(user_id, conv_id)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.patch("/conversations/{conv_id}")
def rename_im_group(
    conv_id: str,
    req: RenameGroupRequest,
    user_id: int = Depends(get_current_user),
):
    """修改自建群名称（仅群主可操作）。"""
    try:
        return im_store.rename_group(user_id, conv_id, name=req.name)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.post("/conversations/{conv_id}/members")
def add_im_group_members(
    conv_id: str,
    req: AddGroupMembersRequest,
    user_id: int = Depends(get_current_user),
):
    """自建群拉人（仅未归档自建群活跃成员；非好友关闭陌生人拉群整次原子拒绝 E-IM-004）。"""
    try:
        return im_store.add_group_members(
            user_id,
            conv_id,
            user_ids=req.user_ids,
            usernames=req.usernames,
        )
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.delete("/conversations/{conv_id}/members/{member_user_id}")
def remove_im_group_member(
    conv_id: str,
    member_user_id: int,
    user_id: int = Depends(get_current_user),
):
    """主动退群（群主按 joined_at ASC, user_id ASC 确定性转让；最后一人解散清盘）或群主踢人。"""
    try:
        return im_store.remove_group_member(user_id, conv_id, member_user_id)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)


@router.delete("/conversations/{conv_id}")
def dissolve_im_group(
    conv_id: str,
    user_id: int = Depends(get_current_user),
):
    """群主解散自建群并清理数据库与磁盘附件目录。"""
    try:
        return im_store.dissolve_group(user_id, conv_id)
    except ImError as exc:
        return _handle_im_error(exc, user_id=user_id)
