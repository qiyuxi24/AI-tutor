# Implementation Plan: `library-core`

Source spec: [spec/SPEC-library-core.md](../spec/SPEC-library-core.md)  
Capability map: [spec/capability-map.md](../spec/capability-map.md)  
Working branch: `feat/library-plaza-collaboration` (branched from `fix/ci-auth-db-and-offline-tests`)

## Overview

为 `AI-tutor` 落地一等「知识库（`libraries`）」实体、跨库 `library_id` 列与存量幂等归库迁移、以及覆盖 `knowledge` / `kb` / `quiz` 全部 67 个端点的统一权限收口（`require_library_access`）。整个模块严格以 TDD 方式分 7 个小/中颗粒任务逐层推进，保留 `library_id` 缺省时的 100% 向后兼容，为后续 `plaza-fork`、`cross-lib-rag`、`collab-locks-lineage` 与双端 UI 奠定零返工的数据与权限底座。

## Architecture Decisions

1. **删号自动覆盖**：`libraries` 所有者列与 `library_members` 成员列统一命名为 `user_id`（API JSON 层对外映射为 `owner_id`），直接命中 `backend-admin/app/core/db.py::_user_scoped_tables` 的 schema 派生删号机制，零手工清单同步。
2. **多库别名防撞**：`node_aliases` 在 `_auto_migrate` 中事务重建为 `PRIMARY KEY (alias_key, user_id, library_id)`，允许同一用户同时持有自建库与 Fork 库且包含同名概念/别名而不撞主键。
3. **单点判权收口**：`core/library_access.py::require_library_access(action)` 解析 Query `?library_id=` 或 Header `X-Library-Id`，输出不可变 `LibraryContext(library_id, owner_id, actor_id, role, library)`。`knowledge`/`kb`/`quiz` 路由全部经它取 `ctx.owner_id` 与 `ctx.library_id`；`study` 动作（判分回写掌握度、小节学习状态、学习路径统计）严格限制 `role == "owner"`，非所有者返回 `403 [E-LIB-004]`。
4. **缺省直通向后兼容**：调用方未传 `library_id` 时，`LibraryContext.library_id` 为 `None`、`owner_id = actor_id`，`KnowledgeGraph`/`KbStore`/`QuizStore` 行为逐字节保持原样，确保既有 2371 条后端测试与 43 条运维后台测试零回归。
5. **跨库资源防穿透**：携带 `library_id` 访问单资源 ID（`node_id`/`doc_id`/`question_id`）时，底层查询同时限定 `(owner_id, library_id)`，杜绝借某公开库 ID 越权读取同一所有者另一私有库的资源。

## Task List

完整可勾选清单与逐条验收标准见 [tasks/todo.md](todo.md)。

### Phase 1: Storage & Schema Foundation
- [x] Task 1: Error codes & `knowledge.db` library schema + `node_aliases` PK migration (3 files)
- [x] Task 2: `KnowledgeGraph` `library_id` scoping & `remove_library_nodes` (3 files)
- [x] Task 3: `KbStore`/`KbManager` & `QuizStore` `library_id` columns, scoping & subtree move (4 files)

### Checkpoint 1: Storage Foundation
- [x] `test_library_core_schema.py` 与 `ruff check` 全绿，既有 KG/KB/Quiz 测试零回归

### Phase 2: Domain Services, Migration & Library API
- [x] Task 4: `library_store.py`, `library_access.py`, and idempotent `library_migration.py` (5 files)
- [x] Task 5: `/api/v1/libraries` CRUD routes & `main.py` mount (3 files)

### Checkpoint 2: Library Core Service & Access Gate
- [x] `test_library_migration.py`、`test_library_access.py`、`test_library_api.py`（CRUD/删库部分）与 `ruff check` 全绿

### Phase 3: Unified Endpoint Integration & Full Regression Gate
- [x] Task 6: Wire unified `require_library_access` into `knowledge.py`, `kb.py`, and `quiz.py` + `move-library` (4 files)
- [x] Task 7: `inspect_graph_quality.py` sync + `backend-admin` account-deletion regression & full-suite gate (2 files)

### Checkpoint 3: `library-core` Complete
- [x] `backend/tests` 全量（2403 passed / 7 deselected）、`backend-admin/tests` 全量（44 passed）、`ruff check` 全绿
- [x] 准备进入下一模块 `SPEC-plaza-fork.md`

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| `node_aliases` 表重建迁移在老库出现空 `node_id` 或重复 `(alias_key, user_id, library_id)` | High | 迁移 SQL 用 `LEFT JOIN nodes` 回填 `COALESCE(n.library_id, '')` + `INSERT OR IGNORE`，单事务原子替换，专门写老库升级回归测试 |
| 67 个路由接入 `require_library_access` 时漏掉单资源越库校验（`node_id`/`doc_id`/`question_id` 属于 `owner` 的另一个私有库） | High | 在 `KnowledgeGraph.get_node`、`KbStore.get_node_in_library`、`QuizStore.get_question` 下沉 `library_id` 校验，并用专门越库穿透测试覆盖三组路由 |
| `kb_manager` / `quiz_manager` 全局单例缓存跨测试污染 `data_dir` 或锁句柄 | Med | 遵循 `tests/conftest.py` 隔离模式，`library_store` 支持显式注入 `kg_factory` / `kb_manager` / `quiz_manager` / `db_path`，所有新测试跑在 `tmp_path` |
| 存量混合文件夹迁移破坏「子节点与父文件夹同库」不变量 | Med | 若文件夹下文件归属多于 1 个库，已归属文件提升到各自目标库根（`parent_id=NULL`），文件夹与游离文件留默认库；单测覆盖混合目录场景 |
| `DELETE /libraries/{id}` 漏删磁盘原件 / 截图 / RAG 索引 / 小节文件夹 | Med | 复用唯一删除出口 `KnowledgeGraph.remove_library_nodes` 与 `KbManager.delete_library_docs`，单测直接断言磁盘目录与索引计数归零 |

## Parallelization Opportunities

- **`library-core` 内部**：Task 1 → (Task 2 ∥ Task 3) → Task 4 → (Task 5 ∥ Task 6 的只读拆分，推荐按序更稳) → Task 7。
- **跨模块并行（`library-core` 验收通过后）**：[spec/capability-map.md](../spec/capability-map.md) 中的 `plaza-fork`、`cross-lib-rag`、`collab-locks-lineage` 三个后端模块文件边界高度正交，可并行推进（用户届时可按需通过 `/swarm` 调度多 Worker 并行实现 + 独立验收）。

## Open Questions

- 无未决项（分支起点 `feat/library-plaza-collaboration` 与默认库名「默认知识库」已由用户确认）。
