# Spec: `cross-lib-rag` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map.md](capability-map.md)  
> **Module id**: `cross-lib-rag`  
> **Depends on**: [SPEC-library-core.md](SPEC-library-core.md) (`library-core`)

---

## Objective

把对话与 RAG 检索引擎（`GraphStructureSource`、`GraphRagSource`、`KbRagSource`、Agent `rag_search` 工具与 `/api/v1/rag/*`、`/api/v1/kb/search`）升级为**「默认聚焦当前知识库 + 可选跨自有库联合检索」**，并彻底封堵他人库对话中的 PII / 掌握度泄露与静默写污染：

1. **默认单库不串台**：选定当前知识库 `library_id` 后，AI 对话的图谱结构注入（S4）、图谱片段检索（S6）、文档知识库检索（S7）、Agent `rag_search` 工具及对话后后台任务（`_analyze_and_apply`、`ensure_section_quiz_scheduled`）全部绑定该库。
2. **简洁布尔「跨库检索」开关（替代跨库合并）**：开启 `cross_library=true` 时，在当前用户的**全部自有库（自建 + Fork）**中联合召回图谱片段与文档片段，并在提示词与检索返回中标注 `[库名]` 出处（V1 不做复杂的子集多选数组 `search_library_ids`，保证 Web/API/测试一致极简）。
3. **零索引迁移 + 守住既有噪声阈值**：不改向量库与 Whoosh Schema，在检索期按允许的 `node_id` 集合过滤，同时将「用户是否手动点选文件（`unscoped` 严格噪声闸门）」与「按库过滤」正交解耦，防止 `kb_manager.search` 静默退化为宽松阈值。
4. **他人库对话全链路只读与隐私隔离**：在他人库（`viewer`/`editor`/`public_viewer`）发起对话时，严格分离 `actor_id`（提问者画像/对话历史/LLM 计费/用法模式）与 `owner_id`（只读图谱/资料），跳过全部 6 条写副作用路径，S4 隐藏原作者掌握度，工具下发采用显式只读白名单 + 运行时 fail-closed 守卫。

---

## Tech Stack

- **Runtime**: Python 3.13.13 (`backend/venv/Scripts/python.exe`)
- **Framework**: FastAPI + Pydantic v2 + SQLite 3 + NumPy + Whoosh
- **Testing**: `pytest` + `fastapi.testclient.TestClient` + `ruff`

---

## Commands

```powershell
# 聚焦运行本模块测试（Windows 沙箱兜底入口）
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests/test_cross_lib_rag.py -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp_rag

# 关联回归（空选区、商用白名单、图谱注入、Agent 计划与工具）
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests/test_kb_empty_scope.py backend/tests/test_graph_injection_query_aware.py backend/tests/test_agent_plan.py backend/tests/test_tools_registry.py -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp_rag_reg

# 全量回归 + Lint
backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp
backend/venv/Scripts/python.exe -m ruff check backend/app backend/tests
```

---

## Project Structure

### 新增文件
- `backend/app/core/rag_scope.py` — 检索库作用域解析与鉴权唯一收口（`RagLibraryScope`、`resolve_rag_scope`）
- `backend/tests/test_cross_lib_rag.py` — 单库隔离、空库绝不放大全库、`unscoped` 严格阈值保持、跨库联合召回与 `[库名]` 标注、Agent `rag_search` 同源、他人库对话 7 条 PII/写泄露防护、自有库后台分析/出题透传 `library_id`、向后兼容测试

