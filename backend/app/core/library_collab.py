"""
知识库多人协作核心（collab-locks-lineage）：
- F5：协作成员管理（用户名邀请、改权、移除/主动退出自动清锁）与 128-bit 邀请码生命周期（BEGIN IMMEDIATE 原子领码防超发）；
- F6：节点编辑锁（原子抢锁/续约、`expires_at_ts REAL` 数值租约、`lock_token` 多标签防误释、owner 强释与瞬态 `NODE_LOCK_CHANGED` 推送）；
- F7：Fork 血缘链（遇首个私有/已删祖先立即停步脱敏）与贡献者统计（`created_nodes`/`last_updated_nodes` 总数严格等于库节点数）。
"""
from __future__ import annotations

import logging
import math
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from typing import Iterable, Optional

from app.core import event_bus
from app.core.library_store import LibraryStore, library_store as default_library_store

logger = logging.getLogger("ai-tutor")

DELETED_USER_NAME = "已注销用户"

LOCK_TTL_DEFAULT = 120
LOCK_TTL_MIN = 30
LOCK_TTL_MAX = 300

_ROLE_PRIORITY: dict[str, int] = {"viewer": 1, "editor": 2}
_VALID_MEMBER_ROLES = frozenset(_ROLE_PRIORITY.keys())


class CollabError(Exception):
    """协作子系统领域异常基类。"""


class UserNotFoundError(CollabError):
    """目标用户名不存在（E-AUTH-003）。"""


class InvalidCollabOperationError(CollabError):
    """非法协作操作，例如对库所有者改权/移除或邀请自己（E-LIB-006）。"""


class MemberNotFoundError(CollabError):
    """协作成员不存在（E-LIB-011）。"""


class InviteInvalidError(CollabError):
    """邀请码无效、已撤销、已过期或已用满（E-LIB-010）。"""


class NodeLockedError(CollabError):
    """节点正被其他协作者持锁编辑（E-LIB-008）。"""

    def __init__(self, node_id: str, holder_id: int, holder_name: str, ttl_seconds: int):
        self.node_id = node_id
        self.holder_id = int(holder_id)
        self.holder_name = str(holder_name or "")
        self.ttl_seconds = max(1, int(ttl_seconds))
        super().__init__(
            f"该知识点正由 {self.holder_name} 编辑中（剩余约 {self.ttl_seconds} 秒）"
        )


class LockReleaseDeniedError(CollabError):
    """无权释放节点锁（非持锁人、非 owner 或 lock_token 不匹配，E-LIB-003）。"""


def _store(store: Optional[LibraryStore]) -> LibraryStore:
    return store if store is not None else default_library_store


def _utc_iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_iso_now() -> str:
    return _utc_iso_from_ts(time.time())


def _library_recipient_ids(conn: sqlite3.Connection, library_id: str) -> set[int]:
    """查询库所有者与全体成员 user_id 集合。"""
    uids: set[int] = set()
    owner_row = conn.execute(
        "SELECT user_id FROM libraries WHERE id = ?", (library_id,)
    ).fetchone()
    if owner_row is not None and owner_row["user_id"] is not None:
        uids.add(int(owner_row["user_id"]))
    for r in conn.execute(
        "SELECT user_id FROM library_members WHERE library_id = ?", (library_id,)
    ).fetchall():
        if r["user_id"] is not None:
            uids.add(int(r["user_id"]))
    return uids


def notify_library_members(
    library_id: str,
    event_type: str,
    data: Optional[dict] = None,
    *,
    exclude_user_id: Optional[int] = None,
    extra_user_ids: Iterable[int] = (),
    persist: bool = True,
    store: Optional[LibraryStore] = None,
) -> None:
    """向知识库所有者与全体协作成员定向推送 SSE 通知（安全隔离单人异常）。"""
    lib_store = _store(store)
    recipients: set[int] = set()
    if library_id:
        try:
            with closing(lib_store._connect()) as conn:
                recipients = _library_recipient_ids(conn, library_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"查询库成员通知名单失败 (lib={library_id}): {e}")
    for uid in extra_user_ids:
        if uid is not None:
            recipients.add(int(uid))
    if exclude_user_id is not None:
        recipients.discard(int(exclude_user_id))
    for uid in sorted(recipients):
        try:
            event_bus.notify(uid, event_type, data, persist=persist)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"定向通知失败 (uid={uid}, type={event_type}): {e}")


def _emit_lock_released_events(
    released_rows: list[dict],
    *,
    library_id: str,
    reason: str,
    exclude_user_id: Optional[int] = None,
    extra_user_ids: Iterable[int] = (),
    store: Optional[LibraryStore] = None,
) -> None:
    """逐条推送瞬态 `NODE_LOCK_CHANGED`（严格 `persist=False`，绝不落 pending_notices）。"""
    for row in released_rows:
        payload = {
            "library_id": str(row.get("library_id") or library_id),
            "node_id": str(row["node_id"]),
            "section_id": "",
            "locked": False,
            "holder_id": None,
            "holder_name": "",
            "expires_at": "",
            "ttl_seconds": 0,
            "reason": reason,
        }
        notify_library_members(
            library_id,
            event_bus.NODE_LOCK_CHANGED,
            payload,
            exclude_user_id=exclude_user_id,
            extra_user_ids=extra_user_ids,
            persist=False,
            store=store,
        )


