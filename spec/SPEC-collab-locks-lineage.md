# Spec: `collab-locks-lineage` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map.md](capability-map.md)  
> **Module id**: `collab-locks-lineage`  
> **Depends on**: [SPEC-library-core.md](SPEC-library-core.md) (`library-core`)

---

## Objective

在 `library-core` 的权限骨架上补齐多人共写知识库所需的全部协作能力（**F5 定向邀请协作者 + F6 节点编辑锁与乐观并发防覆盖 + F7 Fork 血缘溯源与贡献者署名**）：

1. **定向邀请协作（F5）**：库所有者可按用户名直接邀请协作者，或生成 128-bit 邀请码（可设 `role`、`max_uses`、`expires_hours` 并支持撤销）；受邀者输入邀请码通过 `BEGIN IMMEDIATE` 原子领取加入；支持成员改权、移除与主动退出，降权/移除自动清锁。
2. **节点编辑锁 + 节点乐观 `version` 并发（F6）**：协作者编辑节点或小节时获取节点级租约锁（默认 120s，附 `lock_token` 防同用户多标签误释，SQL 比较使用 UTC 数值时间戳 `expires_at_ts REAL` 杜绝格式错乱），保护全部 6 个真实节点/小节写端点；同时 `nodes.version` 在同一 `BEGIN IMMEDIATE` 事务内执行乐观 CAS 防静默覆盖，并把 `KnowledgeGraph._manifest_lock` 升级为进程级按 `(owner_id, node_id)` 的互斥锁，彻底消除跨请求小节 manifest 竞态（V1 统一使用节点级 `nodes.version`，不做双层 `manifest.json` 独立小节版本计数器）。
3. **血缘与贡献归属（F7）**：向上追溯 Fork 血缘链（遇到第一个已删或私有祖先即停止并降级展示静态快照，绝不泄露私有库存在性或深层链路）、向下展示公开子 Fork、以及库级协作者贡献统计与节点 `created_by`/`updated_by` 署名。

---

## Tech Stack

- **Runtime**: Python 3.13.13 (`backend/venv/Scripts/python.exe`)
- **Framework**: FastAPI + Pydantic v2 + SQLite 3 (WAL, `BEGIN IMMEDIATE` 原子抢锁/CAS/领码) + EventBus (`notify(..., persist=False)`)
- **Testing**: `pytest` + `fastapi.testclient.TestClient` + `ruff`

---

## Commands

```powershell
# 聚焦运行本模块测试（Windows 沙箱兜底入口）
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests/test_library_invites.py backend/tests/test_node_locks.py backend/tests/test_library_lineage.py -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp_collab

# 运维后台删号联动测试（必须单独运行）
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend-admin/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp_admin

# 全量回归 + Lint
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp
backend/venv/Scripts/python.exe -m ruff check backend/app backend/tests backend/scripts/inspect_graph_quality.py backend-admin/app backend-admin/tests
```

---

## Project Structure

### 新增文件
- `backend/app/core/library_collab.py` — 成员管理、邀请码生命周期（128-bit 生成/原子领取/撤销）、节点编辑锁（原子抢锁/续约/`lock_token` 释锁/owner 强释/他人持锁校验）、血缘链与贡献者聚合的唯一实现
- `backend/tests/test_library_invites.py` — 用户名邀请、邀请码生成/原子领取/并发 `max_uses=1` 防超发/过期/撤销/限流、成员改权/移除/主动退出/自动清锁、`public_viewer` 拒查成员列表测试
- `backend/tests/test_node_locks.py` — 跨库/跨用户锁 IDOR 防护、原子抢锁/续约/中文用户名 409 无编码崩溃/`lock_token` 多标签防误释/到期自动抢占/owner 强释（含通知被踢人）、全部 6 个真实写端点锁拦截、乐观 `expected_version` 409（含 `PUT /node/{id}` 同时改 info+content 只递增 +1）、SSE `NODE_LOCK_CHANGED` 瞬态不落库测试
- `backend/tests/test_library_lineage.py` — 多层 Fork 血缘链、遇私有/已删祖先立即停步且不区分私有/已删、公开子 Fork 过滤、节点 `created_by`/`updated_by` 署名与 `ON DELETE SET NULL` 删号兜底、贡献者统计自洽测试