### 修改文件
- `backend/app/models/schemas.py` — `ChatRequest` 新增可选 `library_id: Optional[str] = None`、`cross_library: bool = False`
- `backend/app/core/agent/plan.py` — 新增显式只读白名单 `READ_ONLY_CHAT_TOOLS = ("rag_search", "web_search", "fetch_webpage")` 与 `plan_for_read_only_chat()`（同步纳入 `test_agent_plan.py` 覆盖范围）
- `backend/app/core/agent_tools/dispatch.py` — 在工具分发前增加 fail-closed 守卫：当 `getattr(kg, "read_only", False)` 且工具不在 `READ_ONLY_CHAT_TOOLS` 时直接拒绝返回权限错误
- `backend/app/core/rag_pipeline/types.py` — `RagContext` 新增可选 `actor_id: Optional[int] = None`、`library_id: Optional[str] = None`、`library_ids: Optional[list[str]] = None`、`library_name_map: dict[str, str] = field(default_factory=dict)`、`read_only: bool = False`
- `backend/app/core/rag_pipeline/pipeline.py` — `hyde_query` 使用 `ctx.actor_id or ctx.user_id`（防止他人库聊天扣原作者 LLM 额度）
- `backend/app/core/rag/vector_store.py` — `VectorStore.search` 新增可选 `node_ids: Optional[list[str]] = None`（`[]` 立即返回 `[]`；>500 条分批或内存集合过滤防 SQLite 变量超限）
- `backend/app/core/kb/doc_vector_store.py` — `DocVectorStore.search` 修正 `if node_ids is not None:` 守卫（`[]` 立即返回 `[]`、绝不落入全用户扫描；>500 条分批/内存过滤）
- `backend/app/core/hybrid_search/whoosh_index.py` — `SparseIndex.search` 修正 `if node_ids is not None:` 守卫（`[]` 立即返回 `[]`；当 `len(node_ids) > 200` 时采用宽召回 + Python `allowed_set` 后过滤，避免大 `Or` AST 超时）
- `backend/app/core/rag/manager.py` — `RagManager.search` 新增可选 `library_ids: Optional[list[str]] = None`（透传至向量/BM25/`_keyword_search`/`_expand_prerequisites` 并附 `library_id`）；`stats(user_id, library_id=None)` 支持按库统计（向量按 `library_id` 计数，BM25 同步按该库 `node_ids` 过滤计数）
- `backend/app/core/kb/kb_store.py` & `kb_manager.py` — 新增 `list_libraries_file_ids(user_id, library_ids)`、`file_library_map(user_id, file_ids)`；`has_indexed_content(user_id, library_ids=None)` 保持零副作用只读 URI；`kb_manager.search` 新增 `unscoped: Optional[bool] = None` 解耦噪声闸门与库过滤
- `backend/app/core/rag_pipeline/sources.py` — `GraphRagSource` 与 `KbRagSource` 消费 `ctx.library_ids` / `ctx.library_name_map`；`KbRagSource` 透传 `unscoped=(not scoped)`，且当 `ctx.read_only` 时跳过 `_bump_reference_stats`
- `backend/app/core/graph_analyzer.py` — `build_graph_context` 新增 `hide_mastery: bool = False`（为 True 时不注入原作者掌握度百分比）
- `backend/app/core/agent_tools/tools/rag_search.py` — 继承 `kg` 的 `library_id` / `rag_library_ids` / `rag_library_names` / `actor_id` / `read_only`，使用 `actor_id` 读 `usage_mode`，返回文本带 `[库名]` 出处
- `backend/app/services/chat_service.py` — 接入 `RagLibraryScope`：分离 `actor_id` 与 `owner_id`；`read_only_chat` 跳过全部 6 条写副作用路径并强制 `plan_for_read_only_chat()` + `hide_mastery=True`；自有库对话将 `scope.active_library_id` 透传至 `_analyze_and_apply` 与 `ensure_section_quiz_scheduled`；`_build_selected_docs` 先与允许库文件集求交集
- `backend/app/api/v1/chat.py` — 解析 `request.library_id`（缺省回落 `X-Library-Id` 请求头）与 `request.cross_library`，在返回 `StreamingResponse` **之前**同步调用 `resolve_rag_scope`（使 `403`/`404` 作为正常 HTTP 状态返回）
- `backend/app/api/v1/rag.py` & `backend/app/api/v1/kb.py` — `GET /rag/search`、`GET /rag/stats`、`GET /kb/search` 统一经 `resolve_rag_scope` 支持 `library_id`（query 或 `X-Library-Id`）与 `cross_library: bool = False`

---

## Data Model & Storage Contract

本模块**不新增表、不改动向量库与 Whoosh 索引 Schema**。

