"""
检索与对话知识库作用域解析唯一收口（cross-lib-rag）。

职责：
- 将 `(actor_id, library_id, cross_library)` 统一鉴权并解析为不可变的 `RagLibraryScope`；
- 严格区分 `actor_id`（当前提问者：画像/对话/计费/usage_mode）与 `owner_id`（目标库存储归属）；
- 他人库（`viewer` / `editor` / `public_viewer`）强制 `read_only_chat=True` 且强制关闭 `cross_library`；
- 老客户端不传 `library_id` 且 `cross_library=False` 时返回 `active_library_id=None, search_library_ids=None` 保持 100% 向后兼容。
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from typing import Optional

from app.core.library_access import resolve_library_access
from app.core.library_store import LibraryStore, library_store as default_library_store


@dataclass(frozen=True)
class RagLibraryScope:
    owner_id: int
    actor_id: int
    active_library_id: Optional[str]
    search_library_ids: Optional[list[str]]
    library_name_map: dict[str, str]
    cross_library: bool
    read_only_chat: bool


def _list_owned_library_pairs(store: LibraryStore, user_id: int) -> list[tuple[str, str]]:
    """查询用户全部自有库 `(id, name)`（默认库优先，再按创建时间升序）。"""
    with closing(store._connect()) as conn:
        rows = conn.execute(
            "SELECT id, name FROM libraries WHERE user_id = ?"
            " ORDER BY is_default DESC, created_at ASC, rowid ASC",
            (user_id,),
        ).fetchall()
        return [(str(r["id"]), str(r["name"] or "")) for r in rows]


def normalize_library_id(param: object, header: object = None) -> Optional[str]:
    """统一归一化 query/body 中的 `library_id` 与 `X-Library-Id` 请求头。

    - 安全忽略直接调用 FastAPI handler 时传入的 `Query`/`Header` 默认哨兵对象；
    - `library_id` 为空串或纯空白时自动回落至 `X-Library-Id`，防止空参数吞掉请求头。
    """
    p = param.strip() if isinstance(param, str) else ""
    if p:
        return p
    h = header.strip() if isinstance(header, str) else ""
    return h or None


def resolve_rag_scope(
    *,
    actor_id: int,
    library_id: Optional[str] = None,
    cross_library: bool = False,
    store: Optional[LibraryStore] = None,
) -> RagLibraryScope:
    """解析对话与检索端点的工作区与检索库作用域。

    鉴权语义沿用 `resolve_library_access(..., action='read', required=True)`：
    - 库不存在 → 404 `[E-LIB-001]`
    - 无权访问他人私有库 → 403 `[E-LIB-002]`
    """
    lib_store = store if store is not None else default_library_store
    clean_lib = (library_id or "").strip() or None

    # 1. 老客户端兼容模式：既未传 library_id 也未开跨库
    if clean_lib is None and not cross_library:
        return RagLibraryScope(
            owner_id=actor_id,
            actor_id=actor_id,
            active_library_id=None,
            search_library_ids=None,
            library_name_map={},
            cross_library=False,
            read_only_chat=False,
        )

    # 2. 显式指定了某个 library_id
    if clean_lib is not None:
        ctx = resolve_library_access(
            actor_id=actor_id,
            library_id=clean_lib,
            action="read",
            required=True,
            store=lib_store,
        )
        raw = ctx.library if ctx.library is not None else lib_store.get_raw_library(clean_lib)
        lib_name = str((raw or {}).get("name") or "")

        # 他人库（viewer / editor / public_viewer）：强制只读、强制单库，绝不跨库也不写回
        if ctx.role != "owner":
            return RagLibraryScope(
                owner_id=ctx.owner_id,
                actor_id=actor_id,
                active_library_id=clean_lib,
                search_library_ids=[clean_lib],
                library_name_map={clean_lib: lib_name},
                cross_library=False,
                read_only_chat=True,
            )

        # 自有库 + 单库模式
        if not cross_library:
            return RagLibraryScope(
                owner_id=actor_id,
                actor_id=actor_id,
                active_library_id=clean_lib,
                search_library_ids=[clean_lib],
                library_name_map={clean_lib: lib_name},
                cross_library=False,
                read_only_chat=False,
            )

        # 自有库 + 跨自有库联合检索模式（S4 仍只注 active_library_id，S6/S7 联合召回全部自有库）
        owned = _list_owned_library_pairs(lib_store, actor_id)
        name_map = {lid: name for lid, name in owned}
        if clean_lib not in name_map:
            name_map[clean_lib] = lib_name
        search_ids = list(name_map.keys())
        return RagLibraryScope(
            owner_id=actor_id,
            actor_id=actor_id,
            active_library_id=clean_lib,
            search_library_ids=search_ids,
            library_name_map=name_map,
            cross_library=True,
            read_only_chat=False,
        )

    # 3. 未指定 library_id 但开启了 cross_library=True → 检索全部自有库，S4 选默认库
    owned = _list_owned_library_pairs(lib_store, actor_id)
    active_id = owned[0][0] if owned else None
    name_map = {lid: name for lid, name in owned}
    return RagLibraryScope(
        owner_id=actor_id,
        actor_id=actor_id,
        active_library_id=active_id,
        search_library_ids=[lid for lid, _ in owned],
        library_name_map=name_map,
        cross_library=True,
        read_only_chat=False,
    )
