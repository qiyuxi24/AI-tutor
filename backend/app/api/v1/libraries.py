"""
知识库实体 API 路由（`/api/v1/libraries*`）。

接口清单：
  GET    /libraries              - 列出我的与受邀协作的知识库（首次自动幂等归库迁移，支持筛选分页）
  POST   /libraries              - 创建新知识库（默认私密）
  GET    /libraries/{library_id} - 获取库详情与统计（所有者/成员/公开库只读）
  PATCH  /libraries/{library_id} - 部分更新库元信息（仅所有者）
  DELETE /libraries/{library_id} - 删除库并全介质清零（仅所有者，禁止删最后一个库）
  POST   /libraries/{library_id}/publish   - 发布到知识库广场（仅所有者）
  POST   /libraries/{library_id}/unpublish - 从广场撤回为私有（仅所有者）
  POST   /libraries/{library_id}/fork      - 一键 Fork 深拷贝为自己的私有库（零嵌入成本）
  POST   /libraries/invites/{code}/accept  - 领取 128-bit 邀请码加入知识库（必须注册在 /{library_id} 之前）
  GET    /libraries/{library_id}/members   - 列出库成员（仅 owner/editor/viewer）
  POST   /libraries/{library_id}/members   - 按用户名邀请或更新成员（仅 owner）
  PATCH  /libraries/{library_id}/members/{member_user_id} - 修改成员角色（降级清锁）
  DELETE /libraries/{library_id}/members/{member_user_id} - 移除成员或成员主动退出（清锁）
  GET    /libraries/{library_id}/invites   - 列出未撤销邀请码（仅 owner）
  POST   /libraries/{library_id}/invites   - 生成 128-bit 邀请码（仅 owner）
  DELETE /libraries/{library_id}/invites/{code} - 撤销邀请码（仅 owner）
  GET    /libraries/{library_id}/lineage   - 查询 Fork 血缘链、公开子 Fork 与贡献者统计
"""
import asyncio
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, model_validator

from app.core.auth import get_current_user
from app.core.error_codes import ErrorCode, log_error
from app.core.event_bus import GRAPH_UPDATED, notify
from app.core.library_access import resolve_library_access
from app.core.library_collab import (
    InvalidCollabOperationError,
    InviteInvalidError,
    MemberNotFoundError,
    UserNotFoundError,
    accept_invite,
    add_or_update_member,
    create_invite,
    get_library_lineage,
    list_invites,
    list_members,
    remove_member,
    revoke_invite,
    update_member_role,
)
from app.core.library_fork import fork_library
from app.core.library_migration import ensure_user_libraries
from app.core.library_store import (
    DeleteLastLibraryError,
    library_store,
    normalize_library_subjects,
)
from app.core.rate_limiter import (
    fork_rate_limiter,
    invite_accept_rate_limiter,
    member_invite_rate_limiter,
)

router = APIRouter(prefix="/libraries", tags=["libraries"])


class CreateLibraryRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="知识库名称")
    subject: str = Field(default="", max_length=100, description="学科分类标签")
    subjects: Optional[list[str]] = Field(
        default=None, max_length=50, description="多学科分类标签列表（最多 5 个）"
    )
    description: str = Field(default="", max_length=1000, description="库简介")


class UpdateLibraryRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    subject: Optional[str] = Field(default=None, max_length=100)
    subjects: Optional[list[str]] = Field(default=None, max_length=50)
    description: Optional[str] = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _require_at_least_one_field(self):
        if (
            self.name is None
            and self.subject is None
            and self.subjects is None
            and self.description is None
        ):
            raise ValueError("至少提供一个可更新字段（name / subject / subjects / description）")
        return self


class PublishLibraryRequest(BaseModel):
    description: Optional[str] = Field(default=None, max_length=1000)
    subject: Optional[str] = Field(default=None, max_length=100)
    subjects: Optional[list[str]] = Field(default=None, max_length=50)


class ForkLibraryRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=100)
    description: Optional[str] = Field(default=None, max_length=1000)
    subjects: Optional[list[str]] = Field(default=None, max_length=50)


class AddMemberRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=100)
    role: Literal["viewer", "editor"] = Field(default="viewer")


class UpdateMemberRoleRequest(BaseModel):
    role: Literal["viewer", "editor"]


class CreateInviteRequest(BaseModel):
    role: Literal["viewer", "editor"] = Field(default="viewer")
    max_uses: int = Field(default=1, ge=0, le=1000)
    expires_hours: int = Field(default=168, ge=1, le=720)


@router.get("")
def list_libraries(
    scope: Literal["all", "owned", "shared"] = Query(default="all"),
    subject: str = Query(default="", max_length=100),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user_id: int = Depends(get_current_user),
):
    """列出当前用户拥有与受邀协作的知识库（首次调用自动触发幂等存量归库）。"""
    ensure_user_libraries(user_id, store=library_store)
    return library_store.list_libraries(
        user_id,
        scope=scope,
        subject=subject,
        page=page,
        page_size=page_size,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def create_library(
    req: CreateLibraryRequest,
    user_id: int = Depends(get_current_user),
):
    """创建新的私密知识库（同一用户允许存在多个同 subject 的库）。"""
    ensure_user_libraries(user_id, store=library_store)
    try:
        return library_store.create_library(
            user_id=user_id,
            name=req.name,
            subject=req.subject,
            subjects=req.subjects,
            description=req.description,
        )
    except ValueError as e:
        detail = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from e


# 必须在 `/{library_id}` 通配路由之前注册，避免路径冲突
@router.post("/invites/{code}/accept")
def accept_library_invite(
    code: str,
    user_id: int = Depends(get_current_user),
):
    """输入 128-bit 邀请码加入知识库（BEGIN IMMEDIATE 原子防超发 + 限流）。"""
    rate_key = f"u:{user_id}"
    if not invite_accept_rate_limiter.is_allowed(rate_key):
        retry_after = max(1, invite_accept_rate_limiter.get_retry_after(rate_key))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"邀请码尝试过于频繁，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        return accept_invite(code, actor_id=user_id, store=library_store)
    except InviteInvalidError as e:
        msg = log_error(ErrorCode.LIB_INVITE_INVALID, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg) from e


@router.get("/{library_id}")
def get_library(
    library_id: str,
    user_id: int = Depends(get_current_user),
):
    """获取单个知识库详情与实时统计计数。"""
    resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="read",
        required=True,
        store=library_store,
    )
    detail = library_store.get_library(library_id, actor_id=user_id)
    if detail is None:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
    return detail


@router.patch("/{library_id}")
def update_library(
    library_id: str,
    req: UpdateLibraryRequest,
    user_id: int = Depends(get_current_user),
):
    """部分更新知识库元信息（仅所有者）。"""
    resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    try:
        updated = library_store.update_library(
            library_id,
            name=req.name,
            subject=req.subject,
            subjects=req.subjects,
            description=req.description,
            actor_id=user_id,
        )
    except ValueError as e:
        detail = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from e
    if updated is None:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
    return updated