### 检索期过滤原理（零迁移、防退化、防超限）

1. **图谱通路（`RagManager.search`）**：
   - `library_ids is None`：完全沿用现状（老客户端兼容）。
   - `library_ids is not None`：
     - `library_ids == []` → 立即返回 `[]`。
     - 查 `knowledge.db`：`SELECT id, library_id FROM nodes WHERE user_id = ? AND library_id IN (...)` → 得 `allowed_node_ids` 与 `node_lib_map`。若 `allowed_node_ids == []` → **立即返回 `[]`**。
     - 向量腿、BM25 腿、`_keyword_search` 与 `_expand_prerequisites` 全部严格限定在 `allowed_node_ids` 内；每条命中项附 `library_id`。
2. **文档通路（`KbRagSource.retrieve`）**：
   - 保留既有「商用模式白名单」（`kb_manager.allowed_node_ids(owner_id, mode)`：当用户画像 `usage_mode == "commercial"` 时排除非商用采集目录，个人模式返回 `None`）。
   - `user_scoped = bool(scope.get("node_ids"))`（用户是否手动点选了具体文件/目录）。
   - 若 `ctx.library_ids is not None`：取 `lib_files = kb_manager.list_libraries_file_ids(ctx.user_id, ctx.library_ids)`，与 `user_scoped` 展开的文件集合、商用白名单求**三路交集**；任一限定后为空集 → 立即返回 `[]`。
   - 调用 `kb_manager.search(..., node_ids=search_scope, unscoped=(not user_scoped))`：**即使按库传入了非空 `search_scope`，未手动点选文件时仍保持严格 `UNSCOPED_MIN_SCORE` / `UNSCOPED_BM25_REL_RATIO` 噪声闸门！**
   - 命中项通过 `kb_manager.file_library_map` 附 `library_id` 与 `library_name`。

---

## Interface & API Contract

### 1. 作用域解析契约（`core/rag_scope.py`）

```python
@dataclass(frozen=True)
class RagLibraryScope:
    owner_id: int                           # 底层 KG / KB / RAG 存储归属用户
    actor_id: int                           # 当前 JWT 登录用户（画像/对话/计费归属）
    active_library_id: Optional[str]        # S4 骨架与默认目标库（None = 老兼容模式）
    search_library_ids: Optional[list[str]] # S6/S7 允许检索的库 ID 列表（None = 不限库）
    library_name_map: dict[str, str]        # library_id -> library.name
    cross_library: bool                     # 是否跨自有库联合检索
    read_only_chat: bool                    # True = 在他人库对话，强制只读且脱敏
```

**解析真值表（`resolve_rag_scope`）**：

| 输入组合 | `owner_id` | `active_library_id` | `search_library_ids` | `read_only_chat` |
|---|---|---|---|---|
| `library_id=None` 且 `cross_library=False` | `actor_id` | `None` | `None`（老兼容模式） | `False` |
| 自有库 `L1` + `cross_library=False` | `actor_id` | `L1` | `[L1]` | `False` |
| 自有库 `L1`（或 `None`）+ `cross_library=True` | `actor_id` | `L1`（或用户默认库，若无库则 `None`） | 用户全部自有库 `[L1, L2, ...]`（自建 + Fork，均属 `actor_id`） | `False` |
| 他人库 `Lx`（`viewer`/`editor`/`public_viewer`）+ 任意 `cross_library` | `Lx.owner_id` | `Lx` | 强制 `[Lx]`（`cross_library` 强制降为 `False`） | **`True`** |
| 不存在库 → `404 [E-LIB-001]`；无权私有库 → `403 [E-LIB-002]` | — | — | 抛出 `HTTPException` | — |

### 2. 对话端点扩展（`POST /api/v1/chat` & `POST /api/v1/chat/stream`）

`ChatRequest` 新增两个向后兼容可选字段：
```json
{
  "messages": [{"role": "user", "content": "把高数洛必达法则和数分柯西中值定理联系起来"}],
  "library_id": "lib_111111111111",
  "cross_library": true,
  "conv_id": "conv_xxx"
}
```
- `library_id` 优先级：`request.library_id` > 请求头 `X-Library-Id` > `None`。
- `cross_library=true` 时，系统提示词检索片段标题自动附加来源库名：
  - 图谱区块：`### 片段 1：[高等数学（上）] 洛必达法则（使用条件）`
  - 文档区块：`### 片段 1：[数学分析·Fork] /第3章/中值定理.md`
