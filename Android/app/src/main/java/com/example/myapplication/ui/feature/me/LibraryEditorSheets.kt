package com.example.myapplication.ui.feature.me

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.myapplication.data.remote.dto.LibrarySubjectPolicy
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import com.example.myapplication.data.remote.dto.SubjectAddResult
import com.example.myapplication.ui.components.AppPrimaryButton
import com.example.myapplication.ui.components.AppTextField
import com.example.myapplication.ui.components.SubjectTagEditor
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme
import kotlinx.coroutines.launch

private const val MAX_LIBRARY_NAME_LENGTH = 100
private const val MAX_LIBRARY_DESCRIPTION_LENGTH = 1000

private sealed interface DraftCommitResult {
    data class Ready(val subjects: List<String>, val clearDraft: Boolean) : DraftCommitResult
    data class Blocked(val message: String) : DraftCommitResult
}

private fun resolveDraftBeforeSubmit(
    subjects: List<String>,
    draft: String,
): DraftCommitResult {
    if (draft.isBlank()) {
        return DraftCommitResult.Ready(subjects, clearDraft = false)
    }
    return when (val res = LibrarySubjectPolicy.tryAddTag(subjects, draft)) {
        is SubjectAddResult.Added -> DraftCommitResult.Ready(res.tags, clearDraft = true)
        SubjectAddResult.Duplicate,
        SubjectAddResult.Blank,
        -> DraftCommitResult.Ready(subjects, clearDraft = true)

        SubjectAddResult.TooLong -> DraftCommitResult.Blocked(
            "单个学科标签最多 ${LibrarySubjectPolicy.MAX_TAG_LENGTH} 字",
        )

        SubjectAddResult.LimitReached -> DraftCommitResult.Blocked(
            "最多添加 ${LibrarySubjectPolicy.MAX_SUBJECTS} 个学科标签",
        )
    }
}

