package com.example.myapplication.ui.feature.im

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.AutoStories
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.DeleteOutline
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.Groups
import androidx.compose.material.icons.outlined.PersonOutline
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.Shield
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.PullToRefreshDefaults
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.myapplication.data.im.ImTimeHelper
import com.example.myapplication.data.remote.dto.ImConversationDto
import com.example.myapplication.data.remote.dto.ImFriendDto
import com.example.myapplication.data.remote.dto.ImFriendRequestDto
import com.example.myapplication.data.remote.dto.ImUserSearchItemDto
import com.example.myapplication.ui.components.AppCircularProgress
import com.example.myapplication.ui.components.AppPrimaryButton
import com.example.myapplication.ui.components.AppTextField
import com.example.myapplication.ui.shell.formatBottomBarBadge
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme
import kotlinx.coroutines.delay

/**
 * 「消息」主界面：顶部「消息 / 通讯录」切换、会话筛选列表、用户搜索、好友申请、好友列表与内联隐私双开关。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ImScreen(
    state: ImUiState,
    onSelectTab: (ImMainTab) -> Unit,
    onSelectFilter: (ImConversationFilter) -> Unit,
    onRefresh: () -> Unit,
    onOpenConversation: (String) -> Unit,
    onSearchQueryChange: (String) -> Unit,
    onSubmitSearch: () -> Unit,
    onClearSearch: () -> Unit,
    onToggleStrangerDm: (Boolean) -> Unit,
    onToggleStrangerGroupInvite: (Boolean) -> Unit,
    onSendFriendRequest: (userId: Long?, username: String?, note: String) -> Unit,
    onAcceptFriendRequest: (String) -> Unit,
    onRejectFriendRequest: (String) -> Unit,
    onDeleteFriend: (Long) -> Unit,
    onOpenDm: (userId: Long?, username: String?) -> Unit,
    onCreateGroup: (name: String, memberIds: List<Long>, memberUsernames: List<String>, onSuccess: () -> Unit) -> Unit,
    onClearGroupActionError: () -> Unit = {},
    onDismissPrivacyBlock: () -> Unit,
    onDismissStatusMessage: () -> Unit,
    onDismissErrorMessage: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    var showNewChatSheet by remember { mutableStateOf(false) }
    var friendToDelete by remember { mutableStateOf<ImFriendDto?>(null) }
    var friendRequestTarget by remember { mutableStateOf<ImUserSearchItemDto?>(null) }
    var friendRequestNote by remember { mutableStateOf("") }

    LaunchedEffect(state.statusMessage) {
        if (state.statusMessage != null) {
            delay(3_000L)
            onDismissStatusMessage()
        }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .background(colors.page)
            .statusBarsPadding(),
    ) {
        // 顶栏：消息 / 通讯录切换 + 发起私聊/建群 + 刷新
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = AppDimens.ScreenPadding, end = 8.dp, top = 12.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier
                    .clip(AppShapes.extraSmall)
                    .background(colors.fill)
                    .padding(3.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                ImMainTab.entries.forEach { tab ->
                    val selected = tab == state.selectedTab
                    val badgeCount = if (tab == ImMainTab.Contacts) state.pendingFriendRequests else state.totalUnreadCount
                    val badge = formatBottomBarBadge(badgeCount)
                    Row(
                        modifier = Modifier
                            .clip(AppShapes.extraSmall)
                            .background(if (selected) colors.card else colors.fill)
                            .clickable(role = Role.Tab) { onSelectTab(tab) }
                            .padding(horizontal = 14.dp, vertical = 7.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        Text(
                            text = tab.label,
                            style = MaterialTheme.typography.labelMedium,
                            color = if (selected) colors.purpleDeep else colors.textSecondary,
                        )
                        if (badge != null) {
                            Box(
                                modifier = Modifier
                                    .defaultMinSize(minWidth = 16.dp, minHeight = 16.dp)
                                    .clip(CircleShape)
                                    .background(MaterialTheme.colorScheme.error)
                                    .padding(horizontal = 4.dp),
                                contentAlignment = Alignment.Center,
                            ) {
                                Text(
                                    text = badge,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onError,
                                )
                            }
                        }
                    }
                }
            }

            Spacer(Modifier.weight(1f))

            IconButton(
                onClick = {
                    onClearGroupActionError()
                    showNewChatSheet = true
                },
            ) {
                Icon(
                    imageVector = Icons.Outlined.Add,
                    contentDescription = "发起私聊或创建群聊",
                    tint = colors.purple,
                )
            }
            IconButton(
                onClick = onRefresh,
                enabled = !state.isRefreshing,
            ) {
                Icon(
                    imageVector = Icons.Outlined.Refresh,
                    contentDescription = "刷新消息",
                    tint = colors.textSecondary,
                )
            }
        }

        // 状态与错误提示条
        state.statusMessage?.let { msg ->
            ImNoticeBanner(
                text = msg,
                isError = false,
                onDismiss = onDismissStatusMessage,
            )
        }
        state.errorMessage?.let { err ->
            ImNoticeBanner(
                text = err,
                isError = true,
                onDismiss = onDismissErrorMessage,
            )
        }

        when (state.selectedTab) {
            ImMainTab.Conversations -> ConversationsPane(
                state = state,
                onSelectFilter = onSelectFilter,
                onRefresh = onRefresh,
                onOpenConversation = onOpenConversation,
                onOpenNewChat = {
                    onClearGroupActionError()
                    showNewChatSheet = true
                },
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f),
            )

            ImMainTab.Contacts -> ContactsPane(
                state = state,
                onRefresh = onRefresh,
                onSearchQueryChange = onSearchQueryChange,
                onSubmitSearch = onSubmitSearch,
                onClearSearch = onClearSearch,
                onToggleStrangerDm = onToggleStrangerDm,
                onToggleStrangerGroupInvite = onToggleStrangerGroupInvite,
                onOpenDm = onOpenDm,
                onRequestAddFriend = { user ->
                    friendRequestTarget = user
                    friendRequestNote = ""
                },
                onAcceptFriendRequest = onAcceptFriendRequest,
                onRejectFriendRequest = onRejectFriendRequest,
                onConfirmDeleteFriend = { friendToDelete = it },
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f),
            )
        }
    }

    if (showNewChatSheet) {
        ImNewChatOrGroupSheet(
            friends = state.friends,
            isSubmitting = state.isMutatingGroup,
            errorMessage = state.groupActionError,
            onOpenDmByUsername = { username ->
                showNewChatSheet = false
                onOpenDm(null, username)
            },
            onOpenDmByUserId = { uid ->
                showNewChatSheet = false
                onOpenDm(uid, null)
            },
            onCreateGroup = { name, ids, names ->
                onCreateGroup(name, ids, names) {
                    showNewChatSheet = false
                }
            },
            onDismiss = { showNewChatSheet = false },
        )
    }

    state.privacyBlockPrompt?.let { prompt ->
        ImPrivacyBlockDialog(
            prompt = prompt,
            onSendFriendRequest = { uid, uname ->
                onSendFriendRequest(uid, uname, "")
            },
            onDismiss = onDismissPrivacyBlock,
        )
    }

    friendRequestTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { friendRequestTarget = null },
            containerColor = colors.card,
            title = { Text("添加好友：${target.usernameOrFallback}") },
            text = {
                AppTextField(
                    value = friendRequestNote,
                    onValueChange = { friendRequestNote = it },
                    label = "验证附言（可选）",
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        val u = target
                        val note = friendRequestNote.trim()
                        friendRequestTarget = null
                        onSendFriendRequest(u.userId, u.usernameOrFallback, note)
                    },
                ) {
                    Text("发送申请", color = colors.purple)
                }
            },
            dismissButton = {
                TextButton(onClick = { friendRequestTarget = null }) {
                    Text("取消", color = colors.textSecondary)
                }
            },
        )
    }

    friendToDelete?.let { friend ->
        AlertDialog(
            onDismissRequest = { friendToDelete = null },
            containerColor = colors.card,
            title = { Text("删除好友") },
            text = {
                Text(
                    text = "确定删除好友「${friend.usernameOrFallback}」吗？历史私聊记录不会被删除。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        val uid = friend.userId
                        friendToDelete = null
                        onDeleteFriend(uid)
                    },
                ) {
                    Text("确认删除", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = {
                TextButton(onClick = { friendToDelete = null }) {
                    Text("取消", color = colors.textSecondary)
                }
            },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ConversationsPane(
    state: ImUiState,
    onSelectFilter: (ImConversationFilter) -> Unit,
    onRefresh: () -> Unit,
    onOpenConversation: (String) -> Unit,
    onOpenNewChat: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    val pullState = rememberPullToRefreshState()
    val filtered = state.filteredConversations

    Column(modifier = modifier) {
        LazyRow(
            contentPadding = PaddingValues(horizontal = AppDimens.ScreenPadding, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            items(ImConversationFilter.entries, key = { "f_${it.name}" }) { filter ->
                val selected = filter == state.conversationFilter
                Box(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(if (selected) colors.soft else colors.card)
                        .border(
                            1.dp,
                            if (selected) colors.softBorder else colors.line,
                            AppShapes.extraSmall,
                        )
                        .clickable(role = Role.Button) { onSelectFilter(filter) }
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    Text(
                        text = filter.label,
                        style = MaterialTheme.typography.labelMedium,
                        color = if (selected) colors.purpleDeep else colors.textSecondary,
                    )
                }
            }
        }

        PullToRefreshBox(
            isRefreshing = state.isRefreshing,
            onRefresh = onRefresh,
            state = pullState,
            indicator = {
                PullToRefreshDefaults.Indicator(
                    state = pullState,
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
                state.isLoadingConversations && filtered.isEmpty() -> {
                    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                        AppCircularProgress(diameter = 28.dp, color = colors.purple, strokeWidth = 2.5.dp)
                    }
                }

                state.conversationsError != null && state.conversations.isEmpty() -> {
                    Column(
                        modifier = Modifier
                            .align(Alignment.Center)
                            .padding(24.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Text(
                            text = state.conversationsError,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.error,
                        )
                        AppPrimaryButton(
                            text = "重新加载",
                            onClick = onRefresh,
                            modifier = Modifier.width(150.dp),
                        )
                    }
                }

                filtered.isEmpty() -> {
                    Column(
                        modifier = Modifier
                            .align(Alignment.Center)
                            .padding(24.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.Forum,
                            contentDescription = null,
                            tint = colors.textHint,
                            modifier = Modifier.size(36.dp),
                        )
                        Text(
                            text = if (state.conversationFilter == ImConversationFilter.All) {
                                "暂无会话，去发起私聊或加入协作群吧"
                            } else {
                                "当前分类下暂无会话"
                            },
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.textSecondary,
                        )
                        AppPrimaryButton(
                            text = "发起私聊 / 建群",
                            onClick = onOpenNewChat,
                            modifier = Modifier.width(180.dp),
                        )
                    }
                }

                else -> {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        contentPadding = PaddingValues(
                            horizontal = AppDimens.ScreenPadding,
                            vertical = 8.dp,
                        ),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        items(filtered, key = { it.id }) { conv ->
                            ConversationItemCard(
                                conversation = conv,
                                onClick = { onOpenConversation(conv.id) },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ConversationItemCard(
    conversation: ImConversationDto,
    onClick: () -> Unit,
) {
    val colors = AppTheme.colors
    val avatarIcon = when {
        conversation.isLibraryGroup -> Icons.Outlined.AutoStories
        conversation.isGroup -> Icons.Outlined.Groups
        else -> Icons.Outlined.PersonOutline
    }
    val typeTag = when {
        conversation.isLibraryGroup -> "协作群"
        conversation.isGroup -> "学习群"
        else -> null
    }
    val unreadBadge = formatBottomBarBadge(conversation.unreadCount)
    val timeText = ImTimeHelper.formatShortTime(conversation.lastMessageAt ?: conversation.updatedAt)

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.medium)
            .background(colors.card)
            .border(1.dp, colors.line, AppShapes.medium)
            .clickable(role = Role.Button, onClick = onClick)
            .padding(14.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(
            modifier = Modifier
                .size(44.dp)
                .clip(CircleShape)
                .background(if (conversation.isLibraryGroup) colors.soft else colors.fill),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                imageVector = avatarIcon,
                contentDescription = null,
                tint = if (conversation.isDm) colors.textSecondary else colors.purple,
                modifier = Modifier.size(22.dp),
            )
        }

        Column(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(
                    modifier = Modifier.weight(1f),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(
                        text = conversation.resolvedTitle(),
                        style = MaterialTheme.typography.titleSmall,
                        color = colors.textPrimary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    if (typeTag != null) {
                        Box(
                            modifier = Modifier
                                .clip(AppShapes.extraSmall)
                                .background(colors.soft)
                                .padding(horizontal = 6.dp, vertical = 1.dp),
                        ) {
                            Text(
                                text = typeTag,
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.purpleDeep,
                                maxLines = 1,
                                softWrap = false,
                            )
                        }
                    }
                    if (conversation.archived) {
                        Box(
                            modifier = Modifier
                                .clip(AppShapes.extraSmall)
                                .background(colors.fill)
                                .padding(horizontal = 6.dp, vertical = 1.dp),
                        ) {
                            Text(
                                text = "已归档",
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.textHint,
                                maxLines = 1,
                                softWrap = false,
                            )
                        }
                    }
                }
                if (timeText.isNotBlank()) {
                    Text(
                        text = timeText,
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.textHint,
                        maxLines = 1,
                        softWrap = false,
                    )
                }
            }

            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                if (conversation.hasUnreadMention) {
                    Text(
                        text = "[有人@我]",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.error,
                    )
                }
                val preview = buildString {
                    val sender = conversation.lastSenderName?.takeIf { !conversation.isDm && it.isNotBlank() }
                    val body = conversation.previewOrEmpty()
                    if (body.isNotBlank()) {
                        if (sender != null && !body.contains("撤回了一条消息")) {
                            append("$sender: ")
                        }
                        append(body)
                    } else {
                        append("暂无消息")
                    }
                }
                Text(
                    text = preview,
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                if (unreadBadge != null) {
                    Box(
                        modifier = Modifier
                            .defaultMinSize(minWidth = 20.dp, minHeight = 20.dp)
                            .clip(CircleShape)
                            .background(MaterialTheme.colorScheme.error)
                            .padding(horizontal = 5.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            text = unreadBadge,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onError,
                        )
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ContactsPane(
    state: ImUiState,
    onRefresh: () -> Unit,
    onSearchQueryChange: (String) -> Unit,
    onSubmitSearch: () -> Unit,
    onClearSearch: () -> Unit,
    onToggleStrangerDm: (Boolean) -> Unit,
    onToggleStrangerGroupInvite: (Boolean) -> Unit,
    onOpenDm: (userId: Long?, username: String?) -> Unit,
    onRequestAddFriend: (ImUserSearchItemDto) -> Unit,
    onAcceptFriendRequest: (String) -> Unit,
    onRejectFriendRequest: (String) -> Unit,
    onConfirmDeleteFriend: (ImFriendDto) -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    val pullState = rememberPullToRefreshState()

    PullToRefreshBox(
        isRefreshing = state.isRefreshing,
        onRefresh = onRefresh,
        state = pullState,
        indicator = {
            PullToRefreshDefaults.Indicator(
                state = pullState,
                isRefreshing = state.isRefreshing,
                containerColor = colors.card,
                color = colors.purple,
                modifier = Modifier.align(Alignment.TopCenter),
            )
        },
        modifier = modifier,
    ) {
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(AppDimens.ScreenPadding),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // 1. 搜索用户
            item(key = "contacts_search") {
                ImUserSearchBar(
                    query = state.searchQuery,
                    onQueryChange = onSearchQueryChange,
                    onSubmit = onSubmitSearch,
                    onClear = onClearSearch,
                )
            }

            if (state.isSearchingUsers) {
                item(key = "contacts_searching") {
                    Box(Modifier.fillMaxWidth().padding(12.dp), contentAlignment = Alignment.Center) {
                        AppCircularProgress(diameter = 22.dp, color = colors.purple, strokeWidth = 2.dp)
                    }
                }
            } else if (state.searchError != null) {
                item(key = "contacts_search_err") {
                    Text(
                        text = state.searchError,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error,
                    )
                }
            } else if (state.hasSearched) {
                if (state.searchResults.isEmpty()) {
                    item(key = "contacts_search_empty") {
                        Text(
                            text = "未找到匹配的用户",
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.textHint,
                        )
                    }
                } else {
                    items(state.searchResults, key = { "sr_${it.userId}" }) { user ->
                        SearchUserCard(
                            user = user,
                            onDirectDm = { onOpenDm(user.userId, user.usernameOrFallback) },
                            onAddFriend = { onRequestAddFriend(user) },
                            onAcceptIncoming = { reqId -> onAcceptFriendRequest(reqId) },
                        )
                    }
                }
            }

            // 2. 内联隐私双开关
            item(key = "contacts_privacy") {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(AppShapes.medium)
                        .background(colors.card)
                        .border(1.dp, colors.line, AppShapes.medium)
                        .padding(14.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Outlined.Shield,
                            contentDescription = null,
                            tint = colors.purple,
                            modifier = Modifier.size(18.dp),
                        )
                        Text(
                            text = "陌生人隐私设置",
                            style = MaterialTheme.typography.titleSmall,
                            color = colors.textPrimary,
                        )
                    }
                    PrivacySwitchRow(
                        title = "允许陌生人发起私聊",
                        subtitle = "关闭后仅好友可向您新建私聊或发送私聊消息",
                        checked = state.settings.allowStrangerDm,
                        enabled = !state.isUpdatingSettings,
                        onCheckedChange = onToggleStrangerDm,
                    )
                    Box(Modifier.fillMaxWidth().height(1.dp).background(colors.line))
                    PrivacySwitchRow(
                        title = "允许陌生人拉我进群",
                        subtitle = "关闭后非好友无法将您拉入自建学习群",
                        checked = state.settings.allowStrangerGroupInvite,
                        enabled = !state.isUpdatingSettings,
                        onCheckedChange = onToggleStrangerGroupInvite,
                    )
                }
            }

            // 3. 待处理好友申请
            if (state.incomingRequests.isNotEmpty() || state.outgoingRequests.isNotEmpty()) {
                item(key = "contacts_req_header") {
                    Text(
                        text = "好友申请（${state.incomingRequests.size} 待处理 / ${state.outgoingRequests.size} 已发出）",
                        style = MaterialTheme.typography.titleSmall,
                        color = colors.textPrimary,
                    )
                }
                items(state.incomingRequests, key = { "inc_${it.id}" }) { req ->
                    IncomingRequestCard(
                        request = req,
                        onAccept = { onAcceptFriendRequest(req.id) },
                        onReject = { onRejectFriendRequest(req.id) },
                    )
                }
                items(state.outgoingRequests, key = { "out_${it.id}" }) { req ->
                    OutgoingRequestCard(request = req)
                }
            }

            // 4. 我的好友列表
            item(key = "contacts_friends_header") {
                Text(
                    text = "我的好友（${state.friends.size}）",
                    style = MaterialTheme.typography.titleSmall,
                    color = colors.textPrimary,
                )
            }
            if (state.friends.isEmpty()) {
                item(key = "contacts_friends_empty") {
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
                            text = "暂无好友，可搜索用户名添加好友或直接发起私聊",
                            style = MaterialTheme.typography.bodyMedium,
                            color = colors.textHint,
                        )
                    }
                }
            } else {
                items(state.friends, key = { "fr_${it.userId}" }) { friend ->
                    FriendCard(
                        friend = friend,
                        onOpenDm = { onOpenDm(friend.userId, friend.usernameOrFallback) },
                        onDelete = { onConfirmDeleteFriend(friend) },
                    )
                }
            }
        }
    }
}

@Composable
private fun ImUserSearchBar(
    query: String,
    onQueryChange: (String) -> Unit,
    onSubmit: () -> Unit,
    onClear: () -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier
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
        Box(modifier = Modifier.weight(1f), contentAlignment = Alignment.CenterStart) {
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
                            text = "搜索用户名，发起私聊或加好友…",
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
            IconButton(onClick = onClear, modifier = Modifier.size(28.dp)) {
                Icon(Icons.Outlined.Close, contentDescription = "清空搜索", tint = colors.textHint, modifier = Modifier.size(16.dp))
            }
        }
        Box(
            modifier = Modifier
                .clip(AppShapes.small)
                .background(colors.soft)
                .clickable(role = Role.Button, onClick = onSubmit)
                .padding(horizontal = 10.dp, vertical = 6.dp),
        ) {
            Text("搜索", style = MaterialTheme.typography.labelMedium, color = colors.purpleDeep)
        }
    }
}

@Composable
private fun PrivacySwitchRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    enabled: Boolean,
    onCheckedChange: (Boolean) -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(text = title, style = MaterialTheme.typography.bodyLarge, color = colors.textPrimary)
            Text(text = subtitle, style = MaterialTheme.typography.bodyMedium, color = colors.textSecondary)
        }
        Switch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            enabled = enabled,
            colors = SwitchDefaults.colors(
                checkedThumbColor = MaterialTheme.colorScheme.onPrimary,
                checkedTrackColor = colors.purple,
                uncheckedThumbColor = colors.card,
                uncheckedTrackColor = colors.borderStrong,
            ),
        )
    }
}

@Composable
private fun SearchUserCard(
    user: ImUserSearchItemDto,
    onDirectDm: () -> Unit,
    onAddFriend: () -> Unit,
    onAcceptIncoming: (String) -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.medium)
            .background(colors.card)
            .border(1.dp, colors.line, AppShapes.medium)
            .padding(12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                text = user.usernameOrFallback,
                style = MaterialTheme.typography.titleSmall,
                color = colors.textPrimary,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            val statusText = when {
                user.isFriend -> "已是好友"
                !user.allowStrangerDm -> "仅好友可私聊"
                else -> "可直接私聊"
            }
            Text(
                text = statusText,
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
            )
        }

        Box(
            modifier = Modifier
                .clip(AppShapes.extraSmall)
                .background(colors.soft)
                .clickable(role = Role.Button, onClick = onDirectDm)
                .padding(horizontal = 10.dp, vertical = 6.dp),
        ) {
            Text("私聊", style = MaterialTheme.typography.labelMedium, color = colors.purpleDeep)
        }

        when {
            user.isFriend -> {
                Text("好友", style = MaterialTheme.typography.labelSmall, color = colors.success)
            }

            user.pendingRequestDirection == "outgoing" -> {
                Text("待通过", style = MaterialTheme.typography.labelSmall, color = colors.textHint)
            }

            user.pendingRequestDirection == "incoming" && !user.pendingRequestId.isNullOrBlank() -> {
                Box(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.purple)
                        .clickable(role = Role.Button) { onAcceptIncoming(user.pendingRequestId) }
                        .padding(horizontal = 10.dp, vertical = 6.dp),
                ) {
                    Text("同意", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onPrimary)
                }
            }

            else -> {
                Box(
                    modifier = Modifier
                        .clip(AppShapes.extraSmall)
                        .background(colors.fill)
                        .clickable(role = Role.Button, onClick = onAddFriend)
                        .padding(horizontal = 10.dp, vertical = 6.dp),
                ) {
                    Text("加好友", style = MaterialTheme.typography.labelMedium, color = colors.textPrimary)
                }
            }
        }
    }
}

@Composable
private fun IncomingRequestCard(
    request: ImFriendRequestDto,
    onAccept: () -> Unit,
    onReject: () -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.medium)
            .background(colors.card)
            .border(1.dp, colors.softBorder, AppShapes.medium)
            .padding(12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = request.fromUsernameOrFallback,
                style = MaterialTheme.typography.titleSmall,
                color = colors.textPrimary,
            )
            Text(
                text = request.noteOrEmpty().ifBlank { "请求添加您为好友" },
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
        TextButton(onClick = onReject) {
            Text("拒绝", color = colors.textSecondary)
        }
        Box(
            modifier = Modifier
                .clip(AppShapes.extraSmall)
                .background(colors.purple)
                .clickable(role = Role.Button, onClick = onAccept)
                .padding(horizontal = 12.dp, vertical = 6.dp),
        ) {
            Text("同意", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onPrimary)
        }
    }
}

@Composable
private fun OutgoingRequestCard(request: ImFriendRequestDto) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.medium)
            .background(colors.card)
            .border(1.dp, colors.line, AppShapes.medium)
            .padding(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = "申请添加 ${request.toUsernameOrFallback}",
                style = MaterialTheme.typography.bodyLarge,
                color = colors.textPrimary,
            )
            if (request.noteOrEmpty().isNotBlank()) {
                Text(
                    text = request.noteOrEmpty(),
                    style = MaterialTheme.typography.bodyMedium,
                    color = colors.textSecondary,
                )
            }
        }
        Text("等待通过", style = MaterialTheme.typography.labelSmall, color = colors.textHint)
    }
}

@Composable
private fun FriendCard(
    friend: ImFriendDto,
    onOpenDm: () -> Unit,
    onDelete: () -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.medium)
            .background(colors.card)
            .border(1.dp, colors.line, AppShapes.medium)
            .clickable(role = Role.Button, onClick = onOpenDm)
            .padding(horizontal = 14.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Box(
            modifier = Modifier
                .size(36.dp)
                .clip(CircleShape)
                .background(colors.soft),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                imageVector = Icons.Outlined.PersonOutline,
                contentDescription = null,
                tint = colors.purple,
                modifier = Modifier.size(18.dp),
            )
        }
        Text(
            text = friend.usernameOrFallback,
            style = MaterialTheme.typography.titleSmall,
            color = colors.textPrimary,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Box(
            modifier = Modifier
                .clip(AppShapes.extraSmall)
                .background(colors.soft)
                .clickable(role = Role.Button, onClick = onOpenDm)
                .padding(horizontal = 10.dp, vertical = 5.dp),
        ) {
            Text("私聊", style = MaterialTheme.typography.labelMedium, color = colors.purpleDeep)
        }
        IconButton(onClick = onDelete, modifier = Modifier.size(32.dp)) {
            Icon(
                imageVector = Icons.Outlined.DeleteOutline,
                contentDescription = "删除好友",
                tint = colors.textHint,
                modifier = Modifier.size(18.dp),
            )
        }
    }
}

@Composable
internal fun ImNoticeBanner(
    text: String,
    isError: Boolean,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    val borderColor = if (isError) MaterialTheme.colorScheme.error else colors.softBorder
    val bgColor = if (isError) colors.card else colors.soft
    val textColor = if (isError) MaterialTheme.colorScheme.error else colors.purpleDeep

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = AppDimens.ScreenPadding, vertical = 4.dp)
            .clip(AppShapes.small)
            .background(bgColor)
            .border(1.dp, borderColor, AppShapes.small)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = text,
            style = MaterialTheme.typography.bodyMedium,
            color = textColor,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Icon(
            imageVector = Icons.Outlined.Close,
            contentDescription = "关闭提示",
            tint = textColor,
            modifier = Modifier
                .size(16.dp)
                .clickable(role = Role.Button, onClick = onDismiss),
        )
    }
}