# ══════════════════════════════════════════════════════════════════
#  F5: 协作成员管理
# ══════════════════════════════════════════════════════════════════

def list_members(library_id: str, *, store: Optional[LibraryStore] = None) -> dict:
    """列出库所有者与全体协作成员（不含密码或敏感字段）。"""
    lib_store = _store(store)
    with closing(lib_store._connect()) as conn:
        lib = conn.execute(
            """
            SELECT l.user_id, COALESCE(u.username, '') AS username
            FROM libraries l
            LEFT JOIN users u ON u.id = l.user_id
            WHERE l.id = ?
            """,
            (library_id,),
        ).fetchone()
        if lib is None:
            raise KeyError(library_id)

        rows = conn.execute(
            """
            SELECT m.user_id, COALESCE(u.username, '') AS username,
                   m.role, m.invited_by, m.created_at
            FROM library_members m
            LEFT JOIN users u ON u.id = m.user_id
            WHERE m.library_id = ?
            ORDER BY m.created_at ASC, m.user_id ASC
            """,
            (library_id,),
        ).fetchall()

        return {
            "owner": {
                "user_id": int(lib["user_id"]),
                "username": str(lib["username"] or DELETED_USER_NAME),
                "role": "owner",
            },
            "members": [
                {
                    "user_id": int(r["user_id"]),
                    "username": str(r["username"] or DELETED_USER_NAME),
                    "role": str(r["role"]),
                    "invited_by": int(r["invited_by"]) if r["invited_by"] is not None else None,
                    "created_at": str(r["created_at"] or ""),
                }
                for r in rows
            ],
        }


