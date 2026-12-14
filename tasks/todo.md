# Task List: `library-core`

> Plan: [tasks/plan.md](plan.md) | Spec: [spec/SPEC-library-core.md](../spec/SPEC-library-core.md)  
> Verification baseline commands (Windows sandbox fallback per `AGENTS.md §0`):
> - Focused pytest: `backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py <test_paths> -q -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp`
> - Full backend pytest: `backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp`
> - Admin pytest: `backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend-admin/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp_admin`
> - Lint: `backend/venv/Scripts/python.exe -m ruff check backend/app backend/tests backend-admin/app`

---

## Task 1: Error codes & `knowledge.db` library schema + `node_aliases` PK migration

**Description:** 在 `error_codes.py` 定义 `ErrorCode.LIB_*`（`E-LIB-001`~`E-LIB-006`）；在 `core/kg/schema.py` 创建 `libraries` 与 `library_members` 表及索引，为 `nodes` 补 `library_id` 列与索引，并在 `_auto_migrate` 中幂等地将 `node_aliases` 升级为 `PRIMARY KEY (alias_key, user_id, library_id)`。

**Acceptance criteria:**
- [x] `libraries`（含 `user_id`/`name`/`subject`/`description`/`visibility`/`is_default`/`forked_from*`/`fork_count`/`published_at`）与 `library_members`（含 `library_id`/`user_id`/`role`/`invited_by`）表及索引在新建与老库打开时幂等生效。
- [x] 老库（仅有旧 `(alias_key, user_id)` 主键且 `nodes` 无 `library_id` 列）打开后自动补齐 `nodes.library_id` 并无损迁移 `node_aliases` 到 3 列联合主键。
- [x] `ErrorCode.LIB_NOT_FOUND` ~ `LIB_INVALID_OPERATION` 全部定义且通过 `ErrorCode.user_message` 输出 `[E-LIB-xxx]` 前缀。

**Verification:**
- [x] Tests pass: `test_library_core_schema.py`（Task 1 用例，先红后绿）
- [x] Lint passes: `ruff check backend/app/core/error_codes.py backend/app/core/kg/schema.py backend/tests/test_library_core_schema.py`

**Dependencies:** None

**Files likely touched:**
- `backend/app/core/error_codes.py`
- `backend/app/core/kg/schema.py`
- `backend/tests/test_library_core_schema.py`

**Estimated scope:** Medium (3 files)

---

## Task 2: `KnowledgeGraph` `library_id` scoping & `remove_library_nodes`

**Description:** 扩展 `KnowledgeGraph(user_id, data_dir=None, library_id=None)` 使其在指定 `library_id` 时将 `nodes`/`edges`/`get_node`/`add_node`/`create_node_with_content`/`find_node_by_name`/`register_alias`/`reassign_node_aliases`/`get_ai_suggestions` 严格限定在该库内，同时新增 `remove_library_nodes(library_id)` 走既有删除收口（清 MD、小节文件夹、题库孤儿、RAG 索引）；`library_id=None` 时保持 100% 原行为。

**Acceptance criteria:**
- [x] 同一用户在两个不同 `library_id` 下创建同学科、同名、同别名节点不触发跨库并轨、不撞 `node_aliases` 主键，各自 `nodes`/`edges`/`get_node` 完全隔离。
- [x] `KnowledgeGraph(user_id)`（不传 `library_id`）行为与改造前一致，可读取该用户全部节点与边。
- [x] `remove_library_nodes(library_id)` 仅删除目标库节点及其级联边/别名/MD/小节文件夹/RAG 索引/孤儿题，不影响同用户其他库。

**Verification:**
- [x] Tests pass: `test_library_core_schema.py` + `backend/tests/test_node_write_paths.py` + `backend/tests/test_kg_rag_purge.py`
- [x] Lint passes: `ruff check backend/app/core/kg backend/tests/test_library_core_schema.py`

**Dependencies:** Task 1

**Files likely touched:**
- `backend/app/core/kg/core.py`
- `backend/app/core/kg/nodes.py`
- `backend/tests/test_library_core_schema.py`

**Estimated scope:** Medium (3 files)

---

## Task 3: `KbStore`/`KbManager` & `QuizStore` `library_id` columns, scoping & subtree move