@router.delete("/{library_id}")
def delete_library(
    library_id: str,
    user_id: int = Depends(get_current_user),
):
    """删除知识库及全部关联图谱/资料/题库数据（仅所有者，禁止删最后一个库）。"""
    ctx = resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    try:
        return library_store.delete_library(library_id, owner_id=ctx.owner_id)
    except DeleteLastLibraryError as e:
        detail = log_error(
            ErrorCode.LIB_DELETE_LAST_DENIED,
            detail=str(e),
            context={"library_id": library_id, "user_id": user_id},
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from e
    except KeyError as e:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from e


@router.post("/{library_id}/publish")
def publish_library(
    library_id: str,
    req: Optional[PublishLibraryRequest] = Body(default=None),
    user_id: int = Depends(get_current_user),
):
    """将自有知识库发布到公开广场（仅所有者；重复发布保留原 published_at）。"""
    resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    try:
        updated = library_store.publish_library(
            library_id,
            user_id,
            description=req.description if req else None,
            subject=req.subject if req else None,
            subjects=req.subjects if req else None,
        )
    except ValueError as e:
        detail = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from e
    if updated is None:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
    return updated


@router.post("/{library_id}/unpublish")
def unpublish_library(
    library_id: str,
    user_id: int = Depends(get_current_user),
):
    """从广场撤回为私有（仅所有者；保留 fork_count，不影响他人已 Fork 副本）。"""
    resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    updated = library_store.unpublish_library(library_id, user_id)
    if updated is None:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
    return updated


@router.post("/{library_id}/fork", status_code=status.HTTP_201_CREATED)
async def fork_library_endpoint(
    library_id: str,
    req: Optional[ForkLibraryRequest] = Body(default=None),
    idempotency_key: Optional[str] = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
    user_id: int = Depends(get_current_user),
):
    """一键 Fork 知识库为自己的全新私有库（11 处全量重映射、零嵌入成本、掌握度归零）。"""
    resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="read",
        required=True,
        store=library_store,
    )

    validated_subjects: Optional[list[str]] = None
    if req is not None and req.subjects is not None:
        try:
            validated_subjects = normalize_library_subjects(subjects=req.subjects)
        except ValueError as e:
            detail = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=detail
            ) from e

    rate_key = f"u:{user_id}"
    if not fork_rate_limiter.is_allowed(rate_key):
        retry_after = max(1, fork_rate_limiter.get_retry_after(rate_key))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Fork 请求过于频繁，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )

    idempotent_meta: dict[str, bool] = {}
    try:
        result = await asyncio.to_thread(
            fork_library,
            source_library_id=library_id,
            dst_uid=user_id,
            name=req.name if req else None,
            description=req.description if req else None,
            subjects=validated_subjects,
            idempotency_key=idempotency_key,
            store=library_store,
            _meta_out=idempotent_meta,
        )
    except KeyError as e:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from e
    except Exception as e:
        msg = log_error(
            ErrorCode.LIB_FORK_FAILED,
            detail=str(e),
            exception=e,
            context={"library_id": library_id, "user_id": user_id},
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=msg
        ) from e

    if not idempotent_meta.get("idempotent_hit"):
        try:
            notify(
                user_id,
                GRAPH_UPDATED,
                {"action": "library_forked", "library_id": result["library"]["id"]},
            )
        except Exception:
            pass
    return result


# ══════════════════════════════════════════════════════════════════
#  F5: 协作成员与邀请码管理
# ══════════════════════════════════════════════════════════════════

@router.get("/{library_id}/members")
def get_library_members(
    library_id: str,
    user_id: int = Depends(get_current_user),
):
    """列出库所有者与协作成员（仅 owner/editor/viewer；拒绝 public_viewer 返 403 E-LIB-002）。"""
    ctx = resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="read",
        required=True,
        store=library_store,
    )
    if ctx.role == "public_viewer":
        msg = log_error(
            ErrorCode.LIB_ACCESS_DENIED,
            detail="公开访客不可查看协作成员列表",
            context={"library_id": library_id, "actor_id": user_id},
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
    try:
        return list_members(library_id, store=library_store)
    except KeyError as e:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from e


@router.post("/{library_id}/members")
def add_library_member(
    library_id: str,
    req: AddMemberRequest,
    response: Response,
    user_id: int = Depends(get_current_user),
):
    """按用户名直接邀请或更新协作者角色（仅 owner + 限流）。"""
    ctx = resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    rate_key = f"u:{user_id}"
    if not member_invite_rate_limiter.is_allowed(rate_key):
        retry_after = max(1, member_invite_rate_limiter.get_retry_after(rate_key))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"邀请成员过于频繁，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        member, created = add_or_update_member(
            library_id,
            owner_id=ctx.owner_id,
            username=req.username,
            role=req.role,
            store=library_store,
        )
    except UserNotFoundError as e:
        msg = log_error(ErrorCode.AUTH_USER_NOT_FOUND, detail=str(e))
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from e
    except InvalidCollabOperationError as e:
        msg = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg) from e
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return member


