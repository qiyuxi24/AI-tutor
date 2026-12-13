# Spec: `library-core` — V1

> **Capability Map**: [spec/capability-map.md](capability-map.md)  
> **Module id**: `library-core`  
> **Depends on**: — (Foundation module; provides storage schema, migration, unified permission gate, and library-scoped CRUD/access contracts for all downstream modules)

---

## Objective

把现有 `AI-tutor` 中相互独立的四套存储（图谱 `knowledge.db`、资料 `kb/{uid}/kb.db`、题库 `quiz/{uid}/quiz.db`、向量索引 `rag/{uid}`）收拢到一等实体 **「知识库（`libraries`）」** 之下，并建立**唯一权限判定收口（`LibraryContext`）**，使得：

1. **顶层工作区**：`library_id` 成为资料、图谱与题库的顶层隔离与绑定单元，`subject` 退化为库的分类标签（同一账号可同时持有多个同 `subject` 的库，例如自建「高数上」与 Fork 来的「学长的高数上·期末」，互不撞名、互不混图）。
2. **存量无损迁移**：老用户已有图谱、资料、题目在首次访问时自动幂等归库（按学科建库 + 按 `doc_node_marks` 自动将资料归到对应图谱库；无关联游离资料进「默认知识库」并支持单文件/子树移动到其他自有库）。
3. **一次判权收口**：通过统一的 FastAPI 依赖 `require_library_access(action)` 收口 `knowledge` / `kb` / `quiz` 全部 67 个端点的访问控制与存储路由（`owner_id` + `library_id`），彻底消除在 88 处手写 `WHERE user_id = ?` 散点改权的风险，并从根上锁死「非所有者不可触发学习/判分写掌握度（`study` 仅限 `owner`）」。
4. **严格向后兼容**：不传 `library_id` 时，所有既有端点与内部调用维持原行为，确保现有 2371 个后端测试与 43 个运维后台测试零回归。

---

## Tech Stack

- **Runtime**: Python 3.13.13 (`backend/venv/Scripts/python.exe`)
- **Framework**: FastAPI + Pydantic v2 + Uvicorn (`--workers 1`)
- **Database**: SQLite 3 (WAL mode, `PRAGMA foreign_keys=ON` on main backend connections, `busy_timeout=10000`)
- **Testing**: `pytest` + `fastapi.testclient.TestClient` + `ruff`

---

## Commands

```powershell
# 后端单元测试（标准入口）
backend/venv/Scripts/python.exe -m pytest backend/tests -q -m "not llm_api"

# 后端单元测试（Windows 宿主沙箱 Temp 权限受限兜底，见 AGENTS.md §0）
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp

# 运维后台测试（必须单独运行，不可与 backend/tests 合跑）
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend-admin/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp_admin

# 代码规范检查
backend/venv/Scripts/python.exe -m ruff check backend/app backend/tests backend-admin/app

# 启动开发后端（必须 --workers 1 与 --timeout-graceful-shutdown 5）
Set-Location backend; .\venv\Scripts\python.exe -m uvicorn app.main:app --port 8000 --workers 1 --timeout-graceful-shutdown 5
```

---

## Project Structure

### 新增文件
- `backend/app/core/library_store.py` — `libraries` 与 `library_members` 持久化 CRUD、统计汇总、安全级联删库编排（唯一数据出口）
- `backend/app/core/library_access.py` — `LibraryContext` 数据类、4 档动作权限矩阵（`read` / `write` / `study` / `admin`）、FastAPI 统一依赖 `require_library_access`
- `backend/app/core/library_migration.py` — 存量用户数据幂等归库迁移（`ensure_user_libraries`）
- `backend/app/api/v1/libraries.py` — `/api/v1/libraries*` 路由与 Pydantic 请求/响应契约
- `backend/tests/test_library_core_schema.py` — 表结构、补列、`node_aliases` 主键迁移与老库兼容测试
- `backend/tests/test_library_migration.py` — 存量多学科 + `doc_node_marks` + 游离资料 + 幂等迁移测试
- `backend/tests/test_library_access.py` — 4 角色 × 4 动作权限矩阵、越权 403、非所有者 `study` 拒绝、孤儿成员防穿透测试
- `backend/tests/test_library_api.py` — 库 CRUD、删库全介质清理、跨库别名不冲突、移动游离资料、`knowledge`/`kb`/`quiz` 带 `library_id` 与缺省向后兼容测试

