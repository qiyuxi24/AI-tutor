# Spec: `android-discover` — V1.1 (EGM Reviewed)

> **Capability Map**: [spec/capability-map.md](capability-map.md)  
> **Module id**: `android-discover`  
> **Depends on**: [SPEC-library-core.md](SPEC-library-core.md), [SPEC-plaza-fork.md](SPEC-plaza-fork.md)

---

## Objective

在原生 Kotlin + Jetpack Compose Android 客户端（`Android/`）中新增第 6 个底栏 Tab **「发现（`Discover`）」**，并在既有的「我的（`MeScreen`）」与「对话（`ChatScreen`）」页面衔接当前知识库切换，使手机端具备「逛广场 → 看详情预览 → 一键 Fork → 切库与 AI 对话学习」完整移动端闭环：

1. **第 6 个「发现」Tab**：遵循 `TabDestination.kt` 单一事实源扩展 6 Tab 导航，并改造 `AppBottomBar.kt` 使用 `Modifier.weight(1f)` 在 360dp 窄屏下 6 项等分、零换行、零裁剪。
2. **广场浏览、预览与一键 Fork**：原生 Compose 实现搜索、学科筛选 Chip、热度/最新排序、下拉刷新与分页加载（对齐后端 `page`/`page_size`/`pagination`）；点击卡片弹出单一可滚动 `LazyColumn` 的 `PlazaDetailSheet`（避免 M3 BottomSheet 内嵌套横向 Tab Pager 触发手势冲突），分段预览图谱节点、资料目录树与样例题目，底部固定醒目「一键 Fork 到我的知识库」按钮，Fork 成功后立即显示「已 Fork · 切入并去对话」。
3. **统一 `ApiClient` 出口透传 `X-Library-Id`**：通过在 `ApiClient` 注入 `activeLibraryIdProvider: () -> String?`（镜像 `sessionStore` 单一出口模式），一次覆盖 `GET /api/v1/kb/tree` **与 `POST /api/v1/kb/context`** 以及 `/api/v1/knowledge*` 请求，`ChatApi` 透传 `library_id`；在 `MeScreen`（改为可滚动 `LazyColumn`）提供「我的知识库」列表与切换，在 `ChatTopBar` 展示当前激活知识库名称。
4. **严格守住工具链、DAG 与范围边界**：只用 `OkHttp 4.12.0 + Gson 2.11.0` + 手写 `AppContainer`（不引 Retrofit/Hilt），不动 AGP 9 DSL / `compileSdk = android-36.1` / `main` 网络安全配置，不重写 3 个占位页（`ProgressScreen`/`GraphScreen`/`QuizScreen`），**V1 移动端不耦合 `cross-lib-rag` 跨库开关**，保持与 `capability-map.md` DAG 100% 一致。

---

## Tech Stack

- **Language & UI**: Kotlin 2.2.10 + Jetpack Compose (`composeBom 2026.02.01`) + Material Icons Extended
- **Build Toolchain**: AGP 9.2.1 / Gradle Wrapper 9.4.1 / JDK 21 / `minSdk 24` / `targetSdk 36` / `compileSdk = android-36.1`（见 `Android/gradle/libs.versions.toml`）
- **Network & DI**: OkHttp 4.12.0 + Gson 2.11.0 + 手写 `AppContainer`
- **Theme**: `AppTheme.colors`（固定品牌色板，禁止字面量色值与 `dynamicColor`）
- **Testing**: JUnit 4 + Kotlin Coroutines Test（`:app:testDebugUnitTest`）+ Debug APK 编译验证（`:app:assembleDebug`）

---

## Commands

```powershell
# 运行 Android JVM 单元测试（Windows 沙箱下需完全权限或设置工作区内 GRADLE_USER_HOME，见 AGENTS.md §5.1）
Set-Location Android; .\gradlew.bat :app:testDebugUnitTest

# 构建 Debug APK 验证（产物落 Android/app/build/outputs/apk/debug/app-debug.apk）
Set-Location Android; .\gradlew.bat :app:assembleDebug

# 真机/模拟器联调后端（局域网模式）
.\start.ps1 -Local -Lan
```

---

## Project Structure

> 包根路径：`Android/app/src/main/java/com/example/myapplication/`  
> 单测路径：`Android/app/src/test/java/com/example/myapplication/`