- 复用既有 6 类 SSE 事件白名单（`text_delta`/`thinking`/`tool_start`/`tool_result`/`agent_start`/`agent_done`），不新增事件类型。

### 3. 检索端点扩展

- **`GET /api/v1/rag/search?q=...&top_k=5&library_id=...&cross_library=false`**（也接受 `X-Library-Id`）
  - 响应 `200 OK`：`{"results": [{node_id, node_name, heading, content, score, library_id, library_name}, ...], "scope": {"active_library_id", "cross_library", "library_ids"}}`。
- **`GET /api/v1/rag/stats?library_id=...`**（也接受 `X-Library-Id`）
  - 响应 `200 OK`：`{"chunks": int, "sparse_chunks": int, "library_id": str | null}`。
- **`GET /api/v1/kb/search?q=...&node_id=...&top_k=5&library_id=...&cross_library=false`**（也接受 `X-Library-Id`）
  - 经 `resolve_rag_scope` 解析作用域，命中项附带 `library_id` 与 `library_name`。

---

## Business Rules & Invariants

1. **S4 预算防爆不变量**：无论 `cross_library` 是否开启，S4（`GraphStructureSource`）**只注入 `active_library_id` 单库图谱骨架**，守住 `FIXED_SEGMENT_WARN_RATIO (40%)` / `FIXED_SEGMENT_DEGRADE_RATIO (45%)` 红线；跨库知识仅经 S6/S7 按需召回并受独立 `RETRIEVAL_SEGMENT_MAX_TOKENS (3000)` 配额限制。
2. **空库三层零放大不变量**：`VectorStore.search`、`DocVectorStore.search`、`SparseIndex.search` 收到 `node_ids=[]` 一律直接返回 `[]`，绝不因 falsy 落回全用户扫描。
3. **他人库对话全链路零泄露、零污染不变量（`read_only_chat == True`，覆盖 `viewer` / `editor` / `public_viewer`）**：
   - **主体分离**：`UserProfile(user_id=scope.actor_id)`、`usage_mode`、`conversations.db`、`run_agent_loop(user_id=scope.actor_id)`、`hyde_query(actor_id)` 全归 `actor_id`（B），绝不读取或消费 `owner_id`（A）的个人画像与 LLM Key！
   - **脱敏**：S4 `build_graph_context(..., hide_mastery=True)` 隐藏 A 的掌握度。
   - **跳过全部 6 条写副作用路径**：跳过 `auto_grade_pending`、跳过 `learn_mode_kind`/`_build_learn_block`/`_stash_learn_target`/`_stash_quiz_consent`、跳过 `ensure_section_quiz_scheduled`、跳过 `EMPTY_GRAPH_PROMPT`、跳过 `_analyze_and_apply`、跳过 `_bump_reference_stats` 与 `broadcast(GRAPH_UPDATED)`。
   - **正白名单工具 + 运行时熔断**：强制 `plan_for_read_only_chat()`（仅允许 `READ_ONLY_CHAT_TOOLS = ("rag_search", "web_search", "fetch_webpage")`），且给 `kg` 置 `kg.read_only = True`，在 `dispatch.execute_kg_tool` 层 fail-closed 拦截任何非白名单工具。
4. **自有库对话后台落库不丢 `library_id`**：`_analyze_and_apply` 与 `ensure_section_quiz_scheduled` 均绑定 `scope.active_library_id`，新分析出的节点与小节题准确归库。
5. **点名选中防跨库 IDOR**：`_build_selected_docs` 将 `kb_node_ids` 展开结果与允许库文件 ID 集合求交集，禁止通过点名文件 ID 偷读他人私有库正文。

---

## Error Handling & Edge Cases

