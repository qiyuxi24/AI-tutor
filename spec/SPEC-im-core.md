# Spec: `im-core` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map-im.md](capability-map-im.md)  
> **Module id**: `im-core`  
> **Depends on**: `library-core`, `collab-locks-lineage`

---

## Objective

建立即时通讯模块的**独立存储底座（`DATA_ROOT/im/im.db`）、限流与错误码、好友体系、陌生人隐私门禁、三类会话（`dm` / `group` / 以 `knowledge.db` 为真值源的 `library_group`）与 `backend-admin` 多方删号清理**：
1. **单向零耦合**：不向 `library_collab.py` 或 `library_store.py` 注入任何 IM 回调；`library_group` 成员鉴权、群名与归档状态实时以 `knowledge.db`（`libraries` + `library_members`）为准，彻底消除跨库写裂脑。
2. **明确非空 JSON 契约**：全部端点返回完整非空 JSON（兼容 Android `ApiClient`），并在列表/设置接口附带 `current_user_id` / `user_id`。
3. **测试与仓库安全隔离**：`.gitignore` 忽略 `/data/im/`；`backend/tests/conftest.py` 与 `backend-admin/tests/test_admin_api.py` 均新增 `autouse` IM 隔离夹具，确保绝不污染真实 `data/im/`。

---

## Storage, Concurrency & EventBus Foundation

- **存储路径唯一声明**（`backend/app/core/storage.py`，镜像至 `backend-admin/app/core/config.py` 支持 `ADMIN_IM_DIR` 覆写，并由 `backend/tests/test_storage_paths.py` 锁死一致性）：
  - `storage.im_dir() -> DATA_ROOT / "im"`
  - `storage.im_db() -> DATA_ROOT / "im" / "im.db"`
  - `storage.im_files_dir() -> DATA_ROOT / "im" / "files"`
- **SQLite 连接约定**：`sqlite3.connect(..., timeout=10.0)` + `PRAGMA journal_mode = WAL` + `PRAGMA foreign_keys = ON` + `PRAGMA busy_timeout = 10000`；所有多语句写入使用 `BEGIN IMMEDIATE` 事务（如需交叉读 `knowledge.db`，严格遵循「仅对 `knowledge.db` 只读查询，绝不反向持写锁」防死锁）。
- **活跃非系统用户统一判据**（兼容历史 `users.status IS NULL` 账号）：
  `COALESCE(status, 'active') != 'disabled' AND COALESCE(role, 'user') != 'system' AND username != 'plaza_official'`。
- **EventBus 基础加固**（`backend/app/core/event_bus.py`）：
  - 注册 4 个常量：`IM_MESSAGE_CREATED = "im_message_created"`、`IM_MESSAGE_RECALLED = "im_message_recalled"`、`IM_CONVERSATION_UPDATED = "im_conversation_updated"`、`IM_FRIEND_EVENT = "im_friend_event"`（全部瞬态 `persist=False`）。
  - 队列设置上限 `maxsize=256`（满时丢弃最旧帧防 OOM），单用户活跃订阅上限 `8`（超出时清理最早连接）。
- **限流器**（`backend/app/core/rate_limiter.py`）：新增单进程滑动窗口限流器，超限返回 `429 [E-IM-012]` + `Retry-After`：
  - `im_search_limiter`: `30 / 60s`
  - `im_friend_req_limiter`: `10 / 300s`
  - `im_group_create_limiter`: `5 / 300s`
  - `im_message_limiter`: `30 / 60s`（供 `im-messages-realtime` 使用）
  - `im_attachment_limiter`: `10 / 60s`（供 `im-messages-realtime` 使用）

---

## Complete Schema (`backend/app/core/im/schema.py`, 一次建齐全部 7 表)

```sql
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

-- 消息与附件表提前建表，确保删群/删号清理零缺表分支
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
```

---

## Error Codes (`backend/app/core/error_codes.py`)

