package com.example.myapplication.ui.feature.im

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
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
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.automirrored.outlined.Send
import androidx.compose.material.icons.outlined.AddCircleOutline
import androidx.compose.material.icons.outlined.AlternateEmail
import androidx.compose.material.icons.outlined.AttachFile
import androidx.compose.material.icons.outlined.AutoStories
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Groups
import androidx.compose.material.icons.outlined.Image
import androidx.compose.material.icons.outlined.Lock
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
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.myapplication.data.im.ImAttachmentDownloader
import com.example.myapplication.data.im.ImRepository
import com.example.myapplication.data.im.ImTimeHelper
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.ImApi
import com.example.myapplication.data.remote.dto.ImImagePayload
import com.example.myapplication.data.remote.dto.ImLibraryCardPayload
import com.example.myapplication.data.remote.dto.ImMemberDto
import com.example.myapplication.data.remote.dto.ImMessageDto
import com.example.myapplication.data.remote.dto.ImNodeCardPayload
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import com.example.myapplication.ui.components.AppCircularProgress
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.io.InputStream

/**
 * 聊天室详情页（覆盖 5 类消息、引用回复、长按撤回、群 `@成员`/`@所有人`、流式图片/文件上传与安全下载、群信息管理与已归档只读态）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ImChatRoomScreen(
    state: ImUiState,
    repository: ImRepository,
    userLibraries: List<LibrarySummaryDto>,
    onBack: () -> Unit,
    onLoadOlder: () -> Unit,
    onListAtBottomChanged: (Boolean) -> Unit,
    onComposerTextChange: (String) -> Unit,
    onSendText: () -> Unit,
    onSendAttachment: (filename: String, mimeType: String, sizeBytes: Long, kind: String, provider: () -> InputStream) -> Unit,
    onSendLibraryCard: (libraryId: String) -> Unit,
    onSendNodeCard: (libraryId: String, nodeId: String) -> Unit,
    onLoadLibraryNodes: (libraryId: String) -> Unit,
    onSetReplyTarget: (ImMessageDto?) -> Unit,
    onToggleMentionPicker: (Boolean) -> Unit,
    onAddMentionMember: (ImMemberDto) -> Unit,
    onSelectMentionAll: () -> Unit,
    onClearMentions: () -> Unit,
    onRecallMessage: (String) -> Unit,
    onRenameGroup: (String) -> Unit,
    onAddGroupMembers: (List<String>) -> Unit,
    onRemoveGroupMember: (Long) -> Unit,
    onDissolveGroup: () -> Unit,
    onOpenMemberDm: (Long) -> Unit,
    onOpenLibraryCard: (libraryId: String, isPublic: Boolean) -> Unit,
    onSendFriendRequest: (userId: Long, username: String) -> Unit,
    onShowStatus: (String) -> Unit,
    onClearGroupActionError: () -> Unit = {},
    onDismissPrivacyBlock: () -> Unit,
    onDismissStatus: () -> Unit,
    onDismissError: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()

    val conv = state.activeConversation
    val isArchived = conv?.archived == true
    val isGroupLike = conv != null && !conv.isDm

    var showMoreMenuSheet by remember { mutableStateOf(false) }
    var showShareCardSheet by remember { mutableStateOf(false) }
    var showGroupInfoSheet by remember { mutableStateOf(false) }
    var actionTargetMessage by remember { mutableStateOf<ImMessageDto?>(null) }
    var lightboxImage by remember { mutableStateOf<ImImagePayload?>(null) }
    var activeNodeCard by remember { mutableStateOf<ImNodeCardPayload?>(null) }
    var downloadingAttId by remember { mutableStateOf<String?>(null) }

    BackHandler(enabled = true) { onBack() }

    LaunchedEffect(state.statusMessage) {
        if (state.statusMessage != null) {
            delay(3_000L)
            onDismissStatus()
        }
    }

    // 驱动输入框 TextFieldValue：仅在 LaunchedEffect 中响应版本递增做编程同步，
    // 绝不在组合体内直接写 state 或强覆盖文本，避免打断快速输入与中文拼音 IME 组合态。
    var composerFieldValue by remember(state.activeConversationId) {
        mutableStateOf(
            TextFieldValue(
                text = state.composerText,
                selection = TextRange(state.composerText.length),
            ),
        )
    }
    var appliedSelectionVersion by remember(state.activeConversationId) {
        mutableStateOf(state.composerSelectionVersion)
    }
    LaunchedEffect(state.activeConversationId, state.composerSelectionVersion) {
        if (appliedSelectionVersion != state.composerSelectionVersion) {
            appliedSelectionVersion = state.composerSelectionVersion
            val safeOffset = state.composerCursorOffset.coerceIn(0, state.composerText.length)
            composerFieldValue = TextFieldValue(
                text = state.composerText,
                selection = TextRange(safeOffset),
            )
        }
    }

    // 图片选择器（流式读取，不将整张图加载进堆内存）
    val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null) {
            dispatchUriAttachment(
                context = context,
                uri = uri,
                kind = "image",
                maxBytes = ImApi.MAX_IMAGE_BYTES,
                onTooLarge = { onShowStatus("图片不能超过 10 MB") },
                onReady = onSendAttachment,
            )
        }
    }

    // 文件选择器（64KB 流式上传，上限 20MB）
    val filePicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) {
            dispatchUriAttachment(
                context = context,
                uri = uri,
                kind = "file",
                maxBytes = ImApi.MAX_FILE_BYTES,
                onTooLarge = { onShowStatus("文件不能超过 20 MB") },
                onReady = onSendAttachment,
            )
        }
    }

    val lastItemIndex = state.activeMessages.lastIndex + if (state.hasMoreHistory) 1 else 0

    // 监听列表是否停在底部，自动上报已读（以 listState + 会话 ID 为 key，不随条数重建流）
    LaunchedEffect(listState, state.activeConversationId) {
        snapshotFlow {
            val total = listState.layoutInfo.totalItemsCount
            val lastVisible = listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: -1
            total == 0 || lastVisible >= total - 2
        }.collect { atBottom ->
            onListAtBottomChanged(atBottom)
        }
    }

    // 打开会话或处于底部收到新消息时滚动至最后一条（计入顶部 load_older 头项偏移）
    val latestMsgId = state.activeMessages.lastOrNull()?.id
    LaunchedEffect(state.activeConversationId, latestMsgId) {
        if (state.activeMessages.isNotEmpty() && state.isAtBottom && lastItemIndex >= 0) {
            listState.scrollToItem(lastItemIndex)
        }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .background(colors.page)
            .statusBarsPadding()
            .imePadding(),
    ) {
        // 顶栏
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .background(colors.card)
                .padding(horizontal = 4.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = onBack) {
                Icon(
                    imageVector = Icons.AutoMirrored.Outlined.ArrowBack,
                    contentDescription = "返回消息列表",
                    tint = colors.textPrimary,
                )
            }
            Column(modifier = Modifier.weight(1f)) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(
                        text = conv?.resolvedTitle() ?: "会话",
                        style = MaterialTheme.typography.titleMedium,
                        color = colors.textPrimary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    if (isArchived) {
                        Box(
                            modifier = Modifier
                                .clip(AppShapes.extraSmall)
                                .background(colors.fill)
                                .padding(horizontal = 6.dp, vertical = 2.dp),
                        ) {
                            Text("已归档", style = MaterialTheme.typography.labelSmall, color = colors.textHint)
                        }
                    }
                }
                if (conv != null) {
                    val sub = when {
                        conv.isLibraryGroup -> "知识库协作群 · ${state.activeMembers.size.coerceAtLeast(conv.memberCount)} 人"
                        conv.isGroup -> "学习群 · ${state.activeMembers.size.coerceAtLeast(conv.memberCount)} 人"
                        else -> "私聊"
                    }
                    Text(
                        text = sub,
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.textSecondary,
                    )
                }
            }
            if (isGroupLike) {
                IconButton(
                    onClick = {
                        onClearGroupActionError()
                        showGroupInfoSheet = true
                    },
                ) {
                    Icon(
                        imageVector = Icons.Outlined.Groups,
                        contentDescription = "群成员与管理",
                        tint = colors.purple,
                    )
                }
            }
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(colors.line))

        // 状态与错误提示条
        state.statusMessage?.let {
            ImNoticeBanner(text = it, isError = false, onDismiss = onDismissStatus)
        }
        state.errorMessage?.let {
            ImNoticeBanner(text = it, isError = true, onDismiss = onDismissError)
        }

        // 消息列表区 + 浮动「有新消息 ↓」
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f),
        ) {
            when {
                state.isLoadingMessages && state.activeMessages.isEmpty() -> {
                    AppCircularProgress(
                        diameter = 26.dp,
                        color = colors.purple,
                        strokeWidth = 2.5.dp,
                        modifier = Modifier.align(Alignment.Center),
                    )
                }

                state.messagesError != null && state.activeMessages.isEmpty() -> {
                    Text(
                        text = state.messagesError,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier
                            .align(Alignment.Center)
                            .padding(24.dp),
                    )
                }

                state.activeMessages.isEmpty() -> {
                    Text(
                        text = "暂无消息，发送第一条消息开始交流吧",
                        style = MaterialTheme.typography.bodyMedium,
                        color = colors.textHint,
                        modifier = Modifier.align(Alignment.Center),
                    )
                }

                else -> {
                    LazyColumn(
                        state = listState,
                        modifier = Modifier.fillMaxSize(),
                        contentPadding = PaddingValues(
                            horizontal = AppDimens.ScreenPadding,
                            vertical = 10.dp,
                        ),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        if (state.hasMoreHistory) {
                            item(key = "load_older") {
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 6.dp),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    if (state.isLoadingOlder) {
                                        AppCircularProgress(diameter = 16.dp, color = colors.purple, strokeWidth = 2.dp)
                                    } else {
                                        TextButton(onClick = onLoadOlder) {
                                            Text("加载更早消息", color = colors.purple)
                                        }
                                    }
                                }
                            }
                        }

                        items(state.activeMessages, key = { it.id }) { msg ->
                            val isMine = state.currentUserId > 0L && msg.senderId == state.currentUserId
                            ImMessageRow(
                                message = msg,
                                isMine = isMine,
                                showSenderName = isGroupLike,
                                repository = repository,
                                downloadingAttachmentId = downloadingAttId,
                                onLongPress = { target ->
                                    if (!target.isRecalled) {
                                        actionTargetMessage = target
                                    }
                                },
                                onOpenImage = { img -> lightboxImage = img },
                                onDownloadFile = { file ->
                                    scope.launch {
                                        downloadingAttId = file.attachmentId
                                        val res = ImAttachmentDownloader.downloadToDevice(
                                            context = context,
                                            imApi = repository.imApi,
                                            attachmentId = file.attachmentId,
                                            rawFilename = file.filename,
                                            mimeType = file.mimeType,
                                        )
                                        downloadingAttId = null
                                        when (res) {
                                            is ApiResult.Success -> onShowStatus(
                                                "已保存：${res.value.displayLocation}",
                                            )

                                            is ApiResult.Failure -> onShowStatus(res.error.message)
                                        }
                                    }
                                },
                                onOpenLibraryCard = { card: ImLibraryCardPayload ->
                                    onOpenLibraryCard(card.libraryId, card.isPublic)
                                },
                                onOpenNodeCard = { card: ImNodeCardPayload ->
                                    activeNodeCard = card
                                },
                            )
                        }
                    }
                }
            }

            if (state.hasUnreadBelow) {
                Box(
                    modifier = Modifier
                        .align(Alignment.BottomEnd)
                        .padding(14.dp)
                        .clip(AppShapes.extraSmall)
                        .background(colors.purple)
                        .clickable(role = Role.Button) {
                            scope.launch {
                                if (state.activeMessages.isNotEmpty() && lastItemIndex >= 0) {
                                    listState.animateScrollToItem(lastItemIndex)
                                }
                                onListAtBottomChanged(true)
                            }
                        }
                        .padding(horizontal = 12.dp, vertical = 7.dp),
                ) {
                    Text(
                        text = "有新消息 ↓",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onPrimary,
                    )
                }
            }
        }

        // 底部输入区 / 已归档只读横条
        if (isArchived) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(colors.card)
                    .navigationBarsPadding()
                    .padding(horizontal = 16.dp, vertical = 14.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.Center,
            ) {
                Icon(
                    imageVector = Icons.Outlined.Lock,
                    contentDescription = null,
                    tint = colors.textHint,
                    modifier = Modifier.size(16.dp),
                )
                Spacer(Modifier.size(6.dp))
                Text(
                    text = "该会话已归档为只读，仅支持查看历史消息与下载附件",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textHint,
                )
            }
        } else {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(colors.card)
                    .navigationBarsPadding(),
            ) {
                Box(Modifier.fillMaxWidth().height(1.dp).background(colors.line))

                // 群 @成员选择条
                if (state.showMentionPicker && isGroupLike) {
                    val candidates = state.activeMembers.filter { it.userId != state.currentUserId }
                    LazyRow(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(colors.page)
                            .padding(vertical = 8.dp),
                        contentPadding = PaddingValues(horizontal = 12.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        item(key = "mention_all") {
                            Box(
                                modifier = Modifier
                                    .clip(AppShapes.extraSmall)
                                    .background(colors.soft)
                                    .clickable(role = Role.Button, onClick = onSelectMentionAll)
                                    .padding(horizontal = 12.dp, vertical = 6.dp),
                            ) {
                                Text("@所有人", style = MaterialTheme.typography.labelMedium, color = colors.purpleDeep)
                            }
                        }
                        items(candidates, key = { "m_pick_${it.userId}" }) { member ->
                            Box(
                                modifier = Modifier
                                    .clip(AppShapes.extraSmall)
                                    .background(colors.card)
                                    .border(1.dp, colors.line, AppShapes.extraSmall)
                                    .clickable(role = Role.Button) { onAddMentionMember(member) }
                                    .padding(horizontal = 12.dp, vertical = 6.dp),
                            ) {
                                Text(
                                    text = "@${member.usernameOrFallback}",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = colors.textPrimary,
                                )
                            }
                        }
                    }
                }

                // 引用回复预览条
                state.replyTarget?.let { target ->
                    val replyFallback = when (target.msgType) {
                        "image" -> "[图片]"
                        "file" -> "[文件]"
                        "library_card" -> "[知识库]"
                        "node_card" -> "[知识点]"
                        else -> "[消息]"
                    }
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(colors.softFaint)
                            .padding(horizontal = 14.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            text = "回复 ${target.senderNameOrFallback}：${target.contentOrEmpty().ifBlank { replyFallback }}",
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.purpleDeep,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                        Icon(
                            imageVector = Icons.Outlined.Close,
                            contentDescription = "取消引用",
                            tint = colors.textSecondary,
                            modifier = Modifier
                                .size(16.dp)
                                .clickable(role = Role.Button) { onSetReplyTarget(null) },
                        )
                    }
                }

                // 已选 @提及提示条
                if (state.mentionAll || state.mentionUserIds.isNotEmpty()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 14.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        val label = buildString {
                            append("将提醒：")
                            if (state.mentionAll) append("所有人")
                            if (state.mentionUserIds.isNotEmpty()) {
                                if (state.mentionAll) append(" + ")
                                append("${state.mentionUserIds.size} 位成员")
                            }
                        }
                        Text(
                            text = label,
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.purpleDeep,
                            modifier = Modifier.weight(1f),
                        )
                        Text(
                            text = "清除",
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.textSecondary,
                            modifier = Modifier.clickable(role = Role.Button, onClick = onClearMentions),
                        )
                    }
                }

                // 主输入行
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 8.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    IconButton(
                        onClick = { showMoreMenuSheet = true },
                        enabled = !state.isUploadingAttachment,
                        modifier = Modifier.size(38.dp),
                    ) {
                        if (state.isUploadingAttachment) {
                            AppCircularProgress(diameter = 18.dp, color = colors.purple, strokeWidth = 2.dp)
                        } else {
                            Icon(
                                imageVector = Icons.Outlined.AddCircleOutline,
                                contentDescription = "发送图片、文件或分享卡片",
                                tint = colors.purple,
                            )
                        }
                    }

                    if (isGroupLike) {
                        IconButton(
                            onClick = { onToggleMentionPicker(!state.showMentionPicker) },
                            modifier = Modifier.size(34.dp),
                        ) {
                            Icon(
                                imageVector = Icons.Outlined.AlternateEmail,
                                contentDescription = "提及群成员",
                                tint = if (state.showMentionPicker) colors.purple else colors.textSecondary,
                                modifier = Modifier.size(20.dp),
                            )
                        }
                    }

                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(AppShapes.large)
                            .background(colors.inputBg)
                            .border(1.dp, colors.inputBorder, AppShapes.large)
                            .padding(horizontal = 12.dp, vertical = 10.dp),
                    ) {
                        BasicTextField(
                            value = composerFieldValue,
                            onValueChange = { next ->
                                val prevText = composerFieldValue.text
                                composerFieldValue = next
                                if (next.text != prevText) {
                                    onComposerTextChange(next.text)
                                }
                            },
                            maxLines = 4,
                            textStyle = MaterialTheme.typography.bodyLarge.copy(color = colors.textPrimary),
                            cursorBrush = SolidColor(colors.purple),
                            modifier = Modifier.fillMaxWidth(),
                            decorationBox = { inner ->
                                if (composerFieldValue.text.isEmpty()) {
                                    Text(
                                        text = if (isGroupLike) "输入消息，键入 @ 提及成员…" else "输入消息…",
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = colors.textHint,
                                    )
                                }
                                inner()
                            },
                        )
                    }

                    val canSend = state.composerText.isNotBlank() && !state.isSending
                    Box(
                        modifier = Modifier
                            .size(40.dp)
                            .clip(CircleShape)
                            .background(if (canSend) colors.purple else colors.purplePale)
                            .clickable(enabled = canSend, role = Role.Button, onClick = onSendText),
                        contentAlignment = Alignment.Center,
                    ) {
                        if (state.isSending) {
                            AppCircularProgress(
                                diameter = 16.dp,
                                color = MaterialTheme.colorScheme.onPrimary,
                                strokeWidth = 2.dp,
                            )
                        } else {
                            Icon(
                                imageVector = Icons.AutoMirrored.Outlined.Send,
                                contentDescription = "发送消息",
                                tint = MaterialTheme.colorScheme.onPrimary,
                                modifier = Modifier.size(18.dp),
                            )
                        }
                    }
                }
            }
        }
    }

    // 底部「+」更多操作 Sheet（图片 / 文件 / 分享卡片）
    if (showMoreMenuSheet) {
        val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
        ModalBottomSheet(
            onDismissRequest = { showMoreMenuSheet = false },
            sheetState = sheetState,
            containerColor = colors.card,
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .navigationBarsPadding()
                    .padding(horizontal = 20.dp, vertical = 18.dp),
                horizontalArrangement = Arrangement.SpaceEvenly,
            ) {
                MoreActionTile(
                    icon = Icons.Outlined.Image,
                    label = "发送图片",
                    onClick = {
                        showMoreMenuSheet = false
                        imagePicker.launch("image/*")
                    },
                )
                MoreActionTile(
                    icon = Icons.Outlined.AttachFile,
                    label = "发送文件",
                    onClick = {
                        showMoreMenuSheet = false
                        filePicker.launch(arrayOf("*/*"))
                    },
                )
                MoreActionTile(
                    icon = Icons.Outlined.AutoStories,
                    label = "分享卡片",
                    onClick = {
                        showMoreMenuSheet = false
                        showShareCardSheet = true
                    },
                )
            }
        }
    }

    // 分享知识库/知识点卡片 Sheet
    if (showShareCardSheet && conv != null) {
        ImShareCardSheet(
            conversation = conv,
            libraries = userLibraries,
            shareNodes = state.shareNodes,
            isLoadingNodes = state.isLoadingShareNodes,
            nodesError = state.shareNodesError,
            onSelectLibraryForNodes = onLoadLibraryNodes,
            onSendLibraryCard = onSendLibraryCard,
            onSendNodeCard = onSendNodeCard,
            onDismiss = { showShareCardSheet = false },
        )
    }

    // 群信息与成员管理 Sheet
    if (showGroupInfoSheet && conv != null && isGroupLike) {
        ImGroupInfoSheet(
            conversation = conv,
            members = state.activeMembers,
            currentUserId = state.currentUserId,
            isMutating = state.isMutatingGroup,
            errorMessage = state.groupActionError,
            onRenameGroup = onRenameGroup,
            onAddMembersByUsernames = onAddGroupMembers,
            onRemoveMember = onRemoveGroupMember,
            onDissolveGroup = onDissolveGroup,
            onOpenMemberDm = onOpenMemberDm,
            onDismiss = { showGroupInfoSheet = false },
        )
    }

    // 长按消息菜单（引用 / 复制 / 撤回）
    actionTargetMessage?.let { msg ->
        val isMine = state.currentUserId > 0L && msg.senderId == state.currentUserId
        val isGroupOwner = isGroupLike && conv?.isOwner == true
        val canRecall = !isArchived && !msg.isRecalled && (
            isGroupOwner || (isMine && ImTimeHelper.isWithinRecallWindow(msg.createdAt))
            )
        ImMessageActionDialog(
            message = msg,
            canReply = !isArchived,
            canRecall = canRecall,
            onReply = { onSetReplyTarget(msg) },
            onCopyText = if (msg.msgType == "text" && msg.contentOrEmpty().isNotBlank()) {
                {
                    val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                    cm?.setPrimaryClip(ClipData.newPlainText("im_message", msg.contentOrEmpty()))
                    onShowStatus("已复制消息文本")
                }
            } else {
                null
            },
            onRecall = { onRecallMessage(msg.id) },
            onDismiss = { actionTargetMessage = null },
        )
    }

    // 全屏图片 Lightbox
    lightboxImage?.let { img ->
        ImImageLightboxDialog(
            attachmentId = img.attachmentId,
            filename = img.filename,
            mimeType = img.mimeType,
            repository = repository,
            onSaveToDevice = {
                scope.launch {
                    val res = ImAttachmentDownloader.downloadToDevice(
                        context = context,
                        imApi = repository.imApi,
                        attachmentId = img.attachmentId,
                        rawFilename = img.filename,
                        mimeType = img.mimeType,
                    )
                    when (res) {
                        is ApiResult.Success -> onShowStatus("图片已保存：${res.value.displayLocation}")
                        is ApiResult.Failure -> onShowStatus(res.error.message)
                    }
                }
            },
            onDismiss = { lightboxImage = null },
        )
    }

    // 知识点卡片摘要弹窗
    activeNodeCard?.let { card ->
        ImNodeCardDetailSheet(
            card = card,
            onOpenLibrary = { onOpenLibraryCard(card.libraryId, card.isPublic) },
            onDismiss = { activeNodeCard = null },
        )
    }

    // 隐私拦截对话框（DM 发送遇 E-IM-003 或拉人遇 E-IM-004）
    state.privacyBlockPrompt?.let { prompt ->
        ImPrivacyBlockDialog(
            prompt = prompt,
            onSendFriendRequest = onSendFriendRequest,
            onDismiss = onDismissPrivacyBlock,
        )
    }
}