### 修改文件
- `backend/app/core/error_codes.py` — 新增 `ErrorCode.LIB_*` 错误码（`E-LIB-001` ~ `E-LIB-006`）
- `backend/app/core/kg/schema.py` — 建 `libraries` / `library_members` 表；`nodes` 补 `library_id` 与索引；`node_aliases` 迁移为 `(alias_key, user_id, library_id)` 主键
- `backend/app/core/kg/core.py` — `KnowledgeGraph(user_id, data_dir=None, library_id=None)` 接受可选 `library_id`，过滤 `nodes` / `edges` / `get_node`
- `backend/app/core/kg/nodes.py` — `add_node` / `create_node_with_content` / `find_node_by_name` / `register_alias` / `reassign_node_aliases` / `remove_library_nodes` 适配 `library_id`
- `backend/app/core/kb/kb_store.py` — `nodes` / `documents` / `import_tasks` PRAGMA 补 `library_id`；目录树与文件操作支持可选 `library_id` 及 `move_subtree_to_library`
- `backend/app/core/kb/kb_manager.py` — 上传/目录/删除/重建/按库整删（含原件与截图同步删除）透传可选 `library_id`
- `backend/app/core/quiz/quiz_store.py` — `questions` `_ensure_columns` 补 `library_id` 与索引；保存/查询/统计/批次/按库整删支持可选 `library_id`
- `backend/app/api/v1/knowledge.py` — 通过 `require_library_access` 接入可选 `library_id`（`read` / `write` / `study` 分档）
- `backend/app/api/v1/kb.py` — 通过 `require_library_access` 接入可选 `library_id` + 新增 `POST /kb/node/{node_id}/move-library`
- `backend/app/api/v1/quiz.py` — 通过 `require_library_access` 接入可选 `library_id`（`grade` 强制 `study` 仅限所有者）
- `backend/app/main.py` — 挂载 `libraries_router` 至 `/api/v1/libraries`
- `backend/scripts/inspect_graph_quality.py` — 同步 `libraries` / `library_id` 体检统计口径（遵守 `AGENTS.md §1` 加表同步要求）

---

## Data Model & Storage Contract

### 1. `knowledge.db` 新增表（`core/kg/schema.py`）