`E-IM-001` (`IM_CONVERSATION_NOT_FOUND`, 404) / `E-IM-002` (`IM_ACCESS_DENIED`, 403) / `E-IM-003` (`IM_STRANGER_DM_BLOCKED`, 403) / `E-IM-004` (`IM_STRANGER_GROUP_BLOCKED`, 403) / `E-IM-005` (`IM_FRIEND_REQUEST_INVALID`, 400/404) / `E-IM-006` (`IM_INVALID_OPERATION`, 400) / `E-IM-007` (`IM_MESSAGE_NOT_FOUND`, 404) / `E-IM-008` (`IM_RECALL_EXPIRED`, 400) / `E-IM-009` (`IM_ATTACHMENT_INVALID`, 400/413/415) / `E-IM-010` (`IM_ATTACHMENT_NOT_FOUND`, 404) / `E-IM-011` (`IM_CARD_ACCESS_DENIED`, 403/404) / `E-IM-012` (`IM_RATE_LIMITED`, 429).

隐私拦截（`E-IM-003` / `E-IM-004`）返回 `JSONResponse(status_code=403, content={"detail": msg, "blocked_users": [{"user_id": int, "username": str}]})`——既兼容现有 `detail` 提示解析，又让前端一键弹出「发送好友申请」。

---

## Exact API Contracts (`/api/v1/im/*`, 全部返回非空 JSON)

1. **`GET /api/v1/im/users/search?q=<kw>&limit=20`**（限流 `im_search_limiter`；`q.strip()` 长度 `1..50`，为空返 `{"items": []}`；`limit` 限 `1..20`）：
   - 仅检索活跃非系统用户（排除自己）；批量查好友/申请/隐私设置。
   - 返回：`{"items": [{"user_id", "username", "is_friend", "pending_request_direction": "outgoing"|"incoming"|null, "pending_request_id": str|null, "allow_stranger_dm": bool, "allow_stranger_group_invite": bool}]}`
2. **`GET /api/v1/im/settings`** → `{"user_id": int, "allow_stranger_dm": bool, "allow_stranger_group_invite": bool}`
3. **`PATCH /api/v1/im/settings`** body `{allow_stranger_dm?: bool, allow_stranger_group_invite?: bool}` → 同上结构。
4. **`GET /api/v1/im/friends`** → `{"items": [{"user_id", "username", "created_at", "dm_conversation_id": str|null}]}`（按 `username ASC`；已注销用户回落 `"已注销用户"`）。
5. **`GET /api/v1/im/friend-requests`** → `{"incoming": [FriendRequestDto], "outgoing": [FriendRequestDto], "pending_incoming_count": int}`（默认仅返回 `status='pending'` 申请，每项 `{id, from_user_id, from_username, to_user_id, to_username, note, status, created_at, handled_at}`）。
6. **`POST /api/v1/im/friend-requests`**（限流 `im_friend_req_limiter`）body `{"target_user_id"?: int, "target_username"?: str, "note"?: str (≤100字)}`（二选一，同时传且冲突返回 `400 [E-IM-006]`）：
   - 禁加自己（`400 [E-IM-006]`）、目标不存在或禁用/系统号（`404 [E-AUTH-003]`）、已是好友（`400 [E-IM-006]`）。
   - 若对方存在发给自己的 `pending` 申请：`BEGIN IMMEDIATE` 内将对方申请标为 `accepted` + 写入 `im_friendships`，通知双方 `im_friend_event(action="request_accepted")`，返回 `200 {"auto_accepted": true, "request": ..., "friend": ...}`。
   - 若自己已发 `pending` 申请：幂等返回 `200 {"auto_accepted": false, "request": ..., "friend": null}`。
   - 若距上次被对方 `rejected` 不足 60 秒：防骚扰拒绝（`429 [E-IM-012]`）；否则创建新 `pending`（`201 {"auto_accepted": false, "request": ..., "friend": null}`）并通知对方 `im_friend_event(action="request_received")`。