### 新增文件
- `data/remote/dto/LibraryDtos.kt` — 严格对齐后端真实 JSON 与 Gson 可空列表规范（`*OrEmpty()`）：
  - `LibrarySummaryDto`（`@SerializedName("my_role") val myRole: String?`, `@SerializedName("question_count") val questionCount: Int = 0`, `@SerializedName("is_default") val isDefault: Boolean = false`, `@SerializedName("forked_from_name")`, `@SerializedName("already_forked_library_id")` 等）
  - `PaginationDto`（`page`, `page_size`, `total_items`, `total_pages`）
  - `LibraryListResponseDto`（`items: List<LibrarySummaryDto>?`, `default_library_id: String?`, `pagination: PaginationDto?`）
  - `PlazaListResponseDto`（`items: List<LibrarySummaryDto>?`, `pagination: PaginationDto?`）
  - `PlazaSubjectDto` & `PlazaSubjectsResponseDto`
  - `PlazaPreviewNodeDto`、`PlazaPreviewEdgeDto`（`from_node`, `to_node`）、`PlazaPreviewGraphDto`、`PlazaPreviewQuizDto`（`id: Long`, `type: String?`, `question: String?`, `difficulty: String?`, `knowledge_point: String?`）、`PlazaDetailResponseDto`（复用既有 `KbTreeNodeDto` 作为 `kb_tree: List<KbTreeNodeDto>?`）
  - `ForkLibraryRequestDto`、`ForkStatsDto`、`ForkLibraryResponseDto`（`library: LibrarySummaryDto?`, `stats: ForkStatsDto?`）
- `data/remote/LibraryApi.kt` — 复用 `ApiClient` 封装：`listLibraries()`, `listPlaza(q, subject, sort, page, pageSize)`, `listPlazaSubjects()`, `getPlazaDetail(libraryId)`, `forkLibrary(libraryId, idempotencyKey)`
- `data/library/LibraryPrefs.kt` — `SharedPreferences` 按 `userName` 持久化 `activeLibraryId`（接口 + 实现，便于 JVM 单测注入内存假实现）
- `data/library/LibraryRepository.kt` — 进程级知识库状态源：`StateFlow<LibrarySessionState>`，提供 `refresh(userName)`、`selectLibrary(libraryId)`、`onLibraryForked(library)`、`clear()`
- `ui/feature/discover/DiscoverUiState.kt` — 广场列表、筛选/分页、详情预览 Sheet、Fork 状态
- `ui/feature/discover/DiscoverViewModel.kt` — 搜索/学科筛选/排序/分页加载（停止条件：`page >= totalPages`）、打开详情预览、一键 Fork（带 UUID `Idempotency-Key`、防重入、处理 `404`/`403` 撤回公开场景）
- `ui/feature/discover/DiscoverScreen.kt` — 「发现」主界面（搜索栏、学科筛选横向 Chip、排序胶囊、卡片 `LazyColumn`、加载更多/空态/网络重试态）
- `ui/feature/discover/PlazaDetailSheet.kt` — `ModalBottomSheet`（内部单一可滚动 `LazyColumn`：简介与血缘标签 → 知识图谱节点预览段 → 资料目录预览段 → 样例题目预览段 + 底部固定「一键 Fork 到我的知识库」/「已 Fork · 切入并去对话」按钮）
- `test/.../data/remote/LibraryApiTest.kt` — Gson 反序列化（使用后端真实 JSON 夹具验证 `my_role`/`question_count`/`from_node`/`question`/`difficulty` 字符串/空列表安全）+ `ApiClient` `X-Library-Id` 路径前缀注入单测
- `test/.../ui/feature/discover/DiscoverViewModelTest.kt` — 搜索/筛选/排序/分页/详情加载/Fork 状态机与错误恢复单测
- `test/.../ui/shell/TabDestinationTest.kt` — 6 Tab 数量、route 唯一性、`fromRoute("discover")` 恢复单测

### 修改文件
- `ui/shell/TabDestination.kt` — 新增 `Discover("discover", "发现", Icons.Outlined.Explore)`；将 `Graph` 显示名精简为 `"图谱"`（`route = "graph"` 不变）以适配 6 Tab 窄屏单行展示
- `ui/shell/AppBottomBar.kt` — 将 `BottomBarItem` 改为等分槽位 `Modifier.weight(1f)` + `horizontal = 2.dp` + `maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis`
- `ui/shell/AppRoot.kt` —
  1. `AppScaffold` 实例化 `DiscoverViewModel(key = "discover:$userName")`；通过 `LaunchedEffect(userName)` 触发 `libraryRepository.refresh(userName)`；
  2. `ChatViewModel.factory` 注入 `container.libraryRepository`；
  3. `handleLogout` 调用 `container.libraryRepository.clear()`；
  4. `when (current)` 挂载 `TabDestination.Discover -> DiscoverScreen(...)`（Fork 后点击「切入并去对话」切库并跳 `TabDestination.Chat`）；
  5. 将 `libraryState` 与 `onSelectLibrary` 透传给 `MeScreen` 与 `ChatScreen`。