### 修改文件
- `backend/app/core/error_codes.py` — 新增 `E-LIB-008` ~ `E-LIB-011`（`LIB_NODE_LOCKED`, `LIB_VERSION_CONFLICT`, `LIB_INVITE_INVALID`, `LIB_MEMBER_NOT_FOUND`；`E-LIB-007` 为 `plaza-fork` 的 `LIB_FORK_FAILED`）
- `backend/app/core/rate_limiter.py` — 新增 `invite_accept_rate_limiter`（10 次/300s/用户）与 `member_invite_rate_limiter`（20 次/60s/用户）
- `backend/app/core/event_bus.py` — 注册瞬态事件常量 `NODE_LOCK_CHANGED = "node_lock_changed"`（推送严格调用 `event_bus.notify(uid, NODE_LOCK_CHANGED, payload, persist=False)`）
- `backend/app/core/kg/schema.py` — 新增 `library_invites`、`node_locks` 两张表；`_auto_migrate` 给 `nodes` 补 `version INTEGER NOT NULL DEFAULT 1`、`created_by INTEGER REFERENCES users(id) ON DELETE SET NULL`、`updated_by INTEGER REFERENCES users(id) ON DELETE SET NULL`（老行一次性回填 `version=1, created_by=user_id, updated_by=user_id`）
- `backend/app/core/kg/core.py` — 将 `self._manifest_lock` 升级为进程级按 `(db_path, user_id, node_id)` 的可重入锁获取函数 `_node_manifest_lock(...)`，消除多请求并发写同一 `manifest.json` 竞态
- `backend/app/core/kg/nodes.py`、`mastery.py`、`content.py`、`sections.py` —
  - `mastery.py::update_node_info`（实际存放处）与 `content.py::update_node_content`、`nodes.py::create_node_with_content`、`sections.py::write_section`/`create_section`/`delete_section` 支持 `actor_id`、`expected_version` 与 `bump_version: bool = True`；
  - 在单一 `BEGIN IMMEDIATE` 事务中执行 CAS `UPDATE nodes SET ..., version = version + 1, updated_by = ? WHERE id = ? AND user_id = ? [AND version = ?]`（不匹配抛 `VersionConflictError(current_version)`）。
- `backend/app/api/v1/libraries.py` —
  - **必须将 `POST /libraries/invites/{code}/accept` 注册在 `/{library_id}` 通配路由之前**；
  - 新增 `GET/POST /libraries/{library_id}/members`、`PATCH/DELETE /libraries/{library_id}/members/{member_user_id}`、`GET/POST /libraries/{library_id}/invites`、`DELETE /libraries/{library_id}/invites/{code}`、`GET /libraries/{library_id}/lineage`（全部 `/{library_id}/*` 路由经 `resolve_library_access(..., required=True)` 鉴权）。
- `backend/app/api/v1/knowledge.py` —
  - 新增 `GET/POST/DELETE /knowledge/node/{node_id}/lock`；
  - 对**全部 6 个真实写端点**加他人持锁拦截（`409 [E-LIB-008]`）及乐观 `expected_version` 校验（`409 [E-LIB-009]`）与 `actor_id` 署名：
    1. `PUT /knowledge/node/{node_id}`（同时改 info + content 时只校验一次版本且只递增一次 `version += 1`）
    2. `PUT /knowledge/node/{node_id}/info`
    3. `DELETE /knowledge/node/{node_id}`
    4. `PUT /knowledge/node/{node_id}/section/{section_id}`（注意单数 `section`）
    5. `DELETE /knowledge/node/{node_id}/section/{section_id}`
    6. `POST /knowledge/node/{node_id}/sections/generate`
    （以及 `DELETE /knowledge/graph` 整科删除前检查该学科下是否存在他人持锁节点）；
  - `GET /knowledge/node/{node_id}` 与 `GET /knowledge/node/{node_id}/section/{section_id}` 扩展返回 `version`、`created_by`、`created_by_name`、`updated_by`、`updated_by_name`、`lock`（非库成员的 `public_viewer` 收到 `lock: null`）；
  - 将 `knowledge.py` 内原有全局 `broadcast(GRAPH_UPDATED)` 对库内节点变更改为附带 `library_id` 并按库成员定向通知（保持兼容老无 `library_id` 路径）。
