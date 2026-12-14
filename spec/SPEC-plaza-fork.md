# Spec: `plaza-fork` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map.md](capability-map.md)  
> **Module id**: `plaza-fork`  
> **Depends on**: [SPEC-library-core.md](SPEC-library-core.md) (`library-core`)

---

## Objective

打通「课程知识库共享闭环（F2 公开广场 + F3 详情只读预览 + F4 一键 Fork 深拷贝）」与 60 秒核心主张演示（**「共享的是知识，不是你的理解」**）：

1. **发布与撤回**：库所有者可将自有库一键发布到广场（`visibility='public'`）或撤回为私有（`visibility='private'`），撤回不影响他人已 Fork 出去的副本。
2. **广场发现与脱敏只读预览**：已登录用户可按关键词、学科标签、热度/时间筛选广场公开库，并在 Fork 前只读预览知识图谱、资料目录树与题库样本；**在广场详情接口以及既有 `/knowledge/graph`、`/knowledge/node/{id}`、`/knowledge/stats` 非所有者读路径上统一剥离原作者掌握度、作答历史、错题与小节学习进度**。
3. **11 处全量重映射 + 零嵌入成本 Fork 引擎**：在 `asyncio.to_thread` 与排序后的 `user_library_lock` 保护下，将源库的图谱节点/边/别名/账本/小节 MD、上传资料/原件/视频讲义截图、题库题目以及 **图谱与文档两套向量 + BM25 索引** 深拷贝到目标用户的新建私有库，**零 LLM / 零 Embedding API 费用**，目标副本掌握度与小节学习态全部归零、作答表 `attempts` 绝不拷贝；失败时复用 `LibraryStore._purge_library_media` 全量回滚不留残库。
4. **种子演示库脚本**：提供幂等的离线 CLI 脚本预置 3 个开箱即用的学科示范库（使用不可登录的 `plaza_official` 账号、默认离线 BM25-only 索引，无需外部 API Key）。

---

## Tech Stack

- **Runtime**: Python 3.13.13 (`backend/venv/Scripts/python.exe`)
- **Framework**: FastAPI + Pydantic v2 + SQLite 3 (WAL, `timeout=10.0`, `busy_timeout=10000`) + Whoosh (`SparseIndex`)
- **Testing**: `pytest` + `fastapi.testclient.TestClient` + `ruff`

---

## Commands

```powershell
# 聚焦运行本模块测试（Windows 沙箱兜底入口，见 AGENTS.md §0）
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests/test_plaza_api.py backend/tests/test_library_fork.py -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp_plaza

# 全量回归
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp

# 预置 3 个广场种子示范库（默认 dry-run，--apply 才落库）
backend/venv/Scripts/python.exe backend/scripts/seed_plaza_libraries.py --apply

# 代码检查
backend/venv/Scripts/python.exe -m ruff check backend/app backend/tests backend/scripts/seed_plaza_libraries.py
```

---

## Project Structure

### 新增文件
- `backend/app/core/library_fork.py` — Fork 深拷贝编排器（11 处引用重映射、文件/截图拷贝、向量/BM25 零嵌入克隆、排序双用户锁、失败自动全量回滚、Idempotency-Key 5 分钟去重）
- `backend/app/api/v1/plaza.py` — 广场浏览 `/api/v1/plaza*`（列表、学科统计、脱敏只读详情预览）
- `backend/scripts/seed_plaza_libraries.py` — 3 个学科种子示范库幂等预置脚本（默认 `--dry-run`，`--apply` 落库，离线 BM25-only，可选 `--with-embeddings`）
- `backend/tests/test_plaza_api.py` — 发布/撤回、广场搜索（含 LIKE 转义）/筛选/分页、脱敏预览、私有库 404 防探测、非所有者 `/knowledge/graph` & `/knowledge/node/{id}` & `/knowledge/stats` 脱敏回归测试
- `backend/tests/test_library_fork.py` — 全量 11 处引用重映射、零嵌入直拷向量/BM25（含 BM25-only 图谱节点与文档）、掌握度/小节学习态归零、`attempts` 隔离、失败回滚、自 Fork 不刷 `fork_count`、幂等键防重、种子脚本测试

