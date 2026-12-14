package com.example.myapplication.ui.shell

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.ime
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.viewmodel.compose.viewModel
import com.example.myapplication.data.AppContainer
import com.example.myapplication.data.im.ImRepository
import com.example.myapplication.data.library.LibrarySessionState
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.ui.feature.chat.ChatScreen
import com.example.myapplication.ui.feature.chat.ChatUiState
import com.example.myapplication.ui.feature.chat.ChatViewModel
import com.example.myapplication.ui.feature.chat.ConversationDrawerSheet
import com.example.myapplication.ui.feature.chat.KbContextSheet
import com.example.myapplication.ui.feature.discover.DiscoverScreen
import com.example.myapplication.ui.feature.discover.DiscoverUiState
import com.example.myapplication.ui.feature.discover.DiscoverViewModel
import com.example.myapplication.ui.feature.discover.PlazaDetailSheet
import com.example.myapplication.ui.feature.graph.GraphScreen
import com.example.myapplication.ui.feature.im.ImChatRoomScreen
import com.example.myapplication.ui.feature.im.ImScreen
import com.example.myapplication.ui.feature.im.ImUiState
import com.example.myapplication.ui.feature.im.ImViewModel
import com.example.myapplication.ui.feature.login.LoginScreen
import com.example.myapplication.ui.feature.login.LoginViewModel
import com.example.myapplication.ui.feature.me.MeScreen
import com.example.myapplication.ui.feature.progress.ProgressScreen
import com.example.myapplication.ui.feature.quiz.QuizScreen
import com.example.myapplication.ui.theme.AppTheme
import kotlinx.coroutines.launch

/**
 * App 的最外层：决定显示"登录页"还是"主界面"。
 */
@Composable
fun AppRoot(container: AppContainer) {
    val loginViewModel: LoginViewModel = viewModel(
        factory = LoginViewModel.factory(container.authRepository),
    )
    val loginState by loginViewModel.uiState.collectAsState()

    if (loginState.loggedInAs != null) {
        AppScaffold(
            container = container,
            userName = loginState.loggedInAs.orEmpty(),
            onLogout = loginViewModel::logout,
        )
    } else {
        LoginScreen(
            state = loginState,
            onUsernameChange = loginViewModel::onUsernameChange,
            onPasswordChange = loginViewModel::onPasswordChange,
            onToggleMode = loginViewModel::toggleMode,
            onSubmit = loginViewModel::submit,
        )
    }
}

/**
 * 主界面壳：左侧会话抽屉 + 内容区 + 底栏 + 提升至顶层的 [PlazaDetailSheet] 与 [KbContextSheet]。
 *
 * `ChatViewModel` / `DiscoverViewModel` / `ImViewModel` 均以 `$userName` 作为 key，
 * 确保切换账号时彻底隔离各自的内存状态与实时流。
 */