- `backend-admin/app/core/db.py` & `backend-admin/tests/test_admin_api.py` — 除 schema 派生按 `user_id` 自动清理外，删号时同步清理 `library_id IN (SELECT id FROM libraries WHERE user_id = ?)` 的 `library_members`/`library_invites`/`node_locks` 行，杜绝删 owner 后遗留协作者孤儿锁/孤儿成员，并补齐回归测试。
- `backend/scripts/inspect_graph_quality.py` — 同步 `library_invites` / `node_locks` 体检口径。

---

## Data Model & Storage Contract

### 1. `knowledge.db` 新增两张表（`core/kg/schema.py`）

> 所有租约/过期比较在 SQL 层统一使用 **UTC Unix epoch 秒数（`expires_at_ts REAL`）**，ISO8601 字符串（`%Y-%m-%dT%H:%M:%SZ`）仅用于 DTO 展示，彻底杜绝 SQLite `datetime('now')` 与 ISO `'T'` 字典序比较错乱。

```sql
CREATE TABLE IF NOT EXISTS library_invites (
    code          TEXT PRIMARY KEY,               -- 'inv_' + secrets.token_urlsafe(16) (128-bit)
    library_id    TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    user_id       INTEGER NOT NULL REFERENCES users(id), -- 创建邀请码的 owner
    role          TEXT NOT NULL DEFAULT 'viewer', -- 'viewer' | 'editor'
    max_uses      INTEGER NOT NULL DEFAULT 1,     -- 0 = 不限次，>=1 = 限次
    used_count    INTEGER NOT NULL DEFAULT 0,
    expires_at    TEXT,                           -- ISO8601 UTC 展示用
    expires_at_ts REAL,                           -- UTC Unix epoch 秒，SQL 比较唯一真值
    revoked_at    TEXT,                           -- 非 NULL 表示已撤销
    created_at    TEXT NOT NULL                   -- ISO8601 UTC
);
CREATE INDEX IF NOT EXISTS idx_library_invites_lib ON library_invites(library_id);

CREATE TABLE IF NOT EXISTS node_locks (
    node_id       TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    library_id    TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    user_id       INTEGER NOT NULL REFERENCES users(id), -- 持锁用户 ID
    holder_name   TEXT NOT NULL DEFAULT '',              -- 持锁用户名快照
    section_id    TEXT NOT NULL DEFAULT '',              -- 可选：正在编辑的小节 ID
    lock_token    TEXT NOT NULL DEFAULT '',              -- 随机令牌，防同用户多标签误释
    acquired_at   TEXT NOT NULL,                         -- ISO8601 UTC
    expires_at    TEXT NOT NULL,                         -- ISO8601 UTC
    expires_at_ts REAL NOT NULL                          -- UTC Unix epoch 秒，SQL 比较唯一真值
);
CREATE INDEX IF NOT EXISTS idx_node_locks_lib ON node_locks(library_id);
CREATE INDEX IF NOT EXISTS idx_node_locks_user ON node_locks(user_id);
```

### 2. `nodes` 表扩展

- `version INTEGER NOT NULL DEFAULT 1`
- `created_by INTEGER REFERENCES users(id) ON DELETE SET NULL`
- `updated_by INTEGER REFERENCES users(id) ON DELETE SET NULL`
- 小节 `manifest.json` 顶层 `"version": 1` **保持为 manifest 格式版本号不动**；小节正文改动统一计入所属节点的 `nodes.version` 与 `nodes.updated_by`（V1 不在 `manifest.json` 另建第二套小节版本号）。

### 3. 新增错误码（`backend/app/core/error_codes.py`）

| 常量 | 码 | 默认消息 | HTTP 状态码 |
|---|---|---|---|
| `ErrorCode.LIB_NODE_LOCKED` | `E-LIB-008` | 该知识点正在被其他协作者编辑，请稍后再试 | `409 Conflict` |
| `ErrorCode.LIB_VERSION_CONFLICT` | `E-LIB-009` | 知识点已被他人更新，请刷新获取最新版本后再保存 | `409 Conflict` |
| `ErrorCode.LIB_INVITE_INVALID` | `E-LIB-010` | 邀请码无效、已过期或使用次数已满 | `400 Bad Request` |
| `ErrorCode.LIB_MEMBER_NOT_FOUND` | `E-LIB-011` | 协作成员不存在 | `404 Not Found` |