### 修改文件
- `backend/app/core/error_codes.py` — 新增 `ErrorCode.LIB_FORK_FAILED` (`E-LIB-007`)
- `backend/app/core/rate_limiter.py` — 新增 `fork_rate_limiter`（5 次 / 60s / 用户）
- `backend/app/core/library_store.py` — 新增 `publish_library` / `unpublish_library` / `list_public_libraries` / `list_public_subjects` / `increment_fork_count` / `find_user_fork_of`；抽出可复用的 `_purge_library_media(library_id, owner_id)` 供 `delete_library` 与 Fork 回滚共用
- `backend/app/api/v1/libraries.py` — 新增 `POST /libraries/{library_id}/publish`、`POST /libraries/{library_id}/unpublish`、`POST /libraries/{library_id}/fork`（均经 `resolve_library_access(..., required=True)` 鉴权）
- `backend/app/api/v1/knowledge.py` — 脱敏收口：① `GET /knowledge/stats` 放宽为 `read`（非所有者返回学科与节点计数，但 `mastery`/`avg_mastery` 等学习态指标清零，修复协作者图谱页空白）；② `GET /knowledge/graph` 与 `GET /knowledge/node/{id}` 在 `ctx.role != "owner"` 时强制置 `mastery=0`、重置 `sections[*].learn = new_learn_state()` 与 `learn_progress`
- `backend/app/core/kb/kb_store.py` & `doc_vector_store.py` — 连接补充 `timeout=10.0` 与 `PRAGMA busy_timeout=10000`；`DocVectorStore` 新增只读 `export_docs_chunks(user_id, node_ids)`（500 条分批 `IN`）与批量 `import_chunks(user_id, rows)`
- `backend/app/core/rag/vector_store.py` — 新增只读 `export_nodes_chunks(user_id, node_ids)`（500 条分批 `IN`）与批量 `import_chunks(user_id, rows)`
- `backend/app/core/hybrid_search/whoosh_index.py` — 增加进程级按目录 `threading.RLock` 串行化 writer，并为 `upsert_bulk` / `delete_chunks` 补充可选 `raise_on_error: bool = False`（Fork 与回滚传 `True` 禁止静默吞 `LockError`）
- `backend/app/main.py` — 挂载 `plaza_router` 至 `/api/v1`

---

## Data Model & Storage Contract

本模块**不新增数据表**，复用 `library-core` 的 `libraries` 表（`visibility`, `published_at`, `forked_from`, `forked_from_name`, `forked_from_owner`, `fork_count`）。时间字段统一使用 `_utc_iso_now()`（`datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")`）。

### 新建目标库 `dst_lib` 字段初始化规则

| 字段 | 初始化值 |
|---|---|
| `id` | `"lib_" + secrets.token_hex(6)` |
| `user_id` | `dst_uid`（调用方 `actor_id`） |
| `name` | 请求显式 `name`（去首尾空白），否则沿用 `src.name`；若与 `dst_uid` 已有自有库同名则自动追加 ` (副本)` / ` (副本 2)` |
| `subject` | 继承 `src.subject` |
| `description` | 请求显式 `description`（若非 None），否则继承 `src.description` |
| `visibility` | 强制 `'private'` |
| `is_default` | 强制 `0`（Fork 开头先调 `ensure_user_libraries(dst_uid)` 保证用户已有默认库） |
| `forked_from` | `src.id` |
| `forked_from_name` | `src.name` |
| `forked_from_owner` | `src.owner_username` |
| `fork_count` | `0` |
| `published_at` | `NULL` |

### Fork 11 处全量重映射与隔离矩阵（对齐真实 Schema 的唯一真值表）