7. **`POST /api/v1/im/friend-requests/{request_id}/accept`** → `to_user_id != actor` 返 `403 [E-IM-002]`；非 `pending` 返 `400 [E-IM-005]`；申请方已禁用/删号返 `400 [E-IM-005]`；原子写入 `im_friendships` 并推 `im_friend_event(action="request_accepted")`，返回 `200 {"request": ..., "friend": ...}`。
8. **`POST /api/v1/im/friend-requests/{request_id}/reject`** → 校验同上，置 `rejected` 并推 `im_friend_event(action="request_rejected")`，返回 `200 {"request": ...}`。
9. **`DELETE /api/v1/im/friends/{friend_user_id}`** → 双向删除好友（幂等，本非好友返 `200 {"deleted": false, "friend_user_id": uid}`，删除成功返 `200 {"deleted": true, "friend_user_id": uid}` 并推 `im_friend_event(action="friend_removed")`；不删历史 DM）。
10. **`GET /api/v1/im/conversations?type=all|dm|group|library_group`**（无效 `type` 返 `400 [E-IM-006]`）：
    - **读期自动对齐 `library_group`**：查询 `knowledge.db` 中 `actor` 为所有者或成员的全部知识库：
      - 若某共享库（总人数 ≥ 2）尚无 `library_group`，按需 `INSERT OR IGNORE` 创建会话记录并初始化 `im_members` 游标（`last_read_seq = last_seq`）；
      - 若某既有 `library_group` 对应库已删除，标记 `archived = 1`；若 `actor` 已不再是该库成员，跳过不返回（无权访问）。
      - `display_name` 规则：`dm` → 对方用户名（缺失回落 `"已注销用户"`）；`group` → `conv.name`；`library_group` → 实时读取 `knowledge.db` 最新库名（库已删则回落 `conv.name`）。
    - 返回：`{"current_user_id": int, "items": [ConversationDto], "total_unread_count": int, "pending_friend_requests": int}`（`archived=1` 的已归档会话仍保留在列表供只读查阅历史，但 `unread_count` 计入逻辑不变且前端展示「已归档 · 只读」标识）。
11. **`POST /api/v1/im/conversations/dm`** body `{"target_user_id"?: int, "target_username"?: str}`：
    - 禁自聊（`400 [E-IM-006]`）；目标不存在/禁用/系统号（`404 [E-AUTH-003]`）。
    - 若 DM 已存在：**直接幂等返回 `200 {"conversation": ...}`**（允许打开看历史；发消息与传附件由 `POST /messages` 与 `POST /attachments` 强检 `allow_stranger_dm`）。
    - 若 DM 不存在：非好友且目标 `allow_stranger_dm == 0` → `403 [E-IM-003]`（附 `blocked_users`）；否则 `BEGIN IMMEDIATE` 按 `dm_pair_key` 创建（`201 {"conversation": ...}`）并通知对方 `im_conversation_updated(action="created")`。
12. **`POST /api/v1/im/conversations/group`**（限流 `im_group_create_limiter`）body `{"name": str (strip后 1..40字), "member_user_ids"?: [int], "member_usernames"?: [str]}`：
    - 受邀人数上限 `50`（群总人数上限 `200`）；允许单人建空群或拉多人，创建者始终去重保留 `role='owner'`。
    - 校验所有受邀者为活跃非系统用户（缺失返 `404 [E-AUTH-003]`），并校验非好友且 `allow_stranger_group_invite == 0` → 整次原子拒绝 `403 [E-IM-004]`（附完整 `blocked_users` 列表）。
    - 返回 `201 {"conversation": ..., "members": [...]}` 并通知全体成员 `im_conversation_updated(action="created")`。
13. **`POST /api/v1/im/conversations/library/{library_id}`**：
    - 调 `resolve_library_access(actor_id=actor, library_id=library_id, action="read", required=True, store=lib_store)`（捕获 `HTTPException` 映射 `403/404 [E-IM-002]`），拒绝 `ctx.role == "public_viewer"`（`403 [E-IM-002]`）。
    - 幂等获取/创建该库唯一 `library_group`（允许单人所有者提前开启），确保调用方 `im_members` 游标存在（新加入设 `last_read_seq = conv.last_seq`），返回 `200 {"conversation": ..., "members": [...]}`。
14. **`GET /api/v1/im/conversations/{conv_id}`**：
    - `library_group` 实时经 `knowledge.db` 校验活跃成员资格并组装实时成员列表（`owner` = 库所有者，其余 = `member`）；`dm`/`group` 查 `im_members`。非成员返 `403 [E-IM-002]`。
    - 返回：`{"conversation": ..., "members": [{"user_id", "username", "role", "joined_at", "is_friend"}]}`。
