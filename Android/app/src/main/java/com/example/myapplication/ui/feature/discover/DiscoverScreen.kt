package com.example.myapplication.ui.feature.discover

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AccountTree
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.CloudOff
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.ErrorOutline
import androidx.compose.material.icons.outlined.Explore
import androidx.compose.material.icons.outlined.ForkRight
import androidx.compose.material.icons.outlined.Quiz
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.PullToRefreshDefaults
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import com.example.myapplication.ui.components.AppCircularProgress
import com.example.myapplication.ui.components.AppPrimaryButton
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme

/**
 * 「发现」知识库广场主界面。
 *
 * 支持关键词搜索、学科横向筛选 Chip、热度/最新排序、下拉刷新、分页加载，
 * 点击卡片弹出单一可滚动 [PlazaDetailSheet] 预览与一键 Fork。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DiscoverScreen(
    state: DiscoverUiState,
    onQueryChange: (String) -> Unit,
    onSubmitSearch: () -> Unit,
    onClearQuery: () -> Unit,
    onSelectSubject: (String) -> Unit,
    onResetFilters: () -> Unit,
    onSelectSort: (PlazaSort) -> Unit,
    onRefresh: () -> Unit,
    onRetry: () -> Unit,
    onLoadMore: () -> Unit,
    onOpenDetail: (String) -> Unit,
    onDismissDetail: () -> Unit,
    onForkCurrentDetail: () -> Unit,
    onSwitchToForkedAndChat: (String) -> Unit,
    onDismissStatusNotice: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    val pullRefreshState = rememberPullToRefreshState()

    Column(
        modifier = modifier
            .fillMaxSize()
            .background(colors.page)
            .statusBarsPadding(),
    ) {
        // 顶栏标题 + 刷新入口
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(
                    start = AppDimens.ScreenPadding,
                    end = 8.dp,
                    top = 12.dp,
                    bottom = 8.dp,
                ),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "发现",
                    style = MaterialTheme.typography.headlineSmall,
                    color = colors.textPrimary,
                )
                Text(
                    text = "逛公开知识库，预览图谱与资料后一键 Fork",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            IconButton(
                onClick = onRefresh,
                enabled = !state.isLoading && !state.isRefreshing,
            ) {
                Icon(
                    imageVector = Icons.Outlined.Refresh,
                    contentDescription = "刷新广场",
                    tint = colors.textSecondary,
                )
            }
        }

        // 搜索框
        PlazaSearchBar(
            query = state.query,
            onQueryChange = onQueryChange,
            onSubmit = onSubmitSearch,
            onClear = onClearQuery,
            modifier = Modifier.padding(horizontal = AppDimens.ScreenPadding),
        )

        Spacer(Modifier.height(10.dp))

        // 学科筛选横向 Chip
        LazyRow(
            contentPadding = PaddingValues(horizontal = AppDimens.ScreenPadding),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            item(key = "subject_all") {
                SubjectFilterChip(
                    label = "全部",
                    selected = state.selectedSubject.isEmpty(),
                    onClick = {
                        if (state.selectedSubject.isNotEmpty()) {
                            onSelectSubject(state.selectedSubject)
                        }
                    },
                )
            }
            items(
                items = state.subjects,
                key = { "subject_${it.subject}" },
            ) { item ->
                SubjectFilterChip(
                    label = "${item.subject} (${item.count})",
                    selected = state.selectedSubject == item.subject,
                    onClick = { onSelectSubject(item.subject) },
                )
            }
        }

        // 排序胶囊 + 总数统计
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = AppDimens.ScreenPadding, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = if (state.totalItems > 0) "共 ${state.totalItems} 个公开知识库" else "公开知识库广场",
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
                modifier = Modifier.weight(1f),
            )
            SortSegmentedCapsule(
                selected = state.sort,
                onSelect = onSelectSort,
            )
        }

        // 状态通知条（例如目标库刚被撤回公开）
        state.statusNotice?.let { notice ->
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = AppDimens.ScreenPadding, vertical = 4.dp)
                    .clip(AppShapes.small)
                    .background(colors.soft)
                    .border(1.dp, colors.softBorder, AppShapes.small)
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = notice,
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.purpleDeep,
                    modifier = Modifier.weight(1f),
                )
                Icon(
                    imageVector = Icons.Outlined.Close,
                    contentDescription = "关闭提示",
                    tint = colors.purpleDeep,
                    modifier = Modifier
                        .size(16.dp)
                        .clickable(role = Role.Button, onClick = onDismissStatusNotice),
                )
            }
        }

        // 刷新/搜索/筛选失败且页面已有缓存列表时的顶部可见错误条
        if (state.errorMessage != null && state.items.isNotEmpty() && !state.isLoadingMore) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = AppDimens.ScreenPadding, vertical = 4.dp)
                    .clip(AppShapes.small)
                    .background(colors.card)
                    .border(1.dp, MaterialTheme.colorScheme.error, AppShapes.small)
                    .padding(start = 12.dp, end = 4.dp, top = 4.dp, bottom = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(
                    imageVector = if (state.isNetworkError) Icons.Outlined.CloudOff else Icons.Outlined.ErrorOutline,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.error,
                    modifier = Modifier.size(16.dp),
                )
                Text(
                    text = state.errorMessage,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.error,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                TextButton(onClick = onRetry) {
                    Text("重试", color = colors.purple)
                }
            }
        }

        PullToRefreshBox(
            isRefreshing = state.isRefreshing,
            onRefresh = onRefresh,
            state = pullRefreshState,
            indicator = {
                PullToRefreshDefaults.Indicator(
                    state = pullRefreshState,
                    isRefreshing = state.isRefreshing,
                    containerColor = colors.card,
                    color = colors.purple,
                    modifier = Modifier.align(Alignment.TopCenter),
                )
            },
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f),
        ) {
            when {
                state.isLoading && state.items.isEmpty() -> {
                    Column(
                        modifier = Modifier.align(Alignment.Center),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        AppCircularProgress(
                            diameter = 28.dp,
                            color = colors.purple,
                            strokeWidth = 2.5.dp,
                        )
                        Text(
                            text = "正在加载知识库广场…",
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.textSecondary,
                        )
                    }
                }

                state.errorMessage != null && state.items.isEmpty() -> {
                    PlazaErrorState(
                        message = state.errorMessage,
                        isNetworkError = state.isNetworkError,
                        onRetry = onRetry,
                        modifier = Modifier
                            .align(Alignment.Center)
                            .padding(horizontal = AppDimens.ScreenPadding),
                    )
                }

                state.items.isEmpty() -> {
                    PlazaEmptyState(
                        hasFilters = state.query.isNotBlank() || state.selectedSubject.isNotBlank(),
                        onResetFilters = onResetFilters,
                        modifier = Modifier
                            .align(Alignment.Center)
                            .padding(horizontal = AppDimens.ScreenPadding),
                    )
                }

                else -> {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        contentPadding = PaddingValues(
                            start = AppDimens.ScreenPadding,
                            end = AppDimens.ScreenPadding,
                            top = 2.dp,
                            bottom = 20.dp,
                        ),
                        verticalArrangement = Arrangement.spacedBy(AppDimens.CardGap),
                    ) {
                        items(
                            items = state.items,
                            key = { it.id },
                        ) { library ->
                            PlazaLibraryCard(
                                library = library,
                                onClick = { onOpenDetail(library.id) },
                            )
                        }

                        item(key = "plaza_footer") {
                            PlazaListFooter(
                                hasMore = state.hasMore,
                                isLoadingMore = state.isLoadingMore,
                                loadMoreError = state.loadMoreError,
                                totalItems = state.totalItems,
                                onLoadMore = onLoadMore,
                            )
                        }
                    }
                }
            }
        }
    }

    if (state.isDetailSheetVisible) {
        PlazaDetailSheet(
            state = state,
            onDismiss = onDismissDetail,
            onRetryDetail = {
                state.detailTargetId?.let(onOpenDetail)
            },
            onFork = onForkCurrentDetail,
            onSwitchToForkedAndChat = onSwitchToForkedAndChat,
        )
    }
}

@Composable
private fun PlazaSearchBar(
    query: String,
    onQueryChange: (String) -> Unit,
    onSubmit: () -> Unit,
    onClear: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    Row(
        modifier = modifier
            .fillMaxWidth()
            .height(44.dp)
            .clip(AppShapes.large)
            .background(colors.card)
            .border(1.dp, colors.inputBorder, AppShapes.large)
            .padding(start = 12.dp, end = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(
            imageVector = Icons.Outlined.Search,
            contentDescription = null,
            tint = colors.textHint,
            modifier = Modifier.size(18.dp),
        )
        Box(
            modifier = Modifier.weight(1f),
            contentAlignment = Alignment.CenterStart,
        ) {
            BasicTextField(
                value = query,
                onValueChange = onQueryChange,
                singleLine = true,
                textStyle = MaterialTheme.typography.bodyMedium.copy(color = colors.textPrimary),
                cursorBrush = SolidColor(colors.purple),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { onSubmit() }),
                modifier = Modifier.fillMaxWidth(),
                decorationBox = { inner ->
                    if (query.isEmpty()) {
                        Text(
                            text = "搜索知识库名称、学科或作者…",
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.textHint,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    inner()
                },
            )
        }
        if (query.isNotEmpty()) {
            Box(
                modifier = Modifier
                    .size(28.dp)
                    .clip(CircleShape)
                    .clickable(role = Role.Button, onClick = onClear),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    imageVector = Icons.Outlined.Close,
                    contentDescription = "清空搜索",
                    tint = colors.textHint,
                    modifier = Modifier.size(16.dp),
                )
            }
        }
        Box(
            modifier = Modifier
                .clip(AppShapes.small)
                .background(colors.soft)
                .clickable(role = Role.Button, onClick = onSubmit)
                .padding(horizontal = 10.dp, vertical = 6.dp),
        ) {
            Text(
                text = "搜索",
                style = MaterialTheme.typography.labelMedium,
                color = colors.purpleDeep,
            )
        }
    }
}

@Composable
private fun SubjectFilterChip(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    val colors = AppTheme.colors
    Box(
        modifier = Modifier
            .clip(AppShapes.extraSmall)
            .background(if (selected) colors.soft else colors.card)
            .border(
                width = 1.dp,
                color = if (selected) colors.softBorder else colors.line,
                shape = AppShapes.extraSmall,
            )
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 7.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelMedium,
            color = if (selected) colors.purpleDeep else colors.textSecondary,
            maxLines = 1,
            softWrap = false,
        )
    }
}

@Composable
private fun SortSegmentedCapsule(
    selected: PlazaSort,
    onSelect: (PlazaSort) -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier
            .clip(AppShapes.extraSmall)
            .background(colors.fill)
            .padding(2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        PlazaSort.entries.forEach { option ->
            val isSelected = option == selected
            Box(
                modifier = Modifier
                    .clip(AppShapes.extraSmall)
                    .background(if (isSelected) colors.card else colors.fill)
                    .clickable(role = Role.Button) { onSelect(option) }
                    .padding(horizontal = 10.dp, vertical = 4.dp),
            ) {
                Text(
                    text = option.label,
                    style = MaterialTheme.typography.labelMedium,
                    color = if (isSelected) colors.purpleDeep else colors.textSecondary,
                    maxLines = 1,
                )
            }
        }
    }
}

@Composable
private fun PlazaLibraryCard(
    library: LibrarySummaryDto,
    onClick: () -> Unit,
) {
    val colors = AppTheme.colors
    val subject = library.subjectOrEmpty()
    val description = library.descriptionOrEmpty()
    val owner = library.ownerUsernameOrEmpty()
    val alreadyForked = !library.alreadyForkedLibraryId.isNullOrBlank()

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.medium)
            .background(colors.card)
            .border(1.dp, colors.line, AppShapes.medium)
            .clickable(role = Role.Button, onClick = onClick)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.Top,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = library.name.ifBlank { "未命名知识库" },
                style = MaterialTheme.typography.titleMedium,
                color = colors.textPrimary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (subject.isNotBlank()) {
                Box(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.soft)
                        .padding(horizontal = 8.dp, vertical = 3.dp),
                ) {
                    Text(
                        text = subject,
                        style = MaterialTheme.typography.labelMedium,
                        color = colors.purpleDeep,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.widthIn(max = 120.dp),
                    )
                }
            }
        }

        if (description.isNotBlank()) {
            Text(
                text = description,
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }

        val originLabel = if (library.isForked) {
            library.forkedFromNameOrEmpty().ifBlank { library.forkedFromOwnerOrEmpty() }
        } else {
            ""
        }
        val authorLine = buildString {
            if (owner.isNotBlank()) append("@$owner")
            if (originLabel.isNotBlank()) {
                if (isNotEmpty()) append(" · ")
                append("派生自 $originLabel")
            }
        }
        if (authorLine.isNotBlank() || alreadyForked) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (authorLine.isNotBlank()) {
                    Text(
                        text = authorLine,
                        style = MaterialTheme.typography.bodyMedium,
                        color = colors.textHint,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                }
                if (alreadyForked) {
                    Row(
                        modifier = Modifier
                            .clip(AppShapes.extraSmall)
                            .background(colors.success.copy(alpha = 0.12f))
                            .padding(horizontal = 7.dp, vertical = 3.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(3.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.CheckCircle,
                            contentDescription = null,
                            tint = colors.success,
                            modifier = Modifier.size(12.dp),
                        )
                        Text(
                            text = "已 Fork",
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.success,
                        )
                    }
                }
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            StatBadge(icon = Icons.Outlined.AccountTree, text = "${library.nodeCount} 节点")
            StatBadge(icon = Icons.Outlined.Description, text = "${library.docCount} 资料")
            StatBadge(icon = Icons.Outlined.Quiz, text = "${library.questionCount} 题")
            StatBadge(icon = Icons.Outlined.ForkRight, text = "${library.forkCount}")
        }
    }
}

@Composable
private fun StatBadge(
    icon: ImageVector,
    text: String,
) {
    val colors = AppTheme.colors
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        Icon(
            imageVector = icon,
            contentDescription = null,
            tint = colors.textHint,
            modifier = Modifier.size(14.dp),
        )
        Text(
            text = text,
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textSecondary,
            maxLines = 1,
        )
    }
}

@Composable
private fun PlazaListFooter(
    hasMore: Boolean,
    isLoadingMore: Boolean,
    loadMoreError: String?,
    totalItems: Int,
    onLoadMore: () -> Unit,
) {
    val colors = AppTheme.colors
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 12.dp),
        contentAlignment = Alignment.Center,
    ) {
        when {
            isLoadingMore -> {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    AppCircularProgress(
                        diameter = 16.dp,
                        color = colors.purple,
                        strokeWidth = 2.dp,
                    )
                    Text(
                        text = "正在加载更多…",
                        style = MaterialTheme.typography.bodyMedium,
                        color = colors.textSecondary,
                    )
                }
            }

            hasMore && loadMoreError != null -> {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = loadMoreError,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                    )
                    TextButton(onClick = onLoadMore) {
                        Text("重试", color = colors.purple)
                    }
                }
            }

            hasMore -> {
                LaunchedEffect(Unit) {
                    onLoadMore()
                }
                TextButton(onClick = onLoadMore) {
                    Text("加载更多", color = colors.purple)
                }
            }

            else -> {
                Text(
                    text = if (totalItems > 0) "已展示全部 $totalItems 个公开知识库" else "没有更多了",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textHint,
                )
            }
        }
    }
}

@Composable
private fun PlazaErrorState(
    message: String,
    isNetworkError: Boolean,
    onRetry: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    Column(
        modifier = modifier
            .fillMaxWidth()
            .clip(AppShapes.extraLarge)
            .background(colors.card)
            .border(1.dp, colors.line, AppShapes.extraLarge)
            .padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Icon(
            imageVector = if (isNetworkError) Icons.Outlined.CloudOff else Icons.Outlined.ErrorOutline,
            contentDescription = null,
            tint = colors.purple,
            modifier = Modifier.size(36.dp),
        )
        Text(
            text = if (isNetworkError) "暂时无法连接服务器" else "加载广场失败",
            style = MaterialTheme.typography.titleMedium,
            color = colors.textPrimary,
        )
        Text(
            text = message,
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textSecondary,
        )
        Spacer(Modifier.height(4.dp))
        AppPrimaryButton(
            text = "重试",
            onClick = onRetry,
            modifier = Modifier.width(160.dp),
        )
    }
}

@Composable
private fun PlazaEmptyState(
    hasFilters: Boolean,
    onResetFilters: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    Column(
        modifier = modifier
            .fillMaxWidth()
            .padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Icon(
            imageVector = Icons.Outlined.Explore,
            contentDescription = null,
            tint = colors.textHint,
            modifier = Modifier.size(36.dp),
        )
        Text(
            text = if (hasFilters) "没有找到匹配的公开知识库" else "广场暂时还没有公开知识库",
            style = MaterialTheme.typography.titleMedium,
            color = colors.textPrimary,
        )
        Text(
            text = if (hasFilters) "换个关键词或切换学科试试" else "你可以稍后下拉刷新查看最新发布内容",
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textSecondary,
        )
        if (hasFilters) {
            TextButton(onClick = onResetFilters) {
                Text("清空筛选条件", color = colors.purple)
            }
        }
    }
}