设源库为 `src_lib (id=S, owner=src_uid)`，目标库为 `dst_lib (id=D, owner=dst_uid)`，拷贝阶段维护五张映射表：
- `doc_id_map: dict[int, int]`（`kb.db::nodes.id` 旧→新；同步用作 `documents.node_id` / `doc_chunks.node_id` / `doc_chunks.doc_id`）
- `asset_key_map: dict[str, str]`（仅映射非空 `asset_key`：旧 32 位 hex → 新 `uuid.uuid4().hex`）
- `node_id_map: dict[str, str]`（`knowledge.db::nodes.id` 旧→新，全局唯一）
- `quiz_id_map: dict[int, int]`（`quiz.db::questions.id` 旧→新，来自 `INTEGER PRIMARY KEY AUTOINCREMENT` 的 `cursor.lastrowid`）
- `batch_id_map: dict[str, str]`（非空 `questions.batch_id` 旧→新，避免自 Fork 混批）

| # | 存储介质 / 表（数据根 `DATA_ROOT`） | 拷贝与重映射动作 | 隔离红线（绝不违反） |
|---|---|---|---|
| 1 | `kb/{uid}/kb.db::nodes` + `documents` + `files/` + `slides/` | 按父先子后拓扑顺序深拷 `nodes`（`user_id=dst_uid`, `library_id=D`），产出 `doc_id_map`；拷贝 `documents`（新 `node_id`、非空 `asset_key` 分配 `uuid.uuid4().hex`）；复制截图目录 `slides/{old_key}/` → `slides/{new_key}/`；在 `documents.extract_text` 与拷贝后的 `.md`/`.txt` 原件 `files/{new_id}{ext}` 中把 `/api/v1/kb/slides/{old_key}/` 替换为 `/api/v1/kb/slides/{new_key}/`（`old_key` 为空时绝不替换）；其余二进制原件直接按字节复制 | **不拷** `import_tasks` / `import_items` |
| 2 | `knowledge/knowledge.db::nodes` | 在 `BEGIN IMMEDIATE` 中为每个源节点分配全局唯一 `new_nid`（碰撞重试），写入 `user_id=dst_uid, library_id=D, file_path=f"nodes/{new_nid}.md"`；若表含 `version`/`created_by`/`updated_by` 列则重置为 `1 / dst_uid / dst_uid`；**不调用 `mark_node_dirty`** | **`mastery` 强制置 `0`**；**不拷** `mastery_events` 与 `learning_sessions` |
| 3 | `knowledge.db::nodes.sources` (JSON) | 逐项将整数 `doc_id` 经 `doc_id_map` 重映射；映射不到的外部 `doc_id` 丢弃该条目；`chunk_id` 置 `None`（防指向源用户旧 chunk ID） | 绝不残留源用户 `doc_id`/`chunk_id` |
| 4 | `knowledge.db::nodes.source_ref` | 仅当符合 `{digits}\|{rest}` 格式时重映射前缀：命中 `doc_id_map` 改写为 `{new_doc_id}\|{rest}`，未命中清空；非数字前缀（如外部 URL）原样保留 | 绝不残留源用户旧 `doc_id` |
| 5 | `knowledge.db::edges` | 仅拷贝 `from_node` 与 `to_node` 都在 `node_id_map` 内的边，重映射两端并写 `user_id=dst_uid` | 绝不产生跨库悬空边 |
| 6 | `knowledge.db::node_aliases` | 重映射 `node_id`，写 `user_id=dst_uid, library_id=D`（受益于三列主键 `(alias_key, user_id, library_id)`，零碰撞） | 不覆写其他库别名 |
| 7 | `knowledge.db::doc_node_marks` | 仅拷贝 `doc_id ∈ doc_id_map` 且 `node_id ∈ node_id_map` 的行，重映射 `doc_id`、`node_id`，写 `user_id=dst_uid` | 跳过映射缺失项 |
| 8 | `kb/{uid}/kb.db::lectures` & `lecture_segments` | 按 `doc_id_map` 拷贝 `lectures`（`doc_id=new_doc_id`）与 `lecture_segments`（`doc_id=new_doc_id`，替换 `content` 中 `/api/v1/kb/slides/{old_key}/` URL，并将 **`node_id` 重映射为 `node_id_map.get(old_nid, "")`**） | `lecture_segments.node_id` 绝不指向源用户节点 |
| 9 | `quiz/{uid}/quiz.db::questions` | 逐行插入获新整数 `new_qid` 记入 `quiz_id_map`；写 `library_id=D`、`node_id=doc_id_map.get(old_kb_nid)`（缺失置 `None`）、`batch_id=batch_id_map[old_batch]`、`knowledge_point=node_id_map.get(old_kp, old_kp)`、保留 `section_id`；`cover_key` 按 **`/`** 分割重映射前缀（若 `{old_nid}/{rest}` 则改为 `{new_nid}/{rest}`）；`plan_json` JSON 若含 `cover_key` 同步按 `/` 重映射；`source_docs` JSON 列表按 `doc_id_map` 重映射并剔除映射缺失项 | **绝对不拷贝 `quiz.db::attempts`！** |
| 10 | 节点磁盘 MD (`knowledge/nodes/{uid}/`) 与小节 `manifest.json` | 拷贝单文件 `{old_nid}.md` → `{new_nid}.md` 或整目录 `{old_nid}/` → `{new_nid}/`（同步替换 Markdown 中 `/api/v1/kb/slides/{old_key}/`）；重写 `manifest.json`：`node_id=new_nid`、每节 `sources[*].doc_id` 按 `doc_id_map` 重映射（未命中丢弃、`chunk_id` 置 `None`）、**每节 `learn` 强制重置为 `app.core.kg._common.new_learn_state()`**、若含协作归属键则清除或重置为 `dst_uid`、**`manifest["quizzes"]`**（真实键名）中每项 `"id"` 经 `str(quiz_id_map[int(old)])` 重映射（未命中丢弃） | **严禁把原作者小节 `learn`（已懂/已读/已通过/尝试次数）或源题整数 ID 拷给目标用户！** |
| 11 | 图谱 & 文档 RAG 索引（0 嵌入成本，走 `rag_manager`/`kb_manager` 单例 + `begin_deferred`/`raise_on_error=True`） | ① **图谱通路**：仅当 `rag/{src_uid}/rag.db` 存在时按 500 条分批导出 `chunks`，直拷向量至 `rag_manager._get_store(dst_uid)`（`node_id=new_nid`, `user_id=dst_uid`）并批量写 `rag_manager._get_sparse(dst_uid)`（`chunk_id=f"{new_nid}#{chunk_index}"`）；对**源 `rag.db` 中无向量行的 BM25-only 节点**，零成本调用 `chunk_markdown` 直接写入目标 `whoosh_index`；<br>② **文档通路**：仅当 `kb/{src_uid}/rag.db` 存在时按 500 条分批导出 `doc_chunks`（含 `embedding IS NULL`），直拷至 `kb_manager._get_vec_store(dst_uid)`（`node_id=doc_id=new_doc_id`, `user_id=dst_uid`），用新自增 `chunk_id` 批量写 `kb_manager._get_sparse(dst_uid)` | 绝不调用 `embed_texts`；绝不因源库无 `rag.db` 而凭空建库；绝不吞 Whoosh `LockError` |