---

## Interface & API Contract

### 1. 协作成员与邀请码管理（`backend/app/api/v1/libraries.py`）

- **`GET /api/v1/libraries/{library_id}/members`**（**仅限 `owner` / `editor` / `viewer`**，拒绝 `public_viewer` 返回 `403 [E-LIB-002]`）
  - 响应 `200 OK`：
    ```json
    {
      "owner": { "user_id": 1, "username": "alice", "role": "owner" },
      "members": [
        { "user_id": 2, "username": "bob", "role": "editor", "invited_by": 1, "created_at": "..." }
      ]
    }
    ```

- **`POST /api/v1/libraries/{library_id}/members`**（`admin` 权限 + `member_invite_rate_limiter`）
  - 请求：`{ "username": "bob", "role": "editor" }`（`role ∈ {"viewer", "editor"}`）。
  - 行为：查 `users WHERE username = ?`（不存在返 `404 [E-AUTH-003]`；owner 自己返 `400 [E-LIB-006]`）；UPSERT `library_members` 并 `notify(target_uid, GRAPH_UPDATED, {"action": "library_invited", "library_id": ..., "role": ...})`。
  - 响应 `201 Created`（已存在更新角色返 `200 OK`）：`{ "user_id": 2, "username": "bob", "role": "editor", "invited_by": 1, "created_at": "..." }`。

- **`PATCH /api/v1/libraries/{library_id}/members/{member_user_id}`**（`admin` 权限）
  - 请求：`{ "role": "viewer" | "editor" }`。目标非成员返 `404 [E-LIB-011]`；目标为 owner 返 `400 [E-LIB-006]`。
  - 副作用：`editor -> viewer` 降级立即释放该成员在该库全部 `node_locks` 并推送 `NODE_LOCK_CHANGED`。
  - 响应 `200 OK`：更新后的成员对象。

- **`DELETE /api/v1/libraries/{library_id}/members/{member_user_id}`**（`owner` 或 **成员本人主动退出**）
  - 目标为 owner 返 `400 [E-LIB-006]`；非成员返 `404 [E-LIB-011]`。
  - 副作用：删除成员行 + 释放该成员在该库下全部 `node_locks` + 逐条推送 `NODE_LOCK_CHANGED`。
  - 响应 `200 OK`：`{ "removed": true, "user_id": 2, "library_id": "lib_..." }`。

- **`GET /api/v1/libraries/{library_id}/invites`**（`admin` 权限）
  - 响应 `200 OK`：`{ "invites": [{ "code", "library_id", "role", "max_uses", "used_count", "remaining_uses" /* null 当 max_uses==0 */, "is_expired": bool, "expires_at", "created_at" }] }`（仅未撤销记录）。

- **`POST /api/v1/libraries/{library_id}/invites`**（`admin` 权限）
  - 请求：`{ "role": "editor", "max_uses": 5, "expires_hours": 168 }`（`expires_hours ∈ 1..720` 默认 `168`；`max_uses ∈ 0..1000` 默认 `1`）。
  - 响应 `201 Created`：单条邀请对象（同上字段）。

- **`DELETE /api/v1/libraries/{library_id}/invites/{code}`**（`admin` 权限）
  - 严格限定 `WHERE code = ? AND library_id = ?` 置 `revoked_at = _utc_iso_now()`（不存在返 `404 [E-LIB-010]`，已撤销幂等 `200`）。
  - 响应 `200 OK`：`{ "revoked": true, "code": "inv_..." }`。