- `data/AppContainer.kt` — 注册懒加载单例 `libraryPrefs`、`libraryRepository`、`libraryApi`；将 `activeLibraryIdProvider = { libraryRepository.currentLibraryId }` 注入 `apiClient` 与 `chatApi`；在 `onUnauthorized` 回调中同步调用 `libraryRepository.clear()`
- `data/remote/ApiClient.kt` —
  1. 构造新增可选 `activeLibraryIdProvider: (() -> String?)? = null`：对路径前缀 `/api/v1/knowledge`、`/api/v1/kb`、`/api/v1/quiz`、`/api/v1/rag` 自动附加 `X-Library-Id`（零改动既有调用方，自动同时覆盖 **`GET /api/v1/kb/tree`** 与 **`POST /api/v1/kb/context`**！）；
  2. `post` 新增可选 `extraHeaders: Map<String, String> = emptyMap()` 供 `forkLibrary` 携带 `Idempotency-Key`。
- `data/remote/dto/ChatDtos.kt` & `data/remote/ChatApi.kt` — `ChatRequest` 新增可选 `@SerializedName("library_id") val libraryId: String? = null`；`ChatApi.streamMessage` 新增可选 `libraryId: String? = null`（带默认值保持向后兼容），同步发送 `X-Library-Id` 头
- `data/chat/ChatRepository.kt` & `data/chat/ConversationRepository.kt` — `ChatRepository.send` 透传可选 `libraryId: String? = null`（保持默认值兼容既有单测）；`ConversationRepository.fetchKbTree` / `resolveKbContext` 走 `ApiClient` 自动携带 `X-Library-Id`
- `ui/feature/chat/ChatUiState.kt` & `ChatViewModel.kt` & `ChatScreen.kt` —
  1. `ChatUiState` 新增 `activeLibraryName: String = ""`；
  2. `ChatViewModel` 观察 `libraryRepository.state`：切库时取消进行中的 KB 请求、清空已选 `kbContext` 与旧 `kbTree`、丢弃过期 `reqLibId != currentLibId` 响应；发对话携带 `activeLibraryId`；
  3. `ChatScreen` 顶部栏 `ChatTopBar` 副标题展示当前激活知识库名称（非空时可见）。
- `ui/feature/me/MeScreen.kt` — 将外层固定 `Column` 改为可滚动 `LazyColumn`，在账号卡片与「退出登录」之间新增「我的知识库」区块（展示自有库与受邀协作库卡片、学科、`my_role` 角色徽标、节点/资料/题数、Fork 来源标签与当前激活态紫色勾选，点击切换当前库）

---

## Interface & State Contract

### 1. 6-Tab 导航定义（`TabDestination.kt`）

```kotlin
enum class TabDestination(
    val route: String,
    val label: String,
    val icon: ImageVector,
) {
    Chat("chat", "AI-tutor", Icons.Outlined.ChatBubbleOutline),
    Discover("discover", "发现", Icons.Outlined.Explore),
    Progress("progress", "进度", Icons.Outlined.Insights),
    Graph("graph", "图谱", Icons.Outlined.Hub),
    Quiz("quiz", "出题", Icons.Outlined.EditNote),
    Me("me", "我的", Icons.Outlined.PersonOutline);
}
```

### 2. 后端端点映射

| 功能 | HTTP 端点 | 关键参数 / 请求头 |
|---|---|---|
| 拉取我的知识库列表 | `GET /api/v1/libraries?page=1&page_size=50` | `Authorization: Bearer <jwt>` |
| 广场列表 | `GET /api/v1/plaza?q=&subject=&sort=&page=&page_size=` | `Authorization: Bearer <jwt>` |
| 广场学科列表 | `GET /api/v1/plaza/subjects` | `Authorization: Bearer <jwt>` |
| 广场只读详情预览 | `GET /api/v1/plaza/{library_id}` | `Authorization: Bearer <jwt>` |
| 一键 Fork | `POST /api/v1/libraries/{library_id}/fork` | `Idempotency-Key: <uuid>`，body `{}` |
| 按当前库拉资料树 / 展开上下文 | `GET /api/v1/kb/tree` & `POST /api/v1/kb/context` | `ApiClient` 自动附加 `X-Library-Id` |
| 携带当前库流式对话 | `POST /api/v1/chat/stream` | `X-Library-Id` + body `library_id` |

### 3. `LibraryRepository` 状态契约

```kotlin
data class LibrarySessionState(
    val libraries: List<LibrarySummaryDto> = emptyList(),
    val activeLibraryId: String? = null,
    val isLoading: Boolean = false,
    val error: String? = null,
) {
    val activeLibrary: LibrarySummaryDto?
        get() = libraries.firstOrNull { it.id == activeLibraryId }
    val isActiveOwned: Boolean
        get() = activeLibrary?.myRole == "owner"
}
```

