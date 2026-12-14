"""即时通讯核心存储装配层（`ImStore` + 模块单例 `im_store`）。

按仓库 `core/kg/` Mixin 惯例拆分为聚焦模块：
- `schema.py`         — 7 表建表与 SQLite 连接/PRAGMA/初始化缓存
- `knowledge_ro.py`   — `knowledge.db` 只读查询（用户与知识库真值源）
- `friends.py`        — 用户搜索、隐私设置与好友生命周期
- `conversations.py`  — `dm` / `group` / `library_group` 会话与成员管理
- `attachments.py`    — 流式安全附件上传、鉴权下载与孤儿清理
- `messages.py`       — 5 类消息、分页、卡片快照、@提及、撤回与已读同步
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from app.core import library_store as lib_store_mod, storage
from app.core.im._common import (
    DELETED_USER_NAME,
    ImError,
    ImPrivacyBlockedError,
    ImRateLimitedError,
    _safe_rmtree_conv_dir,
    canonical_pair,
    dm_pair_key,
)
from app.core.im.attachments import _AttachmentsMixin
from app.core.im.conversations import _ConversationsMixin
from app.core.im.friends import _FriendsMixin
from app.core.im.knowledge_ro import _KnowledgeRoMixin
from app.core.im.messages import _MessagesMixin
from app.core.im.schema import connect_im_db
from app.core.library_store import LibraryStore


class ImStore(
    _KnowledgeRoMixin,
    _FriendsMixin,
    _ConversationsMixin,
    _AttachmentsMixin,
    _MessagesMixin,
):
    """IM 存储层与核心业务入口（支持注入 `im_dir` / `knowledge_dir` / `library_store`）。"""

    def __init__(
        self,
        im_dir: Optional[Path] = None,
        knowledge_dir: Optional[Path] = None,
        library_store: Optional[LibraryStore] = None,
    ):
        self._im_dir = Path(im_dir) if im_dir is not None else None
        self._knowledge_dir = Path(knowledge_dir) if knowledge_dir is not None else None
        self._library_store = library_store
        self._derived_library_store: Optional[LibraryStore] = None

    @property
    def im_dir(self) -> Path:
        return self._im_dir if self._im_dir is not None else storage.im_dir()

    @property
    def db_path(self) -> Path:
        return self.im_dir / "im.db"

    @property
    def files_dir(self) -> Path:
        return self.im_dir / "files"

    @property
    def knowledge_dir(self) -> Path:
        return self._knowledge_dir if self._knowledge_dir is not None else storage.knowledge_dir()

    @property
    def knowledge_db_path(self) -> Path:
        return self.knowledge_dir / "knowledge.db"

    @property
    def lib_store(self) -> LibraryStore:
        if self._library_store is not None:
            return self._library_store
        if self._knowledge_dir is not None:
            if self._derived_library_store is None:
                self._derived_library_store = LibraryStore(knowledge_dir=self._knowledge_dir)
            return self._derived_library_store
        return lib_store_mod.library_store

    def _connect(self) -> sqlite3.Connection:
        return connect_im_db(self.db_path)

    @contextmanager
    def _write_tx(
        self, conn: Optional[sqlite3.Connection] = None
    ) -> Iterator[sqlite3.Connection]:
        """在 `BEGIN IMMEDIATE` 事务内执行多语句写入；失败自动回滚，成功提交。"""
        owns_conn = conn is None
        active = self._connect() if owns_conn else conn
        try:
            active.isolation_level = None
            active.execute("BEGIN IMMEDIATE")
            try:
                yield active
                if active.in_transaction:
                    active.execute("COMMIT")
            except BaseException:
                if active.in_transaction:
                    active.execute("ROLLBACK")
                raise
        finally:
            if owns_conn:
                active.close()


# 模块级默认单例（测试通过 conftest.py::_isolate_im_store 自动隔离）
im_store = ImStore()


def prune_orphan_attachments() -> int:
    """`main.py::_JOBS` 每日/启动清理入口（委托当前活跃 `im_store` 单例，返回 int）。"""
    return im_store.prune_orphan_attachments()


__all__ = [
    "DELETED_USER_NAME",
    "ImError",
    "ImPrivacyBlockedError",
    "ImRateLimitedError",
    "ImStore",
    "_safe_rmtree_conv_dir",
    "canonical_pair",
    "dm_pair_key",
    "im_store",
    "prune_orphan_attachments",
]
