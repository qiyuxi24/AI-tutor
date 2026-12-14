# Spec: `web-collab-ui` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map.md](capability-map.md)  
> **Module id**: `web-collab-ui`  
> **Depends on**: [SPEC-library-core.md](SPEC-library-core.md), [SPEC-plaza-fork.md](SPEC-plaza-fork.md), [SPEC-cross-lib-rag.md](SPEC-cross-lib-rag.md), [SPEC-collab-locks-lineage.md](SPEC-collab-locks-lineage.md)

---

## Objective

解冻 Web 桌面端（`frontend/`），按 3 个可独立验收的增量切片交付完整的「课程知识库协作层」桌面交互界面，严格对齐真实组件树（`InputArea.vue`、`DocWorkspace.vue`、`HomeView.vue`、`authStore.js`）与后端 `LibrarySummary` 契约（`my_role`、`question_count`、`pagination`）：

1. **Part 1（Round 1 · 60 秒核心闭环）**：工作区顶部紧凑栏挂载 `LibrarySwitcher` 与库管理弹窗（建库、改名/学科标签/简介、公开/撤回、删库）；左侧 `ActivityBar` 新增「广场」一级视图（搜索、学科筛选、热度/最新排序、未 Fork 前只读预览弹窗、一键 Fork 并切入新库）；他人库展示 `ReadOnlyForkBanner` 并按 `canWrite`/`canStudy` 门控写/学控件；`KbPanel` 支持自有资料「移动到其他知识库」。
2. **Part 2（Round 2 · 跨库检索）**：`InputArea.vue` 对话输入工具栏新增紧凑布尔开关胶囊「跨库检索」（默认关闭 = 仅当前库；开启 = 联合检索用户全部自有库，他人库内自动禁用并提示「他人库对话仅只读问答」）；`sendMessageStream` 透传 `library_id` 与 `cross_library`。
3. **Part 3（Round 3 · 多人共写锁、邀请与血缘）**：`LibraryCollabModal.vue` 一体化承接成员管理（用户名邀请、改权、移除/主动退出）、邀请码（生成/复制/撤销 + 独立输入邀请码加入弹窗）与 **Fork 血缘/贡献者 Tab**；通过 `DocWorkspace.vue` + `NodeDetail.vue` 集成节点编辑锁（进入编辑抢锁、45s 心跳续约、5 分钟无操作停心跳、页面卸载 `keepalive` 释锁、他人持锁「XX 正在编辑」只读横幅、SSE `node_lock_changed` 与本地 `ttl_seconds` 过期定时器同步）与 `expected_version` 乐观并发冲突刷新引导。

---

## Tech Stack

- **Framework**: Vue 3 (`<script setup>`) + Pinia + Vite + Axios (`apiClient`)
- **Icons**: 单一图标出口 `frontend/src/utils/icons.js` + `frontend/src/components/AppIcon.vue`（**禁止在 `.vue` 中手写内联 `<svg>` 图标**）
- **Testing**: Vitest（现有基线 137 passed / 10 files）+ Vite production build + `.dsh_local/audit_icons.js`

---

## Commands

```powershell
# 运行前端单元测试（含新增与现有 137 个回归）
Set-Location frontend; npx vitest run

# 生产构建校验
Set-Location frontend; npm run build

# 图标注册一致性审计（确保零 MISSING）
node .dsh_local/audit_icons.js

# 本地联调开发服务
Set-Location frontend; npm run dev
```

---

## Project Structure