| 场景 | 预期行为 |
|---|---|
| `/chat/stream` 传入他人私有库 `library_id` | 在建 SSE 流前同步返 HTTP `403 [E-LIB-002]`（不存在返 `404 [E-LIB-001]`） |
| 跨库开启且用户拥有 >500 个节点/文件 | SQL `IN` 500 条分批、Whoosh 宽召回 + Python 后过滤，不触发 SQLite 变量上限或 Whoosh 超时 |
| 在他人 `editor` 共写库发起对话 | 仍走 `read_only_chat=True`（对话内仅基于该库问答，改动节点请走图谱/编辑器，防止 AI 静默改坏他人库或扣 owner 额度） |
| 向量嵌入欠费降级 BM25 / `_keyword_search` | 全部降级路径严格遵守 `library_ids` 过滤 |
| 老客户端不传 `library_id` 与 `cross_library` | `active_library_id=None, search_library_ids=None`，100% 兼容既有行为 |

---

## Testing Strategy

**`backend/tests/test_cross_lib_rag.py`**（TDD）：
1. **单库严格隔离**：用户建 `lib_math` 与 `lib_cs` 两库并写入节点与文档，限定 `lib_math` 检索（图谱/KB/pipeline/API），断言零命中 `lib_cs`。
2. **空库三层防放大**：空库 `lib_empty` 直接调用 `VectorStore.search(..., node_ids=[])`、`DocVectorStore.search(..., node_ids=[])`、`SparseIndex.search(..., node_ids=[])`、`rag_manager.search`、`KbRagSource`，全部断言返回 `[]`。
3. **噪声闸门保持**：未传 `kb_node_ids` 但传了 `library_id` 时，断言 `kb_manager.search` 收到 `unscoped=True`（严格阈值不退化）。
4. **跨库联合召回**：`cross_library=True` 同时召回 `lib_math` 与 `lib_cs`，每条带正确 `library_id`/`library_name`，`_build_retrieval_context` 含 `[库名]` 标注，而 S4 图谱结构仅含 `active_library_id` 节点。
5. **Agent `rag_search` 同源**：绑定 `kg` 的库作用域后，断言 `rag_search` 严格遵守单库/跨库边界并读取 `actor_id` 的 `usage_mode`。
6. **他人库对话全链路防护**：B 在 A（有私密画像、高掌握度、待判分题、私有库文件 `doc_priv`）的公开/共写库对话：
   - 断言系统提示词不含 A 的画像与掌握度、含 B 的画像；
   - 断言 B 传 `kb_node_ids=[doc_priv]` 不会注入 A 的私密文件；
   - 断言 `auto_grade_pending` / `_stash_learn_target` / `_analyze_and_apply` / `ensure_section_quiz_scheduled` / `_bump_reference_stats` 均未写 A 的数据；
   - 断言模型仅拿到 `READ_ONLY_CHAT_TOOLS`，且直接调写工具被 `dispatch` 运行时拦截。
7. **自有库后台任务透传 `library_id`**：验证 `_analyze_and_apply` 与 `ensure_section_quiz_scheduled` 创建的节点/题目带正确 `library_id`。
8. **向后兼容**：不传 `library_id` / `cross_library` 与改造前完全一致。

---

## Success Criteria

- [ ] `core/rag_scope.py` 与 `plan_for_read_only_chat()` 落地，测试覆盖 `test_agent_plan.py` 全绿
- [ ] 默认单库对话严格隔离 S4/S6/S7、Agent `rag_search` 及后台任务；`cross_library=true` 联合召回多自有库并带 `[库名]` 出处
- [ ] `VectorStore`/`DocVectorStore`/`SparseIndex` 空列表零放大；`kb_manager.search` 守住 `unscoped` 严格阈值
- [ ] 他人库对话 7 条 PII/写泄露路径全部封堵并通过专项测试
- [ ] 全量 `backend/tests` 与 `ruff check` 全绿

---

## Out of Scope

- 跨库合并（将两个库合并为一个图谱）
- 子集多选数组 `search_library_ids`（V1 用简洁布尔开关覆盖全部自有库）
- 跨不同账号直接联合检索（需先 Fork 到自己名下）
- 跨库学习路径拼接计算
