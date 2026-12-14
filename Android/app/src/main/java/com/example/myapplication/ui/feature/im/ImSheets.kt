package com.example.myapplication.ui.feature.im

import android.graphics.Bitmap
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.rememberTransformableState
import androidx.compose.foundation.gestures.transformable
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AccountTree
import androidx.compose.material.icons.outlined.AutoStories
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material.icons.outlined.PersonAdd
import androidx.compose.material.icons.outlined.PersonRemove
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.example.myapplication.data.im.ImImageDecoder
import com.example.myapplication.data.im.ImRepository
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.dto.ImConversationDto
import com.example.myapplication.data.remote.dto.ImFriendDto
import com.example.myapplication.data.remote.dto.ImGraphNodeSummaryDto
import com.example.myapplication.data.remote.dto.ImMemberDto
import com.example.myapplication.data.remote.dto.ImNodeCardPayload
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import com.example.myapplication.ui.components.AppCircularProgress
import com.example.myapplication.ui.components.AppPrimaryButton
import com.example.myapplication.ui.components.AppTextField
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * 陌生人隐私拦截提示框（`E-IM-003` / `E-IM-004`）：列出被拦截用户并提供一键「发送好友申请」。
 */
@Composable
fun ImPrivacyBlockDialog(
    prompt: ImPrivacyBlockPrompt,
    onSendFriendRequest: (userId: Long, username: String) -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = colors.card,
        title = {
            Text(
                text = "对方已开启隐私保护",
                style = MaterialTheme.typography.titleMedium,
                color = colors.textPrimary,
            )
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(
                    text = prompt.message,
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                )
                if (prompt.blockedUsers.isNotEmpty()) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        prompt.blockedUsers.forEach { user ->
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(AppShapes.small)
                                    .background(colors.page)
                                    .border(1.dp, colors.line, AppShapes.small)
                                    .padding(horizontal = 12.dp, vertical = 8.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Text(
                                    text = user.usernameOrFallback,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = colors.textPrimary,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                Box(
                                    modifier = Modifier
                                        .clip(AppShapes.extraSmall)
                                        .background(colors.soft)
                                        .clickable(role = Role.Button) {
                                            onSendFriendRequest(user.userId, user.usernameOrFallback)
                                        }
                                        .padding(horizontal = 10.dp, vertical = 5.dp),
                                ) {
                                    Text(
                                        text = "发送好友申请",
                                        style = MaterialTheme.typography.labelMedium,
                                        color = colors.purpleDeep,
                                    )
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) {
                Text("知道了", color = colors.purple)
            }
        },
    )
}

/**
 * 发起私聊 / 创建学习群 BottomSheet。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ImNewChatOrGroupSheet(
    friends: List<ImFriendDto>,
    isSubmitting: Boolean,
    errorMessage: String?,
    onOpenDmByUsername: (String) -> Unit,
    onOpenDmByUserId: (Long) -> Unit,
    onCreateGroup: (name: String, memberIds: List<Long>, memberUsernames: List<String>) -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var createGroupMode by remember { mutableStateOf(false) }
    var dmUsername by remember { mutableStateOf("") }
    var groupName by remember { mutableStateOf("") }
    var extraUsernames by remember { mutableStateOf("") }
    var selectedFriendIds by remember { mutableStateOf<Set<Long>>(emptySet()) }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = colors.card,
        contentColor = colors.textPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .padding(horizontal = AppDimens.ScreenPadding, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.fill)
                        .padding(3.dp),
                ) {
                    SheetModeChip("发起私聊", !createGroupMode) { createGroupMode = false }
                    SheetModeChip("创建群聊", createGroupMode) { createGroupMode = true }
                }
                Spacer(Modifier.weight(1f))
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Outlined.Close, contentDescription = "关闭", tint = colors.textSecondary)
                }
            }

            if (!errorMessage.isNullOrBlank()) {
                Text(
                    text = errorMessage,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.error,
                )
            }

            if (!createGroupMode) {
                AppTextField(
                    value = dmUsername,
                    onValueChange = { dmUsername = it },
                    label = "输入对方用户名（支持直接开聊）",
                    onImeAction = {
                        if (dmUsername.isNotBlank()) onOpenDmByUsername(dmUsername.trim())
                    },
                )
                AppPrimaryButton(
                    text = "发起私聊",
                    enabled = dmUsername.isNotBlank(),
                    onClick = { onOpenDmByUsername(dmUsername.trim()) },
                )
                if (friends.isNotEmpty()) {
                    Text(
                        text = "或从好友中选择",
                        style = MaterialTheme.typography.labelMedium,
                        color = colors.textSecondary,
                    )
                    LazyColumn(
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(180.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        items(friends, key = { "dm_f_${it.userId}" }) { f ->
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(AppShapes.small)
                                    .background(colors.page)
                                    .clickable(role = Role.Button) { onOpenDmByUserId(f.userId) }
                                    .padding(horizontal = 12.dp, vertical = 10.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    text = f.usernameOrFallback,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = colors.textPrimary,
                                    modifier = Modifier.weight(1f),
                                )
                                Text(
                                    text = "私聊",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = colors.purpleDeep,
                                )
                            }
                        }
                    }
                }
            } else {
                AppTextField(
                    value = groupName,
                    onValueChange = { groupName = it },
                    label = "群聊名称（1–40 字）",
                )
                AppTextField(
                    value = extraUsernames,
                    onValueChange = { extraUsernames = it },
                    label = "按用户名邀请（可选，逗号分隔）",
                )
                if (friends.isNotEmpty()) {
                    Text(
                        text = "勾选邀请好友（已选 ${selectedFriendIds.size} 人）",
                        style = MaterialTheme.typography.labelMedium,
                        color = colors.textSecondary,
                    )
                    LazyColumn(
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(160.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        items(friends, key = { "grp_f_${it.userId}" }) { f ->
                            val picked = f.userId in selectedFriendIds
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(AppShapes.small)
                                    .background(if (picked) colors.softFaint else colors.page)
                                    .border(
                                        1.dp,
                                        if (picked) colors.purple else colors.line,
                                        AppShapes.small,
                                    )
                                    .clickable(role = Role.Checkbox) {
                                        selectedFriendIds = if (picked) {
                                            selectedFriendIds - f.userId
                                        } else {
                                            selectedFriendIds + f.userId
                                        }
                                    }
                                    .padding(horizontal = 12.dp, vertical = 9.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    text = f.usernameOrFallback,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = colors.textPrimary,
                                    modifier = Modifier.weight(1f),
                                )
                                if (picked) {
                                    Icon(
                                        imageVector = Icons.Outlined.Check,
                                        contentDescription = null,
                                        tint = colors.purple,
                                        modifier = Modifier.size(18.dp),
                                    )
                                }
                            }
                        }
                    }
                }
                AppPrimaryButton(
                    text = "创建群聊",
                    enabled = groupName.isNotBlank() && !isSubmitting,
                    loading = isSubmitting,
                    onClick = {
                        val names = extraUsernames
                            .split(",", "，", " ")
                            .map { it.trim() }
                            .filter { it.isNotEmpty() }
                        onCreateGroup(groupName.trim(), selectedFriendIds.toList(), names)
                    },
                )
            }
            Spacer(Modifier.height(8.dp))
        }
    }
}

@Composable
private fun SheetModeChip(label: String, selected: Boolean, onClick: () -> Unit) {
    val colors = AppTheme.colors
    Box(
        modifier = Modifier
            .clip(AppShapes.extraSmall)
            .background(if (selected) colors.card else colors.fill)
            .clickable(role = Role.Tab, onClick = onClick)
            .padding(horizontal = 14.dp, vertical = 6.dp),
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelMedium,
            color = if (selected) colors.purpleDeep else colors.textSecondary,
        )
    }
}

/**
 * 群信息与成员管理 BottomSheet（自建群支持改名/拉人/踢人/退群/解散；协作群只读展示实时成员）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ImGroupInfoSheet(
    conversation: ImConversationDto,
    members: List<ImMemberDto>,
    currentUserId: Long,
    isMutating: Boolean,
    errorMessage: String?,
    onRenameGroup: (String) -> Unit,
    onAddMembersByUsernames: (List<String>) -> Unit,
    onRemoveMember: (Long) -> Unit,
    onDissolveGroup: () -> Unit,
    onOpenMemberDm: (Long) -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var editName by remember(conversation.id, conversation.name) {
        mutableStateOf(conversation.resolvedTitle())
    }
    var inviteInput by remember { mutableStateOf("") }
    var confirmAction by remember { mutableStateOf<String?>(null) }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = colors.card,
        contentColor = colors.textPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .fillMaxHeight(0.85f)
                .navigationBarsPadding()
                .padding(horizontal = AppDimens.ScreenPadding),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = conversation.resolvedTitle(),
                        style = MaterialTheme.typography.titleMedium,
                        color = colors.textPrimary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        text = buildString {
                            append(if (conversation.isLibraryGroup) "知识库协作群" else "自建学习群")
                            append(" · ${members.size.coerceAtLeast(conversation.memberCount)} 人")
                            if (conversation.archived) append(" · 已归档")
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        color = colors.textSecondary,
                    )
                }
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Outlined.Close, contentDescription = "关闭", tint = colors.textSecondary)
                }
            }

            if (conversation.isLibraryGroup) {
                Text(
                    text = "群名称与成员由所属知识库协作成员实时同步，不可在此手动增删成员。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(AppShapes.small)
                        .background(colors.softFaint)
                        .padding(10.dp),
                )
            }

            if (!errorMessage.isNullOrBlank()) {
                Text(
                    text = errorMessage,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.error,
                )
            }

            // 自建群改名与拉人
            if (conversation.isGroup && !conversation.archived) {
                if (conversation.isOwner) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        AppTextField(
                            value = editName,
                            onValueChange = { editName = it },
                            label = "修改群名称",
                            modifier = Modifier.weight(1f),
                        )
                        Box(
                            modifier = Modifier
                                .clip(AppShapes.small)
                                .background(colors.soft)
                                .clickable(enabled = !isMutating && editName.isNotBlank(), role = Role.Button) {
                                    onRenameGroup(editName.trim())
                                }
                                .padding(horizontal = 12.dp, vertical = 12.dp),
                        ) {
                            Text("保存", style = MaterialTheme.typography.labelMedium, color = colors.purpleDeep)
                        }
                    }
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    AppTextField(
                        value = inviteInput,
                        onValueChange = { inviteInput = it },
                        label = "输入用户名拉人（逗号分隔）",
                        modifier = Modifier.weight(1f),
                    )
                    Box(
                        modifier = Modifier
                            .clip(AppShapes.small)
                            .background(colors.soft)
                            .clickable(enabled = !isMutating && inviteInput.isNotBlank(), role = Role.Button) {
                                val names = inviteInput
                                    .split(",", "，", " ")
                                    .map { it.trim() }
                                    .filter { it.isNotEmpty() }
                                if (names.isNotEmpty()) {
                                    onAddMembersByUsernames(names)
                                    inviteInput = ""
                                }
                            }
                            .padding(horizontal = 12.dp, vertical = 12.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.PersonAdd,
                            contentDescription = "邀请成员",
                            tint = colors.purpleDeep,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
            }

            Text(
                text = "群成员（${members.size}）",
                style = MaterialTheme.typography.titleSmall,
                color = colors.textPrimary,
            )

            LazyColumn(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f),
                verticalArrangement = Arrangement.spacedBy(6.dp),
                contentPadding = PaddingValues(bottom = 12.dp),
            ) {
                items(members, key = { "mem_${it.userId}" }) { member ->
                    val isMe = member.userId == currentUserId
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(AppShapes.small)
                            .background(colors.page)
                            .padding(horizontal = 12.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            text = member.usernameOrFallback + if (isMe) "（我）" else "",
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.textPrimary,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                        if (member.isOwner) {
                            Box(
                                modifier = Modifier
                                    .clip(AppShapes.extraSmall)
                                    .background(colors.soft)
                                    .padding(horizontal = 7.dp, vertical = 2.dp),
                            ) {
                                Text("群主", style = MaterialTheme.typography.labelSmall, color = colors.purpleDeep)
                            }
                        }
                        if (!isMe) {
                            TextButton(
                                onClick = {
                                    onDismiss()
                                    onOpenMemberDm(member.userId)
                                },
                            ) {
                                Text("私聊", color = colors.purple)
                            }
                            if (conversation.isGroup && !conversation.archived && conversation.isOwner) {
                                IconButton(
                                    onClick = { onRemoveMember(member.userId) },
                                    enabled = !isMutating,
                                    modifier = Modifier.size(32.dp),
                                ) {
                                    Icon(
                                        imageVector = Icons.Outlined.PersonRemove,
                                        contentDescription = "移出成员",
                                        tint = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.size(18.dp),
                                    )
                                }
                            }
                        }
                    }
                }
            }

            if (conversation.isGroup) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(bottom = 12.dp),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(AppShapes.large)
                            .background(colors.fill)
                            .clickable(enabled = !isMutating, role = Role.Button) { confirmAction = "leave" }
                            .padding(vertical = 12.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            text = "退出群聊",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.error,
                        )
                    }
                    if (conversation.isOwner) {
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .clip(AppShapes.large)
                                .background(MaterialTheme.colorScheme.error.copy(alpha = 0.12f))
                                .clickable(enabled = !isMutating, role = Role.Button) { confirmAction = "dissolve" }
                                .padding(vertical = 12.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                text = "解散群聊",
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.error,
                            )
                        }
                    }
                }
            }
        }
    }

    if (confirmAction != null) {
        val isDissolve = confirmAction == "dissolve"
        AlertDialog(
            onDismissRequest = { confirmAction = null },
            containerColor = colors.card,
            title = { Text(if (isDissolve) "解散群聊" else "退出群聊") },
            text = {
                Text(
                    text = if (isDissolve) {
                        "解散后将清空本群全部消息与附件且不可恢复，确定解散吗？"
                    } else {
                        "确定退出群聊「${conversation.resolvedTitle()}」吗？若您是群主将自动顺延转让给最早入群成员。"
                    },
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmAction = null
                        onDismiss()
                        if (isDissolve) onDissolveGroup() else onRemoveMember(currentUserId)
                    },
                ) {
                    Text(
                        text = if (isDissolve) "确认解散" else "确认退出",
                        color = MaterialTheme.colorScheme.error,
                    )
                }
            },
            dismissButton = {
                TextButton(onClick = { confirmAction = null }) {
                    Text("取消", color = colors.textSecondary)
                }
            },
        )
    }
}

/**
 * 分享知识库 / 知识点卡片选择 Sheet。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ImShareCardSheet(
    conversation: ImConversationDto,
    libraries: List<LibrarySummaryDto>,
    shareNodes: List<ImGraphNodeSummaryDto>,
    isLoadingNodes: Boolean,
    nodesError: String?,
    onSelectLibraryForNodes: (String) -> Unit,
    onSendLibraryCard: (libraryId: String) -> Unit,
    onSendNodeCard: (libraryId: String, nodeId: String) -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var nodeMode by remember { mutableStateOf(false) }
    var pickedLibForNode by remember { mutableStateOf<LibrarySummaryDto?>(null) }

    val shareableLibraries = remember(libraries, conversation.id, conversation.libraryId, conversation.type) {
        libraries.filter { lib ->
            lib.isPublic || (conversation.isLibraryGroup && conversation.libraryId == lib.id)
        }
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = colors.card,
        contentColor = colors.textPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .fillMaxHeight(0.75f)
                .navigationBarsPadding()
                .padding(horizontal = AppDimens.ScreenPadding),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.fill)
                        .padding(3.dp),
                ) {
                    SheetModeChip("分享知识库", !nodeMode) {
                        nodeMode = false
                        pickedLibForNode = null
                    }
                    SheetModeChip("分享知识点", nodeMode) { nodeMode = true }
                }
                Spacer(Modifier.weight(1f))
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Outlined.Close, contentDescription = "关闭", tint = colors.textSecondary)
                }
            }

            Text(
                text = "私有知识库仅允许在其对应的协作群聊内分享；公开知识库可分享到任意会话。",
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textHint,
            )

            if (nodeMode && pickedLibForNode != null) {
                val chosenLib = pickedLibForNode!!
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = "知识库：${chosenLib.name}",
                        style = MaterialTheme.typography.titleSmall,
                        color = colors.purpleDeep,
                        modifier = Modifier.weight(1f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    TextButton(onClick = { pickedLibForNode = null }) {
                        Text("重选知识库", color = colors.purple)
                    }
                }
                when {
                    isLoadingNodes -> Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .weight(1f),
                        contentAlignment = Alignment.Center,
                    ) {
                        AppCircularProgress(diameter = 24.dp, color = colors.purple, strokeWidth = 2.dp)
                    }

                    !nodesError.isNullOrBlank() -> Text(
                        text = nodesError,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                    )

                    shareNodes.isEmpty() -> Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .weight(1f),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text("该知识库暂无知识点", color = colors.textHint)
                    }

                    else -> LazyColumn(
                        modifier = Modifier
                            .fillMaxWidth()
                            .weight(1f),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                        contentPadding = PaddingValues(bottom = 16.dp),
                    ) {
                        items(shareNodes, key = { "sn_${it.id}" }) { node ->
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(AppShapes.small)
                                    .background(colors.page)
                                    .border(1.dp, colors.line, AppShapes.small)
                                    .clickable(role = Role.Button) {
                                        onSendNodeCard(chosenLib.id, node.id)
                                        onDismiss()
                                    }
                                    .padding(12.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                                ) {
                                    Icon(
                                        imageVector = Icons.Outlined.AccountTree,
                                        contentDescription = null,
                                        tint = colors.purple,
                                        modifier = Modifier.size(16.dp),
                                    )
                                    Text(
                                        text = node.displayName,
                                        style = MaterialTheme.typography.titleSmall,
                                        color = colors.textPrimary,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                                if (!node.summary.isNullOrBlank()) {
                                    Text(
                                        text = node.summary,
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = colors.textSecondary,
                                        maxLines = 2,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                            }
                        }
                    }
                }
            } else {
                if (shareableLibraries.isEmpty()) {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .weight(1f),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            text = "暂无可在此会话分享的知识库（先将知识库设为公开或在对应协作群中分享）",
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.textHint,
                        )
                    }
                } else {
                    LazyColumn(
                        modifier = Modifier
                            .fillMaxWidth()
                            .weight(1f),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                        contentPadding = PaddingValues(bottom = 16.dp),
                    ) {
                        items(shareableLibraries, key = { "sl_${it.id}" }) { lib ->
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(AppShapes.medium)
                                    .background(colors.page)
                                    .border(1.dp, colors.line, AppShapes.medium)
                                    .clickable(role = Role.Button) {
                                        if (nodeMode) {
                                            pickedLibForNode = lib
                                            onSelectLibraryForNodes(lib.id)
                                        } else {
                                            onSendLibraryCard(lib.id)
                                            onDismiss()
                                        }
                                    }
                                    .padding(12.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                Icon(
                                    imageVector = Icons.Outlined.AutoStories,
                                    contentDescription = null,
                                    tint = colors.purple,
                                    modifier = Modifier.size(20.dp),
                                )
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = lib.name.ifBlank { "未命名知识库" },
                                        style = MaterialTheme.typography.titleSmall,
                                        color = colors.textPrimary,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    Text(
                                        text = "${lib.nodeCount} 节点 · ${if (lib.isPublic) "公开" else "协作库"}",
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = colors.textSecondary,
                                    )
                                }
                                Text(
                                    text = if (nodeMode) "选节点" else "发送",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = colors.purpleDeep,
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

/**
 * 知识点卡片点击摘要弹窗。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ImNodeCardDetailSheet(
    card: ImNodeCardPayload,
    onOpenLibrary: () -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = colors.card,
        contentColor = colors.textPrimary,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .padding(horizontal = AppDimens.ScreenPadding, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.AccountTree,
                    contentDescription = null,
                    tint = colors.purple,
                    modifier = Modifier.size(20.dp),
                )
                Text(
                    text = card.nodeName,
                    style = MaterialTheme.typography.titleMedium,
                    color = colors.textPrimary,
                    modifier = Modifier.weight(1f),
                )
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Outlined.Close, contentDescription = "关闭", tint = colors.textSecondary)
                }
            }
            Text(
                text = buildString {
                    if (card.libraryName.isNotBlank()) append("所属知识库：${card.libraryName}")
                    if (card.subject.isNotBlank()) {
                        if (isNotEmpty()) append(" · ")
                        append(card.subject)
                    }
                    if (card.sectionCount > 0) {
                        if (isNotEmpty()) append(" · ")
                        append("${card.sectionCount} 个小节")
                    }
                },
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
            )
            Text(
                text = card.summary.ifBlank { "暂无知识点摘要" },
                style = MaterialTheme.typography.bodyLarge,
                color = colors.textPrimary,
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(AppShapes.medium)
                    .background(colors.page)
                    .padding(14.dp),
            )
            AppPrimaryButton(
                text = "前往所属知识库",
                onClick = {
                    onDismiss()
                    onOpenLibrary()
                },
            )
            Spacer(Modifier.height(6.dp))
        }
    }
}

/**
 * 图片全屏 Lightbox 预览弹窗（2-pass 2048px 降采样 + 双指缩放平移 + 一键保存）。
 */
@Composable
fun ImImageLightboxDialog(
    attachmentId: String,
    filename: String,
    mimeType: String,
    repository: ImRepository,
    onSaveToDevice: () -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    var bitmap by remember(attachmentId) { mutableStateOf<Bitmap?>(null) }
    var errorText by remember(attachmentId) { mutableStateOf<String?>(null) }
    var isLoading by remember(attachmentId) { mutableStateOf(true) }
    var scale by remember(attachmentId) { mutableFloatStateOf(1f) }
    var offset by remember(attachmentId) { mutableStateOf(Offset.Zero) }
    val transformState = rememberTransformableState { zoomChange, panChange, _ ->
        scale = (scale * zoomChange).coerceIn(1f, 4f)
        offset = if (scale > 1f) offset + panChange else Offset.Zero
    }

    LaunchedEffect(attachmentId) {
        isLoading = true
        errorText = null
        when (val res = repository.getOrFetchImageBytes(attachmentId)) {
            is ApiResult.Success -> {
                val decoded = withContext(Dispatchers.Default) {
                    ImImageDecoder.decodeSampledBitmap(res.value, maxEdgePx = 2048)
                }
                if (decoded != null) {
                    bitmap = decoded
                } else {
                    errorText = "图片尺寸超限或无法解码"
                }
            }

            is ApiResult.Failure -> errorText = res.error.message
        }
        isLoading = false
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(MaterialTheme.colorScheme.scrim.copy(alpha = 0.92f)),
        ) {
            when {
                isLoading -> AppCircularProgress(
                    diameter = 32.dp,
                    color = colors.purpleLight,
                    strokeWidth = 3.dp,
                    modifier = Modifier.align(Alignment.Center),
                )

                bitmap != null -> Image(
                    bitmap = bitmap!!.asImageBitmap(),
                    contentDescription = filename,
                    contentScale = ContentScale.Fit,
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(16.dp)
                        .graphicsLayer(
                            scaleX = scale,
                            scaleY = scale,
                            translationX = offset.x,
                            translationY = offset.y,
                        )
                        .transformable(transformState),
                )

                else -> Text(
                    text = errorText ?: "图片加载失败",
                    style = MaterialTheme.typography.bodyLarge,
                    color = MaterialTheme.colorScheme.onPrimary,
                    modifier = Modifier.align(Alignment.Center),
                )
            }

            Row(
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(16.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Box(
                    modifier = Modifier
                        .size(40.dp)
                        .clip(CircleShape)
                        .background(colors.card.copy(alpha = 0.22f))
                        .clickable(role = Role.Button, onClick = onSaveToDevice),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        imageVector = Icons.Outlined.Download,
                        contentDescription = "保存图片",
                        tint = MaterialTheme.colorScheme.onPrimary,
                        modifier = Modifier.size(20.dp),
                    )
                }
                Box(
                    modifier = Modifier
                        .size(40.dp)
                        .clip(CircleShape)
                        .background(colors.card.copy(alpha = 0.22f))
                        .clickable(role = Role.Button, onClick = onDismiss),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        imageVector = Icons.Outlined.Close,
                        contentDescription = "关闭大图预览",
                        tint = MaterialTheme.colorScheme.onPrimary,
                        modifier = Modifier.size(20.dp),
                    )
                }
            }

            Text(
                text = filename,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onPrimary,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .navigationBarsPadding()
                    .padding(16.dp),
            )
        }
    }
}