**Description:** 在 `kb_store.py` 为 `nodes`/`documents`/`import_tasks` PRAGMA 补 `library_id` 列与索引，目录树/创建/收集/子树移动均支持可选 `library_id`；在 `kb_manager.py` 透传 `library_id` 并实现 `delete_library_docs`（连同原件 `files/`、截图 `slides/`、向量与 whoosh 索引一并清理）；在 `quiz_store.py` 为 `questions` 补 `library_id` 列与索引，查询/保存/批次/统计支持可选 `library_id` 并新增 `delete_library_questions`。

**Acceptance criteria:**
- [x] `kb.db` 与 `quiz.db` 老库自动补列；传 `library_id` 时目录树、上传、出题保存与查询严格按库过滤且校验父目录同库，不传时保持向后兼容。
- [x] `move_subtree_to_library` 原子更新子树全部 `nodes.library_id` 与 `documents.library_id`，拒绝跨库非法父节点且不修改图谱。
- [x] `delete_library_docs` 与 `delete_library_questions` 彻底清理目标库记录及磁盘原件/截图/检索索引，不动同用户其他库。

**Verification:**
- [x] Tests pass: `test_library_core_schema.py` + `backend/tests/test_kb_empty_scope.py` + `backend/tests/test_wrong_question_ids.py`
- [x] Lint passes: `ruff check backend/app/core/kb/kb_store.py backend/app/core/kb/kb_manager.py backend/app/core/quiz/quiz_store.py`

**Dependencies:** Task 1

**Files likely touched:**
- `backend/app/core/kb/kb_store.py`
- `backend/app/core/kb/kb_manager.py`
- `backend/app/core/quiz/quiz_store.py`
- `backend/tests/test_library_core_schema.py`

**Estimated scope:** Medium (4 files)

---

## Checkpoint 1: After Tasks 1–3 (Storage Foundation)
- [x] `test_library_core_schema.py` 全绿
- [x] 既有 KG / KB / Quiz 关键回归测试全绿
- [x] `ruff check` 零告警

---

## Task 4: `library_store.py`, `library_access.py`, and idempotent `library_migration.py`

**Description:** 实现 `library-core` 的三个核心域服务模块：`library_store.py`（库 CRUD、成员读取、计数汇总、安全级联删库与默认库递补）、`library_access.py`（`LibraryContext`、4 角色 × 4 动作权限矩阵与 FastAPI `require_library_access` 依赖）、`library_migration.py`（`ensure_user_libraries` 幂等存量归库：按学科建库 + 按 `doc_node_marks` 归资料 + 混合目录安全拆分 + 题目归库）。

**Acceptance criteria:**
- [x] 16 组 `role × action`（`owner`/`editor`/`viewer`/`public_viewer` × `read`/`write`/`study`/`admin`）及私密库拒绝、库不存在（含孤儿成员防穿透）全部返回精确状态码与 `[E-LIB-xxx]`。
- [x] 存量迁移覆盖多学科图谱、`doc_node_marks` 关联资料、混合文件夹、游离资料与旧题目，满足树父子同库不变量且二次运行严格幂等（零重复建库）。
- [x] 删库拒绝删除用户最后一个自有库（`LIB_DELETE_LAST_DENIED`），删非最后库全介质清零并在删默认库时自动递补新默认库。

**Verification:**
- [x] Tests pass: `backend/tests/test_library_migration.py` + `backend/tests/test_library_access.py`
- [x] Lint passes: `ruff check backend/app/core/library_store.py backend/app/core/library_access.py backend/app/core/library_migration.py backend/tests/test_library_migration.py backend/tests/test_library_access.py`

**Dependencies:** Tasks 1, 2, 3

**Files likely touched:**
- `backend/app/core/library_store.py`
- `backend/app/core/library_access.py`
- `backend/app/core/library_migration.py`
- `backend/tests/test_library_migration.py`
- `backend/tests/test_library_access.py`

**Estimated scope:** Medium (5 files)

---

## Task 5: `/api/v1/libraries` CRUD routes & `main.py` mount

**Description:** 新建 `backend/app/api/v1/libraries.py`（`GET/POST /libraries`、`GET/PATCH/DELETE /libraries/{library_id}`），校验输入边界、分页返回、统一 `[E-LIB-xxx]` 错误语义，并在 `backend/app/main.py` 挂载路由至 `/api/v1/libraries`。

**Acceptance criteria:**
- [x] `GET /api/v1/libraries` 首次调用自动幂等迁移存量数据，支持 `scope=all|owned|shared`、`subject` 筛选与分页，返回 `items`、`default_library_id`、`pagination`。
- [x] `POST` (201)、`GET` (200/403/404)、`PATCH` (200/403/422 仅所有者可改且至少传 1 项)、`DELETE` (200/400/403 全介质清理) 均符合 Spec 契约。
- [x] API 响应字段均用 `snake_case`，正确暴露 `owner_id`、`owner_username`、`my_role` 与实时计数。