- **`POST /api/v1/libraries/invites/{code}/accept`**（任意已登录用户 + `invite_accept_rate_limiter`；**注册在 `/{library_id}` 之前**）
  - `BEGIN IMMEDIATE` 事务内原子校验与递增 `used_count`：
    - 邀请码不存在 / 已撤销 / `expires_at_ts <= now_ts` / `(max_uses > 0 AND used_count >= max_uses)` → `400 [E-LIB-010]`；
    - 若当前用户已是库 `owner` → 幂等返回 `200`，`joined=false`，不消耗 `used_count`；
    - 若已是成员且当前角色优先级 ≥ 邀请角色 → 幂等返回 `200`，`joined=false`，不消耗 `used_count`；
    - 若新加入或从 `viewer` 升级为 `editor` → 原子 `UPDATE library_invites SET used_count = used_count + 1 WHERE code = ? AND (max_uses = 0 OR used_count < max_uses)`（`rowcount == 0` 返 `400 [E-LIB-010]`）+ UPSERT `library_members`，返回 `joined=true`。
  - 响应 `200 OK`：`{ "library": /* LibrarySummary */, "my_role": "editor" | "viewer" | "owner", "joined": true | false }`。

### 2. 节点编辑锁与乐观并发（`backend/app/api/v1/knowledge.py`）

> **跨库防 IDOR 铁律**：所有 `/knowledge/node/{node_id}/lock` 接口必须**先**打开作用域 `kg = _open_kg(ctx)` 并确认 `node = kg.get_node(node_id)` 非空（不存在返 `404`），再按 `node_id` 与 `node["library_id"]` 读写 `node_locks`；**严禁**不验节点归属直查全局 `node_locks`！

- **`GET /api/v1/knowledge/node/{node_id}/lock`**（仅库成员与 owner；`public_viewer` 返 `403 [E-LIB-002]`）
  - 响应 `200 OK`（自动忽略 `expires_at_ts <= now_ts` 的过期锁）：
    ```json
    {
      "locked": true,
      "node_id": "n_1",
      "library_id": "lib_...",
      "holder_id": 2,
      "holder_name": "bob",
      "section_id": "s01",
      "acquired_at": "2026-12-14T00:10:00Z",
      "expires_at": "2026-12-14T00:12:00Z",
      "ttl_seconds": 118,
      "is_mine": false
    }
    ```
    无锁时：`locked=false, holder_id=null, holder_name="", section_id="", ttl_seconds=0, is_mine=false`。

- **`POST /api/v1/knowledge/node/{node_id}/lock`**（`write` 权限：`owner` / `editor`）
  - 请求体（可选）：`{ "section_id"?: str, "ttl_seconds"?: int, "lock_token"?: str }`（服务端夹取 `ttl_seconds` 至 `30..300`，默认 `120`）。
  - `BEGIN IMMEDIATE` 原子抢锁/续约：
    1. 若无锁、或 `expires_at_ts <= now_ts`、或 `user_id == actor_id` → 生成或复用 `lock_token`，UPSERT 新租约，返回 `200 OK`（含 `lock_token` 与上述锁对象）；
    2. 若他人持有未过期锁 → 返 `409 Conflict`（**不设非 ASCII `X-Lock-Holder` 响应头，避免 Starlette Latin-1 崩溃**），`detail` 为 `"[E-LIB-008] 该知识点正由 {holder_name} 编辑中（剩余约 {ttl} 秒）"`。
  - 副作用：仅当持锁状态发生实质变化（新抢锁或切换持锁人）时，向该库在线其他成员与 owner 调用 `event_bus.notify(uid, NODE_LOCK_CHANGED, payload, persist=False)`。

- **`DELETE /api/v1/knowledge/node/{node_id}/lock`**（`write` 权限，可选 query `?lock_token=...`）
  - 允许释放条件：① `user_id == actor_id` 且（未传 `lock_token` 或 `lock_token` 匹配）；② `ctx.role == "owner"`（强释他人锁）。否则 `403 [E-LIB-003]`；无锁幂等 `200`。
  - 响应 `200 OK`：`{ "released": true, "node_id": "n_1" }`。
  - 副作用：释放成功时推送 `NODE_LOCK_CHANGED`（`locked: false, reason: "released" | "force_released"`）给库内其他在线成员（**owner 强释时也必须通知被踢的 `holder_id`**！）。

