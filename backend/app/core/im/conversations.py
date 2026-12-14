"""三类会话（`dm` / `group` / 以 `knowledge.db` 为真值源的 `library_group`）Mixin。"""
from __future__ import annotations

import secrets
import sqlite3
from contextlib import closing
from typing import Iterable, Optional

from fastapi import HTTPException

from app.core import event_bus
from app.core.error_codes import ErrorCode
from app.core.im._common import (
    _VALID_CONV_TYPES,
    DELETED_USER_NAME,
    MAX_GROUP_INVITE_BATCH,
    MAX_GROUP_MEMBERS,
    MAX_GROUP_NAME_LEN,
    ImError,
    ImPrivacyBlockedError,
    _peer_from_pair_key,
    _safe_notify,
    _safe_rmtree_conv_dir,
    _utc_iso_now,
    dm_pair_key,
)
from app.core.library_access import resolve_library_access


class _ConversationsMixin:
    def list_active_member_ids(self, conv_id: str) -> list[int]:
        """查询会话全体活跃成员 ID（`library_group` 实时取自 `knowledge.db`；查询故障 fail-closed 返回空）。"""
        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            conv = conn.execute(
                "SELECT id, type, library_id FROM im_conversations WHERE id = ?",
                (conv_id,),
            ).fetchone()
            if conv is None:
                return []
            if conv["type"] == "library_group" and conv["library_id"]:
                live, ok = self._query_library_live_state_ro(str(conv["library_id"]))  # type: ignore[attr-defined]
                if not ok:
                    return []
                if live is not None:
                    return sorted(live["member_ids"])
            return [
                int(r["user_id"])
                for r in conn.execute(
                    "SELECT user_id FROM im_members WHERE conversation_id = ? ORDER BY user_id ASC",
                    (conv_id,),
                ).fetchall()
            ]

    def _prune_stale_library_members(
        self, conn: sqlite3.Connection, conv_id: str, live_member_ids: set[int]
    ) -> None:
        """在当前写事务内清理不再属于活跃知识库的失效 `im_members` 游标行（零回调单向收敛）。"""
        existing_uids = {
            int(r["user_id"])
            for r in conn.execute(
                "SELECT user_id FROM im_members WHERE conversation_id = ?",
                (conv_id,),
            ).fetchall()
        }
        stale = sorted(existing_uids - live_member_ids)
        for i in range(0, len(stale), 500):
            batch = stale[i : i + 500]
            marks = ",".join("?" * len(batch))
            conn.execute(
                f"DELETE FROM im_members WHERE conversation_id = ? AND user_id IN ({marks})",
                (conv_id, *batch),
            )

    def _format_conversation(
        self,
        conv: dict | sqlite3.Row,
        *,
        actor_id: int,
        my_role: str,
        last_read_seq: int,
        last_mention_seq: int,
        member_count: int,
        usernames: dict[int, str],
        live_library_name: Optional[str] = None,
        live_owner_id: Optional[int] = None,
    ) -> dict:
        ctype = str(conv["type"])
        last_seq = int(conv["last_seq"] or 0)
        read_seq = int(last_read_seq or 0)
        mention_seq = int(last_mention_seq or 0)
        unread_count = max(0, last_seq - read_seq)
        has_unread_mention = mention_seq > read_seq

        peer_user_id: Optional[int] = None
        peer_username: Optional[str] = None
        if ctype == "dm":
            peer_user_id = _peer_from_pair_key(conv["dm_pair_key"], actor_id)
            peer_username = (
                usernames.get(peer_user_id, DELETED_USER_NAME)
                if peer_user_id is not None
                else DELETED_USER_NAME
            )
            display_name = peer_username
        elif ctype == "library_group":
            display_name = (
                live_library_name if live_library_name is not None else str(conv["name"] or "")
            )
        else:
            display_name = str(conv["name"] or "")

        last_sender_id = (
            int(conv["last_sender_id"]) if conv["last_sender_id"] is not None else None
        )
        last_sender_name = (
            usernames.get(last_sender_id, DELETED_USER_NAME)
            if last_sender_id is not None
            else None
        )
        owner_id = (
            int(live_owner_id)
            if live_owner_id is not None
            else (int(conv["owner_id"]) if conv["owner_id"] is not None else None)
        )

        return {
            "id": str(conv["id"]),
            "type": ctype,
            "name": live_library_name if live_library_name is not None else str(conv["name"] or ""),
            "display_name": display_name,
            "owner_id": owner_id,
            "library_id": str(conv["library_id"]) if conv["library_id"] is not None else None,
            "archived": bool(conv["archived"]),
            "peer_user_id": peer_user_id,
            "peer_username": peer_username,
            "my_role": my_role,
            "member_count": int(member_count),
            "last_seq": last_seq,
            "last_read_seq": read_seq,
            "unread_count": unread_count,
            "last_mention_seq": mention_seq,
            "has_unread_mention": has_unread_mention,
            "last_message_at": conv["last_message_at"],
            "last_message_preview": str(conv["last_message_preview"] or ""),
            "last_sender_id": last_sender_id,
            "last_sender_name": last_sender_name,
            "created_at": str(conv["created_at"] or ""),
            "updated_at": str(conv["updated_at"] or ""),
        }

    def _format_members(
        self,
        conn: sqlite3.Connection,
        actor_id: int,
        raw_members: list[dict],
    ) -> list[dict]:
        member_uids = [int(m["user_id"]) for m in raw_members]
        usernames = self.resolve_usernames(member_uids)  # type: ignore[attr-defined]
        friend_ids = self._batch_friend_ids(conn, actor_id, member_uids)  # type: ignore[attr-defined]
        return [
            {
                "user_id": int(m["user_id"]),
                "username": usernames.get(int(m["user_id"]), DELETED_USER_NAME),
                "role": str(m["role"]),
                "joined_at": str(m["joined_at"] or ""),
                "is_friend": int(m["user_id"]) in friend_ids,
            }
            for m in raw_members
        ]

    def _load_im_members_raw(self, conn: sqlite3.Connection, conv_id: str) -> list[dict]:
        rows = conn.execute(
            """
            SELECT user_id, role, joined_at
            FROM im_members
            WHERE conversation_id = ?
            ORDER BY CASE WHEN role = 'owner' THEN 0 ELSE 1 END, joined_at ASC, user_id ASC
            """,
            (conv_id,),
        ).fetchall()
        return [
            {
                "user_id": int(r["user_id"]),
                "role": str(r["role"]),
                "joined_at": str(r["joined_at"] or ""),
            }
            for r in rows
        ]

    # ──────────────────────────────────────────────────────────────
    #  10. 会话列表（含读期 library_group 自动对齐与惰性清理）
    # ──────────────────────────────────────────────────────────────

    def list_conversations(self, actor_id: int, *, conv_type: str = "all") -> dict:
        if conv_type not in _VALID_CONV_TYPES:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"无效的会话类型筛选：{conv_type}",
                status_code=400,
            )

        aid = int(actor_id)
        # 1. 只读查询 knowledge.db；返回 None 表示瞬态不可用（绝不归档且对 library_group fail-closed）
        active_libs = self._query_user_libraries_ro(aid)  # type: ignore[attr-defined]
        kg_available = active_libs is not None
        active_libs_map = active_libs if active_libs is not None else {}

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            actor_lg_rows = conn.execute(
                """
                SELECT c.*, m.role AS member_role, m.last_read_seq, m.last_mention_seq
                FROM im_conversations c
                JOIN im_members m ON m.conversation_id = c.id
                WHERE m.user_id = ? AND c.type = 'library_group'
                """,
                (aid,),
            ).fetchall()

            existing_by_lib: dict[str, sqlite3.Row] = {}
            if active_libs_map:
                lib_ids = list(active_libs_map.keys())
                for i in range(0, len(lib_ids), 500):
                    batch = lib_ids[i : i + 500]
                    marks = ",".join("?" * len(batch))
                    for r in conn.execute(
                        f"SELECT * FROM im_conversations"
                        f" WHERE type = 'library_group' AND library_id IN ({marks})",
                        batch,
                    ).fetchall():
                        existing_by_lib[str(r["library_id"])] = r

            actor_lg_lib_ids = {str(r["library_id"]) for r in actor_lg_rows if r["library_id"]}
            missing_from_active = (
                [
                    str(r["library_id"])
                    for r in actor_lg_rows
                    if r["library_id"] and str(r["library_id"]) not in active_libs_map
                ]
                if kg_available
                else []
            )

            still_existing_libs: Optional[set[str]] = (
                self._query_existing_library_ids_ro(missing_from_active)  # type: ignore[attr-defined]
                if (kg_available and missing_from_active)
                else (set() if kg_available else None)
            )
            existence_verified = still_existing_libs is not None
            still_existing_set = still_existing_libs if still_existing_libs is not None else set()

            # 仅当 knowledge.db 明确确认库已删时才归档；确认库仍在但 actor 已移出时惰性删除其 im_members
            deleted_conv_ids_to_archive = (
                [
                    str(r["id"])
                    for r in actor_lg_rows
                    if r["library_id"]
                    and str(r["library_id"]) not in active_libs_map
                    and str(r["library_id"]) not in still_existing_set
                    and not r["archived"]
                ]
                if existence_verified
                else []
            )
            stale_self_conv_ids = (
                [
                    str(r["id"])
                    for r in actor_lg_rows
                    if r["library_id"]
                    and str(r["library_id"]) not in active_libs_map
                    and str(r["library_id"]) in still_existing_set
                ]
                if existence_verified
                else []
            )

            libs_to_create = (
                [
                    lib
                    for lid, lib in active_libs_map.items()
                    if lid not in existing_by_lib and lib["member_count"] >= 2
                ]
                if kg_available
                else []
            )
            libs_needing_cursor = (
                [
                    (str(existing_by_lib[lid]["id"]), active_libs_map[lid])
                    for lid in active_libs_map
                    if lid in existing_by_lib and lid not in actor_lg_lib_ids
                ]
                if kg_available
                else []
            )
            libs_needing_name_sync = (
                [
                    (str(existing_by_lib[lid]["id"]), active_libs_map[lid])
                    for lid in active_libs_map
                    if lid in existing_by_lib
                    and (
                        str(existing_by_lib[lid]["name"] or "") != active_libs_map[lid]["name"]
                        or existing_by_lib[lid]["owner_id"] != active_libs_map[lid]["owner_id"]
                    )
                ]
                if kg_available
                else []
            )

            if (
                libs_to_create
                or libs_needing_cursor
                or libs_needing_name_sync
                or deleted_conv_ids_to_archive
                or stale_self_conv_ids
            ):
                now_iso = _utc_iso_now()
                with self._write_tx(conn):  # type: ignore[attr-defined]
                    for lib in libs_to_create:
                        new_id = f"conv_{secrets.token_hex(8)}"
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO im_conversations (
                                id, type, name, owner_id, dm_pair_key, library_id,
                                archived, last_seq, last_message_at, last_message_preview,
                                last_sender_id, created_at, updated_at
                            )
                            VALUES (?, 'library_group', ?, ?, NULL, ?, 0, 0, NULL, '', NULL, ?, ?)
                            """,
                            (new_id, lib["name"], lib["owner_id"], lib["id"], now_iso, now_iso),
                        )
                        conv_row = conn.execute(
                            "SELECT id FROM im_conversations WHERE library_id = ?",
                            (lib["id"],),
                        ).fetchone()
                        if conv_row is not None:
                            cid_created = str(conv_row["id"])
                            role = "owner" if lib["owner_id"] == aid else "member"
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO im_members (
                                    conversation_id, user_id, role,
                                    last_read_seq, last_mention_seq, joined_at
                                )
                                VALUES (
                                    ?, ?, ?,
                                    COALESCE((SELECT last_seq FROM im_conversations WHERE id = ?), 0),
                                    0, ?
                                )
                                """,
                                (cid_created, aid, role, cid_created, now_iso),
                            )

                    for cid_existing, lib in libs_needing_cursor:
                        role = "owner" if lib["owner_id"] == aid else "member"
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO im_members (
                                conversation_id, user_id, role,
                                last_read_seq, last_mention_seq, joined_at
                            )
                            VALUES (
                                ?, ?, ?,
                                COALESCE((SELECT last_seq FROM im_conversations WHERE id = ?), 0),
                                0, ?
                            )
                            """,
                            (cid_existing, aid, role, cid_existing, now_iso),
                        )

                    for cid_sync, lib in libs_needing_name_sync:
                        conn.execute(
                            "UPDATE im_conversations SET name = ?, owner_id = ? WHERE id = ?",
                            (lib["name"], lib["owner_id"], cid_sync),
                        )

                    for cid_arch in deleted_conv_ids_to_archive:
                        conn.execute(
                            "UPDATE im_conversations SET archived = 1, updated_at = ?"
                            " WHERE id = ? AND archived = 0",
                            (now_iso, cid_arch),
                        )

                    for cid_stale in stale_self_conv_ids:
                        conn.execute(
                            "DELETE FROM im_members WHERE conversation_id = ? AND user_id = ?",
                            (cid_stale, aid),
                        )

            rows = conn.execute(
                """
                SELECT c.*, m.role AS member_role, m.last_read_seq, m.last_mention_seq
                FROM im_conversations c
                JOIN im_members m ON m.conversation_id = c.id
                WHERE m.user_id = ?
                ORDER BY COALESCE(c.last_message_at, c.updated_at) DESC, c.id DESC
                """,
                (aid,),
            ).fetchall()

            accessible_rows: list[sqlite3.Row] = []
            for r in rows:
                if r["type"] == "library_group":
                    # knowledge.db 瞬态不可用时 fail-closed 隐藏未验证的 library_group
                    if not kg_available:
                        continue
                    lid = str(r["library_id"] or "")
                    if lid and lid not in active_libs_map:
                        if not existence_verified or lid in still_existing_set:
                            continue
                accessible_rows.append(r)

            conv_ids = [str(r["id"]) for r in accessible_rows]
            member_counts: dict[str, int] = {}
            for i in range(0, len(conv_ids), 500):
                batch = conv_ids[i : i + 500]
                marks = ",".join("?" * len(batch))
                for mr in conn.execute(
                    f"SELECT conversation_id, COUNT(*) AS cnt FROM im_members"
                    f" WHERE conversation_id IN ({marks}) GROUP BY conversation_id",
                    batch,
                ).fetchall():
                    member_counts[str(mr["conversation_id"])] = int(mr["cnt"] or 0)

            pending_fr_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM im_friend_requests"
                    " WHERE to_user_id = ? AND status = 'pending'",
                    (aid,),
                ).fetchone()[0]
                or 0
            )

        uids_to_resolve: set[int] = set()
        for r in accessible_rows:
            if r["type"] == "dm":
                peer_id = _peer_from_pair_key(r["dm_pair_key"], aid)
                if peer_id is not None:
                    uids_to_resolve.add(peer_id)
            if r["last_sender_id"] is not None:
                uids_to_resolve.add(int(r["last_sender_id"]))
        usernames = self.resolve_usernames(uids_to_resolve)  # type: ignore[attr-defined]

        all_dtos: list[dict] = []
        for r in accessible_rows:
            cid = str(r["id"])
            ctype = str(r["type"])
            live_name: Optional[str] = None
            live_owner: Optional[int] = None
            my_role = str(r["member_role"])
            m_count = member_counts.get(cid, 0)

            if ctype == "library_group":
                lid = str(r["library_id"] or "")
                live = active_libs_map.get(lid)
                if live is not None:
                    live_name = live["name"]
                    live_owner = live["owner_id"]
                    my_role = "owner" if live["owner_id"] == aid else "member"
                    m_count = live["member_count"]

            all_dtos.append(
                self._format_conversation(
                    r,
                    actor_id=aid,
                    my_role=my_role,
                    last_read_seq=int(r["last_read_seq"] or 0),
                    last_mention_seq=int(r["last_mention_seq"] or 0),
                    member_count=m_count,
                    usernames=usernames,
                    live_library_name=live_name,
                    live_owner_id=live_owner,
                )
            )

        total_unread_count = sum(d["unread_count"] for d in all_dtos)
        filtered = (
            all_dtos
            if conv_type == "all"
            else [d for d in all_dtos if d["type"] == conv_type]
        )
        return {
            "current_user_id": aid,
            "items": filtered,
            "total_unread_count": total_unread_count,
            "pending_friend_requests": pending_fr_count,
        }

    # ──────────────────────────────────────────────────────────────
    #  11. DM 私聊
    # ──────────────────────────────────────────────────────────────

    def open_dm(
        self,
        actor_id: int,
        *,
        target_user_id: Optional[int] = None,
        target_username: Optional[str] = None,
    ) -> tuple[dict, bool]:
        """幂等创建/打开 1v1 DM；返回 `(conversation_dto, created)`。"""
        aid = int(actor_id)
        target = self._resolve_active_target(  # type: ignore[attr-defined]
            target_user_id=target_user_id, target_username=target_username
        )
        tid = int(target["user_id"])
        if tid == aid:
            raise ImError(ErrorCode.IM_INVALID_OPERATION, "不能与自己发起私聊", status_code=400)

        pair_key = dm_pair_key(aid, tid)
        now_iso = _utc_iso_now()
        created = False

        with self._write_tx() as conn:  # type: ignore[attr-defined]
            existing = conn.execute(
                "SELECT * FROM im_conversations WHERE dm_pair_key = ?", (pair_key,)
            ).fetchone()
            if existing is not None:
                cid = str(existing["id"])
                conn.execute(
                    """
                    INSERT OR IGNORE INTO im_members (
                        conversation_id, user_id, role,
                        last_read_seq, last_mention_seq, joined_at
                    )
                    VALUES (?, ?, 'member', ?, 0, ?)
                    """,
                    (cid, aid, int(existing["last_seq"] or 0), now_iso),
                )
                mem = conn.execute(
                    "SELECT role, last_read_seq, last_mention_seq FROM im_members"
                    " WHERE conversation_id = ? AND user_id = ?",
                    (cid, aid),
                ).fetchone()
                m_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM im_members WHERE conversation_id = ?", (cid,)
                    ).fetchone()[0]
                    or 0
                )
                conv_row = existing
            else:
                if not self.is_friend(aid, tid, conn=conn):  # type: ignore[attr-defined]
                    allow_dm, _ = self._batch_settings_map(conn, (tid,))[tid]  # type: ignore[attr-defined]
                    if not allow_dm:
                        raise ImPrivacyBlockedError(
                            ErrorCode.IM_STRANGER_DM_BLOCKED,
                            blocked_users=[{"user_id": tid, "username": target["username"]}],
                            detail=f"用户 {target['username']} 已关闭陌生人私聊",
                        )

                cid = f"conv_{secrets.token_hex(8)}"
                conn.execute(
                    """
                    INSERT INTO im_conversations (
                        id, type, name, owner_id, dm_pair_key, library_id,
                        archived, last_seq, last_message_at, last_message_preview,
                        last_sender_id, created_at, updated_at
                    )
                    VALUES (?, 'dm', '', NULL, ?, NULL, 0, 0, NULL, '', NULL, ?, ?)
                    """,
                    (cid, pair_key, now_iso, now_iso),
                )
                conn.execute(
                    """
                    INSERT INTO im_members (
                        conversation_id, user_id, role,
                        last_read_seq, last_mention_seq, joined_at
                    )
                    VALUES (?, ?, 'member', 0, 0, ?), (?, ?, 'member', 0, 0, ?)
                    """,
                    (cid, aid, now_iso, cid, tid, now_iso),
                )
                conv_row = conn.execute(
                    "SELECT * FROM im_conversations WHERE id = ?", (cid,)
                ).fetchone()
                mem = {"role": "member", "last_read_seq": 0, "last_mention_seq": 0}
                m_count = 2
                created = True

        uids = {aid, tid}
        if conv_row["last_sender_id"] is not None:
            uids.add(int(conv_row["last_sender_id"]))
        usernames = self.resolve_usernames(uids)  # type: ignore[attr-defined]
        dto = self._format_conversation(
            conv_row,
            actor_id=aid,
            my_role=str(mem["role"]),
            last_read_seq=int(mem["last_read_seq"] or 0),
            last_mention_seq=int(mem["last_mention_seq"] or 0),
            member_count=m_count,
            usernames=usernames,
        )

        if created:
            _safe_notify(
                (tid,),
                event_bus.IM_CONVERSATION_UPDATED,
                {"action": "created", "conversation_id": dto["id"]},
            )
        return dto, created

    # ──────────────────────────────────────────────────────────────
    #  12. 创建自建群
    # ──────────────────────────────────────────────────────────────

    def create_group(
        self,
        actor_id: int,
        *,
        name: str,
        member_user_ids: Iterable[int] = (),
        member_usernames: Iterable[str] = (),
    ) -> dict:
        aid = int(actor_id)
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > MAX_GROUP_NAME_LEN:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"群名称长度应为 1..{MAX_GROUP_NAME_LEN} 个字符",
                status_code=400,
            )

        raw_ids = list(member_user_ids)
        raw_names = list(member_usernames)
        if len(raw_ids) + len(raw_names) > MAX_GROUP_MEMBERS:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"单次受邀人数不能超过 {MAX_GROUP_INVITE_BATCH} 人",
                status_code=400,
            )

        resolved = self._resolve_active_users_batch(  # type: ignore[attr-defined]
            user_ids=raw_ids, usernames=raw_names
        )
        invitees = [u for u in resolved if int(u["user_id"]) != aid]
        if len(invitees) > MAX_GROUP_INVITE_BATCH or 1 + len(invitees) > MAX_GROUP_MEMBERS:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"单次受邀人数上限 {MAX_GROUP_INVITE_BATCH}，群总人数上限 {MAX_GROUP_MEMBERS}",
                status_code=400,
            )

        now_iso = _utc_iso_now()
        cid = f"conv_{secrets.token_hex(8)}"

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            with self._write_tx(conn):  # type: ignore[attr-defined]
                invitee_ids = [int(u["user_id"]) for u in invitees]
                if invitee_ids:
                    friend_ids = self._batch_friend_ids(conn, aid, invitee_ids)  # type: ignore[attr-defined]
                    settings_map = self._batch_settings_map(conn, invitee_ids)  # type: ignore[attr-defined]
                    blocked = [
                        {"user_id": int(u["user_id"]), "username": u["username"]}
                        for u in invitees
                        if int(u["user_id"]) not in friend_ids
                        and not settings_map.get(int(u["user_id"]), (True, True))[1]
                    ]
                    if blocked:
                        raise ImPrivacyBlockedError(
                            ErrorCode.IM_STRANGER_GROUP_BLOCKED,
                            blocked_users=blocked,
                            detail="部分受邀用户已关闭陌生人拉群",
                        )

                conn.execute(
                    """
                    INSERT INTO im_conversations (
                        id, type, name, owner_id, dm_pair_key, library_id,
                        archived, last_seq, last_message_at, last_message_preview,
                        last_sender_id, created_at, updated_at
                    )
                    VALUES (?, 'group', ?, ?, NULL, NULL, 0, 0, NULL, '', NULL, ?, ?)
                    """,
                    (cid, clean_name, aid, now_iso, now_iso),
                )
                conn.execute(
                    """
                    INSERT INTO im_members (
                        conversation_id, user_id, role,
                        last_read_seq, last_mention_seq, joined_at
                    )
                    VALUES (?, ?, 'owner', 0, 0, ?)
                    """,
                    (cid, aid, now_iso),
                )
                for u in invitees:
                    conn.execute(
                        """
                        INSERT INTO im_members (
                            conversation_id, user_id, role,
                            last_read_seq, last_mention_seq, joined_at
                        )
                        VALUES (?, ?, 'member', 0, 0, ?)
                        """,
                        (cid, int(u["user_id"]), now_iso),
                    )
                conv_row = conn.execute(
                    "SELECT * FROM im_conversations WHERE id = ?", (cid,)
                ).fetchone()
                raw_members = self._load_im_members_raw(conn, cid)

            members_dto = self._format_members(conn, aid, raw_members)

        all_member_ids = [int(m["user_id"]) for m in members_dto]
        conv_dto = self._format_conversation(
            conv_row,
            actor_id=aid,
            my_role="owner",
            last_read_seq=0,
            last_mention_seq=0,
            member_count=len(members_dto),
            usernames={},
        )
        _safe_notify(
            all_member_ids,
            event_bus.IM_CONVERSATION_UPDATED,
            {"action": "created", "conversation_id": cid},
        )
        return {"conversation": conv_dto, "members": members_dto}

    # ──────────────────────────────────────────────────────────────
    #  13. 开启/获取知识库协作群
    # ──────────────────────────────────────────────────────────────

    def open_library_group(self, actor_id: int, library_id: str) -> dict:
        """幂等获取/创建知识库唯一协作群（实时经 `resolve_library_access` 鉴权，拒绝 `public_viewer`）。"""
        aid = int(actor_id)
        try:
            ctx = resolve_library_access(
                actor_id=aid,
                library_id=library_id,
                action="read",
                required=True,
                store=self.lib_store,  # type: ignore[attr-defined]
            )
        except HTTPException as exc:
            status_code = exc.status_code if exc.status_code in (403, 404) else 403
            raise ImError(
                ErrorCode.IM_ACCESS_DENIED,
                detail=str(exc.detail),
                status_code=status_code,
            ) from exc

        if ctx.role == "public_viewer" or ctx.library is None or ctx.library_id is None:
            raise ImError(
                ErrorCode.IM_ACCESS_DENIED,
                detail="公开访客不可进入知识库协作群",
                status_code=403,
            )

        lib_id = ctx.library_id
        lib_name = str(ctx.library.get("name") or "")
        owner_id = int(ctx.owner_id)
        now_iso = _utc_iso_now()
        my_role = "owner" if aid == owner_id else "member"

        live, live_ok = self._query_library_live_state_ro(lib_id)  # type: ignore[attr-defined]
        if not live_ok:
            raise ImError(
                ErrorCode.COMM_SERVICE_UNAVAIL,
                "知识库服务暂时不可用，请稍后重试",
                status_code=503,
            )

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            with self._write_tx(conn):  # type: ignore[attr-defined]
                existing = conn.execute(
                    "SELECT * FROM im_conversations WHERE library_id = ?", (lib_id,)
                ).fetchone()
                if existing is None:
                    new_id = f"conv_{secrets.token_hex(8)}"
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO im_conversations (
                            id, type, name, owner_id, dm_pair_key, library_id,
                            archived, last_seq, last_message_at, last_message_preview,
                            last_sender_id, created_at, updated_at
                        )
                        VALUES (?, 'library_group', ?, ?, NULL, ?, 0, 0, NULL, '', NULL, ?, ?)
                        """,
                        (new_id, lib_name, owner_id, lib_id, now_iso, now_iso),
                    )
                    existing = conn.execute(
                        "SELECT * FROM im_conversations WHERE library_id = ?", (lib_id,)
                    ).fetchone()
                elif str(existing["name"] or "") != lib_name or existing["owner_id"] != owner_id:
                    conn.execute(
                        "UPDATE im_conversations SET name = ?, owner_id = ? WHERE id = ?",
                        (lib_name, owner_id, existing["id"]),
                    )
                    existing = conn.execute(
                        "SELECT * FROM im_conversations WHERE id = ?", (existing["id"],)
                    ).fetchone()

                cid = str(existing["id"])
                conn.execute(
                    """
                    INSERT OR IGNORE INTO im_members (
                        conversation_id, user_id, role,
                        last_read_seq, last_mention_seq, joined_at
                    )
                    VALUES (
                        ?, ?, ?,
                        COALESCE((SELECT last_seq FROM im_conversations WHERE id = ?), 0),
                        0, ?
                    )
                    """,
                    (cid, aid, my_role, cid, now_iso),
                )
                if live is not None:
                    self._prune_stale_library_members(conn, cid, live["member_ids"])

                mem = conn.execute(
                    "SELECT last_read_seq, last_mention_seq FROM im_members"
                    " WHERE conversation_id = ? AND user_id = ?",
                    (cid, aid),
                ).fetchone()

            raw_members = live["members"] if live is not None else self._load_im_members_raw(conn, cid)
            members_dto = self._format_members(conn, aid, raw_members)

        usernames = (
            self.resolve_usernames((int(existing["last_sender_id"]),))  # type: ignore[attr-defined]
            if existing["last_sender_id"] is not None
            else {}
        )
        conv_dto = self._format_conversation(
            existing,
            actor_id=aid,
            my_role=my_role,
            last_read_seq=(
                int(mem["last_read_seq"] or 0) if mem is not None else int(existing["last_seq"] or 0)
            ),
            last_mention_seq=int(mem["last_mention_seq"] or 0) if mem is not None else 0,
            member_count=len(members_dto),
            usernames=usernames,
            live_library_name=live["name"] if live is not None else lib_name,
            live_owner_id=owner_id,
        )
        return {"conversation": conv_dto, "members": members_dto}

    # ──────────────────────────────────────────────────────────────
    #  14. 会话详情（library_group 瞬态故障 fail-closed + 惰性清理）
    # ──────────────────────────────────────────────────────────────

    def get_conversation_detail(self, actor_id: int, conv_id: str) -> dict:
        aid = int(actor_id)
        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            conv = conn.execute(
                "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            if conv is None:
                raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)

            ctype = str(conv["type"])
            live_name: Optional[str] = None
            live_owner: Optional[int] = None

            if ctype == "library_group":
                lid = str(conv["library_id"] or "")
                live, ok = self._query_library_live_state_ro(lid) if lid else (None, False)  # type: ignore[attr-defined]
                if not ok:
                    # 绝不误标 archived = 1，直接 fail-closed 返回 503
                    raise ImError(
                        ErrorCode.COMM_SERVICE_UNAVAIL,
                        "知识库服务暂时不可用，请稍后重试",
                        status_code=503,
                    )

                if live is not None:
                    if aid not in live["member_ids"]:
                        # 惰性清理当前用户残留游标后再 403，确保删库后不会重新获得只读访问权
                        has_stale = conn.execute(
                            "SELECT 1 FROM im_members WHERE conversation_id = ? AND user_id = ?",
                            (conv_id, aid),
                        ).fetchone()
                        if has_stale is not None:
                            with self._write_tx(conn):  # type: ignore[attr-defined]
                                conn.execute(
                                    "DELETE FROM im_members WHERE conversation_id = ? AND user_id = ?",
                                    (conv_id, aid),
                                )
                        raise ImError(
                            ErrorCode.IM_ACCESS_DENIED, "无权访问该知识库协作群", status_code=403
                        )

                    live_name = live["name"]
                    live_owner = live["owner_id"]
                    my_role = "owner" if aid == live_owner else "member"

                    mem = conn.execute(
                        "SELECT last_read_seq, last_mention_seq FROM im_members"
                        " WHERE conversation_id = ? AND user_id = ?",
                        (conv_id, aid),
                    ).fetchone()
                    existing_uids = {
                        int(r["user_id"])
                        for r in conn.execute(
                            "SELECT user_id FROM im_members WHERE conversation_id = ?",
                            (conv_id,),
                        ).fetchall()
                    }
                    has_stale_members = bool(existing_uids - live["member_ids"])
                    need_name_sync = (
                        str(conv["name"] or "") != live_name or conv["owner_id"] != live_owner
                    )
                    if mem is None or need_name_sync or has_stale_members:
                        now_iso = _utc_iso_now()
                        with self._write_tx(conn):  # type: ignore[attr-defined]
                            if mem is None:
                                conn.execute(
                                    """
                                    INSERT OR IGNORE INTO im_members (
                                        conversation_id, user_id, role,
                                        last_read_seq, last_mention_seq, joined_at
                                    )
                                    VALUES (
                                        ?, ?, ?,
                                        COALESCE((SELECT last_seq FROM im_conversations WHERE id = ?), 0),
                                        0, ?
                                    )
                                    """,
                                    (conv_id, aid, my_role, conv_id, now_iso),
                                )
                            if need_name_sync:
                                conn.execute(
                                    "UPDATE im_conversations SET name = ?, owner_id = ? WHERE id = ?",
                                    (live_name, live_owner, conv_id),
                                )
                            if has_stale_members:
                                self._prune_stale_library_members(conn, conv_id, live["member_ids"])
                        conv = conn.execute(
                            "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
                        ).fetchone()
                        mem = conn.execute(
                            "SELECT last_read_seq, last_mention_seq FROM im_members"
                            " WHERE conversation_id = ? AND user_id = ?",
                            (conv_id, aid),
                        ).fetchone()

                    raw_members = live["members"]
                else:
                    # knowledge.db 明确确认库已删 → 归档并回落 im_members 鉴权（只读历史）
                    mem = conn.execute(
                        "SELECT role, last_read_seq, last_mention_seq FROM im_members"
                        " WHERE conversation_id = ? AND user_id = ?",
                        (conv_id, aid),
                    ).fetchone()
                    if mem is None:
                        raise ImError(ErrorCode.IM_ACCESS_DENIED, "无权访问该会话", status_code=403)
                    if not conv["archived"]:
                        now_iso = _utc_iso_now()
                        with self._write_tx(conn):  # type: ignore[attr-defined]
                            conn.execute(
                                "UPDATE im_conversations SET archived = 1, updated_at = ?"
                                " WHERE id = ? AND archived = 0",
                                (now_iso, conv_id),
                            )
                        conv = conn.execute(
                            "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
                        ).fetchone()
                    my_role = str(mem["role"])
                    raw_members = self._load_im_members_raw(conn, conv_id)
            else:
                mem = conn.execute(
                    "SELECT role, last_read_seq, last_mention_seq FROM im_members"
                    " WHERE conversation_id = ? AND user_id = ?",
                    (conv_id, aid),
                ).fetchone()
                if mem is None:
                    raise ImError(ErrorCode.IM_ACCESS_DENIED, "无权访问该会话", status_code=403)
                my_role = str(mem["role"])
                raw_members = self._load_im_members_raw(conn, conv_id)

            members_dto = self._format_members(conn, aid, raw_members)

        uids_for_conv: set[int] = set()
        if ctype == "dm":
            peer_id = _peer_from_pair_key(conv["dm_pair_key"], aid)
            if peer_id is not None:
                uids_for_conv.add(peer_id)
        if conv["last_sender_id"] is not None:
            uids_for_conv.add(int(conv["last_sender_id"]))
        usernames = self.resolve_usernames(uids_for_conv)  # type: ignore[attr-defined]

        conv_dto = self._format_conversation(
            conv,
            actor_id=aid,
            my_role=my_role,
            last_read_seq=int(mem["last_read_seq"] or 0) if mem is not None else 0,
            last_mention_seq=int(mem["last_mention_seq"] or 0) if mem is not None else 0,
            member_count=len(members_dto),
            usernames=usernames,
            live_library_name=live_name,
            live_owner_id=live_owner,
        )
        return {"conversation": conv_dto, "members": members_dto}

    # ──────────────────────────────────────────────────────────────
    #  15-18. 自建群管理（改名 / 拉人 / 退群或踢人 / 解散）
    # ──────────────────────────────────────────────────────────────

    def rename_group(self, actor_id: int, conv_id: str, *, name: str) -> dict:
        aid = int(actor_id)
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > MAX_GROUP_NAME_LEN:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"群名称长度应为 1..{MAX_GROUP_NAME_LEN} 个字符",
                status_code=400,
            )

        now_iso = _utc_iso_now()
        with self._write_tx() as conn:  # type: ignore[attr-defined]
            conv = conn.execute(
                "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            if conv is None:
                raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)
            if str(conv["type"]) != "group":
                raise ImError(ErrorCode.IM_INVALID_OPERATION, "仅自建群支持修改群名称", status_code=400)
            if conv["archived"]:
                raise ImError(ErrorCode.IM_INVALID_OPERATION, "已归档会话不可修改", status_code=400)
            mem = conn.execute(
                "SELECT role, last_read_seq, last_mention_seq FROM im_members"
                " WHERE conversation_id = ? AND user_id = ?",
                (conv_id, aid),
            ).fetchone()
            if mem is None or str(mem["role"]) != "owner":
                raise ImError(ErrorCode.IM_ACCESS_DENIED, "仅群主可修改群名称", status_code=403)

            conn.execute(
                "UPDATE im_conversations SET name = ?, updated_at = ? WHERE id = ?",
                (clean_name, now_iso, conv_id),
            )
            updated = conn.execute(
                "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            member_ids = [
                int(r["user_id"])
                for r in conn.execute(
                    "SELECT user_id FROM im_members WHERE conversation_id = ?", (conv_id,)
                ).fetchall()
            ]

        usernames = (
            self.resolve_usernames((int(updated["last_sender_id"]),))  # type: ignore[attr-defined]
            if updated["last_sender_id"] is not None
            else {}
        )
        conv_dto = self._format_conversation(
            updated,
            actor_id=aid,
            my_role="owner",
            last_read_seq=int(mem["last_read_seq"] or 0),
            last_mention_seq=int(mem["last_mention_seq"] or 0),
            member_count=len(member_ids),
            usernames=usernames,
        )
        _safe_notify(
            member_ids,
            event_bus.IM_CONVERSATION_UPDATED,
            {"action": "renamed", "conversation_id": conv_id},
        )
        return {"conversation": conv_dto}

    def add_group_members(
        self,
        actor_id: int,
        conv_id: str,
        *,
        user_ids: Iterable[int] = (),
        usernames: Iterable[str] = (),
    ) -> dict:
        aid = int(actor_id)
        raw_ids = list(user_ids)
        raw_names = list(usernames)
        if not raw_ids and not raw_names:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION, "请至少指定一位要邀请的用户", status_code=400
            )
        if len(raw_ids) + len(raw_names) > MAX_GROUP_MEMBERS:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"单次受邀人数不能超过 {MAX_GROUP_INVITE_BATCH} 人",
                status_code=400,
            )

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            conv_check = conn.execute(
                "SELECT type, archived FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            if conv_check is None:
                raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)
            if str(conv_check["type"]) != "group":
                raise ImError(ErrorCode.IM_INVALID_OPERATION, "仅自建群支持手动拉人", status_code=400)
            if conv_check["archived"]:
                raise ImError(ErrorCode.IM_INVALID_OPERATION, "已归档会话不支持拉人", status_code=400)
            in_grp = conn.execute(
                "SELECT 1 FROM im_members WHERE conversation_id = ? AND user_id = ?",
                (conv_id, aid),
            ).fetchone()
            if in_grp is None:
                raise ImError(ErrorCode.IM_ACCESS_DENIED, "非群成员无权拉人", status_code=403)

        resolved = self._resolve_active_users_batch(  # type: ignore[attr-defined]
            user_ids=raw_ids, usernames=raw_names
        )
        if len(resolved) > MAX_GROUP_INVITE_BATCH:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"单次受邀人数上限为 {MAX_GROUP_INVITE_BATCH} 人",
                status_code=400,
            )

        now_iso = _utc_iso_now()
        added_user_ids: list[int] = []

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            with self._write_tx(conn):  # type: ignore[attr-defined]
                conv = conn.execute(
                    "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
                ).fetchone()
                if conv is None:
                    raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)
                if str(conv["type"]) != "group" or conv["archived"]:
                    raise ImError(
                        ErrorCode.IM_INVALID_OPERATION, "仅未归档自建群支持拉人", status_code=400
                    )
                actor_mem = conn.execute(
                    "SELECT role, last_read_seq, last_mention_seq FROM im_members"
                    " WHERE conversation_id = ? AND user_id = ?",
                    (conv_id, aid),
                ).fetchone()
                if actor_mem is None:
                    raise ImError(ErrorCode.IM_ACCESS_DENIED, "非群成员无权拉人", status_code=403)

                existing_ids = {
                    int(r["user_id"])
                    for r in conn.execute(
                        "SELECT user_id FROM im_members WHERE conversation_id = ?", (conv_id,)
                    ).fetchall()
                }
                new_targets = [u for u in resolved if int(u["user_id"]) not in existing_ids]
                if len(existing_ids) + len(new_targets) > MAX_GROUP_MEMBERS:
                    raise ImError(
                        ErrorCode.IM_INVALID_OPERATION,
                        f"群成员总数不能超过 {MAX_GROUP_MEMBERS} 人",
                        status_code=400,
                    )

                if new_targets:
                    target_ids = [int(u["user_id"]) for u in new_targets]
                    friend_ids = self._batch_friend_ids(conn, aid, target_ids)  # type: ignore[attr-defined]
                    settings_map = self._batch_settings_map(conn, target_ids)  # type: ignore[attr-defined]
                    blocked = [
                        {"user_id": int(u["user_id"]), "username": u["username"]}
                        for u in new_targets
                        if int(u["user_id"]) not in friend_ids
                        and not settings_map.get(int(u["user_id"]), (True, True))[1]
                    ]
                    if blocked:
                        raise ImPrivacyBlockedError(
                            ErrorCode.IM_STRANGER_GROUP_BLOCKED,
                            blocked_users=blocked,
                            detail="部分受邀用户已关闭陌生人拉群",
                        )

                    cur_seq = int(conv["last_seq"] or 0)
                    for u in new_targets:
                        uid = int(u["user_id"])
                        conn.execute(
                            """
                            INSERT INTO im_members (
                                conversation_id, user_id, role,
                                last_read_seq, last_mention_seq, joined_at
                            )
                            VALUES (?, ?, 'member', ?, 0, ?)
                            """,
                            (conv_id, uid, cur_seq, now_iso),
                        )
                        added_user_ids.append(uid)
                    conn.execute(
                        "UPDATE im_conversations SET updated_at = ? WHERE id = ?",
                        (now_iso, conv_id),
                    )

                updated = conn.execute(
                    "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
                ).fetchone()
                raw_members = self._load_im_members_raw(conn, conv_id)

            members_dto = self._format_members(conn, aid, raw_members)

        all_member_ids = [int(m["user_id"]) for m in members_dto]
        sender_map = (
            self.resolve_usernames((int(updated["last_sender_id"]),))  # type: ignore[attr-defined]
            if updated["last_sender_id"] is not None
            else {}
        )
        conv_dto = self._format_conversation(
            updated,
            actor_id=aid,
            my_role=str(actor_mem["role"]),
            last_read_seq=int(actor_mem["last_read_seq"] or 0),
            last_mention_seq=int(actor_mem["last_mention_seq"] or 0),
            member_count=len(members_dto),
            usernames=sender_map,
        )

        if added_user_ids:
            _safe_notify(
                all_member_ids,
                event_bus.IM_CONVERSATION_UPDATED,
                {"action": "member_added", "conversation_id": conv_id},
            )
        return {
            "conversation": conv_dto,
            "members": members_dto,
            "added_user_ids": added_user_ids,
        }

    def remove_group_member(
        self, actor_id: int, conv_id: str, member_user_id: int
    ) -> dict:
        aid = int(actor_id)
        target_uid = int(member_user_id)
        now_iso = _utc_iso_now()
        dissolved = False
        new_owner_id: Optional[int] = None
        orig_member_ids: list[int] = []

        with self._write_tx() as conn:  # type: ignore[attr-defined]
            conv = conn.execute(
                "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            if conv is None:
                raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)
            if str(conv["type"]) != "group":
                raise ImError(
                    ErrorCode.IM_INVALID_OPERATION, "仅自建群支持成员退出或移出", status_code=400
                )

            actor_mem = conn.execute(
                "SELECT role FROM im_members WHERE conversation_id = ? AND user_id = ?",
                (conv_id, aid),
            ).fetchone()
            if actor_mem is None:
                raise ImError(ErrorCode.IM_ACCESS_DENIED, "非群成员无权操作", status_code=403)

            orig_member_ids = [
                int(r["user_id"])
                for r in conn.execute(
                    "SELECT user_id FROM im_members WHERE conversation_id = ?", (conv_id,)
                ).fetchall()
            ]

            if target_uid == aid:
                conn.execute(
                    "DELETE FROM im_members WHERE conversation_id = ? AND user_id = ?",
                    (conv_id, aid),
                )
                remaining = conn.execute(
                    """
                    SELECT user_id FROM im_members
                    WHERE conversation_id = ?
                    ORDER BY joined_at ASC, user_id ASC
                    """,
                    (conv_id,),
                ).fetchall()
                if not remaining:
                    dissolved = True
                    conn.execute("DELETE FROM im_attachments WHERE conversation_id = ?", (conv_id,))
                    conn.execute("DELETE FROM im_messages WHERE conversation_id = ?", (conv_id,))
                    conn.execute("DELETE FROM im_conversations WHERE id = ?", (conv_id,))
                elif str(actor_mem["role"]) == "owner" or conv["owner_id"] == aid:
                    new_owner_id = int(remaining[0]["user_id"])
                    conn.execute(
                        "UPDATE im_members SET role = 'owner'"
                        " WHERE conversation_id = ? AND user_id = ?",
                        (conv_id, new_owner_id),
                    )
                    conn.execute(
                        "UPDATE im_conversations SET owner_id = ?, updated_at = ? WHERE id = ?",
                        (new_owner_id, now_iso, conv_id),
                    )
                else:
                    conn.execute(
                        "UPDATE im_conversations SET updated_at = ? WHERE id = ?",
                        (now_iso, conv_id),
                    )
            else:
                if str(actor_mem["role"]) != "owner":
                    raise ImError(ErrorCode.IM_ACCESS_DENIED, "仅群主可移出其他成员", status_code=403)
                target_mem = conn.execute(
                    "SELECT 1 FROM im_members WHERE conversation_id = ? AND user_id = ?",
                    (conv_id, target_uid),
                ).fetchone()
                if target_mem is None:
                    raise ImError(
                        ErrorCode.IM_INVALID_OPERATION, "目标用户不在该群中", status_code=404
                    )
                conn.execute(
                    "DELETE FROM im_members WHERE conversation_id = ? AND user_id = ?",
                    (conv_id, target_uid),
                )
                conn.execute(
                    "UPDATE im_conversations SET updated_at = ? WHERE id = ?",
                    (now_iso, conv_id),
                )

        if dissolved:
            _safe_rmtree_conv_dir(self.files_dir, conv_id)  # type: ignore[attr-defined]

        _safe_notify(
            orig_member_ids,
            event_bus.IM_CONVERSATION_UPDATED,
            {
                "action": "deleted" if dissolved else "member_removed",
                "conversation_id": conv_id,
                "removed_user_id": target_uid,
            },
        )
        return {
            "removed_user_id": target_uid,
            "dissolved": dissolved,
            "new_owner_id": new_owner_id,
        }

    def dissolve_group(self, actor_id: int, conv_id: str) -> dict:
        aid = int(actor_id)
        orig_member_ids: list[int] = []

        with self._write_tx() as conn:  # type: ignore[attr-defined]
            conv = conn.execute(
                "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            if conv is None:
                raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)
            if str(conv["type"]) != "group":
                raise ImError(ErrorCode.IM_INVALID_OPERATION, "仅自建群支持解散", status_code=400)
            actor_mem = conn.execute(
                "SELECT role FROM im_members WHERE conversation_id = ? AND user_id = ?",
                (conv_id, aid),
            ).fetchone()
            if actor_mem is None or str(actor_mem["role"]) != "owner":
                raise ImError(ErrorCode.IM_ACCESS_DENIED, "仅群主可解散该群", status_code=403)

            orig_member_ids = [
                int(r["user_id"])
                for r in conn.execute(
                    "SELECT user_id FROM im_members WHERE conversation_id = ?", (conv_id,)
                ).fetchall()
            ]
            conn.execute("DELETE FROM im_attachments WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM im_messages WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM im_members WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM im_conversations WHERE id = ?", (conv_id,))

        _safe_rmtree_conv_dir(self.files_dir, conv_id)  # type: ignore[attr-defined]
        _safe_notify(
            orig_member_ids,
            event_bus.IM_CONVERSATION_UPDATED,
            {"action": "deleted", "conversation_id": conv_id},
        )
        return {"deleted": True, "conversation_id": conv_id}