### 新节点 ID 生成规则 (`_mint_forked_node_id`)

1. 提取 `short_lib = new_lib_id.removeprefix("lib_")[:8]`；将 `old_nid` 规范化为安全 slug（仅保留 `[A-Za-z0-9_-]`，去掉前导点/连字符，截断至 36 字符，规避 Windows 保留名 `CON`/`PRN`/`AUX`/`NUL`/`COM1..9`/`LPT1..9`）；
2. 构造 `candidate = f"{slug}_{short_lib}"`（若 slug 为空则 `f"n_{short_lib}"`）；
3. 若全局 `nodes.id` 已存在则追加 4 位随机 hex `f"{slug}_{short_lib}_{secrets.token_hex(2)}"` 并在 `BEGIN IMMEDIATE` 写入遇 `IntegrityError` 时重试，确保全局唯一且长度 ≤ 64。

---

## Interface & API Contract

> **统一 DTO 真值**：所有返回库摘要的接口统一复用 `LibraryStore._format_summary` 形状（关键字段：`id`, `name`, `subject`, `description`, `visibility`, `is_default`, `owner_id`, `owner_username`, **`my_role`**, `forked_from`, `forked_from_name`, `forked_from_owner`, `fork_count`, `node_count`, `doc_count`, **`question_count`**, `member_count`, `published_at`, `created_at`, `updated_at`）。错误响应统一为 `{"detail": "[E-LIB-xxx] ..."}`。

