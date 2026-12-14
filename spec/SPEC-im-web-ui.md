# Spec: `im-web-ui` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map-im.md](capability-map-im.md)  
> **Module id**: `im-web-ui`  
> **Depends on**: `im-core`, `im-messages-realtime`, `web-collab-ui`

---

## Objective

在 Web 桌面端（`frontend/`）交付「消息（即时通讯）」一级工作区，严格对齐现有代码库约束：
1. 左侧 `ActivityBar` 新增「消息」Tab（使用独立双气泡图标 `messagesSquare`，绝不复用 `chat` 图标别名），带总未读红点角标（`totalUnreadMessages + pendingFriendRequests`，`>99` 显示 `99+`）；
2. 完整实现会话侧栏、好友通讯录/申请（**内联两个陌生人隐私开关，不单建冗余弹窗**）、新建私聊/自建群弹窗、群成员管理弹窗、分享卡片选择弹窗与聊天主区；
3. 聊天主区支持 5 类消息（`text` 纯文本 `{{}}` 防 XSS、`image` 鉴权 60-LRU `blob` 缩略图与灯箱、`file` 鉴权 `<a download>` 安全下载、`library_card` / `node_card` 卡片直达）、引用回复、120s/群主撤回、群内 `@成员` 浮层选择器、以及已归档（`archived=1`）只读横条；
4. 复用 `chatStore` 既有 `/api/v1/knowledge/events` SSE 与回前台补偿监听（`hasConnectedOnce` 防首连双拉；无 token 时零请求、零定时器，完全兼容 `chatStore.lifecycle.test.js`）。

---

## Tech Stack & Verification Commands

- **Stack**: Vue 3 (`<script setup>`) / Pinia / Vite 8 / Vitest 5（`createApp` + `jsdom`，项目无 `@vue/test-utils`）/ `<AppIcon>` / 原生 `<dialog closedby="any">` (`useModalDialog.js`)
- **Commands**（Windows 下使用大写盘符 `E:\aitutor\AI-tutor\frontend`）：
  ```powershell
  Set-Location E:\aitutor\AI-tutor\frontend
  npx.cmd vitest run
  npm.cmd run build
  ```
- **Icon & SVG 审计**：扫描 `frontend/src/**/*.vue`，断言 `<AppIcon name="...">` 全部在 `src/utils/icons.js` 定义（`MISSING = 0`），且除 `AppIcon.vue` / 图谱画布组件外 `INLINE_SVG = 0`。

---

## Project Structure

- **新增**：
  - `frontend/src/api/im.js` — 全部 `/api/v1/im/*` REST 接口 + `uploadImAttachment`（带 `kind='auto'`）+ `fetchImAttachmentBlob`（`responseType: 'blob'`，错误响应经 `await err.response.data.text()` 解析后端 `detail`）
  - `frontend/src/stores/imStore.js` — 会话/消息/好友/申请/隐私设置状态、`currentUserId`、`totalBadgeCount`、60-LRU `objectURL` 缓存与释放、`recalledIds` 墓碑集、`applyEvent(ev)`（未知会话防抖补拉、`read_synced` 精确同步游标、`member_removed` 区分被踢或他人退群）、`syncOnReconnect()`（拉会话+尾部 30 条+合并 `recalled_ids`）、`reset()`；延迟解析 `useAuthStore()` 防循环引用
  - `frontend/src/views/ImView.vue` — 消息主视图（左栏 `ImSidebar` / 右区 `ImChatPane` 或 `ImContactsPane`）
  - `frontend/src/components/im/ImSidebar.vue` — 消息/通讯录 Tab、会话类型筛选（全部/协作群/群聊/私聊）、未读与 `[有人@我]` 徽章、已归档标签、新建私聊/建群按钮
  - `frontend/src/components/im/ImChatPane.vue` — 聊天流（`before_seq` 翻页、5 类消息渲染、引用回复气泡、已撤回灰字条、悬浮操作「引用/撤回」、归档只读横条）、底部输入区（`Enter` 发送 / `Shift+Enter` 换行、引用条、图片/文件/分享卡片按钮、`@` 成员浮层选择器）+ 原生 `<dialog>` 图片灯箱
  - `frontend/src/components/im/ImContactsPane.vue` — 用户搜索（发私聊/加好友）、待处理好友申请（同意/拒绝）、好友列表（私聊/删好友）+**内联隐私设置卡片**（`允许陌生人直接私聊` / `允许陌生人拉我进群` 两个即时保存开关）
  - `frontend/src/components/im/ImCreateModal.vue` — 发起私聊 / 创建自建群弹窗（原生 `<dialog closedby="any">`，遇 `403 [E-IM-003/004]` 展示 `blocked_users` 并提供一键「发送好友申请」）
  - `frontend/src/components/im/ImGroupManageModal.vue` — 群信息与成员管理弹窗（改群名/拉人/踢人/退群/解散；`library_group` 展示绑定的知识库名称与协作管理提示）
  - `frontend/src/components/im/ImShareCardModal.vue` — 选择分享知识库或知识点（自有/公开库均可选，私有库仅在对应 `library_group` 内允许选择并标注提示）
  - 单测：`frontend/src/stores/imStore.test.js`、`frontend/src/views/ImView.test.js`
