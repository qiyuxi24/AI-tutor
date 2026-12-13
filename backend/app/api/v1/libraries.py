"""
知识库实体 API 路由（`/api/v1/libraries*`）。

接口清单：
  GET    /libraries              - 列出我的与受邀协作的知识库（首次自动幂等归库迁移，支持筛选分页）
  POST   /libraries              - 创建新知识库（默认私密）
  GET    /libraries/{library_id} - 获取库详情与统计（所有者/成员/公开库只读）
  PATCH  /libraries/{library_id} - 部分更新库元信息（仅所有者）
  DELETE /libraries/{library_id} - 删除库并全介质清零（仅所有者，禁止删最后一个库）
"""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator

from app.core.auth import get_current_user
from app.core.error_codes import ErrorCode, log_error
from app.core.library_access import resolve_library_access
from app.core.library_migration import ensure_user_libraries
from app.core.library_store import (
    DeleteLastLibraryError,
    library_store,
)

router = APIRouter(prefix="/libraries", tags=["libraries"])


class CreateLibraryRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="知识库名称")
    subject: str = Field(default="", max_length=100, description="学科分类标签")
    description: str = Field(default="", max_length=1000, description="库简介")


class UpdateLibraryRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    subject: Optional[str] = Field(default=None, max_length=100)
    description: Optional[str] = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _require_at_least_one_field(self):
        if self.name is None and self.subject is None and self.description is None:
            raise ValueError("至少提供一个可更新字段（name / subject / description）")
        return self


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
            description=req.description,
        )
    except ValueError as e:
        detail = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from e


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
