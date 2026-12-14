"""IM 消息引擎 Mixin（`im-messages-realtime`）。

职责（见 `spec/SPEC-im-messages-realtime.md` §§1-4）：
- 5 类消息（`text` / `image` / `file` / `library_card` / `node_card`）发送与严格校验；
- `BEGIN IMMEDIATE` 内单调 `seq` 分配、`client_msg_id` 幂等、附件原子绑定、群内 `@成员`/`@所有人` 游标推进；
- 分享卡片严格校验私有库边界（私有库仅限自身 `library_group`）与 `(id, library_id, user_id=ctx.owner_id)` 脱敏节点快照；
- `before_seq` / `after_seq` 互斥分页 + `recalled_ids`（最近 100 条）+ `LEFT JOIN` 动态引用脱敏；
- 120s / 群主不限时撤回（鉴权先于幂等、DB 先提交后 Windows 安全删盘、重算 `last_mention_seq`、条件更新会话预览）；
- 单调已读游标 `POST /read` 与多端 `read_synced` 实时推送。
"""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Iterable, Optional

from fastapi import HTTPException

from app.core import event_bus
from app.core.error_codes import ErrorCode
from app.core.im._common import (
    DELETED_USER_NAME,
    ImError,
    _assert_dm_sendable,
    _is_safe_path_segment,
    _parse_iso_ts,
    _peer_from_pair_key,
    _resolve_contained_path,
    _resolve_conv_access,
    _safe_notify,
    _safe_unlink_rel_path,
    _utc_iso_now,
    logger,
)
from app.core.im.attachments import read_image_dimensions
from app.core.library_access import resolve_library_access

VALID_MSG_TYPES: frozenset[str] = frozenset(
    {"text", "image", "file", "library_card", "node_card"}
)
MAX_TEXT_CONTENT_LEN = 4000
MAX_CAPTION_CONTENT_LEN = 500
MAX_CLIENT_MSG_ID_LEN = 64
MAX_MENTION_USER_IDS = 50
MAX_PREVIEW_TEXT_LEN = 60
MAX_CARD_TEXT_LEN = 200
RECALL_WINDOW_SECONDS = 120.0
RECALLED_IDS_LIMIT = 100
RECALLED_REPLY_PREVIEW = "该消息已撤回"

_NEWLINE_RE = re.compile(r"[\r\n]+")

_MESSAGE_SELECT_SQL = """
    SELECT
        m.*,
        r.id           AS reply_id,
        r.seq          AS reply_seq,
        r.sender_id    AS reply_sender_id,
        r.msg_type     AS reply_msg_type,
        r.content      AS reply_content,
        r.payload_json AS reply_payload_json,
        r.is_recalled  AS reply_is_recalled
    FROM im_messages m
    LEFT JOIN im_messages r
        ON r.id = m.reply_to_id AND r.conversation_id = m.conversation_id
"""


def _safe_json_dict(raw: Optional[str]) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _safe_json_int_list(raw: Optional[str]) -> list[int]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return []
        out: list[int] = []
        for item in parsed:
            try:
                out.append(int(item))
            except (TypeError, ValueError):
                continue
        return out
    except (ValueError, TypeError):
        return []


def build_message_preview(msg_type: str, content: str, payload: dict) -> str:
    """统一摘要模板（`last_message_preview` 与 `reply_to.preview` 共用）。"""
    if msg_type == "text":
        single_line = _NEWLINE_RE.sub(" ", content or "").strip()
        return single_line[:MAX_PREVIEW_TEXT_LEN]
    if msg_type == "image":
        return "[图片]"
    if msg_type == "file":
        fname = str(payload.get("filename") or "").strip()
        return f"[文件] {fname}" if fname else "[文件]"
    if msg_type == "library_card":
        name = str(payload.get("name") or "").strip()
        return f"[知识库] {name}" if name else "[知识库]"
    if msg_type == "node_card":
        node_name = str(payload.get("node_name") or "").strip()
        return f"[知识点] {node_name}" if node_name else "[知识点]"
    return ""


def _format_message_row(row: sqlite3.Row, usernames: dict[int, str]) -> dict:
    sender_id = int(row["sender_id"])
    is_recalled = bool(row["is_recalled"])
    recalled_by = int(row["recalled_by"]) if row["recalled_by"] is not None else None
    recalled_by_name = (
        usernames.get(recalled_by, DELETED_USER_NAME) if recalled_by is not None else None
    )

    reply_to: Optional[dict] = None
    if row["reply_id"] is not None:
        r_is_recalled = bool(row["reply_is_recalled"])
        r_sender_id = int(row["reply_sender_id"])
        r_type = str(row["reply_msg_type"])
        r_payload = {} if r_is_recalled else _safe_json_dict(row["reply_payload_json"])
        r_preview = (
            RECALLED_REPLY_PREVIEW
            if r_is_recalled
            else build_message_preview(r_type, str(row["reply_content"] or ""), r_payload)
        )
        reply_to = {
            "id": str(row["reply_id"]),
            "seq": int(row["reply_seq"]),
            "sender_id": r_sender_id,
            "sender_name": usernames.get(r_sender_id, DELETED_USER_NAME),
            "msg_type": r_type,
            "preview": r_preview,
            "is_recalled": r_is_recalled,
        }

    return {
        "id": str(row["id"]),
        "conversation_id": str(row["conversation_id"]),
        "seq": int(row["seq"]),
        "sender_id": sender_id,
        "sender_name": usernames.get(sender_id, DELETED_USER_NAME),
        "msg_type": str(row["msg_type"]),
        "content": "" if is_recalled else str(row["content"] or ""),
        "payload": {} if is_recalled else _safe_json_dict(row["payload_json"]),
        "attachment_id": None if is_recalled else row["attachment_id"],
        "reply_to": reply_to,
        "mention_user_ids": [] if is_recalled else _safe_json_int_list(row["mention_user_ids_json"]),
        "mention_all": False if is_recalled else bool(row["mention_all"]),
        "is_recalled": is_recalled,
        "recalled_at": row["recalled_at"],
        "recalled_by": recalled_by,
        "recalled_by_name": recalled_by_name,
        "client_msg_id": row["client_msg_id"],
        "created_at": str(row["created_at"] or ""),
    }