@Composable
private fun MoreActionTile(
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    label: String,
    onClick: () -> Unit,
) {
    val colors = AppTheme.colors
    Column(
        modifier = Modifier
            .clip(AppShapes.medium)
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 16.dp, vertical = 10.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Box(
            modifier = Modifier
                .size(52.dp)
                .clip(AppShapes.medium)
                .background(colors.soft),
            contentAlignment = Alignment.Center,
        ) {
            Icon(imageVector = icon, contentDescription = null, tint = colors.purple, modifier = Modifier.size(24.dp))
        }
        Text(text = label, style = MaterialTheme.typography.labelMedium, color = colors.textPrimary)
    }
}

private fun dispatchUriAttachment(
    context: Context,
    uri: Uri,
    kind: String,
    maxBytes: Long,
    onTooLarge: () -> Unit,
    onReady: (filename: String, mimeType: String, sizeBytes: Long, kind: String, provider: () -> InputStream) -> Unit,
) {
    val resolver = context.contentResolver
    var filename = if (kind == "image") "image.png" else "file.bin"
    var sizeBytes = -1L

    runCatching {
        resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                val nameIdx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                val sizeIdx = c.getColumnIndex(OpenableColumns.SIZE)
                if (nameIdx >= 0) {
                    c.getString(nameIdx)?.takeIf { it.isNotBlank() }?.let { filename = it }
                }
                if (sizeIdx >= 0 && !c.isNull(sizeIdx)) {
                    sizeBytes = c.getLong(sizeIdx)
                }
            }
        }
    }

    val mimeType = resolver.getType(uri)
        ?: if (kind == "image") "image/png" else "application/octet-stream"

    // 某些图库 Uri 不带扩展名，按 MIME 补全以确保通过后端扩展名白名单
    if (kind == "image" && !filename.contains('.')) {
        val ext = when {
            mimeType.contains("jpeg") || mimeType.contains("jpg") -> ".jpg"
            mimeType.contains("webp") -> ".webp"
            mimeType.contains("gif") -> ".gif"
            else -> ".png"
        }
        filename += ext
    }

    if (sizeBytes > maxBytes) {
        onTooLarge()
        return
    }

    onReady(filename, mimeType, sizeBytes, kind) {
        try {
            resolver.openInputStream(uri)
                ?: throw java.io.IOException("无法读取所选文件")
        } catch (e: SecurityException) {
            throw java.io.IOException("无权读取所选文件", e)
        }
    }
}
