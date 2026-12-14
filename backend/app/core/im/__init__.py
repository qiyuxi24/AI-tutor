"""即时通讯核心模块（`im-core`）：独立存储 `DATA_ROOT/im/im.db`、好友体系、隐私门禁与三类会话。"""
from app.core.im.schema import connect_im_db, ensure_im_schema
from app.core.im.store import (
    DELETED_USER_NAME,
    ImError,
    ImPrivacyBlockedError,
    ImRateLimitedError,
    ImStore,
    im_store,
)

__all__ = [
    "DELETED_USER_NAME",
    "ImError",
    "ImPrivacyBlockedError",
    "ImRateLimitedError",
    "ImStore",
    "connect_im_db",
    "ensure_im_schema",
    "im_store",
]