15. **`PATCH /api/v1/im/conversations/{conv_id}`** body `{"name": str (strip后 1..40字)}`：仅自建 `group` 的 `owner` 可改名（`dm`/`library_group` 返 `400 [E-IM-006]`），返回 `200 {"conversation": ...}` 并推送 `im_conversation_updated(action="renamed")`。
16. **`POST /api/v1/im/conversations/{conv_id}/members`** body `{"user_ids"?: [int], "usernames"?: [str]}`：
    - 仅未归档自建 `group` 活跃成员可拉人（单次 ≤50，群总人数 ≤200，`library_group`/`dm` 返 `400 [E-IM-006]`）。
    - 校验目标存在/活跃，过滤已在群者；新拉入者中若有非好友且 `allow_stranger_group_invite == 0` → 原子拒绝 `403 [E-IM-004]`（附 `blocked_users`）。新成员初始化 `last_read_seq = conv.last_seq`。
    - 返回 `200 {"conversation": ..., "members": [...], "added_user_ids": [...]}` 并通知全体成员 `im_conversation_updated(action="member_added")`。
17. **`DELETE /api/v1/im/conversations/{conv_id}/members/{member_user_id}`**：
    - 仅自建 `group` 支持（`dm`/`library_group` 返 `400 [E-IM-006]`）。
    - **主动退群（`member_user_id == actor`）**：任意成员（含 `owner`）可退群；若 `owner` 退出且仍有剩余成员，按 `ORDER BY joined_at ASC, user_id ASC` 自动转让 `owner_id` 与 `role='owner'`；若为最后一人，原子解散删群并异步/后置清理 `im/files/{conv_id}/`。
    - **群主踢人（`member_user_id != actor`）**：仅 `owner` 可操作（否则 `403 [E-IM-002]`）；目标不在群返 `404 [E-IM-006]`。
    - 返回 `200 {"removed_user_id": int, "dissolved": bool, "new_owner_id": int|null}`，并向原成员 + 被移出者推送 `im_conversation_updated(action="member_removed"|"deleted", removed_user_id=...)`。
18. **`DELETE /api/v1/im/conversations/{conv_id}`**：仅自建 `group` 的 `owner` 可解散（`BEGIN IMMEDIATE` 删 DB 行，提交后 `shutil.rmtree(im_files_dir / conv_id, ignore_errors=True)`），推送 `im_conversation_updated(action="deleted")` 给原全体成员，返回 `200 {"deleted": true, "conversation_id": conv_id}`。

---

## Multi-Party Account Deletion (`backend-admin/app/core/db.py::purge_im_user`)

删除用户 `U` 时，在 `purge_user_storage(user_id)` 中以 `PRAGMA foreign_keys = ON` + `busy_timeout = 10000` + `BEGIN IMMEDIATE` 执行：
1. 删除 `im_user_settings (user_id=U)`、`im_friendships (user_low_id=U OR user_high_id=U)`、`im_friend_requests (from_user_id=U OR to_user_id=U)`；
2. 归档 `U` 拥有的 `library_group`（`UPDATE im_conversations SET archived=1 WHERE type='library_group' AND owner_id=U`）；
3. 归档含 `U` 的 `dm`（`archived=1`，保留对方历史只读，缺失用户显示 `"已注销用户"`）；
4. 对 `U` 为 `owner` 的自建 `group`：按 `(joined_at ASC, user_id ASC)` 转让给最早剩余成员；
5. 删除 `im_members WHERE user_id = U`，删除 `U` 未绑定的孤儿 `im_attachments (uploader_id=U AND message_id IS NULL)`；
6. 找出已无任何 `im_members` 剩余的会话，显式删除其 `im_attachments`、`im_messages`、`im_conversations`；
7. 事务提交后 `unlink` 收集的孤儿文件并 `shutil.rmtree` 清理被删除会话的附件目录。

---

## Testing Strategy & Success Criteria

- `backend/tests/test_im_core.py`：覆盖好友双向成友/拒绝冷却/删好友、陌生人私聊与拉群隐私强拦截（含 `blocked_users`）、DM 幂等并发、自建群改名/拉人/踢人/群主退群确定性继承/解散、`library_group` 以 `knowledge.db` 为真值源（库成员移除立即 403、库改名实时反映、删库自动归档）、遗留 `status IS NULL` 用户可搜索、限流 429。
- `backend/tests/test_storage_paths.py` + `backend-admin/tests/test_admin_api.py`：镜像路径一致性与 `purge_im_user` 完整回归（验证群主继承、DM 归档保留对方记录、0 成员群与文件彻底清理）。
- `backend/tests`、`backend-admin/tests`、`ruff check` 全绿，`.gitignore` 包含 `/data/im/`。
