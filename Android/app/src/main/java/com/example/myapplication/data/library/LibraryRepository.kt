package com.example.myapplication.data.library

import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.LibraryApi
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/**
 * 当前登录会话的知识库状态快照。
 */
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

/**
 * 进程级知识库状态源（单一事实源）。
 *
 * - 为 [com.example.myapplication.data.remote.ApiClient] 与 [com.example.myapplication.data.remote.ChatApi]
 *   提供同步可读的 [currentLibraryId]（自动附带 `X-Library-Id` 请求头）。
 * - 登出与 `401` 自动失效均调用 [clear] 清空内存态，彻底杜绝跨账号残留。
 * - 使用单调递增 `refreshSeq` 丢弃过期刷新响应，并保留在途 [onLibraryForked] 新增的副本。
 */
class LibraryRepository(
    private val api: LibraryApi,
    private val prefs: LibraryPrefs,
) {
    private val _state = MutableStateFlow(LibrarySessionState())
    val state: StateFlow<LibrarySessionState> = _state.asStateFlow()

    private val lock = Any()

    @Volatile
    private var currentUserName: String = ""

    private var refreshSeq: Long = 0L

    /** 记录在刷新期间通过 Fork 写入的新库 `(recordedSeq, library)`，防止旧 refresh 返回时把新库覆盖掉。 */
    private val forkedSinceRefresh = mutableMapOf<String, Pair<Long, LibrarySummaryDto>>()

    /** 供 ApiClient / ChatApi 同步读取当前激活知识库 ID。 */
    val currentLibraryId: String?
        get() = _state.value.activeLibraryId

    /**
     * 拉取当前用户的全部知识库（含自有与受邀协作库），并按规则确定激活库：
     *  1. 若当前内存或持久化 `activeLibraryId` 仍在列表中则保留；
     *  2. 否则回退到服务端 `default_library_id`；
     *  3. 再否则回退到列表首项。
     */
    suspend fun refresh(userName: String): ApiResult<LibrarySessionState> {
        val cleanUser = userName.trim()
        if (cleanUser.isEmpty()) {
            clear()
            return ApiResult.Success(_state.value)
        }

        val (seq, userChanged) = synchronized(lock) {
            val changed = currentUserName != cleanUser
            currentUserName = cleanUser
            if (changed) {
                forkedSinceRefresh.clear()
            }
            ++refreshSeq to changed
        }

        if (userChanged) {
            val saved = prefs.getActiveLibraryId(cleanUser)
            _state.value = LibrarySessionState(
                libraries = emptyList(),
                activeLibraryId = saved,
                isLoading = true,
                error = null,
            )
        } else {
            _state.update { it.copy(isLoading = true, error = null) }
        }

        return when (val res = api.listLibraries(page = 1, pageSize = 50)) {
            is ApiResult.Success -> {
                val mergedItems = synchronized(lock) {
                    // 请求在途若已登出、切号或触发了更新一次的 refresh，丢弃过期响应
                    if (seq != refreshSeq || currentUserName != cleanUser) {
                        return ApiResult.Success(_state.value)
                    }
                    val fetched = res.value.itemsOrEmpty()
                    val fetchedIds = fetched.mapTo(HashSet()) { it.id }
                    val preservedForks = forkedSinceRefresh.values
                        .filter { (recSeq, lib) -> recSeq >= seq && lib.id !in fetchedIds }
                        .map { it.second }
                    forkedSinceRefresh.entries.removeAll { it.value.first <= seq }
                    fetched + preservedForks
                }

                val currentActive = _state.value.activeLibraryId
                val savedActive = prefs.getActiveLibraryId(cleanUser)
                val defaultId = res.value.defaultLibraryId

                val chosen = when {
                    !currentActive.isNullOrBlank() && mergedItems.any { it.id == currentActive } -> currentActive
                    !savedActive.isNullOrBlank() && mergedItems.any { it.id == savedActive } -> savedActive
                    !defaultId.isNullOrBlank() && mergedItems.any { it.id == defaultId } -> defaultId
                    else -> mergedItems.firstOrNull()?.id
                }

                prefs.setActiveLibraryId(cleanUser, chosen)

                val next = LibrarySessionState(
                    libraries = mergedItems,
                    activeLibraryId = chosen,
                    isLoading = false,
                    error = null,
                )
                _state.value = next
                ApiResult.Success(next)
            }

            is ApiResult.Failure -> {
                val isCurrent = synchronized(lock) { seq == refreshSeq && currentUserName == cleanUser }
                if (isCurrent) {
                    _state.update { it.copy(isLoading = false, error = res.error.message) }
                }
                res
            }
        }
    }

    /**
     * 切换当前激活知识库并按账号持久化。
     *
     * @param allowUncached 为 true 时允许切换到尚未出现在本地列表缓存中的库 ID
     *   （例如历史页数或广场已 Fork 的 `already_forked_library_id`），供随后补拉同步元信息。
     */
    fun selectLibrary(libraryId: String, allowUncached: Boolean = false) {
        if (libraryId.isBlank()) return
        val current = _state.value
        if (!allowUncached && current.libraries.isNotEmpty() && current.libraries.none { it.id == libraryId }) {
            return
        }
        _state.update { it.copy(activeLibraryId = libraryId, error = null) }
        val user = currentUserName
        if (user.isNotBlank()) {
            prefs.setActiveLibraryId(user, libraryId)
        }
    }

    /**
     * 立即切入目标库（允许未缓存 ID）；若该库尚不在本地缓存中，自动补拉一次列表同步名称与统计
     * （若服务端已删除该库，[refresh] 会自动安全回退到默认库）。
     */
    suspend fun selectAndRefreshIfMissing(userName: String, libraryId: String) {
        if (libraryId.isBlank()) return
        val cleanUser = userName.trim()
        if (cleanUser.isNotBlank()) {
            synchronized(lock) {
                if (currentUserName.isBlank()) {
                    currentUserName = cleanUser
                }
            }
        }
        selectLibrary(libraryId, allowUncached = true)
        if (cleanUser.isNotBlank()) {
            prefs.setActiveLibraryId(cleanUser, libraryId)
        }
        if (cleanUser.isNotBlank() && _state.value.libraries.none { it.id == libraryId }) {
            refresh(cleanUser)
        }
    }

    /**
     * Fork 成功后把新库并入本地列表（若同 ID 已存在则原地更新）。
     *
     * 不主动切换 `activeLibraryId`：把"是否切入并去对话"的决定权留给用户点击确认。
     */
    fun onLibraryForked(library: LibrarySummaryDto) {
        if (library.id.isBlank()) return
        synchronized(lock) {
            forkedSinceRefresh[library.id] = refreshSeq to library
        }
        _state.update { state ->
            val exists = state.libraries.any { it.id == library.id }
            val nextLibs = if (exists) {
                state.libraries.map { if (it.id == library.id) library else it }
            } else {
                state.libraries + library
            }
            state.copy(libraries = nextLibs)
        }
    }

    /** 登出或 401 失效时彻底清空内存态（不破坏用户本地偏好映射，防切号串库）。 */
    fun clear() {
        synchronized(lock) {
            refreshSeq++
            currentUserName = ""
            forkedSinceRefresh.clear()
        }
        _state.value = LibrarySessionState()
    }
}