**Verification:**
- [x] Tests pass: `backend/tests/test_library_api.py`（CRUD 与删库用例）
- [x] Lint passes: `ruff check backend/app/api/v1/libraries.py backend/app/main.py backend/tests/test_library_api.py`

**Dependencies:** Task 4

**Files likely touched:**
- `backend/app/api/v1/libraries.py`
- `backend/app/main.py`
- `backend/tests/test_library_api.py`

**Estimated scope:** Small (3 files)

---

## Checkpoint 2: After Tasks 4–5 (Library Service & API)
- [x] `test_library_core_schema.py` + `test_library_migration.py` + `test_library_access.py` + `test_library_api.py` 全绿
- [x] `ruff check` 零告警

---

## Task 6: Wire unified `require_library_access` into `knowledge.py`, `kb.py`, and `quiz.py`

**Description:** 按 Spec 分档清单将 `Depends(require_library_access("read" | "write" | "study"))` 接入 `knowledge.py`、`kb.py`、`quiz.py` 路由，用 `ctx.owner_id` / `ctx.library_id` 驱动底层存储，并在 `kb.py` 新增 `POST /api/v1/kb/node/{node_id}/move-library`。

**Acceptance criteria:**
- [x] `editor` 带 `?library_id=` 或 `X-Library-Id` 可读写所有者库的图谱节点、目录/文档与出题；调用判分（`POST /quiz/{id}/grade`）或小节学习标记（`PUT /knowledge/node/{id}/section/{sid}/learn`）返回 `403 [E-LIB-004]` 且零改动原作者掌握度。
- [x] 携带库 L1 的 `library_id` 访问所有者另一私有库 L2 下的 `node_id` / `doc_id` / `question_id` 一律返回 `404`（防越库穿透）。
- [x] `POST /api/v1/kb/node/{node_id}/move-library` 可在用户自有两库间移动文件/目录子树；不传 `library_id` 时全部 67 个老路由向后兼容。

**Verification:**
- [x] Tests pass: `backend/tests/test_library_api.py`（全量接入与越权用例）
- [x] Lint passes: `ruff check backend/app/api/v1/knowledge.py backend/app/api/v1/kb.py backend/app/api/v1/quiz.py backend/tests/test_library_api.py`

**Dependencies:** Task 5

**Files likely touched:**
- `backend/app/api/v1/knowledge.py`
- `backend/app/api/v1/kb.py`
- `backend/app/api/v1/quiz.py`
- `backend/tests/test_library_api.py`

**Estimated scope:** Medium (4 files)

---

## Task 7: `inspect_graph_quality.py` sync + `backend-admin` deletion regression & full-suite gate

**Description:** 按 `AGENTS.md §1` 同步更新 `backend/scripts/inspect_graph_quality.py` 加入 `libraries` / 未归库 `library_id` 体检统计口径；在 `backend-admin/tests/test_admin_api.py` 补一条删号回归测试，验证删除用户自动清理 `libraries` 与 `library_members`；最后执行全仓库后端 + 运维后台 + lint 总验收。

**Acceptance criteria:**
- [x] `inspect_graph_quality.py` 能安全读取 `libraries` 并统计库数量与 `library_id` 覆盖情况（老库无该表时静默跳过不崩）。
- [x] `backend-admin/tests/test_admin_api.py` 证实删除用户时自动清除该用户的 `libraries` 与 `library_members` 行。
- [x] 后端全套测试（≥2371 + 新增）、运维后台测试（≥43 + 新增）与 `ruff check` 全部 0 failed。

**Verification:**
- [x] Full backend tests: `backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp`
- [x] Full admin tests: `backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend-admin/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp_admin`
- [x] Lint: `backend/venv/Scripts/python.exe -m ruff check backend/app backend/tests backend-admin/app`

**Dependencies:** Task 6

**Files likely touched:**
- `backend/scripts/inspect_graph_quality.py`
- `backend-admin/tests/test_admin_api.py`

**Estimated scope:** Small (2 files)

---

## Checkpoint 3: After Task 7 (`library-core` Complete)
- [x] All acceptance criteria in `spec/SPEC-library-core.md` verified with real command output
- [x] Working tree clean of stray temp files; ready for user review and next module (`SPEC-plaza-fork.md`)
