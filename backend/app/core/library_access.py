"""
知识库统一权限判定收口（`LibraryContext` + `require_library_access`）。

核心原则：
1. 全系统 `knowledge` / `kb` / `quiz` / `libraries` 的跨用户访问与写权限全部经此唯一出口判定，
   不在业务 SQL 中散点手写角色判断。
2. `study` 动作（判分写掌握度、小节学习状态、学习路径与进度统计）严格仅限 `owner`，
   非所有者一律返回 `403 [E-LIB-004]`（引导先 Fork），确保不污染原作者学习状态。
3. 当 `library_id` 缺省（老客户端 / 历史调用）时返回 `library_id=None, owner_id=actor_id`
   的直通上下文，保证 100% 向后兼容。
"""
from dataclasses import dataclass
from typing import Literal, Optional

from fastapi import Depends, Header, HTTPException, Query, status

from app.core.auth import get_current_user
from app.core.error_codes import ErrorCode, log_error
from app.core.library_store import LibraryStore, library_store as default_library_store

LibraryRole = Literal["owner", "editor", "viewer", "public_viewer"]
LibraryAction = Literal["read", "write", "study", "admin"]


@dataclass(frozen=True)
class LibraryContext:
    library_id: Optional[str]   # None = 兼容老客户端未传 library_id 的直通模式
    owner_id: int               # 底层 KG / KB / Quiz 存储归属者
    actor_id: int               # 当前 JWT 登录用户
    role: LibraryRole
    library: Optional[dict]     # 已解析的库基础元数据（直通模式为 None）


def unwrap_library_ctx(value: "LibraryContext | int") -> LibraryContext:
    """将 FastAPI 注入的 LibraryContext 或存量单测直传的 int `user_id` 统一为 LibraryContext。"""
    if isinstance(value, LibraryContext):
        return value
    uid = int(value)
    return LibraryContext(
        library_id=None,
        owner_id=uid,
        actor_id=uid,
        role="owner",
        library=None,
    )


_ALLOWED_ROLES: dict[LibraryAction, frozenset[LibraryRole]] = {
    "read": frozenset({"owner", "editor", "viewer", "public_viewer"}),
    "write": frozenset({"owner", "editor"}),
    "study": frozenset({"owner"}),
    "admin": frozenset({"owner"}),
}


def resolve_library_access(
    *,
    actor_id: int,
    library_id: Optional[str],
    action: LibraryAction,
    required: bool = False,
    store: Optional[LibraryStore] = None,
) -> LibraryContext:
    """解析并校验 `(actor_id, library_id, action)`，不合法时直接抛出 HTTPException。"""
    clean_id = (library_id or "").strip() or None
    if clean_id is None:
        if required:
            detail = log_error(
                ErrorCode.LIB_NOT_FOUND,
                context={"library_id": library_id, "actor_id": actor_id},
            )
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
        return LibraryContext(
            library_id=None,
            owner_id=actor_id,
            actor_id=actor_id,
            role="owner",
            library=None,
        )

    active_store = store if store is not None else default_library_store
    # 始终先查 libraries 主表：即便运维后台删号后在 library_members 留下孤儿行，也返回 404
    lib = active_store.get_raw_library(clean_id)
    if lib is None:
        detail = log_error(
            ErrorCode.LIB_NOT_FOUND,
            context={"library_id": clean_id, "actor_id": actor_id},
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)

    owner_id = int(lib["user_id"])
    role: Optional[LibraryRole]
    if owner_id == actor_id:
        role = "owner"
    else:
        member_role = active_store.get_member_role(clean_id, actor_id)
        if member_role in ("editor", "viewer"):
            role = member_role  # type: ignore[assignment]
        elif lib.get("visibility") == "public":
            role = "public_viewer"
        else:
            role = None

    if role is None:
        detail = log_error(
            ErrorCode.LIB_ACCESS_DENIED,
            context={"library_id": clean_id, "actor_id": actor_id, "action": action},
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)

    if role not in _ALLOWED_ROLES[action]:
        if action == "study":
            err = ErrorCode.LIB_STUDY_REQUIRES_FORK
        else:
            err = ErrorCode.LIB_WRITE_DENIED
        detail = log_error(
            err,
            context={
                "library_id": clean_id,
                "actor_id": actor_id,
                "role": role,
                "action": action,
            },
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)

    return LibraryContext(
        library_id=clean_id,
        owner_id=owner_id,
        actor_id=actor_id,
        role=role,
        library=lib,
    )


def require_library_access(action: LibraryAction, *, required: bool = False):
    """FastAPI 依赖工厂：统一从 `?library_id=` 或 `X-Library-Id` 解析并判权。

    参数:
        action:   'read' | 'write' | 'study' | 'admin'
        required: True 时不允许缺省 library_id（用于 `/libraries/{id}` 等强绑定路径）；
                  False（默认）时允许缺省以兼容老客户端直通路径。
    """

    def _dep(
        library_id: Optional[str] = Query(default=None),
        x_library_id: Optional[str] = Header(default=None, alias="X-Library-Id"),
        actor_id: int = Depends(get_current_user),
    ) -> LibraryContext:
        effective = (library_id or x_library_id or "").strip() or None
        if required and effective is None:
            detail = log_error(ErrorCode.LIB_INVALID_OPERATION, detail="缺少 library_id")
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)
        return resolve_library_access(
            actor_id=actor_id,
            library_id=effective,
            action=action,
        )

    return _dep
