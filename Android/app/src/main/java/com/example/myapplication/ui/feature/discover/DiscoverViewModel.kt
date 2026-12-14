package com.example.myapplication.ui.feature.discover

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.example.myapplication.data.library.LibraryRepository
import com.example.myapplication.data.remote.ApiError
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.LibraryApi
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.util.UUID

/**
 * 「发现」知识库广场 ViewModel。
 *
 * 负责搜索、学科筛选、排序、分页加载、只读详情预览与幂等一键 Fork。
 * 绝不持有 `Context`；单测可通过 [scopeOverride] 在纯 JVM 协程上下文下确定性驱动。
 */
class DiscoverViewModel(
    private val libraryApi: LibraryApi,
    private val libraryRepository: LibraryRepository,
    private val idempotencyKeyGenerator: () -> String = { UUID.randomUUID().toString() },
    private val scopeOverride: CoroutineScope? = null,
) : ViewModel() {

    private val scope: CoroutineScope
        get() = scopeOverride ?: viewModelScope

    private val _uiState = MutableStateFlow(DiscoverUiState())
    val uiState: StateFlow<DiscoverUiState> = _uiState.asStateFlow()

    private var listJob: Job? = null
    private var subjectsJob: Job? = null
    private var detailJob: Job? = null
    private var forkJob: Job? = null
    private var listRequestSeq: Long = 0L

    /**
     * 按 `libraryId` 隔离的待完成幂等键表：
     * - 弱网/超时失败重试复用同库同一 `Idempotency-Key`；
     * - 仅在 Fork 成功或遇 403/404 撤回时移除，绝不在切换其他库详情时误清。
     */
    private val pendingForkKeys = mutableMapOf<String, String>()

    init {
        loadSubjects()
        loadPage(page = 1, append = false, isRefresh = false)
    }

    fun onQueryChange(value: String) {
        _uiState.update { it.copy(query = value) }
    }

    fun submitSearch() {
        loadPage(page = 1, append = false, isRefresh = false)
    }

    fun clearQuery() {
        if (_uiState.value.query.isEmpty()) return
        _uiState.update { it.copy(query = "") }
        loadPage(page = 1, append = false, isRefresh = false)
    }

    fun selectSubject(subject: String) {
        val next = if (_uiState.value.selectedSubject == subject) "" else subject
        _uiState.update { it.copy(selectedSubject = next) }
        loadPage(page = 1, append = false, isRefresh = false)
    }

    /** 一次性清空搜索关键词与学科筛选，仅发一次列表请求。 */
    fun resetFilters() {
        val cur = _uiState.value
        if (cur.query.isEmpty() && cur.selectedSubject.isEmpty()) return
        _uiState.update { it.copy(query = "", selectedSubject = "") }
        loadPage(page = 1, append = false, isRefresh = false)
    }

    fun selectSort(sort: PlazaSort) {
        if (_uiState.value.sort == sort) return
        _uiState.update { it.copy(sort = sort) }
        loadPage(page = 1, append = false, isRefresh = false)
    }

    fun refresh() {
        _uiState.update { it.copy(statusNotice = null) }
        loadSubjects()
        loadPage(page = 1, append = false, isRefresh = true)
    }

    fun retry() {
        if (_uiState.value.subjects.isEmpty()) {
            loadSubjects()
        }
        loadPage(page = 1, append = false, isRefresh = false)
    }

    fun loadMore() {
        val state = _uiState.value
        if (!state.hasMore || state.isLoading || state.isRefreshing || state.isLoadingMore) {
            return
        }
        loadPage(page = state.page + 1, append = true, isRefresh = false)
    }

    fun openDetail(libraryId: String) {
        if (libraryId.isBlank()) return
        detailJob?.cancel()

        _uiState.update {
            it.copy(
                detailTargetId = libraryId,
                detail = null,
                isLoadingDetail = true,
                detailError = null,
                forkError = null,
                forkedResultLibraryId = null,
                forkedResultLibraryName = null,
            )
        }

        detailJob = scope.launch {
            when (val res = libraryApi.getPlazaDetail(libraryId)) {
                is ApiResult.Success -> {
                    if (_uiState.value.detailTargetId != libraryId) return@launch
                    _uiState.update {
                        it.copy(
                            detail = res.value,
                            isLoadingDetail = false,
                            detailError = null,
                        )
                    }
                }

                is ApiResult.Failure -> {
                    if (_uiState.value.detailTargetId != libraryId) return@launch
                    if (isUnpublishedError(res.error)) {
                        handleUnpublishedLibrary(libraryId, fromFork = false)
                    } else {
                        _uiState.update {
                            it.copy(
                                isLoadingDetail = false,
                                detailError = res.error.message,
                            )
                        }
                    }
                }
            }
        }
    }

    fun dismissDetail() {
        detailJob?.cancel()
        detailJob = null
        _uiState.update {
            it.copy(
                detailTargetId = null,
                detail = null,
                isLoadingDetail = false,
                detailError = null,
                forkError = null,
                forkedResultLibraryId = null,
                forkedResultLibraryName = null,
            )
        }
    }

    /**
     * 一键 Fork 当前详情页对应的公开知识库。
     *
     * - 请求期间锁定 `forkingTargetId` 拦截连点；
     * - 弱网/超时失败后再次点击复用同库同一 `Idempotency-Key`；
     * - 成功后总是写回 [LibraryRepository.onLibraryForked] 与列表卡片，仅在弹窗仍停留在同一目标库时更新弹窗结果态。
     */
    fun forkCurrentDetail() {
        val state = _uiState.value
        val targetId = state.detailTargetId ?: return
        if (state.forkingTargetId != null) return

        val key = pendingForkKeys.getOrPut(targetId) { idempotencyKeyGenerator() }

        _uiState.update { it.copy(forkingTargetId = targetId, forkError = null) }

        forkJob = scope.launch {
            when (val res = libraryApi.forkLibrary(libraryId = targetId, idempotencyKey = key)) {
                is ApiResult.Success -> {
                    pendingForkKeys.remove(targetId)
                    val forked = res.value.library
                    if (forked == null || forked.id.isBlank()) {
                        _uiState.update { cur ->
                            val viewingSame = cur.detailTargetId == targetId
                            cur.copy(
                                forkingTargetId = if (cur.forkingTargetId == targetId) null else cur.forkingTargetId,
                                forkError = if (viewingSame) "Fork 返回数据异常，请刷新重试" else cur.forkError,
                            )
                        }
                        return@launch
                    }

                    libraryRepository.onLibraryForked(forked)

                    _uiState.update { cur ->
                        val viewingSame = cur.detailTargetId == targetId
                        val updatedItems = cur.items.map { item ->
                            if (item.id == targetId) {
                                // 与后端 library_fork.py 一致：仅非所有者首次 Fork 才递增 forkCount
                                val shouldIncrementFork = !item.isOwned && item.alreadyForkedLibraryId.isNullOrBlank()
                                item.copy(
                                    alreadyForkedLibraryId = forked.id,
                                    forkCount = if (shouldIncrementFork) item.forkCount + 1 else item.forkCount,
                                )
                            } else {
                                item
                            }
                        }
                        val updatedDetail = if (viewingSame) {
                            cur.detail?.let { d ->
                                if (d.library?.id == targetId) {
                                    val shouldIncrementFork =
                                        !d.library.isOwned &&
                                            d.alreadyForkedLibraryId.isNullOrBlank() &&
                                            d.library.alreadyForkedLibraryId.isNullOrBlank()
                                    d.copy(
                                        library = d.library.copy(
                                            alreadyForkedLibraryId = forked.id,
                                            forkCount = if (shouldIncrementFork) {
                                                d.library.forkCount + 1
                                            } else {
                                                d.library.forkCount
                                            },
                                        ),
                                        alreadyForkedLibraryId = forked.id,
                                    )
                                } else {
                                    d
                                }
                            }
                        } else {
                            cur.detail
                        }
                        cur.copy(
                            items = updatedItems,
                            detail = updatedDetail,
                            forkingTargetId = if (cur.forkingTargetId == targetId) null else cur.forkingTargetId,
                            forkError = if (viewingSame) null else cur.forkError,
                            forkedResultLibraryId = if (viewingSame) forked.id else cur.forkedResultLibraryId,
                            forkedResultLibraryName = if (viewingSame) forked.name else cur.forkedResultLibraryName,
                        )
                    }
                }

                is ApiResult.Failure -> {
                    if (isUnpublishedError(res.error)) {
                        pendingForkKeys.remove(targetId)
                        handleUnpublishedLibrary(targetId, fromFork = true)
                    } else {
                        // 保留 pendingForkKeys[targetId]，便于弱网超时重试复用同一次点击语义
                        _uiState.update { cur ->
                            val viewingSame = cur.detailTargetId == targetId
                            cur.copy(
                                forkingTargetId = if (cur.forkingTargetId == targetId) null else cur.forkingTargetId,
                                forkError = if (viewingSame) res.error.message else cur.forkError,
                            )
                        }
                    }
                }
            }
        }
    }

    fun dismissStatusNotice() {
        _uiState.update { it.copy(statusNotice = null) }
    }

    private fun loadSubjects() {
        subjectsJob?.cancel()
        subjectsJob = scope.launch {
            when (val res = libraryApi.listPlazaSubjects()) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(subjects = res.value.subjectsOrEmpty())
                }
                is ApiResult.Failure -> Unit
            }
        }
    }

    private fun loadPage(
        page: Int,
        append: Boolean,
        isRefresh: Boolean,
    ) {
        listJob?.cancel()
        val seq = ++listRequestSeq
        val snapshot = _uiState.value

        _uiState.update {
            when {
                append -> it.copy(isLoadingMore = true, loadMoreError = null)
                isRefresh -> it.copy(isRefreshing = true, errorMessage = null, loadMoreError = null, isNetworkError = false)
                else -> it.copy(isLoading = true, errorMessage = null, loadMoreError = null, isNetworkError = false)
            }
        }

        listJob = scope.launch {
            val res = libraryApi.listPlaza(
                q = snapshot.query,
                subject = snapshot.selectedSubject,
                sort = snapshot.sort.apiValue,
                page = page,
                pageSize = PAGE_SIZE,
            )
            if (seq != listRequestSeq) return@launch

            when (res) {
                is ApiResult.Success -> {
                    val fetched = res.value.itemsOrEmpty()
                    val pg = res.value.pagination
                    val resolvedPage = pg?.page ?: page
                    val resolvedTotalPages = (pg?.totalPages ?: 1).coerceAtLeast(1)
                    val resolvedTotalItems = pg?.totalItems ?: fetched.size

                    _uiState.update { cur ->
                        val merged = if (append) {
                            val seen = cur.items.mapTo(HashSet()) { it.id }
                            cur.items + fetched.filter { it.id !in seen }
                        } else {
                            fetched
                        }
                        cur.copy(
                            items = merged,
                            page = resolvedPage,
                            totalPages = resolvedTotalPages,
                            totalItems = resolvedTotalItems,
                            isLoading = false,
                            isRefreshing = false,
                            isLoadingMore = false,
                            errorMessage = null,
                            loadMoreError = null,
                            isNetworkError = false,
                        )
                    }
                }

                is ApiResult.Failure -> {
                    _uiState.update {
                        if (append) {
                            it.copy(
                                isLoadingMore = false,
                                loadMoreError = res.error.message,
                            )
                        } else {
                            it.copy(
                                isLoading = false,
                                isRefreshing = false,
                                isLoadingMore = false,
                                errorMessage = res.error.message,
                                isNetworkError = res.error.code == ApiError.LOCAL_NETWORK,
                            )
                        }
                    }
                }
            }
        }
    }

    private fun handleUnpublishedLibrary(libraryId: String, fromFork: Boolean) {
        _uiState.update { cur ->
            val viewingSame = cur.detailTargetId == libraryId
            cur.copy(
                items = cur.items.filterNot { it.id == libraryId },
                isLoadingDetail = if (viewingSame) false else cur.isLoadingDetail,
                forkingTargetId = if (cur.forkingTargetId == libraryId) null else cur.forkingTargetId,
                detailError = if (viewingSame && !fromFork) UNPUBLISHED_MESSAGE else cur.detailError,
                forkError = if (viewingSame && fromFork) UNPUBLISHED_MESSAGE else cur.forkError,
                statusNotice = UNPUBLISHED_MESSAGE,
            )
        }
        loadSubjects()
        loadPage(page = 1, append = false, isRefresh = false)
    }

    private fun isUnpublishedError(error: ApiError): Boolean =
        error.httpStatus == 404 || error.httpStatus == 403

    override fun onCleared() {
        super.onCleared()
        listJob?.cancel()
        subjectsJob?.cancel()
        detailJob?.cancel()
        forkJob?.cancel()
    }

    companion object {
        private const val PAGE_SIZE = 20
        const val UNPUBLISHED_MESSAGE = "该知识库已取消公开或不可访问"

        fun factory(
            libraryApi: LibraryApi,
            libraryRepository: LibraryRepository,
        ): ViewModelProvider.Factory = object : ViewModelProvider.Factory {
            @Suppress("UNCHECKED_CAST")
            override fun <T : ViewModel> create(modelClass: Class<T>): T {
                require(modelClass.isAssignableFrom(DiscoverViewModel::class.java)) {
                    "未知的 ViewModel: ${modelClass.name}"
                }
                return DiscoverViewModel(
                    libraryApi = libraryApi,
                    libraryRepository = libraryRepository,
                ) as T
            }
        }
    }
}
