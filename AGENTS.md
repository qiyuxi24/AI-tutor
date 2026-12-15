# AGENTS.md — AI Tutor 给 AI Agent 的操作手册

> **定位**（依 [agents.md](https://agents.md/) 规范）：本文件是**给 agent 的操作手册**，不是项目百科。
> 只写三类：① **可直接执行的命令** ② **不写就会做错的硬约束/坑** ③ **文档路由**。
> 架构说明、模块职责、端点 schema **刻意不写在这里** —— 权威依次为：代码 `docstring` → 各包 `README.md` → `docs/*.md` → 运行后的 `http://localhost:8000/docs`。默认关闭，需 `.env` 设 `API_DOCS_ENABLED=true` 才开启（见 `core/config.py:102`）。
> 为什么这么瘦：AGENTS.md 能把 agent 的运行时间中位降低 **~28.6%**、输出 token 降低 **~16.6%**（arXiv 2601.20404），但**仓库概览型内容不提升成功率、反而让成本 +>20%**（ETH arXiv 2602.11988）→ 只留可执行信息。取舍经过见 `docs/归档/工程实践/AI编码Skill_ponytail实测与通用Skill选型.md`。
> 冲突裁决：用户对话中的显式指令 > 本文件。

---

## 0. 命令与环境（照抄，别自己猜）

| 事项 | 命令 / 路径 |
|---|---|
| 后端 Python | `backend/venv/Scripts/python.exe`（**必须用它**；系统 Python 的 fastapi 过旧会导入失败） |
| 一键启动 | 根目录：`.\start.ps1`（自动探测：有 Docker 走容器，否则本机开发模式；`-Local` / `-Docker` 强制，`start.cmd` 双击同一入口） |
| 启动后端 | cwd=`backend`：`venv\Scripts\python.exe -m uvicorn app.main:app --port 8000 --workers 1` |
| 启动前端 | cwd=`frontend`：`npm run dev`（Vite 5173；`/api` 已代理到 8000，SSE 走 ws） |
| 跑测试 | cwd=项目根：`backend/venv/Scripts/python.exe -m pytest backend/tests -q -m "not llm_api"`。⚠️ **若报 `PermissionError: …Temp…pytest-of-<user>`**：那是宿主沙箱对 `mkdir(mode=0o700)` 的处理缺陷（pytest 的 basetemp 正好用它，`:158`）→ 用兜底 `backend/venv/Scripts/python.exe .dsh_local/pytestrun/run.py backend/tests -q -m "not llm_api" -p no:cacheprovider --basetemp=.dsh_local/pytestrun/tmp`（脚本机制见 `docs/架构/重构实施计划_可执行清单.md` §1.4；会话切「完全权限」后不再需要）。⚠️ **旧的 `.dsh_local/run_pytest.py` 已不可用**：报 `ImportError: cannot import name 'Parameter' from 'inspect'` —— 同目录的 `.dsh_local/inspect.py`（历史临时脚本）遮蔽了标准库；新脚本 `pytestrun/run.py` 只做一件事：把 `pathlib.Path.mkdir` 的 mode 强制改成 `0o777` 再调 `pytest.main`。**运维后台套件必须另起一次调用**（两边包名都叫 `app`，合跑必 `ModuleNotFoundError`）：同上换 `backend-admin/tests` 且用 `backend/venv` 的 python（`backend-admin/venv` 未装 pytest） |
| 真实 API 测试 | 加 `-m llm_api`（真实付费 key，需 pytest-asyncio，单独跑） |
| 构建 Android | cwd=`Android`：`.\gradlew.bat :app:assembleDebug`（APK 落 `app/build/outputs/apk/debug/app-debug.apk`）。⚠️ **沙箱下必失败**（`AccessDeniedException: …\.gradle\wrapper\dists\…zip.lck`，Gradle 要写 `~/.gradle`）→ 会话切「完全权限」或 `GRADLE_USER_HOME` 指到工作区内再跑 |
| 配置真值 | 根目录 `.env`（唯一，`core/config.py` 读 `parents[3]/.env`） |
| 版本 | 真源 **两处**：`backend/app/__init__.py::__version__`（`main.py` 的 `FastAPI(version=…)` 读它）+ `frontend/package.json`。发版 = 改这两处 → `CHANGELOG.md` 顶部加一节 → `git tag -a vX.Y.Z`（**别在别处再写版本号**） |
| LLM/嵌入配置 | 对话：**每用户**（设置页「模型」自配，存 `data/llm/{uid}/models.json`（A1b 迁移后单根 = `<repo>/data`；该目录**已在 `.gitignore` 里逐个列出**，否则明文 Key 会被 `git add` 收进历史），Key 明文只在服务端）→ 主→备自动降级；未配置则回落根 `.env` 的 `LLM_API_KEY` + `LLM_BASE_URL` + `MODEL_NAME`（默认 **MiniMax-M3**）= **系统默认档**。嵌入固定：`DASHSCOPE_API_KEY` + `EMBED_BASE_URL`（阿里 text-embedding-v4，**不随用户模型切换**——换嵌入要重建索引） |

| B 站登录态（视频导入用） | 唯一来源 = **`data/bili/cookies.txt`**（Netscape 格式，由「扫码登录 B 站」写入，实现 `core/kb/bili/login.py`；**已在 `.gitignore`，删文件 = 退出登录**）→ yt-dlp 的 `cookiefile` 与平台字幕接口共用同一份；`BILI_COOKIE` / `BILI_COOKIE_FILE` 可覆盖。`BILI_COOKIES_FROM_BROWSER` **已弃用**：Edge/Chrome 127+ 有 App-Bound 加密，外部程序必然解不开（实测 Edge 156 → `Failed to decrypt with DPAPI`）。**别新建第二处凭证文件** |

## 1. 硬约束（违反必出事）

- **uvicorn 必须 `--workers 1`**：EventBus 用户队列与进程内定时 GC 依赖单进程，多 worker 各自持有总线 → 事件必丢。
- **`.env` 只有根目录一份**，不要在 `backend/` 下另建。
- **`nodes.id` 是全局 TEXT 主键**（非 per-user）；脚本/测试建节点前先 `INSERT OR IGNORE INTO users`。**给 `knowledge.db` 加表**（`node_aliases`/`mastery_events`/`doc_node_marks` 同族）= `core/kg/schema.py`（`_SchemaMixin._create_tables` 建表 + `_auto_migrate` 补索引），**并同步两处**：`scripts/inspect_graph_quality.py` 的体检口径、`AGENTS.md §6` 路由。**删号清单不需要手工同步**（2026-10-09 起由 schema 派生：`backend-admin/app/core/db.py` 遍历 `sqlite_master` + `PRAGMA table_info`，带 `user_id` 列的表一律 `DELETE ... WHERE user_id = ?`，`users` 走 `id`；回归 `backend-admin/tests/test_admin_api.py`）—— 别再写第二份手写清单。**给 `knowledge.db` 加列**（如 `nodes.sources`、`nodes.subject`）= 写进 `core/kg/schema.py::_auto_migrate` 的 `ALTER TABLE` 清单：`CREATE TABLE IF NOT EXISTS` 不给老表加字段（与 `records.py` 那条同理）。
- **用户隔离**：图谱/画像/RAG/记录全按 `user_id` 分区；`KnowledgeGraph(user_id)` 每次新建、用毕 `close()`，别跨协程共享实例。
- **对话历史的真相在服务端**（2026-10-31，P0-1/C3a）：`/chat*` 按 `conv_id` 从 `conversations.db` 组装历史，**不得**再以 `request.messages` 为准 —— 客户端那份只贡献"本轮提问"一条（无 `conv_id` 才整份采信，那是老前端兼容路径）。回合结束由 `chat_service._persist_turn` 落库（user + assistant + 工具摘要，`thinking` 不落）；前端 `localStorage` 只是离线缓存，`persist()` **不再上行**（`sync` 只做首次迁移）。**删除是墓碑**（`conversations.deleted_at`）：已删行拒绝任何写入，否则另一端的全量 sync 会把它复活。`agent_runs.conv_id` 是"按对话回放那一轮"的唯一关联键。回归 `backend/tests/test_conversation_authority.py`、`frontend/src/stores/chatStore.lifecycle.test.js`。
- **记录型库（`agent_runs` / `llm_usage` / `agent_debug_logs`）统一走 `core/records.py`**：连接 / 建表 / 补列 / 过期清理的唯一实现，三张表分属两个库（`agent_runs.db`、`debug_log.db`）。**加表 = 写自己的 schema + 调 `records.connect` + 在 `main.py::_prune_once` 的 `_JOBS` 加一行**，别另抄一套连接代码。**加列 = 写进该模块的补列清单**（如 `store._COLUMN_MIGRATIONS`，由 `records.ensure_columns` 就地补）：`CREATE TABLE IF NOT EXISTS` 既不会给老表加字段、也不会自动接线（`token_estimate` 就是这么加的；回归 `test_legacy_db_gets_token_estimate_column`）。
- **🔴 Jinja2 占位符必须双花括号**（单花括号是字面文本，**不报错**）：`data/prompts/system_prompt_common.j2` 曾把 `{knowledge_graph_summary}` / `{user_profile}` 写错 → AI **完全看不到图谱与画像**，曾被误判为"模型幻觉"，排查成本极高。改模板/加载器后**断言"值被注入"**，而不是"占位符名字出现"；诊断脚本 `backend/scripts/probe_graph_prompt.py`；回归 `backend/tests/test_prompt_loader.py`。
- **loop 默认值**：`max_rounds=5` / 单工具超时 `60s` / 循环内 `temperature=0.3` / 工具调用总次数 `12` / run 墙钟 `180s` / 同参数重复 `≤2` / 连续失败熔断 `3`（改默认值 = 改 `core/agent/loop.py` 常量 + 同步 `run_agent_loop` 签名、测试与文档）。**`max_rounds` 挡不住模型用相同参数反复重试**（`Tool Result Clearing` 还会诱发它），那一类由 `loop._LoopGuard` 拦。
- **回合计划 TurnPlan（2026-10-31，架构审查 §4）**：`core/agent/plan.py`。loop 不再只吃"字符串 + no_tools 布尔"，而是收 `plan`：`allowed_tools`（None=全量 / ()=一个不发 / 白名单=学习子集）、`tool_choice`、`finish`（`natural`/`structured` 三段收尾）、`label`（进 `agent_runs` 证据的 `loop_stop.plan`）。**提示词侧必须用同一份 plan 裁工具指南**（`chat_service._tool_capability_prompt(specs_for_plan(plan))`），否则又变成"指南教模型调一个它拿不到的工具"。`plan=None` 逐字节等价于改动前。新增工具若不在 `LEARN_TOOLSETS` 也不在 `NON_LEARN_TOOLS` → `tests/test_agent_plan.py` 变红（防学习模式悄悄漏发）。**工具结果回填统一截断** `AGENT_MAX_TOOL_RESULT_CHARS=20000`（`_clip` 只管落库）；单工具超时与 run 剩余墙钟取小；中途 LLM 失败用已有工具结果降级收尾（`stop_reason=error`）；客户端断连也落库（`stop_reason=cancelled`）。
- **排查"输出无用数据"**：调试日志 `core/agent/debug_log.py`（控制台 + SQLite `data/agent_debug/debug_log.db`，`recent(run_id=)` 回看，保留 14 天）+ 终止原因 `stop_reason`（`natural`/`max_rounds`/`time_budget`/`call_budget`/`fail_circuit`/`error`/`cancelled`，同一取值出现在 `AGENT_DONE` 事件与 `agent_runs` 证据的 `loop_stop`）。安全边界规则在 `core/agent/loop_guard.py`。**先量再改**：`backend/scripts/analyze_agent_runs.py`（只读）给出 stop_reason 分布 / 每 run 轮次与工具数 / 工具排行（含平均返回字符）/ plan 分布 / 结构化收尾缺段率。
- **日志**：唯一配置在 `core/logging_setup.py`，由 `app/__init__.py` **导入即初始化**（所以 `python scripts/xxx.py` 直跑也有日志——曾整段配置写在 `main.py`，脚本直跑时 INFO 全丢）；落点 `backend/logs/tutor.log`，`LOG_DIR` 是相对路径时按 **backend 目录**解析（不随 CWD 漂移；曾同时写出项目根与 backend 两份 `tutor.log`）。排查三入口：`tutor.log`（全局）/ `GET /agent/logs?run_id=`（agent 流水）/ `GET /agent/usage`（token 账）。**加日志只记"判定了什么、放弃了什么、为什么"**，不要记每次成功的流水。
- **git 与并发**：不主动 commit/push；本仓库**常有多个 AI 会话并发写** → 提交必须**路径限定**（禁 `git add -A` / `commit -a`），内容与预期不符先查 mtime。
- **代理残留**：注册表 `ProxyEnable=1` 残留在代理退出后会让 pip 报 `ProxyError`（httpx 也读注册表）；装包前 `$env:NO_PROXY="*"`；推 GitHub 前 `$env:HTTPS_PROXY="http://127.0.0.1:7897"`。

## 2. 项目特有约定（非标准实践，照做）

- **界面图标只有一个出口（2026-11-15）**：图形定义在 `frontend/src/utils/icons.js`（`ICONS` 常量，lucide 24×24 线性、`currentColor`、不含 stroke-width），渲染组件只有 `frontend/src/components/AppIcon.vue`（`:name` + `:size`，描边由 `strokeWidthFor(size)` 推导：≤13px→2.5、≥32px→1.5、其余 2；给了 `label` 才有 `role="img"`，否则 `aria-hidden`）。**禁止在 .vue 里再手写内联 `<svg>` 图标** —— 此前 100 份抄在 28 个文件里，同一个叉号 4 个写法，换一次风格要改 100 处。加图标 = 往 `ICONS` 加一行 + 调用处写名字，**不要加别名**（一个概念一个名字）。非图标 `<svg>`（d3 画布 `GraphMindmap.vue`、路径轨道 `PathBoard.vue`、`GraphForcePreview`）仍归各自组件。品牌图形是另一码事：`public/` 下的独立文件走 `utils/brandAssets.js`（多色、整体 `<img>`），别塞进 `ICONS`。审计脚本 `.dsh_local/audit_icons.js`（MISSING = 调用方写了未注册的名字，会静默退化成 `file`）。
- **单一事实源 / 唯一出口**：LLM 原语在 `core/llm/`（**检索侧**嵌入 `embed.py::embed_texts` —— 语义去重侧另走 `kb/embedder.py::ApiEmbedder`，共用其常量与失败语义；JSON 提取 `json_extract.py::extract_json`；`chat_create` 是唯一带 fallback 的出口（`stream.py::chat_create_stream` = 其流式变体，正文逐 chunk 回调、返回同形响应，候选链/重试仍唯一在 `chat_create` —— 别在别处另建 client；`loop._chat_once(on_delta=...)` 非空即走它）；真打 LLM 仅 `agent/loop._chat_once` 与 `call_llm`）；运行记录 `core/agent/store.py`（**唯一写入方 = loop**）；工具注册表 `core/agent_tools/registry.py`；token 计量 `core/token_counter.py`；**节点来源溯源 = `KnowledgeGraph.add_sources`**（并入去重、绝不覆盖），配套 `doc_node_marks` = 「资料 → 该资料产出/影响的节点」**账本**（`evidence.kind` 区分 `new`/`hit`）+ **增补队列**（`status` 区分 `pending`/`filled`）—— 两职责**有意共用一表**（同资料、同批节点、同生命周期）；唯一写入口 `mark_doc_nodes`/`set_mark_status`，状态**单向** `pending`→`filled`。**图谱 `nodes`/`edges` 的存储布局与检索通路说明** = `docs/知识图谱/知识图谱_数据结构与检索通路_评审与改良方案.md`（表定义仍以 `core/kg/schema.py::_create_tables` 为唯一真值）；**图谱只保留最小节点与关系边** —— 主题层（`themes`/`node_themes`、聚合下钻）已于 2026-09-27 整体下线**并删表**，勿再引入任何第二级结构或聚合大节点。
- **新建节点只有一个出口** `KnowledgeGraph.create_node_with_content(node_data, content, origin)`：4 条写路径（Agent 工具写层 `knowledge_writer` / 书籍建图 `graph_generator` / 手动 API / 问题拆解）全部走它，MD 模板唯一来源 = `core/kg/_common.py` 的 `ORIGIN_NOTES`。**禁止**在调用方自己 `open(kg.nodes_dir/...)` 写节点 MD；新增写路径时守住 `tests/test_node_write_paths.py`（逐条断言 origin，加了新路径而没复用模板就会红）。**同名并轨也在这一层**（2026-09-20）：命中同名（`normalize_node_name` + 同用户同学科，判重唯一实现 = `KnowledgeGraph.find_node_by_name`）则不新建、只并入正文，**返回实际落点 ID** —— 调用方必须用返回值建边/回执，别再自己写一份同名比较。建图语义去重状态 `dedup_status`（`ok`/`degraded` hash 兜底/`unavailable` 欠费）随 aggregate 带出。
- **图谱节点「创建/改文即入索引」只有一处收口 = `core/rag/node_indexer.py`**（2026-10-11，P0-1）：`KnowledgeGraph` 的四个写出口（`create_node_with_content` / `update_node_content` / `create_section` / `write_section`）只调 `mark_dirty`（纯内存、零 IO），由各调用方在合适时机 `flush`（异步）/ `sync_flush`（同步工具）—— **不要在写路径里各调一次 `rag_manager.index_node`**（原先全仓库只有后台图谱分析一个调用点 → 四条写路径建完都不入索引，S6 按需检索长期接近全空）。新增第 5 条写路径时**不用改本文件**（出口已挂），只需保证调用了 flush。**删除侧另有一处收口**（2026-10-11）：`remove_node` / `remove_subject` 内部调 `_purge_rag_index_for_nodes` → `rag_manager.delete_node_index`（原先只有 API 层两处显式清，Agent `delete_node` 工具与 AI 建议采纳走 kg 直删会留索引 → 已删知识点仍被 S6 检索注入）；新增删除路径同样**不用改调用方**。回归 `backend/tests/test_node_index_on_create.py`、`backend/tests/test_kg_rag_purge.py`（并要求 `tests/conftest.py::_isolate_rag_index` 隔离真实 `data/rag`）。
- **节点小节化（2026-09-27）= 纯文件层，不加任何表**：一个节点可以是**文件夹** `nodes/{uid}/{node_id}/`（`manifest.json` 路由 + 若干**平行**小节 MD，**没有主 MD**；老节点仍是单 `{node_id}.md`，不迁移）。读写唯一出口 = `KnowledgeGraph` 的 `manifest_path`/`has_sections`/`read_manifest`/`list_sections`/`read_section`/`create_section`/`write_section`/`set_section_status`/`delete_section`/`add_quiz_ref`（manifest 原子写 + 实例锁）。**小节不是图谱节点**：不进 `nodes`/`edges`、不参与判重建边与图渲染（图渲染/检索/统计只看 SQLite，零文件 I/O）。删节点/删学科/删号必须**连目录整删**（`remove_node`/`remove_subject`/`backend-admin::purge_user_storage` 已接，新增删除路径要跟上）。生成管线 = `kb/section_generator.py`（两阶段、逐节纯 Markdown 直出、单节失败不拖垮整批）；**建图阶段② 也走它**（`graph_generator._fill_sections`：新概念直接小节化；命中**老单 MD 节点**才走 `_fill_legacy` 单篇追加），小节化后由 `KnowledgeGraph.set_content_status` 把骨架翻 `filled`。**读节点正文一律走 `node_content_text`（小节优先）**——图谱注入 / RAG / 出题 / 导出 / 体检共用它，直读 `{node_id}.md` 会拿到骨架占位（"待完善..."）。体检口径 = `inspect_graph_quality.section_metrics`；设计见 `docs/知识图谱/知识图谱_节点小节化_设计与实现方案.md`。
- **LLM 调用边界**：所有对话走 `run_agent_loop`（带 KG_TOOLS）；一次性文本/JSON（出题/判分/图谱生成）走 `call_llm`（不带工具）。
- **M3 三段坑**：思考与正文**共享** `max_tokens` 预算 → 批量结构化抽取必须 `thinking=False`，长 JSON 显式调大 max_tokens（否则"空正文 / 硬截断"交替出现）。
- **换/加 LLM 服务商只改一张表 = `core/llm/provider.py`**（2026-11-16）：`Provider` 冻结 dataclass + `PROVIDERS`，四个方言差异（请求 `extra_body` 键 / 响应思考字段 / token 校准 / 探测 `max_tokens`）全在这一处。**调用方只传 `thinking=True/False`，不要自己拼 `extra_body`** —— `fallback.chat_create` 按**每一档**注入（候选链主备可能跨服务商，一个进程级 extra_body 必然对某一档发错字段）。**多轮回填不查表**：`agent/context.py::assistant_snapshot` 按网关实际下发的字段回填（DeepSeek reasoner 不回填 `reasoning_content` 会 400）。**兜底档 `openai-compat` 一个字段都不发**——"必需字段"与"未知字段"混成一个常量就是这个 bug 的根因，别再加"默认值"。回归 `tests/test_llm_provider_dialect.py`。
- **加工具 = 1 个新模块 + 1 行注册 + 3 份产物自动生成**：在 `core/agent_tools/tools/` 下**复制任一模块**（一工具一文件），改 `DESCRIPTION` / `PARAMETERS` / `GUIDANCE` / `handler` / `SPEC` 五处，再在 `tools/__init__.py` 的 `NATIVE_SPECS` 加一行；`KG_TOOLS`、执行分发、提示词「工具调用指南」全自动生效，**不要再手写第四份说明**（曾双源漂移：MCP 关闭后提示词仍教模型调不存在的工具）。编写规范/检查清单见 `core/agent_tools/tools/README.md`，一致性由 `backend/tests/test_tools_registry.py` 锁死。**MCP 工具不用改本仓库任何文件**：`core/agent_tools/mcp_host.py::_SERVERS` 加 `(前缀, 模块路径)` 即入注册表。
- **工具 handler**：同步 `(args, kg) -> str` 或 `async def`；只有当工具内需要 `asyncio.create_task` 起后台任务时才用 async（如 `quiz_generate`）——**不要为了"想 await"改协程再 `asyncio.run`**（AsyncOpenAI 单例跨事件循环会报 "Event loop is closed"）。业务错误回填 `"操作失败: …"`、权限拒绝回填 `"权限不足: …"`（`ValueError`/`PermissionError` 分级在 `dispatch` 统一兜底）。
- **SSE 事件改动三处同步**：`core/agent/events.py` 发射 → `chat_service._consume_agent_events`（**白名单 if/elif，无 else，不加就静默丢弃**）→ `frontend/src/api/index.js` 回调分发；运行类事件**必带 run_id**。**请求内事件（thinking/text_delta/tool_*/agent_*）只能走 `run_agent_loop(event_queue=...)` 的请求私有队列，禁止经 `event_bus`（`broadcast`/`notify`）** —— per-user 队列是对话流与常驻长连接 `/knowledge/events` 的**共享队列**，两个消费者会互相抢事件（2026-09-26 故障：长连接抢走 text_delta → 前端空流 → 表现为"对话没反应"，后端 agent_runs 却完整）；该队列只承载**与具体请求无关的通知/瞬态事件**（清单见 `core/event_bus.py` 模块顶部注册表，别在此写死数量：视频导入已新增 `kb_updated`/`import_progress`）。**两条对话路径都要传**（`process_message_stream` 与 `process_message`），回归 `tests/test_event_bus.py`。
- **通知类事件只有两个投递口（A2-1b，`publish` 已删除）**：全局刷新走 `broadcast(type, data=None)`；发给他一人走 `notify(user_id, type, data=None)`。**`notify` 先落库再推**（`core/notices.py` 的 `pending_notices`，与 agent_runs 同库）：推成功即标记已投递（与重连补拉互斥，不重复渲染），无订阅者则留库 → 客户端重连经 `GET /knowledge/notices/pending` 补拉。**别在调用方另写"推丢了就算"的分支，也别为通知另建一张表**；新增按 user_id 分区的行必须同步 `backend-admin` 删号清单与 `main.py::_prune_once` 的 `_JOBS`。
- **长任务的完成信号必须走通知，不能只靠 HTTP 响应（2026-11-10，建图 bug 的根因）**：`POST /kb/graph/generate` 实测 **15 分钟量级**，而 `apiClient`/Vite 代理的 timeout 都是 `300000ms` → 请求**必然先超时**；用户切页面 / 断线更没人接响应 → "后台明明建完了，前端毫无反应，要手动刷新"。**2026-11-15 起该端点改为后台任务**：`runtime.spawn(_run_graph_build(...))` 后立刻返回 `{"status":"accepted"}`（**不再在请求内 await** —— 旧写法下客户端一断连 FastAPI 就取消 handler，建图真的停在半路，不只是"显示丢了"），`GET /kb/graph/status` 暴露 `building`/`subject`/`progress`，前端 `chatStore.restoreGraphBuildStatus()` 在 `init()` 里接回"生成中"。完成（成功 / 失败 / 取消都算）仍在 `finally` 里 `notify(user_id, GRAPH_UPDATED, _graph_generated_payload(...))`，**前端判据是通知不是响应**：`chatStore.generateSubjectGraph` 超时只 `console.warn` 并返回 `null`、**不清 `graphGenerating`**（后端还在跑），结果与提示全部由 `handleGraphUpdated` 收口。⚠️ 五条不变量：① 建图通知（payload 带 `ok` 布尔）**不受** 3 秒 `sseSuppressTimer` 抑制 —— 否则用户等待期间随手做个 CRUD 就把它吃掉；② `CancelledError` 是 `BaseException`，`except Exception` 接不到，取消信号只能在 `finally` 里靠"既无 outcome 又无 error"推断；③ 发通知本身要单独 `try` —— `finally` 里抛出的异常会**顶掉**原结果/错误；④ 新增**墙钟可能超 1 分钟**的同步端点都属此列，别只靠返回值（第二处 = `POST /knowledge/node/{id}/sections/generate`，2026-11-20 同样改成 `runtime.spawn` + `finally` 里 `notify`，且**复用了 `section_generator.start_background_regeneration`** 这个既有后台入口 —— 别再另写一个）；⑤ **后台化后锁必须在后台任务的 `finally` 释放**（`_run_graph_build`），且 `_GRAPH_INFLIGHT` 现在存学科名（`dict[int, str]`）供 status 用 —— 别改回 `set`。回归 `tests/test_kb_graph_generate_notify.py`（7 例）+ `tests/test_kb_graph_guard.py`（9 例，含"端点是 spawn 不是 await"）+ `tests/test_kb_graph_status.py`（6 例）+ `chatStore.lifecycle.test.js` 10 例。
- **前端"切回前台"要补偿（2026-11-10）**：常驻 SSE 在**后台标签页冻结 / 系统睡眠 / 网络切换**后可能"看起来连着、其实收不到"（浏览器不会立刻 `onerror`），此时后端推送只剩 `pending_notices` 里躺着。故 `chatStore` 在 `init()` 挂 `visibilitychange` + `focus` → `fetchPendingNotices()` + `refreshGraph()`。⚠️ **全局只挂一份**监听器并转发给"当前活跃 store 实例"，**不要**每实例各挂一份 —— 事件源是 `document`/`window` 这种全局对象，N 个实例（HMR 重挂 / 测试）就是 N 次重复请求，2s 去重窗口挡不住这种情况（2026-11-10 被测试逮到）。`dispose()` 只摘"如果活跃实例还是我"那一份。**不重连**：重连由 boot_id 那套负责。回归 `chatStore.lifecycle.test.js`「回前台补偿」6 例，含"重建实例不叠加监听器"。
- **开发态自动刷新（改代码 → 页面自动同步，2026-09-27）**：前端改动走 **Vite HMR**（内置，无需接线）；后端改动靠 **进程标识比对** —— `GET /api/health` 返回进程级 `boot_id`（`main.py::BOOT_ID`，模块导入一次），前端 `chatStore._checkBackendBoot()` 在每次 SSE 连上时（首连 + 重连）拉一次比一次，**只有 id 变了**才发 `backend-reloaded` 事件 → `HomeView` 重挂当前子视图（`:key="viewEpoch"`）+ `refreshGraph()`，**仅 `import.meta.env.DEV` 生效**。⚠️ **不要退回"重连成功即重载"**：断线重连还有网络抖动 / 反代 300s 读超时两种成因，那样会把长耗时对话结束误判成重载并冲掉用户正在填的作答（2026-11-09 修，回归 `chatStore.lifecycle.test.js` 3 例 + `tests/test_health_boot_id.py` 3 例）。⚠️ 新增子视图若数据由组件自己 `onMounted` 拉取，**必须挂 `:key="viewEpoch"`**，否则改后端后该页数据不刷新。事件名常量 `chatStore.BACKEND_RELOADED_EVENT` 是唯一来源。`start.ps1` 后端另加 `--reload-dir data/prompts`（不在 `app/` 下，漏了改 `.j2` 不重载）。⚠️ **还必须带 `--timeout-graceful-shutdown 5`（2026-11-15）**：uvicorn 关停 worker 会死等 `server_state.connections` 清空（`server.py:303`），而该等待**默认无超时**（`config.py:218 = None`）→ 前端常驻的 `/api/v1/knowledge/events` EventSource 永不关（`event_bus.subscribe()` 是 while True）→ reload 的 `process.join()` 无限等 → 8000 仍 LISTEN 但不服务，表现为「改完代码后发消息毫无反应」，而 `tutor.log`/`agent_runs` 里什么都没有（请求到不了 handler）。判别：`logs/uvicorn-dev.log` 停在 `Waiting for connections to close` 之后再无 `Started server process`。实测见 `.dsh_local/chatprobe/repro_real.py`（无超时 12s 不退 / 有超时 5.28s 退）。
- **掌握度更新的唯一主信号 = 出题判分**：`grade_answer` 答对确定性 +20、**答错 −20（下限 10）**；小节题答错按 **20/N** 分摊（`chat_grade.section_wrong_penalty`，N = 小节数，`max(1, …)` 兜底）。下限只夹扣分、**绝不把 mastery=0 的节点抬高** —— 钳位在 `kg.add_mastery(..., floor=10)` 的写事务内（2026-11-16，回归 `tests/test_mastery_floor.py`）。`update_mastery` 只认 3 种硬证据（实测模型**从不主动调用**它）。**手动改掌握度的入口已全部删除（2026-09-28）：节点详情滑块 + `PUT /knowledge/node/{id}/mastery` 端点 + `chatStore.updateMastery`，勿重加**（`update_node_info` 的 mastery 写入通道本身保留，判分要用）。触发类提示词必须写成**铁律**并写明"**不要**用追问代替出题"（对立表述），否则会被更强的既有教学原则盖过；出题必须跨调用去重（`avoid_questions=`），否则重答同题可刷掌握度。
- **错误码**：`core/error_codes.py` 定义 `ErrorCode.*`；异常信息以 `[E-XXX]` 开头并走 `log_error()`。
- **请求结构**：`ChatRequest.messages = [{role, content}]`，另带可选 `current_node`/`kb_node_ids`（2026-09-26 起三种引导模式已合并为单一提示词，`mode` 字段已删，见 `data/prompts/system_prompt_common.j2`）；RAG 检索前读 `UserProfile.get_usage_mode()`。
- **知识库可见性 = 源自己证明，不是调用方传参**：`KbRagSource.should_query` 直接查"该用户有没有已索引资料"（`kb_manager.has_indexed_content`，只读探测、零副作用 —— 不许调 `_get_vec_store()`，那会给没用过知识库的用户凭空建库）。曾经它写成 `bool(ctx.kb)`，把"源是否启用"外包给调用方构造的 `ctx.kb`：chat 侧按前端 `kb_node_ids` 判空、rag_search 侧只在 `source=="kb"` 时构造，两处都错 → 上传资料对 LLM **整源不可见且不报任何错**（最难排查的一类）。**范围 ≠ 开关**（两个正交维度，别再让任一字段兼职）：`RagContext.kb` 只表达"在哪些文件里找"（None = 不限范围）；`RagContext.sources` 只表达"选哪些源"（None = 全部；`rag_search` 的 graph/kb 选择走它，不再靠把 kb 置空）。回归：`tests/test_kb_source_availability.py`、`tests/test_chat_kb_scope.py`、`tests/test_pipeline.py`（ctx.sources 段）、`tests/test_rag_tool.py`。
- **源分三类，别再混**：① `required=True`（现只有 `GraphStructureSource`）=「每次必须送达的上下文」，**不受** `router` 节流与 `ctx.sources` 影响（图谱结构是教学的唯一边界，学生说"你好"也得给）——kg 经 `ctx.metadata["kg"]` 传入，缺省返回空且**不得自查库**（否则测试会碰真库）；② 普通检索源（graph / kb）= 需要 query + 过节流 + 被 `ctx.sources` 选中；③ 图谱**结构**（有哪些知识点，保证可见）与图谱**片段**（相关正文，按需检索）是**两个**源。`chat_service._build_graph_summary` 经 pipeline 取结构（等价重构，注入文本逐字符不变，回归 `tests/test_graph_structure_source.py`）。
- **上传必须原子**：`kb_manager.upload_and_index` 里 `add_file` 先提交、`_index_document` 后跑，索引失败必须回滚删节点（回滚用 `except BaseException` —— 客户端断连的 `CancelledError` 绕过 `except Exception`，会留下"有正文、无索引"的孤儿：用户在知识库看得见、点得开，AI 永远检索不到）。**前端上传超时不再是 120s**（扫描版 PDF 逐页 OCR 是分钟级）。存量孤儿体检/重建 = `backend/scripts/reindex_kb.py`（`KbManager.reindex_file`：正文已在 `documents.extract_text`，不重新解析）。
- **原件（真预览用，2026-09-28）**：`data/kb/{uid}/files/{node_id}{ext}`，路径由 `kb_manager._raw_path` 从 (uid, node_id, `documents.file_type`) 完全推导 —— **不加表也不加列**；上传时与索引同批落盘（失败一起回滚），读出口 = `GET /kb/node/{id}/raw`（`kb_manager.get_raw_path`，前端 PDF/Word/Excel/图片走它，其余走 `/text` 的解析正文）。**新增任何删除路径都要跟着删原件**（`kb_manager.delete_node` 已接；删号由 `purge_user_storage` 整删 `data/kb/{uid}` 覆盖，不用动）。历史文件没原件 → `/raw` 404，前端静默回退正文。⚠️ 原件不设上限，扫描版 PDF 会原样占盘。
- **视频导入 = 合集展开 + 持久化队列 + 可选截图**（2026-10-30）：分集发现 = `core/kb/bili/collection.py`（多 P `pages[]` / 合集 `ugc_season`；链接带 `?p=N` 只导该集）；排队 = `core/kb/import_queue.py`（状态在**每用户 `kb.db`** 的 `import_tasks`/`import_items`——per-user 库天然隔离，删号无需另维护清单；每用户单 worker 串行，任务级 pause/resume/cancel/retry/reorder + **分集级** `retry`/`cancel`，进程重启由 `main.lifespan` 的 `resume_all()` 续跑）。**别再引入 `_LECTURE_INFLIGHT` 或"提交即 spawn 导入协程"**。**进度分两半**（2026-11-01）：`stage`/`started_at` **落库**（刷新/换设备后仍知道"卡在哪一步、还要多久"，`import_task_progress` 给出耗时与 ETA），段内进度仍是瞬态 `import_progress`（带 `item_id`/`item_index`/`item_total`）——**前端只认 `GET /kb/import/tasks` 这一份真相**，别再另存一份本地任务卡。可选预检 `POST /kb/import/inspect`（不建任务：集数/总时长/字幕/缺依赖）。截图落 `data/kb/{uid}/slides/{asset_key}/`（`documents.asset_key` 记映射，`delete_node` 连目录删），正文写 `/api/v1/kb/slides/{key}/{n}.jpg`；`<img>` 带不了 JWT，前端 `KbTextPreviewDialog` 用 axios 取 blob 换 objectURL。**`kb.db` 加列 = `kb_store._create_tables` 里 PRAGMA 补列**（它没有 `_auto_migrate`，别只改 `CREATE TABLE`）。
- **视频收纳 + 一步出讲义（2026-11-16）**：**收纳** = `视频课程/{合集}/{NN 集标题}/讲义.md`、单集 `视频课程/{视频标题}/讲义.md`（唯一实现 `import_queue._item_folder`，逐级 `KbManager.ensure_child`；文件夹必须等 `fetch_lecture` 拿到真标题才建，提交时只有 bvid；`NN` 是两位序号，因为 `get_children` 按 `name` 排序、中文标题不保序）。**讲义构建唯一出口 = `core/kb/lecture_builder.py`**（`plan_segments`→`write_segment`→`render_lecture`→`build`，导入队列与 `POST /kb/lecture/{id}/restructure` 共用；`lecture_structurer` 只留时间等分保底 `degraded_segments` + 起名，别再在这两个调用方各拼一份切片/成文）。档位 `level ∈ {lecture,transcript}` 存 `import_tasks.lecture_level`（默认 `lecture` 导入即落切片 + `structured_at`，`transcript` 只存转写稿）；`import_items.collection`/`folder_seq` 只服务收纳。⚠️ 两个坑：① `build` 必须自己兜住"frames 为空但只有字幕"（`timeline.merge` 无帧即无段，照搬会静默退回转写稿）；② 构建器进度回调的键**不能叫 `index`/`total`**（`_progress` 已把它们当位置参数，重名 = 整集 TypeError 失败）。
- **README 纪律**：根 README 依 `docs/工程实践/README_编写规范.md`（中文 SSOT，英文派生镜像）；本文件与 README 视角不同，**别互相复制**。

## 3. 写代码的纪律（已装 skill，按场景选一个）

| 场景 | 用哪个 skill | 要点 |
|---|---|---|
| 小改 / 纯样式 / 文案 | `ponytail` | 七阶阶梯压缩 diff；**不为指标造测试** |
| 中大型 / 数据层 / 安全·并发路径 | `test-driven-development` | 先写失败测试，再实现 |
| 修 bug | `systematic-debugging` | 先定位根因再动手，"症状补丁"算失败 |
| 宣称"做完了/修好了"之前 | `verification-before-completion` | 先跑命令、贴出输出，**证据先于断言** |
| 给整体改动做过度设计审查 | `ponytail-review`（另有 `-audit` / `-debt`） | 输出 `net: -N lines` |

**永不让步（任何 skill 都不得简化掉）**：输入校验、错误处理、安全、可访问性、用户明确要求的东西。
**外部 skill 与本文件冲突时，以本文件为准**（例：`brainstorming`/`writing-plans` 里的 "frequent commits" ✗ 本项目"不主动 commit"；`ponytail` 的"测试也 YAGNI" ✗ 中大型改动走 TDD）。
实测与选型依据：`docs/归档/工程实践/AI编码Skill_ponytail实测与通用Skill选型.md`（结论：ponytail 省的是 **diff**，不是 token，回本阈值 ≈ 不省则要多写 >2K token 的代码）。

## 4. 改架构前必读的坑（每条一句，细节在链接里）

1. **异步双入口**：loop 调 `execute_kg_tool_async`（协程 handler 直接 await）；同步入口 `execute_kg_tool` 供测试/非 async 调用方，**不能执行协程 handler**（工作线程里没有运行中的事件循环）。
2. **messages 双形**：`_build_api_messages` / `estimate_single_call` 兼容 dict 与 Pydantic，`agent/estimator._predict_completion_features` 只读 dict。
3. **token 指标冗余**：`context_tokens` 可由 `token_usage` 推导，向后兼容保留。
4. **双记录并存**：conversations 消息内嵌 thinking/tools（前端在消费）vs `agent_runs.evidence`；回源要知道两处，未来以 agent_runs 为回放源。
5. **`/knowledge/events` 两个陷阱**：必须 `subscribe(user_id=...)`（全局队列收不到 per-user 事件）；`_cleanup_stale_queues` 会清空闲队列 → 已加 `_active_subs` 保护，否则长连接**永久收不到事件**；`notify(X, ...)` 只在 X 队列已存在时投递（否则留库待补拉，断线期间的通知不会丢）。
6. **分层保留**：`store.prune(full_days=30, strip_days=180)`，启动 + 每日 GC 自动执行。
7. **已收敛的历史遗留（别引回来）**：`core→api` 反向依赖、私有符号跨模块、llm_client 上帝模块、工具注册 3 处分散（均 2026-09-08/09-15 处理）。
8. 想知道"为什么这么设计"：`docs/项目历程_决策与效果记录.md` + `.codebuddy/memory/MEMORY.md`。

## 5. Android 客户端（`Android/`，原生 Compose）

**定位**：`Android/` 是**原生 Kotlin + Compose 客户端**，不是 WebView 套壳 —— 手机端 UI/交互从零写，`frontend/` 桌面 Web 本届冻结（只修不扩）。**`main` 上** = 官方模板 + 一次成功构建（`app-debug.apk` 11.2 MB / 36 tasks / 6m10s），7 个 `.kt` 全是模板文件。⚠️ **真实现状不在这**：业务代码在**分支 `feat/android-chat`**（2026-11-12 实测：**52 个 `.kt` / 49 文件 / +6343 行**，已做到 SSE 流解析 + Markdown（表格/公式/转义）+ 对话页流式渲染与引用工具栏）。**动手前先 `git log origin/feat/android-chat`，别以为这里是空壳**；进度清单见 `TODO.md §13`。

### 5.1 命令（cwd=`Android`）

| 事项 | 命令 |
|---|---|
| 编 debug APK | `.\gradlew.bat :app:assembleDebug` → `app/build/outputs/apk/debug/app-debug.apk` |
| 装到设备 | `.\gradlew.bat :app:installDebug`（`adb devices` 里有设备才行） |
| JVM 单元测试 | `.\gradlew.bat :app:testDebugUnitTest`（`app/src/test/`） |
| 真机/模拟器测试 | `.\gradlew.bat :app:connectedDebugAndroidTest`（需设备在线） |
| 查工具链 | `.\gradlew.bat --version`（`Launcher JVM` 应显示 21.0.10） |
| 联调后端（推荐） | 根目录 `.\start.ps1 -Local -Lan`（后端监听 `0.0.0.0:8000`，启动末尾打印局域网地址）→ App 的 baseUrl 填那个 `http://<LAN-IP>:8000` |
| 联调后端（模拟器同机） | 先起后端（`.\start.ps1`），再 `adb reverse tcp:8000 tcp:8000`，baseUrl 用 `http://127.0.0.1:8000` |

**两个必须先处理的环境坑**（不是代码问题，别去改 gradle 配置）：
1. **沙箱下 gradle 必失败**：`AccessDeniedException: …\.gradle\wrapper\dists\…zip.lck` —— Gradle 要写 `~/.gradle`。会话切「完全权限」，或把 `GRADLE_USER_HOME` 指到工作区内（`mklink /J` 在沙箱下也建不了，别试）。
2. **pwsh/curl 的 TLS 在本机会失败，但 Java/Python 正常** —— 不要因为 `curl` 报错就断定"没网/不能构建"，Gradle 走 JVM 栈是通的（实测拉 `dl.google.com` 的 AGP pom 200）。

### 5.2 工具链真值（`Android/gradle/libs.versions.toml`）

`agp 9.2.1` / `kotlin 2.2.10` / `composeBom 2026.02.01` / `gradle wrapper 9.4.1` / `JDK 21`（`D:\program files\Android stdio\jbr`，openjdk 21.0.10，**不用另装**）。`minSdk 24`、`targetSdk 36`、**`compileSdk = android-36.1`**（本机 `platforms/` 只有 `android-35` 与 `android-36.1`，没有 36 —— 别把 `minorApiLevel = 1` 删掉）。
网络层只用 **OkHttp 4.12.0 + Gson 2.11.0**（已在缓存里）。**不要引 Retrofit**：对话流与常驻事件都是 SSE，本来就要裸 OkHttp 流式读，再套一层只会让两个 HTTP 抽象互相翻译。

### 5.3 不写就会做错的六条

1. **AGP 9 的新 DSL，别改回老写法**：`compileSdk { version = release(36) { minorApiLevel = 1 } }`（不是 `compileSdk = 36`）、`buildTypes.release { optimization { enable = false } }`（不是 `isMinifyEnabled`）。
2. **`settings.gradle.kts` 里没有 `org.jetbrains.kotlin.android`**：AGP 9 内置 Kotlin 插件，plugins 块只有 `android-application` + `kotlin-compose`。加第三行会直接报插件冲突。
3. **依赖只能加在 `libs.versions.toml`**：`repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)`，在模块 `build.gradle.kts` 里写 `repositories { }` 会让构建失败。加库 = toml 三段（`[versions]` / `[libraries]` / 引用）+ `app/build.gradle.kts` 的 `dependencies`。
4. **`AndroidManifest.xml` 的 `INTERNET` 权限**：模板原本一条 `<uses-permission>` 都没有，缺了它所有网络请求抛 `SecurityException`（表现得像"网络错误"，很难查）。已补，别删。
5. **RSA 登录必须显式指定 OAEP 参数**：后端 `core/transport_crypto.py` 用 `OAEP(mgf=MGF1(SHA256), algorithm=SHA256)`。Android 侧要
   `Cipher.getInstance("RSA/ECB/OAEPWithSHA-256AndMGF1Padding")` **再** `init(ENCRYPT_MODE, key, OAEPParameterSpec("SHA-256", "MGF1", MGF1ParameterSpec.SHA256, PSource.PSpecified.DEFAULT))`。
   只写 `OAEPWithSHA-256AndMGF1Padding` 会用系统默认的 **MGF1-SHA1** → 后端必然解密失败 400 `[E-AUTH-007]`，而且报错信息看不出是 MGF1 的问题。注意方向：客户端持有公钥，做的是 **加密**（`ENCRYPT_MODE`），服务端才解密；旧版本这里误写成 `DECRYPT_MODE`，照抄会登录失败。`Android/README.md:83-92` 与 `frontend/src/utils/crypto.js:21-31` 已是正确写法。
6. **SSE 解析要忽略注释帧**：`text_delta` 的字段名是 **`token`**（不是 `text`）；`event_bus.SSE_HEARTBEAT_SECONDS = 15.0` 会发 `: keepalive\n\n`，**以 `:` 开头的行必须整行跳过**，否则 JSON 解析崩。

### 5.4 后端契约（写客户端只需看这四张表）

| 用途 | 端点 | 关键点 |
|---|---|---|
| 取公钥 | `GET /api/v1/auth/public-key` | `{"public_key": "<PEM>"}`，进程级缓存，别每次登录都拉 |
| 登录 / 注册 | `POST /api/v1/auth/login`、`/auth/register` | body `{"username","password"}`，**password = RSA-OAEP 密文的 base64**；明文长度须 6–50（超了 422）。登录回 `{"token","user":{"id","username","role"}}`，注册 201 |
| 对话 | `POST /api/v1/chat/stream` | body = `{messages:[{role,content}] (全部历史), current_node?, kb_node_ids?, kb_node_name?, conv_id?}`；`text/event-stream`。**同 `conv_id` 的回合在服务端串行**（第二端要等第一端跑完才开始推流） |
| 常驻事件 | `GET /api/v1/knowledge/events?token=<JWT>` | JWT 在 **query**（EventSource 带不了 header）；断线后 `GET /api/v1/knowledge/notices/pending` 补拉离线通知 |

- **SSE 事件白名单共 6 类**（`services/chat_service.py::_format_agent_sse`）：`text_delta`→`{"token":…}`；`thinking`/`tool_start`/`tool_result`/`agent_start`/`agent_done` 原样透传（含 `run_id`）。**未知类型服务端静默丢弃** —— 客户端不要为某类事件"等不到"而怀疑自己解析错。
- 限流：登录 5 次/60s/IP、对话 20 次/60s/IP，超限 **429 + `Retry-After`**（秒）。
- **CORS 与原生 App 无关**（App 不发 `Origin`），`CORS_ALLOW_ORIGINS` 只影响 Web 与 WebView 壳。
- 错误响应统一 `{"detail": "[E-XXX] …"}`（`core/error_codes.py`）；`401` 表示 token 失效，**只有** Auth 端点才有"密码错(400/401)"的语义差异（改密接口刻意回 400，见 `api/v1/auth.py` 注释）。

### 5.5 怎么参考 / 代码放哪

- **唯一参考实现是前端 `frontend/src/api/index.js`**（REST + SSE 的实际收发，含 `Authorization: Bearer`、`AbortController` 取消、错误分流）与 `stores/authStore.js` + `utils/crypto.js`（登录链路、公钥缓存、加密调用点）。**照抄的是"请求怎么发、错误怎么处理"，不是 UI** —— `frontend/` 是桌面布局，390px 下必然重叠，抄结构等于把坑搬过来。
- **后端是唯一真值**：契约有疑问直接读 `backend/app/api/v1/*.py` 的 docstring 与 Pydantic model，别信文档里的转述。
- 建议分层（当前只有 `MainActivity.kt`，新代码按此落）：`data/`（OkHttp client、DTO、Repository、SSE 事件解析）/ `domain/`（用例）/ `ui/feature/<tab>/`（Compose + ViewModel）。`ui/theme/` 是固定品牌色板（`dynamicColor` 已删，别加回来），直接用 `MyApplicationTheme`。
- 模板里要改的占位：包名 `com.example.myapplication`（改 = `namespace`+`applicationId`+目录+`MainActivity` 等 import+`themes.xml` 的 `Theme.MyApplication`+`ExampleInstrumentedTest.kt:22` 的断言，共 6 处）、`res/values/strings.xml` 的 `My Application`、`rootProject.name = "My Application"`。
- **本地明文 HTTP 已配好，分两套**：`app/src/main/res/xml/network_security_config.xml`（release 用）只放行 `127.0.0.1` / `localhost` / `10.0.2.2`；**`app/src/debug/res/xml/network_security_config.xml`（debug 用）同名覆盖、全放开明文** —— 因为联调时后端在开发机上，每个人的局域网 IP 都不同，而 network-security-config 不支持网段，让每个人改 XML 既麻烦又改错。debug 源集不进 release 包，所以 release 仍禁止明文。**别把 debug 那份的宽松写法搬到 main 那份里**。
- **开工前先读 `Android/README.md`**：里面有 tab 骨架、第一个里程碑（跑通登录 + 一轮对话流）、以及"哪些事不要自己拍板"的清单。它是给人看的，本文件（AGENTS.md）是给 agent 看的，两者视角不同别互相复制。

## 6. 文档路由（要查什么去哪）

| 要查什么 | 去哪 |
|---|---|
| **文档总索引（先看这里）** | `docs/README.md`（按主题分类、每个主题的唯一权威文档；新增/归档文档时同步本表） |
| 端点 / 请求响应 schema | 起后端后 `http://localhost:8000/docs`（**唯一端点级权威**）；默认关闭，需 `.env` 设 `API_DOCS_ENABLED=true` 才开启（见 `core/config.py:102`），否则 404 |
| 整体架构与快速上手 | 根 `README.md` |
| **数据根 / 路径取径（唯一声明处）** | `backend/app/core/storage.py`（`DATA_ROOT` + 每域取径函数，保留一版旧路径回退）；一次性迁移 = `backend/scripts/migrate_data_root.py`（**默认 dry-run**，`--apply` 才动）；回归 `backend/tests/test_storage_paths.py` / `test_migrate_data_root.py` |
| **全项目架构问题清单与重构路线（P0~P2 / Phase A-B-C）** | `docs/架构/整体架构_问题清单与重构方案.md`（根因「主体性错层」另见 `TODO.md` §3）；**执行施工计划 / 分工与验收 / 任务 ID** → `docs/架构/重构实施计划_可执行清单.md` |
| **比赛材料里的数字 / 能力口径（唯一来源，别自己数）** | `docs/架构/演示口径与操作卡.md`（实测数字 + 「能演示」/「只能写不能演」的分界 + 禁止出现的说法 + 演示 SOP；原《可演示事实清单》《演示操作卡》《演示预演记录》《待拍板问题》已并入并移入 `docs/归档/架构/`） |
| **Agent 内核逐模块职责 / 时序 / 改码坑** | `backend/app/core/agent/README.md` |
| **工具系统（注册表 / 分发 / 不变量）改码指南** | `backend/app/core/agent_tools/README.md` |
| **加/改一个工具（一工具一文件、三条硬约定、检查清单）** | `backend/app/core/agent_tools/tools/README.md` |
| **LLM 原语包（客户端 / 思考 / 回退 / 嵌入 / JSON 提取 / 每用户模型）** | `backend/app/core/llm/README.md` |
| **用户自配模型（存储 / 状态机 / 降级档位 / 端点）** | 代码 = `backend/app/core/llm/user_models.py`（存储 + 状态机）+ `api/v1/llm_models.py`（端点）；候选链接入点 = `llm/fallback.py::chat_create(user_id=…)`；测试 = `tests/test_user_models.py` / `test_user_model_routing.py` / `test_llm_models_api.py` |
| **MCP 模块（server 本体 + 宿主接线 / 搜索后端降级链）** | `backend/app/mcp_servers/README.md` |
| 模块级最新契约 | 对应模块 `*.py` 的 **docstring**（代码优先于文档） |
| Agent Loop 设计决策 / 业界调研 | `docs/AgentLoop/AgentLoop_重构设计讨论.md`（§14 = 业界真 Agent 循环共识骨架；原《AgentLoop_业界调研与学习路线》已并入并移入 `docs/归档/AgentLoop/`） |
| 上下文工程（预算 / 裁剪 / 预估） | `docs/上下文工程/上下文工程_调研与差距审计.md`、`docs/上下文工程/上下文工程_预算框架.md`、待办见 `TODO.md` §5 |
| **Prompt 缓存命中率（成本 / 剪链点）** | `docs/上下文工程/上下文工程_Prompt缓存命中率_调研与优化方案.md`（MiniMax 缓存机制 + **实测机理 §1.5** + 剪链点清单 + 改造清单）；复跑证据 = `backend/scripts/probe_prompt_cache.py`；观测面板 = 运维后台「用量与缓存命中」 |
| 知识图谱（**唯一参照 = 参照系契约**） | `docs/知识图谱/知识图谱_参照系契约.md`（唯一参照）+ `docs/知识图谱/知识图谱_检索与注入_方法与现状.md`（检索/注入方法与现状）+ `docs/知识图谱/知识图谱_外部调研_论文开源与多源融合.md`（论文/开源/多源融合） |
| 已归档的过期文档（快照类，只作历史出处） | `docs/归档/<模块>/`（现有 `docs/归档/知识图谱/知识图谱_模块结构与封装调研.md`）；引用归档文档时用归档路径，别再写回 `docs/<模块>/` |
| 图谱质量体检 / 存量同名合并 | `backend/scripts/inspect_graph_quality.py`（`--user N` 单用户、`--fix-dupes [--apply]` 合并，默认只读）；指标口径与验收基线见 `TODO.md` §4（体检脚本已把基线口径固化在脚本里） |
| **图谱数据结构（schema / 索引 / 检索通路）** | `docs/知识图谱/知识图谱_数据结构与检索通路_评审与改良方案.md`（15 项问题分级 + KG-D1~D15 改造清单；**设计说明 / 选型理由 / 业界对比 / 准确率口径已并入同一份** §3~§7）；表定义仍以 `core/kg/schema.py::_create_tables` 为准 |
| **节点小节化（文件夹 + manifest.json + 平行小节 MD）** | 设计 SSOT = `docs/知识图谱/知识图谱_节点小节化_设计与实现方案.md`；读写出口 = `core/kg/sections.py` 的 manifest/section 方法；生成管线 = `kb/section_generator.py`；体检 = `inspect_graph_quality.py::section_metrics`。**已作废**：主题层 `themes`/`node_themes`（2026-09-27 连表带数据删除，原两份设计文档同删） |
| **知识图谱实现（拆分后落点）** | `backend/app/core/kg/`：`KnowledgeGraph` = 各分域 mixin 组合（`_common` 常量/helper、`core` 连接与护栏、`schema` 建表迁移、`nodes`、`edges`、`paths`、`content`、`sections`、`mastery`、`sources`）；`core/knowledge_graph.py` 仅转发层（`from app.core.knowledge_graph import KnowledgeGraph` 不变） |
| **图谱 RAG 索引（创建即入索引）与 S4 注入选片（2026-10-11）** | 索引收口 = `core/rag/node_indexer.py`（登记 + flush；挂点 = `KnowledgeGraph` 四个写出口）；S4 两段式选片 = `core/graph_analyzer.py::_render_focus_blocks`（`focus_ids`），接线 = `chat_service._build_system_prompt`/`_build_graph_summary`；问题与证据 = `docs/知识图谱/知识图谱_检索与注入_方法与现状.md` §4（诊断）、施工与验收 = 同文 §5（改进计划）；回归 = `tests/test_node_index_on_create.py`、`tests/test_graph_injection_query_aware.py` |
| RAG / 文档解析 / 检索 / 出题 | `docs/RAG/RAG_*.md`、出题当前权威 = `docs/教学模块/QUIZ_出题重构_调研与改进思路.md`（背景调研 = `QUIZ_出题逻辑调研.md`） |
| **试卷归档（拆题 / 入库 / 知识点关联）** | `docs/教学模块/试卷归档_调研与实施方案.md`（解析引擎选型不重复，引用 `docs/RAG/RAG_文档解析（含视觉与PDF）_调研与实施方案.md`） |
| MCP 网页搜索 | `docs/RAG/MCP_网页搜索工具_调研与实施方案.md` |
| 采集模块 | `docs/教育资料采集/教育资料采集模块_设计讨论.md` + 待办见 `TODO.md` §6 |
| 部署与运维 | `deploy/README.md` → `docs/运维部署/Docker_学习路径与工程化部署.md` → `docs/运维部署/运维_生产上线与日常运营指南.md`；线上实例 = `docs/运维部署/运维_线上实例手册.md`，**安全评估（P0/P1 发现与加固路线）** = `docs/运维部署/运维_线上实例安全评估报告_2026-10-19.md` |
| AI 编码 skill 的效果实测与选型 | `docs/归档/工程实践/AI编码Skill_ponytail实测与通用Skill选型.md` |
| 历程 / 决策 / 踩坑总表 | `docs/项目历程_决策与效果记录.md` |
| 实现细节 / 评测数字 / 运维后台 / 部署 / 比赛结论（记忆蒸馏归档） | `docs/知识沉淀_跨会话决策归档.md` |
| 跨会话决策与硬约束（AI 会话必读） | `.codebuddy/memory/MEMORY.md` |
| 未完成项（唯一待办总表） | `TODO.md`；完成侧归档 = `done.md`（只追加） |

## 7. 提交与测试纪律

- 测试口径写进回复/PR：`pytest backend/tests -q -m "not llm_api"` → 期望 **2498 passed + 1 skipped / 7 deselected**（2026-12-14 复核，190.16s；+121 例 = PR#15 合入的 IM 全栈：`test_im_core.py` / `test_im_messages_realtime.py` / `test_library_multi_subjects.py` 等）。上一档 **2377 passed + 1 skipped / 7 deselected**（2026-11-20 复核，232.76s；+7 例 = `sections/generate` 后台化：新增 `test_section_background_regen.py` 7 例，同时 `test_api_node_sections.py` 的端点契约改成「入队即返回 / 409 去重 / 404 不起任务」）。上一档 **2370 passed + 1 skipped / 7 deselected**（2026-11-16 22:11 复核，112.18s；+15 例 = 错题本与答错降级：`test_mastery_floor.py` 5 + `test_wrong_question_ids.py` 3 + 判分/端点 7）。上一档 **2355 passed + 1 skipped / 7 deselected**（2026-11-16 复核，149.32s；视频收纳 + 一步出讲义 +19 例：`test_lecture_builder.py` 13 + `test_import_queue.py` 4）。⚠️ **别用 `backend/venv/Scripts/python.exe` 跑**：该 venv 的 `python.exe` 现为 255KB 的 py.exe 启动器形态，写文件型 SQLite 会静默丢写（`CREATE` 返回成功但 `sqlite_master` 空、commit 后 0 字节）→ 改用系统 Python 3.13 + 四段 `PYTHONPATH`（venv 的 `site-packages`、其下 `win32`、`win32\lib`、`pywin32_system32`，缺一段 `test_mcp_web_search.py` 会 `ModuleNotFoundError: pywintypes`）。`core/auth.py` 的 `_ensure_user_active`（token 的 uid 必须真实存在于 `users`，否则 401 `[E-AUTH-003]`）已落地，原先用它「拿不存在的 uid 42 造 token」的 `test_auth.py::test_valid_token_returns_user_id_without_warning` 与 `test_no_deprecated_api.py::test_created_token_round_trips_through_auth_layer` 已改为**先往 tmp 库插一行 uid=42 再验**（不再依赖"不查库也放行"那个旧契约）。同日另一并发会话（服务商方言表 `core/llm/provider.py`）自身验证时点 = 2220 passed + 1 skipped、零失败。**前端 vitest 基线 = 234 passed（21 files）**（2026-12-14 复核，19.14s；PR#15 合入 IM 后从 137/10 涨上来，新增 `imStore.test.js` / `ImView.test.js` / `LibraryManageModal.test.js` 等）。**后台套件基线 = `backend-admin/tests` 47 passed**（2026-12-14 复核，38.41s）。历史：2231/84（2026-11-16 晚）、2187/80（2026-11-16 早）、1982/47（2026-11-15）、1968/42（2026-11-10）、1959（2026-11-09）、1946（2026-11-06）、1932（2026-11-04）、1654（2026-10-12）、1590（2026-10-10）、1549（2026-10-09）、1512 + 1 failed（2026-10-07）。
- 提交按**文件族**拆；单文件跨主题按**依赖方向**排序（先被调用方）；测试与其修复同一提交；不混无关改动。
- 与其他 AI 会话共存：提交前 `git status` 看清别人 WIP，**路径限定 add**。
