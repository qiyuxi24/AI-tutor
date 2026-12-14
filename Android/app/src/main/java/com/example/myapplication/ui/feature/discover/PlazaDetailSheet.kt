package com.example.myapplication.ui.feature.discover

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AccountTree
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.Folder
import androidx.compose.material.icons.outlined.ForkRight
import androidx.compose.material.icons.outlined.Quiz
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.myapplication.data.remote.dto.KbTreeNodeDto
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import com.example.myapplication.data.remote.dto.PlazaPreviewNodeDto
import com.example.myapplication.data.remote.dto.PlazaPreviewQuizDto
import com.example.myapplication.ui.components.AppCircularProgress
import com.example.myapplication.ui.components.AppPrimaryButton
import com.example.myapplication.ui.components.SubjectChipsRow
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme

private data class FlatPreviewKbItem(
    val node: KbTreeNodeDto,
    val depth: Int,
)

private fun flattenPreviewKbTree(nodes: List<KbTreeNodeDto>, depth: Int = 0): List<FlatPreviewKbItem> {
    val out = mutableListOf<FlatPreviewKbItem>()
    for (node in nodes) {
        out += FlatPreviewKbItem(node, depth)
        val children = node.childrenOrEmpty()
        if (children.isNotEmpty()) {
            out += flattenPreviewKbTree(children, depth + 1)
        }
    }
    return out
}

