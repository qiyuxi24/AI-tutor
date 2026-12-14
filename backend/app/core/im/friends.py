"""用户搜索、陌生人隐私设置与好友体系 Mixin。"""
from __future__ import annotations

import math
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Iterable, Optional

from app.core import event_bus
from app.core.error_codes import ErrorCode
from app.core.im._common import (
    _ACTIVE_USER_WHERE,
    DELETED_USER_NAME,
    FRIEND_REJECT_COOLDOWN_SECONDS,
    MAX_FRIEND_NOTE_LEN,
    MAX_SEARCH_QUERY_LEN,
    ImError,
    ImRateLimitedError,
    _escape_like,
    _parse_iso_ts,
    _safe_notify,
    _utc_iso_now,
    canonical_pair,
    dm_pair_key,
)


class _FriendsMixin:
    # ──────────────────────────────────────────────────────────────
    #  好友关系与隐私设置批量查询（供会话与消息层共用）
    # ──────────────────────────────────────────────────────────────

    def _batch_friend_ids(
        self, conn: sqlite3.Connection, actor_id: int, other_ids: Iterable[int]
    ) -> set[int]:
        others = sorted({int(u) for u in other_ids if int(u) != int(actor_id)})
        if not others:
            return set()
        friends: set[int] = set()
        aid = int(actor_id)
        for i in range(0, len(others), 500):
            batch = others[i : i + 500]
            marks = ",".join("?" * len(batch))
            for r in conn.execute(
                f"SELECT user_high_id FROM im_friendships"
                f" WHERE user_low_id = ? AND user_high_id IN ({marks})",
                (aid, *batch),
            ).fetchall():
                friends.add(int(r[0]))
            for r in conn.execute(
                f"SELECT user_low_id FROM im_friendships"
                f" WHERE user_high_id = ? AND user_low_id IN ({marks})",
                (aid, *batch),
            ).fetchall():
                friends.add(int(r[0]))
        return friends

    def _batch_settings_map(
        self, conn: sqlite3.Connection, user_ids: Iterable[int]
    ) -> dict[int, tuple[bool, bool]]:
        unique = sorted({int(u) for u in user_ids})
        out: dict[int, tuple[bool, bool]] = {uid: (True, True) for uid in unique}
        if not unique:
            return out
        for i in range(0, len(unique), 500):
            batch = unique[i : i + 500]
            marks = ",".join("?" * len(batch))
            for r in conn.execute(
                f"SELECT user_id, allow_stranger_dm, allow_stranger_group_invite"
                f" FROM im_user_settings WHERE user_id IN ({marks})",
                batch,
            ).fetchall():
                out[int(r["user_id"])] = (
                    bool(r["allow_stranger_dm"]),
                    bool(r["allow_stranger_group_invite"]),
                )
        return out

    def is_friend(
        self, user_a: int, user_b: int, *, conn: Optional[sqlite3.Connection] = None
    ) -> bool:
        if int(user_a) == int(user_b):
            return False
        low, high = canonical_pair(user_a, user_b)
        if conn is not None:
            row = conn.execute(
                "SELECT 1 FROM im_friendships WHERE user_low_id = ? AND user_high_id = ?",
                (low, high),
            ).fetchone()
            return row is not None
        with closing(self._connect()) as local:  # type: ignore[attr-defined]
            return self.is_friend(user_a, user_b, conn=local)

    def _dm_conv_id_map(
        self, conn: sqlite3.Connection, actor_id: int, other_ids: Iterable[int]
    ) -> dict[int, str]:
        others = sorted({int(u) for u in other_ids if int(u) != int(actor_id)})
        if not others:
            return {}
        key_to_other = {dm_pair_key(actor_id, uid): uid for uid in others}
        keys = list(key_to_other.keys())
        result: dict[int, str] = {}
        for i in range(0, len(keys), 500):
            batch = keys[i : i + 500]
            marks = ",".join("?" * len(batch))
            for r in conn.execute(
                f"SELECT id, dm_pair_key FROM im_conversations WHERE dm_pair_key IN ({marks})",
                batch,
            ).fetchall():
                uid = key_to_other.get(str(r["dm_pair_key"]))
                if uid is not None:
                    result[uid] = str(r["id"])
        return result

    # ──────────────────────────────────────────────────────────────
    #  1-3. 用户搜索与隐私设置
    # ──────────────────────────────────────────────────────────────

    def search_users(self, actor_id: int, q: str, *, limit: int = 20) -> dict:
        clean_q = (q or "").strip()
        if not clean_q:
            return {"items": []}
        if len(clean_q) > MAX_SEARCH_QUERY_LEN:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"搜索关键字长度不能超过 {MAX_SEARCH_QUERY_LEN} 个字符",
                status_code=400,
            )
        clamped_limit = max(1, min(20, int(limit)))

        kconn = self._connect_knowledge_ro()  # type: ignore[attr-defined]
        if kconn is None:
            return {"items": []}

        pattern = f"%{_escape_like(clean_q)}%"
        with closing(kconn) as conn:
            try:
                rows = conn.execute(
                    f"""
                    SELECT id, username
                    FROM users
                    WHERE id != ?
                      AND {_ACTIVE_USER_WHERE}
                      AND username LIKE ? ESCAPE '\\'
                    ORDER BY CASE WHEN LOWER(username) = LOWER(?) THEN 0 ELSE 1 END,
                             username ASC, id ASC
                    LIMIT ?
                    """,
                    (int(actor_id), pattern, clean_q, clamped_limit),
                ).fetchall()
            except sqlite3.Error:
                return {"items": []}

        if not rows:
            return {"items": []}

        matched_ids = [int(r["id"]) for r in rows]
        with closing(self._connect()) as iconn:  # type: ignore[attr-defined]
            friend_ids = self._batch_friend_ids(iconn, actor_id, matched_ids)
            settings_map = self._batch_settings_map(iconn, matched_ids)
            pending_map: dict[int, tuple[str, str]] = {}
            marks = ",".join("?" * len(matched_ids))
            for fr in iconn.execute(
                f"""
                SELECT id, from_user_id, to_user_id
                FROM im_friend_requests
                WHERE status = 'pending'
                  AND (
                    (from_user_id = ? AND to_user_id IN ({marks}))
                    OR (to_user_id = ? AND from_user_id IN ({marks}))
                  )
                """,
                (int(actor_id), *matched_ids, int(actor_id), *matched_ids),
            ).fetchall():
                fid = int(fr["from_user_id"])
                tid = int(fr["to_user_id"])
                if fid == int(actor_id):
                    pending_map[tid] = ("outgoing", str(fr["id"]))
                else:
                    pending_map[fid] = ("incoming", str(fr["id"]))

        items = []
        for r in rows:
            uid = int(r["id"])
            allow_dm, allow_grp = settings_map.get(uid, (True, True))
            pend = pending_map.get(uid)
            items.append(
                {
                    "user_id": uid,
                    "username": str(r["username"]),
                    "is_friend": uid in friend_ids,
                    "pending_request_direction": pend[0] if pend else None,
                    "pending_request_id": pend[1] if pend else None,
                    "allow_stranger_dm": allow_dm,
                    "allow_stranger_group_invite": allow_grp,
                }
            )
        return {"items": items}

    def get_settings(self, user_id: int) -> dict:
        uid = int(user_id)
        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            row = conn.execute(
                "SELECT allow_stranger_dm, allow_stranger_group_invite"
                " FROM im_user_settings WHERE user_id = ?",
                (uid,),
            ).fetchone()
        if row is None:
            return {
                "user_id": uid,
                "allow_stranger_dm": True,
                "allow_stranger_group_invite": True,
            }
        return {
            "user_id": uid,
            "allow_stranger_dm": bool(row["allow_stranger_dm"]),
            "allow_stranger_group_invite": bool(row["allow_stranger_group_invite"]),
        }

    def update_settings(
        self,
        user_id: int,
        *,
        allow_stranger_dm: Optional[bool] = None,
        allow_stranger_group_invite: Optional[bool] = None,
    ) -> dict:
        uid = int(user_id)
        now_iso = _utc_iso_now()
        with self._write_tx() as conn:  # type: ignore[attr-defined]
            row = conn.execute(
                "SELECT allow_stranger_dm, allow_stranger_group_invite"
                " FROM im_user_settings WHERE user_id = ?",
                (uid,),
            ).fetchone()
            cur_dm = bool(row["allow_stranger_dm"]) if row is not None else True
            cur_grp = bool(row["allow_stranger_group_invite"]) if row is not None else True
            new_dm = cur_dm if allow_stranger_dm is None else bool(allow_stranger_dm)
            new_grp = (
                cur_grp
                if allow_stranger_group_invite is None
                else bool(allow_stranger_group_invite)
            )
            conn.execute(
                """
                INSERT INTO im_user_settings (
                    user_id, allow_stranger_dm, allow_stranger_group_invite, updated_at
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    allow_stranger_dm = excluded.allow_stranger_dm,
                    allow_stranger_group_invite = excluded.allow_stranger_group_invite,
                    updated_at = excluded.updated_at
                """,
                (uid, 1 if new_dm else 0, 1 if new_grp else 0, now_iso),
            )
        return {
            "user_id": uid,
            "allow_stranger_dm": new_dm,
            "allow_stranger_group_invite": new_grp,
        }

    # ──────────────────────────────────────────────────────────────
    #  4-9. 好友体系
    # ──────────────────────────────────────────────────────────────

    def _format_friend_request(
        self, row: sqlite3.Row | dict, usernames: dict[int, str]
    ) -> dict:
        fid = int(row["from_user_id"])
        tid = int(row["to_user_id"])
        return {
            "id": str(row["id"]),
            "from_user_id": fid,
            "from_username": usernames.get(fid, DELETED_USER_NAME),
            "to_user_id": tid,
            "to_username": usernames.get(tid, DELETED_USER_NAME),
            "note": str(row["note"] or ""),
            "status": str(row["status"]),
            "created_at": str(row["created_at"] or ""),
            "handled_at": row["handled_at"],
        }

    def list_friends(self, actor_id: int) -> dict:
        aid = int(actor_id)
        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            rows = conn.execute(
                """
                SELECT
                    CASE WHEN user_low_id = ? THEN user_high_id ELSE user_low_id END AS friend_id,
                    created_at
                FROM im_friendships
                WHERE user_low_id = ? OR user_high_id = ?
                """,
                (aid, aid, aid),
            ).fetchall()
            friend_ids = [int(r["friend_id"]) for r in rows]
            dm_map = self._dm_conv_id_map(conn, aid, friend_ids)

        usernames = self.resolve_usernames(friend_ids)  # type: ignore[attr-defined]
        items = [
            {
                "user_id": int(r["friend_id"]),
                "username": usernames.get(int(r["friend_id"]), DELETED_USER_NAME),
                "created_at": str(r["created_at"] or ""),
                "dm_conversation_id": dm_map.get(int(r["friend_id"])),
            }
            for r in rows
        ]
        items.sort(key=lambda item: (item["username"], item["user_id"]))
        return {"items": items}

    def list_friend_requests(self, actor_id: int) -> dict:
        aid = int(actor_id)
        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            inc_rows = conn.execute(
                """
                SELECT * FROM im_friend_requests
                WHERE to_user_id = ? AND status = 'pending'
                ORDER BY created_at DESC, rowid DESC
                """,
                (aid,),
            ).fetchall()
            out_rows = conn.execute(
                """
                SELECT * FROM im_friend_requests
                WHERE from_user_id = ? AND status = 'pending'
                ORDER BY created_at DESC, rowid DESC
                """,
                (aid,),
            ).fetchall()

        uids: set[int] = {aid}
        for r in (*inc_rows, *out_rows):
            uids.add(int(r["from_user_id"]))
            uids.add(int(r["to_user_id"]))
        usernames = self.resolve_usernames(uids)  # type: ignore[attr-defined]

        incoming = [self._format_friend_request(r, usernames) for r in inc_rows]
        outgoing = [self._format_friend_request(r, usernames) for r in out_rows]
        return {
            "incoming": incoming,
            "outgoing": outgoing,
            "pending_incoming_count": len(incoming),
        }

    def send_friend_request(
        self,
        actor_id: int,
        *,
        target_user_id: Optional[int] = None,
        target_username: Optional[str] = None,
        note: str = "",
    ) -> tuple[dict, int]:
        """发起好友申请；返回 `(response_body, http_status_code)`（201 新建 / 200 自动成友或幂等）。"""
        aid = int(actor_id)
        clean_note = (note or "").strip()
        if len(clean_note) > MAX_FRIEND_NOTE_LEN:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"附言长度不能超过 {MAX_FRIEND_NOTE_LEN} 个字符",
                status_code=400,
            )

        target = self._resolve_active_target(  # type: ignore[attr-defined]
            target_user_id=target_user_id, target_username=target_username
        )
        tid = int(target["user_id"])
        if tid == aid:
            raise ImError(ErrorCode.IM_INVALID_OPERATION, "不能添加自己为好友", status_code=400)

        usernames = self.resolve_usernames((aid, tid))  # type: ignore[attr-defined]
        actor_name = usernames.get(aid, DELETED_USER_NAME)
        target_name = target["username"]
        low, high = canonical_pair(aid, tid)
        now_ts = time.time()
        now_iso = _utc_iso_now()

        notify_calls: list[tuple[int, dict]] = []
        status_code = 201
        req_dict: dict
        friend_dict: Optional[dict] = None
        auto_accepted = False

        with self._write_tx() as conn:  # type: ignore[attr-defined]
            if self.is_friend(aid, tid, conn=conn):
                raise ImError(ErrorCode.IM_INVALID_OPERATION, "你们已经是好友了", status_code=400)

            # 1. 反向 pending 申请存在 → 原子自动成友
            rev = conn.execute(
                """
                SELECT * FROM im_friend_requests
                WHERE from_user_id = ? AND to_user_id = ? AND status = 'pending'
                """,
                (tid, aid),
            ).fetchone()
            if rev is not None:
                rev_id = str(rev["id"])
                conn.execute(
                    "UPDATE im_friend_requests SET status = 'accepted', handled_at = ?"
                    " WHERE id = ?",
                    (now_iso, rev_id),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO im_friendships (user_low_id, user_high_id, created_at)"
                    " VALUES (?, ?, ?)",
                    (low, high, now_iso),
                )
                updated_row = conn.execute(
                    "SELECT * FROM im_friend_requests WHERE id = ?", (rev_id,)
                ).fetchone()
                dm_id = self._dm_conv_id_map(conn, aid, (tid,)).get(tid)

                req_dict = self._format_friend_request(updated_row, usernames)
                friend_dict = {
                    "user_id": tid,
                    "username": target_name,
                    "created_at": now_iso,
                    "dm_conversation_id": dm_id,
                }
                auto_accepted = True
                status_code = 200
                notify_calls = [
                    (
                        tid,
                        {
                            "action": "request_accepted",
                            "request_id": rev_id,
                            "user_id": aid,
                            "username": actor_name,
                        },
                    ),
                    (
                        aid,
                        {
                            "action": "request_accepted",
                            "request_id": rev_id,
                            "user_id": tid,
                            "username": target_name,
                        },
                    ),
                ]
            else:
                # 2. 已有自己发出的 pending → 幂等返回 200
                dup = conn.execute(
                    """
                    SELECT * FROM im_friend_requests
                    WHERE from_user_id = ? AND to_user_id = ? AND status = 'pending'
                    """,
                    (aid, tid),
                ).fetchone()
                if dup is not None:
                    req_dict = self._format_friend_request(dup, usernames)
                    status_code = 200
                else:
                    # 3. 检查距上次被对方拒绝是否不足 60s
                    last_rej = conn.execute(
                        """
                        SELECT handled_at FROM im_friend_requests
                        WHERE from_user_id = ? AND to_user_id = ? AND status = 'rejected'
                        ORDER BY handled_at DESC, rowid DESC
                        LIMIT 1
                        """,
                        (aid, tid),
                    ).fetchone()
                    if last_rej is not None:
                        rej_ts = _parse_iso_ts(last_rej["handled_at"])
                        if rej_ts is not None:
                            elapsed = now_ts - rej_ts
                            if elapsed < FRIEND_REJECT_COOLDOWN_SECONDS:
                                retry_after = max(
                                    1, int(math.ceil(FRIEND_REJECT_COOLDOWN_SECONDS - elapsed))
                                )
                                raise ImRateLimitedError(
                                    retry_after=retry_after,
                                    detail="对方刚拒绝过您的申请，请稍后再试",
                                )

                    req_id = f"fr_{secrets.token_hex(8)}"
                    conn.execute(
                        """
                        INSERT INTO im_friend_requests (
                            id, from_user_id, to_user_id, note, status, created_at, handled_at
                        )
                        VALUES (?, ?, ?, ?, 'pending', ?, NULL)
                        """,
                        (req_id, aid, tid, clean_note, now_iso),
                    )
                    created_row = conn.execute(
                        "SELECT * FROM im_friend_requests WHERE id = ?", (req_id,)
                    ).fetchone()
                    req_dict = self._format_friend_request(created_row, usernames)
                    status_code = 201
                    notify_calls = [
                        (
                            tid,
                            {
                                "action": "request_received",
                                "request_id": req_id,
                                "user_id": aid,
                                "username": actor_name,
                            },
                        )
                    ]

        for uid, payload in notify_calls:
            _safe_notify((uid,), event_bus.IM_FRIEND_EVENT, payload)

        return (
            {
                "auto_accepted": auto_accepted,
                "request": req_dict,
                "friend": friend_dict,
            },
            status_code,
        )

    def accept_friend_request(self, actor_id: int, request_id: str) -> dict:
        aid = int(actor_id)
        now_iso = _utc_iso_now()

        with self._write_tx() as conn:  # type: ignore[attr-defined]
            row = conn.execute(
                "SELECT * FROM im_friend_requests WHERE id = ?", (request_id,)
            ).fetchone()
            if row is None:
                raise ImError(ErrorCode.IM_FRIEND_REQUEST_INVALID, "好友申请不存在", status_code=404)
            if int(row["to_user_id"]) != aid:
                raise ImError(ErrorCode.IM_ACCESS_DENIED, "无权处理他人的好友申请", status_code=403)
            if str(row["status"]) != "pending":
                raise ImError(ErrorCode.IM_FRIEND_REQUEST_INVALID, "好友申请已处理", status_code=400)

            from_uid = int(row["from_user_id"])
            requester = self.get_active_user(from_uid)  # type: ignore[attr-defined]
            if requester is None:
                raise ImError(
                    ErrorCode.IM_FRIEND_REQUEST_INVALID,
                    "申请方账号已禁用或已注销",
                    status_code=400,
                )

            low, high = canonical_pair(from_uid, aid)
            conn.execute(
                "UPDATE im_friend_requests SET status = 'accepted', handled_at = ? WHERE id = ?",
                (now_iso, request_id),
            )
            conn.execute(
                """
                UPDATE im_friend_requests
                SET status = 'accepted', handled_at = ?
                WHERE from_user_id = ? AND to_user_id = ? AND status = 'pending'
                """,
                (now_iso, aid, from_uid),
            )
            conn.execute(
                "INSERT OR IGNORE INTO im_friendships (user_low_id, user_high_id, created_at)"
                " VALUES (?, ?, ?)",
                (low, high, now_iso),
            )
            updated_row = conn.execute(
                "SELECT * FROM im_friend_requests WHERE id = ?", (request_id,)
            ).fetchone()
            dm_id = self._dm_conv_id_map(conn, aid, (from_uid,)).get(from_uid)

        usernames = self.resolve_usernames((from_uid, aid))  # type: ignore[attr-defined]
        actor_name = usernames.get(aid, DELETED_USER_NAME)
        from_name = requester["username"]

        _safe_notify(
            (from_uid,),
            event_bus.IM_FRIEND_EVENT,
            {
                "action": "request_accepted",
                "request_id": request_id,
                "user_id": aid,
                "username": actor_name,
            },
        )
        _safe_notify(
            (aid,),
            event_bus.IM_FRIEND_EVENT,
            {
                "action": "request_accepted",
                "request_id": request_id,
                "user_id": from_uid,
                "username": from_name,
            },
        )

        return {
            "request": self._format_friend_request(updated_row, usernames),
            "friend": {
                "user_id": from_uid,
                "username": from_name,
                "created_at": now_iso,
                "dm_conversation_id": dm_id,
            },
        }

    def reject_friend_request(self, actor_id: int, request_id: str) -> dict:
        aid = int(actor_id)
        now_iso = _utc_iso_now()

        with self._write_tx() as conn:  # type: ignore[attr-defined]
            row = conn.execute(
                "SELECT * FROM im_friend_requests WHERE id = ?", (request_id,)
            ).fetchone()
            if row is None:
                raise ImError(ErrorCode.IM_FRIEND_REQUEST_INVALID, "好友申请不存在", status_code=404)
            if int(row["to_user_id"]) != aid:
                raise ImError(ErrorCode.IM_ACCESS_DENIED, "无权处理他人的好友申请", status_code=403)
            if str(row["status"]) != "pending":
                raise ImError(ErrorCode.IM_FRIEND_REQUEST_INVALID, "好友申请已处理", status_code=400)

            from_uid = int(row["from_user_id"])
            conn.execute(
                "UPDATE im_friend_requests SET status = 'rejected', handled_at = ? WHERE id = ?",
                (now_iso, request_id),
            )
            updated_row = conn.execute(
                "SELECT * FROM im_friend_requests WHERE id = ?", (request_id,)
            ).fetchone()

        usernames = self.resolve_usernames((from_uid, aid))  # type: ignore[attr-defined]
        actor_name = usernames.get(aid, DELETED_USER_NAME)
        from_name = usernames.get(from_uid, DELETED_USER_NAME)

        _safe_notify(
            (from_uid,),
            event_bus.IM_FRIEND_EVENT,
            {
                "action": "request_rejected",
                "request_id": request_id,
                "user_id": aid,
                "username": actor_name,
            },
        )
        _safe_notify(
            (aid,),
            event_bus.IM_FRIEND_EVENT,
            {
                "action": "request_rejected",
                "request_id": request_id,
                "user_id": from_uid,
                "username": from_name,
            },
        )
        return {"request": self._format_friend_request(updated_row, usernames)}

    def delete_friend(self, actor_id: int, friend_user_id: int) -> dict:
        aid = int(actor_id)
        fid = int(friend_user_id)
        if aid == fid:
            return {"deleted": False, "friend_user_id": fid}

        low, high = canonical_pair(aid, fid)
        with self._write_tx() as conn:  # type: ignore[attr-defined]
            cur = conn.execute(
                "DELETE FROM im_friendships WHERE user_low_id = ? AND user_high_id = ?",
                (low, high),
            )
            deleted = cur.rowcount > 0

        if deleted:
            usernames = self.resolve_usernames((aid, fid))  # type: ignore[attr-defined]
            _safe_notify(
                (fid,),
                event_bus.IM_FRIEND_EVENT,
                {
                    "action": "friend_removed",
                    "user_id": aid,
                    "username": usernames.get(aid, DELETED_USER_NAME),
                },
            )
            _safe_notify(
                (aid,),
                event_bus.IM_FRIEND_EVENT,
                {
                    "action": "friend_removed",
                    "user_id": fid,
                    "username": usernames.get(fid, DELETED_USER_NAME),
                },
            )
        return {"deleted": deleted, "friend_user_id": fid}