- **`NODE_LOCK_CHANGED` 瞬态 SSE Payload 契约**：
  ```json
  {
    "library_id": "lib_...",
    "node_id": "n_1",
    "section_id": "s01",
    "locked": true,
    "holder_id": 2,
    "holder_name": "bob",
    "expires_at": "2026-12-14T00:12:00Z",
    "ttl_seconds": 120,
    "reason": "acquired"
  }
  ```

- **全部 6 个真实写端点的并发守卫矩阵**：

| 端点 | 锁检查 | `expected_version` 传递方式（可选） | 成功副作用 |
|---|---|---|---|
| `PUT /knowledge/node/{node_id}` | 拒他人有效锁 (`409 [E-LIB-008]`) | Body `expected_version` | 单次 `version += 1`、`updated_by=actor_id`，响应附 `version` / `updated_by_name` |
| `PUT /knowledge/node/{node_id}/info` | 拒他人有效锁 (`409 [E-LIB-008]`) | Body `expected_version` | `version += 1`、`updated_by=actor_id`，响应附 `version` / `updated_by_name` |
| `DELETE /knowledge/node/{node_id}` | 拒他人有效锁 (`409 [E-LIB-008]`) | Query `?expected_version=` | 级联删锁 + 推 `NODE_LOCK_CHANGED` |
| `PUT /knowledge/node/{node_id}/section/{section_id}` | 拒他人有效锁 (`409 [E-LIB-008]`) | Body `expected_version`（校验节点 `version`） | 进程级 manifest 锁写小节 + `nodes.version += 1`、`updated_by=actor_id`，响应附 `version` |
| `DELETE /knowledge/node/{node_id}/section/{section_id}` | 拒他人有效锁 (`409 [E-LIB-008]`) | Query `?expected_version=` | 进程级 manifest 锁删小节 + `nodes.version += 1`、`updated_by=actor_id` |
| `POST /knowledge/node/{node_id}/sections/generate` | 拒他人有效锁 (`409 [E-LIB-008]`) | — | 生成完成后 `nodes.version += 1`、`updated_by=actor_id` |

### 3. 血缘溯源与贡献归属（`backend/app/api/v1/libraries.py`）

- **`GET /api/v1/libraries/{library_id}/lineage`**（`read` 权限，经 `resolve_library_access(..., required=True)`）
  - 响应 `200 OK`：
    ```json
    {
      "library_id": "lib_child",
      "fork_count": 3,
      "ancestors": [
        {
          "depth": 1,
          "library_id": "lib_parent",
          "name": "高等数学（上）核心考点",
          "owner_username": "alice",
          "accessible": true
        }
      ],
      "public_forks": [
        {
          "library_id": "lib_grandchild",
          "name": "高数上·考研冲刺版",
          "owner_username": "charlie",
          "fork_count": 1,
          "published_at": "2026-12-14T00:00:00Z"
        }
      ],
      "contributors": [
        { "user_id": 1, "username": "alice", "role": "owner", "created_nodes": 12, "last_updated_nodes": 10 },
        { "user_id": 2, "username": "bob", "role": "editor", "created_nodes": 4, "last_updated_nodes": 6 }
      ]
    }
    ```
  - **隐私与口径硬不变量**：
    - 向上追溯 `ancestors` 最多 10 层且维护 `visited` 防环；**一旦遇到当前用户无权访问的私有源库或已删除源库，立刻停止向上遍历**，仅追加该节点的静态快照（`name=forked_from_name`, `owner_username=forked_from_owner`, `accessible=false`，**不暴露 `deleted` vs `private` 差异**）。
    - `public_forks` 严格 `WHERE forked_from = ? AND visibility = 'public'`。
    - `contributors` 口径精确透明：`created_nodes = COUNT(nodes WHERE created_by = uid)`、`last_updated_nodes = COUNT(nodes WHERE updated_by = uid)`（`SUM(created_nodes) == SUM(last_updated_nodes) == 库节点总数`）；对 `public_viewer` 隐藏无任何节点贡献的私密 `viewer` 成员；按 `role == 'owner'` 置顶、其余按 `created_nodes + last_updated_nodes DESC` 排序。

---

## Business Rules & Invariants

