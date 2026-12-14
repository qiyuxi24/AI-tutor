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

    /** 会话代际号：登出 [clear] 或跨账号切号时递增，用于在途写请求返回后安全丢弃过期写回。 */
    private var sessionEpoch: Long = 0L

    /** 记录在刷新期间通过新建/编辑/发布/Fork 写入的最新库 `(recordedSeq, library)`，防止旧 refresh 返回时把新数据覆盖掉。 */
    private val upsertedSinceRefresh = mutableMapOf<String, Pair<Long, LibrarySummaryDto>>()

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

        val initialSaved = prefs.getActiveLibraryId(cleanUser)
        val (seq, startEpoch) = synchronized(lock) {
            if (currentUserName.isNotEmpty() && currentUserName != cleanUser) {
                sessionEpoch++
            }
            val changed = currentUserName != cleanUser
            currentUserName = cleanUser
            if (changed) {
                upsertedSinceRefresh.clear()
                _state.value = LibrarySessionState(
                    libraries = emptyList(),
                    activeLibraryId = initialSaved,
                    isLoading = true,
                    error = null,
                )
            } else {
                _state.update { it.copy(isLoading = true, error = null) }
            }
            ++refreshSeq to sessionEpoch
        }

        return when (val res = api.listLibraries(page = 1, pageSize = 50)) {
            is ApiResult.Success -> {
                val savedActive = prefs.getActiveLibraryId(cleanUser)
                val committed: Pair<LibrarySessionState, String?>? = synchronized(lock) {
                    // 请求在途若已登出、切号或触发了更新一次的 refresh，丢弃过期响应
                    if (seq != refreshSeq || currentUserName != cleanUser || sessionEpoch != startEpoch) {
                        null
                    } else {
                        val fetched = res.value.itemsOrEmpty()
                        val newerMap = upsertedSinceRefresh
                            .filterValues { (recSeq, _) -> recSeq >= seq }
                            .mapValues { it.value.second }
                        val fetchedMerged = fetched.map { item -> newerMap[item.id] ?: item }
                        val fetchedIds = fetchedMerged.mapTo(HashSet()) { it.id }
                        val preservedNew = newerMap.values.filter { it.id !in fetchedIds }
                        upsertedSinceRefresh.entries.removeAll { it.value.first <= seq }
                        val mergedItems = fetchedMerged + preservedNew

                        val currentActive = _state.value.activeLibraryId
                        val defaultId = res.value.defaultLibraryId
                        val chosen = when {
                            !currentActive.isNullOrBlank() && mergedItems.any { it.id == currentActive } -> currentActive
                            !savedActive.isNullOrBlank() && mergedItems.any { it.id == savedActive } -> savedActive
                            !defaultId.isNullOrBlank() && mergedItems.any { it.id == defaultId } -> defaultId
                            else -> mergedItems.firstOrNull()?.id
                        }

                        val next = LibrarySessionState(
                            libraries = mergedItems,
                            activeLibraryId = chosen,
                            isLoading = false,
                            error = null,
                        )
                        _state.value = next
                        next to chosen
                    }
                }

                if (committed == null) {
                    return ApiResult.Success(_state.value)
                }
                prefs.setActiveLibraryId(cleanUser, committed.second)
                ApiResult.Success(committed.first)
            }

            is ApiResult.Failure -> {
                synchronized(lock) {
                    if (seq == refreshSeq && currentUserName == cleanUser && sessionEpoch == startEpoch) {
                        _state.update { it.copy(isLoading = false, error = res.error.message) }
                    }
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
        val userToPersist = synchronized(lock) {
            val current = _state.value
            if (!allowUncached && current.libraries.isNotEmpty() && current.libraries.none { it.id == libraryId }) {
                return
            }
            _state.update { it.copy(activeLibraryId = libraryId, error = null) }
            currentUserName.takeIf { it.isNotBlank() }
        }
        if (userToPersist != null) {
            prefs.setActiveLibraryId(userToPersist, libraryId)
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
     * 创建新的私密知识库（支持多学科标签），成功后立即并入本地列表。
     */
    suspend fun createLibrary(
        name: String,
        subjects: List<String> = emptyList(),
        description: String = "",
    ): ApiResult<LibrarySummaryDto> {
        val startEpoch = synchronized(lock) { sessionEpoch }
        val res = api.createLibrary(
            name = name,
            subjects = subjects,
            description = description,
        )
        if (res is ApiResult.Success) {
            upsertLocalLibrary(res.value, expectedEpoch = startEpoch)
        }
        return res
    }

    /**
     * 更新自有知识库元信息（名称 / 多学科标签 / 简介），成功后原地刷新本地缓存。
     */
    suspend fun updateLibrary(
        libraryId: String,
        name: String? = null,
        subjects: List<String>? = null,
        description: String? = null,
    ): ApiResult<LibrarySummaryDto> {
        val startEpoch = synchronized(lock) { sessionEpoch }
        val res = api.updateLibrary(
            libraryId = libraryId,
            name = name,
            subjects = subjects,
            description = description,
        )
        if (res is ApiResult.Success) {
            upsertLocalLibrary(res.value, expectedEpoch = startEpoch)
        }
        return res
    }

    /**
     * 将自有知识库发布到公开广场（可同步更新简介与多学科标签），成功后原地刷新本地缓存。
     */
    suspend fun publishLibrary(
        libraryId: String,
        description: String? = null,
        subjects: List<String>? = null,
    ): ApiResult<LibrarySummaryDto> {
        val startEpoch = synchronized(lock) { sessionEpoch }
        val res = api.publishLibrary(
            libraryId = libraryId,
            description = description,
            subjects = subjects,
        )
        if (res is ApiResult.Success) {
            upsertLocalLibrary(res.value, expectedEpoch = startEpoch)
        }
        return res
    }

    /**
     * 将自有知识库从广场撤回为私密，成功后原地刷新本地缓存。
     */
    suspend fun unpublishLibrary(libraryId: String): ApiResult<LibrarySummaryDto> {
        val startEpoch = synchronized(lock) { sessionEpoch }
        val res = api.unpublishLibrary(libraryId)
        if (res is ApiResult.Success) {
            upsertLocalLibrary(res.value, expectedEpoch = startEpoch)
        }
        return res
    }

    /**
     * Fork 成功后把新库并入本地列表（若同 ID 已存在则原地更新）。
     *
     * 不主动切换 `activeLibraryId`：把"是否切入并去对话"的决定权留给用户点击确认。
     */
    fun onLibraryForked(library: LibrarySummaryDto) {
        upsertLocalLibrary(library, expectedEpoch = null)
    }

    private fun upsertLocalLibrary(
        library: LibrarySummaryDto,
        expectedEpoch: Long?,
    ) {
        if (library.id.isBlank()) return
        synchronized(lock) {
            if (expectedEpoch != null && sessionEpoch != expectedEpoch) {
                return
            }
            upsertedSinceRefresh[library.id] = refreshSeq to library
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
    }

    /** 登出或 401 失效时彻底清空内存态（不破坏用户本地偏好映射，防切号串库）。 */
    fun clear() {
        synchronized(lock) {
            sessionEpoch++
            refreshSeq++
            currentUserName = ""
            upsertedSinceRefresh.clear()
            _state.value = LibrarySessionState()
        }
    }
}
