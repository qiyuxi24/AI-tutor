package com.example.myapplication.ui.feature.me

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.Logout
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.AutoStories
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.ForkRight
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.PersonOutline
import androidx.compose.material.icons.outlined.Public
import androidx.compose.material.icons.outlined.PublicOff
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.myapplication.data.library.LibrarySessionState
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import com.example.myapplication.ui.components.AppCircularProgress
import com.example.myapplication.ui.components.SubjectChipsRow
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme
import kotlinx.coroutines.launch

/**
 * 「我的」页 —— 展示当前账号、「我的知识库」切换列表与安全退出登录。
 *
 * 外层使用可滚动 [LazyColumn]，确保拥有 5+ 个自有与协作知识库时依然流畅滚动，
 * 底部「退出登录」始终可达。
 */
@Composable
fun MeScreen(
    userName: String = "",
    libraryState: LibrarySessionState = LibrarySessionState(),
    onSelectLibrary: (String) -> Unit = {},
    onOpenLibraryGroup: (String) -> Unit = {},
    onCreateLibrary: suspend (name: String, subjects: List<String>, description: String) -> String? = { _, _, _ -> null },
    onUpdateLibrary: suspend (libraryId: String, name: String, subjects: List<String>, description: String) -> String? = { _, _, _, _ -> null },
    onPublishLibrary: suspend (libraryId: String, subjects: List<String>, description: String) -> String? = { _, _, _ -> null },
    onUnpublishLibrary: suspend (libraryId: String) -> String? = { null },
    collabGroupError: String? = null,
    onDismissCollabGroupError: () -> Unit = {},
    onRefreshLibraries: () -> Unit = {},
    onLogout: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    val scope = rememberCoroutineScope()
    var confirmLogout by remember { mutableStateOf(false) }
    var showCreateSheet by remember { mutableStateOf(false) }
    var editingLibrary by remember { mutableStateOf<LibrarySummaryDto?>(null) }
    var publishingLibrary by remember { mutableStateOf<LibrarySummaryDto?>(null) }
    var unpublishingLibrary by remember { mutableStateOf<LibrarySummaryDto?>(null) }
    var isUnpublishing by remember { mutableStateOf(false) }
    var statusNotice by remember { mutableStateOf<String?>(null) }
    var actionError by remember { mutableStateOf<String?>(null) }

    LazyColumn(
        modifier = modifier
            .fillMaxSize()
            .background(colors.page)
            .statusBarsPadding(),
        contentPadding = PaddingValues(AppDimens.ScreenPadding),
        verticalArrangement = Arrangement.spacedBy(AppDimens.CardGap),
    ) {
        item(key = "me_title") {
            Text(
                text = "我的",
                style = MaterialTheme.typography.headlineSmall,
                color = colors.textPrimary,
            )
        }

        // 账号卡片
        item(key = "me_account") {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(AppShapes.medium)
                    .background(colors.card)
                    .border(1.dp, colors.line, AppShapes.medium)
                    .padding(16.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Box(
                    modifier = Modifier
                        .size(44.dp)
                        .clip(CircleShape)
                        .background(colors.soft),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        imageVector = Icons.Outlined.PersonOutline,
                        contentDescription = null,
                        tint = colors.purple,
                        modifier = Modifier.size(22.dp),
                    )
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = userName.ifBlank { "AI Tutor 用户" },
                        style = MaterialTheme.typography.titleMedium,
                        color = colors.textPrimary,
                    )
                    Text(
                        text = libraryState.activeLibrary?.name?.let { "当前知识库：$it" }
                            ?: "学习画像、模型配置等设置即将接入",
                        style = MaterialTheme.typography.bodyMedium,
                        color = colors.textSecondary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }

        // 「我的知识库」区块标题
        item(key = "me_libraries_header") {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(top = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.AutoStories,
                    contentDescription = null,
                    tint = colors.purple,
                    modifier = Modifier.size(18.dp),
                )
                Text(
                    text = "我的知识库",
                    style = MaterialTheme.typography.titleMedium,
                    color = colors.textPrimary,
                )
                Text(
                    text = "${libraryState.libraries.size}",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                )
                Spacer(Modifier.weight(1f))
                Row(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.soft)
                        .border(1.dp, colors.softBorder, AppShapes.extraSmall)
                        .clickable(role = Role.Button) {
                            statusNotice = null
                            actionError = null
                            showCreateSheet = true
                        }
                        .padding(horizontal = 10.dp, vertical = 5.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(3.dp),
                ) {
                    Icon(
                        imageVector = Icons.Outlined.Add,
                        contentDescription = null,
                        tint = colors.purpleDeep,
                        modifier = Modifier.size(14.dp),
                    )
                    Text(
                        text = "新建",
                        style = MaterialTheme.typography.labelMedium,
                        color = colors.purpleDeep,
                    )
                }
                IconButton(
                    onClick = onRefreshLibraries,
                    enabled = !libraryState.isLoading,
                    modifier = Modifier.size(32.dp),
                ) {
                    if (libraryState.isLoading) {
                        AppCircularProgress(
                            diameter = 16.dp,
                            color = colors.purple,
                            strokeWidth = 2.dp,
                        )
                    } else {
                        Icon(
                            imageVector = Icons.Outlined.Refresh,
                            contentDescription = "刷新我的知识库",
                            tint = colors.textSecondary,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
            }
        }

        if (statusNotice != null) {
            item(key = "me_status_notice") {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(AppShapes.small)
                        .background(colors.soft)
                        .border(1.dp, colors.softBorder, AppShapes.small)
                        .padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = statusNotice.orEmpty(),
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
                            .clickable(role = Role.Button) { statusNotice = null },
                    )
                }
            }
        }

        if (actionError != null) {
            item(key = "me_action_error") {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(AppShapes.small)
                        .background(colors.card)
                        .border(1.dp, MaterialTheme.colorScheme.error, AppShapes.small)
                        .padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = actionError.orEmpty(),
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.weight(1f),
                    )
                    Icon(
                        imageVector = Icons.Outlined.Close,
                        contentDescription = "关闭错误提示",
                        tint = MaterialTheme.colorScheme.error,
                        modifier = Modifier
                            .size(16.dp)
                            .clickable(role = Role.Button) { actionError = null },
                    )
                }
            }
        }

        if (collabGroupError != null) {
            item(key = "me_collab_group_error") {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(AppShapes.small)
                        .background(colors.card)
                        .border(1.dp, MaterialTheme.colorScheme.error, AppShapes.small)
                        .padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = collabGroupError,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.weight(1f),
                    )
                    Icon(
                        imageVector = Icons.Outlined.Close,
                        contentDescription = "关闭提示",
                        tint = MaterialTheme.colorScheme.error,
                        modifier = Modifier
                            .size(16.dp)
                            .clickable(role = Role.Button, onClick = onDismissCollabGroupError),
                    )
                }
            }
        }

        if (libraryState.error != null) {
            item(key = "me_libraries_error") {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(AppShapes.small)
                        .background(colors.card)
                        .border(1.dp, colors.line, AppShapes.small)
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = libraryState.error,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(onClick = onRefreshLibraries) {
                        Text("重试", color = colors.purple)
                    }
                }
            }
        }

        if (libraryState.libraries.isEmpty() && !libraryState.isLoading) {
            item(key = "me_libraries_empty") {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(AppShapes.medium)
                        .background(colors.card)
                        .border(1.dp, colors.line, AppShapes.medium)
                        .padding(20.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        text = "暂无知识库，去「发现」广场看看吧",
                        style = MaterialTheme.typography.bodyMedium,
                        color = colors.textHint,
                    )
                }
            }
        } else {
            items(
                items = libraryState.libraries,
                key = { "my_lib_${it.id}" },
            ) { lib ->
                MyLibraryCard(
                    library = lib,
                    isActive = lib.id == libraryState.activeLibraryId,
                    onClick = { onSelectLibrary(lib.id) },
                    onEdit = {
                        statusNotice = null
                        actionError = null
                        editingLibrary = lib
                    },
                    onPublish = {
                        statusNotice = null
                        actionError = null
                        publishingLibrary = lib
                    },
                    onUnpublish = {
                        statusNotice = null
                        actionError = null
                        unpublishingLibrary = lib
                    },
                    onOpenCollabGroup = { onOpenLibraryGroup(lib.id) },
                )
            }
        }

        // 退出登录
        item(key = "me_logout") {
            Spacer(Modifier.height(4.dp))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(AppShapes.medium)
                    .background(colors.card)
                    .border(1.dp, colors.line, AppShapes.medium)
                    .clickable(role = Role.Button) { confirmLogout = true }
                    .padding(horizontal = 16.dp, vertical = 14.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Icon(
                    imageVector = Icons.AutoMirrored.Outlined.Logout,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.error,
                    modifier = Modifier.size(20.dp),
                )
                Text(
                    text = "退出登录",
                    style = MaterialTheme.typography.titleSmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }
        }
    }

    if (confirmLogout) {
        AlertDialog(
            onDismissRequest = { confirmLogout = false },
            containerColor = colors.card,
            title = { Text("退出登录", style = MaterialTheme.typography.titleMedium) },
            text = {
                Text(
                    text = "确定退出当前账号「${userName.ifBlank { "当前用户" }}」吗？",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmLogout = false
                        onLogout()
                    },
                ) {
                    Text("退出登录", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = {
                TextButton(onClick = { confirmLogout = false }) {
                    Text("取消", color = colors.textSecondary)
                }
            },
        )
    }

    if (showCreateSheet) {
        CreateLibrarySheet(
            onSubmit = onCreateLibrary,
            onSuccess = { notice ->
                showCreateSheet = false
                statusNotice = notice
            },
            onDismiss = { showCreateSheet = false },
        )
    }

    editingLibrary?.let { lib ->
        EditLibrarySheet(
            library = lib,
            onSubmit = onUpdateLibrary,
            onSuccess = { notice ->
                editingLibrary = null
                statusNotice = notice
            },
            onDismiss = { editingLibrary = null },
        )
    }

    publishingLibrary?.let { lib ->
        PublishLibrarySheet(
            library = lib,
            onSubmit = onPublishLibrary,
            onSuccess = { notice ->
                publishingLibrary = null
                statusNotice = notice
            },
            onDismiss = { publishingLibrary = null },
        )
    }

    unpublishingLibrary?.let { lib ->
        AlertDialog(
            onDismissRequest = { if (!isUnpublishing) unpublishingLibrary = null },
            containerColor = colors.card,
            title = { Text("撤回公开", style = MaterialTheme.typography.titleMedium) },
            text = {
                Text(
                    text = "确定将「${lib.name.ifBlank { "该知识库" }}」从广场撤回为私密吗？他人已 Fork 的副本不受影响。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                )
            },
            confirmButton = {
                TextButton(
                    enabled = !isUnpublishing,
                    onClick = {
                        scope.launch {
                            isUnpublishing = true
                            try {
                                val err = onUnpublishLibrary(lib.id)
                                unpublishingLibrary = null
                                if (err == null) {
                                    statusNotice = "已将「${lib.name.ifBlank { "知识库" }}」撤回为私密"
                                } else {
                                    actionError = err
                                }
                            } finally {
                                isUnpublishing = false
                            }
                        }
                    },
                ) {
                    Text(
                        text = if (isUnpublishing) "撤回中…" else "确认撤回",
                        color = MaterialTheme.colorScheme.error,
                    )
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !isUnpublishing,
                    onClick = { unpublishingLibrary = null },
                ) {
                    Text("取消", color = colors.textSecondary)
                }
            },
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun MyLibraryCard(
    library: LibrarySummaryDto,
    isActive: Boolean,
    onClick: () -> Unit,
    onEdit: () -> Unit,
    onPublish: () -> Unit,
    onUnpublish: () -> Unit,
    onOpenCollabGroup: () -> Unit,
) {
    val colors = AppTheme.colors
    val subjects = library.resolvedSubjects()
    val roleLabel = when (library.myRole) {
        "owner" -> "所有者"
        "editor" -> "协作编辑"
        "viewer" -> "协作只读"
        else -> null
    }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.medium)
            .background(if (isActive) colors.softFaint else colors.card)
            .border(
                width = if (isActive) 1.5.dp else 1.dp,
                color = if (isActive) colors.purple else colors.line,
                shape = AppShapes.medium,
            )
            .clickable(role = Role.Button, onClick = onClick)
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(7.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(
                text = library.name.ifBlank { "未命名知识库" },
                style = MaterialTheme.typography.titleSmall,
                color = if (isActive) colors.purpleDeep else colors.textPrimary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (library.isPublic) {
                Box(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.success.copy(alpha = 0.12f))
                        .padding(horizontal = 6.dp, vertical = 2.dp),
                ) {
                    Text(
                        text = "公开",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.success,
                    )
                }
            }
            if (roleLabel != null) {
                Box(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(if (library.isOwned) colors.soft else colors.fill)
                        .padding(horizontal = 7.dp, vertical = 2.dp),
                ) {
                    Text(
                        text = roleLabel,
                        style = MaterialTheme.typography.labelSmall,
                        color = if (library.isOwned) colors.purpleDeep else colors.textSecondary,
                    )
                }
            }
            if (isActive) {
                Icon(
                    imageVector = Icons.Outlined.CheckCircle,
                    contentDescription = "当前激活知识库",
                    tint = colors.purple,
                    modifier = Modifier.size(18.dp),
                )
            }
        }

        if (subjects.isNotEmpty()) {
            SubjectChipsRow(
                subjects = subjects,
                maxVisible = 3,
                compact = true,
            )
        }

        if (library.isForked) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(3.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.ForkRight,
                    contentDescription = null,
                    tint = colors.textHint,
                    modifier = Modifier.size(13.dp),
                )
                Text(
                    text = "Fork 自 ${library.forkedFromNameOrEmpty().ifBlank { library.forkedFromOwnerOrEmpty() }}",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textHint,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }

        Text(
            text = "${library.nodeCount} 节点 · ${library.docCount} 资料 · ${library.questionCount} 题",
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textSecondary,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )

        FlowRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            if (library.isOwned) {
                CardActionChip(
                    icon = Icons.Outlined.Edit,
                    label = "编辑",
                    highlighted = false,
                    onClick = onEdit,
                )
                if (library.isPublic) {
                    CardActionChip(
                        icon = Icons.Outlined.PublicOff,
                        label = "撤回公开",
                        highlighted = false,
                        onClick = onUnpublish,
                    )
                } else {
                    CardActionChip(
                        icon = Icons.Outlined.Public,
                        label = "发布到广场",
                        highlighted = true,
                        onClick = onPublish,
                    )
                }
            }
            val isSharedCollab = library.memberCount > 1 || !library.isOwned
            CardActionChip(
                icon = Icons.Outlined.Forum,
                label = if (isSharedCollab) "进入协作群聊" else "协作群聊",
                highlighted = isSharedCollab,
                onClick = onOpenCollabGroup,
            )
        }
    }
}

@Composable
private fun CardActionChip(
    icon: ImageVector,
    label: String,
    highlighted: Boolean,
    onClick: () -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier
            .clip(AppShapes.extraSmall)
            .background(if (highlighted) colors.soft else colors.fill)
            .border(
                width = 1.dp,
                color = if (highlighted) colors.softBorder else colors.line,
                shape = AppShapes.extraSmall,
            )
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 9.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Icon(
            imageVector = icon,
            contentDescription = null,
            tint = if (highlighted) colors.purpleDeep else colors.textSecondary,
            modifier = Modifier.size(13.dp),
        )
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = if (highlighted) colors.purpleDeep else colors.textSecondary,
            maxLines = 1,
        )
    }
}
