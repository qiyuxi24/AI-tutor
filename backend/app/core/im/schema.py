"""IM 独立数据库（`DATA_ROOT/im/im.db`）完整 7 表建表与连接约定。

约定（见 `spec/SPEC-im-core.md`）：
- `sqlite3.connect(..., check_same_thread=False, timeout=10.0)`
- 先设 `PRAGMA busy_timeout = 10000`，再设 `PRAGMA journal_mode = WAL` 与 `PRAGMA foreign_keys = ON`
  （切 WAL 本身会短暂持写锁，先设 busy_timeout 可防首次并发打开时瞬间报 database is locked）。
- 一次建齐全部 7 张表（含 `im_messages` / `im_attachments`），保证删群与删号清理零缺表分支。
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

IM_TABLES: frozenset[str] = frozenset(
    {
        "im_user_settings",
        "im_friendships",
        "im_friend_requests",
        "im_conversations",
        "im_members",
        "im_messages",
        "im_attachments",
    }
)

IM_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS im_user_settings (
    user_id INTEGER PRIMARY KEY,
    allow_stranger_dm INTEGER NOT NULL DEFAULT 1,
    allow_stranger_group_invite INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS im_friendships (
    user_low_id INTEGER NOT NULL,
    user_high_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_low_id, user_high_id),
    CHECK (user_low_id < user_high_id)
);
CREATE INDEX IF NOT EXISTS idx_im_friendships_high ON im_friendships(user_high_id);

CREATE TABLE IF NOT EXISTS im_friend_requests (
    id TEXT PRIMARY KEY,
    from_user_id INTEGER NOT NULL,
    to_user_id INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected')),
    created_at TEXT NOT NULL,
    handled_at TEXT,
    CHECK (from_user_id != to_user_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_im_fr_pending_pair
    ON im_friend_requests(from_user_id, to_user_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_im_fr_to_status ON im_friend_requests(to_user_id, status);
CREATE INDEX IF NOT EXISTS idx_im_fr_from_status ON im_friend_requests(from_user_id, status);

CREATE TABLE IF NOT EXISTS im_conversations (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL CHECK (type IN ('dm', 'group', 'library_group')),
    name TEXT NOT NULL DEFAULT '',
    owner_id INTEGER,
    dm_pair_key TEXT UNIQUE,
    library_id TEXT UNIQUE,
    archived INTEGER NOT NULL DEFAULT 0,
    last_seq INTEGER NOT NULL DEFAULT 0,
    last_message_at TEXT,
    last_message_preview TEXT NOT NULL DEFAULT '',
    last_sender_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_im_conv_updated
    ON im_conversations(COALESCE(last_message_at, updated_at) DESC);

CREATE TABLE IF NOT EXISTS im_members (
    conversation_id TEXT NOT NULL REFERENCES im_conversations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'member')),
    last_read_seq INTEGER NOT NULL DEFAULT 0,
    last_mention_seq INTEGER NOT NULL DEFAULT 0,
    joined_at TEXT NOT NULL,
    PRIMARY KEY (conversation_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_im_members_user ON im_members(user_id);

CREATE TABLE IF NOT EXISTS im_messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES im_conversations(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    msg_type TEXT NOT NULL CHECK (msg_type IN ('text', 'image', 'file', 'library_card', 'node_card')),
    content TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    attachment_id TEXT,
    reply_to_id TEXT,
    mention_user_ids_json TEXT NOT NULL DEFAULT '[]',
    mention_all INTEGER NOT NULL DEFAULT 0,
    is_recalled INTEGER NOT NULL DEFAULT 0,
    recalled_at TEXT,
    recalled_by INTEGER,
    client_msg_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (conversation_id, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_im_msg_client_idem
    ON im_messages(conversation_id, sender_id, client_msg_id)
    WHERE client_msg_id IS NOT NULL AND client_msg_id != '';
CREATE INDEX IF NOT EXISTS idx_im_msg_conv_seq ON im_messages(conversation_id, seq DESC);

CREATE TABLE IF NOT EXISTS im_attachments (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES im_conversations(id) ON DELETE CASCADE,
    uploader_id INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('image', 'file')),
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    rel_path TEXT NOT NULL,
    message_id TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_im_att_msg
    ON im_attachments(message_id) WHERE message_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_im_att_orphan ON im_attachments(message_id, created_at);
"""

_SCHEMA_CACHE_LOCK = threading.Lock()
_INITIALIZED_DB_PATHS: set[str] = set()


def ensure_im_schema(conn: sqlite3.Connection) -> None:
    """幂等确保 7 张 IM 表与全部索引齐全。"""
    existing = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'im_%'"
        ).fetchall()
    }
    if IM_TABLES <= existing:
        return
    conn.executescript(IM_SCHEMA_SQL)


def connect_im_db(db_path: Path) -> sqlite3.Connection:
    """打开 IM SQLite 连接并配置 busy_timeout / WAL / FK=ON / 完整 schema（带路径级初始化缓存）。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_key = str(db_path.resolve())
    file_ready = db_path.exists() and db_path.stat().st_size > 0
    with _SCHEMA_CACHE_LOCK:
        skip_schema = file_ready and resolved_key in _INITIALIZED_DB_PATHS

    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        # 必须先设 busy_timeout 再切 WAL，避免并发首次建库时 PRAGMA journal_mode=WAL 瞬间报 locked
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        if not skip_schema:
            ensure_im_schema(conn)
            with _SCHEMA_CACHE_LOCK:
                _INITIALIZED_DB_PATHS.add(resolved_key)
    except BaseException:
        conn.close()
        raise
    return conn