### 新增文件
- `frontend/src/api/libraries.js` — 唯一新增 API 模块：封装 `/api/v1/libraries*`（CRUD、发布/撤回、Fork、成员、邀请码生成/领取/撤销、血缘）、`/api/v1/plaza*`（列表/学科/详情）及节点编辑锁 `GET/POST/DELETE /api/v1/knowledge/node/{id}/lock`（统一复用 `apiClient`）
- `frontend/src/stores/libraryStore.js` — Pinia Store：管理 `libraries`、`activeLibraryId`（按用户持久化 `ai_tutor_active_lib_${userId}`）、`loaded` 标志、派生能力（`isOwner`/`canWrite`/`canStudy`/`activeRole`）、`crossLibrarySearch`、`libraryEpoch` 及**唯一真源 `nodeLocks`**（含本地 `ttl_seconds` 过期定时器）
- `frontend/src/components/LibrarySwitcher.vue` — 全局知识库下拉切换器（自有库 / 协作库分组、新建库、邀请码加入、管理/发布/协作与血缘快捷按钮）
- `frontend/src/components/LibraryManageModal.vue` — 新建/编辑库（名称、学科标签、简介）、发布到广场/撤回私有、删除库确认弹窗
- `frontend/src/views/PlazaView.vue` — 知识库广场一级页面（搜索、学科筛选 Chip、热度/最新排序、卡片网格、分页、空态/重试态）
- `frontend/src/components/PlazaDetailModal.vue` — 广场库只读预览弹窗（图谱节点列表、资料目录树 `kb_tree`、样例题目 `sample_quizzes`、血缘信息、醒目「一键 Fork 到我的库」/「已 Fork · 去打开」按钮）
- `frontend/src/components/LibraryCollabModal.vue` — 协作与血缘弹窗（两 Tab：①「成员与邀请」用户名邀请、改权、移除/退库、生成/复制/撤销邀请码；②「血缘与贡献」向上祖先链含降级快照、向下公开派生、贡献者统计表）+ 独立「输入邀请码加入」小弹窗
- `frontend/src/components/ReadOnlyForkBanner.vue` — 他人知识库统一顶部提示条（「正在浏览/协作『XXX』，刷题与掌握度记录需 Fork 到自己名下」+ 一键 Fork 按钮）
- `frontend/src/stores/libraryStore.test.js` — `my_role` 派生权限、fail-closed 未加载态、切库/切账号清态单测
- `frontend/src/api/libraries.header.test.js` — `apiClient` 拦截器 `X-Library-Id` 注入/豁免/显式覆盖单测
- `frontend/src/views/PlazaView.test.js` — 广场搜索/学科筛选/只读预览（真实字段 `question`/`question_count`）/一键 Fork 切库单测
- `frontend/src/components/NodeDetail.lock.test.js` — `DocWorkspace` + `NodeDetail` 抢锁、他人持锁只读、`lock_token` 释锁、`expected_version` 409 保草稿刷新单测

### 修改文件
- `frontend/src/utils/icons.js` — 仅按 lucide 24×24 线性规范补充所需语义图标：`compass`、`gitFork`、`globe`、`lock`、`users`、`gitBranch`、`folderInput`
- `frontend/src/api/index.js` —
  1. `apiClient` 请求拦截器对路径以 `/api/v1/knowledge`、`/api/v1/kb`、`/api/v1/quiz`、`/api/v1/rag` 开头的请求自动注入 `X-Library-Id`（从无循环依赖的 `getActiveLibraryId()` 读取；若 `config.headers['X-Library-Id']`、`config.params?.library_id` 或 `config.skipLibraryHeader === true` 已指定则不覆盖）；
  2. `sendMessageStream(messages, callbacks = {}, currentNode = '', sel = null, convId = '', options = {})` 末尾追加第 6 个可选参数 `options`（`{ libraryId, crossLibrary }`），保持全部既有调用方零改动。
- `frontend/src/api/kb.js` — 新增 `moveKbNodeToLibrary(nodeId, targetLibraryId)`（调 `POST /api/v1/kb/node/${nodeId}/move-library`）；`saveNodeSection(nodeId, sectionId, content, expectedVersion)` 支持透传可选 `expected_version`
- `frontend/src/stores/authStore.js` — `logout()` / `login()` / `register()` 同步调用 `libraryStore.reset()` 清理内存状态与 `activeLibraryId`
- `frontend/src/stores/chatStore.js` —
  1. **`init()` 严格先 `await libraryStore.init()` 校验并确立 `activeLibraryId`，再启动 `subjectGroup`（`fetchSubjects` → `fetchGraph`）与 `buildStatusGroup`**，彻底消除首屏请求竞态；
  2. `updateNodeContent(nodeId, content, expectedVersion)` 支持透传可选 `expected_version`；
  3. SSE `/knowledge/events` 监听：① `node_lock_changed` → 转发 `libraryStore.applyLockEvent(data)`；② `handleGraphUpdated` 对 `action === 'library_forked' || action === 'library_invited'` **豁免 `sseSuppressTimer`** 并调用 `libraryStore.fetchLibraries()`，且忽略非当前活跃库的 `graph_updated` 噪音；
  4. `sendMessage` 透传 `{ libraryId: libraryStore.activeLibraryId, crossLibrary: libraryStore.effectiveCrossLibrary }`；切库时清空 `kb_node_ids`/`context_node_ids`、刷新图谱并递增 `libraryStore.libraryEpoch`。
- `frontend/src/components/ActivityBar.vue` — 新增「广场」一级导航项（`id: 'plaza'`, `icon: 'compass'`）
- `frontend/src/views/HomeView.vue` —
  1. 在 `.workspace-column` 顶部挂载紧凑 40px 工作区栏（含 `LibrarySwitcher` 与条件展示的 `ReadOnlyForkBanner`），保持 `.content-region` `flex: 1; min-height: 0` 不破坏视图切页动画；
  2. 挂载 `PlazaView`（`:key="viewEpoch"`）；为 `KbView` / `QuizView` / `LectureImportView` 组合绑定 `:key="\`${viewEpoch}-${libraryStore.libraryEpoch}\`"`；
  3. 当 `!libraryStore.canStudy` 时隐藏图谱左栏「学习路径」tab（避免 `GET /knowledge/path-board` 403）。