> ⚠️ **关键对齐 `backend-admin` 删号机制**：[backend-admin/app/core/db.py](file:///e:/aitutor/AI-tutor/backend-admin/app/core/db.py#L287-L325) 通过遍历 `sqlite_master` 中包含 `user_id` 列的表自动派生删号清单。因此 `libraries` 所有者列命名为 **`user_id`**（API DTO 对外映射为 `owner_id`），`library_members` 成员列命名为 **`user_id`**，确保运维删号自动覆盖两张表、无需手写第二份清单。

```sql
CREATE TABLE IF NOT EXISTS libraries (
    id                TEXT PRIMARY KEY,               -- 'lib_' + 12位 hex
    user_id           INTEGER NOT NULL REFERENCES users(id),
    name              TEXT NOT NULL,
    subject           TEXT NOT NULL DEFAULT '',       -- 学科分类标签（广场筛选用）
    description       TEXT NOT NULL DEFAULT '',
    visibility        TEXT NOT NULL DEFAULT 'private',-- 'private' | 'public'
    is_default        INTEGER NOT NULL DEFAULT 0,     -- 1 = 该用户的兜底默认库
    forked_from       TEXT,                           -- 源库 id（不设级联删，保留血缘）
    forked_from_name  TEXT NOT NULL DEFAULT '',       -- 血缘快照：源库名
    forked_from_owner TEXT NOT NULL DEFAULT '',       -- 血缘快照：原作者用户名
    fork_count        INTEGER NOT NULL DEFAULT 0,
    published_at      TEXT,                           -- ISO8601 UTC，未发布为 NULL
    created_at        TEXT DEFAULT (datetime('now')),
    updated_at        TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_libraries_user ON libraries(user_id);
CREATE INDEX IF NOT EXISTS idx_libraries_public ON libraries(visibility, subject, published_at);
CREATE INDEX IF NOT EXISTS idx_libraries_forked_from ON libraries(forked_from);

CREATE TABLE IF NOT EXISTS library_members (
    library_id  TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    role        TEXT NOT NULL,                        -- 'viewer' | 'editor'
    invited_by  INTEGER REFERENCES users(id),
    created_at  TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (library_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_library_members_user ON library_members(user_id);
```

### 2. 既有表补列与主键迁移

| 库与表 | 变更 | 迁移落点 |
|---|---|---|
| `knowledge.db::nodes` | 新增 `library_id TEXT NOT NULL DEFAULT ''` + `idx_nodes_user_library ON nodes(user_id, library_id)` | `core/kg/schema.py::_auto_migrate` |
| `knowledge.db::node_aliases` | 新增 `library_id TEXT NOT NULL DEFAULT ''`，**主键升级为 `(alias_key, user_id, library_id)`**（防同一用户多库同名别名撞主键） | `core/kg/schema.py::_auto_migrate`（事务内建新表 → 从 `nodes.library_id` 回填并迁移旧行 → 替换表名；已含 `library_id` 列时幂等跳过） |
| `kb.db::nodes` | 新增 `library_id TEXT NOT NULL DEFAULT ''` + `idx_kb_nodes_user_library ON nodes(user_id, library_id, parent_id)` | `core/kb/kb_store.py::_create_tables` PRAGMA 补列段 |
| `kb.db::documents` | 新增 `library_id TEXT NOT NULL DEFAULT ''`（与 `kb.db::nodes.library_id` 强一致） | `core/kb/kb_store.py::_create_tables` PRAGMA 补列段 |
| `kb.db::import_tasks` | 新增 `library_id TEXT NOT NULL DEFAULT ''` | `core/kb/kb_store.py::_create_import_tables` PRAGMA 补列段 |
| `quiz.db::questions` | 新增 `library_id TEXT NOT NULL DEFAULT ''` + `idx_questions_library ON questions(library_id)` | `core/quiz/quiz_store.py::_ensure_columns` |
| `quiz.db::attempts` | **不动**（仅属于题目所在用户本人） | — |

### 3. 存量数据自动迁移规则（`core/library_migration.py::ensure_user_libraries`）

幂等、可重入、单用户粒度执行（不扫描全站无关用户）：

1. **快路径跳过**：若用户已有 ≥1 个库，且 `nodes` / `kb.db::nodes` / `quiz.db::questions` 中均无 `library_id = ''` 的未归库行，直接返回。
2. **确保默认库**：
   - 先收集 `nodes WHERE user_id = ? AND library_id = ''` 中的不同非空 `subject` 列表 `[S1, S2, ...]`。
   - 为每个尚未有对应库的 `subject` 创建 `private` 库（`name=S`, `subject=S`），并将该学科的未归库 `nodes` 填入对应 `library_id`。
   - 若用户存在空 `subject` 节点、或存在未关联图谱的 KB 资料、或完全无库：创建/复用「默认知识库」（`name="默认知识库"`, `subject=""`, `is_default=1`）；否则将首个学科库设为 `is_default=1`。确保每个初始化过的用户**有且仅有 1 个** `is_default=1` 的库。
   - 同步回填 `node_aliases.library_id`（`JOIN nodes`）。
3. **归库 `kb.db` 资料**：
   - 读取 `doc_node_marks WHERE user_id = ?`，按 `doc_id` 聚合其指向节点的 `nodes.library_id`，取覆盖节点数最多的库（平票取字典序最小的 `library_id`）作为该文件的目标库。
   - 保持目录树不变量（**子节点的 `library_id` 必须等于父文件夹的 `library_id`**）：
     - 若某顶层/子文件夹下所有后代文件指向同一目标库，整棵子树归入该库；
     - 若某文件夹内混合了多个学科的文件，已命中的文件归入各自目标库根目录（`parent_id=NULL`），文件夹本身与未命中文件归入用户的默认库（保证不丢文件、不建跨库父子指针）。
   - 同步 `documents.library_id = nodes.library_id`（逐文件对齐）。
4. **归库 `quiz.db` 题目**：
   - 对 `questions WHERE library_id = ''`：
     1. 优先按 `knowledge_point` 匹配 `knowledge.db::nodes.id` 取 `nodes.library_id`；
     2. 其次按 `questions.subject` 匹配该用户对应学科库；
     3. 兜底归入用户默认库。

---

## Interface & API Contract

### 1. 统一权限判定收口（`core/library_access.py`）

```python
from dataclasses import dataclass
from typing import Literal, Optional

LibraryRole = Literal["owner", "editor", "viewer", "public_viewer"]
LibraryAction = Literal["read", "write", "study", "admin"]

@dataclass(frozen=True)
class LibraryContext:
    library_id: Optional[str]   # None = 兼容老客户端未传 library_id 的直通模式
    owner_id: int               # 底层 KG / KB / Quiz 存储归属者
    actor_id: int               # 当前 JWT 登录用户
    role: LibraryRole
    library: Optional[dict]     # 已解析的库元数据（直通模式为 None）
```

**唯一权限矩阵**：

| Action | `owner` | `editor` | `viewer` | `public_viewer` | 无权限/拒绝错误码 |
|---|:---:|:---:|:---:|:---:|---|
| `read` | ✅ | ✅ | ✅ | ✅ (`visibility='public'`) | `403 [E-LIB-002]`（或库不存在 `404 [E-LIB-001]`） |
| `write` | ✅ | ✅ | ❌ | ❌ | `403 [E-LIB-003]` |
| `study` | ✅ | ❌ | ❌ | ❌ | `403 [E-LIB-004]`（明确提示先 Fork） |
| `admin` | ✅ | ❌ | ❌ | ❌ | `403 [E-LIB-003]` |

**解析规则（`resolve_library_access` / `require_library_access(action)`）**：
- `library_id` 从 Query `?library_id=` 或请求头 `X-Library-Id` 读取（Query 优先；均为空则为 `None`）。
- 当 `library_id is None`（老客户端 / 现有 2371 测试兼容路径）：直接返回 `LibraryContext(library_id=None, owner_id=actor_id, actor_id=actor_id, role="owner", library=None)`，不额外查库、不改变老行为。
- 当 `library_id` 非空：
  1. 查 `libraries WHERE id = ?` —— 不存在直接 `404 [E-LIB-001]`（同时天然防御运维删号后 `library_members` 可能残留的孤儿行）。
  2. 判定 `role`：
     - `lib["user_id"] == actor_id` → `"owner"`
     - 否则查 `library_members WHERE library_id = ? AND user_id = ?` → `"editor"` 或 `"viewer"`
     - 否则若 `lib["visibility"] == "public"` → `"public_viewer"`
     - 否则 → `403 [E-LIB-002]`
  3. 查权限矩阵，不满足按上表抛对应 `403`（带 `[E-LIB-xxx]`）。
- **防跨库资源越权校验**：当请求同时带 `library_id` 与具体资源 ID（如 `GET/PUT/DELETE /knowledge/node/{node_id}?library_id=L`、`/kb/node/{id}?library_id=L`、`/quiz/questions/{id}?library_id=L`），底层存储以 `(owner_id=ctx.owner_id, library_id=ctx.library_id)` 过滤读取 —— 即使资源 ID 属于 `owner_id` 的另一个私有库，也返回 `404`，绝不越库泄露。

### 2. 错误码契约（`core/error_codes.py`）

| 常量 | 码 | 默认消息 | HTTP 状态 |
|---|---|---|---|
| `LIB_NOT_FOUND` | `E-LIB-001` | 知识库不存在 | 404 |
| `LIB_ACCESS_DENIED` | `E-LIB-002` | 无权访问该知识库 | 403 |
| `LIB_WRITE_DENIED` | `E-LIB-003` | 无权编辑该知识库 | 403 |
| `LIB_STUDY_REQUIRES_FORK` | `E-LIB-004` | 他人知识库不可直接记录学习进度，请先 Fork 到自己名下 | 403 |
| `LIB_DELETE_LAST_DENIED` | `E-LIB-005` | 至少保留一个知识库，无法删除最后一个库 | 400 |
| `LIB_INVALID_OPERATION` | `E-LIB-006` | 无效的知识库操作 | 400 |

### 3. 新增 REST API（`/api/v1/libraries` 与 `/api/v1/kb`）

所有接口均需 Bearer JWT，字段命名沿用本仓库统一的 `snake_case`。

#### `GET /api/v1/libraries`
- **Query**: `scope: Literal["all", "owned", "shared"] = "all"`, `subject: str = ""`, `page: int = 1`, `page_size: int = 20`（`1..100`）
- **行为**：首次自动触发幂等 `ensure_user_libraries(actor_id)`；返回用户拥有及被邀请参与的库列表（不含他人公开但未受邀的广场库，广场列表归 `plaza-fork`）。
- **Response `200`**:
```json
{
  "items": [
    {
      "id": "lib_a1b2c3d4e5f6",
      "name": "高等数学上·期末",
      "subject": "高等数学",
      "description": "",
      "visibility": "private",
      "is_default": false,
      "owner_id": 1,
      "owner_username": "alice",
      "my_role": "owner",
      "forked_from": null,
      "forked_from_name": "",
      "forked_from_owner": "",
      "fork_count": 0,
      "node_count": 24,
      "doc_count": 3,
      "question_count": 18,
      "member_count": 1,
      "published_at": null,
      "created_at": "2026-12-13 22:00:00",
      "updated_at": "2026-12-13 22:00:00"
    }
  ],
  "default_library_id": "lib_a1b2c3d4e5f6",
  "pagination": {
    "page": 1,
    "page_size": 20,
    "total_items": 1,
    "total_pages": 1
  }
}
```

#### `POST /api/v1/libraries`
- **Body**: `{"name": str (1..100), "subject": str (0..100) = "", "description": str (0..1000) = ""}`
- **行为**：新建 `visibility="private"` 的空库；不要求 `subject` 在用户下唯一。
- **Response `201`**: 完整 `LibrarySummary` 对象。

#### `GET /api/v1/libraries/{library_id}`
- **权限**: `require_library_access("read")`（所有者、受邀成员、或公开库任意已登录用户均可读）
- **Response `200`**: 完整 `LibrarySummary` 对象（含最新计数与 `my_role`）。

#### `PATCH /api/v1/libraries/{library_id}`
- **权限**: `require_library_access("admin")`（仅所有者）
- **Body**: `{"name"?: str, "subject"?: str, "description"?: str}`（部分更新，仅更新传入字段；至少传 1 项，否则 422）
- **Response `200`**: 更新后的 `LibrarySummary` 对象。

#### `DELETE /api/v1/libraries/{library_id}`
- **权限**: `require_library_access("admin")`（仅所有者）
- **行为**：
  1. 若该库是所有者**最后一个**自有库 → 返回 `400 [E-LIB-005]`。
  2. 依次清理该库在全部存储中的数据：
     - `knowledge.db`：该库所有节点（走 `KnowledgeGraph.remove_library_nodes` → 同步清小节文件夹、`nodes/{uid}/{node_id}.md`、`edges`/`node_aliases`/`doc_node_marks`/`mastery_events`/`learning_sessions` 以及 `rag_manager.delete_node_index`）；
     - `kb.db` + 磁盘：该库所有目录/文件节点、`documents`、`lectures`/`lecture_segments`、原件 `files/`、截图 `slides/`、文档向量与 whoosh 稀疏索引；
     - `quiz.db`：该库所有 `questions` 及关联 `attempts`；
     - `libraries` 与 `library_members` 行；
     - 若被删的是 `is_default=1` 的库，自动将所有者最早创建的剩余库提升为 `is_default=1`。
- **Response `200`**: `{"deleted": true, "library_id": "...", "new_default_library_id": "..."}`

#### `POST /api/v1/kb/node/{node_id}/move-library`
- **权限**: 源库与目标库均需 `owner`（禁止跨他人库移动）
- **Body**: `{"target_library_id": str, "target_parent_id"?: int}`
- **行为**：将用户自有的一份资料或一个文件夹子树从源库移至目标库（更新子树全部 `kb.db::nodes.library_id` 与 `documents.library_id`，并重置根节点的 `parent_id` 为 `target_parent_id` 或 `NULL`）。**不修改/不合并任何图谱节点**。
- **Response `200`**: `{"moved_ids": [int, ...], "target_library_id": str}`

### 4. 既有端点 `library_id` 接入分档清单

通过 `Depends(require_library_access(action))` 接入（全部为**可选增量参数** `?library_id=` / `X-Library-Id`）：

- **`knowledge.py`**：
  - `read`：`GET /graph`, `/boards`, `/node/{id}`, `/node/{id}/section/{sid}`, `/node/{id}/quizzes`, `/source/{doc_id}/nodes`, `/node/{id}/video-sources`, `/export`
  - `write`：`POST/PUT/DELETE /node*`, `PUT/DELETE /node/{id}/section/{sid}`, `POST /node/{id}/sections/generate`, `POST/PUT/DELETE /edge*`, `PATCH /subject`, `PATCH/DELETE /board`, `POST /graph/fill`, `POST /decompose`, `POST /prerequisite/infer`
  - `study`（仅 `owner`）：`PUT /node/{id}/section/{sid}/learn`, `GET /learning-path`, `/main-path`, `/path-board`, `/next-to-learn`, `/stats`
- **`kb.py`**：
  - `read`：`GET /tree`, `/node/{id}/text`, `/node/{id}/raw`, `/search`, `/stats`, `/lecture/{doc_id}`, `/lecture/{doc_id}/timeline`, `/slides/{key}/{name}`, `/import/tasks`, `/graph/status`, `POST /context`
  - `write`：`POST /folder`, `POST /upload`, `PUT /node/{id}/text`, `DELETE /node/{id}`, `POST /graph/generate`, `POST /import/lecture`, `POST /lecture/{doc_id}/restructure`
- **`quiz.py`**：
  - `read`：`GET /questions`, `/questions/{id}`, `/batches`, `/batches/{id}/questions`, `/stats`, `/export`, `POST /plan-preview`
  - `write`：`POST /generate`（共建题库允许 `owner` 与 `editor`）
  - `study`（仅 `owner`）：`POST /{id}/grade`（含判分回写掌握度，非所有者必返回 `403 [E-LIB-004]`）

---

## Code Style

沿用本仓库 SQLite + FastAPI 风格（清晰 docstring、参数化 SQL、`_write_txn` / `closing`、结构化 `[E-LIB-xxx]` 错误码）：

```python
def require_library_access(action: LibraryAction):
    """FastAPI 依赖工厂：统一收口 library_id 权限判定与 owner_id 存储路由。"""
    def _dep(
        library_id: Optional[str] = Query(default=None),
        x_library_id: Optional[str] = Header(default=None, alias="X-Library-Id"),
        actor_id: int = Depends(get_current_user),
    ) -> LibraryContext:
        effective_id = (library_id or x_library_id or "").strip() or None
        return resolve_library_access(actor_id=actor_id, library_id=effective_id, action=action)
    return _dep
```

---

## Testing Strategy

采用 **TDD（先写失败测试，再实现）**，覆盖四层验证：

1. **Schema & 迁移单测 (`test_library_core_schema.py`, `test_library_migration.py`)**：
   - 老库（缺 `libraries` / `library_members` / `library_id` 列、旧 `(alias_key, user_id)` 主键）打开后自动平滑升级，旧别名数据不丢。
   - 同一用户下两个不同 `library_id` 可登记完全相同的 `alias_key`（如两库都有「导数」）且互不覆盖、互不撞主键。
   - 存量多学科节点 + `doc_node_marks` 关联资料 + 混合文件夹 + 游离资料 + 旧题目：迁移后归库准确、树无跨库父子指针、二次运行严格幂等。
2. **权限矩阵单测 (`test_library_access.py`)**：
   - 穷举 `4 roles (owner / editor / viewer / public_viewer) × 4 actions (read / write / study / admin)` + 无权限私有库访问，逐格断言放行或精确 HTTP 状态与 `[E-LIB-xxx]` 错误码。
   - 专门断言：`editor` 在共写库调 `POST /quiz/{id}/grade` 或 `PUT /knowledge/node/{id}/section/{sid}/learn` 返回 `403 [E-LIB-004]`，且原作者 `mastery` / `attempts` 零变化。
   - 专门断言：防跨库资源越权（持有库 L1 的访问权不能用 `?library_id=L1` 读取所有者库 L2 里的 `node_id` / `doc_id` / `question_id`）。
   - 专门断言：孤儿 `library_members` 行在 `libraries` 行被删后返回 `404 [E-LIB-001]`，不可穿透。
3. **端到端 API 与删除清理测试 (`test_library_api.py`)**：
   - CRUD 完整闭环、拒绝删最后一个库 (`400 [E-LIB-005]`)、删非最后库时同步清理节点 MD/小节目录/RAG 索引/KB 原件/截图/题目、删默认库自动递补新默认库。
   - 移动自有资料到另一自有库（`move-library`），校验父子关系合法且不触碰图谱。
   - 协作者 `editor` 经 `?library_id=` 读写所有者库节点、上传资料、读取目录树均落到 `owner_id` 存储中。
4. **全量回归门禁**：
   - `backend/tests` 全套测试（≥2371 + 新增测试）0 failed；
   - `backend-admin/tests` 43 例全过，且新增一例验证「运维删号自动清掉 `libraries` 与 `library_members` 中的该用户记录」；
   - `ruff check` 零报错。

---

## Boundaries

- **Always**:
  - 所有新建节点仍走唯一出口 `KnowledgeGraph.create_node_with_content`，删除节点走 `remove_node` / `remove_library_nodes`（保证 `node_indexer` 与 RAG 清理不漏）。
  - 所有 KB 删除同步清原件 (`files/`)、截图 (`slides/`)、向量与 whoosh 索引。
  - 所有新 SQL 均参数化查询，错误消息以 `[E-LIB-xxx]` 开头并走 `log_error`。
  - 先跑全量测试并贴出真实输出再宣称完成。
- **Ask first**:
  - 若需要修改既有 API 响应中已有字段的类型或删除已有字段（本 Spec 仅允许增量可选字段）。
  - 若需要更改 `backend/app/core/storage.py` 的目录结构或引入新第三方依赖。
- **Never**:
  - 绝不拆动 `nodes.mastery`、`mastery_events` 或 `quiz.db::attempts` 表结构。
  - 绝不绕过 `require_library_access` 在业务端点里零散手写跨用户权限判断。
  - 绝不破坏 `library_id` 缺省时的旧客户端兼容行为。
  - 绝不擅自 `git commit` / `git push` 或修改未授权的历史文档。

---

## Success Criteria

- [x] `knowledge.db` 成功建立 `libraries` 与 `library_members` 表；`nodes` / `node_aliases` / `kb.db` / `quiz.db` 均完成幂等补列与主键升级。
- [x] 同一用户可在两个不同 `library_id` 下创建相同学科、相同名称与相同别名的节点，彼此完全隔离、不触发同名并轨、不撞主键。
- [x] 存量数据自动迁移幂等通过，图谱节点、关联资料、游离资料与题目归库准确且可移动游离资料。
- [x] `require_library_access` 完整覆盖 `knowledge` / `kb` / `quiz` 端点：16 组角色×动作权限断言全绿，非所有者无法写掌握度 (`403 [E-LIB-004]`)，无法借 `?library_id=` 越库读取所有者其他私有库的资源。
- [x] `DELETE /api/v1/libraries/{id}` 完整清理该库在 KG / 节点目录 / RAG / KB（含原件与截图）/ Quiz 中的全部数据，拒绝删最后一个库。
- [x] 现有 `backend/tests`（2403 passed / 7 deselected）、`backend-admin/tests`（44 passed，含删号清 `libraries`/`library_members` 回归）与 `ruff check` 全绿。

---

## Out of Scope (Deferred)

- **发布/下架公开库、广场搜索/预览、Fork 11 处引用重映射与 3 种子库** → 下一模块 `plaza-fork`（Round 1 下半段）。
- **AI 对话 / RAG 按库隔离与跨库联合检索** → 模块 `cross-lib-rag`（Round 2）。
- **成员邀请（用户名/邀请码）、移除/改权、节点 `version` 乐观锁、编辑锁与贡献者署名/血缘详情接口** → 模块 `collab-locks-lineage`（Round 3）。
- **Web 与 Android 前端界面** → 模块 `web-collab-ui` / `android-discover`。
- **跨库合并、合并上游、实时字符级协同** → 全局 Out of Scope（见 [capability-map.md](capability-map.md)）。

---

## Open Questions (Resolved)

1. **分支起点**：已确认基于 `fix/ci-auth-db-and-offline-tests` 切出新开发分支 `feat/library-plaza-collaboration`（已切换）。
2. **默认库命名**：已确认存量迁移兜底库名为「默认知识库」（用户可通过 `PATCH /api/v1/libraries/{id}` 改名）。
