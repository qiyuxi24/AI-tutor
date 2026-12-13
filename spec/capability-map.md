# Capability Map: `course-library-collaboration`

> **Initiative**: 在现有 `AI-tutor` 底座上构建「课程知识库协作层」（第 20 届软件创新大赛核心新写部分，覆盖 F1–F7）。  
> **Core Thesis**: **共享的是知识，不是你的理解** —— 资料、图谱与题目可发布到广场并被一键 Fork，但掌握度、作答记录与学习路径严格按账号副本隔离。  
> **Status**: Approved (2026-12-13)

---

## Modules

| Module id | Responsibility | Depends on | Spec |
|---|---|---|---|
| `library-core` | `libraries` + `library_members` 表结构；`nodes`/`node_aliases`/`kb.db`/`quiz.db` 补 `library_id` 与存量自动迁移（按学科 + `doc_node_marks` 归库、游离资料进默认库可移动）；统一权限判定收口 `LibraryContext`（`read`/`write`/`study`/`admin`，非所有者禁 `study`）；库 CRUD API 及现有 `knowledge`/`kb`/`quiz` 端点向后兼容的 `library_id` 作用域适配 | — | [SPEC-library-core.md](SPEC-library-core.md) *(implemented & approved)* |
| `plaza-fork` | 公开/取消公开库；广场列表/搜索/按学科筛选与未 Fork 前只读详情预览（图谱/资料/题库）；Fork 深拷贝引擎（全量 11 处跨库引用重映射 + 原件/截图/RAG 向量与 BM25 索引直接克隆零嵌入开销 + `attempts` 不拷、掌握度归零）；3 个种子演示库预置脚本 | `library-core` | [SPEC-plaza-fork.md](SPEC-plaza-fork.md) |
| `cross-lib-rag` | 对话与 RAG 作用域解耦：`GraphStructureSource` / `GraphRagSource` / `KbRagSource` 默认按当前 `library_id` 过滤，同时支持开启「跨库检索」对用户自身多个库（自建 + Fork）联合召回 | `library-core` | [SPEC-cross-lib-rag.md](SPEC-cross-lib-rag.md) |
| `collab-locks-lineage` | 定向邀请协作者（用户名 / 邀请码授予 `viewer`/`editor`、成员改权/移除）；节点与小节 `version` 乐观并发校验 + 节点编辑锁（抢锁/续约/释放/超时与「XX 正在编辑」状态）；贡献归属（`created_by`/`updated_by` 署名、协作者列表）与 Fork 血缘溯源接口 | `library-core` | [SPEC-collab-locks-lineage.md](SPEC-collab-locks-lineage.md) |
| `web-collab-ui` | Web 端（`frontend/` 解冻）全部新增界面与既有视图适配：全局当前库切换器与库管理、广场浏览/预览/一键 Fork、AI 对话跨库检索开关、邀请协作与权限管理、节点编辑锁提示、血缘与贡献者署名 | `library-core`, `plaza-fork`, `cross-lib-rag`, `collab-locks-lineage` | [SPEC-web-collab-ui.md](SPEC-web-collab-ui.md) |
| `android-discover` | Android 端（`Android/` 原生 Compose）第 6 个「发现/广场」Tab（`TabDestination` 新增枚举、`DiscoverScreen` 广场搜索/库详情预览/一键 Fork）及在既有对话/我的页衔接当前库切换 | `library-core`, `plaza-fork` | [SPEC-android-discover.md](SPEC-android-discover.md) |

---

## Dependency Graph (Acyclic DAG)

```text
library-core
 ├──→ plaza-fork ──────────────────────→ android-discover
 ├──→ cross-lib-rag ───────────────┐
 └──→ collab-locks-lineage ────────┼──→ web-collab-ui
```

**Build Order**: `library-core` → (`plaza-fork`, `cross-lib-rag`, `collab-locks-lineage`) → (`web-collab-ui`, `android-discover`)

---

## Verification Rounds (Aligned to 4-Day Delivery Target)

1. **Round 1 — 60s Core Thesis Loop**: `library-core` → `plaza-fork` → `web-collab-ui` (Part 1: 库切换/建库/发布/广场/预览/Fork + 刷题掌握度隔离).  
   *Gate*: 跑通并可录屏「A 建库发布 → B 一键 Fork → B 刷题涨掌握度 → 切回 A 掌握度与节点不变」，全量测试零回归。
2. **Round 2 — Cross-Library Retrieval**: `cross-lib-rag` → `web-collab-ui` (Part 2: 对话跨库检索开关).  
   *Gate*: 默认仅检索当前库；开启跨库检索后，对话可同时召回自建库与 Fork 库中的资料与图谱片段。
3. **Round 3 — Co-Editing Locks & Lineage**: `collab-locks-lineage` → `web-collab-ui` (Part 3: 定向邀请、编辑锁提示、血缘与署名).  
   *Gate*: A 邀请 B 为 `editor` 后，B 加锁编辑节点、A 同时编辑被锁拦截并显示「B 正在编辑」；B 点刷题引导 Fork；血缘与贡献署名完整。
4. **Round 4 — Mobile Discover Tab**: `android-discover`.  
   *Gate*: Android 6 Tab 切换正常，可刷广场、预览详情、一键 Fork 并在对话中切库，Debug APK 构建与 JVM 单测全绿。

---

## Global Out of Scope (Deferred)

- 跨库合并（两个库合并为一张图谱 / 合并两份掌握度）
- 合并上游更新（Pull Request / 冲突解决）
- 实时字符级多人协同（仅用节点/小节编辑锁）
- 非所有者在共写库内直接刷题并记录掌握度（刷题记掌握度必须 Fork）
- 逐字 Diff 历史与版本回滚
- Attach / Join 轻量共享挂载
- 匿名未登录广场访问
- Android 占位页（`ProgressScreen` / `GraphScreen` / `QuizScreen`）的完整重写
- 多语言 i18n、手写画布、语音输入
