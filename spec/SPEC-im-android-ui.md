# Spec: `im-android-ui` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map-im.md](capability-map-im.md)  
> **Module id**: `im-android-ui`  
> **Depends on**: `im-core`, `im-messages-realtime`, `android-discover`

---

## Objective

在 Android 原生 Compose 端（`Android/`）新增第 7 个独立底栏 Tab「消息」，交付与 Web 端实时互通的完整移动端 IM 体验，**零新增外部 Gradle 依赖**（保持 `--offline` 构建与单测秒过）：
1. `TabDestination` 新增第 7 项 `Messages("im", "消息", Icons.Outlined.Forum)`（紧跟 `Discover`），`AppBottomBar` 保持 `MaterialTheme.typography.labelSmall`（9.5sp）并微调图标至 `20.dp`、内边距 `1.dp` 保证 360dp~411dp 单行零截断，叠加未读角标；
2. 将 `PlazaDetailSheet` 从 `DiscoverScreen` 提升至 `AppRoot.kt`（`AppScaffold` 层），使「发现」与「消息」卡片点击都能原生弹出详情预览与一键 Fork；
3. `ImRealtimeClient` 通过 OkHttp **`Authorization: Bearer` 头**订阅统一 `GET /api/v1/knowledge/events`（绝不走 `?token=`），持有活跃 `Call` 在登出/401 时同步 `call.cancel()`，遇 HTTP 401/403 立即停止重试并触发 `AppContainer` 统一 `onUnauthorized`；
4. 完整支持三类会话（含 `MeScreen`「进入协作群聊」入口）、好友申请/列表/删好友、陌生人双隐私开关、5 类消息（流式图片/小文件上传与安全下载、2-pass `BitmapFactory` 2048px/25MP 防 OOM 预览、分享卡片、引用回复、长按撤回、`@成员` 选择条）与已归档只读态。

---

## Tech Stack & Verification Commands

- **Stack**: Kotlin / Jetpack Compose / Material 3 / OkHttp 4 / Gson / Coroutines + `StateFlow`（零新增 Gradle 依赖；**不修改 `build.gradle.kts` / `libs.versions.toml` / `network_security_config.xml` / `ProgressScreen.kt` / `GraphScreen.kt` / `QuizScreen.kt`**）
- **Theme Tokens**（严禁硬编码 `Color(0x...)`）：背景用 `AppTheme.colors.page` / `card` / `soft` / `fill` / `inputBg`，错误/危险态用 `MaterialTheme.colorScheme.error`，主色/文字/成功态用 `purple` / `purpleDeep` / `textPrimary` / `textSecondary` / `textHint` / `success` / `line`。
- **Commands**:
  ```powershell
  Set-Location E:\aitutor\AI-tutor\Android
  .\gradlew.bat :app:testDebugUnitTest --offline --console=plain
  .\gradlew.bat :app:assembleDebug --offline --console=plain
  ```

---

## Project Structure

- **新增**：
  - `Android/app/src/main/java/com/example/myapplication/data/remote/dto/ImDtos.kt` — 全量空安全 DTO（`ImSettingsDto`, `ImUserSearchItemDto`, `ImFriendDto`, `ImFriendRequestDto`, `ImConversationDto`, `ImMemberDto`, `ImMessageDto`, `ImReplyPreviewDto`, `ImAttachmentDto`, `ImRealtimeEventDto`, `ImBlockedUserDto` 等）
  - `Android/app/src/main/java/com/example/myapplication/data/remote/ImApi.kt` — 全部 `/api/v1/im/*` REST 接口 + 流式 `uploadAttachment(convId, filename, mimeType, sizeBytes, inputStreamProvider)` + `fetchImageBytes(attachmentId)`（≤10MB）+ 流式 `downloadFileToOutput(attachmentId, outputStream)` + 查库节点 `fetchLibraryNodes(libraryId)`（走 `GET /api/v1/knowledge/graph?library_id=<id>`，不需改 `ApiClient.get` 签名）
  - `Android/app/src/main/java/com/example/myapplication/data/im/ImRealtimeClient.kt` — OkHttp Bearer SSE 连接 `/api/v1/knowledge/events`（独立派生 client：`readTimeout(45, SECONDS)` + `maxRequestsPerHost = 16`），解析 `data: {"type": ...}` 帧并过滤 `im_*` 事件、忽略 `: keepalive`、断线指数退避 2s→30s、HTTP 401/403 终止并调 `onUnauthorized`、持有 `activeCall` 在 `stop()` 时同步 `cancel()`
  - `Android/app/src/main/java/com/example/myapplication/data/im/ImRepository.kt` — 账号隔离状态中心：`currentUserId`（从 `/im/conversations` & `/im/settings` 同步）、`sessionGeneration` 原子代际计数器（防切号在途响应串台）、会话/消息/好友/申请/隐私状态、`recalledIds` 墓碑集、`totalBadgeCount`、16MB `LruCache<String, ByteArray>`（供 2-pass `BitmapFactory` `inSampleSize` 降采样）、`start(userName)` / `syncOnReconnect()`（会话 + 活跃房间尾部 30 条 + `recalled_ids` 合并）/ `clear()`（同步停 SSE、自增代际、`evictAll()`）
  - `Android/app/src/main/java/com/example/myapplication/ui/feature/im/ImUiState.kt`
  - `Android/app/src/main/java/com/example/myapplication/ui/feature/im/ImViewModel.kt`
  - `Android/app/src/main/java/com/example/myapplication/ui/feature/im/ImScreen.kt` — 顶部「消息 / 通讯录」切换、会话筛选与未读/`[有人@我]`/归档态、搜索用户/好友申请/好友列表与内联隐私双开关、发起私聊/建群 BottomSheet（遇 `E-IM-003/004` 展示 `blocked_users` 一键加好友）
  - `Android/app/src/main/java/com/example/myapplication/ui/feature/im/ImChatRoomScreen.kt` — 聊天室详情（进入自动 `POST /read`、位于底部收到新消息自动 `POST /read`、上翻显示「有新消息 ↓」；5 类消息气泡；图片 2-pass `BitmapFactory` 缩略图与点击大图预览；小文件下载保存到 `MediaStore.Downloads`（API 29+）或应用专属 `Downloads` 目录并提示文件名与路径，零 `FileUriExposedException`；卡片点击处理；长按弹「引用回复 / 撤回」；底部输入区含 `+` 选图片/文件/分享卡片与 `@` 群成员选择条；群信息与成员管理 Sheet；已归档只读横条）
  - 单测：`ImApiTest.kt`、`ImViewModelTest.kt`