- 首次拉取 `libraries` 后：若持久化的 `activeLibraryId` 仍在列表中则保留，否则回退到 `default_library_id` 或列表首项。
- Fork 成功解析 `ForkLibraryResponseDto.library` 后：追加进 `libraries`，更新广场卡片的 `alreadyForkedLibraryId`，在 `PlazaDetailSheet` 底部展示「已 Fork · 切入并去对话」（用户主动点击后切库并跳 `TabDestination.Chat`，不静默抢页）。

---

## Business Rules & Invariants

1. **禁止引入新重型依赖**：绝不引入 Retrofit、Hilt 或额外导航库；复用 `OkHttp + Gson + AppContainer + AppTheme`。
2. **禁止破坏 AGP 9 DSL 与安全配置**：保留 `compileSdk { version = release(36) { minorApiLevel = 1 } }` 与两套 `network_security_config.xml`。
3. **禁止重写 3 个占位页**：不动 `ProgressScreen` / `GraphScreen` / `QuizScreen`。
4. **全路径账号隔离**：登出（`handleLogout`）**与 `401` 自动失效（`onUnauthorized`）** 均必须调用 `libraryRepository.clear()`，防止切换账号残留上一用户的 `activeLibraryId`。
5. **Fork 幂等防重复**：每次 Fork 按钮点击生成一次 `Idempotency-Key`，请求期间锁定按钮防连点；弱网超时重试复用同一次点击语义，避免刷出多份副本。
6. **Gson 空安全**：所有列表字段在 DTO 中声明为可空并提供 `*OrEmpty()` 辅助函数，杜绝 Gson `Unsafe` 绕过 Kotlin 非空默认值导致 `NullPointerException`。

---

## Error Handling & Edge Cases

| 场景 | 预期行为 |
|---|---|
| 后端不可达 (`ApiError.LOCAL_NETWORK`) | `DiscoverScreen` 展示离线提示与「重试」按钮 |
| JWT 过期 `401` | `ApiClient` 触发 `onUnauthorized` → 同步清理 `libraryRepository` 并回登录页 |
| 详情页或点击 Fork 时目标库刚被撤回公开（`404`/`403`） | 提示「该知识库已取消公开或不可访问」，自动刷新广场列表移除该项 |
| 6 Tab 在 360dp 窄屏显示 | `Modifier.weight(1f)` + `maxLines = 1` + `TextOverflow.Ellipsis`，零折行零重叠 |
| `MeScreen` 拥有 5+ 个库 | `LazyColumn` 流畅滚动，「退出登录」始终可达 |

---

## Testing Strategy

1. **`TabDestinationTest.kt`**：6 Tab 数量、route 唯一、`fromRoute("discover")` 恢复、未知 route 返回 `null`。
2. **`LibraryApiTest.kt`**：基于真实后端 JSON 夹具测试 `LibraryListResponseDto`、`PlazaListResponseDto`、`PlazaDetailResponseDto`、`ForkLibraryResponseDto` 反序列化（`my_role`、`question_count`、`from_node`、`question`、`difficulty` 字符串、省略列表字段不 NPE）；验证 `ApiClient` 自动对 `/api/v1/kb/tree` 与 `/api/v1/kb/context` 注入 `X-Library-Id` 而对 `/api/v1/plaza` 不注入。
3. **`DiscoverViewModelTest.kt`**：初始化拉列表与学科、搜索/筛选/排序重置 `page=1`、分页停止条件、详情加载与 404 处理、Fork 防重入与刷新 `LibraryRepository`。
4. **构建门禁**：`.\gradlew.bat :app:testDebugUnitTest` 全绿 + `.\gradlew.bat :app:assembleDebug` 成功构建 APK。

---

## Success Criteria

- [ ] 底栏支持 6 个 Tab（含 `Discover`「发现」），360dp 窄屏无折行无裁剪
- [ ] `DiscoverScreen` 与单滚动 `PlazaDetailSheet` 支持搜索、学科筛选、排序、分页、只读预览与一键 Fork
- [ ] `ApiClient` 统一注入 `X-Library-Id` 覆盖 `/kb/tree` 与 `/kb/context`；`MeScreen` 可滚动切库；`ChatTopBar` 展示当前库名
- [ ] 不触碰 3 个占位页，未引入 Retrofit/Hilt
- [ ] `.\gradlew.bat :app:testDebugUnitTest` 与 `.\gradlew.bat :app:assembleDebug` 全绿

---

## Out of Scope

- 移动端跨库检索开关（留待 V2，保持干净的 `library-core + plaza-fork` 依赖图）
- 重写 `ProgressScreen`、`GraphScreen` 或 `QuizScreen`
- 手机端协作邀请管理与节点富文本编辑锁
- 修改模板包名 `com.example.myapplication`
