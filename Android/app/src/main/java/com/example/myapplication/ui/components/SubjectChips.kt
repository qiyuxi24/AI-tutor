package com.example.myapplication.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.myapplication.data.remote.dto.LibrarySubjectPolicy
import com.example.myapplication.data.remote.dto.SubjectAddResult
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme

/**
 * 知识库多学科标签展示行。
 *
 * - 支持限制最多展示 [maxVisible] 个芯片并自动追加 `+N` 溢出徽章；
 * - 底层使用 [FlowRow]，在窄屏或聊天窄气泡内也能自然换行且不挤压标题。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SubjectChipsRow(
    subjects: List<String>,
    modifier: Modifier = Modifier,
    maxVisible: Int = Int.MAX_VALUE,
    compact: Boolean = false,
) {
    if (subjects.isEmpty()) return
    val colors = AppTheme.colors
    val visible = if (maxVisible > 0 && subjects.size > maxVisible) {
        subjects.take(maxVisible)
    } else {
        subjects
    }
    val overflowCount = (subjects.size - visible.size).coerceAtLeast(0)
    val chipStyle = if (compact) MaterialTheme.typography.labelSmall else MaterialTheme.typography.labelMedium
    val horizontalPad = if (compact) 6.dp else 8.dp
    val verticalPad = if (compact) 2.dp else 3.dp
    val maxChipWidth = if (compact) 112.dp else 136.dp
    val gap = if (compact) 4.dp else 6.dp

    FlowRow(
        modifier = modifier,
        horizontalArrangement = Arrangement.spacedBy(gap),
        verticalArrangement = Arrangement.spacedBy(gap),
    ) {
        visible.forEach { tag ->
            Box(
                modifier = Modifier
                    .clip(AppShapes.extraSmall)
                    .background(colors.soft)
                    .padding(horizontal = horizontalPad, vertical = verticalPad),
            ) {
                Text(
                    text = tag,
                    style = chipStyle,
                    color = colors.purpleDeep,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.widthIn(max = maxChipWidth),
                )
            }
        }
        if (overflowCount > 0) {
            Box(
                modifier = Modifier
                    .clip(AppShapes.extraSmall)
                    .background(colors.fill)
                    .border(1.dp, colors.line, AppShapes.extraSmall)
                    .semantics(mergeDescendants = true) {
                        contentDescription = "还有 $overflowCount 个学科标签"
                    }
                    .padding(horizontal = horizontalPad, vertical = verticalPad),
            ) {
                Text(
                    text = "+$overflowCount",
                    style = chipStyle,
                    color = colors.textSecondary,
                    maxLines = 1,
                    softWrap = false,
                )
            }
        }
    }
}

/**
 * 知识库多学科标签编辑器（新建 / 编辑 / 发布弹窗复用）。
 *
 * - 上限 5 个标签，单标签不超过 24 字（规则统一收口在 [LibrarySubjectPolicy]）；
 * - [draft] 由外层弹窗托管，避免用户未点「添加」直接点提交时丢失草稿；
 * - 当知识库已有图谱节点学科 [nodeSubjects] 时，提供一键「导入库内学科」点击芯片（统一规范化防 >24 字幽灵芯片）。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SubjectTagEditor(
    subjects: List<String>,
    onSubjectsChange: (List<String>) -> Unit,
    draft: String,
    onDraftChange: (String) -> Unit,
    nodeSubjects: List<String> = emptyList(),
    enabled: Boolean = true,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    val focusManager = LocalFocusManager.current
    var validationHint by remember { mutableStateOf<String?>(null) }

    val canAddMore = enabled && subjects.size < LibrarySubjectPolicy.MAX_SUBJECTS
    val normalizedNodeSubjects = remember(nodeSubjects) {
        LibrarySubjectPolicy.normalizeNodeSubjects(nodeSubjects)
    }
    val importableNodeSubjects = remember(normalizedNodeSubjects, subjects) {
        normalizedNodeSubjects.filterNot { it in subjects }
    }

    val submitDraft: () -> Unit = {
        when (val res = LibrarySubjectPolicy.tryAddTag(subjects, draft)) {
            is SubjectAddResult.Added -> {
                onSubjectsChange(res.tags)
                onDraftChange("")
                validationHint = null
            }

            SubjectAddResult.Blank -> {
                validationHint = "请输入学科名称"
            }

            SubjectAddResult.TooLong -> {
                validationHint = "单个学科标签最多 ${LibrarySubjectPolicy.MAX_TAG_LENGTH} 字"
            }

            SubjectAddResult.Duplicate -> {
                validationHint = "该学科标签已添加"
            }

            SubjectAddResult.LimitReached -> {
                validationHint = "最多添加 ${LibrarySubjectPolicy.MAX_SUBJECTS} 个学科标签"
            }
        }
    }

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "学科标签（${subjects.size}/${LibrarySubjectPolicy.MAX_SUBJECTS}）",
                style = MaterialTheme.typography.labelMedium,
                color = colors.textPrimary,
                modifier = Modifier.weight(1f),
            )
            Text(
                text = "单标签 ≤${LibrarySubjectPolicy.MAX_TAG_LENGTH} 字",
                style = MaterialTheme.typography.labelSmall,
                color = colors.textHint,
            )
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            AppTextField(
                value = draft,
                onValueChange = { next ->
                    onDraftChange(next)
                    validationHint = null
                },
                label = if (canAddMore) "输入学科标签，如 数学" else "已达 5 个学科上限",
                imeAction = ImeAction.Done,
                onImeAction = {
                    if (draft.isBlank()) {
                        focusManager.clearFocus()
                    } else if (canAddMore) {
                        submitDraft()
                    }
                },
                enabled = canAddMore,
                modifier = Modifier.weight(1f),
            )
            val addEnabled = canAddMore && draft.isNotBlank()
            Box(
                modifier = Modifier
                    .height(AppDimens.ButtonHeight)
                    .clip(AppShapes.large)
                    .background(if (addEnabled) colors.soft else colors.fill)
                    .border(
                        width = 1.dp,
                        color = if (addEnabled) colors.softBorder else colors.line,
                        shape = AppShapes.large,
                    )
                    .clickable(enabled = addEnabled, role = Role.Button, onClick = submitDraft)
                    .padding(horizontal = 16.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = "添加",
                    style = MaterialTheme.typography.labelLarge,
                    color = if (addEnabled) colors.purpleDeep else colors.textHint,
                )
            }
        }

        validationHint?.let { hint ->
            Text(
                text = hint,
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.error,
            )
        }

        if (subjects.isNotEmpty()) {
            FlowRow(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                subjects.forEach { tag ->
                    Row(
                        modifier = Modifier
                            .heightIn(min = 32.dp)
                            .clip(AppShapes.extraSmall)
                            .background(colors.soft)
                            .border(1.dp, colors.softBorder, AppShapes.extraSmall)
                            .semantics(mergeDescendants = true) {
                                contentDescription = "移除学科 $tag"
                            }
                            .clickable(
                                enabled = enabled,
                                role = Role.Button,
                                onClickLabel = "移除学科 $tag",
                            ) {
                                onSubjectsChange(subjects.filterNot { it == tag })
                                validationHint = null
                            }
                            .padding(start = 10.dp, end = 8.dp, top = 6.dp, bottom = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Text(
                            text = tag,
                            style = MaterialTheme.typography.labelMedium,
                            color = colors.purpleDeep,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.widthIn(max = 180.dp),
                        )
                        Icon(
                            imageVector = Icons.Outlined.Close,
                            contentDescription = null,
                            tint = colors.purpleDeep,
                            modifier = Modifier.size(14.dp),
                        )
                    }
                }
            }
        }

        if (normalizedNodeSubjects.isNotEmpty()) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(AppShapes.small)
                    .background(colors.page)
                    .border(1.dp, colors.line, AppShapes.small)
                    .padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = "导入库内学科",
                        style = MaterialTheme.typography.labelMedium,
                        color = colors.textSecondary,
                        modifier = Modifier.weight(1f),
                    )
                    if (importableNodeSubjects.size > 1 && canAddMore) {
                        Text(
                            text = "全部导入",
                            style = MaterialTheme.typography.labelMedium,
                            color = colors.purple,
                            modifier = Modifier
                                .clip(AppShapes.extraSmall)
                                .clickable(
                                    enabled = enabled,
                                    role = Role.Button,
                                    onClickLabel = "全部导入库内学科",
                                ) {
                                    val merged = LibrarySubjectPolicy.importNodeSubjects(
                                        current = subjects,
                                        nodeSubjects = importableNodeSubjects,
                                    )
                                    onSubjectsChange(merged)
                                    if (merged.size >= LibrarySubjectPolicy.MAX_SUBJECTS) {
                                        onDraftChange("")
                                    }
                                    validationHint = null
                                }
                                .padding(horizontal = 8.dp, vertical = 6.dp),
                        )
                    }
                }

                if (importableNodeSubjects.isEmpty()) {
                    Text(
                        text = "库内图谱学科已全部加入",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.textHint,
                    )
                } else {
                    FlowRow(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        importableNodeSubjects.forEach { candidate ->
                            Row(
                                modifier = Modifier
                                    .heightIn(min = 32.dp)
                                    .clip(AppShapes.extraSmall)
                                    .background(colors.card)
                                    .border(
                                        width = 1.dp,
                                        color = if (canAddMore) colors.softBorder else colors.line,
                                        shape = AppShapes.extraSmall,
                                    )
                                    .clickable(
                                        enabled = enabled,
                                        role = Role.Button,
                                        onClickLabel = "导入学科 $candidate",
                                    ) {
                                        when (val res = LibrarySubjectPolicy.tryAddTag(subjects, candidate)) {
                                            is SubjectAddResult.Added -> {
                                                onSubjectsChange(res.tags)
                                                if (res.tags.size >= LibrarySubjectPolicy.MAX_SUBJECTS) {
                                                    onDraftChange("")
                                                }
                                                validationHint = null
                                            }

                                            SubjectAddResult.LimitReached -> {
                                                validationHint = "最多添加 ${LibrarySubjectPolicy.MAX_SUBJECTS} 个学科标签"
                                            }

                                            else -> Unit
                                        }
                                    }
                                    .padding(horizontal = 8.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(3.dp),
                            ) {
                                Icon(
                                    imageVector = Icons.Outlined.Add,
                                    contentDescription = null,
                                    tint = if (canAddMore) colors.purple else colors.textHint,
                                    modifier = Modifier.size(13.dp),
                                )
                                Text(
                                    text = candidate,
                                    style = MaterialTheme.typography.labelMedium,
                                    color = if (canAddMore) colors.textPrimary else colors.textHint,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.widthIn(max = 160.dp),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}