/**
 * 知识库广场详情预览弹窗（单滚动 `LazyColumn` + 底部固定 Fork 操作栏）。
 *
 * 刻意避免在 `ModalBottomSheet` 内嵌套横向 `HorizontalPager`，防止垂直滚动与底栏下滑手势冲突。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PlazaDetailSheet(
    state: DiscoverUiState,
    onDismiss: () -> Unit,
    onRetryDetail: () -> Unit,
    onFork: () -> Unit,
    onSwitchToForkedAndChat: (String) -> Unit,
) {
    val colors = AppTheme.colors
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val detail = state.detail
    val fallbackCard = state.items.firstOrNull { it.id == state.detailTargetId }
    val summary = detail?.library ?: fallbackCard
    val graphNodes = detail?.graph?.nodesOrEmpty().orEmpty()
    val graphEdges = detail?.graph?.edgesOrEmpty().orEmpty()
    val previewNodes = remember(graphNodes) { graphNodes.take(MAX_PREVIEW_NODES) }
    val nodeNameById = remember(graphNodes) {
        graphNodes.associate { node ->
            node.id to (node.name?.takeIf { it.isNotBlank() } ?: node.id)
        }
    }
    val flatKbItems = remember(detail?.kbTree) { flattenPreviewKbTree(detail?.kbTreeOrEmpty().orEmpty()) }
    val sampleQuizzes = detail?.sampleQuizzesOrEmpty().orEmpty()
    val forkedId = state.effectiveForkedLibraryId

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = colors.card,
        contentColor = colors.textPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .fillMaxHeight(0.88f)
                .navigationBarsPadding(),
        ) {
            // 顶部标题栏
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(start = AppDimens.ScreenPadding, end = 8.dp, bottom = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = summary?.name?.ifBlank { "知识库预览" } ?: "知识库预览",
                        style = MaterialTheme.typography.titleMedium,
                        color = colors.textPrimary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    val ownerText = summary?.ownerUsernameOrEmpty()?.takeIf { it.isNotBlank() }?.let { "@$it" }.orEmpty()
                    if (ownerText.isNotBlank()) {
                        Text(
                            text = ownerText,
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.textSecondary,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                IconButton(onClick = onDismiss) {
                    Icon(
                        imageVector = Icons.Outlined.Close,
                        contentDescription = "关闭预览",
                        tint = colors.textSecondary,
                    )
                }
            }

            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(1.dp)
                    .background(colors.line),
            )

            // 中部：单一可滚动内容区
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f),
            ) {
                when {
                    state.isLoadingDetail && detail == null -> {
                        Column(
                            modifier = Modifier.align(Alignment.Center),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            AppCircularProgress(
                                diameter = 26.dp,
                                color = colors.purple,
                                strokeWidth = 2.5.dp,
                            )
                            Text(
                                text = "正在加载只读预览…",
                                style = MaterialTheme.typography.bodyMedium,
                                color = colors.textSecondary,
                            )
                        }
                    }

                    state.detailError != null && detail == null -> {
                        Column(
                            modifier = Modifier
                                .align(Alignment.Center)
                                .padding(24.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            Text(
                                text = state.detailError,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.error,
                            )
                            if (state.detailError != DiscoverViewModel.UNPUBLISHED_MESSAGE) {
                                TextButton(onClick = onRetryDetail) {
                                    Text("重新加载", color = colors.purple)
                                }
                            }
                        }
                    }

                    detail != null -> {
                        LazyColumn(
                            modifier = Modifier.fillMaxSize(),
                            contentPadding = PaddingValues(AppDimens.ScreenPadding),
                            verticalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            // 1. 简介、统计与血缘标签
                            summary?.let { lib ->
                                item(key = "section_overview") {
                                    DetailOverviewCard(library = lib)
                                }
                            }

                            // 2. 知识图谱节点预览段
                            item(key = "header_graph") {
                                SectionHeader(
                                    icon = Icons.Outlined.AccountTree,
                                    title = "知识图谱预览",
                                    subtitle = "${graphNodes.size} 个节点 · ${graphEdges.size} 条关系",
                                )
                            }
                            if (previewNodes.isEmpty()) {
                                item(key = "empty_graph") {
                                    SectionEmptyHint("暂无知识图谱节点")
                                }
                            } else {
                                items(
                                    items = previewNodes,
                                    key = { "graph_${it.id}" },
                                ) { node ->
                                    PreviewGraphNodeCard(node = node)
                                }
                                if (graphNodes.size > MAX_PREVIEW_NODES) {
                                    item(key = "graph_more_hint") {
                                        Text(
                                            text = "另有 ${graphNodes.size - MAX_PREVIEW_NODES} 个节点，Fork 后可查看完整图谱",
                                            style = MaterialTheme.typography.bodyMedium,
                                            color = colors.textHint,
                                            modifier = Modifier.padding(horizontal = 4.dp),
                                        )
                                    }
                                }
                            }

                            // 3. 资料目录预览段
                            item(key = "header_kb") {
                                Spacer(Modifier.height(4.dp))
                                SectionHeader(
                                    icon = Icons.Outlined.Description,
                                    title = "资料目录预览",
                                    subtitle = "${flatKbItems.size} 项",
                                )
                            }
                            if (flatKbItems.isEmpty()) {
                                item(key = "empty_kb") {
                                    SectionEmptyHint("暂无公开资料文件")
                                }
                            } else {
                                items(
                                    items = flatKbItems,
                                    key = { "kb_${it.node.id}" },
                                ) { entry ->
                                    PreviewKbRow(entry = entry)
                                }
                            }

                            // 4. 样例题目预览段
                            item(key = "header_quiz") {
                                Spacer(Modifier.height(4.dp))
                                SectionHeader(
                                    icon = Icons.Outlined.Quiz,
                                    title = "样例题目预览",
                                    subtitle = "${sampleQuizzes.size} 道（只读去答案）",
                                )
                            }
                            if (sampleQuizzes.isEmpty()) {
                                item(key = "empty_quiz") {
                                    SectionEmptyHint("暂无样例题目")
                                }
                            } else {
                                items(
                                    items = sampleQuizzes,
                                    key = { "quiz_${it.id}" },
                                ) { quiz ->
                                    val kpLabel = quiz.knowledgePoint
                                        ?.takeIf { it.isNotBlank() }
                                        ?.let { nodeNameById[it] ?: it }
                                    PreviewQuizCard(
                                        quiz = quiz,
                                        knowledgePointLabel = kpLabel,
                                    )
                                }
                            }
                        }
                    }
                }
            }

            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(1.dp)
                    .background(colors.line),
            )

            // 底部固定 Fork / 切入操作栏
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(colors.card)
                    .padding(horizontal = AppDimens.ScreenPadding, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                state.forkError?.let { err ->
                    Text(
                        text = err,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                    )
                }

                if (state.forkedResultLibraryId != null) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.CheckCircle,
                            contentDescription = null,
                            tint = colors.success,
                            modifier = Modifier.size(16.dp),
                        )
                        Text(
                            text = "已 Fork 到我的知识库${state.forkedResultLibraryName?.let { "：$it" }.orEmpty()}",
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.success,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }

                if (forkedId != null) {
                    AppPrimaryButton(
                        text = "已 Fork · 切入并去对话",
                        onClick = { onSwitchToForkedAndChat(forkedId) },
                    )
                } else {
                    AppPrimaryButton(
                        text = "一键 Fork 到我的知识库",
                        onClick = onFork,
                        enabled = detail != null && !state.hasInFlightFork && state.detailError == null,
                        loading = state.isForkingCurrent,
                    )
                }
            }
        }
    }
}

@Composable
private fun DetailOverviewCard(library: LibrarySummaryDto) {
    val colors = AppTheme.colors
    val subjects = library.resolvedSubjects()
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.medium)
            .background(colors.page)
            .border(1.dp, colors.line, AppShapes.medium)
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        if (subjects.isNotEmpty()) {
            SubjectChipsRow(subjects = subjects)
        }

        Text(
            text = library.descriptionOrEmpty().ifBlank { "作者暂未填写知识库简介" },
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textPrimary,
        )

        if (library.isForked) {
            val originText = buildString {
                append("派生自 ")
                val owner = library.forkedFromOwnerOrEmpty()
                val name = library.forkedFromNameOrEmpty()
                if (owner.isNotBlank()) append("@$owner / ")
                append(name.ifBlank { library.forkedFrom.orEmpty() })
            }
            Row(
                modifier = Modifier
                    .clip(AppShapes.small)
                    .background(colors.soft)
                    .padding(horizontal = 10.dp, vertical = 5.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.ForkRight,
                    contentDescription = null,
                    tint = colors.purpleDeep,
                    modifier = Modifier.size(14.dp),
                )
                Text(
                    text = originText,
                    style = MaterialTheme.typography.labelMedium,
                    color = colors.purpleDeep,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            MetricPill(label = "节点", value = "${library.nodeCount}")
            MetricPill(label = "资料", value = "${library.docCount}")
            MetricPill(label = "题目", value = "${library.questionCount}")
            MetricPill(label = "Fork", value = "${library.forkCount}")
        }
    }
}

@Composable
private fun MetricPill(label: String, value: String) {
    val colors = AppTheme.colors
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        Text(
            text = value,
            style = MaterialTheme.typography.titleSmall,
            color = colors.textPrimary,
        )
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = colors.textSecondary,
        )
    }
}

@Composable
private fun SectionHeader(
    icon: ImageVector,
    title: String,
    subtitle: String,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(
            imageVector = icon,
            contentDescription = null,
            tint = colors.purple,
            modifier = Modifier.size(18.dp),
        )
        Text(
            text = title,
            style = MaterialTheme.typography.titleSmall,
            color = colors.textPrimary,
        )
        Spacer(Modifier.weight(1f))
        Text(
            text = subtitle,
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textSecondary,
        )
    }
}

@Composable
private fun SectionEmptyHint(text: String) {
    val colors = AppTheme.colors
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.small)
            .background(colors.fill)
            .padding(horizontal = 12.dp, vertical = 14.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textHint,
        )
    }
}

@Composable
private fun PreviewGraphNodeCard(node: PlazaPreviewNodeDto) {
    val colors = AppTheme.colors
    val summary = node.summary.orEmpty()
    val tags = node.tagsOrEmpty()

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.small)
            .background(colors.page)
            .border(1.dp, colors.line, AppShapes.small)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(
                text = node.name?.ifBlank { node.id } ?: node.id,
                style = MaterialTheme.typography.labelLarge,
                color = colors.textPrimary,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (node.hasSections) {
                Box(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.softFaint)
                        .padding(horizontal = 6.dp, vertical = 2.dp),
                ) {
                    Text(
                        text = "多小节",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.purpleDeep,
                    )
                }
            }
        }
        if (summary.isNotBlank()) {
            Text(
                text = summary,
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
        if (tags.isNotEmpty()) {
            Text(
                text = tags.joinToString(" · ") { "#$it" },
                style = MaterialTheme.typography.labelSmall,
                color = colors.textHint,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun PreviewKbRow(entry: FlatPreviewKbItem) {
    val colors = AppTheme.colors
    val isFolder = entry.node.type == "folder"
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(start = (entry.depth.coerceAtMost(4) * 16).dp)
            .clip(AppShapes.small)
            .background(colors.fill)
            .padding(horizontal = 12.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(
            imageVector = if (isFolder) Icons.Outlined.Folder else Icons.Outlined.Description,
            contentDescription = null,
            tint = if (isFolder) colors.purple else colors.textSecondary,
            modifier = Modifier.size(16.dp),
        )
        Text(
            text = entry.node.name,
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textPrimary,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        val fileTypeText = entry.node.fileTypeOrEmpty()
        if (!isFolder && fileTypeText.isNotBlank()) {
            Text(
                text = fileTypeText.uppercase(),
                style = MaterialTheme.typography.labelSmall,
                color = colors.textHint,
            )
        }
    }
}

@Composable
private fun PreviewQuizCard(
    quiz: PlazaPreviewQuizDto,
    knowledgePointLabel: String?,
) {
    val colors = AppTheme.colors
    val typeLabel = when (quiz.type?.lowercase()) {
        "single", "single_choice" -> "单选题"
        "multiple", "multiple_choice" -> "多选题"
        "choice" -> "选择题"
        "fill", "fill_blank" -> "填空题"
        "short", "short_answer" -> "简答题"
        "true_false", "judge" -> "判断题"
        else -> quiz.type?.takeIf { it.isNotBlank() } ?: "题目"
    }
    val diffLabel = when (quiz.difficulty?.lowercase()) {
        "easy" -> "简单"
        "medium" -> "中等"
        "hard" -> "困难"
        else -> quiz.difficulty?.takeIf { it.isNotBlank() } ?: ""
    }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.small)
            .background(colors.page)
            .border(1.dp, colors.line, AppShapes.small)
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Box(
                modifier = Modifier
                    .clip(AppShapes.extraSmall)
                    .background(colors.soft)
                    .padding(horizontal = 7.dp, vertical = 2.dp),
            ) {
                Text(
                    text = typeLabel,
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.purpleDeep,
                )
            }
            if (diffLabel.isNotBlank()) {
                Box(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.fill)
                        .padding(horizontal = 7.dp, vertical = 2.dp),
                ) {
                    Text(
                        text = diffLabel,
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.textSecondary,
                    )
                }
            }
            knowledgePointLabel?.takeIf { it.isNotBlank() }?.let { kp ->
                Text(
                    text = kp,
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.textHint,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
            }
        }

        Text(
            text = quiz.question.orEmpty().ifBlank { "（无题干内容）" },
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textPrimary,
        )

        val options = quiz.optionLabelsOrEmpty()
        if (options.isNotEmpty()) {
            Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                options.forEach { opt ->
                    Text(
                        text = opt,
                        style = MaterialTheme.typography.bodyMedium,
                        color = colors.textSecondary,
                    )
                }
            }
        }
    }
}

private const val MAX_PREVIEW_NODES = 20