- **修改**：
  - `Android/app/src/main/java/com/example/myapplication/data/remote/ApiClient.kt` — 新增流式 `postMultipartStream(...)`、`getBytes(...)`、`downloadToStream(...)`；确认 `/api/v1/im` 不在 `LIBRARY_SCOPED_PREFIXES`；调高 `Dispatcher.maxRequestsPerHost` 至 16 防多图+双 SSE 饿死
  - `Android/app/src/main/java/com/example/myapplication/data/AppContainer.kt` — 注册 `imApi` / `imRealtimeClient` / `imRepository`；将 `imRepository.clear()` 统一接入 `apiClient`、`chatApi` 与 `imRealtimeClient` 的共享 `onUnauthorized` 回调
  - `Android/app/src/main/java/com/example/myapplication/ui/shell/TabDestination.kt` — 新增 `Messages("im", "消息", Icons.Outlined.Forum)`（位列 `Discover` 之后，共 7 项）
  - `Android/app/src/main/java/com/example/myapplication/ui/shell/AppBottomBar.kt` — 紧凑 7 Tab 布局（保留 `MaterialTheme.typography.labelSmall`，图标 `20.dp`，`horizontal = 1.dp`）+ `imBadgeCount: Int = 0` 红点角标
  - `Android/app/src/main/java/com/example/myapplication/ui/shell/AppRoot.kt` — 提升 `PlazaDetailSheet` 到 `AppScaffold` 层（`DiscoverScreen` 去掉内嵌 Sheet，共用顶层 Sheet）；挂 `ImViewModel`（key `"im:$userName"`）、进聊天室隐藏底栏、登录后 `imRepository.start(userName)`、前后台恢复触发 `syncOnReconnect()`、登出 `imRepository.clear()`、卡片点击路由（自有/成员库切库进对话，公开库唤起顶层 `PlazaDetailSheet`，私有不可访问库提示「该知识库当前为私密」）
  - `Android/app/src/main/java/com/example/myapplication/ui/feature/discover/DiscoverScreen.kt` — 移除内嵌 `PlazaDetailSheet` 调用（已提升至 `AppRoot.kt`）
  - `Android/app/src/main/java/com/example/myapplication/ui/feature/me/MeScreen.kt` — 在我的知识库卡片上提供「协作群聊」快捷入口（调用 `imViewModel.openLibraryGroup(lib.id)` 并切到 `TabDestination.Messages` 聊天室）
  - `Android/app/src/test/java/com/example/myapplication/ui/shell/TabDestinationTest.kt` — 更新 7 Tab 枚举与角标格式化单测

---

## Testing Strategy & Success Criteria

- `TabDestinationTest.kt`：7 Tab 顺序、`Messages` 路由解析、角标格式化（0 / 1..99 / 99+）。
- `ImApiTest.kt`：全量 DTO 解析（含空字段、`reply_to` 撤回、`library_card`/`node_card`、`blocked_users`）、不注入 `X-Library-Id`、Bearer 头校验、`ImRealtimeClient` SSE 帧解析与 401 停止重试。
- `ImViewModelTest.kt`：筛选/未读与 `totalBadgeCount`、隐私拦截 `E-IM-003`/`E-IM-004` 转加好友、好友申请状态更新、文本/引用/`@成员` 与 `client_msg_id` 去重、实时 `im_message_created`/`im_message_recalled` 与 `recalledIds` 墓碑、`clear()` 代际隔离。
- `:app:testDebugUnitTest --offline` + `:app:assembleDebug --offline` 全绿，零 `Color(0x...)` 字面量。
