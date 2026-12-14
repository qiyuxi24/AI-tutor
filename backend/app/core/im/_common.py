"""IM 子系统共享常量、领域异常与纯辅助函数。"""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Iterable, Optional

from app.core import event_bus
from app.core.error_codes import ErrorCode

logger = logging.getLogger("ai-tutor")

DELETED_USER_NAME = "已注销用户"

MAX_SEARCH_QUERY_LEN = 50
MAX_FRIEND_NOTE_LEN = 100
FRIEND_REJECT_COOLDOWN_SECONDS = 60.0
MAX_GROUP_NAME_LEN = 40
MAX_GROUP_INVITE_BATCH = 50
MAX_GROUP_MEMBERS = 200

_ACTIVE_USER_WHERE = (
    "COALESCE(status, 'active') != 'disabled'"
    " AND COALESCE(role, 'user') != 'system'"
    " AND username != 'plaza_official'"
)

_VALID_CONV_TYPES = frozenset({"all", "dm", "group", "library_group"})


class ImError(Exception):
    """IM 领域异常基类，路由层统一转换为带错误码的 HTTPException。"""

    def __init__(
        self,
        error_code: tuple[str, str],
        detail: str = "",
        *,
        status_code: int = 400,
    ):
        self.error_code = error_code
        self.detail = detail
        self.status_code = int(status_code)
        super().__init__(detail or error_code[1])


class ImPrivacyBlockedError(ImError):
    """陌生人隐私拦截（E-IM-003 / E-IM-004），附带结构化 blocked_users 列表。"""

    def __init__(
        self,
        error_code: tuple[str, str],
        blocked_users: list[dict],
        detail: str = "",
    ):
        self.blocked_users = blocked_users
        super().__init__(error_code, detail=detail, status_code=403)


class ImRateLimitedError(ImError):
    """业务级限流/防骚扰冷却（E-IM-012），附带 Retry-After 秒数。"""

    def __init__(self, retry_after: int, detail: str = ""):
        self.retry_after = max(1, int(retry_after))
        super().__init__(ErrorCode.IM_RATE_LIMITED, detail=detail, status_code=429)


def _utc_iso_now() -> str:
    """固定定长 UTC ISO-8601（含微秒与 Z 结尾，保证字典序与真实时序严格一致）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_iso_ts(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _escape_like(text: str) -> str:
    """转义 SQL LIKE 通配符（配合 ESCAPE '\\'）。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def canonical_pair(user_a: int, user_b: int) -> tuple[int, int]:
    a, b = int(user_a), int(user_b)
    return (a, b) if a < b else (b, a)


def dm_pair_key(user_a: int, user_b: int) -> str:
    low, high = canonical_pair(user_a, user_b)
    return f"{low}:{high}"


def _peer_from_pair_key(pair_key: Optional[str], actor_id: int) -> Optional[int]:
    if not pair_key or ":" not in pair_key:
        return None
    left, right = pair_key.split(":", 1)
    try:
        low, high = int(left), int(right)
    except ValueError:
        return None
    return high if int(actor_id) == low else low


def _safe_notify(user_ids: Iterable[int], event_type: str, data: dict) -> None:
    """瞬态推送（persist=False），单人异常静默隔离，绝不污染已提交业务。"""
    for uid in sorted({int(u) for u in user_ids if u is not None}):
        try:
            event_bus.notify(uid, event_type, data, persist=False)
        except Exception as exc:  # noqa: BLE001
            logger.debug("IM SSE 推送失败 (uid=%s, type=%s): %s", uid, event_type, exc)


def _is_safe_path_segment(segment: str) -> bool:
    """只允许单个安全路径段：拒绝空串、`.`、`..` 以及任何路径分隔符或 NUL。"""
    if not segment or segment in (".", ".."):
        return False
    if "/" in segment or "\\" in segment or "\x00" in segment:
        return False
    return True


def _safe_rmtree_conv_dir(files_root: Path, conv_id: str) -> bool:
    """严格边界受控地删除 `im/files/{conv_id}/`，绝不越界或误删 `files` 根目录。"""
    if not _is_safe_path_segment(conv_id):
        logger.warning("拒绝删除非法会话附件目录名: %r", conv_id)
        return False
    if not files_root.exists():
        return False
    try:
        resolved_root = files_root.resolve()
        conv_dir = (files_root / conv_id).resolve()
        conv_dir.relative_to(resolved_root)
        if conv_dir == resolved_root:
            logger.warning("拒绝删除 IM 附件根目录: %s", conv_dir)
            return False
    except (OSError, ValueError):
        return False
    shutil.rmtree(conv_dir, ignore_errors=True)
    return True


@dataclass(frozen=True)
class ConvAccessContext:
    """会话实时鉴权结果（供消息与附件子系统共用）。"""

    conv: sqlite3.Row
    conv_id: str
    conv_type: str
    my_role: str
    is_archived: bool
    live_member_ids: Optional[set[int]] = None
    live_owner_id: Optional[int] = None
    live_library_name: Optional[str] = None


