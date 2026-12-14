# Spec: `im-messages-realtime` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map-im.md](capability-map-im.md)  
> **Module id**: `im-messages-realtime`  
> **Depends on**: `im-core`, `plaza-fork`

---

## Objective

在 `im-core` 之上实现完整的**消息引擎（5 类消息）、流式鉴权附件、权限安全的知识库/知识点分享卡片，以及统一单通道 SSE 实时推送**：
1. 会话内 `seq` 在 `BEGIN IMMEDIATE` 下严格单调递增，支持 `before_seq` 翻历史、`after_seq` 重连补齐（与 `recalled_ids` 同步，杜绝断线遗漏撤回）、`client_msg_id` 幂等去重与 O(1) 未读/`@我` 位点计算；
2. 支持 **5 类消息**（`text` / `image` / `file` / `library_card` / `node_card`），以及**撤回**（发送者 120s 内、群主不限时；DB 先提交后尽力删盘兼容 Windows 文件锁；重算受影响成员 `last_mention_seq`）、**`LEFT JOIN` 动态引用回复**（原消息撤回即自动脱敏为「该消息已撤回」）与**群内 `@成员`/`@所有人`**；
3. 图片/小文件采用 64 KB 流式上传防 OOM、Pillow 25MP 图像校验、无 `.js`/`.svg`/`.html` 安全白名单、RFC 5987 文件名消毒、CSP sandbox 头与未撤回成员鉴权下载；
4. 分享卡片严守私有库边界（私有库仅限在其自身 `library_group` 内分享；公开库可全局分享），节点查询严格按 `(id, library_id, user_id=ctx.owner_id)` 生成脱敏快照；
5. 统一升级既有 `GET /api/v1/knowledge/events` 支持 `Authorization: Bearer` 或 `?token=`（Android 严格仅用 Bearer 头），每 60s 复核 JWT 与用户活跃状态，全部 `im_*` 事件 `persist=False`。

---

## Exact Contracts

### 1. 消息 DTO（REST 与 SSE 共用同一结构）
```json
{
  "id": "msg_...",
  "conversation_id": "conv_...",
  "seq": 12,
  "sender_id": 2,
  "sender_name": "alice",
  "msg_type": "text",
  "content": "@bob 看下这个",
  "payload": {},
  "attachment_id": null,
  "reply_to": {
    "id": "msg_...",
    "seq": 10,
    "sender_id": 3,
    "sender_name": "bob",
    "msg_type": "text",
    "preview": "原消息摘要（已撤回固定为「该消息已撤回」）",
    "is_recalled": false
  },
  "mention_user_ids": [3],
  "mention_all": false,
  "is_recalled": false,
  "recalled_at": null,
  "recalled_by": null,
  "recalled_by_name": null,
  "client_msg_id": "c_...",
  "created_at": "2026-12-14T02:00:00Z"
}
```
- **`payload` 按 `msg_type` 精确定义**：
  - `text`：`{}`
  - `image`：`{"attachment_id": str, "filename": str, "mime_type": str, "size_bytes": int, "width": int, "height": int}`
  - `file`：`{"attachment_id": str, "filename": str, "mime_type": str, "size_bytes": int}`
  - `library_card`：`{"library_id": str, "name": str, "subject": str, "description": str (≤200字), "visibility": "public"|"private", "owner_username": str, "node_count": int, "doc_count": int, "question_count": int, "fork_count": int}`
  - `node_card`：`{"library_id": str, "library_name": str, "visibility": "public"|"private", "node_id": str, "node_name": str, "subject": str, "summary": str (≤200字), "section_count": int}`
- **摘要模板**（`last_message_preview` 与 `reply_to.preview` 共用）：
  - `text`：截断至 60 字符；`image`：`"[图片]"`；`file`：`"[文件] {filename}"`；`library_card`：`"[知识库] {name}"`；`node_card`：`"[知识点] {node_name}"`；已撤回：`"{recalled_by_name} 撤回了一条消息"`（会话预览）/ `"该消息已撤回"`（引用预览）。

### 2. 拉取与已读
- `GET /api/v1/im/conversations/{conv_id}/messages?before_seq=<int>&after_seq=<int>&limit=30`
  - 同时传 `before_seq` 与 `after_seq` → `400 [E-IM-006]`；`limit` 限 `1..100`；非活跃成员（`library_group` 实时查 `knowledge.db`）→ `403 [E-IM-002]`。
  - 返回：`{"items": [MessageDto], "has_more": bool, "recalled_ids": [str]}`（`recalled_ids` 返回该会话最近 100 条已撤回消息 ID，供客户端重连时秒级同步撤回状态，彻底消除 `after_seq` 盲区）。
  - `reply_to` 始终通过 `LEFT JOIN im_messages` 动态解析；批量查 `users.username`（分块 ≤500，缺失回落 `"已注销用户"`）。
