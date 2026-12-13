"""
知识库实体存储（`libraries` + `library_members`）的唯一数据出口。

设计要点：
- 与 `users` / `nodes` 同库（`data/knowledge/knowledge.db`），支持事务一致性与
  `backend-admin` schema 派生删号自动覆盖（所有者列与成员列均命名为 `user_id`）。
- API DTO 对外暴露 `owner_id` / `owner_username` / `my_role` 与实时计数，
  读统计时绝不凭空创建不存在的 `kb.db` / `quiz.db`。
- 删库走唯一删除收口：`KnowledgeGraph.remove_library_nodes` +
  `KbManager.delete_library_docs` + `QuizManager.delete_library_questions`。
"""
import math
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path
from typing import Optional

from app.core import storage
from app.core.kb.kb_manager import KbManager, kb_manager as default_kb_manager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.quiz.quiz_store import QuizManager, quiz_manager as default_quiz_manager

_USER_LOCKS_GUARD = threading.Lock()
_USER_LOCKS: dict[tuple[str, int], threading.RLock] = {}


def user_library_lock(db_path: Path, user_id: int) -> threading.RLock:
    """按 `(knowledge.db 路径, user_id)` 返回进程内可重入互斥锁（串行化迁移与删库）。"""
    key = (str(Path(db_path).resolve()), int(user_id))
    with _USER_LOCKS_GUARD:
        lock = _USER_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _USER_LOCKS[key] = lock
        return lock


class DeleteLastLibraryError(ValueError):
    """尝试删除用户最后一个自有知识库时抛出。"""


def _group_count_sqlite_if_exists(db_path: Path, sql: str, params: tuple = ()) -> dict[str, int]:
    """只读分组统计 `{library_id: count}`，库/表/列不存在时返回空字典，绝不凭空建文件。"""
    if not db_path.exists():
        return {}
    try:
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=5.0)) as conn:
            return {
                str(r[0] or ""): int(r[1] or 0)
                for r in conn.execute(sql, params).fetchall()
            }
    except sqlite3.Error:
        try:
            with closing(sqlite3.connect(str(db_path), timeout=5.0)) as conn:
                return {
                    str(r[0] or ""): int(r[1] or 0)
                    for r in conn.execute(sql, params).fetchall()
                }
        except sqlite3.Error:
            return {}


