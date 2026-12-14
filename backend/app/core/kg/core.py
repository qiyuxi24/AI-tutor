"""原 `core/knowledge_graph.py` 的 _KGBase 分域（逐字搬运，行为不变）。"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.core import storage

from ._common import *  # noqa: F401,F403
from ._common import _parse_sources

_MANIFEST_LOCKS_GUARD = threading.Lock()
_MANIFEST_LOCKS: dict[tuple[str, int, str], threading.RLock] = {}


def _node_manifest_lock(db_path: Path, user_id: int, node_id: str) -> threading.RLock:
    """进程级按 `(db_path, owner_id, node_id)` 的可重入互斥锁，消除跨请求并发写同一 manifest.json 的竞态。"""
    key = (str(Path(db_path).resolve()), int(user_id), str(node_id))
    with _MANIFEST_LOCKS_GUARD:
        lock = _MANIFEST_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _MANIFEST_LOCKS[key] = lock
        return lock


class _KGBase:
    def __init__(
        self,
        user_id: int,
        data_dir: Optional[Path] = None,
        library_id: Optional[str] = None,
    ):
        if data_dir is None:
            data_dir = storage.knowledge_dir()
        self.data_dir = Path(data_dir)
        self.db_path = self.data_dir / "knowledge.db"
        self.user_id = user_id  # 当前用户 ID，用于数据隔离
        # 可选知识库作用域：None = 兼容老路径（全用户图谱）；非空 = 严格限定在该库内
        self.library_id: Optional[str] = (library_id or "").strip() or None

        # MD 文件按用户分目录，防止跨用户文件覆盖
        self.nodes_dir = self.data_dir / "nodes" / str(user_id)
        self.nodes_dir.mkdir(parents=True, exist_ok=True)

        # 实例级缓存：减少重复查询开销
        self._node_cache: Optional[list[dict]] = None
        self._edge_cache: Optional[list[dict]] = None
        self._content_cache: dict[str, str] = {}  # node_id → MD 文件内容预览

        # 小节 manifest 的读改写锁已升级为进程级按 `(db_path, owner_id, node_id)` 的可重入锁
        # （见 `_node_manifest_lock` 与 `_manifest_lock_for`）；保留属性仅兼容历史测试引用。
        self._manifest_lock = threading.RLock()

        # 连接数据库并建表
        # timeout/busy_timeout：多端同时写同一库时**等写锁**而不是立刻抛
        # "database is locked"（SQLite 单写者模型本身就是串行，见 _write_txn）。
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")  # 写前日志，提升并发性能
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._create_tables()

    @contextmanager
    def _write_txn(self):
        """写事务：**BEGIN IMMEDIATE 立即取写锁**，让"读-算-写"整体串行（多端并发安全）。

        为什么不用 `with self._conn:`（deferred）：deferred 事务读时不取锁，
        WAL 下两连接可能读到同一快照，后写者拿到 SQLITE_BUSY_SNAPSHOT 而失败。
        IMMEDIATE 让第二个连接在 BEGIN 处就排队（busy_timeout 内串行），
        这正是"多端并发写 = 串行"的落点。**不要在事务内调用别的写方法（不可重入）。**
        """
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    def _manifest_lock_for(self, node_id: str) -> threading.RLock:
        """获取指定节点的进程级 manifest 互斥锁。"""
        return _node_manifest_lock(self.db_path, self.user_id, node_id)

    def _select_node_version_in_txn(self, node_id: str) -> int:
        """在活跃写事务内读取当前节点版本（受 library_id 约束），不存在抛 ValueError。"""
        if self.library_id is not None:
            row = self._conn.execute(
                "SELECT version FROM nodes WHERE id = ? AND user_id = ? AND library_id = ?",
                (node_id, self.user_id, self.library_id),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT version FROM nodes WHERE id = ? AND user_id = ?",
                (node_id, self.user_id),
            ).fetchone()
        if row is None:
            raise ValueError(f"节点不存在：{node_id}")
        return int(row["version"] or 1)

    def _cas_bump_node_in_txn(
        self,
        node_id: str,
        *,
        expected_version: Optional[int] = None,
        actor_id: Optional[int] = None,
        bump_version: bool = True,
        extra_sets: Optional[dict] = None,
    ) -> int:
        """在已开启的 `_write_txn()` 内执行乐观并发 CAS 更新并返回更新后版本号。"""
        current_ver = self._select_node_version_in_txn(node_id)
        if expected_version is not None and current_ver != int(expected_version):
            raise VersionConflictError(node_id, int(expected_version), current_ver)

        sets: list[str] = []
        params: list = []
        for k, v in (extra_sets or {}).items():
            sets.append(f"{k} = ?")
            params.append(v)
        if not extra_sets or "updated_at" not in extra_sets:
            sets.append("updated_at = ?")
            params.append(datetime.now().isoformat())
        effective_actor = actor_id if actor_id is not None else self.user_id
        if actor_id is not None or bump_version:
            sets.append("updated_by = ?")
            params.append(effective_actor)
        if bump_version:
            sets.append("version = COALESCE(version, 1) + 1")

        where_parts = ["id = ?", "user_id = ?"]
        where_params: list = [node_id, self.user_id]
        if self.library_id is not None:
            where_parts.append("library_id = ?")
            where_params.append(self.library_id)
        if expected_version is not None:
            where_parts.append("COALESCE(version, 1) = ?")
            where_params.append(int(expected_version))

        cur = self._conn.execute(
            f"UPDATE nodes SET {', '.join(sets)} WHERE {' AND '.join(where_parts)}",
            (*params, *where_params),
        )
        if cur.rowcount == 0:
            latest = self._select_node_version_in_txn(node_id)
            raise VersionConflictError(
                node_id,
                int(expected_version) if expected_version is not None else current_ver,
                latest,
            )
        return current_ver + 1 if bump_version else current_ver

    def bump_node_version(
        self,
        node_id: str,
        *,
        actor_id: Optional[int] = None,
        expected_version: Optional[int] = None,
    ) -> int:
        """单独执行一次节点版本递增与 updated_by 署名（如小节批量生成完成后收口）。"""
        with self._write_txn():
            new_ver = self._cas_bump_node_in_txn(
                node_id,
                expected_version=expected_version,
                actor_id=actor_id,
                bump_version=True,
            )
        self._invalidate_cache()
        return new_ver

    def _invalidate_cache(self) -> None:
        """写操作后清空缓存"""
        self._node_cache = None
        self._edge_cache = None

    def close(self) -> None:
        """关闭数据库连接"""
        self._conn.close()

    @property
    def nodes(self) -> list[dict]:
        """只读属性：返回当前用户（或当前知识库）的所有节点列表（带缓存）"""
        if self._node_cache is None:
            if self.library_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM nodes WHERE user_id = ? AND library_id = ?",
                    (self.user_id, self.library_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM nodes WHERE user_id = ?",
                    (self.user_id,),
                ).fetchall()
            self._node_cache = [self._row_to_node_dict(r) for r in rows]
        return self._node_cache

    @property
    def edges(self) -> list[dict]:
        """只读属性：返回当前用户（或当前知识库）的所有边列表（带缓存）"""
        if self._edge_cache is None:
            if self.library_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT e.* FROM edges e
                    JOIN nodes nf ON nf.id = e.from_node
                    JOIN nodes nt ON nt.id = e.to_node
                    WHERE e.user_id = ? AND nf.library_id = ? AND nt.library_id = ?
                    """,
                    (self.user_id, self.library_id, self.library_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM edges WHERE user_id = ?",
                    (self.user_id,),
                ).fetchall()
            self._edge_cache = [self._row_to_edge_dict(r) for r in rows]
        return self._edge_cache

    def _row_to_node_dict(self, row: sqlite3.Row) -> dict:
        """将 SQLite 行转为节点字典（tags / sources 从 JSON 字符串反序列化）"""
        d = dict(row)
        # tags 存为 JSON 数组字符串，反序列化
        try:
            d["tags"] = json.loads(d["tags"])
        except (json.JSONDecodeError, TypeError):
            d["tags"] = []
        # sources（GQ-18）同 tags：存 JSON 数组文本，这里反序列化（空/损坏 → []）
        d["sources"] = _parse_sources(d.get("sources"))
        return d

    def _row_to_edge_dict(self, row: sqlite3.Row) -> dict:
        """将 SQLite 行转为边字典"""
        return dict(row)

    def get_node(self, node_id: str) -> Optional[dict]:
        """根据 ID 查找节点（仅当前用户；设了 library_id 时同时限定库），未找到返回 None"""
        if self.library_id is not None:
            row = self._conn.execute(
                "SELECT * FROM nodes WHERE id = ? AND user_id = ? AND library_id = ?",
                (node_id, self.user_id, self.library_id),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT * FROM nodes WHERE id = ? AND user_id = ?",
                (node_id, self.user_id),
            ).fetchone()
        return self._row_to_node_dict(row) if row else None

    def _edge_in_scope(self, edge_id: int) -> bool:
        """检查边是否属于当前用户（以及设了 library_id 时两端节点均属于当前库）。"""
        if self.library_id is None:
            row = self._conn.execute(
                "SELECT 1 FROM edges WHERE id = ? AND user_id = ?",
                (edge_id, self.user_id),
            ).fetchone()
            return row is not None
        row = self._conn.execute(
            """
            SELECT 1 FROM edges e
            JOIN nodes nf ON nf.id = e.from_node
            JOIN nodes nt ON nt.id = e.to_node
            WHERE e.id = ? AND e.user_id = ? AND nf.library_id = ? AND nt.library_id = ?
            """,
            (edge_id, self.user_id, self.library_id, self.library_id),
        ).fetchone()
        return row is not None

    def _guard_human_content(self, caller: str, node_id: str) -> None:
        """
        保护人类创建的内容：AI 不能修改人类手动添加/编辑过的节点和边。

        参数:
            caller: 调用方标识，如 "ai" 或 "human"
            node_id: 要检查的节点 ID

        异常:
            PermissionError: AI 试图修改人类创建的节点
        """
        if caller != "ai":
            return  # 人类操作，放行

        node = self.get_node(node_id)
        if node is None:
            return  # 节点不存在，后续逻辑会报错

        if node.get("added_by") == "human":
            raise PermissionError(
                f"AI 无权修改人类创建的节点：{node_id}。如需修改，请手动操作或明确指示 AI。"
            )

    def _guard_human_edge(self, caller: str, edge_id: int) -> None:
        """
        保护人类创建的边：AI 不能删除人类手动添加的边。

        参数:
            caller: 调用方标识，如 "ai" 或 "human"
            edge_id: 边的数据库 ID

        异常:
            PermissionError: AI 试图删除人类创建的边
        """
        if caller != "ai":
            return

        row = self._conn.execute(
            "SELECT added_by FROM edges WHERE id = ? AND user_id = ?",
            (edge_id, self.user_id)
        ).fetchone()
        if row and row["added_by"] == "human":
            raise PermissionError(
                f"AI 无权删除人类创建的边（ID={edge_id}）。如需删除，请手动操作或明确指示 AI。"
            )

    def get_node_ids(self) -> list[str]:
        """返回当前用户（及当前 library_id 作用域内）所有节点的 ID 列表"""
        if self.library_id is not None:
            rows = self._conn.execute(
                "SELECT id FROM nodes WHERE user_id = ? AND library_id = ?",
                (self.user_id, self.library_id),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id FROM nodes WHERE user_id = ?",
                (self.user_id,),
            ).fetchall()
        return [r["id"] for r in rows]