- `frontend/src/components/InputArea.vue` — 对话输入工具栏（实际 composer 落点，非 `ChatArea.vue`）新增紧凑「跨库检索」布尔开关胶囊（`!libraryStore.isOwner` 时禁用并展示「他人库只读问答」提示）
- `frontend/src/components/DocWorkspace.vue` — 新增可选 `beforeEdit: () => Promise<boolean>` 异步钩子、`@edit-end` 事件、`readonlyReason: string` 禁用态提示、以及暴露 `forceExitEdit({ preserveDraft })` 与冲突横幅槽位，使 `NodeDetail.vue` 与 `KbView.vue` 能无缝托管编辑锁与 `409` 保草稿恢复
- `frontend/src/components/NodeDetail.vue` —
  1. 顶部/底部展示 `version` 与 `created_by_name` / `updated_by_name` 署名；
  2. 通过 `DocWorkspace` 的 `beforeEdit` / `@edit-end` 托管编辑锁（阅读不抢锁；进入编辑 `POST /lock` 保存 `lock_token` + `45s` 心跳续约 + 5 分钟无输入自动停心跳；退出编辑/卸载立即 `DELETE /lock?lock_token=...`；`pagehide`/`beforeunload` 用 `fetch(..., { method: 'DELETE', keepalive: true })` 尽力释锁；切换小节原地续约更新 `section_id` 不断锁）；
  3. 他人持锁时给 `DocWorkspace` 传 `readonlyReason="XXX 正在编辑此节点"`（`isOwner` 旁置「强制解锁」按钮）；
  4. 保存（老单 MD 经 `chatStore.updateNodeContent`、小节经 `api/kb.js::saveNodeSection`）透传 `expected_version`，遇 `409 [E-LIB-009]` 保留当前草稿并展示「已被他人更新，点击刷新最新内容」操作条；
  5. `!canStudy` 时隐藏「去学习」与 `.section-learn-bar`（已懂/不懂/已读完）并替换为「Fork 后开始学习」入口；`!canWrite` 时隐藏小节「针对本节出题」与编辑按钮。
- `frontend/src/components/KbPanel.vue` & `frontend/src/views/KbView.vue` — `KbPanel` 文件/目录菜单对 `isOwner && ownedLibraries.length >= 2` 增加「移动到其他知识库」；`!canWrite` 隐藏上传/建文件夹/删除；`KbView.vue` 门控 `editable: libraryStore.canWrite && !!data?.editable`。
- `frontend/src/components/ForceGraph.vue` & `frontend/src/components/GraphSubjectBar.vue` — `!canWrite` 时禁用新建/编辑/删除节点边与学科改名/删除操作。
- `frontend/src/views/QuizView.vue` — `!canStudy` 时展示 `ReadOnlyForkBanner` 并禁用判分提交；捕获 `[E-LIB-004]` 自动弹出 Fork 引导而非裸报错。

---

## Interface & State Contract

### 1. `libraryStore`（`frontend/src/stores/libraryStore.js`）

```js
state = {
  libraries: [],              // GET /api/v1/libraries -> resp.data.items（元素含 my_role, question_count）
  activeLibraryId: '',        // 持久化 key = `ai_tutor_active_lib_${userId}`
  loaded: false,
  loading: false,
  crossLibrarySearch: false,  // 默认 false = 仅当前库
  libraryEpoch: 0,            // 每次切库递增，驱动子视图重挂
  nodeLocks: {},              // 唯一真源：{ [nodeId]: { locked, holder_id, holder_name, section_id, expires_at, ttl_seconds } }
}

getters = {
  activeLibrary,              // libraries.find(l => l.id === activeLibraryId) || null
  // fail-closed：未加载完成前绝不默认给 'owner' 写权限
  activeRole,                 // activeLibrary?.my_role || (loaded ? 'owner' : 'viewer')
  isOwner,                    // activeRole === 'owner'
  canWrite,                   // activeRole === 'owner' || activeRole === 'editor'
  canStudy,                   // activeRole === 'owner'（严格对齐后端 E-LIB-004）
  effectiveCrossLibrary,      // isOwner && crossLibrarySearch
  ownedLibraries,             // libraries.filter(l => l.my_role === 'owner')
  sharedLibraries,            // libraries.filter(l => l.my_role !== 'owner')
}
```

- 方法命名统一：`init()`、`fetchLibraries()`、`switchLibrary(id)`、`applyLockEvent(payload)`、`reset()`。

### 2. 切库联动时序