class LibraryStore:
    """知识库实体持久化与跨存储删库编排。"""

    def __init__(
        self,
        knowledge_dir: Optional[Path] = None,
        kb_manager: Optional[KbManager] = None,
        quiz_manager: Optional[QuizManager] = None,
    ):
        self._knowledge_dir = Path(knowledge_dir) if knowledge_dir is not None else None
        self._kb_manager = kb_manager
        self._quiz_manager = quiz_manager

    @property
    def knowledge_dir(self) -> Path:
        return self._knowledge_dir if self._knowledge_dir is not None else storage.knowledge_dir()

    @property
    def db_path(self) -> Path:
        return self.knowledge_dir / "knowledge.db"

    @property
    def kb_mgr(self) -> KbManager:
        return self._kb_manager if self._kb_manager is not None else default_kb_manager

    @property
    def quiz_mgr(self) -> QuizManager:
        return self._quiz_manager if self._quiz_manager is not None else default_quiz_manager

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        self._ensure_schema(conn)
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        """若目标库尚未建 libraries 表，复用 KnowledgeGraph 的唯一建表入口。"""
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'libraries'"
        ).fetchone()
        if row is not None:
            return
        # 首次在空库调用 LibraryStore 时确保 users/nodes/libraries 等表齐全
        kg = KnowledgeGraph(user_id=0, data_dir=self.knowledge_dir)
        kg.close()

    # ────────────────────────────────────────────
    #  基础读写（供 library_access 与上层路由共用）
    # ────────────────────────────────────────────

    def get_raw_library(self, library_id: str) -> Optional[dict]:
        """按 ID 查库基础行（附 owner_username），不存在返回 None。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT l.*, COALESCE(u.username, '') AS owner_username
                FROM libraries l
                LEFT JOIN users u ON u.id = l.user_id
                WHERE l.id = ?
                """,
                (library_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_member_role(self, library_id: str, user_id: int) -> Optional[str]:
        """查询某用户在库中的成员角色（'viewer' / 'editor'），非成员返回 None。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT role FROM library_members WHERE library_id = ? AND user_id = ?",
                (library_id, user_id),
            ).fetchone()
            return str(row["role"]) if row else None

    def _batch_counts_for(self, conn: sqlite3.Connection, rows: list[dict]) -> dict[str, dict]:
        """按库批量汇总计数（每个 owner 最多打开一次 kb.db / quiz.db，消除 N+1）。"""
        if not rows:
            return {}
        lib_ids = [str(r["id"]) for r in rows]
        placeholders = ",".join("?" * len(lib_ids))

        node_map: dict[tuple[int, str], int] = {
            (int(r[0]), str(r[1] or "")): int(r[2] or 0)
            for r in conn.execute(
                f"SELECT user_id, library_id, COUNT(*) FROM nodes"
                f" WHERE library_id IN ({placeholders}) GROUP BY user_id, library_id",
                lib_ids,
            ).fetchall()
        }
        member_map: dict[str, int] = {
            str(r[0]): int(r[1] or 0)
            for r in conn.execute(
                f"SELECT library_id, COUNT(*) FROM library_members"
                f" WHERE library_id IN ({placeholders}) GROUP BY library_id",
                lib_ids,
            ).fetchall()
        }
        owners = {int(r["user_id"]) for r in rows}
        doc_by_owner: dict[int, dict[str, int]] = {}
        quiz_by_owner: dict[int, dict[str, int]] = {}
        for oid in owners:
            kb_db = self.kb_mgr.data_dir / str(oid) / "kb.db"
            doc_by_owner[oid] = _group_count_sqlite_if_exists(
                kb_db,
                "SELECT library_id, COUNT(*) FROM nodes WHERE user_id = ? AND type = 'file'"
                " GROUP BY library_id",
                (oid,),
            )
            quiz_db = self.quiz_mgr.data_dir / str(oid) / "quiz.db"
            quiz_by_owner[oid] = _group_count_sqlite_if_exists(
                quiz_db,
                "SELECT library_id, COUNT(*) FROM questions GROUP BY library_id",
            )

        out: dict[str, dict] = {}
        for r in rows:
            lid = str(r["id"])
            oid = int(r["user_id"])
            out[lid] = {
                "node_count": node_map.get((oid, lid), 0),
                "doc_count": doc_by_owner.get(oid, {}).get(lid, 0),
                "question_count": quiz_by_owner.get(oid, {}).get(lid, 0),
                "member_count": 1 + member_map.get(lid, 0),
            }
        return out

    def _counts_for(self, conn: sqlite3.Connection, owner_id: int, library_id: str) -> dict:
        return self._batch_counts_for(conn, [{"id": library_id, "user_id": owner_id}])[library_id]

    def _format_summary(
        self,
        conn: sqlite3.Connection,
        row: dict,
        *,
        my_role: str = "owner",
        counts: Optional[dict] = None,
    ) -> dict:
        owner_id = int(row["user_id"])
        counts = counts if counts is not None else self._counts_for(conn, owner_id, row["id"])
        return {
            "id": row["id"],
            "name": row["name"],
            "subject": row.get("subject") or "",
            "description": row.get("description") or "",
            "visibility": row.get("visibility") or "private",
            "is_default": bool(row.get("is_default")),
            "owner_id": owner_id,
            "owner_username": row.get("owner_username") or "",
            "my_role": my_role,
            "forked_from": row.get("forked_from"),
            "forked_from_name": row.get("forked_from_name") or "",
            "forked_from_owner": row.get("forked_from_owner") or "",
            "fork_count": int(row.get("fork_count") or 0),
            "node_count": counts["node_count"],
            "doc_count": counts["doc_count"],
            "question_count": counts["question_count"],
            "member_count": counts["member_count"],
            "published_at": row.get("published_at"),
            "created_at": row.get("created_at") or "",
            "updated_at": row.get("updated_at") or "",
        }

    def _resolve_role_in_conn(
        self, conn: sqlite3.Connection, row: dict, actor_id: Optional[int]
    ) -> str:
        if actor_id is None or int(row["user_id"]) == actor_id:
            return "owner"
        m = conn.execute(
            "SELECT role FROM library_members WHERE library_id = ? AND user_id = ?",
            (row["id"], actor_id),
        ).fetchone()
        if m is not None:
            return str(m["role"])
        if row.get("visibility") == "public":
            return "public_viewer"
        return "none"

    # ────────────────────────────────────────────
    #  CRUD
    # ────────────────────────────────────────────

    def create_library(
        self,
        user_id: int,
        name: str,
        subject: str = "",
        description: str = "",
        *,
        visibility: str = "private",
        is_default: bool = False,
        forked_from: Optional[str] = None,
        forked_from_name: str = "",
        forked_from_owner: str = "",
    ) -> dict:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("知识库名称不能为空")
        if visibility not in ("private", "public"):
            raise ValueError(f"无效的可见性取值：{visibility}")

        lib_id = f"lib_{uuid.uuid4().hex[:12]}"
        with closing(self._connect()) as conn:
            with conn:
                if is_default:
                    conn.execute(
                        "UPDATE libraries SET is_default = 0 WHERE user_id = ?",
                        (user_id,),
                    )
                conn.execute(
                    """
                    INSERT INTO libraries (
                        id, user_id, name, subject, description, visibility, is_default,
                        forked_from, forked_from_name, forked_from_owner,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
                    """,
                    (
                        lib_id,
                        user_id,
                        clean_name,
                        (subject or "").strip(),
                        (description or "").strip(),
                        visibility,
                        1 if is_default else 0,
                        forked_from,
                        (forked_from_name or "").strip(),
                        (forked_from_owner or "").strip(),
                    ),
                )
            row = conn.execute(
                """
                SELECT l.*, COALESCE(u.username, '') AS owner_username
                FROM libraries l
                LEFT JOIN users u ON u.id = l.user_id
                WHERE l.id = ?
                """,
                (lib_id,),
            ).fetchone()
            return self._format_summary(conn, dict(row), my_role="owner")

    def get_library(
        self, library_id: str, actor_id: Optional[int] = None
    ) -> Optional[dict]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT l.*, COALESCE(u.username, '') AS owner_username
                FROM libraries l
                LEFT JOIN users u ON u.id = l.user_id
                WHERE l.id = ?
                """,
                (library_id,),
            ).fetchone()
            if row is None:
                return None
            row_dict = dict(row)
            role = self._resolve_role_in_conn(conn, row_dict, actor_id)
            return self._format_summary(conn, row_dict, my_role=role)

    def get_default_library_id(self, user_id: int) -> Optional[str]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id FROM libraries WHERE user_id = ?"
                " ORDER BY is_default DESC, created_at ASC, rowid ASC LIMIT 1",
                (user_id,),
            ).fetchone()
            return str(row["id"]) if row else None

    def list_libraries(
        self,
        user_id: int,
        *,
        scope: str = "all",
        subject: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        page = max(1, int(page))
        page_size = max(1, min(100, int(page_size)))
        subj = (subject or "").strip()

        with closing(self._connect()) as conn:
            rows: list[tuple[dict, str]] = []
            if scope in ("all", "owned"):
                owned_sql = """
                    SELECT l.*, COALESCE(u.username, '') AS owner_username
                    FROM libraries l
                    LEFT JOIN users u ON u.id = l.user_id
                    WHERE l.user_id = ?
                """
                params: list = [user_id]
                if subj:
                    owned_sql += " AND l.subject = ?"
                    params.append(subj)
                owned_sql += " ORDER BY l.is_default DESC, l.updated_at DESC, l.rowid DESC"
                for r in conn.execute(owned_sql, params).fetchall():
                    rows.append((dict(r), "owner"))

            if scope in ("all", "shared"):
                shared_sql = """
                    SELECT l.*, COALESCE(u.username, '') AS owner_username, m.role AS member_role
                    FROM library_members m
                    JOIN libraries l ON l.id = m.library_id
                    LEFT JOIN users u ON u.id = l.user_id
                    WHERE m.user_id = ? AND l.user_id != ?
                """
                params = [user_id, user_id]
                if subj:
                    shared_sql += " AND l.subject = ?"
                    params.append(subj)
                shared_sql += " ORDER BY l.updated_at DESC, l.rowid DESC"
                for r in conn.execute(shared_sql, params).fetchall():
                    d = dict(r)
                    rows.append((d, str(d["member_role"])))

            total_items = len(rows)
            total_pages = max(1, math.ceil(total_items / page_size)) if total_items else 1
            start = (page - 1) * page_size
            sliced = rows[start : start + page_size]
            counts_map = self._batch_counts_for(conn, [r for r, _ in sliced])
            items = [
                self._format_summary(conn, r, my_role=role, counts=counts_map.get(r["id"]))
                for r, role in sliced
            ]

            def_row = conn.execute(
                "SELECT id FROM libraries WHERE user_id = ?"
                " ORDER BY is_default DESC, created_at ASC, rowid ASC LIMIT 1",
                (user_id,),
            ).fetchone()
            default_id = str(def_row["id"]) if def_row else None

            return {
                "items": items,
                "default_library_id": default_id,
                "pagination": {
                    "page": page,
                    "page_size": page_size,
                    "total_items": total_items,
                    "total_pages": total_pages,
                },
            }

    def update_library(
        self,
        library_id: str,
        *,
        name: Optional[str] = None,
        subject: Optional[str] = None,
        description: Optional[str] = None,
        actor_id: Optional[int] = None,
    ) -> Optional[dict]:
        updates: dict[str, str] = {}
        if name is not None:
            clean = name.strip()
            if not clean:
                raise ValueError("知识库名称不能为空")
            updates["name"] = clean
        if subject is not None:
            updates["subject"] = subject.strip()
        if description is not None:
            updates["description"] = description.strip()
        if not updates:
            return self.get_library(library_id, actor_id=actor_id)

        set_clause = ", ".join(f"{k} = ?" for k in updates)
        with closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    f"UPDATE libraries SET {set_clause}, updated_at = datetime('now')"
                    " WHERE id = ?",
                    (*updates.values(), library_id),
                )
                if cur.rowcount == 0:
                    return None
        return self.get_library(library_id, actor_id=actor_id)

    def delete_library(self, library_id: str, owner_id: int) -> dict:
        """删除知识库并全介质清零（图谱节点/小节/RAG + KB/原件/截图 + 题库 + 成员）。"""
        with user_library_lock(self.db_path, owner_id):
            with closing(self._connect()) as conn:
                conn.isolation_level = None
                conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute(
                        "SELECT id, user_id, is_default FROM libraries WHERE id = ?",
                        (library_id,),
                    ).fetchone()
                    if row is None or int(row["user_id"]) != owner_id:
                        conn.execute("ROLLBACK")
                        raise KeyError(library_id)

                    owned_count = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM libraries WHERE user_id = ?",
                            (owner_id,),
                        ).fetchone()[0]
                        or 0
                    )
                    if owned_count <= 1:
                        conn.execute("ROLLBACK")
                        raise DeleteLastLibraryError("至少保留一个知识库，无法删除最后一个库")

                    was_default = bool(row["is_default"])
                    # 先原子吊销所有协作者行，防止清理介质期间 editor 并发写入孤儿数据
                    conn.execute(
                        "DELETE FROM library_members WHERE library_id = ?", (library_id,)
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise

            # 1. 清理图谱节点（含 MD / 小节目录 / 边 / 别名 / RAG 索引 / 孤儿题）
            kg = KnowledgeGraph(user_id=owner_id, data_dir=self.knowledge_dir, library_id=library_id)
            try:
                kg.remove_library_nodes(library_id)
            finally:
                kg.close()

            # 2. 清理 KB 目录、文档、原件、截图、导入任务、向量与稀疏索引
            self.kb_mgr.delete_library_docs(owner_id, library_id)

            # 3. 清理题库题目与关联作答
            self.quiz_mgr.delete_library_questions(owner_id, library_id)

            # 4. 原子删除库行，若删除了默认库则自动递补最早剩余自有库
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute("DELETE FROM library_members WHERE library_id = ?", (library_id,))
                    conn.execute(
                        "DELETE FROM libraries WHERE id = ? AND user_id = ?",
                        (library_id, owner_id),
                    )
                    new_default_id: Optional[str] = None
                    if was_default:
                        nxt = conn.execute(
                            "SELECT id FROM libraries WHERE user_id = ?"
                            " ORDER BY created_at ASC, rowid ASC LIMIT 1",
                            (owner_id,),
                        ).fetchone()
                        if nxt is not None:
                            new_default_id = str(nxt["id"])
                            conn.execute(
                                "UPDATE libraries SET is_default = 1 WHERE id = ?",
                                (new_default_id,),
                            )
                    else:
                        cur_def = conn.execute(
                            "SELECT id FROM libraries WHERE user_id = ?"
                            " ORDER BY is_default DESC, created_at ASC, rowid ASC LIMIT 1",
                            (owner_id,),
                        ).fetchone()
                        new_default_id = str(cur_def["id"]) if cur_def else None

            return {
                "deleted": True,
                "library_id": library_id,
                "new_default_library_id": new_default_id,
            }


# 全局单例
library_store = LibraryStore()
