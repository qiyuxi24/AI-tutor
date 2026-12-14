"""IM 子系统共享常量、领域异常与纯辅助函数。"""
from __future__ import annotations

import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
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