@Composable
fun AppScaffold(
    container: AppContainer,
    userName: String,
    onLogout: () -> Unit,
) {
    var currentRoute by rememberSaveable { mutableStateOf(TabDestination.Default.route) }
    val current = TabDestination.fromRoute(currentRoute) ?: TabDestination.Default

    val chatViewModel: ChatViewModel = viewModel(
        key = "chat:$userName",
        factory = chatViewModelFactory(container, userName),
    )
    val chatState by chatViewModel.uiState.collectAsState()

    val discoverViewModel: DiscoverViewModel = viewModel(
        key = "discover:$userName",
        factory = DiscoverViewModel.factory(
            libraryApi = container.libraryApi,
            libraryRepository = container.libraryRepository,
        ),
    )
    val discoverState by discoverViewModel.uiState.collectAsState()

    val imViewModel: ImViewModel = viewModel(
        key = "im:$userName",
        factory = ImViewModel.factory(
            repository = container.imRepository,
            ownerUserName = userName,
        ),
    )
    val imState by imViewModel.uiState.collectAsState()
    val libraryState by container.libraryRepository.state.collectAsState()

    val drawerState = rememberDrawerState(initialValue = DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    val imeVisible = WindowInsets.ime.getBottom(LocalDensity.current) > 0
    var showKbPicker by remember { mutableStateOf(false) }
    var meCollabGroupError by remember(userName) { mutableStateOf<String?>(null) }

    // 登录后启动知识库与 IM 实时通道
    LaunchedEffect(userName) {
        container.libraryRepository.refresh(userName)
        container.imRepository.start(userName)
    }

    // 前后台恢复时触发 IM 增量补偿（会话 + 活跃房间尾部 30 条 + recalled_ids）
    val lifecycleOwner = LocalLifecycleOwner.current
    DisposableEffect(lifecycleOwner, userName) {
        var resumedOnce = false
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                if (resumedOnce) {
                    scope.launch { container.imRepository.syncOnReconnect() }
                } else {
                    resumedOnce = true
                }
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }

    val switchToLibrary: (String) -> Unit = { targetLibraryId ->
        container.libraryRepository.selectLibrary(targetLibraryId, allowUncached = true)
        if (container.libraryRepository.state.value.libraries.none { it.id == targetLibraryId }) {
            scope.launch {
                container.libraryRepository.selectAndRefreshIfMissing(userName, targetLibraryId)
            }
        }
    }

    val handleLogout: () -> Unit = {
        meCollabGroupError = null
        chatViewModel.stopStreaming()
        container.imRepository.clear()
        container.libraryRepository.clear()
        onLogout()
    }

    LaunchedEffect(current) {
        if (current != TabDestination.Chat && drawerState.isOpen) {
            drawerState.close()
        }
        if (current != TabDestination.Messages) {
            imViewModel.dismissStatusMessage()
        }
    }

    ModalNavigationDrawer(
        drawerState = drawerState,
        gesturesEnabled = current == TabDestination.Chat && !imeVisible,
        drawerContent = {
            ConversationDrawerSheet(
                state = chatState,
                onNewChat = {
                    chatViewModel.newChat()
                    scope.launch { drawerState.close() }
                },
                onSelectConversation = { id ->
                    chatViewModel.switchConversation(id)
                    scope.launch { drawerState.close() }
                },
                onRenameConversation = chatViewModel::renameConversation,
                onDeleteConversation = chatViewModel::deleteConversation,
                onSearchChange = chatViewModel::onConversationSearchChange,
                onRefresh = { chatViewModel.refreshConversations(showLoading = true) },
                onLogout = {
                    scope.launch { drawerState.close() }
                    handleLogout()
                },
            )
        },
    ) {
        AppScaffoldContent(
            current = current,
            onSelectTab = { currentRoute = it.route },
            userName = userName,
            imeVisible = imeVisible,
            chatState = chatState,
            chatViewModel = chatViewModel,
            discoverState = discoverState,
            discoverViewModel = discoverViewModel,
            imState = imState,
            imViewModel = imViewModel,
            imRepository = container.imRepository,
            libraryState = libraryState,
            onSelectLibrary = container.libraryRepository::selectLibrary,
            onCreateLibrary = { name, subjects, description ->
                when (val res = container.libraryRepository.createLibrary(name, subjects, description)) {
                    is ApiResult.Success -> null
                    is ApiResult.Failure -> res.error.message
                }
            },
            onUpdateLibrary = { libraryId, name, subjects, description ->
                when (val res = container.libraryRepository.updateLibrary(libraryId, name, subjects, description)) {
                    is ApiResult.Success -> {
                        if (res.value.isPublic) discoverViewModel.refresh()
                        null
                    }
                    is ApiResult.Failure -> res.error.message
                }
            },
            onPublishLibrary = { libraryId, subjects, description ->
                when (val res = container.libraryRepository.publishLibrary(libraryId, description, subjects)) {
                    is ApiResult.Success -> {
                        discoverViewModel.refresh()
                        null
                    }
                    is ApiResult.Failure -> res.error.message
                }
            },
            onUnpublishLibrary = { libraryId ->
                when (val res = container.libraryRepository.unpublishLibrary(libraryId)) {
                    is ApiResult.Success -> {
                        discoverViewModel.refresh()
                        null
                    }
                    is ApiResult.Failure -> res.error.message
                }
            },
            onOpenLibraryGroup = { libraryId ->
                meCollabGroupError = null
                imViewModel.openLibraryGroup(
                    libraryId = libraryId,
                    onOpened = {
                        meCollabGroupError = null
                        currentRoute = TabDestination.Messages.route
                    },
                    onError = { err ->
                        meCollabGroupError = err
                    },
                )
            },
            meCollabGroupError = meCollabGroupError,
            onDismissMeCollabGroupError = { meCollabGroupError = null },
            onOpenLibraryCardFromIm = { libraryId, isPublic ->
                val isOwnedOrMember = libraryState.libraries.any { it.id == libraryId }
                when {
                    isOwnedOrMember -> {
                        switchToLibrary(libraryId)
                        imViewModel.closeConversation()
                        currentRoute = TabDestination.Chat.route
                    }

                    isPublic -> {
                        // 公开库唤起提升至顶层的 PlazaDetailSheet
                        discoverViewModel.openDetail(libraryId)
                    }

                    else -> {
                        imViewModel.showStatusMessage("该知识库当前为私密")
                    }
                }
            },
            onRefreshLibraries = {
                scope.launch { container.libraryRepository.refresh(userName) }
            },
            onOpenDrawer = {
                chatViewModel.refreshConversations(showLoading = chatState.conversations.isEmpty())
                scope.launch { drawerState.open() }
            },
            onOpenKbPicker = {
                chatViewModel.loadKbTree()
                showKbPicker = true
            },
            onLogout = handleLogout,
        )
    }

    if (showKbPicker) {
        KbContextSheet(
            nodes = chatState.kbTree,
            currentScope = chatState.kbContext,
            isLoading = chatState.isLoadingKbTree,
            errorMessage = chatState.kbError,
            onSelectNode = { id, name ->
                chatViewModel.selectKbNode(id, name) {
                    showKbPicker = false
                }
            },
            onClearScope = chatViewModel::clearKbContext,
            onRefresh = chatViewModel::loadKbTree,
            onDismiss = { showKbPicker = false },
        )
    }

    // 提升至 AppScaffold 层的共享 PlazaDetailSheet（「发现」广场与「消息」知识库分享卡片共用）
    if (discoverState.isDetailSheetVisible) {
        PlazaDetailSheet(
            state = discoverState,
            onDismiss = discoverViewModel::dismissDetail,
            onRetryDetail = {
                discoverState.detailTargetId?.let(discoverViewModel::openDetail)
            },
            onFork = discoverViewModel::forkCurrentDetail,
            onSwitchToForkedAndChat = { forkedLibraryId ->
                switchToLibrary(forkedLibraryId)
                discoverViewModel.dismissDetail()
                imViewModel.closeConversation()
                currentRoute = TabDestination.Chat.route
            },
        )
    }
}

/**
 * 布局与状态分开，方便 `@Preview` 直接传 [current] 渲染任意 tab。
 */
@Composable
private fun AppScaffoldContent(
    current: TabDestination,
    onSelectTab: (TabDestination) -> Unit,
    userName: String,
    imeVisible: Boolean,
    chatState: ChatUiState,
    chatViewModel: ChatViewModel,
    discoverState: DiscoverUiState,
    discoverViewModel: DiscoverViewModel,
    imState: ImUiState,
    imViewModel: ImViewModel,
    imRepository: ImRepository,
    libraryState: LibrarySessionState,
    onSelectLibrary: (String) -> Unit,
    onCreateLibrary: suspend (name: String, subjects: List<String>, description: String) -> String?,
    onUpdateLibrary: suspend (libraryId: String, name: String, subjects: List<String>, description: String) -> String?,
    onPublishLibrary: suspend (libraryId: String, subjects: List<String>, description: String) -> String?,
    onUnpublishLibrary: suspend (libraryId: String) -> String?,
    onOpenLibraryGroup: (String) -> Unit,
    meCollabGroupError: String?,
    onDismissMeCollabGroupError: () -> Unit,
    onOpenLibraryCardFromIm: (libraryId: String, isPublic: Boolean) -> Unit,
    onRefreshLibraries: () -> Unit,
    onOpenDrawer: () -> Unit,
    onOpenKbPicker: () -> Unit,
    onLogout: () -> Unit,
) {
    val colors = AppTheme.colors
    val showBottomBar = !(current == TabDestination.Chat && imeVisible) &&
        !(current == TabDestination.Messages && imState.isInChatRoom)

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(colors.page),
    ) {
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f),
        ) {
            when (current) {
                TabDestination.Chat -> {
                    ChatScreen(
                        state = chatState,
                        onInputChange = chatViewModel::onInputChange,
                        onSend = chatViewModel::send,
                        onStop = chatViewModel::stopStreaming,
                        onNewChat = chatViewModel::newChat,
                        onOpenDrawer = onOpenDrawer,
                        onOpenKbPicker = onOpenKbPicker,
                        onClearKbContext = chatViewModel::clearKbContext,
                        onRetry = chatViewModel::retryLast,
                        onPickSuggestion = chatViewModel::sendSuggestion,
                        onToggleToolbar = chatViewModel::toggleMessageToolbar,
                        onDismissToolbar = chatViewModel::dismissToolbar,
                        onQuote = { messageId, selected ->
                            val whole = chatState.messages.firstOrNull { it.id == messageId }
                            val text = selected ?: whole?.content.orEmpty()
                            val clean = if (whole?.role == com.example.myapplication.data.chat.ChatMessage.Role.User) {
                                com.example.myapplication.ui.feature.chat.QuotedMessageBuilder
                                    .split(text).second
                            } else {
                                text
                            }
                            chatViewModel.setQuote(
                                messageId = messageId,
                                text = clean,
                                isWholeMessage = selected == null,
                            )
                        },
                        onClearQuote = chatViewModel::clearQuote,
                        onHighlightMessage = chatViewModel::highlightMessage,
                    )
                }

                TabDestination.Discover -> DiscoverScreen(
                    state = discoverState,
                    onQueryChange = discoverViewModel::onQueryChange,
                    onSubmitSearch = discoverViewModel::submitSearch,
                    onClearQuery = discoverViewModel::clearQuery,
                    onSelectSubject = discoverViewModel::selectSubject,
                    onResetFilters = discoverViewModel::resetFilters,
                    onSelectSort = discoverViewModel::selectSort,
                    onRefresh = discoverViewModel::refresh,
                    onRetry = discoverViewModel::retry,
                    onLoadMore = discoverViewModel::loadMore,
                    onOpenDetail = discoverViewModel::openDetail,
                    onDismissStatusNotice = discoverViewModel::dismissStatusNotice,
                )

                TabDestination.Messages -> {
                    if (imState.isInChatRoom) {
                        ImChatRoomScreen(
                            state = imState,
                            repository = imRepository,
                            userLibraries = libraryState.libraries,
                            onBack = { imViewModel.closeConversation() },
                            onLoadOlder = imViewModel::loadOlderMessages,
                            onListAtBottomChanged = imViewModel::onListAtBottomChanged,
                            onComposerTextChange = imViewModel::onComposerTextChange,
                            onSendText = imViewModel::sendTextMessage,
                            onSendAttachment = { name, mime, size, kind, provider ->
                                imViewModel.sendAttachment(name, mime, size, kind, provider)
                            },
                            onSendLibraryCard = { libId -> imViewModel.sendLibraryCard(libId) },
                            onSendNodeCard = { libId, nodeId -> imViewModel.sendNodeCard(libId, nodeId) },
                            onLoadLibraryNodes = imViewModel::loadLibraryNodesForShare,
                            onSetReplyTarget = imViewModel::setReplyTarget,
                            onToggleMentionPicker = imViewModel::toggleMentionPicker,
                            onAddMentionMember = imViewModel::addMentionMember,
                            onSelectMentionAll = imViewModel::selectMentionAll,
                            onClearMentions = imViewModel::clearMentions,
                            onRecallMessage = imViewModel::recallMessage,
                            onRenameGroup = { name -> imViewModel.renameActiveGroup(name) },
                            onAddGroupMembers = { names -> imViewModel.addMembersToActiveGroup(usernames = names) },
                            onRemoveGroupMember = { uid ->
                                imViewModel.removeMemberFromActiveGroup(uid) {
                                    imViewModel.closeConversation(preserveStatusMessage = true)
                                }
                            },
                            onDissolveGroup = {
                                imViewModel.dissolveActiveGroup {
                                    imViewModel.closeConversation(preserveStatusMessage = true)
                                }
                            },
                            onOpenMemberDm = { uid -> imViewModel.openDm(targetUserId = uid) },
                            onOpenLibraryCard = onOpenLibraryCardFromIm,
                            onSendFriendRequest = { uid, uname ->
                                imViewModel.sendFriendRequest(targetUserId = uid, targetUsername = uname)
                            },
                            onShowStatus = imViewModel::showStatusMessage,
                            onClearGroupActionError = imViewModel::clearGroupActionError,
                            onDismissPrivacyBlock = imViewModel::dismissPrivacyBlockPrompt,
                            onDismissStatus = imViewModel::dismissStatusMessage,
                            onDismissError = imViewModel::dismissErrorMessage,
                        )
                    } else {
                        ImScreen(
                            state = imState,
                            onSelectTab = imViewModel::selectTab,
                            onSelectFilter = imViewModel::selectFilter,
                            onRefresh = imViewModel::refreshAll,
                            onOpenConversation = imViewModel::openConversation,
                            onSearchQueryChange = imViewModel::onSearchQueryChange,
                            onSubmitSearch = imViewModel::searchUsers,
                            onClearSearch = imViewModel::clearSearch,
                            onToggleStrangerDm = imViewModel::toggleAllowStrangerDm,
                            onToggleStrangerGroupInvite = imViewModel::toggleAllowStrangerGroupInvite,
                            onSendFriendRequest = { uid, uname, note ->
                                imViewModel.sendFriendRequest(uid, uname, note)
                            },
                            onAcceptFriendRequest = imViewModel::acceptFriendRequest,
                            onRejectFriendRequest = imViewModel::rejectFriendRequest,
                            onDeleteFriend = imViewModel::deleteFriend,
                            onOpenDm = { uid, uname -> imViewModel.openDm(uid, uname) },
                            onCreateGroup = { name, ids, names, onOk ->
                                imViewModel.createGroup(name, ids, names, onOk)
                            },
                            onClearGroupActionError = imViewModel::clearGroupActionError,
                            onDismissPrivacyBlock = imViewModel::dismissPrivacyBlockPrompt,
                            onDismissStatusMessage = imViewModel::dismissStatusMessage,
                            onDismissErrorMessage = imViewModel::dismissErrorMessage,
                        )
                    }
                }

                TabDestination.Progress -> ProgressScreen()
                TabDestination.Graph -> GraphScreen()
                TabDestination.Quiz -> QuizScreen()
                TabDestination.Me -> MeScreen(
                    userName = userName,
                    libraryState = libraryState,
                    onSelectLibrary = onSelectLibrary,
                    onOpenLibraryGroup = onOpenLibraryGroup,
                    onCreateLibrary = onCreateLibrary,
                    onUpdateLibrary = onUpdateLibrary,
                    onPublishLibrary = onPublishLibrary,
                    onUnpublishLibrary = onUnpublishLibrary,
                    collabGroupError = meCollabGroupError,
                    onDismissCollabGroupError = onDismissMeCollabGroupError,
                    onRefreshLibraries = onRefreshLibraries,
                    onLogout = onLogout,
                )
            }
        }

        if (showBottomBar) {
            AppBottomBar(
                current = current,
                onSelect = onSelectTab,
                imBadgeCount = imState.totalBadgeCount,
            )
        }
    }
}

private fun chatViewModelFactory(
    container: AppContainer,
    userName: String,
): ViewModelProvider.Factory = object : ViewModelProvider.Factory {
    @Suppress("UNCHECKED_CAST")
    override fun <T : ViewModel> create(modelClass: Class<T>): T {
        require(modelClass.isAssignableFrom(ChatViewModel::class.java)) {
            "未知的 ViewModel: ${modelClass.name}"
        }
        return ChatViewModel(
            chatRepository = container.chatRepository,
            conversationRepository = container.conversationRepository,
            userName = userName,
            libraryRepository = container.libraryRepository,
        ) as T
    }
}