/**
 * 新建知识库 BottomSheet（支持最多 5 个多学科标签编辑）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun CreateLibrarySheet(
    onSubmit: suspend (name: String, subjects: List<String>, description: String) -> String?,
    onSuccess: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    val focusManager = LocalFocusManager.current
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val scope = rememberCoroutineScope()

    var name by remember { mutableStateOf("") }
    var subjects by remember { mutableStateOf<List<String>>(emptyList()) }
    var subjectDraft by remember { mutableStateOf("") }
    var description by remember { mutableStateOf("") }
    var isSubmitting by remember { mutableStateOf(false) }
    var errorMessage by remember { mutableStateOf<String?>(null) }

    ModalBottomSheet(
        onDismissRequest = { if (!isSubmitting) onDismiss() },
        sheetState = sheetState,
        containerColor = colors.card,
        contentColor = colors.textPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .imePadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = AppDimens.ScreenPadding, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            SheetHeaderRow(
                title = "新建知识库",
                onDismiss = { if (!isSubmitting) onDismiss() },
            )

            AppTextField(
                value = name,
                onValueChange = {
                    name = it
                    errorMessage = null
                },
                label = "知识库名称（1–100 字）",
                imeAction = ImeAction.Next,
                onImeAction = { focusManager.moveFocus(FocusDirection.Down) },
                enabled = !isSubmitting,
            )

            SubjectTagEditor(
                subjects = subjects,
                onSubjectsChange = {
                    subjects = it
                    errorMessage = null
                },
                draft = subjectDraft,
                onDraftChange = {
                    subjectDraft = it
                    errorMessage = null
                },
                enabled = !isSubmitting,
            )

            LibraryDescriptionField(
                value = description,
                onValueChange = {
                    description = it
                    errorMessage = null
                },
                placeholder = "知识库简介（可选）",
                enabled = !isSubmitting,
            )

            errorMessage?.let { err ->
                Text(
                    text = err,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.error,
                )
            }

            AppPrimaryButton(
                text = "创建知识库",
                enabled = name.trim().isNotEmpty() && !isSubmitting,
                loading = isSubmitting,
                onClick = {
                    val cleanName = name.trim()
                    val cleanDesc = description.trim()
                    if (cleanName.isEmpty()) {
                        errorMessage = "知识库名称不能为空"
                        return@AppPrimaryButton
                    }
                    if (cleanName.length > MAX_LIBRARY_NAME_LENGTH) {
                        errorMessage = "知识库名称不能超过 $MAX_LIBRARY_NAME_LENGTH 字"
                        return@AppPrimaryButton
                    }
                    if (cleanDesc.length > MAX_LIBRARY_DESCRIPTION_LENGTH) {
                        errorMessage = "知识库简介不能超过 $MAX_LIBRARY_DESCRIPTION_LENGTH 字"
                        return@AppPrimaryButton
                    }
                    val finalSubjects = when (val committed = resolveDraftBeforeSubmit(subjects, subjectDraft)) {
                        is DraftCommitResult.Ready -> {
                            subjects = committed.subjects
                            if (committed.clearDraft) subjectDraft = ""
                            committed.subjects
                        }

                        is DraftCommitResult.Blocked -> {
                            errorMessage = committed.message
                            return@AppPrimaryButton
                        }
                    }
                    scope.launch {
                        isSubmitting = true
                        errorMessage = null
                        try {
                            val err = onSubmit(cleanName, finalSubjects, cleanDesc)
                            if (err == null) {
                                onSuccess("已创建知识库「$cleanName」")
                            } else {
                                errorMessage = err
                            }
                        } finally {
                            isSubmitting = false
                        }
                    }
                },
            )
            Spacer(Modifier.height(8.dp))
        }
    }
}

/**
 * 编辑自有知识库 BottomSheet（支持多学科标签增删与「导入库内学科」一键导入）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun EditLibrarySheet(
    library: LibrarySummaryDto,
    onSubmit: suspend (libraryId: String, name: String, subjects: List<String>, description: String) -> String?,
    onSuccess: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    val focusManager = LocalFocusManager.current
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val scope = rememberCoroutineScope()

    var name by remember(library.id) { mutableStateOf(library.name) }
    var subjects by remember(library.id) { mutableStateOf(library.resolvedSubjects()) }
    var subjectDraft by remember(library.id) { mutableStateOf("") }
    var description by remember(library.id) { mutableStateOf(library.descriptionOrEmpty()) }
    var isSubmitting by remember(library.id) { mutableStateOf(false) }
    var errorMessage by remember(library.id) { mutableStateOf<String?>(null) }

    ModalBottomSheet(
        onDismissRequest = { if (!isSubmitting) onDismiss() },
        sheetState = sheetState,
        containerColor = colors.card,
        contentColor = colors.textPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .imePadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = AppDimens.ScreenPadding, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            SheetHeaderRow(
                title = "编辑知识库",
                onDismiss = { if (!isSubmitting) onDismiss() },
            )

            AppTextField(
                value = name,
                onValueChange = {
                    name = it
                    errorMessage = null
                },
                label = "知识库名称（1–100 字）",
                imeAction = ImeAction.Next,
                onImeAction = { focusManager.moveFocus(FocusDirection.Down) },
                enabled = !isSubmitting,
            )

            SubjectTagEditor(
                subjects = subjects,
                onSubjectsChange = {
                    subjects = it
                    errorMessage = null
                },
                draft = subjectDraft,
                onDraftChange = {
                    subjectDraft = it
                    errorMessage = null
                },
                nodeSubjects = library.resolvedNodeSubjects(),
                enabled = !isSubmitting,
            )

            LibraryDescriptionField(
                value = description,
                onValueChange = {
                    description = it
                    errorMessage = null
                },
                placeholder = "知识库简介（可选）",
                enabled = !isSubmitting,
            )

            errorMessage?.let { err ->
                Text(
                    text = err,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.error,
                )
            }

            AppPrimaryButton(
                text = "保存修改",
                enabled = name.trim().isNotEmpty() && !isSubmitting,
                loading = isSubmitting,
                onClick = {
                    val cleanName = name.trim()
                    val cleanDesc = description.trim()
                    if (cleanName.isEmpty()) {
                        errorMessage = "知识库名称不能为空"
                        return@AppPrimaryButton
                    }
                    if (cleanName.length > MAX_LIBRARY_NAME_LENGTH) {
                        errorMessage = "知识库名称不能超过 $MAX_LIBRARY_NAME_LENGTH 字"
                        return@AppPrimaryButton
                    }
                    if (cleanDesc.length > MAX_LIBRARY_DESCRIPTION_LENGTH) {
                        errorMessage = "知识库简介不能超过 $MAX_LIBRARY_DESCRIPTION_LENGTH 字"
                        return@AppPrimaryButton
                    }
                    val finalSubjects = when (val committed = resolveDraftBeforeSubmit(subjects, subjectDraft)) {
                        is DraftCommitResult.Ready -> {
                            subjects = committed.subjects
                            if (committed.clearDraft) subjectDraft = ""
                            committed.subjects
                        }

                        is DraftCommitResult.Blocked -> {
                            errorMessage = committed.message
                            return@AppPrimaryButton
                        }
                    }
                    scope.launch {
                        isSubmitting = true
                        errorMessage = null
                        try {
                            val err = onSubmit(library.id, cleanName, finalSubjects, cleanDesc)
                            if (err == null) {
                                onSuccess("已保存「$cleanName」的修改")
                            } else {
                                errorMessage = err
                            }
                        } finally {
                            isSubmitting = false
                        }
                    }
                },
            )
            Spacer(Modifier.height(8.dp))
        }
    }
}

/**
 * 发布知识库到公开广场 BottomSheet（支持补充多学科标签与「导入库内学科」一键导入）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun PublishLibrarySheet(
    library: LibrarySummaryDto,
    onSubmit: suspend (libraryId: String, subjects: List<String>, description: String) -> String?,
    onSuccess: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val scope = rememberCoroutineScope()

    var subjects by remember(library.id) { mutableStateOf(library.resolvedSubjects()) }
    var subjectDraft by remember(library.id) { mutableStateOf("") }
    var description by remember(library.id) { mutableStateOf(library.descriptionOrEmpty()) }
    var isSubmitting by remember(library.id) { mutableStateOf(false) }
    var errorMessage by remember(library.id) { mutableStateOf<String?>(null) }

    ModalBottomSheet(
        onDismissRequest = { if (!isSubmitting) onDismiss() },
        sheetState = sheetState,
        containerColor = colors.card,
        contentColor = colors.textPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .imePadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = AppDimens.ScreenPadding, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            SheetHeaderRow(
                title = "发布到知识库广场",
                onDismiss = { if (!isSubmitting) onDismiss() },
            )

            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(AppShapes.small)
                    .background(colors.softFaint)
                    .border(1.dp, colors.softBorder, AppShapes.small)
                    .padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(3.dp),
            ) {
                Text(
                    text = library.name.ifBlank { "未命名知识库" },
                    style = MaterialTheme.typography.titleSmall,
                    color = colors.purpleDeep,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    text = "公开后其他用户可在「发现」广场按学科筛选、只读预览并一键 Fork。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                )
            }

            SubjectTagEditor(
                subjects = subjects,
                onSubjectsChange = {
                    subjects = it
                    errorMessage = null
                },
                draft = subjectDraft,
                onDraftChange = {
                    subjectDraft = it
                    errorMessage = null
                },
                nodeSubjects = library.resolvedNodeSubjects(),
                enabled = !isSubmitting,
            )

            LibraryDescriptionField(
                value = description,
                onValueChange = {
                    description = it
                    errorMessage = null
                },
                placeholder = "补充广场简介，帮助他人快速了解内容（可选）",
                enabled = !isSubmitting,
            )

            errorMessage?.let { err ->
                Text(
                    text = err,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.error,
                )
            }

            AppPrimaryButton(
                text = "确认发布到广场",
                enabled = !isSubmitting,
                loading = isSubmitting,
                onClick = {
                    val cleanDesc = description.trim()
                    if (cleanDesc.length > MAX_LIBRARY_DESCRIPTION_LENGTH) {
                        errorMessage = "知识库简介不能超过 $MAX_LIBRARY_DESCRIPTION_LENGTH 字"
                        return@AppPrimaryButton
                    }
                    val finalSubjects = when (val committed = resolveDraftBeforeSubmit(subjects, subjectDraft)) {
                        is DraftCommitResult.Ready -> {
                            subjects = committed.subjects
                            if (committed.clearDraft) subjectDraft = ""
                            committed.subjects
                        }

                        is DraftCommitResult.Blocked -> {
                            errorMessage = committed.message
                            return@AppPrimaryButton
                        }
                    }
                    scope.launch {
                        isSubmitting = true
                        errorMessage = null
                        try {
                            val err = onSubmit(library.id, finalSubjects, cleanDesc)
                            if (err == null) {
                                onSuccess("已将「${library.name.ifBlank { "知识库" }}」发布到广场")
                            } else {
                                errorMessage = err
                            }
                        } finally {
                            isSubmitting = false
                        }
                    }
                },
            )
            Spacer(Modifier.height(8.dp))
        }
    }
}

@Composable
private fun SheetHeaderRow(
    title: String,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text = title,
            style = MaterialTheme.typography.titleMedium,
            color = colors.textPrimary,
            modifier = Modifier.weight(1f),
        )
        IconButton(onClick = onDismiss) {
            Icon(
                imageVector = Icons.Outlined.Close,
                contentDescription = "关闭",
                tint = colors.textSecondary,
            )
        }
    }
}

@Composable
private fun LibraryDescriptionField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    enabled: Boolean,
) {
    val colors = AppTheme.colors
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(
            text = "知识库简介",
            style = MaterialTheme.typography.labelMedium,
            color = colors.textPrimary,
        )
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 84.dp)
                .clip(AppShapes.large)
                .background(colors.inputBg)
                .border(1.dp, colors.inputBorder, AppShapes.large)
                .padding(horizontal = AppDimens.CardInner, vertical = 12.dp),
            contentAlignment = Alignment.TopStart,
        ) {
            BasicTextField(
                value = value,
                onValueChange = onValueChange,
                enabled = enabled,
                maxLines = 4,
                textStyle = MaterialTheme.typography.bodyLarge.copy(color = colors.textPrimary),
                cursorBrush = SolidColor(colors.purple),
                modifier = Modifier
                    .fillMaxWidth()
                    .semantics { contentDescription = "知识库简介" },
                decorationBox = { inner ->
                    if (value.isEmpty()) {
                        Text(
                            text = placeholder,
                            style = MaterialTheme.typography.bodyLarge,
                            color = colors.textHint,
                        )
                    }
                    inner()
                },
            )
        }
    }
}