@router.patch("/{library_id}/members/{member_user_id}")
def patch_library_member(
    library_id: str,
    member_user_id: int,
    req: UpdateMemberRoleRequest,
    user_id: int = Depends(get_current_user),
):
    """修改协作者角色（仅 owner；editor -> viewer 自动清锁）。"""
    ctx = resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    try:
        return update_member_role(
            library_id,
            owner_id=ctx.owner_id,
            member_user_id=member_user_id,
            role=req.role,
            store=library_store,
        )
    except InvalidCollabOperationError as e:
        msg = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg) from e
    except MemberNotFoundError as e:
        msg = log_error(ErrorCode.LIB_MEMBER_NOT_FOUND, detail=str(e))
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from e


@router.delete("/{library_id}/members/{member_user_id}")
def delete_library_member(
    library_id: str,
    member_user_id: int,
    user_id: int = Depends(get_current_user),
):
    """移除协作者（仅 owner）或成员本人主动退出（同步清锁）。"""
    ctx = resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="read",
        required=True,
        store=library_store,
    )
    is_owner = ctx.role == "owner"
    is_self_member = ctx.role in ("editor", "viewer") and int(member_user_id) == int(user_id)
    if not (is_owner or is_self_member):
        msg = log_error(
            ErrorCode.LIB_WRITE_DENIED,
            detail="仅库所有者可移除协作者，成员只可退出自己",
            context={"library_id": library_id, "actor_id": user_id, "target": member_user_id},
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
    try:
        return remove_member(
            library_id,
            owner_id=ctx.owner_id,
            member_user_id=member_user_id,
            store=library_store,
        )
    except InvalidCollabOperationError as e:
        msg = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg) from e
    except MemberNotFoundError as e:
        msg = log_error(ErrorCode.LIB_MEMBER_NOT_FOUND, detail=str(e))
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from e


@router.get("/{library_id}/invites")
def get_library_invites(
    library_id: str,
    user_id: int = Depends(get_current_user),
):
    """列出库下所有未撤销的邀请码（仅 owner）。"""
    resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    return {"invites": list_invites(library_id, store=library_store)}


@router.post("/{library_id}/invites", status_code=status.HTTP_201_CREATED)
def create_library_invite(
    library_id: str,
    req: CreateInviteRequest = Body(default_factory=CreateInviteRequest),
    user_id: int = Depends(get_current_user),
):
    """生成 128-bit 知识库邀请码（仅 owner）。"""
    ctx = resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    try:
        return create_invite(
            library_id,
            owner_id=ctx.owner_id,
            role=req.role,
            max_uses=req.max_uses,
            expires_hours=req.expires_hours,
            store=library_store,
        )
    except InvalidCollabOperationError as e:
        msg = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg) from e


@router.delete("/{library_id}/invites/{code}")
def delete_library_invite(
    library_id: str,
    code: str,
    user_id: int = Depends(get_current_user),
):
    """撤销指定库下的邀请码（仅 owner；严格校验 library_id 归属）。"""
    resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="admin",
        required=True,
        store=library_store,
    )
    try:
        return revoke_invite(library_id, code, store=library_store)
    except InviteInvalidError as e:
        msg = log_error(ErrorCode.LIB_INVITE_INVALID, detail=str(e))
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from e


# ══════════════════════════════════════════════════════════════════
#  F7: Fork 血缘溯源与贡献者统计
# ══════════════════════════════════════════════════════════════════

@router.get("/{library_id}/lineage")
def get_library_lineage_endpoint(
    library_id: str,
    user_id: int = Depends(get_current_user),
):
    """获取知识库 Fork 血缘链、公开子 Fork 列表与贡献者节点统计。"""
    ctx = resolve_library_access(
        actor_id=user_id,
        library_id=library_id,
        action="read",
        required=True,
        store=library_store,
    )
    try:
        return get_library_lineage(
            library_id,
            actor_id=user_id,
            actor_role=ctx.role,
            store=library_store,
        )
    except KeyError as e:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg) from e