- **修改**：
  - `frontend/src/utils/icons.js` — 复用既有 `paperclip` / `download` / `rotateCcw`，新增去重图标：`messagesSquare`（双气泡，不与 `chat` 重复）、`image`、`reply`、`atSign`、`shield`、`userPlus`、`userCheck`、`send`、`users`
  - `frontend/src/components/ActivityBar.vue` — 新增 `{ id: 'im', title: '消息', icon: 'messagesSquare' }` 与未读角标
  - `frontend/src/stores/chatStore.js` — SSE 转发 `im_message_created` / `im_message_recalled` / `im_conversation_updated` / `im_friend_event` 到 `imStore.applyEvent(ev)`；`init()` 仅在有 token 时调 `imStore.init()`；`sseSource.onopen`（仅 `hasConnectedOnce` 后）与 `_appearDispatch` 触发 `imStore.syncOnReconnect()`
  - `frontend/src/stores/authStore.js` — `logout()` / `login()` / `register()` 调用 `imStore.reset()`
  - `frontend/src/views/HomeView.vue` — 挂载 `<ImView v-if="viewMode === 'im'" ... />`；复用顶层 `<PlazaDetailModal>` 响应卡片预览；`node_card` 跳转严格按 `await libraryStore.switchLibrary(card.library_id)` → `viewMode = 'graph'` → 等挂 → `await store.setSubject(card.subject)` → `focusNode` + `handleNodeDblClick`；私有且不在 `libraryStore.libraries` 的卡片先判 `card.visibility !== 'public'` 直接给友好提示；接收 `LibraryCollabModal` 的 `open-im-group` 事件关闭弹窗并切到 `im`
  - `frontend/src/components/LibraryCollabModal.vue` — 成员 Tab 增加「进入协作群聊」按钮，emit `open-im-group(libraryId)`

---

## Security & UX Boundaries

- **Always**: 全部用户文本用 Vue 模板 `{{ ... }}` 渲染（严禁 `v-html`）；文件下载统一构造 `application/octet-stream` Blob + `<a download>`（严禁 `window.open(objectUrl)`）；`objectURL` 缓存上限 60 条 LRU 淘汰即 `revokeObjectURL`；`/api/v1/im/*` 不注入 `X-Library-Id`；`imStore.init()` 无 token 时直接 return 且零定时器。
- **Never**: 不手写内联 `<svg>`；不新开第二条浏览器 `EventSource`；不破坏 `chatStore.lifecycle.test.js`（53 例）与未登录登录墙。

---

## Testing Strategy & Success Criteria

- `imStore.test.js`：无 token 零请求零定时器、4 类 SSE 事件更新、未知会话补拉、`read_synced` 精确同步、`recalledIds` 墓碑与 60-LRU `revokeObjectURL`、`syncOnReconnect` 尾部与撤回合并、`reset()` 清态。
- `ImView.test.js`（原生 `createApp` + `jsdom`）：会话切换清未读、文本/引用/撤回、群聊 `@` 选人带 `mention_user_ids`、内联隐私开关、陌生人 `403 [E-IM-003]` 附 `blocked_users` 一键加好友、分享卡片渲染与点击事件。
- 全量 `npx vitest run`、`npm run build`、图标与内联 SVG 审计全绿。