def _resolve_conv_access(
    store,
    conn: sqlite3.Connection,
    actor_id: int,
    conv_id: str,
    *,
    require_not_archived: bool = False,
    preloaded_live: Optional[tuple[Optional[dict], bool]] = None,
) -> ConvAccessContext:
    """校验 actor 对会话的活跃成员资格与归档态（`library_group` 实时以 `knowledge.db` 为真值源）。"""
    aid = int(actor_id)
    conv = conn.execute(
        "SELECT * FROM im_conversations WHERE id = ?", (conv_id,)
    ).fetchone()
    if conv is None:
        raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)

    ctype = str(conv["type"])
    if ctype == "library_group":
        lid = str(conv["library_id"] or "")
        if preloaded_live is not None:
            live, ok = preloaded_live
        else:
            live, ok = store._query_library_live_state_ro(lid) if lid else (None, False)
        if not ok:
            raise ImError(
                ErrorCode.COMM_SERVICE_UNAVAIL,
                "知识库服务暂时不可用，请稍后重试",
                status_code=503,
            )
        if live is not None:
            if aid not in live["member_ids"]:
                raise ImError(
                    ErrorCode.IM_ACCESS_DENIED, "无权访问该知识库协作群", status_code=403
                )
            is_archived = bool(conv["archived"])
            if require_not_archived and is_archived:
                raise ImError(
                    ErrorCode.IM_INVALID_OPERATION, "已归档会话不支持该操作", status_code=400
                )
            owner_id = int(live["owner_id"])
            return ConvAccessContext(
                conv=conv,
                conv_id=conv_id,
                conv_type=ctype,
                my_role="owner" if aid == owner_id else "member",
                is_archived=is_archived,
                live_member_ids=set(live["member_ids"]),
                live_owner_id=owner_id,
                live_library_name=str(live["name"] or ""),
            )

        # knowledge.db 明确确认库已删 → 只读归档，回落 im_members 校验历史成员
        mem = conn.execute(
            "SELECT role FROM im_members WHERE conversation_id = ? AND user_id = ?",
            (conv_id, aid),
        ).fetchone()
        if mem is None:
            raise ImError(ErrorCode.IM_ACCESS_DENIED, "无权访问该会话", status_code=403)
        if require_not_archived:
            raise ImError(
                ErrorCode.IM_INVALID_OPERATION, "知识库已删除，协作群已归档为只读", status_code=400
            )
        return ConvAccessContext(
            conv=conv,
            conv_id=conv_id,
            conv_type=ctype,
            my_role=str(mem["role"]),
            is_archived=True,
        )

    mem = conn.execute(
        "SELECT role FROM im_members WHERE conversation_id = ? AND user_id = ?",
        (conv_id, aid),
    ).fetchone()
    if mem is None:
        raise ImError(ErrorCode.IM_ACCESS_DENIED, "无权访问该会话", status_code=403)
    is_archived = bool(conv["archived"])
    if require_not_archived and is_archived:
        raise ImError(
            ErrorCode.IM_INVALID_OPERATION, "已归档会话不支持该操作", status_code=400
        )
    return ConvAccessContext(
        conv=conv,
        conv_id=conv_id,
        conv_type=ctype,
        my_role=str(mem["role"]),
        is_archived=is_archived,
    )


def _assert_dm_sendable(
    store,
    conn: sqlite3.Connection,
    conv: sqlite3.Row,
    actor_id: int,
    *,
    peer_info: Optional[dict] = None,
    peer_checked: bool = False,
) -> None:
    """DM 实时发送前门禁：对方已删号/禁用返 400 E-IM-006；非好友且拒收陌生人私聊返 403 E-IM-003。"""
    if str(conv["type"]) != "dm":
        return
    aid = int(actor_id)
    peer_id = _peer_from_pair_key(conv["dm_pair_key"], aid)
    if peer_id is None:
        raise ImError(ErrorCode.IM_INVALID_OPERATION, "私聊会话状态异常", status_code=400)
    peer = peer_info if peer_checked else store.get_active_user(peer_id)
    if peer is None:
        raise ImError(
            ErrorCode.IM_INVALID_OPERATION, "对方账号已注销或已禁用，无法发送", status_code=400
        )
    if not store.is_friend(aid, peer_id, conn=conn):
        allow_dm, _ = store._batch_settings_map(conn, (peer_id,))[peer_id]
        if not allow_dm:
            raise ImPrivacyBlockedError(
                ErrorCode.IM_STRANGER_DM_BLOCKED,
                blocked_users=[{"user_id": peer_id, "username": peer["username"]}],
                detail=f"用户 {peer['username']} 已关闭陌生人私聊",
            )


def _resolve_contained_path(files_root: Path, rel_path: str) -> Optional[Path]:
    """严格校验 `rel_path` 落在 `files_root` 内部且不等于根目录本身，防路径穿越。"""
    clean_rel = (rel_path or "").strip()
    if not clean_rel or "\x00" in clean_rel:
        return None
    try:
        resolved_root = files_root.resolve()
        candidate = (resolved_root / clean_rel).resolve()
        candidate.relative_to(resolved_root)
        if candidate == resolved_root:
            return None
        return candidate
    except (OSError, ValueError):
        return None


def _safe_unlink_rel_path(files_root: Path, rel_path: str) -> bool:
    """受控尽力删盘（捕获 OSError/WinError 32 仅记日志，绝不阻断已提交事务）。"""
    target = _resolve_contained_path(files_root, rel_path)
    if target is None or not target.exists():
        return False
    try:
        if target.is_file():
            target.unlink()
            return True
    except OSError as exc:
        logger.warning("IM 附件删盘失败（留待日清理回收）path=%s err=%s", rel_path, exc)
    return False
