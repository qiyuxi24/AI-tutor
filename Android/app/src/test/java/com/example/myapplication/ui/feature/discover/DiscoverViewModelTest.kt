package com.example.myapplication.ui.feature.discover

import com.example.myapplication.data.auth.InMemorySessionStore
import com.example.myapplication.data.library.InMemoryLibraryPrefs
import com.example.myapplication.data.library.LibraryRepository
import com.example.myapplication.data.remote.ApiClient
import com.example.myapplication.data.remote.ApiError
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.LibraryApi
import com.example.myapplication.data.remote.dto.ForkLibraryRequestDto
import com.example.myapplication.data.remote.dto.ForkLibraryResponseDto
import com.example.myapplication.data.remote.dto.ForkStatsDto
import com.example.myapplication.data.remote.dto.LibraryListResponseDto
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import com.example.myapplication.data.remote.dto.PaginationDto
import com.example.myapplication.data.remote.dto.PlazaDetailResponseDto
import com.example.myapplication.data.remote.dto.PlazaListResponseDto
import com.example.myapplication.data.remote.dto.PlazaPreviewGraphDto
import com.example.myapplication.data.remote.dto.PlazaPreviewNodeDto
import com.example.myapplication.data.remote.dto.PlazaSubjectDto
import com.example.myapplication.data.remote.dto.PlazaSubjectsResponseDto
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DiscoverViewModelTest {

    private class FakeLibraryApi : LibraryApi(
        ApiClient("http://127.0.0.1:8000", InMemorySessionStore()),
    ) {
        data class PlazaQueryCall(
            val q: String,
            val subject: String,
            val sort: String,
            val page: Int,
            val pageSize: Int,
        )

        val plazaCalls = mutableListOf<PlazaQueryCall>()
        val forkCalls = mutableListOf<Pair<String, String>>()
        var subjectsCallCount = 0

        var librariesResponder: suspend () -> ApiResult<LibraryListResponseDto> = {
            ApiResult.Success(
                LibraryListResponseDto(
                    items = listOf(sampleLib("lib_default", "默认库", isDefault = true)),
                    defaultLibraryId = "lib_default",
                    pagination = PaginationDto(page = 1, pageSize = 50, totalItems = 1, totalPages = 1),
                ),
            )
        }
        var subjectsResponder: suspend () -> ApiResult<PlazaSubjectsResponseDto> = {
            ApiResult.Success(
                PlazaSubjectsResponseDto(
                    subjects = listOf(
                        PlazaSubjectDto("数学", 5),
                        PlazaSubjectDto("计算机", 3),
                    ),
                ),
            )
        }
        var plazaResponder: suspend (PlazaQueryCall) -> ApiResult<PlazaListResponseDto> = { call ->
            ApiResult.Success(
                PlazaListResponseDto(
                    items = listOf(sampleLib("lib_p1", "高等数学", subject = "数学", myRole = "public_viewer")),
                    pagination = PaginationDto(page = call.page, pageSize = call.pageSize, totalItems = 1, totalPages = 1),
                ),
            )
        }
        var detailResponder: suspend (String) -> ApiResult<PlazaDetailResponseDto> = { id ->
            ApiResult.Success(
                PlazaDetailResponseDto(
                    library = sampleLib(id, "高等数学", subject = "数学", myRole = "public_viewer"),
                    graph = PlazaPreviewGraphDto(
                        nodes = listOf(PlazaPreviewNodeDto(id = "n1", name = "极限")),
                        edges = emptyList(),
                    ),
                    kbTree = emptyList(),
                    sampleQuizzes = emptyList(),
                ),
            )
        }
        var forkResponder: suspend (String, String) -> ApiResult<ForkLibraryResponseDto> = { id, _ ->
            ApiResult.Success(
                ForkLibraryResponseDto(
                    library = sampleLib(
                        id = "lib_forked_$id",
                        name = "高等数学",
                        subject = "数学",
                        myRole = "owner",
                        forkedFrom = id,
                    ),
                    stats = ForkStatsDto(nodesCopied = 10, docsCopied = 2, questionsCopied = 5),
                ),
            )
        }

        override suspend fun listLibraries(page: Int, pageSize: Int): ApiResult<LibraryListResponseDto> =
            librariesResponder()

        override suspend fun listPlaza(
            q: String,
            subject: String,
            sort: String,
            page: Int,
            pageSize: Int,
        ): ApiResult<PlazaListResponseDto> {
            val call = PlazaQueryCall(q, subject, sort, page, pageSize)
            plazaCalls += call
            return plazaResponder(call)
        }

        override suspend fun listPlazaSubjects(): ApiResult<PlazaSubjectsResponseDto> {
            subjectsCallCount++
            return subjectsResponder()
        }

        override suspend fun getPlazaDetail(libraryId: String): ApiResult<PlazaDetailResponseDto> =
            detailResponder(libraryId)

        override suspend fun forkLibrary(
            libraryId: String,
            idempotencyKey: String,
            request: ForkLibraryRequestDto,
        ): ApiResult<ForkLibraryResponseDto> {
            forkCalls += libraryId to idempotencyKey
            return forkResponder(libraryId, idempotencyKey)
        }

        val createCalls = mutableListOf<Triple<String, List<String>?, String>>()
        val updateCalls = mutableListOf<Triple<String, List<String>?, String?>>()
        val publishCalls = mutableListOf<Triple<String, List<String>?, String?>>()
        val unpublishCalls = mutableListOf<String>()

        var createResponder: (suspend (String, List<String>?, String) -> ApiResult<LibrarySummaryDto>)? = null
        var updateResponder: (suspend (String, String?, List<String>?, String?) -> ApiResult<LibrarySummaryDto>)? = null
        var publishResponder: (suspend (String, String?, List<String>?) -> ApiResult<LibrarySummaryDto>)? = null
        var unpublishResponder: (suspend (String) -> ApiResult<LibrarySummaryDto>)? = null

        override suspend fun createLibrary(
            name: String,
            subjects: List<String>?,
            description: String,
            subject: String?,
        ): ApiResult<LibrarySummaryDto> {
            createCalls += Triple(name, subjects, description)
            createResponder?.let { return it(name, subjects, description) }
            val resolved = subjects.orEmpty()
            return ApiResult.Success(
                sampleLib(
                    id = "lib_created_${createCalls.size}",
                    name = name,
                    subject = resolved.firstOrNull().orEmpty(),
                    subjects = resolved,
                    myRole = "owner",
                ).copy(description = description),
            )
        }

        override suspend fun updateLibrary(
            libraryId: String,
            name: String?,
            subjects: List<String>?,
            description: String?,
            subject: String?,
        ): ApiResult<LibrarySummaryDto> {
            updateCalls += Triple(libraryId, subjects, name)
            updateResponder?.let { return it(libraryId, name, subjects, description) }
            val resolved = subjects.orEmpty()
            return ApiResult.Success(
                sampleLib(
                    id = libraryId,
                    name = name ?: "已更新库",
                    subject = resolved.firstOrNull().orEmpty(),
                    subjects = resolved,
                    myRole = "owner",
                ).copy(description = description.orEmpty()),
            )
        }

        override suspend fun publishLibrary(
            libraryId: String,
            description: String?,
            subjects: List<String>?,
            subject: String?,
        ): ApiResult<LibrarySummaryDto> {
            publishCalls += Triple(libraryId, subjects, description)
            publishResponder?.let { return it(libraryId, description, subjects) }
            val resolved = subjects.orEmpty()
            return ApiResult.Success(
                sampleLib(
                    id = libraryId,
                    name = "已发布库",
                    subject = resolved.firstOrNull().orEmpty(),
                    subjects = resolved,
                    myRole = "owner",
                ).copy(visibility = "public", description = description.orEmpty()),
            )
        }

        override suspend fun unpublishLibrary(libraryId: String): ApiResult<LibrarySummaryDto> {
            unpublishCalls += libraryId
            unpublishResponder?.let { return it(libraryId) }
            return ApiResult.Success(
                sampleLib(
                    id = libraryId,
                    name = "已撤回库",
                    myRole = "owner",
                ).copy(visibility = "private"),
            )
        }
    }

    private fun testScope(): CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)

    @Test
    fun `LibraryRepository 优先恢复持久化激活库，失效回落默认库且 clear 彻底隔离账号`() = runBlocking {
        val api = FakeLibraryApi()
        api.librariesResponder = {
            ApiResult.Success(
                LibraryListResponseDto(
                    items = listOf(
                        sampleLib("lib_1", "库1", isDefault = true),
                        sampleLib("lib_2", "库2", isDefault = false),
                    ),
                    defaultLibraryId = "lib_1",
                ),
            )
        }
        val prefs = InMemoryLibraryPrefs()
        prefs.setActiveLibraryId("alice", "lib_2")
        prefs.setActiveLibraryId("bob", "lib_deleted")

        val repo = LibraryRepository(api = api, prefs = prefs)
        repo.refresh("alice")
        assertEquals("lib_2", repo.state.value.activeLibraryId)
        assertEquals("库2", repo.state.value.activeLibrary?.name)
        assertTrue(repo.state.value.isActiveOwned)

        // 登出或 401 清理内存态
        repo.clear()
        assertNull(repo.currentLibraryId)
        assertTrue(repo.state.value.libraries.isEmpty())

        // 切换账号 bob，持久化的失效 ID 回退到 default_library_id
        repo.refresh("bob")
        assertEquals("lib_1", repo.state.value.activeLibraryId)
        assertEquals("lib_1", prefs.getActiveLibraryId("bob"))
        // alice 偏好仍被隔离保留
        assertEquals("lib_2", prefs.getActiveLibraryId("alice"))
    }

    @Test
    fun `初始化拉取广场列表与学科，搜索筛选排序均重置 page 为 1`() {
        val api = FakeLibraryApi()
        val repo = LibraryRepository(api, InMemoryLibraryPrefs())

        val vm = DiscoverViewModel(
            libraryApi = api,
            libraryRepository = repo,
            scopeOverride = testScope(),
        )

        assertEquals(1, api.subjectsCallCount)
        assertEquals(1, api.plazaCalls.size)
        assertEquals(2, vm.uiState.value.subjects.size)
        assertEquals(1, vm.uiState.value.items.size)

        // 搜索重置为第 1 页
        vm.onQueryChange("线性代数")
        vm.submitSearch()
        assertEquals("线性代数", api.plazaCalls.last().q)
        assertEquals(1, api.plazaCalls.last().page)

        // 学科筛选重置为第 1 页
        vm.selectSubject("计算机")
        assertEquals("计算机", vm.uiState.value.selectedSubject)
        assertEquals("计算机", api.plazaCalls.last().subject)
        assertEquals(1, api.plazaCalls.last().page)

        // 排序切换重置为第 1 页
        vm.selectSort(PlazaSort.Recent)
        assertEquals(PlazaSort.Recent, vm.uiState.value.sort)
        assertEquals("recent", api.plazaCalls.last().sort)
        assertEquals(1, api.plazaCalls.last().page)
    }

    @Test
    fun `分页加载追加数据并在 page 达到 totalPages 后停止请求`() {
        val api = FakeLibraryApi()
        api.plazaResponder = { call ->
            when (call.page) {
                1 -> ApiResult.Success(
                    PlazaListResponseDto(
                        items = listOf(sampleLib("lib_1", "库1", myRole = "public_viewer")),
                        pagination = PaginationDto(page = 1, pageSize = 1, totalItems = 2, totalPages = 2),
                    ),
                )
                2 -> ApiResult.Success(
                    PlazaListResponseDto(
                        items = listOf(sampleLib("lib_2", "库2", myRole = "public_viewer")),
                        pagination = PaginationDto(page = 2, pageSize = 1, totalItems = 2, totalPages = 2),
                    ),
                )
                else -> error("不应在末页之后继续分页请求")
            }
        }
        val repo = LibraryRepository(api, InMemoryLibraryPrefs())
        val vm = DiscoverViewModel(api, repo, scopeOverride = testScope())

        assertTrue(vm.uiState.value.hasMore)
        assertEquals(listOf("lib_1"), vm.uiState.value.items.map { it.id })

        vm.loadMore()
        assertEquals(2, vm.uiState.value.page)
        assertFalse(vm.uiState.value.hasMore)
        assertEquals(listOf("lib_1", "lib_2"), vm.uiState.value.items.map { it.id })

        val callsBefore = api.plazaCalls.size
        vm.loadMore()
        assertEquals("达到末页后再次 loadMore 应为空操作", callsBefore, api.plazaCalls.size)
    }

    @Test
    fun `详情加载遇 404 撤回公开时提示并刷新广场列表移除该项`() {
        val api = FakeLibraryApi()
        var removed = false
        api.plazaResponder = { call ->
            val items = if (removed) emptyList() else listOf(sampleLib("lib_gone", "刚撤回的库", myRole = "public_viewer"))
            ApiResult.Success(
                PlazaListResponseDto(
                    items = items,
                    pagination = PaginationDto(page = call.page, pageSize = 20, totalItems = items.size, totalPages = 1),
                ),
            )
        }
        api.detailResponder = {
            removed = true
            ApiResult.Failure(ApiError("E-LIB-001", "知识库不存在", httpStatus = 404))
        }

        val repo = LibraryRepository(api, InMemoryLibraryPrefs())
        val vm = DiscoverViewModel(api, repo, scopeOverride = testScope())
        assertEquals(listOf("lib_gone"), vm.uiState.value.items.map { it.id })

        vm.openDetail("lib_gone")

        assertTrue(vm.uiState.value.detailError?.contains("已取消公开") == true)
        assertTrue(vm.uiState.value.items.isEmpty())
        assertTrue("遇 404 后应触发广场列表刷新", api.plazaCalls.size >= 2)
    }

    @Test
    fun `Fork 防重入、写回 LibraryRepository 且网络失败重试复用同一 Idempotency-Key`() {
        val api = FakeLibraryApi()
        val gate = CompletableDeferred<ApiResult<ForkLibraryResponseDto>>()
        var attempt = 0
        api.forkResponder = { _, _ ->
            attempt++
            if (attempt == 1) {
                gate.await()
            } else {
                ApiResult.Success(
                    ForkLibraryResponseDto(
                        library = sampleLib("lib_copy_1", "高等数学", myRole = "owner", forkedFrom = "lib_p1"),
                        stats = ForkStatsDto(nodesCopied = 8),
                    ),
                )
            }
        }

        val repo = LibraryRepository(api, InMemoryLibraryPrefs())
        runBlocking { repo.refresh("alice") }
        val activeBefore = repo.currentLibraryId

        var keySeq = 0
        val vm = DiscoverViewModel(
            libraryApi = api,
            libraryRepository = repo,
            idempotencyKeyGenerator = { "idem-key-${++keySeq}" },
            scopeOverride = testScope(),
        )

        vm.openDetail("lib_p1")

        // 首次点击进入 in-flight 状态
        vm.forkCurrentDetail()
        assertTrue(vm.uiState.value.isForking)
        assertEquals(1, api.forkCalls.size)

        // 请求进行中连点应被拦截
        vm.forkCurrentDetail()
        assertEquals("请求进行中连点不应发起第二次 Fork", 1, api.forkCalls.size)

        // 模拟首次弱网失败
        gate.complete(ApiResult.Failure(ApiError(ApiError.LOCAL_NETWORK, "网络连接超时")))
        assertFalse(vm.uiState.value.isForking)
        assertEquals("网络连接超时", vm.uiState.value.forkError)

        // 重试应复用同一次点击的 Idempotency-Key
        vm.forkCurrentDetail()
        assertEquals(2, api.forkCalls.size)
        assertEquals("idem-key-1", api.forkCalls[0].second)
        assertEquals("idem-key-1", api.forkCalls[1].second)

        // 成功后写入 LibraryRepository、更新广场卡片已 Fork 标记并乐观递增 forkCount（3 -> 4）、不静默抢切当前库
        assertFalse(vm.uiState.value.isForking)
        assertNull(vm.uiState.value.forkError)
        assertEquals("lib_copy_1", vm.uiState.value.forkedResultLibraryId)
        assertEquals("lib_copy_1", vm.uiState.value.items.first().alreadyForkedLibraryId)
        assertEquals(4, vm.uiState.value.items.first().forkCount)
        assertEquals(4, vm.uiState.value.detail?.library?.forkCount)
        assertTrue(repo.state.value.libraries.any { it.id == "lib_copy_1" })
        assertEquals("Fork 后不应静默切走当前激活库", activeBefore, repo.currentLibraryId)
    }

    @Test
    fun `重复 Fork 与所有者自 Fork 均不重复乐观递增 forkCount`() {
        val api = FakeLibraryApi()
        val alreadyForkedLib = sampleLib("lib_p_dup", "已 Fork 过的公开库", myRole = "public_viewer")
            .copy(alreadyForkedLibraryId = "lib_old_copy")
        val ownPublicLib = sampleLib("lib_p_own", "我的公开库", myRole = "owner")
            .copy(visibility = "public")
        api.plazaResponder = { call ->
            ApiResult.Success(
                PlazaListResponseDto(
                    items = listOf(alreadyForkedLib, ownPublicLib),
                    pagination = PaginationDto(page = call.page, pageSize = 20, totalItems = 2, totalPages = 1),
                ),
            )
        }
        api.detailResponder = { id ->
            val target = if (id == "lib_p_dup") alreadyForkedLib else ownPublicLib
            ApiResult.Success(
                PlazaDetailResponseDto(
                    library = target,
                    graph = PlazaPreviewGraphDto(nodes = listOf(PlazaPreviewNodeDto("n1", "节点1"))),
                    alreadyForkedLibraryId = target.alreadyForkedLibraryId,
                ),
            )
        }
        api.forkResponder = { targetId, _ ->
            ApiResult.Success(
                ForkLibraryResponseDto(
                    library = sampleLib("lib_copy_$targetId", "副本", myRole = "owner", forkedFrom = targetId),
                    stats = ForkStatsDto(nodesCopied = 1),
                ),
            )
        }

        val repo = LibraryRepository(api, InMemoryLibraryPrefs())
        val vm = DiscoverViewModel(api, repo, scopeOverride = testScope())

        // 1) 已 Fork 过的公开库再次 Fork：forkCount 保持 3 不变
        vm.openDetail("lib_p_dup")
        vm.forkCurrentDetail()
        assertEquals(3, vm.uiState.value.items.first { it.id == "lib_p_dup" }.forkCount)
        assertEquals(3, vm.uiState.value.detail?.library?.forkCount)

        // 2) 所有者 Fork 自己的公开库（myRole=owner）：与后端 src_uid != dst_uid 一致，forkCount 保持 3 不变
        vm.openDetail("lib_p_own")
        vm.forkCurrentDetail()
        assertEquals(3, vm.uiState.value.items.first { it.id == "lib_p_own" }.forkCount)
        assertEquals(3, vm.uiState.value.detail?.library?.forkCount)
    }

    @Test
    fun `后端不可达时标记 isNetworkError 并支持重试恢复`() {
        val api = FakeLibraryApi()
        var offline = true
        api.plazaResponder = { call ->
            if (offline) {
                ApiResult.Failure(ApiError(ApiError.LOCAL_NETWORK, "无法连接服务器"))
            } else {
                ApiResult.Success(
                    PlazaListResponseDto(
                        items = listOf(sampleLib("lib_ok", "恢复后的库", myRole = "public_viewer")),
                        pagination = PaginationDto(page = call.page, pageSize = 20, totalItems = 1, totalPages = 1),
                    ),
                )
            }
        }

        val vm = DiscoverViewModel(
            libraryApi = api,
            libraryRepository = LibraryRepository(api, InMemoryLibraryPrefs()),
            scopeOverride = testScope(),
        )

        assertTrue(vm.uiState.value.isNetworkError)
        assertEquals("无法连接服务器", vm.uiState.value.errorMessage)

        offline = false
        vm.retry()
        assertFalse(vm.uiState.value.isNetworkError)
        assertNull(vm.uiState.value.errorMessage)
        assertEquals(listOf("lib_ok"), vm.uiState.value.items.map { it.id })
    }

    @Test
    fun `Fork 时目标库刚被撤回公开返 403 或 404 时提示并刷新广场列表`() {
        val api = FakeLibraryApi()
        var unpublished = false
        api.plazaResponder = { call ->
            val items = if (unpublished) emptyList() else listOf(sampleLib("lib_revoked", "待撤回库", myRole = "public_viewer"))
            ApiResult.Success(
                PlazaListResponseDto(
                    items = items,
                    pagination = PaginationDto(page = call.page, pageSize = 20, totalItems = items.size, totalPages = 1),
                ),
            )
        }
        api.forkResponder = { _, _ ->
            unpublished = true
            ApiResult.Failure(ApiError("E-LIB-002", "无访问权限", httpStatus = 403))
        }

        val repo = LibraryRepository(api, InMemoryLibraryPrefs())
        val vm = DiscoverViewModel(api, repo, scopeOverride = testScope())
        vm.openDetail("lib_revoked")
        vm.forkCurrentDetail()

        assertFalse(vm.uiState.value.isForking)
        assertEquals(DiscoverViewModel.UNPUBLISHED_MESSAGE, vm.uiState.value.forkError)
        assertEquals(DiscoverViewModel.UNPUBLISHED_MESSAGE, vm.uiState.value.statusNotice)
        assertTrue(vm.uiState.value.items.isEmpty())
    }

    @Test
    fun `Fork 在途时关闭 lib_A 并打开 lib_B 不会污染 lib_B 的加载态与结果，但仍更新仓库与卡片`() {
        val api = FakeLibraryApi()
        val forkGate = CompletableDeferred<ApiResult<ForkLibraryResponseDto>>()
        api.plazaResponder = { call ->
            ApiResult.Success(
                PlazaListResponseDto(
                    items = listOf(
                        sampleLib("lib_A", "高数库", myRole = "public_viewer"),
                        sampleLib("lib_B", "线代库", myRole = "public_viewer"),
                    ),
                    pagination = PaginationDto(page = call.page, pageSize = 20, totalItems = 2, totalPages = 1),
                ),
            )
        }
        api.forkResponder = { _, _ -> forkGate.await() }

        val repo = LibraryRepository(api, InMemoryLibraryPrefs())
        runBlocking { repo.refresh("alice") }
        val vm = DiscoverViewModel(api, repo, scopeOverride = testScope())

        vm.openDetail("lib_A")
        vm.forkCurrentDetail()
        assertEquals("lib_A", vm.uiState.value.forkingTargetId)
        assertTrue(vm.uiState.value.isForkingCurrent)

        // 用户关闭 lib_A 详情并打开 lib_B
        vm.dismissDetail()
        vm.openDetail("lib_B")
        assertEquals("lib_B", vm.uiState.value.detailTargetId)
        assertFalse("lib_B 不应显示 lib_A 的 Fork 转圈态", vm.uiState.value.isForkingCurrent)
        assertFalse(vm.uiState.value.isForking)

        // lib_A 的 Fork 完成：不应污染 lib_B 的弹窗结果/错误，但应写回 LibraryRepository 和 lib_A 卡片
        forkGate.complete(
            ApiResult.Success(
                ForkLibraryResponseDto(
                    library = sampleLib("lib_A_copy", "高数库", myRole = "owner", forkedFrom = "lib_A"),
                    stats = ForkStatsDto(nodesCopied = 5),
                ),
            ),
        )

        assertNull("lib_B 弹窗不应出现 lib_A 的 Fork 结果", vm.uiState.value.forkedResultLibraryId)
        assertNull(vm.uiState.value.forkError)
        assertNull(vm.uiState.value.forkingTargetId)
        assertEquals("lib_A_copy", vm.uiState.value.items.first { it.id == "lib_A" }.alreadyForkedLibraryId)
        assertNull(vm.uiState.value.items.first { it.id == "lib_B" }.alreadyForkedLibraryId)
        assertTrue(repo.state.value.libraries.any { it.id == "lib_A_copy" })
    }

    @Test
    fun `resetFilters 同时清空关键词与学科且仅发一次广场请求`() {
        val api = FakeLibraryApi()
        val vm = DiscoverViewModel(api, LibraryRepository(api, InMemoryLibraryPrefs()), scopeOverride = testScope())

        vm.onQueryChange("操作系统")
        vm.selectSubject("计算机")
        val callsBefore = api.plazaCalls.size

        vm.resetFilters()
        assertEquals("", vm.uiState.value.query)
        assertEquals("", vm.uiState.value.selectedSubject)
        assertEquals("清空双筛选条件应只发一次请求", callsBefore + 1, api.plazaCalls.size)
        assertEquals("", api.plazaCalls.last().q)
        assertEquals("", api.plazaCalls.last().subject)
        assertEquals(1, api.plazaCalls.last().page)
    }

    @Test
    fun `LibraryRepository 支持切换未缓存已 Fork 库并补拉，且旧 refresh 不吞掉在途 Fork 新库`() = runBlocking {
        val api = FakeLibraryApi()
        val refreshGate = CompletableDeferred<ApiResult<LibraryListResponseDto>>()
        var refreshCount = 0
        api.librariesResponder = {
            refreshCount++
            if (refreshCount == 1) {
                refreshGate.await()
            } else {
                ApiResult.Success(
                    LibraryListResponseDto(
                        items = listOf(
                            sampleLib("lib_default", "默认库", isDefault = true),
                            sampleLib("lib_uncached_fork", "历史 Fork 库", isDefault = false),
                        ),
                        defaultLibraryId = "lib_default",
                    ),
                )
            }
        }
        val prefs = InMemoryLibraryPrefs()
        val repo = LibraryRepository(api, prefs)

        // 发起一次慢 refresh，同时在途 Fork 了新库 lib_fresh
        val job = kotlinx.coroutines.CoroutineScope(Dispatchers.Unconfined).launch {
            repo.refresh("alice")
        }
        repo.onLibraryForked(sampleLib("lib_fresh", "刚 Fork 的库", myRole = "owner"))
        refreshGate.complete(
            ApiResult.Success(
                LibraryListResponseDto(
                    items = listOf(sampleLib("lib_default", "默认库", isDefault = true)),
                    defaultLibraryId = "lib_default",
                ),
            ),
        )
        job.join()
        assertTrue("慢 refresh 返回后不应吞掉在途 Fork 的新库", repo.state.value.libraries.any { it.id == "lib_fresh" })

        // 对不在当前缓存里的 already_forked_library_id 切库并自动补拉
        repo.selectAndRefreshIfMissing("alice", "lib_uncached_fork")
        assertEquals("lib_uncached_fork", repo.currentLibraryId)
        assertEquals("历史 Fork 库", repo.state.value.activeLibrary?.name)
        assertEquals("lib_uncached_fork", prefs.getActiveLibraryId("alice"))
    }

    @Test
    fun `非空列表刷新失败写入 errorMessage，分页失败写入 loadMoreError 互不覆盖`() {
        val api = FakeLibraryApi()
        var failRefresh = false
        var failPage2 = false
        api.plazaResponder = { call ->
            when {
                call.page == 1 && failRefresh -> ApiResult.Failure(ApiError(ApiError.LOCAL_NETWORK, "刷新超时"))
                call.page == 2 && failPage2 -> ApiResult.Failure(ApiError(ApiError.LOCAL_NETWORK, "加载下一页失败"))
                else -> ApiResult.Success(
                    PlazaListResponseDto(
                        items = listOf(sampleLib("lib_${call.page}", "库${call.page}", myRole = "public_viewer")),
                        pagination = PaginationDto(page = call.page, pageSize = 1, totalItems = 2, totalPages = 2),
                    ),
                )
            }
        }

        val vm = DiscoverViewModel(api, LibraryRepository(api, InMemoryLibraryPrefs()), scopeOverride = testScope())
        assertEquals(1, vm.uiState.value.items.size)

        // 刷新失败保留已有 items，并暴露 errorMessage 给顶部错误条
        failRefresh = true
        vm.refresh()
        assertEquals(1, vm.uiState.value.items.size)
        assertEquals("刷新超时", vm.uiState.value.errorMessage)
        assertNull(vm.uiState.value.loadMoreError)

        // 恢复刷新后分页失败写入 loadMoreError，不误置顶部 errorMessage
        failRefresh = false
        vm.retry()
        assertNull(vm.uiState.value.errorMessage)
        failPage2 = true
        vm.loadMore()
        assertNull(vm.uiState.value.errorMessage)
        assertEquals("加载下一页失败", vm.uiState.value.loadMoreError)
    }

    @Test
    fun `LibraryRepository 支持多学科创建、编辑、发布与撤回并立即同步本地列表`() = runBlocking {
        val api = FakeLibraryApi()
        val repo = LibraryRepository(api, InMemoryLibraryPrefs())
        repo.refresh("alice")
        assertEquals(1, repo.state.value.libraries.size)

        val created = repo.createLibrary(
            name = "跨学科专题库",
            subjects = listOf("数学", "计算机"),
            description = "算法与线性代数",
        ) as ApiResult.Success
        assertEquals(listOf("数学", "计算机"), created.value.resolvedSubjects())
        assertEquals(2, repo.state.value.libraries.size)
        assertTrue(repo.state.value.libraries.any { it.id == created.value.id })

        val updated = repo.updateLibrary(
            libraryId = created.value.id,
            name = "跨学科进阶库",
            subjects = listOf("算法", "线性代数", "概率论"),
            description = "修订版",
        ) as ApiResult.Success
        assertEquals(listOf("算法", "线性代数", "概率论"), updated.value.resolvedSubjects())
        assertEquals(
            listOf("算法", "线性代数", "概率论"),
            repo.state.value.libraries.first { it.id == created.value.id }.resolvedSubjects(),
        )

        val published = repo.publishLibrary(
            libraryId = created.value.id,
            description = "公开发布说明",
            subjects = listOf("算法", "线性代数"),
        ) as ApiResult.Success
        assertTrue(published.value.isPublic)
        assertTrue(repo.state.value.libraries.first { it.id == created.value.id }.isPublic)

        val unpublished = repo.unpublishLibrary(created.value.id) as ApiResult.Success
        assertFalse(unpublished.value.isPublic)
        assertFalse(repo.state.value.libraries.first { it.id == created.value.id }.isPublic)
    }

    @Test
    fun `慢 refresh 在 update、publish、unpublish 之后返回时不得覆盖更新后的本地库状态`() = runBlocking {
        val api = FakeLibraryApi()
        val staleLib = sampleLib(
            id = "lib_default",
            name = "旧名称",
            subject = "数学",
            subjects = listOf("数学"),
            isDefault = true,
        ).copy(visibility = "private")
        var slowGate = CompletableDeferred<ApiResult<LibraryListResponseDto>>()
        api.librariesResponder = { slowGate.await() }

        val repo = LibraryRepository(api, InMemoryLibraryPrefs())

        // 1) updateLibrary 在慢 refresh 期间完成 -> 慢 refresh 落盘后必须保留更新后的名称与多学科
        val refreshJob1 = CoroutineScope(Dispatchers.Unconfined).launch { repo.refresh("alice") }
        repo.updateLibrary(
            libraryId = "lib_default",
            name = "新名称",
            subjects = listOf("算法", "线性代数"),
            description = "已更新",
        )
        slowGate.complete(
            ApiResult.Success(
                LibraryListResponseDto(items = listOf(staleLib), defaultLibraryId = "lib_default"),
            ),
        )
        refreshJob1.join()
        val afterUpdate = repo.state.value.libraries.single { it.id == "lib_default" }
        assertEquals("新名称", afterUpdate.name)
        assertEquals(listOf("算法", "线性代数"), afterUpdate.resolvedSubjects())

        // 2) publishLibrary 在慢 refresh 期间完成 -> 保留 public 可见性
        slowGate = CompletableDeferred()
        val refreshJob2 = CoroutineScope(Dispatchers.Unconfined).launch { repo.refresh("alice") }
        repo.publishLibrary(
            libraryId = "lib_default",
            description = "公开描述",
            subjects = listOf("算法", "概率论"),
        )
        slowGate.complete(
            ApiResult.Success(
                LibraryListResponseDto(items = listOf(staleLib), defaultLibraryId = "lib_default"),
            ),
        )
        refreshJob2.join()
        val afterPublish = repo.state.value.libraries.single { it.id == "lib_default" }
        assertTrue("慢 refresh 不得把刚发布的公开库回滚为私密", afterPublish.isPublic)
        assertEquals(listOf("算法", "概率论"), afterPublish.resolvedSubjects())

        // 3) unpublishLibrary 在慢 refresh 期间完成 -> 保留 private 可见性
        slowGate = CompletableDeferred()
        val stalePublicLib = staleLib.copy(visibility = "public")
        val refreshJob3 = CoroutineScope(Dispatchers.Unconfined).launch { repo.refresh("alice") }
        repo.unpublishLibrary("lib_default")
        slowGate.complete(
            ApiResult.Success(
                LibraryListResponseDto(items = listOf(stalePublicLib), defaultLibraryId = "lib_default"),
            ),
        )
        refreshJob3.join()
        val afterUnpublish = repo.state.value.libraries.single { it.id == "lib_default" }
        assertFalse("慢 refresh 不得把刚撤回的私密库回滚为公开", afterUnpublish.isPublic)
    }

    @Test
    fun `在途 createLibrary 或 updateLibrary 遇到 clear 或切号时丢弃过期写回，绝不污染新账号`() = runBlocking {
        val api = FakeLibraryApi()
        val aliceLib = sampleLib("lib_alice", "Alice 库", isDefault = true)
        val bobLib = sampleLib("lib_bob", "Bob 库", isDefault = true)
        var currentList = listOf(aliceLib)
        api.librariesResponder = {
            ApiResult.Success(
                LibraryListResponseDto(
                    items = currentList,
                    defaultLibraryId = currentList.first().id,
                ),
            )
        }

        val repo = LibraryRepository(api, InMemoryLibraryPrefs())
        repo.refresh("alice")

        // 场景 A：createLibrary 在途期间执行 clear()，响应到达后不得写入 _state 或 upsertedSinceRefresh
        val createGate = CompletableDeferred<ApiResult<LibrarySummaryDto>>()
        api.createResponder = { _, _, _ -> createGate.await() }
        val createJob = CoroutineScope(Dispatchers.Unconfined).launch {
            repo.createLibrary(name = "Alice 在途新建库", subjects = listOf("数学"))
        }
        repo.clear()
        createGate.complete(
            ApiResult.Success(
                sampleLib("lib_alice_stale_create", "Alice 在途新建库", subjects = listOf("数学")),
            ),
        )
        createJob.join()
        assertTrue("clear 后在途 create 响应必须被丢弃", repo.state.value.libraries.isEmpty())

        // 切号登录 bob 并刷新：确认刚才被丢弃的库未滞留在 upsertedSinceRefresh 中被复活
        currentList = listOf(bobLib)
        repo.refresh("bob")
        assertEquals(listOf("lib_bob"), repo.state.value.libraries.map { it.id })

        // 场景 B：bob 登录态下发起 updateLibrary，期间直接切号 refresh("alice")，bob 的在途响应不得污染 alice
        val updateGate = CompletableDeferred<ApiResult<LibrarySummaryDto>>()
        api.updateResponder = { _, _, _, _ -> updateGate.await() }
        val updateJob = CoroutineScope(Dispatchers.Unconfined).launch {
            repo.updateLibrary(libraryId = "lib_bob", name = "Bob 在途编辑", subjects = listOf("物理"))
        }
        currentList = listOf(aliceLib)
        repo.refresh("alice")
        updateGate.complete(
            ApiResult.Success(
                sampleLib("lib_bob", "Bob 在途编辑", subjects = listOf("物理")),
            ),
        )
        updateJob.join()
        assertEquals("切号后旧账号在途 update 不得写入新账号列表", listOf("lib_alice"), repo.state.value.libraries.map { it.id })

        // 再次刷新 alice，确保 upsertedSinceRefresh 也未被污染
        repo.refresh("alice")
        assertEquals(listOf("lib_alice"), repo.state.value.libraries.map { it.id })
    }

    companion object {
        private fun sampleLib(
            id: String,
            name: String,
            subject: String = "数学",
            subjects: List<String>? = null,
            isDefault: Boolean = false,
            myRole: String = "owner",
            forkedFrom: String? = null,
        ) = LibrarySummaryDto(
            id = id,
            name = name,
            subject = subject,
            subjects = subjects,
            description = "$name 简介",
            visibility = if (myRole == "public_viewer") "public" else "private",
            isDefault = isDefault,
            ownerId = 1L,
            ownerUsername = "alice",
            myRole = myRole,
            forkedFrom = forkedFrom,
            forkCount = 3,
            nodeCount = 12,
            docCount = 4,
            questionCount = 8,
            memberCount = 1,
        )
    }
}
