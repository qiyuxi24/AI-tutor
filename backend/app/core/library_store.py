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
import json
import logging
import math
import secrets
import sqlite3
import threading
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.core import storage
from app.core.kb.kb_manager import KbManager, kb_manager as default_kb_manager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.quiz.quiz_store import QuizManager, quiz_manager as default_quiz_manager

logger = logging.getLogger("ai-tutor")

_USER_LOCKS_GUARD = threading.Lock()
_USER_LOCKS: dict[tuple[str, int], threading.RLock] = {}

MAX_LIBRARY_SUBJECTS = 5
MAX_SUBJECT_LEN = 24

_SAFE_SUBJECTS_JSON_EXPR = (
    "CASE WHEN json_valid(l.subjects_json) THEN "
    "CASE WHEN json_type(l.subjects_json) = 'array' THEN l.subjects_json ELSE '[]' END "
    "ELSE '[]' END"
)
_SUBJECT_MATCH_SQL = (
    f"(EXISTS (SELECT 1 FROM json_each({_SAFE_SUBJECTS_JSON_EXPR})"
    f" WHERE type = 'text' AND TRIM(value) = ?)"
    f" OR (NOT EXISTS (SELECT 1 FROM json_each({_SAFE_SUBJECTS_JSON_EXPR})"
    f" WHERE type = 'text' AND TRIM(value) != '') AND TRIM(COALESCE(l.subject, '')) = ?))"
)
_SUBJECT_LIKE_SQL = (
    f"(EXISTS (SELECT 1 FROM json_each({_SAFE_SUBJECTS_JSON_EXPR})"
    f" WHERE type = 'text' AND value LIKE ? ESCAPE '\\')"
    f" OR (NOT EXISTS (SELECT 1 FROM json_each({_SAFE_SUBJECTS_JSON_EXPR})"
    f" WHERE type = 'text' AND TRIM(value) != '')"
    f" AND COALESCE(l.subject, '') LIKE ? ESCAPE '\\'))"
)


def normalize_library_subjects(
    subjects: Optional[list[str]] = None,
    subject: Optional[str] = None,
) -> list[str]:
    """归一化并校验知识库学科标签（去空、保序去重、最多 5 个、单标签 ≤ 24 字符）。"""
    if subjects is not None:
        if isinstance(subjects, (str, bytes)) or not isinstance(subjects, (list, tuple)):
            raise ValueError("学科标签列表必须为字符串数组")
        deduped: list[str] = []
        seen: set[str] = set()
        for item in subjects:
            if not isinstance(item, str):
                raise ValueError("学科标签必须为字符串")
            clean = item.strip()
            if not clean:
                continue
            if len(clean) > MAX_SUBJECT_LEN:
                raise ValueError(f"单个学科标签长度不能超过 {MAX_SUBJECT_LEN} 个字符")
            if clean not in seen:
                if len(deduped) >= MAX_LIBRARY_SUBJECTS:
                    raise ValueError(f"单个知识库最多设置 {MAX_LIBRARY_SUBJECTS} 个学科标签")
                seen.add(clean)
                deduped.append(clean)
        return deduped

    if subject is not None:
        if not isinstance(subject, str):
            raise ValueError("学科标签必须为字符串")
        clean = subject.strip()
        if not clean:
            return []
        if len(clean) > MAX_SUBJECT_LEN:
            raise ValueError(f"单个学科标签长度不能超过 {MAX_SUBJECT_LEN} 个字符")
        return [clean]

    return []


def _apply_subject_updates(
    updates: dict[str, Optional[str]],
    *,
    subject: Optional[str] = None,
    subjects: Optional[list[str]] = None,
) -> None:
    """校验并写入 `subjects_json` 与兼容列 `subject`（供 update_library / publish_library 共用）。"""
    if subjects is not None:
        norm_subjects = normalize_library_subjects(subjects=subjects)
    elif subject is not None:
        norm_subjects = normalize_library_subjects(subject=subject)
    else:
        return
    updates["subjects_json"] = json.dumps(norm_subjects, ensure_ascii=False)
    updates["subject"] = norm_subjects[0] if norm_subjects else ""