### 1. 发布与撤回（`backend/app/api/v1/libraries.py`）

- **`POST /api/v1/libraries/{library_id}/publish`**
  - 鉴权：`resolve_library_access(actor_id=user_id, library_id=library_id, action="admin", required=True, store=library_store)`。
  - 可选请求体：`{ "description"?: str, "subject"?: str }`。
  - 行为：若当前为 `private` → 更新 `visibility='public'` 且 `published_at=_utc_iso_now()`；若已是 `public` → 仅更新传入的 `description`/`subject` 并**保留原 `published_at`**（防止重复发布刷 `recent` 排序）。
  - 响应 `200 OK`：更新后的 `LibrarySummary`。

- **`POST /api/v1/libraries/{library_id}/unpublish`**
  - 鉴权：`resolve_library_access(..., action="admin", required=True)`。
  - 行为：更新 `visibility='private'`（保留 `fork_count`，不影响已 Fork 副本）。
  - 响应 `200 OK`：更新后的 `LibrarySummary`。

### 2. 一键 Fork（`backend/app/api/v1/libraries.py`）

- **`POST /api/v1/libraries/{library_id}/fork`**
  - 鉴权：`resolve_library_access(..., action="read", required=True)` + `fork_rate_limiter`（5 次/60s/用户，超限 `429`）。
  - 可选请求头：`Idempotency-Key`（同一 `(actor_id, library_id, key)` 在 5 分钟内重复提交直接返回首次 `201` 结果，防弱网/移动端重复建副本）。
  - 可选请求体：`{ "name"?: str, "description"?: str }`。
  - 执行：在 `asyncio.to_thread` 中调用 `fork_library(...)`，按 `sorted({src_uid, dst_uid})` 加 `user_library_lock`。
  - `fork_count` 递增规则：仅当 **`src_uid != dst_uid` 且当前用户此前未 Fork 过该源库** 时原子 `UPDATE libraries SET fork_count = fork_count + 1 WHERE id = ?`（防止自 Fork 刷榜）。
  - 响应 `201 Created`：
    ```json
    {
      "library": { /* 新建私有库的 LibrarySummary */ },
      "stats": {
        "nodes_copied": 24,
        "edges_copied": 31,
        "docs_copied": 6,
        "questions_copied": 18,
        "graph_chunks_copied": 72,
        "doc_chunks_copied": 140
      }
    }
    ```
  - 副作用：`event_bus.notify(actor_id, GRAPH_UPDATED, {"action": "library_forked", "library_id": new_lib_id})`。

### 3. 广场浏览与只读详情预览（`backend/app/api/v1/plaza.py`）

全部端点要求 JWT 登录（`Depends(get_current_user)`）。