- `POST /api/v1/im/conversations/{conv_id}/read` body `{"last_read_seq"?: int}`
  - `last_read_seq < 0` → `400 [E-IM-006]`；缺省取 `conv.last_seq`，钳位至 `[0, conv.last_seq]`，单调更新 `MAX(last_read_seq, clamped)`（`library_group` 惰性 upsert `im_members` 游标）。
  - 返回 `200 {"conversation_id", "last_read_seq", "unread_count", "has_unread_mention", "total_unread_count"}`；向自己其他在线端推 `im_conversation_updated(action="read_synced", last_read_seq=..., unread_count=..., has_unread_mention=...)`。

### 3. 发送消息
- `POST /api/v1/im/conversations/{conv_id}/messages`（限流 `im_message_limiter`）
  - 校验：活跃成员（`403 [E-IM-002]`）、未归档（`archived == 1` → `400 [E-IM-006]`）、`client_msg_id` ≤ 64 字符、`mention_user_ids` ≤ 50 个、`text` 要求 `content.strip()` 1..4000 字（其他类型可选附言 ≤500 字）。
  - `dm` 实时检查：若对方已删号/禁用 → `400 [E-IM-006]`；非好友且对方 `allow_stranger_dm == 0` → `403 [E-IM-003]`（附 `blocked_users`）。
  - `BEGIN IMMEDIATE` 事务内：
    1. 命中 `(conv_id, actor, client_msg_id)` 直接返回 `200 {"message": existing}`；
    2. `reply_to_id` 必须属于同一 `conv_id`（否则 `400 [E-IM-006]`）；
    3. `image`/`file`：原子 `UPDATE im_attachments SET message_id = ? WHERE id = ? AND conversation_id = ? AND uploader_id = ? AND kind = ? AND message_id IS NULL` 断言 `rowcount == 1`（否则 `400 [E-IM-009]`）；
    4. `library_card`/`node_card`：调 `resolve_library_access(actor_id=actor, library_id=lid, action="read", required=True, store=lib_store)`（捕获 `HTTPException` 映射 `E-IM-011`）；若 `ctx.visibility != "public"`，**仅允许**在 `conv.type == "library_group" and conv.library_id == lid` 中分享（否则 `403 [E-IM-011]`）；`node_card` 严格按 `(id=node_id, library_id=ctx.library_id, user_id=ctx.owner_id)` 查节点与小节数，生成脱敏快照；
    5. `dm` 忽略 `mention_all` 与 `mention_user_ids`；群聊过滤为活跃群成员（不含发送者自己），对被提及成员（或全体成员若 `mention_all`）更新 `last_mention_seq = new_seq`（`library_group` 先确保游标行存在）；
    6. 递增 `conv.last_seq`、插入消息、推进发送者 `last_read_seq = new_seq`、更新 `last_message_at` / `last_message_preview` / `last_sender_id`。
  - 提交后向会话全体活跃成员（`library_group` 从 `knowledge.db` 实时取名单）推 `IM_MESSAGE_CREATED`（`persist=False`），返回 `201 {"message": dto}`。

### 4. 撤回消息
- `POST /api/v1/im/messages/{msg_id}/recall`
  - 校验活跃成员 + 未归档；权限：发送者本人需距 `created_at` ≤ 120s（超时 `400 [E-IM-008]`），群主（`group` / `library_group` 的 `owner`）可随时撤回本群内消息（含自己的或成员的）；无权返 `403 [E-IM-002]`（**鉴权先于已撤回幂等判断**）。
  - `BEGIN IMMEDIATE` 内：
    - 置 `is_recalled = 1`、`recalled_at`、`recalled_by = actor`、清空 `content` / `payload_json` / `attachment_id` / `mention_user_ids_json` / `mention_all`；
    - 记录待删附件 `rel_path` 并删除对应 `im_attachments` 行；
    - 对受影响的群成员重算 `last_mention_seq`（查剩余未撤回消息中提及该成员的最大 `seq`，无则 0），彻底消除已撤回消息残留的 `[有人@我]` 红点；
    - 若 `msg.seq == conv.last_seq`，更新 `conv.last_message_preview = f"{actor_name} 撤回了一条消息"` 且 `last_sender_id = actor`。
  - 提交后尽力 `unlink` 物理文件（捕获 `OSError`/`WinError 32` 记日志，留待日清理回收），向全体成员推 `IM_MESSAGE_RECALLED`（含 `recalled_by_name`），返回 `200 {"message": dto}`。