1. **编辑锁非所有者 `study` 禁令不变**：持有编辑锁的 `editor` 仍不能触发 `study` 动作（判分/写掌握度仍返 `403 [E-LIB-004]`）。
2. **降权/退库必清锁**：成员从 `editor` 降级为 `viewer`、被移除或主动退出时，立即删除其在该库的全部 `node_locks` 并逐条发 `NODE_LOCK_CHANGED`。
3. **跨请求 manifest 写安全**：`_SectionsMixin` 全部读写加锁改为进程级 `_node_manifest_lock(db_path, user_id, node_id)`，不再使用按实例隔离的 `self._manifest_lock`。
4. **瞬态通知绝不进离线表**：`NODE_LOCK_CHANGED` 统一传 `persist=False`，不写 `pending_notices`。
5. **非 owner 触发后台小节出题隔离**：`POST /knowledge/node/{node_id}/section/{section_id}/quiz` 保持不污染 owner 学习态，或改为要求 `owner`（或按 `ctx.actor_id` 独立计费不推 owner）。

---

## Error Handling & Edge Cases

| 场景 | 预期行为 |
|---|---|
| 两个 `editor` 并发抢同一节点锁 | `BEGIN IMMEDIATE` 串行化，胜者 `200`，败者 `409 [E-LIB-008]` |
| 中文用户名（如「张三」）持锁被他人撞锁 | 正常返回 `409 [E-LIB-008]`，绝不因非 ASCII HTTP 头抛 `500 UnicodeEncodeError` |
| 持锁人断网未释锁 | `expires_at_ts <= now_ts` 后他人抢锁自动接管 |
| 同一用户开两标签编辑，标签 2 关闭误发 `DELETE /lock` | 携带不同 `lock_token` → 拒绝释放，不误杀标签 1 的有效锁 |
| 并发领取 `max_uses=1` 邀请码 | `BEGIN IMMEDIATE` + 条件 `UPDATE ... WHERE used_count < max_uses`，仅 1 人成功，其余 `400 [E-LIB-010]` |
| 协作者账号被运维后台注销 | `nodes.created_by`/`updated_by` 置 `NULL` 不阻断删号，`LEFT JOIN users` 显示 `"已注销用户"`；删 owner 时同步清除其库下所有 `library_members`/`library_invites`/`node_locks` |

---

## Testing Strategy

1. **`backend/tests/test_library_invites.py`**：用户名邀请 + 限流、128-bit 邀请码生成/原子领取/并发 `max_uses=1`/过期/撤销、`viewer -> editor` 升级与不降级、改权/移除/主动退出自动清锁、`public_viewer` 拒查 `/members`。
2. **`backend/tests/test_node_locks.py`**：跨库/跨用户锁 IDOR 404/403、抢锁/续约/中文名 409/`lock_token` 防误释/到期抢占/owner 强释（含通知被踢人）、全部 6 个写端点锁拦截、乐观 `expected_version` 409（含 `PUT /node/{id}` 单次递增）、`NODE_LOCK_CHANGED` 不写 `pending_notices`。
3. **`backend/tests/test_library_lineage.py`**：3 代 Fork 血缘链、遇私有/已删祖先停步脱敏、公开子 Fork 过滤、`created_by`/`updated_by` 与 `contributors` 总数自洽。
4. **`backend-admin/tests/test_admin_api.py`**：验证删 owner 与删协作者均自动清理 `library_invites`/`node_locks`/`library_members` 且无外键冲突。

---

## Success Criteria

- [ ] `library_invites`、`node_locks`（含 `expires_at_ts`/`lock_token`）与 `nodes.(version, created_by, updated_by)` 落地且兼容老库
- [ ] 用户名邀请与 128-bit 邀请码并发安全全流程通过测试
- [ ] 节点编辑锁（含中文名、`lock_token`、6 个真实写端点）与单次 CAS `expected_version` 通过测试
- [ ] `NODE_LOCK_CHANGED` 瞬态推送、`/lineage` 隐私停步与 `contributors` 统计通过测试
- [ ] `backend-admin` 删号双向清理通过，`inspect_graph_quality.py` 同步更新，全量测试与 `ruff check` 全绿

---

## Out of Scope

- 字符级实时协同编辑（CRDT / OT / Yjs）
- `manifest.json` 独立小节版本号与逐字 Diff 回滚
- 邮件/站外短信邀请
- 单节点级细粒度独立授权