1. 若当前存在未保存编辑态（如 `NodeDetail` 编辑中），先提示确认放弃或先保存；
2. `libraryStore.switchLibrary(targetId)` 更新 `activeLibraryId`、`localStorage` 与模块级 `setActiveLibraryId(targetId)`；
3. 若新库 `!isOwner`，自动将 `crossLibrarySearch = false`；
4. 清空 `chatStore` 当前对话的 `kb_node_ids` / `context_node_ids` 选区；
5. 递增 `libraryEpoch`，并触发 `chatStore.fetchSubjects()` → `chatStore.fetchGraph()` 拉取新库图谱（由后端 `/knowledge/stats` 放宽为 `read` 脱敏保障协作库同样有学科列表与图谱渲染）。

---

## Business Rules & Invariants

1. **单图标出口硬约束**：所有新增组件禁止手写内联 `<svg>` 图标，必须注册进 `frontend/src/utils/icons.js` 后用 `<AppIcon name="..." />`；验收必跑 `node .dsh_local/audit_icons.js` 确认 `MISSING: 0`。
2. **开发态热重载与切库重挂不变量**：`PlazaView` 绑定 `:key="viewEpoch"`；`KbView`/`QuizView`/`LectureImportView` 组合绑定 `viewEpoch` + `libraryEpoch`。
3. **锁状态不粘死不变量**：`libraryStore.applyLockEvent` 收到 `locked: true` 时根据服务端下发的 `ttl_seconds` 调度本地 `setTimeout` 到期自动清除（不依赖客户端本地墙钟防时钟偏移）。
4. **切账号彻底清态**：`authStore.logout()`/`login()`/`register()` 立即执行 `libraryStore.reset()` + `setActiveLibraryId('')`。

---

## Error Handling & Edge Cases

| 场景 | 预期行为 |
|---|---|
| `localStorage` 中缓存的 `activeLibraryId` 已被删或被移出协作 | `libraryStore.init()` 校验列表不含该 ID → 回退至 `default_library_id`（或列表首项） |
| 广场网络异常或空结果 | 区分「加载失败 + 重试按钮」与「暂无匹配公开知识库」空态 |
| 点击 Fork 防双击 | 按钮置 `forking = true` 禁用并带 `Idempotency-Key`；已 Fork 显示「已 Fork · 去打开」+ 次级「再 Fork 一份」 |
| 节点编辑锁 `409 [E-LIB-008]` | `DocWorkspace` 保持只读，展示「`{holder_name}` 正在编辑此节点」 |
| 保存乐观版本冲突 `409 [E-LIB-009]` | 保留用户输入草稿不丢字，顶部显示「节点已被他人更新，点击刷新最新内容」按钮 |
| 仅剩 1 个自有库点击删除 | 禁用删除按钮并提示「至少保留一个知识库」 |

---

## Testing Strategy

1. **`libraryStore.test.js`**：测试 `my_role` 派生权限、未加载 fail-closed、`switchLibrary` 自动关跨库与递增 `libraryEpoch`、`applyLockEvent` 本地 TTL 自动过期、`reset()` 清态。
2. **`libraries.header.test.js`**：测试 `apiClient` 拦截器对 `/api/v1/knowledge|kb|quiz|rag` 自动注入 `X-Library-Id`，对 `/api/v1/plaza|auth|libraries` 不注入，显式传参优先不覆盖。
3. **`PlazaView.test.js`**：测试搜索/学科筛选/排序、预览弹窗渲染 `question`/`question_count`/`from_node`、一键 Fork 与自动切库。
4. **`NodeDetail.lock.test.js`**：测试纯阅读不抢锁、进入编辑 via `DocWorkspace.beforeEdit` 抢锁、`409 [E-LIB-008]` 展示持锁人、退出携带 `lock_token` 释锁、保存带 `expected_version` 遇 `409 [E-LIB-009]` 保留草稿。
5. **全量验证**：`npx vitest run`、`npm run build`、`node .dsh_local/audit_icons.js` 全绿。

---

## Success Criteria

- [ ] Part 1（Round 1）：完整跑通 60 秒核心主张闭环（建库/发布/广场预览/Fork/刷题掌握度隔离），协作者进共享库图谱不再空白
- [ ] Part 2（Round 2）：`InputArea.vue` 跨库开关正常工作，默认单库、开启跨自有库联合召回
- [ ] Part 3（Round 3）：`LibraryCollabModal`（邀请/成员/邀请码/血缘与贡献）、`DocWorkspace`+`NodeDetail` 抢锁/心跳/释锁/`expected_version` 冲突提示全部闭环
- [ ] `audit_icons.js` 零 MISSING，`npx vitest run` 与 `npm run build` 全绿

---

## Out of Scope

- 移动端响应式重排 Web 桌面布局（由 `android-discover` 原生承接）
- 跨库多选子集 Popover（V1 聚焦布尔开关）
- 实时光标协同编辑器与逐字 Diff 对比界面
- 匿名未登录访问广场