### 5. 安全流式附件上传、鉴权下载与孤儿清理
- `POST /api/v1/im/attachments`（限流 `im_attachment_limiter`；`multipart/form-data`: `conversation_id`, `file`, `kind: auto|image|file = "auto"`）：
  - 校验活跃成员、未归档、DM 陌生人私聊隐私（`E-IM-003`）、单用户未绑定孤儿附件 ≤ 20 个（超出 `429 [E-IM-012]`）。
  - 扩展名白名单：
    - `image`：`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`（禁止 `.svg`），上限 **10 MB**；
    - `file`：`.pdf`, `.txt`, `.md`, `.doc`, `.docx`, `.xls`, `.xlsx`, `.ppt`, `.pptx`, `.csv`, `.json`, `.zip`, `.py`, `.ts`, `.java`, `.kt`, `.c`, `.cpp`, `.h`（**禁止 `.js`/`.html`/`.htm`/`.svg`/`.exe`/`.bat`/`.cmd`/`.ps1`/`.sh`/`.msi`**），上限 **20 MB**。
    - `kind="auto"` 按扩展名归类，客户端发消息时以服务端返回的 `kind` 作为 `msg_type`。
  - 64 KB 流式写入临时文件，读取字节超限立即中止删除临时文件并返回 `413 [E-IM-009]`；图片额外用 **Pillow `Image.open` + `verify()` + 格式白名单 + `width * height <= 25_000_000`** 校验，提取真实 `width`/`height`。
  - 文件名消毒（按 `/` 和 `\` 截 basename，剥离控制字符与 bidi 字符 `\u202a-\u202e`/`\u2066-\u2069`，限 120 字符），落盘 `storage.im_files_dir() / conv_id / f"{att_id}{ext}"`。
  - `BEGIN IMMEDIATE` 再次校验成员与归档后入库（失败则清理磁盘文件），返回 `201 {"attachment_id", "conversation_id", "kind", "filename", "mime_type", "size_bytes", "width"?: int, "height"?: int}`。
- `GET /api/v1/im/attachments/{attachment_id}?download=0|1`：
  - 需 `Authorization: Bearer` JWT；校验活跃成员；校验 `message_id IS NOT NULL`（除非 `uploader_id == actor`）且关联消息 `is_recalled == 0`（否则 `404 [E-IM-010]`）。
  - 响应头强制：`X-Content-Type-Options: nosniff`、`Content-Security-Policy: default-src 'none'; sandbox`、`Cache-Control: private, max-age=3600`；非图片或 `download=1` 加 `Content-Disposition: attachment; filename="<ascii>"; filename*=UTF-8''<encoded>`。
- `prune_orphan_attachments() -> int`（注册进 `main.py::_JOBS`，返回清理总数 `int`）：
  1. `BEGIN IMMEDIATE` 删除 `message_id IS NULL AND created_at < now - 24h` 的数据库行，提交后尽力 `unlink`；
  2. 扫描 `im/files/` 下磁盘文件，对不在 `im_attachments.rel_path` 且 `mtime < now - 600s` 的残留文件执行尽力 `unlink` 并清理空目录。

### 6. 统一 SSE 通道与 Wire 格式
- 升级 `GET /api/v1/knowledge/events`：
  - 认证依赖同时支持 `Authorization: Bearer <jwt>`（优先，Android 专用）与可选查询参数 `?token=<jwt>`（Web `EventSource` 兼容），缺席/无效直接返回 HTTP `401 [E-AUTH-005]`。
  - 返回 `StreamingResponse(..., media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})`。
  - 每 4 次保活心跳（约 60s）复核 `time.time() < token_exp` 与 `_ensure_user_active(user_id)`，失效则立即结束流。
- **Wire 格式**（完全沿用 `event_bus.py:290`）：`data: {"type": "<event_type>", ...}\n\n`（不发送 `event:` 行）：
  - `im_message_created`: `{type, conversation_id, message, conversation_patch: {last_seq, last_message_at, last_message_preview, last_sender_id, last_sender_name}}`
  - `im_message_recalled`: `{type, conversation_id, message_id, seq, recalled_by, recalled_by_name, last_message_preview?}`
  - `im_conversation_updated`: `{type, action, conversation_id, library_id?, removed_user_id?, last_read_seq?, unread_count?, has_unread_mention?}`
  - `im_friend_event`: `{type, action, request_id?, user_id?, username?}`

---

## Testing Strategy (`backend/tests/test_im_messages_realtime.py`)

覆盖：5 类消息发送与 `payload`、`before_seq`/`after_seq` 互斥校验与 `recalled_ids`、`client_msg_id` 幂等、未读与 `read_synced` 多端同步、撤回 120s/群主权限/Windows 安全删盘/重算 `last_mention_seq`/动态引用脱敏、私有库卡片跨群 403 与 `ctx.owner_id` 查节点、64KB 超限 413/Pillow 伪图拒绝/禁 `.js`/`.svg`/未绑定附件越权 404、`prune_orphan_attachments()` 返回 `int` 且兼容 `main.py::_prune_once`、统一 `/api/v1/knowledge/events` Bearer 鉴权 + 4 类 `im_*` 实时推送与 60s 失效断开。