- **`GET /api/v1/plaza`**
  - Query 参数：
    - `q: str = Query("", max_length=100)` — 转义 `%`/`_`/`\` 后使用 `ESCAPE '\'` 模糊匹配 `libraries.name`、`description`、`subject`、`users.username`
    - `subject: str = ""` — 精确按 `libraries.subject` 筛选
    - `sort: Literal["popular", "recent"] = "popular"` — `popular`: `fork_count DESC, published_at DESC`；`recent`: `published_at DESC, created_at DESC`
    - `page: int = Query(1, ge=1)`、`page_size: int = Query(20, ge=1, le=30)`（与 `GET /api/v1/libraries` 统一分页模型）
  - 响应 `200 OK`：
    ```json
    {
      "items": [
        {
          /* 与 LibrarySummary 字段完全对齐（含 my_role, question_count） + 1 个广场附加字段： */
          "already_forked_library_id": "lib_xxxx" /* 或 null；按 created_at DESC 取最近一次自有副本 */
        }
      ],
      "pagination": {
        "page": 1,
        "page_size": 20,
        "total_items": 3,
        "total_pages": 1
      }
    }
    ```

- **`GET /api/v1/plaza/subjects`**
  - 响应 `200 OK`：`{ "subjects": [{"subject": "高等数学", "count": 2}, ...] }`，按 `count DESC, subject ASC` 排序（仅统计 `visibility='public'` 且 `subject != ''`）。

- **`GET /api/v1/plaza/{library_id}`**
  - 可见性校验：仅 `visibility='public'` 返回 `200`；不存在或 `private` 一律返回 `404 [E-LIB-001]`。
  - 响应 `200 OK`（脱敏只读预览，字段与既有接口 100% 对齐）：
    ```json
    {
      "library": { /* 同广场列表项（含 my_role, question_count, already_forked_library_id） */ },
      "graph": {
        "nodes": [
          { "id": "n1", "name": "洛必达法则", "subject": "高等数学", "summary": "...", "tags": [], "mastery": 0, "has_sections": true }
        ],
        "edges": [
          { "from_node": "n0", "to_node": "n1", "relation": "prerequisite", "label": "前置" }
        ]
      },
      "kb_tree": [
        { "id": 1, "name": "第1章", "type": "folder", "children": [{ "id": 2, "name": "讲义.md", "type": "file", "file_type": ".md", "children": [] }] }
      ],
      "sample_quizzes": [
        {
          "id": 12,
          "type": "single",
          "question": "满足洛必达法则使用条件的是？",
          "options": [{"label": "A", "value": "..."}],
          "knowledge_point": "n1",
          "difficulty": "medium"
        }
      ]
    }
    ```
    - **脱敏硬不变量**：`graph.nodes[*].mastery` 强制置 `0`；`sample_quizzes` 按 `id ASC` 最多返回 20 道，严格剔除 `answer`、`explanation`、`attempts`、`wrong`；不返回 `learning_sessions`。

---

## Business Rules & Invariants

1. **共享知识不共享理解（双出口统一脱敏）**：
   - Fork 副本满足 `SUM(mastery) == 0`、`COUNT(mastery_events) == 0`、`COUNT(learning_sessions) == 0`、`COUNT(attempts) == 0`、所有小节 `learn == new_learn_state()`。
   - 在直接访问 `GET /knowledge/graph`、`GET /knowledge/node/{id}`、`GET /knowledge/stats` 时，若 `ctx.role != "owner"`，同样强制脱敏 `mastery=0` 与小节 `learn` 状态，堵死绕过 `/plaza/{id}` 直调 `/knowledge/*` 窃取原作者进度的路径。
2. **失败原子清理复用唯一收口**：`fork_library()` 在 `except BaseException:` 中调用 `LibraryStore._purge_library_media(new_lib_id, dst_uid)` 逐介质 `try/except` 清理（含删新 `libraries` 行与新拷出的图谱/文档/题目/磁盘/索引，绝不影响 `dst_uid` 原有其他库索引），不递增源库 `fork_count`，抛 `500 [E-LIB-007]`。
3. **同用户自 Fork 安全**：先将源库记录一次性快照到内存后再写入目标库；不重复增加 `fork_count`；`batch_id_map` 隔离开测验批次。
4. **种子脚本安全离线幂等**：`seed_plaza_libraries.py` 创建不可登录的系统账号 `plaza_official`（`password_hash='!LOCKED!'`, `status='disabled'`），默认 BM25-only 建索引（0 外部网络/Key 依赖），重复 `--apply` 幂等跳过已存在种子库。