def _collect_message_uids(rows: Iterable[sqlite3.Row]) -> set[int]:
    uids: set[int] = set()
    for r in rows:
        uids.add(int(r["sender_id"]))
        if r["recalled_by"] is not None:
            uids.add(int(r["recalled_by"]))
        if r["reply_sender_id"] is not None:
            uids.add(int(r["reply_sender_id"]))
    return uids


class _MessagesMixin:
    def _fetch_message_row(self, conn: sqlite3.Connection, msg_id: str) -> Optional[sqlite3.Row]:
        return conn.execute(f"{_MESSAGE_SELECT_SQL} WHERE m.id = ?", (msg_id,)).fetchone()

    def _format_fetched_message(self, row: sqlite3.Row) -> dict:
        usernames = self.resolve_usernames(_collect_message_uids((row,)))  # type: ignore[attr-defined]
        return _format_message_row(row, usernames)

    def _load_message_dto(self, conn: sqlite3.Connection, msg_id: str) -> Optional[dict]:
        row = self._fetch_message_row(conn, msg_id)
        if row is None:
            return None
        return self._format_fetched_message(row)

    def _read_node_section_count_ro(self, owner_id: int, node_id: str) -> int:
        """只读读取 `nodes/{owner_id}/{node_id}/manifest.json` 统计小节数（零写副作用）。"""
        if not _is_safe_path_segment(node_id):
            return 0
        manifest_path = (
            self.knowledge_dir / "nodes" / str(int(owner_id)) / node_id / "manifest.json"  # type: ignore[attr-defined]
        )
        if not manifest_path.is_file():
            return 0
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return 0
        if isinstance(data, dict) and isinstance(data.get("sections"), list):
            return len(data["sections"])
        return 0

    def _build_card_payload(
        self,
        *,
        actor_id: int,
        conv_type: str,
        conv_library_id: Optional[str],
        msg_type: str,
        library_id: Optional[str],
        node_id: Optional[str],
    ) -> dict:
        """服务端校验并生成脱敏 `library_card` / `node_card` 快照（绝不信任客户端字段）。"""
        clean_lid = (library_id or "").strip()
        if not clean_lid:
            raise ImError(ErrorCode.IM_INVALID_OPERATION, "请指定要分享的知识库 ID", status_code=400)
        clean_nid = (node_id or "").strip()
        if msg_type == "node_card" and not clean_nid:
            raise ImError(ErrorCode.IM_INVALID_OPERATION, "请指定要分享的知识点 ID", status_code=400)

        try:
            ctx = resolve_library_access(
                actor_id=int(actor_id),
                library_id=clean_lid,
                action="read",
                required=True,
                store=self.lib_store,  # type: ignore[attr-defined]
            )
        except HTTPException as exc:
            status_code = exc.status_code if exc.status_code in (403, 404) else 403
            raise ImError(
                ErrorCode.IM_CARD_ACCESS_DENIED,
                detail=str(exc.detail),
                status_code=status_code,
            ) from exc
        except sqlite3.Error as exc:
            logger.warning("校验分享卡片知识库权限失败 (lib=%s): %s", clean_lid, exc)
            raise ImError(
                ErrorCode.COMM_SERVICE_UNAVAIL,
                "知识库服务暂时不可用，请稍后重试",
                status_code=503,
            ) from exc

        visibility = str((ctx.library or {}).get("visibility") or "private")
        if visibility != "public":
            if not (conv_type == "library_group" and str(conv_library_id or "") == ctx.library_id):
                raise ImError(
                    ErrorCode.IM_CARD_ACCESS_DENIED,
                    detail="私有知识库仅允许在其对应的协作群聊内分享",
                    status_code=403,
                )

        normalized_vis = "public" if visibility == "public" else "private"
        if msg_type == "library_card":
            try:
                summary = self.lib_store.get_library(ctx.library_id, actor_id=int(actor_id))  # type: ignore[attr-defined]
            except sqlite3.Error as exc:
                logger.warning("读取分享知识库详情失败 (lib=%s): %s", ctx.library_id, exc)
                raise ImError(
                    ErrorCode.COMM_SERVICE_UNAVAIL,
                    "知识库服务暂时不可用，请稍后重试",
                    status_code=503,
                ) from exc
            if summary is None:
                raise ImError(ErrorCode.IM_CARD_ACCESS_DENIED, "目标知识库不存在", status_code=404)
            primary_subj = str(summary.get("subject") or "").strip()
            return {
                "library_id": str(ctx.library_id),
                "name": str(summary.get("name") or ""),
                "subject": primary_subj,
                "subjects": list(
                    summary.get("subjects")
                    or ([primary_subj] if primary_subj else [])
                ),
                "description": str(summary.get("description") or "")[:MAX_CARD_TEXT_LEN],
                "visibility": normalized_vis,
                "owner_username": str(summary.get("owner_username") or "") or DELETED_USER_NAME,
                "node_count": int(summary.get("node_count") or 0),
                "doc_count": int(summary.get("doc_count") or 0),
                "question_count": int(summary.get("question_count") or 0),
                "fork_count": int(summary.get("fork_count") or 0),
            }

        # node_card：严格按 (id=node_id, library_id=ctx.library_id, user_id=ctx.owner_id) 只读查询
        kconn = self._connect_knowledge_ro()  # type: ignore[attr-defined]
        if kconn is None:
            raise ImError(
                ErrorCode.COMM_SERVICE_UNAVAIL,
                "知识库服务暂时不可用，请稍后重试",
                status_code=503,
            )
        with closing(kconn) as conn:
            try:
                node_row = conn.execute(
                    """
                    SELECT id, name, subject, summary
                    FROM nodes
                    WHERE id = ? AND library_id = ? AND user_id = ?
                    """,
                    (clean_nid, str(ctx.library_id), int(ctx.owner_id)),
                ).fetchone()
            except sqlite3.Error as exc:
                logger.warning("查询分享知识点卡片失败 (node=%s): %s", clean_nid, exc)
                raise ImError(
                    ErrorCode.COMM_SERVICE_UNAVAIL,
                    "知识库服务暂时不可用，请稍后重试",
                    status_code=503,
                ) from exc

        if node_row is None:
            raise ImError(
                ErrorCode.IM_CARD_ACCESS_DENIED,
                "目标知识点不存在或不属于该知识库",
                status_code=404,
            )

        section_count = self._read_node_section_count_ro(int(ctx.owner_id), str(node_row["id"]))
        return {
            "library_id": str(ctx.library_id),
            "library_name": str((ctx.library or {}).get("name") or ""),
            "visibility": normalized_vis,
            "node_id": str(node_row["id"]),
            "node_name": str(node_row["name"] or ""),
            "subject": str(node_row["subject"] or ""),
            "summary": str(node_row["summary"] or "")[:MAX_CARD_TEXT_LEN],
            "section_count": section_count,
        }

    # ──────────────────────────────────────────────────────────────
    #  拉取消息（互斥分页 + recalled_ids + LEFT JOIN 动态引用）
    # ──────────────────────────────────────────────────────────────

    def list_messages(
        self,
        actor_id: int,
        conv_id: str,
        *,
        before_seq: Optional[int] = None,
        after_seq: Optional[int] = None,
        limit: int = 30,
    ) -> dict:
        if before_seq is not None and after_seq is not None:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                "before_seq 与 after_seq 不能同时传入",
                status_code=400,
            )
        if before_seq is not None and int(before_seq) < 0:
            raise ImError(ErrorCode.IM_INVALID_OPERATION, "before_seq 不能为负数", status_code=400)
        if after_seq is not None and int(after_seq) < 0:
            raise ImError(ErrorCode.IM_INVALID_OPERATION, "after_seq 不能为负数", status_code=400)

        clamped_limit = max(1, min(100, int(limit)))
        aid = int(actor_id)

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            access = _resolve_conv_access(self, conn, aid, conv_id, require_not_archived=False)
            # 若 library_group 对应知识库已删但尚未落 archived=1，惰性落库
            if access.conv_type == "library_group" and access.is_archived and not access.conv["archived"]:
                now_iso = _utc_iso_now()
                with self._write_tx(conn):  # type: ignore[attr-defined]
                    conn.execute(
                        "UPDATE im_conversations SET archived = 1, updated_at = ?"
                        " WHERE id = ? AND archived = 0",
                        (now_iso, conv_id),
                    )

            if before_seq is not None:
                raw_rows = conn.execute(
                    f"""
                    {_MESSAGE_SELECT_SQL}
                    WHERE m.conversation_id = ? AND m.seq < ?
                    ORDER BY m.seq DESC
                    LIMIT ?
                    """,
                    (conv_id, int(before_seq), clamped_limit + 1),
                ).fetchall()
                has_more = len(raw_rows) > clamped_limit
                page_rows = list(reversed(raw_rows[:clamped_limit]))
            elif after_seq is not None:
                raw_rows = conn.execute(
                    f"""
                    {_MESSAGE_SELECT_SQL}
                    WHERE m.conversation_id = ? AND m.seq > ?
                    ORDER BY m.seq ASC
                    LIMIT ?
                    """,
                    (conv_id, int(after_seq), clamped_limit + 1),
                ).fetchall()
                has_more = len(raw_rows) > clamped_limit
                page_rows = list(raw_rows[:clamped_limit])
            else:
                raw_rows = conn.execute(
                    f"""
                    {_MESSAGE_SELECT_SQL}
                    WHERE m.conversation_id = ?
                    ORDER BY m.seq DESC
                    LIMIT ?
                    """,
                    (conv_id, clamped_limit + 1),
                ).fetchall()
                has_more = len(raw_rows) > clamped_limit
                page_rows = list(reversed(raw_rows[:clamped_limit]))

            recalled_rows = conn.execute(
                """
                SELECT id FROM im_messages
                WHERE conversation_id = ? AND is_recalled = 1
                ORDER BY COALESCE(recalled_at, created_at) DESC, seq DESC
                LIMIT ?
                """,
                (conv_id, RECALLED_IDS_LIMIT),
            ).fetchall()
            recalled_ids = [str(r["id"]) for r in recalled_rows]

        usernames = self.resolve_usernames(_collect_message_uids(page_rows))  # type: ignore[attr-defined]
        items = [_format_message_row(r, usernames) for r in page_rows]
        return {
            "items": items,
            "has_more": has_more,
            "recalled_ids": recalled_ids,
        }

    # ──────────────────────────────────────────────────────────────
    #  标记已读（单调递增 + library_group 惰性游标 + read_synced 推送）
    # ──────────────────────────────────────────────────────────────

    def mark_read(
        self,
        actor_id: int,
        conv_id: str,
        *,
        last_read_seq: Optional[int] = None,
    ) -> dict:
        if last_read_seq is not None and int(last_read_seq) < 0:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION, "last_read_seq 不能为负数", status_code=400
            )
        aid = int(actor_id)

        # 事务前先只读探测 library_group 状态
        preloaded_live: Optional[tuple[Optional[dict], bool]] = None
        with closing(self._connect()) as rconn:  # type: ignore[attr-defined]
            meta = rconn.execute(
                "SELECT type, library_id FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            if meta is not None and str(meta["type"]) == "library_group" and meta["library_id"]:
                preloaded_live = self._query_library_live_state_ro(str(meta["library_id"]))  # type: ignore[attr-defined]

        now_iso = _utc_iso_now()
        with self._write_tx() as conn:  # type: ignore[attr-defined]
            access = _resolve_conv_access(
                self,
                conn,
                aid,
                conv_id,
                require_not_archived=False,
                preloaded_live=preloaded_live,
            )
            conv_last_seq = int(access.conv["last_seq"] or 0)
            target_seq = (
                conv_last_seq
                if last_read_seq is None
                else max(0, min(int(last_read_seq), conv_last_seq))
            )

            if access.conv_type == "library_group":
                conn.execute(
                    """
                    INSERT OR IGNORE INTO im_members (
                        conversation_id, user_id, role,
                        last_read_seq, last_mention_seq, joined_at
                    )
                    VALUES (?, ?, ?, 0, 0, ?)
                    """,
                    (conv_id, aid, access.my_role, now_iso),
                )

            conn.execute(
                """
                UPDATE im_members
                SET last_read_seq = MAX(last_read_seq, ?)
                WHERE conversation_id = ? AND user_id = ?
                """,
                (target_seq, conv_id, aid),
            )
            mem = conn.execute(
                "SELECT last_read_seq, last_mention_seq FROM im_members"
                " WHERE conversation_id = ? AND user_id = ?",
                (conv_id, aid),
            ).fetchone()
            new_read_seq = int(mem["last_read_seq"] or 0) if mem is not None else target_seq
            mention_seq = int(mem["last_mention_seq"] or 0) if mem is not None else 0

        unread_count = max(0, conv_last_seq - new_read_seq)
        has_unread_mention = mention_seq > new_read_seq
        total_unread_count = int(self.list_conversations(aid)["total_unread_count"])  # type: ignore[attr-defined]

        _safe_notify(
            (aid,),
            event_bus.IM_CONVERSATION_UPDATED,
            {
                "action": "read_synced",
                "conversation_id": conv_id,
                "last_read_seq": new_read_seq,
                "unread_count": unread_count,
                "has_unread_mention": has_unread_mention,
            },
        )
        return {
            "conversation_id": conv_id,
            "last_read_seq": new_read_seq,
            "unread_count": unread_count,
            "has_unread_mention": has_unread_mention,
            "total_unread_count": total_unread_count,
        }

    # ──────────────────────────────────────────────────────────────
    #  发送消息（5 类消息 / 幂等 / BEGIN IMMEDIATE / 实时推送）
    # ──────────────────────────────────────────────────────────────

    def send_message(
        self,
        actor_id: int,
        conv_id: str,
        *,
        msg_type: str = "text",
        content: Optional[str] = "",
        attachment_id: Optional[str] = None,
        library_id: Optional[str] = None,
        node_id: Optional[str] = None,
        reply_to_id: Optional[str] = None,
        mention_user_ids: Iterable[int] = (),
        mention_all: bool = False,
        client_msg_id: Optional[str] = None,
    ) -> tuple[dict, bool]:
        """发送消息；返回 `(message_dto, created)`（created=False 表示 `client_msg_id` 幂等命中）。"""
        aid = int(actor_id)
        mtype = (msg_type or "").strip()
        if mtype not in VALID_MSG_TYPES:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION, f"不支持的消息类型：{msg_type}", status_code=400
            )

        clean_client_id = (client_msg_id or "").strip() or None
        if clean_client_id is not None and len(clean_client_id) > MAX_CLIENT_MSG_ID_LEN:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"client_msg_id 长度不能超过 {MAX_CLIENT_MSG_ID_LEN} 个字符",
                status_code=400,
            )

        raw_mentions = list(mention_user_ids or ())
        if len(raw_mentions) > MAX_MENTION_USER_IDS:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION,
                f"单条消息最多 @ {MAX_MENTION_USER_IDS} 名成员",
                status_code=400,
            )

        clean_content = (content or "").strip()
        if mtype == "text":
            if not clean_content or len(clean_content) > MAX_TEXT_CONTENT_LEN:
                raise ImError(
                    ErrorCode.IM_INVALID_OPERATION,
                    f"文本消息长度应为 1..{MAX_TEXT_CONTENT_LEN} 个字符",
                    status_code=400,
                )
        else:
            if len(clean_content) > MAX_CAPTION_CONTENT_LEN:
                raise ImError(
                    ErrorCode.IM_INVALID_OPERATION,
                    f"附言长度不能超过 {MAX_CAPTION_CONTENT_LEN} 个字符",
                    status_code=400,
                )

        clean_reply_id = (reply_to_id or "").strip() or None
        clean_att_id = (attachment_id or "").strip() or None

        # 事务前预检：只读查会话、knowledge.db 成员/DM 对象/卡片与图片宽高，避免在 im.db 写锁内跨库/读盘
        preloaded_live: Optional[tuple[Optional[dict], bool]] = None
        peer_info: Optional[dict] = None
        peer_checked = False
        pre_access = None

        with closing(self._connect()) as rconn:  # type: ignore[attr-defined]
            conv_meta = rconn.execute(
                "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            if conv_meta is None:
                raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)
            if str(conv_meta["type"]) == "library_group" and conv_meta["library_id"]:
                preloaded_live = self._query_library_live_state_ro(str(conv_meta["library_id"]))  # type: ignore[attr-defined]
            elif str(conv_meta["type"]) == "dm":
                peer_id = _peer_from_pair_key(conv_meta["dm_pair_key"], aid)
                if peer_id is not None:
                    peer_info = self.get_active_user(peer_id)  # type: ignore[attr-defined]
                    peer_checked = True

            pre_access = _resolve_conv_access(
                self,
                rconn,
                aid,
                conv_id,
                require_not_archived=True,
                preloaded_live=preloaded_live,
            )
            _assert_dm_sendable(
                self,
                rconn,
                pre_access.conv,
                aid,
                peer_info=peer_info,
                peer_checked=peer_checked,
            )

            # 快速幂等命中（含已绑定附件的重试）
            if clean_client_id is not None:
                hit = rconn.execute(
                    "SELECT id FROM im_messages"
                    " WHERE conversation_id = ? AND sender_id = ? AND client_msg_id = ?",
                    (conv_id, aid, clean_client_id),
                ).fetchone()
                if hit is not None:
                    existing_dto = self._load_message_dto(rconn, str(hit["id"]))
                    if existing_dto is not None:
                        return existing_dto, False

            # 图片消息预先只读解析磁盘宽高（不持 im.db 写锁）
            image_dims: Optional[tuple[int, int]] = None
            if mtype in ("image", "file"):
                if not clean_att_id:
                    raise ImError(
                        ErrorCode.IM_ATTACHMENT_INVALID, "请提供附件 ID", status_code=400
                    )
                if mtype == "image":
                    att_preview = rconn.execute(
                        """
                        SELECT rel_path FROM im_attachments
                        WHERE id = ? AND conversation_id = ? AND uploader_id = ?
                          AND kind = 'image' AND message_id IS NULL
                        """,
                        (clean_att_id, conv_id, aid),
                    ).fetchone()
                    if att_preview is not None:
                        img_path = _resolve_contained_path(
                            self.files_dir, str(att_preview["rel_path"] or "")  # type: ignore[attr-defined]
                        )
                        if img_path is None or not img_path.is_file():
                            raise ImError(
                                ErrorCode.IM_ATTACHMENT_INVALID, "图片文件不存在", status_code=400
                            )
                        try:
                            image_dims = read_image_dimensions(img_path)
                        except Exception as exc:  # noqa: BLE001
                            raise ImError(
                                ErrorCode.IM_ATTACHMENT_INVALID,
                                f"读取图片尺寸失败：{exc}",
                                status_code=400,
                            ) from exc

        # 卡片校验与脱敏快照构造（严格走 resolve_library_access，在写锁外完成）
        card_payload: dict = {}
        if mtype in ("library_card", "node_card"):
            card_payload = self._build_card_payload(
                actor_id=aid,
                conv_type=pre_access.conv_type,
                conv_library_id=str(pre_access.conv["library_id"] or "") or None,
                msg_type=mtype,
                library_id=library_id,
                node_id=node_id,
            )

        now_iso = _utc_iso_now()
        msg_id = f"msg_{secrets.token_hex(8)}"
        new_seq = 0
        preview = ""
        recipient_ids: list[int] = []
        existing_hit_id: Optional[str] = None
        msg_row: Optional[sqlite3.Row] = None

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            with self._write_tx(conn):  # type: ignore[attr-defined]
                access = _resolve_conv_access(
                    self,
                    conn,
                    aid,
                    conv_id,
                    require_not_archived=True,
                    preloaded_live=preloaded_live,
                )
                _assert_dm_sendable(
                    self,
                    conn,
                    access.conv,
                    aid,
                    peer_info=peer_info,
                    peer_checked=peer_checked,
                )

                # 1. 事务内精确幂等检查
                if clean_client_id is not None:
                    hit = conn.execute(
                        "SELECT id FROM im_messages"
                        " WHERE conversation_id = ? AND sender_id = ? AND client_msg_id = ?",
                        (conv_id, aid, clean_client_id),
                    ).fetchone()
                    if hit is not None:
                        existing_hit_id = str(hit["id"])

                if existing_hit_id is None:
                    # 2. 校验 reply_to_id 同会话
                    if clean_reply_id is not None:
                        rep = conn.execute(
                            "SELECT 1 FROM im_messages WHERE id = ? AND conversation_id = ?",
                            (clean_reply_id, conv_id),
                        ).fetchone()
                        if rep is None:
                            raise ImError(
                                ErrorCode.IM_INVALID_OPERATION,
                                "引用的消息不存在或不属于当前会话",
                                status_code=400,
                            )

                    # 3. 附件原子绑定或组装卡片 payload
                    final_payload: dict
                    bound_att_id: Optional[str] = None
                    if mtype in ("image", "file"):
                        if not clean_att_id:
                            raise ImError(
                                ErrorCode.IM_ATTACHMENT_INVALID, "请提供附件 ID", status_code=400
                            )
                        cur = conn.execute(
                            """
                            UPDATE im_attachments
                            SET message_id = ?
                            WHERE id = ? AND conversation_id = ? AND uploader_id = ?
                              AND kind = ? AND message_id IS NULL
                            """,
                            (msg_id, clean_att_id, conv_id, aid, mtype),
                        )
                        if cur.rowcount != 1:
                            raise ImError(
                                ErrorCode.IM_ATTACHMENT_INVALID,
                                "附件不存在、已绑定其他消息或类型/归属不匹配",
                                status_code=400,
                            )
                        att_row = conn.execute(
                            "SELECT filename, mime_type, size_bytes, rel_path"
                            " FROM im_attachments WHERE id = ?",
                            (clean_att_id,),
                        ).fetchone()
                        bound_att_id = clean_att_id
                        if mtype == "image":
                            if image_dims is None:
                                img_path = _resolve_contained_path(
                                    self.files_dir, str(att_row["rel_path"] or "")  # type: ignore[attr-defined]
                                )
                                if img_path is None or not img_path.is_file():
                                    raise ImError(
                                        ErrorCode.IM_ATTACHMENT_INVALID,
                                        "图片文件不存在",
                                        status_code=400,
                                    )
                                try:
                                    image_dims = read_image_dimensions(img_path)
                                except Exception as exc:  # noqa: BLE001
                                    raise ImError(
                                        ErrorCode.IM_ATTACHMENT_INVALID,
                                        f"读取图片尺寸失败：{exc}",
                                        status_code=400,
                                    ) from exc
                            final_payload = {
                                "attachment_id": clean_att_id,
                                "filename": str(att_row["filename"]),
                                "mime_type": str(att_row["mime_type"]),
                                "size_bytes": int(att_row["size_bytes"]),
                                "width": image_dims[0],
                                "height": image_dims[1],
                            }
                        else:
                            final_payload = {
                                "attachment_id": clean_att_id,
                                "filename": str(att_row["filename"]),
                                "mime_type": str(att_row["mime_type"]),
                                "size_bytes": int(att_row["size_bytes"]),
                            }
                    elif mtype in ("library_card", "node_card"):
                        final_payload = card_payload
                    else:
                        final_payload = {}

                    # 4. 计算活跃成员名单与 @mentions / @all
                    if access.conv_type == "library_group":
                        active_member_ids = set(access.live_member_ids or ())
                    else:
                        active_member_ids = {
                            int(r["user_id"])
                            for r in conn.execute(
                                "SELECT user_id FROM im_members WHERE conversation_id = ?",
                                (conv_id,),
                            ).fetchall()
                        }
                    recipient_ids = sorted(active_member_ids)

                    if access.conv_type == "dm":
                        final_mention_ids: list[int] = []
                        final_mention_all = False
                        mentioned_targets: list[int] = []
                    else:
                        seen_m: set[int] = set()
                        final_mention_ids = []
                        for raw_uid in raw_mentions:
                            uid_i = int(raw_uid)
                            if uid_i != aid and uid_i in active_member_ids and uid_i not in seen_m:
                                seen_m.add(uid_i)
                                final_mention_ids.append(uid_i)
                        final_mention_all = bool(mention_all)
                        if final_mention_all:
                            mentioned_targets = sorted(u for u in active_member_ids if u != aid)
                        else:
                            mentioned_targets = list(final_mention_ids)

                    # 5. 递增 seq、插消息、推进发送者已读与被提及者 last_mention_seq、更新会话预览
                    old_last_seq = int(access.conv["last_seq"] or 0)
                    new_seq = old_last_seq + 1
                    preview = build_message_preview(mtype, clean_content, final_payload)

                    conn.execute(
                        """
                        INSERT INTO im_messages (
                            id, conversation_id, seq, sender_id, msg_type, content,
                            payload_json, attachment_id, reply_to_id,
                            mention_user_ids_json, mention_all,
                            is_recalled, recalled_at, recalled_by, client_msg_id, created_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL, ?, ?)
                        """,
                        (
                            msg_id,
                            conv_id,
                            new_seq,
                            aid,
                            mtype,
                            clean_content,
                            json.dumps(final_payload, ensure_ascii=False),
                            bound_att_id,
                            clean_reply_id,
                            json.dumps(final_mention_ids, ensure_ascii=False),
                            1 if final_mention_all else 0,
                            clean_client_id,
                            now_iso,
                        ),
                    )
                    conn.execute(
                        """
                        UPDATE im_conversations
                        SET last_seq = ?, last_message_at = ?, last_message_preview = ?,
                            last_sender_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (new_seq, now_iso, preview, aid, now_iso, conv_id),
                    )

                    # 发送者推进 last_read_seq = new_seq（library_group 先确保游标存在）
                    if access.conv_type == "library_group":
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO im_members (
                                conversation_id, user_id, role,
                                last_read_seq, last_mention_seq, joined_at
                            )
                            VALUES (?, ?, ?, ?, 0, ?)
                            """,
                            (conv_id, aid, access.my_role, new_seq, now_iso),
                        )
                    conn.execute(
                        """
                        UPDATE im_members
                        SET last_read_seq = MAX(last_read_seq, ?)
                        WHERE conversation_id = ? AND user_id = ?
                        """,
                        (new_seq, conv_id, aid),
                    )

                    # 被提及成员推进 last_mention_seq = new_seq（library_group 先确保游标存在且保留未读）
                    for target_uid in mentioned_targets:
                        if access.conv_type == "library_group":
                            t_role = (
                                "owner"
                                if access.live_owner_id is not None
                                and target_uid == access.live_owner_id
                                else "member"
                            )
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO im_members (
                                    conversation_id, user_id, role,
                                    last_read_seq, last_mention_seq, joined_at
                                )
                                VALUES (?, ?, ?, ?, ?, ?)
                                """,
                                (conv_id, target_uid, t_role, old_last_seq, new_seq, now_iso),
                            )
                        conn.execute(
                            """
                            UPDATE im_members
                            SET last_mention_seq = MAX(last_mention_seq, ?)
                            WHERE conversation_id = ? AND user_id = ?
                            """,
                            (new_seq, conv_id, target_uid),
                        )

                target_msg_id = existing_hit_id if existing_hit_id is not None else msg_id
                msg_row = self._fetch_message_row(conn, target_msg_id)

        if msg_row is None:
            raise ImError(ErrorCode.IM_MESSAGE_NOT_FOUND, "消息不存在或读取失败", status_code=404)
        msg_dto = self._format_fetched_message(msg_row)
        if existing_hit_id is not None:
            return msg_dto, False

        _safe_notify(
            recipient_ids,
            event_bus.IM_MESSAGE_CREATED,
            {
                "conversation_id": conv_id,
                "message": msg_dto,
                "conversation_patch": {
                    "last_seq": new_seq,
                    "last_message_at": now_iso,
                    "last_message_preview": preview,
                    "last_sender_id": aid,
                    "last_sender_name": msg_dto["sender_name"],
                },
            },
        )
        return msg_dto, True

    # ──────────────────────────────────────────────────────────────
    #  撤回消息（鉴权先于幂等 / 120s 或群主 / 重算 last_mention_seq / Windows 安全删盘）
    # ──────────────────────────────────────────────────────────────

    def recall_message(self, actor_id: int, msg_id: str) -> dict:
        aid = int(actor_id)
        clean_msg_id = (msg_id or "").strip()
        if not clean_msg_id:
            raise ImError(ErrorCode.IM_MESSAGE_NOT_FOUND, "消息不存在", status_code=404)

        # 事务前先定位消息与会话，只读查询 knowledge.db（如 library_group 与操作者用户名）
        preloaded_live: Optional[tuple[Optional[dict], bool]] = None
        with closing(self._connect()) as rconn:  # type: ignore[attr-defined]
            msg_meta = rconn.execute(
                "SELECT conversation_id FROM im_messages WHERE id = ?", (clean_msg_id,)
            ).fetchone()
            if msg_meta is None:
                raise ImError(ErrorCode.IM_MESSAGE_NOT_FOUND, "消息不存在", status_code=404)
            conv_id = str(msg_meta["conversation_id"])
            conv_meta = rconn.execute(
                "SELECT type, library_id FROM im_conversations WHERE id = ?", (conv_id,)
            ).fetchone()
            if conv_meta is not None and str(conv_meta["type"]) == "library_group" and conv_meta["library_id"]:
                preloaded_live = self._query_library_live_state_ro(str(conv_meta["library_id"]))  # type: ignore[attr-defined]

        actor_name = self.resolve_usernames((aid,)).get(aid, DELETED_USER_NAME)  # type: ignore[attr-defined]
        now_ts = time.time()
        now_iso = _utc_iso_now()

        rel_paths_to_unlink: list[str] = []
        recipient_ids: list[int] = []
        updated_preview: Optional[str] = None
        msg_seq = 0
        already_recalled = False
        msg_row: Optional[sqlite3.Row] = None

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            with self._write_tx(conn):  # type: ignore[attr-defined]
                msg = conn.execute(
                    "SELECT * FROM im_messages WHERE id = ?", (clean_msg_id,)
                ).fetchone()
                if msg is None:
                    raise ImError(ErrorCode.IM_MESSAGE_NOT_FOUND, "消息不存在", status_code=404)
                conv_id = str(msg["conversation_id"])
                access = _resolve_conv_access(
                    self,
                    conn,
                    aid,
                    conv_id,
                    require_not_archived=True,
                    preloaded_live=preloaded_live,
                )

                # 鉴权严格先于已撤回幂等判断
                is_group_owner = (
                    access.conv_type in ("group", "library_group") and access.my_role == "owner"
                )
                is_sender = int(msg["sender_id"]) == aid
                if not is_group_owner and not is_sender:
                    raise ImError(
                        ErrorCode.IM_ACCESS_DENIED, "无权撤回该消息", status_code=403
                    )

                msg_seq = int(msg["seq"])
                if bool(msg["is_recalled"]):
                    already_recalled = True
                else:
                    if not is_group_owner:
                        created_ts = _parse_iso_ts(msg["created_at"])
                        if created_ts is None or (now_ts - created_ts) > RECALL_WINDOW_SECONDS:
                            raise ImError(
                                ErrorCode.IM_RECALL_EXPIRED,
                                "消息发送已超过 120 秒，无法撤回",
                                status_code=400,
                            )

                    old_mention_all = bool(msg["mention_all"])
                    old_mention_ids = set(_safe_json_int_list(msg["mention_user_ids_json"]))

                    # 收集待删附件 rel_path 并删除 DB 行（文件删盘严格在事务提交后）
                    if msg["attachment_id"]:
                        att_rows = conn.execute(
                            "SELECT id, rel_path FROM im_attachments WHERE message_id = ? OR id = ?",
                            (clean_msg_id, str(msg["attachment_id"])),
                        ).fetchall()
                    else:
                        att_rows = conn.execute(
                            "SELECT id, rel_path FROM im_attachments WHERE message_id = ?",
                            (clean_msg_id,),
                        ).fetchall()
                    for ar in att_rows:
                        if ar["rel_path"]:
                            rel_paths_to_unlink.append(str(ar["rel_path"]))
                        conn.execute("DELETE FROM im_attachments WHERE id = ?", (str(ar["id"]),))

                    conn.execute(
                        """
                        UPDATE im_messages
                        SET is_recalled = 1,
                            recalled_at = ?,
                            recalled_by = ?,
                            content = '',
                            payload_json = '{}',
                            attachment_id = NULL,
                            mention_user_ids_json = '[]',
                            mention_all = 0
                        WHERE id = ?
                        """,
                        (now_iso, aid, clean_msg_id),
                    )

                    # 对受影响的群成员重算 last_mention_seq（仅扫描 cur_mseq == msg_seq 且 seq < msg_seq）
                    if access.conv_type in ("group", "library_group") and (
                        old_mention_all or old_mention_ids
                    ):
                        affected_uids = {
                            int(mr["user_id"])
                            for mr in conn.execute(
                                "SELECT user_id FROM im_members"
                                " WHERE conversation_id = ? AND last_mention_seq = ?",
                                (conv_id, msg_seq),
                            ).fetchall()
                        }

                        if affected_uids:
                            recomputed: dict[int, int] = {uid: 0 for uid in affected_uids}
                            unresolved = set(affected_uids)
                            cursor = conn.execute(
                                """
                                SELECT seq, sender_id, mention_all, mention_user_ids_json
                                FROM im_messages
                                WHERE conversation_id = ?
                                  AND seq < ?
                                  AND is_recalled = 0
                                  AND (mention_all = 1 OR mention_user_ids_json != '[]')
                                ORDER BY seq DESC
                                """,
                                (conv_id, msg_seq),
                            )
                            try:
                                for rr in cursor:
                                    if not unresolved:
                                        break
                                    r_seq = int(rr["seq"])
                                    r_sender = int(rr["sender_id"])
                                    r_all = bool(rr["mention_all"])
                                    r_ids = set(_safe_json_int_list(rr["mention_user_ids_json"]))
                                    matched = [
                                        uid
                                        for uid in unresolved
                                        if uid != r_sender and (r_all or uid in r_ids)
                                    ]
                                    for uid in matched:
                                        recomputed[uid] = r_seq
                                        unresolved.discard(uid)
                            finally:
                                cursor.close()

                            for uid, new_mseq in recomputed.items():
                                conn.execute(
                                    "UPDATE im_members SET last_mention_seq = ?"
                                    " WHERE conversation_id = ? AND user_id = ?",
                                    (new_mseq, conv_id, uid),
                                )

                    # 若撤回的是最新消息，更新会话预览与 last_sender_id
                    if msg_seq == int(access.conv["last_seq"] or 0):
                        updated_preview = f"{actor_name} 撤回了一条消息"
                        conn.execute(
                            """
                            UPDATE im_conversations
                            SET last_message_preview = ?, last_sender_id = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (updated_preview, aid, now_iso, conv_id),
                        )

                    if access.conv_type == "library_group":
                        recipient_ids = sorted(access.live_member_ids or ())
                    else:
                        recipient_ids = [
                            int(r["user_id"])
                            for r in conn.execute(
                                "SELECT user_id FROM im_members WHERE conversation_id = ?",
                                (conv_id,),
                            ).fetchall()
                        ]

                msg_row = self._fetch_message_row(conn, clean_msg_id)

        if msg_row is None:
            raise ImError(ErrorCode.IM_MESSAGE_NOT_FOUND, "消息不存在", status_code=404)
        msg_dto = self._format_fetched_message(msg_row)
        if already_recalled:
            return {"message": msg_dto}

        # 事务提交后尽力删盘（捕获 OSError/WinError 32，不回滚 DB 也不报错）
        for rel in rel_paths_to_unlink:
            _safe_unlink_rel_path(self.files_dir, rel)  # type: ignore[attr-defined]

        ev_data: dict = {
            "conversation_id": conv_id,
            "message_id": clean_msg_id,
            "seq": msg_seq,
            "recalled_by": aid,
            "recalled_by_name": actor_name,
        }
        if updated_preview is not None:
            ev_data["last_message_preview"] = updated_preview
        _safe_notify(recipient_ids, event_bus.IM_MESSAGE_RECALLED, ev_data)

        return {"message": msg_dto}
