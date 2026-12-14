"""`knowledge.db` 只读查询 Mixin（用户解析与知识库实时真值源查询）。

硬约束：
- 严格只读访问 `knowledge.db`（`resolve().as_uri() + ?mode=ro`；回落 `PRAGMA query_only = ON`），
  绝不持有 `knowledge.db` 写锁，从根源消除与 `im.db` 的跨库死锁。
- 严格区分「查询成功但无结果」与「连接/查询瞬态异常」：
  - `_query_user_libraries_ro` 异常返回 `None`（空结果返回 `{}`）；
  - `_query_existing_library_ids_ro` 异常返回 `None`（空结果返回 `set()`）；
  - `_query_library_live_state_ro` 返回 `(live_state | None, ok: bool)`。
  调用方绝不因瞬态异常误将活跃 `library_group` 标为 `archived = 1`。
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Iterable, Optional

from app.core.error_codes import ErrorCode
from app.core.im._common import (
    _ACTIVE_USER_WHERE,
    DELETED_USER_NAME,
    ImError,
    logger,
)


class _KnowledgeRoMixin:
    def _connect_knowledge_ro(self) -> Optional[sqlite3.Connection]:
        """只读打开 `knowledge.db`（永不建库、永不持写锁）。"""
        kg_db = self.knowledge_db_path  # type: ignore[attr-defined]
        if not kg_db.exists():
            return None
        resolved = kg_db.resolve()
        try:
            conn = sqlite3.connect(
                f"{resolved.as_uri()}?mode=ro",
                uri=True,
                check_same_thread=False,
                timeout=10.0,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 10000")
            return conn
        except sqlite3.Error:
            try:
                conn = sqlite3.connect(str(resolved), check_same_thread=False, timeout=10.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only = ON")
                conn.execute("PRAGMA busy_timeout = 10000")
                return conn
            except sqlite3.Error:
                return None

    def resolve_usernames(self, user_ids: Iterable[int]) -> dict[int, str]:
        """分块（≤500）批量解析用户名，缺失回落 `已注销用户`。"""
        unique_ids = sorted({int(uid) for uid in user_ids if uid is not None})
        if not unique_ids:
            return {}
        found: dict[int, str] = {}
        kconn = self._connect_knowledge_ro()
        if kconn is not None:
            with closing(kconn) as conn:
                for i in range(0, len(unique_ids), 500):
                    batch = unique_ids[i : i + 500]
                    marks = ",".join("?" * len(batch))
                    try:
                        rows = conn.execute(
                            f"SELECT id, username FROM users WHERE id IN ({marks})",
                            batch,
                        ).fetchall()
                    except sqlite3.Error:
                        rows = []
                    for r in rows:
                        found[int(r["id"])] = str(r["username"] or DELETED_USER_NAME)
        return {uid: found.get(uid, DELETED_USER_NAME) for uid in unique_ids}

    def get_active_user(self, user_id: int) -> Optional[dict]:
        """按 ID 查询活跃非系统用户，不存在/禁用/系统号返回 None。"""
        kconn = self._connect_knowledge_ro()
        if kconn is None:
            return None
        with closing(kconn) as conn:
            try:
                row = conn.execute(
                    f"SELECT id, username FROM users WHERE id = ? AND {_ACTIVE_USER_WHERE}",
                    (int(user_id),),
                ).fetchone()
            except sqlite3.Error:
                return None
            if row is None:
                return None
            return {"user_id": int(row["id"]), "username": str(row["username"])}

    def get_active_user_by_username(self, username: str) -> Optional[dict]:
        clean = (username or "").strip()
        if not clean:
            return None
        kconn = self._connect_knowledge_ro()
        if kconn is None:
            return None
        with closing(kconn) as conn:
            try:
                row = conn.execute(
                    f"SELECT id, username FROM users WHERE username = ? AND {_ACTIVE_USER_WHERE}",
                    (clean,),
                ).fetchone()
            except sqlite3.Error:
                return None
            if row is None:
                return None
            return {"user_id": int(row["id"]), "username": str(row["username"])}

    def _resolve_active_target(
        self,
        *,
        target_user_id: Optional[int],
        target_username: Optional[str],
    ) -> dict:
        """统一解析 `(target_user_id, target_username)` 二选一参数：缺失/冲突 400 E-IM-006，无效 404 E-AUTH-003。"""
        clean_name = (target_username or "").strip() if target_username is not None else ""
        has_id = target_user_id is not None
        has_name = bool(clean_name)

        if not has_id and not has_name:
            raise ImError(ErrorCode.IM_INVALID_OPERATION, "请提供目标用户 ID 或用户名", status_code=400)

        by_id = self.get_active_user(int(target_user_id)) if has_id else None
        by_name = self.get_active_user_by_username(clean_name) if has_name else None

        if has_id and has_name:
            if by_id is None and by_name is None:
                raise ImError(ErrorCode.AUTH_USER_NOT_FOUND, "目标用户不存在或不可用", status_code=404)
            if by_id is None or by_name is None or by_id["user_id"] != by_name["user_id"]:
                raise ImError(
                    ErrorCode.IM_INVALID_OPERATION,
                    "target_user_id 与 target_username 指向不一致",
                    status_code=400,
                )
            return by_id

        target = by_id if has_id else by_name
        if target is None:
            raise ImError(ErrorCode.AUTH_USER_NOT_FOUND, "目标用户不存在或不可用", status_code=404)
        return target

    def _resolve_active_users_batch(
        self,
        *,
        user_ids: Iterable[int] = (),
        usernames: Iterable[str] = (),
    ) -> list[dict]:
        """批量解析活跃非系统用户（保序去重），任意目标缺失/禁用/系统号即抛 404 E-AUTH-003。"""
        raw_ids = [int(uid) for uid in user_ids]
        raw_names: list[str] = []
        for name in usernames:
            clean = (name or "").strip()
            if not clean:
                raise ImError(ErrorCode.IM_INVALID_OPERATION, "用户名不能为空", status_code=400)
            raw_names.append(clean)

        if not raw_ids and not raw_names:
            return []

        found_by_id: dict[int, str] = {}
        found_by_name: dict[str, int] = {}

        kconn = self._connect_knowledge_ro()
        if kconn is None:
            raise ImError(ErrorCode.AUTH_USER_NOT_FOUND, "目标用户不存在", status_code=404)
        with closing(kconn) as conn:
            unique_ids = list(dict.fromkeys(raw_ids))
            for i in range(0, len(unique_ids), 500):
                batch = unique_ids[i : i + 500]
                marks = ",".join("?" * len(batch))
                for r in conn.execute(
                    f"SELECT id, username FROM users WHERE id IN ({marks}) AND {_ACTIVE_USER_WHERE}",
                    batch,
                ).fetchall():
                    found_by_id[int(r["id"])] = str(r["username"])

            unique_names = list(dict.fromkeys(raw_names))
            for i in range(0, len(unique_names), 500):
                batch = unique_names[i : i + 500]
                marks = ",".join("?" * len(batch))
                for r in conn.execute(
                    f"SELECT id, username FROM users WHERE username IN ({marks}) AND {_ACTIVE_USER_WHERE}",
                    batch,
                ).fetchall():
                    found_by_name[str(r["username"])] = int(r["id"])

        ordered: list[dict] = []
        seen: set[int] = set()
        for uid in raw_ids:
            if uid not in found_by_id:
                raise ImError(ErrorCode.AUTH_USER_NOT_FOUND, f"用户不存在或不可用：{uid}", status_code=404)
            if uid not in seen:
                seen.add(uid)
                ordered.append({"user_id": uid, "username": found_by_id[uid]})
        for uname in raw_names:
            if uname not in found_by_name:
                raise ImError(ErrorCode.AUTH_USER_NOT_FOUND, f"用户不存在或不可用：{uname}", status_code=404)
            uid = found_by_name[uname]
            if uid not in seen:
                seen.add(uid)
                ordered.append({"user_id": uid, "username": uname})
        return ordered

    def _query_user_libraries_ro(self, actor_id: int) -> Optional[dict[str, dict]]:
        """只读查询 `knowledge.db` 中 actor 拥有或参与协作的全部知识库及实时成员数。

        返回 `None` 表示 `knowledge.db` 不可用或查询失败（调用方必须 fail-closed 且严禁归档）。
        """
        kconn = self._connect_knowledge_ro()
        if kconn is None:
            return None
        with closing(kconn) as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT l.id, l.name, l.user_id AS owner_id, l.created_at,
                           (1 + (
                               SELECT COUNT(*)
                               FROM library_members lm
                               WHERE lm.library_id = l.id AND lm.user_id != l.user_id
                           )) AS member_count
                    FROM libraries l
                    WHERE l.user_id = ?
                       OR l.id IN (SELECT library_id FROM library_members WHERE user_id = ?)
                    """,
                    (int(actor_id), int(actor_id)),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    return {}
                logger.warning("读取 knowledge.db 用户知识库列表失败: %s", exc)
                return None
            except sqlite3.Error as exc:
                logger.warning("读取 knowledge.db 用户知识库列表失败: %s", exc)
                return None
            return {
                str(r["id"]): {
                    "id": str(r["id"]),
                    "name": str(r["name"] or ""),
                    "owner_id": int(r["owner_id"]),
                    "created_at": str(r["created_at"] or ""),
                    "member_count": int(r["member_count"] or 1),
                }
                for r in rows
            }

    def _query_existing_library_ids_ro(self, library_ids: Iterable[str]) -> Optional[set[str]]:
        """只读批量检查哪些 `library_id` 在 `knowledge.db` 中依然存在；DB 不可用返回 `None`。"""
        unique = sorted({str(lid) for lid in library_ids if lid})
        if not unique:
            return set()
        kconn = self._connect_knowledge_ro()
        if kconn is None:
            return None
        existing: set[str] = set()
        with closing(kconn) as conn:
            for i in range(0, len(unique), 500):
                batch = unique[i : i + 500]
                marks = ",".join("?" * len(batch))
                try:
                    for r in conn.execute(
                        f"SELECT id FROM libraries WHERE id IN ({marks})", batch
                    ).fetchall():
                        existing.add(str(r["id"]))
                except sqlite3.Error as exc:
                    logger.warning("校验 knowledge.db 知识库存在性失败: %s", exc)
                    return None
        return existing

    def _query_library_live_state_ro(self, library_id: str) -> tuple[Optional[dict], bool]:
        """只读查询单个知识库实时状态，返回 `(live_state | None, query_ok)`。

        - `(dict, True)`: 知识库存在且读取成功；
        - `(None, True)`: 查询成功且确认知识库已删除；
        - `(None, False)`: `knowledge.db` 不可用或查询异常（严禁误判已删除）。
        """
        kconn = self._connect_knowledge_ro()
        if kconn is None:
            return None, False
        with closing(kconn) as conn:
            try:
                lib = conn.execute(
                    "SELECT id, name, user_id AS owner_id, created_at FROM libraries WHERE id = ?",
                    (library_id,),
                ).fetchone()
                if lib is None:
                    return None, True
                owner_id = int(lib["owner_id"])
                member_rows = conn.execute(
                    """
                    SELECT user_id, created_at
                    FROM library_members
                    WHERE library_id = ? AND user_id != ?
                    ORDER BY created_at ASC, user_id ASC
                    """,
                    (library_id, owner_id),
                ).fetchall()
            except sqlite3.Error as exc:
                logger.warning("读取 knowledge.db 知识库实时状态失败 (lib=%s): %s", library_id, exc)
                return None, False

            members = [
                {
                    "user_id": owner_id,
                    "role": "owner",
                    "joined_at": str(lib["created_at"] or ""),
                }
            ]
            for r in member_rows:
                members.append(
                    {
                        "user_id": int(r["user_id"]),
                        "role": "member",
                        "joined_at": str(r["created_at"] or ""),
                    }
                )
            return (
                {
                    "id": str(lib["id"]),
                    "name": str(lib["name"] or ""),
                    "owner_id": owner_id,
                    "members": members,
                    "member_ids": {m["user_id"] for m in members},
                },
                True,
            )