---

## Error Handling & Edge Cases

| 场景 | 预期行为 |
|---|---|
| 非 `owner` 调用 `publish` / `unpublish` | `403 [E-LIB-003]` |
| 访问私有库 `GET /api/v1/plaza/{private_id}` | `404 [E-LIB-001]` |
| Fork 频率超限（>5 次/60s） | `429 Too Many Requests` + `Retry-After` |
| Fork 空库（0 节点/0 资料/0 题目/无 `kb.db`/`quiz.db`/`rag.db`） | `201`，各 `*_copied` 为 `0`，不凭空创建源用户的缺失 DB |
| 源库包含 BM25-only 图谱节点或 `embedding IS NULL` 文档分块 | 正常拷贝 BM25 索引，零 `embed_texts` 调用 |
| 源库某文件原件缺失（历史文件）或 `asset_key == ""` | 跳过原件复制 / 跳过 URL 替换，不报错 |
| Fork 中途任何一步异常或 Whoosh 写失败 | `raise_on_error=True` 触发全量回滚，返回 `500 [E-LIB-007]`，目标用户无残余数据 |

---

## Testing Strategy

1. **`backend/tests/test_plaza_api.py`**（TDD）：
   - 发布/撤回权限矩阵、`published_at` 幂等保序；
   - 广场列表过滤（`q` 含 `%`/`_` 转义、`subject`、`sort=popular|recent`、`page`/`page_size`）、`/plaza/subjects` 排序、`already_forked_library_id` 与 `question_count`/`my_role` 字段对齐；
   - 脱敏验证：`GET /plaza/{id}` 与非所有者调 `GET /knowledge/graph`、`GET /knowledge/node/{id}`、`GET /knowledge/stats` 全部剥离作者 `mastery` / 小节 `learn` / `attempts`；私有库 `404 [E-LIB-001]`。
2. **`backend/tests/test_library_fork.py`**（TDD）：
   - 全量 11 处元素构造 + 断言 `embed_texts` 调用次数 `== 0` + 逐条断言 11 处重映射（含 `/` `cover_key`、`plan_json`、`questions.node_id`、`batch_id`、`manifest["quizzes"]`、`lecture_segments.node_id`、原件 `.md` 内截图 URL、BM25-only 节点）；
   - 验证 Fork 后目标用户刷题涨掌握度不影响源库，目标库立即支持混合检索；
   - 验证自 Fork 不死循环、不刷 `fork_count`、`Idempotency-Key` 防重；
   - 注入中途异常验证全回滚零残留；验证 `seed_plaza_libraries.py` dry-run 与 `--apply` 幂等及 `plaza_official` 不可登录。

---

## Success Criteria

- [ ] `POST /publish`、`POST /unpublish`、`POST /fork`、`GET /plaza`、`GET /plaza/subjects`、`GET /plaza/{id}` 全部落地并与 `LibrarySummary` 字段 100% 对齐
- [ ] 非所有者 `/knowledge/stats`、`/knowledge/graph`、`/knowledge/node/{id}` 脱敏收口完成
- [ ] Fork 11 处重映射 + 0 嵌入克隆 + 失败回滚 + 自 Fork/幂等键测试全绿
- [ ] `seed_plaza_libraries.py --apply` 离线幂等落盘 3 个完整学科示范库
- [ ] 全量 `backend/tests`、`backend-admin/tests` 与 `ruff check` 零失败

---

## Out of Scope

- 匿名未登录广场浏览
- 上游更新同步（Pull / Merge / 冲突解决）
- 点赞/评论/收藏/举报社区体系
- 个性化推荐排序算法
