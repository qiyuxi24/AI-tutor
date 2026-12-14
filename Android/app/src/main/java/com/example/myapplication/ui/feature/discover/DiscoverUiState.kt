package com.example.myapplication.ui.feature.discover

import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import com.example.myapplication.data.remote.dto.PlazaDetailResponseDto
import com.example.myapplication.data.remote.dto.PlazaSubjectDto

/** 知识库广场排序维度（对齐 `GET /api/v1/plaza?sort=popular|recent`）。 */
enum class PlazaSort(
    val apiValue: String,
    val label: String,
) {
    Popular("popular", "最热"),
    Recent("recent", "最新"),
}

/**
 * 「发现」知识库广场页面与详情 Sheet 的全部不可变 UI 状态。
 */
data class DiscoverUiState(
    val query: String = "",
    val selectedSubject: String = "",
    val sort: PlazaSort = PlazaSort.Popular,
    val subjects: List<PlazaSubjectDto> = emptyList(),
    val items: List<LibrarySummaryDto> = emptyList(),
    val page: Int = 1,
    val totalPages: Int = 1,
    val totalItems: Int = 0,
    val isLoading: Boolean = false,
    val isRefreshing: Boolean = false,
    val isLoadingMore: Boolean = false,
    val errorMessage: String? = null,
    val loadMoreError: String? = null,
    val isNetworkError: Boolean = false,
    val detailTargetId: String? = null,
    val detail: PlazaDetailResponseDto? = null,
    val isLoadingDetail: Boolean = false,
    val detailError: String? = null,
    val forkingTargetId: String? = null,
    val forkError: String? = null,
    val forkedResultLibraryId: String? = null,
    val forkedResultLibraryName: String? = null,
    val statusNotice: String? = null,
) {
    /** 是否还有下一页可加载（严格遵循 `page < totalPages`）。 */
    val hasMore: Boolean get() = page < totalPages

    val isDetailSheetVisible: Boolean get() = detailTargetId != null

    /** 当前打开详情页的目标库是否正在执行 Fork。 */
    val isForkingCurrent: Boolean
        get() = forkingTargetId != null && forkingTargetId == detailTargetId

    /** 与当前详情弹窗绑定的 Fork 加载态（避免切到另一个库时误显上一个库的转圈）。 */
    val isForking: Boolean get() = isForkingCurrent

    /** 是否存在任意在途 Fork 请求。 */
    val hasInFlightFork: Boolean get() = forkingTargetId != null

    /**
     * 当前详情页对应的已 Fork 自有副本 ID（优先本轮刚 Fork 的结果，其次详情接口返回，再次列表卡片缓存）。
     */
    val effectiveForkedLibraryId: String?
        get() = forkedResultLibraryId?.takeIf { it.isNotBlank() }
            ?: detail?.resolvedAlreadyForkedLibraryId()
            ?: items.firstOrNull { it.id == detailTargetId }
                ?.alreadyForkedLibraryId
                ?.takeIf { it.isNotBlank() }
}