def parse_library_subjects(
    subjects_json: Optional[str],
    legacy_subject: Optional[str],
) -> list[str]:
    """安全解析 `subjects_json`；为空或非法时回落到 `[legacy_subject.strip()]`。"""
    parsed: list[str] = []
    seen: set[str] = set()
    if subjects_json:
        try:
            raw = json.loads(subjects_json)
        except (json.JSONDecodeError, TypeError, ValueError):
            raw = None
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, str):
                    continue
                clean = item.strip()
                if clean and clean not in seen:
                    seen.add(clean)
                    parsed.append(clean)
    if parsed:
        return parsed
    legacy = legacy_subject.strip() if isinstance(legacy_subject, str) else ""
    return [legacy] if legacy else []


def _utc_iso_now() -> str:
    """UTC ISO-8601 时间戳（固定 Z 结尾，用于 published_at / updated_at 排序与跨端展示）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _escape_like(text: str) -> str:
    """转义 SQL LIKE 通配符（配合 ESCAPE '\\' 防止 `%` / `_` 匹配全表）。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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
        """若目标库尚未建齐知识库与协作表（libraries / library_invites / node_locks），复用 KnowledgeGraph 建表入口。"""
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name IN ('libraries', 'library_invites', 'node_locks')"
            ).fetchall()
        }
        if len(tables) == 3:
            node_cols = {
                r[1] for r in conn.execute("PRAGMA table_info(nodes)").fetchall()
            }
            lib_cols = {
                r[1] for r in conn.execute("PRAGMA table_info(libraries)").fetchall()
            }
            if {"version", "created_by", "updated_by"} <= node_cols and "subjects_json" in lib_cols:
                return
        # 首次在空库或老库调用 LibraryStore 时确保全部表与迁移列齐全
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

        owners = {int(r["user_id"]) for r in rows}
        owner_ids = sorted(owners)
        owner_placeholders = ",".join("?" * len(owner_ids))
        node_map: dict[tuple[int, str], int] = {}
        node_subjects_map: dict[tuple[int, str], set[str]] = {}
        for r in conn.execute(
            f"SELECT user_id, library_id, TRIM(COALESCE(subject, '')), COUNT(*)"
            f" FROM nodes"
            f" WHERE user_id IN ({owner_placeholders}) AND library_id IN ({placeholders})"
            f" GROUP BY user_id, library_id, TRIM(COALESCE(subject, ''))",
            (*owner_ids, *lib_ids),
        ).fetchall():
            if r[0] is None:
                continue
            key = (int(r[0]), str(r[1] or ""))
            node_map[key] = node_map.get(key, 0) + int(r[3] or 0)
            subj_val = str(r[2] or "").strip()
            if subj_val:
                node_subjects_map.setdefault(key, set()).add(subj_val)
        member_map: dict[str, int] = {
            str(r[0]): int(r[1] or 0)
            for r in conn.execute(
                f"SELECT library_id, COUNT(*) FROM library_members"
                f" WHERE library_id IN ({placeholders}) GROUP BY library_id",
                lib_ids,
            ).fetchall()
        }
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
                "node_subjects": sorted(node_subjects_map.get((oid, lid), ())),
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
        subjects = parse_library_subjects(row.get("subjects_json"), row.get("subject"))
        return {
            "id": row["id"],
            "name": row["name"],
            "subject": subjects[0] if subjects else "",
            "subjects": subjects,
            "node_subjects": list(counts.get("node_subjects") or []),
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
        subjects: Optional[list[str]] = None,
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
        norm_subjects = normalize_library_subjects(subjects=subjects, subject=subject)
        primary_subject = norm_subjects[0] if norm_subjects else ""
        subjects_json = json.dumps(norm_subjects, ensure_ascii=False)

        lib_id = f"lib_{secrets.token_hex(6)}"
        now_iso = _utc_iso_now()
        pub_at = now_iso if visibility == "public" else None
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
                        id, user_id, name, subject, subjects_json, description, visibility, is_default,
                        forked_from, forked_from_name, forked_from_owner,
                        published_at, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lib_id,
                        user_id,
                        clean_name,
                        primary_subject,
                        subjects_json,
                        (description or "").strip(),
                        visibility,
                        1 if is_default else 0,
                        forked_from,
                        (forked_from_name or "").strip(),
                        (forked_from_owner or "").strip(),
                        pub_at,
                        now_iso,
                        now_iso,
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
                    owned_sql += f" AND {_SUBJECT_MATCH_SQL}"
                    params.extend([subj, subj])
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
                    shared_sql += f" AND {_SUBJECT_MATCH_SQL}"
                    params.extend([subj, subj])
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
        subjects: Optional[list[str]] = None,
        description: Optional[str] = None,
        actor_id: Optional[int] = None,
    ) -> Optional[dict]:
        updates: dict[str, Optional[str]] = {}
        if name is not None:
            clean = name.strip()
            if not clean:
                raise ValueError("知识库名称不能为空")
            updates["name"] = clean
        _apply_subject_updates(updates, subject=subject, subjects=subjects)
        if description is not None:
            updates["description"] = description.strip()
        if not updates:
            return self.get_library(library_id, actor_id=actor_id)

        set_clause = ", ".join(f"{k} = ?" for k in updates)
        with closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    f"UPDATE libraries SET {set_clause}, updated_at = ?"
                    " WHERE id = ?",
                    (*updates.values(), _utc_iso_now(), library_id),
                )
                if cur.rowcount == 0:
                    return None
        return self.get_library(library_id, actor_id=actor_id)

    # ────────────────────────────────────────────
    #  广场发布 / 撤回 / 查询 / Fork 辅助
    # ────────────────────────────────────────────

    def publish_library(
        self,
        library_id: str,
        owner_id: int,
        *,
        description: Optional[str] = None,
        subject: Optional[str] = None,
        subjects: Optional[list[str]] = None,
    ) -> Optional[dict]:
        """将自有库发布到广场；已是 public 时保留原 published_at（防重复发布刷 recent 榜）。"""
        subject_updates: dict[str, Optional[str]] = {}
        _apply_subject_updates(subject_updates, subject=subject, subjects=subjects)
        now_iso = _utc_iso_now()
        with closing(self._connect()) as conn:
            with conn:
                row = conn.execute(
                    "SELECT user_id, visibility, published_at FROM libraries WHERE id = ?",
                    (library_id,),
                ).fetchone()
                if row is None:
                    return None
                if int(row["user_id"]) != owner_id:
                    raise PermissionError("只有库所有者才能发布知识库")
                was_public = row["visibility"] == "public"
                published_at = (
                    row["published_at"]
                    if (was_public and row["published_at"])
                    else now_iso
                )
                updates: dict[str, Optional[str]] = {
                    "visibility": "public",
                    "published_at": published_at,
                    "updated_at": now_iso,
                }
                if description is not None:
                    updates["description"] = description.strip()
                updates.update(subject_updates)
                set_clause = ", ".join(f"{k} = ?" for k in updates)
                conn.execute(
                    f"UPDATE libraries SET {set_clause} WHERE id = ? AND user_id = ?",
                    (*updates.values(), library_id, owner_id),
                )
        return self.get_library(library_id, actor_id=owner_id)

    def unpublish_library(self, library_id: str, owner_id: int) -> Optional[dict]:
        """从广场撤回为私有（保留 fork_count，不影响他人已 Fork 副本）。"""
        now_iso = _utc_iso_now()
        with closing(self._connect()) as conn:
            with conn:
                row = conn.execute(
                    "SELECT user_id FROM libraries WHERE id = ?",
                    (library_id,),
                ).fetchone()
                if row is None:
                    return None
                if int(row["user_id"]) != owner_id:
                    raise PermissionError("只有库所有者才能撤回知识库")
                conn.execute(
                    "UPDATE libraries SET visibility = 'private', updated_at = ?"
                    " WHERE id = ? AND user_id = ?",
                    (now_iso, library_id, owner_id),
                )
        return self.get_library(library_id, actor_id=owner_id)

    def find_user_fork_of(self, user_id: int, source_library_id: str) -> Optional[str]:
        """查找用户最近一次 Fork 自 `source_library_id` 的自有副本 ID，未 Fork 返回 None。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id FROM libraries WHERE user_id = ? AND forked_from = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (user_id, source_library_id),
            ).fetchone()
            return str(row["id"]) if row else None

    def has_user_forked(self, user_id: int, source_library_id: str) -> bool:
        return self.find_user_fork_of(user_id, source_library_id) is not None

    def increment_fork_count(self, library_id: str) -> None:
        """原子递增源库 fork_count。"""
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "UPDATE libraries SET fork_count = fork_count + 1 WHERE id = ?",
                    (library_id,),
                )

    def resolve_unique_name(self, user_id: int, base_name: str) -> str:
        """若 `user_id` 已有同名自有库，自动追加 ` (副本)` / ` (副本 2)` 等后缀避免混淆。"""
        clean = (base_name or "").strip() or "未命名知识库"
        with closing(self._connect()) as conn:
            existing = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM libraries WHERE user_id = ?", (user_id,)
                ).fetchall()
            }
        if clean not in existing:
            return clean
        cand = f"{clean} (副本)"
        if cand not in existing:
            return cand
        idx = 2
        while True:
            cand = f"{clean} (副本 {idx})"
            if cand not in existing:
                return cand
            idx += 1

    def list_public_libraries(
        self,
        *,
        actor_id: Optional[int] = None,
        q: str = "",
        subject: str = "",
        sort: str = "popular",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        """列出广场公开知识库（含 LIKE 通配符转义、分页与当前用户 already_forked_library_id）。"""
        page = max(1, int(page))
        page_size = max(1, min(30, int(page_size)))
        clauses = ["l.visibility = 'public'"]
        params: list = []

        subj = (subject or "").strip()
        if subj:
            clauses.append(_SUBJECT_MATCH_SQL)
            params.extend([subj, subj])

        kw = (q or "").strip()
        if kw:
            pattern = f"%{_escape_like(kw)}%"
            clauses.append(
                "(l.name LIKE ? ESCAPE '\\'"
                " OR l.description LIKE ? ESCAPE '\\'"
                f" OR {_SUBJECT_LIKE_SQL}"
                " OR COALESCE(u.username, '') LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern, pattern, pattern, pattern])

        where_sql = " AND ".join(clauses)
        if sort == "recent":
            order_sql = "ORDER BY COALESCE(l.published_at, '') DESC, l.created_at DESC, l.rowid DESC"
        else:
            order_sql = (
                "ORDER BY l.fork_count DESC, COALESCE(l.published_at, '') DESC,"
                " l.created_at DESC, l.rowid DESC"
            )

        with closing(self._connect()) as conn:
            total_items = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM libraries l"
                    f" LEFT JOIN users u ON u.id = l.user_id"
                    f" WHERE {where_sql}",
                    params,
                ).fetchone()[0]
                or 0
            )
            total_pages = max(1, math.ceil(total_items / page_size)) if total_items else 1
            offset = (page - 1) * page_size
            rows = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT l.*, COALESCE(u.username, '') AS owner_username
                    FROM libraries l
                    LEFT JOIN users u ON u.id = l.user_id
                    WHERE {where_sql}
                    {order_sql}
                    LIMIT ? OFFSET ?
                    """,
                    (*params, page_size, offset),
                ).fetchall()
            ]
            counts_map = self._batch_counts_for(conn, rows)
            forked_map: dict[str, str] = {}
            if actor_id is not None and rows:
                lib_ids = [str(r["id"]) for r in rows]
                marks = ",".join("?" * len(lib_ids))
                for fr in conn.execute(
                    f"SELECT forked_from, id FROM libraries"
                    f" WHERE user_id = ? AND forked_from IN ({marks})"
                    f" ORDER BY created_at DESC, rowid DESC",
                    (actor_id, *lib_ids),
                ).fetchall():
                    src_id = str(fr["forked_from"])
                    if src_id not in forked_map:
                        forked_map[src_id] = str(fr["id"])

            items = []
            for r in rows:
                role = self._resolve_role_in_conn(conn, r, actor_id)
                summary = self._format_summary(
                    conn, r, my_role=role, counts=counts_map.get(r["id"])
                )
                summary["already_forked_library_id"] = forked_map.get(r["id"])
                items.append(summary)

            return {
                "items": items,
                "pagination": {
                    "page": page,
                    "page_size": page_size,
                    "total_items": total_items,
                    "total_pages": total_pages,
                },
            }

    def list_public_subjects(self) -> list[dict]:
        """统计广场公开库的学科分布（每个多学科库对各去重标签分别 +1，按 count DESC, subject ASC）。"""
        counts: Counter[str] = Counter()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT subject, subjects_json FROM libraries WHERE visibility = 'public'"
            ).fetchall()
        for r in rows:
            for subj in parse_library_subjects(r["subjects_json"], r["subject"]):
                counts[subj] += 1
        return [
            {"subject": subj, "count": cnt}
            for subj, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    def _purge_library_media(
        self,
        library_id: str,
        owner_id: int,
        *,
        delete_library_row: bool = True,
        best_effort: bool = True,
        rag_manager=None,
    ) -> None:
        """全介质清理单个知识库的全部数据（供 `delete_library` 与 Fork 失败回滚共用）。

        - `best_effort=True`（回滚模式）：每个介质独立 `try/except`，单介质失败不阻断后续清理；
        - `best_effort=False`（正式删库模式）：清理异常向上抛出。
        - 绝不影响 `owner_id` 名下其他知识库的图谱/文档/题库/索引。
        """
        def _run_step(label: str, fn) -> None:
            if not best_effort:
                fn()
                return
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"清理知识库介质失败 ({label}, lib={library_id}, uid={owner_id}): {e}")

        # 1. 清理图谱节点（含 MD / 小节目录 / 边 / 别名 / 账本 / 孤儿题 / RAG 索引）
        def _purge_kg() -> None:
            kg = KnowledgeGraph(user_id=owner_id, data_dir=self.knowledge_dir, library_id=library_id)
            try:
                node_ids = [
                    r["id"]
                    for r in kg._conn.execute(
                        "SELECT id FROM nodes WHERE user_id = ? AND library_id = ?",
                        (owner_id, library_id),
                    ).fetchall()
                ]
                kg.remove_library_nodes(library_id)
                if rag_manager is not None and node_ids:
                    rag_db = rag_manager.data_dir / str(owner_id) / "rag.db"
                    if owner_id in rag_manager._stores or rag_db.exists():
                        vec = rag_manager._get_store(owner_id)
                        for nid in node_ids:
                            vec.delete_node_chunks(owner_id, nid)
                    whoosh_dir = rag_manager.data_dir / str(owner_id) / "whoosh_index"
                    if owner_id in rag_manager._sparse or whoosh_dir.exists():
                        rag_manager._get_sparse(owner_id).delete_chunks(
                            node_ids, raise_on_error=True
                        )
            finally:
                kg.close()

        _run_step("kg", _purge_kg)

        # 2. 清理 KB 目录、文档、原件、截图、导入任务、向量与稀疏索引
        _run_step("kb", lambda: self.kb_mgr.delete_library_docs(owner_id, library_id))

        # 3. 清理题库题目与关联作答
        _run_step("quiz", lambda: self.quiz_mgr.delete_library_questions(owner_id, library_id))

        # 4. 删除库实体与成员关系（回滚模式一步收口；delete_library 另有默认库递补逻辑）
        if delete_library_row:
            def _purge_row() -> None:
                with closing(self._connect()) as conn:
                    with conn:
                        conn.execute(
                            "DELETE FROM library_members WHERE library_id = ?", (library_id,)
                        )
                        conn.execute(
                            "DELETE FROM libraries WHERE id = ? AND user_id = ?",
                            (library_id, owner_id),
                        )

            _run_step("library_row", _purge_row)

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
                    # 先原子吊销所有协作者、邀请码与节点锁，防止清理介质期间 editor 并发写入孤儿数据
                    conn.execute(
                        "DELETE FROM node_locks WHERE library_id = ?", (library_id,)
                    )
                    conn.execute(
                        "DELETE FROM library_invites WHERE library_id = ?", (library_id,)
                    )
                    conn.execute(
                        "DELETE FROM library_members WHERE library_id = ?", (library_id,)
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise

            # 1-3. 复用统一全介质清理收口（不吞异常；库行删除在下方与默认库递补原子执行）
            self._purge_library_media(
                library_id,
                owner_id,
                delete_library_row=False,
                best_effort=False,
            )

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