def add_or_update_member(
    library_id: str,
    *,
    owner_id: int,
    username: str,
    role: str,
    store: Optional[LibraryStore] = None,
) -> tuple[dict, bool]:
    """按用户名直接邀请或更新协作者角色；返回 `(member_dict, created)`。"""
    clean_username = (username or "").strip()
    if role not in _VALID_MEMBER_ROLES:
        raise InvalidCollabOperationError(f"无效的协作者角色：{role}")

    lib_store = _store(store)
    now_ts = time.time()
    now_iso = _utc_iso_from_ts(now_ts)
    released_locks: list[dict] = []
    created = False

    with closing(lib_store._connect()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            user_row = conn.execute(
                "SELECT id, username FROM users WHERE username = ?",
                (clean_username,),
            ).fetchone()
            if user_row is None:
                conn.execute("ROLLBACK")
                raise UserNotFoundError(f"用户不存在：{clean_username}")

            target_uid = int(user_row["id"])
            target_username = str(user_row["username"])
            if target_uid == int(owner_id):
                conn.execute("ROLLBACK")
                raise InvalidCollabOperationError("不能将库所有者本人添加为协作成员")

            existing = conn.execute(
                "SELECT role, invited_by, created_at FROM library_members"
                " WHERE library_id = ? AND user_id = ?",
                (library_id, target_uid),
            ).fetchone()
            created = existing is None
            old_role = str(existing["role"]) if existing is not None else None

            if created:
                conn.execute(
                    """
                    INSERT INTO library_members (library_id, user_id, role, invited_by, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (library_id, target_uid, role, owner_id, now_iso),
                )
                created_at = now_iso
                invited_by = owner_id
            else:
                conn.execute(
                    "UPDATE library_members SET role = ? WHERE library_id = ? AND user_id = ?",
                    (role, library_id, target_uid),
                )
                created_at = str(existing["created_at"] or now_iso)
                invited_by = (
                    int(existing["invited_by"]) if existing["invited_by"] is not None else owner_id
                )

            if old_role == "editor" and role == "viewer":
                all_locks = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM node_locks WHERE library_id = ? AND user_id = ?",
                        (library_id, target_uid),
                    ).fetchall()
                ]
                if all_locks:
                    conn.execute(
                        "DELETE FROM node_locks WHERE library_id = ? AND user_id = ?",
                        (library_id, target_uid),
                    )
                    released_locks = [
                        r for r in all_locks if float(r["expires_at_ts"]) > now_ts
                    ]
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    try:
        event_bus.notify(
            target_uid,
            event_bus.GRAPH_UPDATED,
            {"action": "library_invited", "library_id": library_id, "role": role},
        )
    except Exception:
        pass

    if released_locks:
        _emit_lock_released_events(
            released_locks,
            library_id=library_id,
            reason="role_downgraded",
            extra_user_ids=(target_uid,),
            store=lib_store,
        )

    return (
        {
            "user_id": target_uid,
            "username": target_username,
            "role": role,
            "invited_by": invited_by,
            "created_at": created_at,
        },
        created,
    )


def update_member_role(
    library_id: str,
    *,
    owner_id: int,
    member_user_id: int,
    role: str,
    store: Optional[LibraryStore] = None,
) -> dict:
    """修改协作者角色；`editor -> viewer` 立即释放该成员在该库下的全部节点编辑锁。"""
    if role not in _VALID_MEMBER_ROLES:
        raise InvalidCollabOperationError(f"无效的协作者角色：{role}")
    if int(member_user_id) == int(owner_id):
        raise InvalidCollabOperationError("不能修改库所有者的角色")

    lib_store = _store(store)
    now_ts = time.time()
    released_locks: list[dict] = []

    with closing(lib_store._connect()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                """
                SELECT m.user_id, m.role, m.invited_by, m.created_at,
                       COALESCE(u.username, '') AS username
                FROM library_members m
                LEFT JOIN users u ON u.id = m.user_id
                WHERE m.library_id = ? AND m.user_id = ?
                """,
                (library_id, member_user_id),
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                raise MemberNotFoundError(f"协作成员不存在：{member_user_id}")

            old_role = str(row["role"])
            conn.execute(
                "UPDATE library_members SET role = ? WHERE library_id = ? AND user_id = ?",
                (role, library_id, member_user_id),
            )
            if old_role == "editor" and role == "viewer":
                all_locks = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM node_locks WHERE library_id = ? AND user_id = ?",
                        (library_id, member_user_id),
                    ).fetchall()
                ]
                if all_locks:
                    conn.execute(
                        "DELETE FROM node_locks WHERE library_id = ? AND user_id = ?",
                        (library_id, member_user_id),
                    )
                    released_locks = [
                        r for r in all_locks if float(r["expires_at_ts"]) > now_ts
                    ]
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    if released_locks:
        _emit_lock_released_events(
            released_locks,
            library_id=library_id,
            reason="role_downgraded",
            extra_user_ids=(member_user_id,),
            store=lib_store,
        )

    return {
        "user_id": int(row["user_id"]),
        "username": str(row["username"] or DELETED_USER_NAME),
        "role": role,
        "invited_by": int(row["invited_by"]) if row["invited_by"] is not None else None,
        "created_at": str(row["created_at"] or ""),
    }


def remove_member(
    library_id: str,
    *,
    owner_id: int,
    member_user_id: int,
    store: Optional[LibraryStore] = None,
) -> dict:
    """移除协作者或成员主动退出，并立即释放该成员在该库下的全部节点编辑锁。"""
    if int(member_user_id) == int(owner_id):
        raise InvalidCollabOperationError("不能移除库所有者")

    lib_store = _store(store)
    now_ts = time.time()
    released_locks: list[dict] = []

    with closing(lib_store._connect()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = conn.execute(
                "SELECT 1 FROM library_members WHERE library_id = ? AND user_id = ?",
                (library_id, member_user_id),
            ).fetchone()
            if existing is None:
                conn.execute("ROLLBACK")
                raise MemberNotFoundError(f"协作成员不存在：{member_user_id}")

            all_locks = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM node_locks WHERE library_id = ? AND user_id = ?",
                    (library_id, member_user_id),
                ).fetchall()
            ]
            if all_locks:
                conn.execute(
                    "DELETE FROM node_locks WHERE library_id = ? AND user_id = ?",
                    (library_id, member_user_id),
                )
                released_locks = [
                    r for r in all_locks if float(r["expires_at_ts"]) > now_ts
                ]
            conn.execute(
                "DELETE FROM library_members WHERE library_id = ? AND user_id = ?",
                (library_id, member_user_id),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    if released_locks:
        _emit_lock_released_events(
            released_locks,
            library_id=library_id,
            reason="member_removed",
            extra_user_ids=(member_user_id,),
            store=lib_store,
        )

    return {
        "removed": True,
        "user_id": int(member_user_id),
        "library_id": library_id,
    }


# ══════════════════════════════════════════════════════════════════
#  F5: 128-bit 邀请码生命周期
# ══════════════════════════════════════════════════════════════════

def _format_invite(row: sqlite3.Row | dict, now_ts: float) -> dict:
    max_uses = int(row["max_uses"] or 0)
    used_count = int(row["used_count"] or 0)
    remaining_uses = None if max_uses == 0 else max(0, max_uses - used_count)
    exp_ts = row["expires_at_ts"]
    is_expired = exp_ts is not None and float(exp_ts) <= now_ts
    return {
        "code": str(row["code"]),
        "library_id": str(row["library_id"]),
        "role": str(row["role"]),
        "max_uses": max_uses,
        "used_count": used_count,
        "remaining_uses": remaining_uses,
        "is_expired": bool(is_expired),
        "expires_at": row["expires_at"],
        "created_at": str(row["created_at"] or ""),
    }


def list_invites(library_id: str, *, store: Optional[LibraryStore] = None) -> list[dict]:
    """列出库下未撤销的邀请码。"""
    lib_store = _store(store)
    now_ts = time.time()
    with closing(lib_store._connect()) as conn:
        rows = conn.execute(
            "SELECT * FROM library_invites"
            " WHERE library_id = ? AND revoked_at IS NULL"
            " ORDER BY created_at DESC, rowid DESC",
            (library_id,),
        ).fetchall()
        return [_format_invite(r, now_ts) for r in rows]


def create_invite(
    library_id: str,
    *,
    owner_id: int,
    role: str = "viewer",
    max_uses: int = 1,
    expires_hours: int = 168,
    store: Optional[LibraryStore] = None,
) -> dict:
    """生成 128-bit 高熵邀请码并写入 `library_invites`。"""
    if role not in _VALID_MEMBER_ROLES:
        raise InvalidCollabOperationError(f"无效的邀请角色：{role}")
    max_uses_int = int(max_uses)
    expires_hours_int = int(expires_hours)
    if max_uses_int < 0 or max_uses_int > 1000:
        raise InvalidCollabOperationError("max_uses 取值范围应为 0..1000")
    if expires_hours_int < 1 or expires_hours_int > 720:
        raise InvalidCollabOperationError("expires_hours 取值范围应为 1..720")

    lib_store = _store(store)
    now_ts = time.time()
    exp_ts = now_ts + expires_hours_int * 3600.0
    created_at = _utc_iso_from_ts(now_ts)
    expires_at = _utc_iso_from_ts(exp_ts)
    code = f"inv_{secrets.token_urlsafe(16)}"

    with closing(lib_store._connect()) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO library_invites (
                    code, library_id, user_id, role, max_uses, used_count,
                    expires_at, expires_at_ts, revoked_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, NULL, ?)
                """,
                (code, library_id, owner_id, role, max_uses_int, expires_at, exp_ts, created_at),
            )
        row = conn.execute(
            "SELECT * FROM library_invites WHERE code = ?", (code,)
        ).fetchone()
        return _format_invite(row, now_ts)


def revoke_invite(
    library_id: str,
    code: str,
    *,
    store: Optional[LibraryStore] = None,
) -> dict:
    """按 `(code, library_id)` 严格撤销邀请码（跨库不可撤销；重复撤销幂等）。"""
    lib_store = _store(store)
    now_iso = _utc_iso_now()
    with closing(lib_store._connect()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT code, revoked_at FROM library_invites"
                " WHERE code = ? AND library_id = ?",
                (code, library_id),
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                raise InviteInvalidError("邀请码不存在")
            if row["revoked_at"] is None:
                conn.execute(
                    "UPDATE library_invites SET revoked_at = ?"
                    " WHERE code = ? AND library_id = ?",
                    (now_iso, code, library_id),
                )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return {"revoked": True, "code": code}


def accept_invite(
    code: str,
    *,
    actor_id: int,
    store: Optional[LibraryStore] = None,
) -> dict:
    """`BEGIN IMMEDIATE` 原子校验并领取邀请码（防并发超发、支持 viewer->editor 升级且绝不降级）。"""
    clean_code = (code or "").strip()
    if not clean_code:
        raise InviteInvalidError("邀请码无效")

    lib_store = _store(store)
    now_ts = time.time()
    now_iso = _utc_iso_from_ts(now_ts)

    library_id = ""
    my_role = ""
    joined = False

    with closing(lib_store._connect()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                """
                SELECT i.*, l.user_id AS lib_owner_id
                FROM library_invites i
                JOIN libraries l ON l.id = i.library_id
                WHERE i.code = ?
                """,
                (clean_code,),
            ).fetchone()
            if row is None or row["revoked_at"] is not None:
                conn.execute("ROLLBACK")
                raise InviteInvalidError("邀请码无效或已撤销")

            exp_ts = row["expires_at_ts"]
            if exp_ts is not None and float(exp_ts) <= now_ts:
                conn.execute("ROLLBACK")
                raise InviteInvalidError("邀请码已过期")

            max_uses = int(row["max_uses"] or 0)
            used_count = int(row["used_count"] or 0)
            if max_uses > 0 and used_count >= max_uses:
                conn.execute("ROLLBACK")
                raise InviteInvalidError("邀请码使用次数已满")

            library_id = str(row["library_id"])
            lib_owner_id = int(row["lib_owner_id"])
            invite_role = str(row["role"])

            if int(actor_id) == lib_owner_id:
                conn.execute("COMMIT")
                my_role = "owner"
                joined = False
            else:
                existing = conn.execute(
                    "SELECT role FROM library_members WHERE library_id = ? AND user_id = ?",
                    (library_id, actor_id),
                ).fetchone()
                existing_role = str(existing["role"]) if existing is not None else None
                if existing_role is not None and (
                    _ROLE_PRIORITY.get(existing_role, 0) >= _ROLE_PRIORITY.get(invite_role, 0)
                ):
                    conn.execute("COMMIT")
                    my_role = existing_role
                    joined = False
                else:
                    cur = conn.execute(
                        """
                        UPDATE library_invites
                        SET used_count = used_count + 1
                        WHERE code = ?
                          AND revoked_at IS NULL
                          AND (expires_at_ts IS NULL OR expires_at_ts > ?)
                          AND (max_uses = 0 OR used_count < max_uses)
                        """,
                        (clean_code, now_ts),
                    )
                    if cur.rowcount == 0:
                        conn.execute("ROLLBACK")
                        raise InviteInvalidError("邀请码无效、已过期或使用次数已满")
                    conn.execute(
                        """
                        INSERT INTO library_members (library_id, user_id, role, invited_by, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(library_id, user_id) DO UPDATE SET role = excluded.role
                        """,
                        (library_id, actor_id, invite_role, int(row["user_id"]), now_iso),
                    )
                    conn.execute("COMMIT")
                    my_role = invite_role
                    joined = True
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    if joined:
        try:
            event_bus.notify(
                actor_id,
                event_bus.GRAPH_UPDATED,
                {"action": "library_invited", "library_id": library_id, "role": my_role},
            )
        except Exception:
            pass

    lib_summary = lib_store.get_library(library_id, actor_id=actor_id)
    return {
        "library": lib_summary,
        "my_role": my_role,
        "joined": joined,
    }


# ══════════════════════════════════════════════════════════════════
#  F6: 节点编辑锁（原子抢锁 / 续约 / lock_token 防误释 / owner 强释）
# ══════════════════════════════════════════════════════════════════

def _empty_lock(node_id: str, library_id: str) -> dict:
    return {
        "locked": False,
        "node_id": node_id,
        "library_id": library_id,
        "holder_id": None,
        "holder_name": "",
        "section_id": "",
        "acquired_at": "",
        "expires_at": "",
        "ttl_seconds": 0,
        "is_mine": False,
    }


def _format_lock_row(
    row: sqlite3.Row | dict,
    *,
    actor_id: int,
    now_ts: float,
    include_token: bool = False,
) -> dict:
    holder_id = int(row["user_id"])
    ttl = max(0, int(math.ceil(float(row["expires_at_ts"]) - now_ts)))
    out = {
        "locked": True,
        "node_id": str(row["node_id"]),
        "library_id": str(row["library_id"]),
        "holder_id": holder_id,
        "holder_name": str(row["holder_name"] or ""),
        "section_id": str(row["section_id"] or ""),
        "acquired_at": str(row["acquired_at"] or ""),
        "expires_at": str(row["expires_at"] or ""),
        "ttl_seconds": ttl,
        "is_mine": holder_id == int(actor_id),
    }
    if include_token:
        out["lock_token"] = str(row["lock_token"] or "")
    return out


def get_node_lock(
    node_id: str,
    *,
    library_id: str,
    actor_id: int,
    store: Optional[LibraryStore] = None,
) -> dict:
    """读取节点当前有效编辑锁（自动忽略 `expires_at_ts <= now_ts` 过期锁）。"""
    lib_store = _store(store)
    now_ts = time.time()
    with closing(lib_store._connect()) as conn:
        if library_id:
            row = conn.execute(
                "SELECT * FROM node_locks WHERE node_id = ? AND library_id = ?",
                (node_id, library_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM node_locks WHERE node_id = ?",
                (node_id,),
            ).fetchone()
    if row is None or float(row["expires_at_ts"]) <= now_ts:
        return _empty_lock(node_id, library_id)
    return _format_lock_row(row, actor_id=actor_id, now_ts=now_ts, include_token=False)


def assert_not_locked_by_other(
    node_id: str,
    *,
    library_id: str,
    actor_id: int,
    store: Optional[LibraryStore] = None,
) -> None:
    """若节点当前被其他用户持有未过期锁，则抛出 `NodeLockedError`。"""
    lib_store = _store(store)
    now_ts = time.time()
    with closing(lib_store._connect()) as conn:
        row = conn.execute(
            "SELECT * FROM node_locks WHERE node_id = ?",
            (node_id,),
        ).fetchone()
    if row is None:
        return
    if library_id and row["library_id"] and str(row["library_id"]) != str(library_id):
        return
    if float(row["expires_at_ts"]) <= now_ts:
        return
    if int(row["user_id"]) != int(actor_id):
        ttl = max(1, int(math.ceil(float(row["expires_at_ts"]) - now_ts)))
        raise NodeLockedError(
            node_id=node_id,
            holder_id=int(row["user_id"]),
            holder_name=str(row["holder_name"] or ""),
            ttl_seconds=ttl,
        )


def assert_nodes_not_locked_by_other(
    node_ids: list[str],
    *,
    library_id: Optional[str],
    actor_id: int,
    store: Optional[LibraryStore] = None,
) -> None:
    """批量检查一批节点是否存在他人持有的未过期锁（如整科删除前守卫）。"""
    if not node_ids:
        return
    lib_store = _store(store)
    now_ts = time.time()
    with closing(lib_store._connect()) as conn:
        for i in range(0, len(node_ids), 500):
            batch = node_ids[i : i + 500]
            marks = ",".join("?" * len(batch))
            if library_id:
                row = conn.execute(
                    f"SELECT * FROM node_locks"
                    f" WHERE node_id IN ({marks}) AND library_id = ?"
                    f"   AND expires_at_ts > ? AND user_id != ?"
                    f" LIMIT 1",
                    (*batch, library_id, now_ts, actor_id),
                ).fetchone()
            else:
                row = conn.execute(
                    f"SELECT * FROM node_locks"
                    f" WHERE node_id IN ({marks})"
                    f"   AND expires_at_ts > ? AND user_id != ?"
                    f" LIMIT 1",
                    (*batch, now_ts, actor_id),
                ).fetchone()
            if row is not None:
                ttl = max(1, int(math.ceil(float(row["expires_at_ts"]) - now_ts)))
                raise NodeLockedError(
                    node_id=str(row["node_id"]),
                    holder_id=int(row["user_id"]),
                    holder_name=str(row["holder_name"] or ""),
                    ttl_seconds=ttl,
                )


def acquire_or_renew_lock(
    node_id: str,
    *,
    library_id: str,
    actor_id: int,
    section_id: Optional[str] = None,
    ttl_seconds: Optional[int] = None,
    lock_token: Optional[str] = None,
    store: Optional[LibraryStore] = None,
) -> dict:
    """`BEGIN IMMEDIATE` 原子抢锁/续约；他人持有有效锁或同用户持过期 token 续约抛 `NodeLockedError`。"""
    clean_lib = (library_id or "").strip()
    if not clean_lib:
        raise InvalidCollabOperationError("仅归属知识库的节点支持协作编辑锁")

    ttl = LOCK_TTL_DEFAULT if ttl_seconds is None else int(ttl_seconds)
    ttl = max(LOCK_TTL_MIN, min(LOCK_TTL_MAX, ttl))

    lib_store = _store(store)
    now_ts = time.time()
    exp_ts = now_ts + float(ttl)
    exp_iso = _utc_iso_from_ts(exp_ts)

    state_changed = False
    saved_row: dict = {}

    with closing(lib_store._connect()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            u_row = conn.execute(
                "SELECT username FROM users WHERE id = ?", (actor_id,)
            ).fetchone()
            holder_name = str(u_row["username"]) if u_row and u_row["username"] else f"user_{actor_id}"

            existing = conn.execute(
                "SELECT * FROM node_locks WHERE node_id = ?", (node_id,)
            ).fetchone()
            prev_active = existing is not None and float(existing["expires_at_ts"]) > now_ts
            prev_holder = int(existing["user_id"]) if prev_active else None

            if prev_active and prev_holder != int(actor_id):
                rem = max(1, int(math.ceil(float(existing["expires_at_ts"]) - now_ts)))
                holder_str = str(existing["holder_name"] or "")
                conn.execute("ROLLBACK")
                raise NodeLockedError(
                    node_id=node_id,
                    holder_id=prev_holder,  # type: ignore[arg-type]
                    holder_name=holder_str,
                    ttl_seconds=rem,
                )

            if prev_active and prev_holder == int(actor_id):
                existing_token = str(existing["lock_token"] or "")
                if lock_token is not None:
                    # 显式带 lock_token 心跳续约：必须匹配当前有效令牌，防止旧标签页续活已失效锁
                    if str(lock_token) != existing_token:
                        rem = max(1, int(math.ceil(float(existing["expires_at_ts"]) - now_ts)))
                        conn.execute("ROLLBACK")
                        raise NodeLockedError(
                            node_id=node_id,
                            holder_id=int(actor_id),
                            holder_name=holder_name,
                            ttl_seconds=rem,
                        )
                    effective_token = existing_token
                else:
                    # 同用户新标签页重新抢锁：签发新令牌，使旧标签页关窗误发 DELETE ?lock_token=旧值 被 403 拒绝
                    effective_token = f"lt_{secrets.token_hex(12)}"
                effective_section = (
                    str(section_id) if section_id is not None else str(existing["section_id"] or "")
                )
                acquired_iso = str(existing["acquired_at"] or _utc_iso_from_ts(now_ts))
                state_changed = False
            else:
                effective_token = f"lt_{secrets.token_hex(12)}"
                effective_section = str(section_id or "")
                acquired_iso = _utc_iso_from_ts(now_ts)
                state_changed = True

            conn.execute(
                """
                INSERT INTO node_locks (
                    node_id, library_id, user_id, holder_name, section_id,
                    lock_token, acquired_at, expires_at, expires_at_ts
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    library_id    = excluded.library_id,
                    user_id       = excluded.user_id,
                    holder_name   = excluded.holder_name,
                    section_id    = excluded.section_id,
                    lock_token    = excluded.lock_token,
                    acquired_at   = excluded.acquired_at,
                    expires_at    = excluded.expires_at,
                    expires_at_ts = excluded.expires_at_ts
                """,
                (
                    node_id,
                    clean_lib,
                    actor_id,
                    holder_name,
                    effective_section,
                    effective_token,
                    acquired_iso,
                    exp_iso,
                    exp_ts,
                ),
            )
            saved_row = dict(
                conn.execute("SELECT * FROM node_locks WHERE node_id = ?", (node_id,)).fetchone()
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    dto = _format_lock_row(saved_row, actor_id=actor_id, now_ts=now_ts, include_token=True)
    if state_changed:
        payload = {
            "library_id": clean_lib,
            "node_id": node_id,
            "section_id": dto["section_id"],
            "locked": True,
            "holder_id": dto["holder_id"],
            "holder_name": dto["holder_name"],
            "expires_at": dto["expires_at"],
            "ttl_seconds": dto["ttl_seconds"],
            "reason": "acquired",
        }
        notify_library_members(
            clean_lib,
            event_bus.NODE_LOCK_CHANGED,
            payload,
            exclude_user_id=actor_id,
            persist=False,
            store=lib_store,
        )
    return dto


def release_node_lock(
    node_id: str,
    *,
    library_id: str,
    actor_id: int,
    actor_role: str,
    lock_token: Optional[str] = None,
    store: Optional[LibraryStore] = None,
) -> dict:
    """释放节点编辑锁：支持持锁人校验 `lock_token` 释放与 owner 强释他人锁（通知被踢人）。"""
    lib_store = _store(store)
    now_ts = time.time()
    released_row: Optional[dict] = None
    reason = "released"
    evicted_holder: Optional[int] = None

    with closing(lib_store._connect()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            if library_id:
                row = conn.execute(
                    "SELECT * FROM node_locks WHERE node_id = ? AND library_id = ?",
                    (node_id, library_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM node_locks WHERE node_id = ?",
                    (node_id,),
                ).fetchone()

            if row is None:
                conn.execute("COMMIT")
                return {"released": True, "node_id": node_id}

            if float(row["expires_at_ts"]) <= now_ts:
                conn.execute("DELETE FROM node_locks WHERE node_id = ?", (node_id,))
                conn.execute("COMMIT")
                return {"released": True, "node_id": node_id}

            holder_id = int(row["user_id"])
            is_own_lock = holder_id == int(actor_id)
            if is_own_lock:
                # 显式传入 lock_token（含空串 ?lock_token=）必须精确匹配，防止绕过校验
                if lock_token is not None and str(lock_token) != str(row["lock_token"] or ""):
                    conn.execute("ROLLBACK")
                    raise LockReleaseDeniedError("lock_token 不匹配，拒绝误释放其他标签页持有的锁")
                reason = "released"
            elif actor_role == "owner":
                reason = "force_released"
                evicted_holder = holder_id
            else:
                conn.execute("ROLLBACK")
                raise LockReleaseDeniedError("只有持锁人或库所有者才能释放该节点锁")

            released_row = dict(row)
            conn.execute("DELETE FROM node_locks WHERE node_id = ?", (node_id,))
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    if released_row is not None and library_id:
        _emit_lock_released_events(
            [released_row],
            library_id=library_id,
            reason=reason,
            exclude_user_id=actor_id,
            extra_user_ids=(evicted_holder,) if evicted_holder is not None else (),
            store=lib_store,
        )

    return {"released": True, "node_id": node_id}


# ══════════════════════════════════════════════════════════════════
#  F7: Fork 血缘溯源与贡献者统计
# ══════════════════════════════════════════════════════════════════

def get_library_lineage(
    library_id: str,
    *,
    actor_id: int,
    actor_role: str,
    store: Optional[LibraryStore] = None,
) -> dict:
    """向上追溯 Fork 血缘链（遇首个不可访问祖先立即停步）、向下查公开子 Fork 并聚合贡献者统计。"""
    lib_store = _store(store)
    with closing(lib_store._connect()) as conn:
        lib_row = conn.execute(
            """
            SELECT l.*, COALESCE(u.username, '') AS owner_username
            FROM libraries l
            LEFT JOIN users u ON u.id = l.user_id
            WHERE l.id = ?
            """,
            (library_id,),
        ).fetchone()
        if lib_row is None:
            raise KeyError(library_id)
        lib = dict(lib_row)

        # 1. 向上追溯祖先链（最多 10 层，防环；遇私有或已删立刻停步并降级静态快照）
        ancestors: list[dict] = []
        visited: set[str] = {library_id}
        cur = lib
        depth = 1
        while depth <= 10:
            parent_id = str(cur.get("forked_from") or "").strip()
            if not parent_id or parent_id in visited:
                break
            visited.add(parent_id)

            parent_row = conn.execute(
                """
                SELECT l.*, COALESCE(u.username, '') AS owner_username
                FROM libraries l
                LEFT JOIN users u ON u.id = l.user_id
                WHERE l.id = ?
                """,
                (parent_id,),
            ).fetchone()

            accessible = False
            if parent_row is not None:
                p_owner = int(parent_row["user_id"])
                if p_owner == int(actor_id) or str(parent_row["visibility"]) == "public":
                    accessible = True
                else:
                    m_row = conn.execute(
                        "SELECT 1 FROM library_members WHERE library_id = ? AND user_id = ?",
                        (parent_id, actor_id),
                    ).fetchone()
                    accessible = m_row is not None

            if accessible and parent_row is not None:
                ancestors.append(
                    {
                        "depth": depth,
                        "library_id": str(parent_row["id"]),
                        "name": str(parent_row["name"] or ""),
                        "owner_username": str(parent_row["owner_username"] or DELETED_USER_NAME),
                        "accessible": True,
                    }
                )
                cur = dict(parent_row)
                depth += 1
            else:
                # 隐私不变量：无论私有还是已删，均只输出当前层静态快照并立刻停步
                ancestors.append(
                    {
                        "depth": depth,
                        "library_id": parent_id,
                        "name": str(cur.get("forked_from_name") or ""),
                        "owner_username": str(cur.get("forked_from_owner") or ""),
                        "accessible": False,
                    }
                )
                break

        # 2. 向下展示公开子 Fork（严格 visibility='public'）
        fork_rows = conn.execute(
            """
            SELECT l.id, l.name, COALESCE(u.username, '') AS owner_username,
                   l.fork_count, l.published_at
            FROM libraries l
            LEFT JOIN users u ON u.id = l.user_id
            WHERE l.forked_from = ? AND l.visibility = 'public'
            ORDER BY l.fork_count DESC, COALESCE(l.published_at, '') DESC, l.created_at DESC
            LIMIT 100
            """,
            (library_id,),
        ).fetchall()
        public_forks = [
            {
                "library_id": str(r["id"]),
                "name": str(r["name"] or ""),
                "owner_username": str(r["owner_username"] or DELETED_USER_NAME),
                "fork_count": int(r["fork_count"] or 0),
                "published_at": r["published_at"],
            }
            for r in fork_rows
        ]

        # 3. 贡献者统计：SUM(created_nodes) == SUM(last_updated_nodes) == 库节点总数
        owner_id = int(lib["user_id"])
        created_counts: dict[Optional[int], int] = {}
        for r in conn.execute(
            "SELECT created_by, COUNT(*) AS cnt FROM nodes"
            " WHERE user_id = ? AND library_id = ? GROUP BY created_by",
            (owner_id, library_id),
        ).fetchall():
            key = int(r["created_by"]) if r["created_by"] is not None else None
            created_counts[key] = int(r["cnt"] or 0)

        updated_counts: dict[Optional[int], int] = {}
        for r in conn.execute(
            "SELECT updated_by, COUNT(*) AS cnt FROM nodes"
            " WHERE user_id = ? AND library_id = ? GROUP BY updated_by",
            (owner_id, library_id),
        ).fetchall():
            key = int(r["updated_by"]) if r["updated_by"] is not None else None
            updated_counts[key] = int(r["cnt"] or 0)

        member_roles: dict[int, str] = {
            int(r["user_id"]): str(r["role"])
            for r in conn.execute(
                "SELECT user_id, role FROM library_members WHERE library_id = ?",
                (library_id,),
            ).fetchall()
        }

        candidate_uids: set[int] = {owner_id} | set(member_roles.keys())
        for k in set(created_counts.keys()) | set(updated_counts.keys()):
            if k is not None:
                candidate_uids.add(k)

        username_map: dict[int, str] = {}
        if candidate_uids:
            uid_list = sorted(candidate_uids)
            marks = ",".join("?" * len(uid_list))
            for r in conn.execute(
                f"SELECT id, username FROM users WHERE id IN ({marks})", uid_list
            ).fetchall():
                username_map[int(r["id"])] = str(r["username"] or DELETED_USER_NAME)

        contributors: list[dict] = []
        for uid in candidate_uids:
            c_cnt = created_counts.get(uid, 0)
            u_cnt = updated_counts.get(uid, 0)
            if uid == owner_id:
                role = "owner"
            elif uid in member_roles:
                role = member_roles[uid]
            else:
                role = "former"
            # 对 public_viewer 隐藏无任何节点贡献的私密 viewer 成员
            if actor_role == "public_viewer" and role == "viewer" and c_cnt == 0 and u_cnt == 0:
                continue
            contributors.append(
                {
                    "user_id": uid,
                    "username": username_map.get(uid, DELETED_USER_NAME),
                    "role": role,
                    "created_nodes": c_cnt,
                    "last_updated_nodes": u_cnt,
                }
            )

        # 账号已注销（ON DELETE SET NULL）的历史贡献归并入「已注销用户」，保持总数严格自洽
        deleted_c = created_counts.get(None, 0)
        deleted_u = updated_counts.get(None, 0)
        if deleted_c > 0 or deleted_u > 0:
            contributors.append(
                {
                    "user_id": None,
                    "username": DELETED_USER_NAME,
                    "role": "former",
                    "created_nodes": deleted_c,
                    "last_updated_nodes": deleted_u,
                }
            )

        contributors.sort(
            key=lambda c: (
                0 if c["role"] == "owner" else 1,
                -(c["created_nodes"] + c["last_updated_nodes"]),
                c["username"],
            )
        )

        return {
            "library_id": library_id,
            "fork_count": int(lib.get("fork_count") or 0),
            "ancestors": ancestors,
            "public_forks": public_forks,
            "contributors": contributors,
        }
