package com.example.myapplication.ui.feature.im

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.example.myapplication.data.im.ImRepoSignal
import com.example.myapplication.data.im.ImRepository
import com.example.myapplication.data.remote.ApiError
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.dto.ImBlockedUserDto
import com.example.myapplication.data.remote.dto.ImErrorHelper
import com.example.myapplication.data.remote.dto.ImMemberDto
import com.example.myapplication.data.remote.dto.ImMessageDto
import com.example.myapplication.data.remote.dto.SendMessageRequestDto
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.io.InputStream
import java.util.UUID

/**
 * 「消息」与「通讯录」及聊天室详情 ViewModel。
 *
 * 绝不持有 `Context`；单测可通过 [scopeOverride] 与 [clientMsgIdGenerator] 确定性驱动。
 */
class ImViewModel(
    val repository: ImRepository,
    ownerUserName: String,
    private val clientMsgIdGenerator: () -> String = {
        "c_${UUID.randomUUID().toString().replace("-", "").take(24)}"
    },
    private val scopeOverride: CoroutineScope? = null,
) : ViewModel() {

    private val cleanOwnerUserName: String = ownerUserName.trim()

    private val scope: CoroutineScope
        get() = scopeOverride ?: viewModelScope

    private val _uiState = MutableStateFlow(ImUiState())
    val uiState: StateFlow<ImUiState> = _uiState.asStateFlow()

    private var repoObserveJob: Job? = null
    private var signalObserveJob: Job? = null
    private var openRoomJob: Job? = null
    private var loadOlderJob: Job? = null
    private var searchJob: Job? = null
    private var shareNodesJob: Job? = null

    init {
        repoObserveJob = scope.launch {
            repository.state.collect { repoState ->
                if (cleanOwnerUserName.isEmpty() || repoState.sessionUserName != cleanOwnerUserName) {
                    _uiState.value = ImUiState()
                    return@collect
                }
                _uiState.update { cur ->
                    val activeId = repoState.activeConversationId
                    val activeConv = activeId?.let { id ->
                        repoState.conversations.firstOrNull { it.id == id }
                    }
                    cur.copy(
                        currentUserId = repoState.currentUserId,
                        conversations = repoState.conversations,
                        totalUnreadCount = repoState.totalUnreadCount,
                        pendingFriendRequests = repoState.pendingFriendRequests,
                        friends = repoState.friends,
                        incomingRequests = repoState.incomingRequests,
                        outgoingRequests = repoState.outgoingRequests,
                        settings = repoState.settings,
                        isLoadingConversations = repoState.isLoadingConversations,
                        conversationsError = repoState.conversationsError,
                        activeConversationId = activeId,
                        activeConversation = activeConv ?: if (activeId == null) null else cur.activeConversation,
                        activeMembers = activeId?.let { repoState.membersByConv[it] }.orEmpty(),
                        activeMessages = activeId?.let { repoState.messagesByConv[it] }.orEmpty(),
                        hasMoreHistory = activeId?.let { repoState.hasMoreByConv[it] } ?: false,
                    )
                }
            }
        }

        signalObserveJob = scope.launch {
            repository.signals.collect { signal ->
                if (cleanOwnerUserName.isEmpty() || repository.state.value.sessionUserName != cleanOwnerUserName) {
                    return@collect
                }
                when (signal) {
                    is ImRepoSignal.NewIncomingMessage -> {
                        val cur = _uiState.value
                        if (cur.activeConversationId == signal.conversationId) {
                            if (cur.isAtBottom) {
                                scope.launch {
                                    repository.markRead(signal.conversationId, signal.message.seq)
                                }
                            } else {
                                _uiState.update { it.copy(hasUnreadBelow = true) }
                            }
                        }
                    }

                    is ImRepoSignal.ConversationRemoved -> {
                        _uiState.update {
                            it.copy(
                                activeConversationId = null,
                                activeConversation = null,
                                activeMessages = emptyList(),
                                activeMembers = emptyList(),
                                replyTarget = null,
                                showMentionPicker = false,
                                statusMessage = signal.reason,
                            )
                        }
                    }
                }
            }
        }
    }

    // ── 顶部 Tab 与筛选 ──────────────────────────────────────────

    fun selectTab(tab: ImMainTab) {
        _uiState.update { it.copy(selectedTab = tab, statusMessage = null) }
        if (tab == ImMainTab.Contacts) {
            scope.launch {
                repository.refreshFriends()
                repository.refreshFriendRequests()
                repository.refreshSettings()
            }
        }
    }

    fun selectFilter(filter: ImConversationFilter) {
        _uiState.update { it.copy(conversationFilter = filter) }
    }

    fun refreshAll() {
        scope.launch {
            _uiState.update { it.copy(isRefreshing = true) }
            repository.refreshConversations()
            repository.refreshFriends()
            repository.refreshFriendRequests()
            repository.refreshSettings()
            _uiState.update { it.copy(isRefreshing = false) }
        }
    }

    // ── 通讯录搜索 & 隐私设置 & 好友管理 ─────────────────────────

    fun onSearchQueryChange(query: String) {
        _uiState.update { it.copy(searchQuery = query, searchError = null) }
        if (query.isBlank()) {
            _uiState.update { it.copy(searchResults = emptyList(), hasSearched = false) }
        }
    }

    fun searchUsers() {
        val q = _uiState.value.searchQuery.trim()
        if (q.isEmpty()) {
            _uiState.update { it.copy(searchResults = emptyList(), hasSearched = false, searchError = null) }
            return
        }
        searchJob?.cancel()
        searchJob = scope.launch {
            _uiState.update { it.copy(isSearchingUsers = true, searchError = null) }
            when (val res = repository.searchUsers(q)) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(
                        searchResults = res.value.itemsOrEmpty(),
                        isSearchingUsers = false,
                        hasSearched = true,
                        searchError = null,
                    )
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(
                        isSearchingUsers = false,
                        hasSearched = true,
                        searchError = res.error.message,
                    )
                }
            }
        }
    }

    fun clearSearch() {
        searchJob?.cancel()
        _uiState.update {
            it.copy(
                searchQuery = "",
                searchResults = emptyList(),
                isSearchingUsers = false,
                searchError = null,
                hasSearched = false,
            )
        }
    }

    fun toggleAllowStrangerDm(enabled: Boolean) {
        scope.launch {
            _uiState.update { it.copy(isUpdatingSettings = true) }
            when (val res = repository.updateSettings(allowStrangerDm = enabled)) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(
                        isUpdatingSettings = false,
                        statusMessage = if (enabled) "已开启允许陌生人发起私聊" else "已关闭陌生人私聊，仅好友可私聊",
                    )
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(isUpdatingSettings = false, errorMessage = res.error.message)
                }
            }
        }
    }

    fun toggleAllowStrangerGroupInvite(enabled: Boolean) {
        scope.launch {
            _uiState.update { it.copy(isUpdatingSettings = true) }
            when (val res = repository.updateSettings(allowStrangerGroupInvite = enabled)) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(
                        isUpdatingSettings = false,
                        statusMessage = if (enabled) "已开启允许陌生人拉我进群" else "已关闭陌生人拉群，仅好友可邀请",
                    )
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(isUpdatingSettings = false, errorMessage = res.error.message)
                }
            }
        }
    }

    fun sendFriendRequest(
        targetUserId: Long? = null,
        targetUsername: String? = null,
        note: String = "",
    ) {
        scope.launch {
            when (val res = repository.sendFriendRequest(targetUserId, targetUsername, note)) {
                is ApiResult.Success -> {
                    val tip = if (res.value.autoAccepted) {
                        "双方已互发申请，自动成为好友"
                    } else {
                        "好友申请已发送"
                    }
                    _uiState.update { cur ->
                        val updatedSearch = cur.searchResults.map { item ->
                            if (targetUserId != null && item.userId == targetUserId) {
                                if (res.value.autoAccepted) {
                                    item.copy(isFriend = true, pendingRequestDirection = null, pendingRequestId = null)
                                } else {
                                    item.copy(pendingRequestDirection = "outgoing", pendingRequestId = res.value.request?.id)
                                }
                            } else {
                                item
                            }
                        }
                        val nextBlocked = cur.privacyBlockPrompt?.let { prompt ->
                            val remaining = prompt.blockedUsers.filterNot {
                                (targetUserId != null && it.userId == targetUserId) ||
                                    (!targetUsername.isNullOrBlank() && it.username == targetUsername)
                            }
                            if (remaining.isEmpty()) null else prompt.copy(blockedUsers = remaining)
                        }
                        cur.copy(
                            searchResults = updatedSearch,
                            privacyBlockPrompt = nextBlocked,
                            statusMessage = tip,
                        )
                    }
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(errorMessage = res.error.message)
                }
            }
        }
    }

    fun acceptFriendRequest(requestId: String) {
        scope.launch {
            when (val res = repository.acceptFriendRequest(requestId)) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(statusMessage = "已同意好友申请")
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(errorMessage = res.error.message)
                }
            }
        }
    }

    fun rejectFriendRequest(requestId: String) {
        scope.launch {
            when (val res = repository.rejectFriendRequest(requestId)) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(statusMessage = "已拒绝该好友申请")
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(errorMessage = res.error.message)
                }
            }
        }
    }

    fun deleteFriend(friendUserId: Long) {
        scope.launch {
            when (val res = repository.deleteFriend(friendUserId)) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(statusMessage = "已删除好友")
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(errorMessage = res.error.message)
                }
            }
        }
    }

    // ── 会话打开、建群、协作群入口 ───────────────────────────────

    fun openDm(
        targetUserId: Long? = null,
        targetUsername: String? = null,
        onOpened: () -> Unit = {},
    ) {
        scope.launch {
            when (val res = repository.openDm(targetUserId, targetUsername)) {
                is ApiResult.Success -> {
                    val conv = res.value.conversation
                    if (conv != null) {
                        openConversation(conv.id)
                        onOpened()
                    }
                }

                is ApiResult.Failure -> {
                    if (!handlePrivacyBlock(res.error, fallbackUserId = targetUserId, fallbackUsername = targetUsername)) {
                        _uiState.update { it.copy(errorMessage = res.error.message) }
                    }
                }
            }
        }
    }

    fun createGroup(
        name: String,
        memberUserIds: List<Long> = emptyList(),
        memberUsernames: List<String> = emptyList(),
        onSuccess: () -> Unit = {},
    ) {
        val clean = name.trim()
        if (clean.isEmpty()) {
            _uiState.update { it.copy(groupActionError = "请输入群名称") }
            return
        }
        scope.launch {
            _uiState.update { it.copy(isMutatingGroup = true, groupActionError = null) }
            when (val res = repository.createGroup(clean, memberUserIds, memberUsernames)) {
                is ApiResult.Success -> {
                    _uiState.update { it.copy(isMutatingGroup = false, groupActionError = null) }
                    val conv = res.value.conversation
                    if (conv != null) {
                        openConversation(conv.id)
                    }
                    onSuccess()
                }

                is ApiResult.Failure -> {
                    _uiState.update { it.copy(isMutatingGroup = false) }
                    if (!handlePrivacyBlock(res.error)) {
                        _uiState.update { it.copy(groupActionError = res.error.message, errorMessage = res.error.message) }
                    }
                }
            }
        }
    }

    fun openLibraryGroup(
        libraryId: String,
        onOpened: () -> Unit = {},
        onError: (String) -> Unit = {},
    ) {
        if (libraryId.isBlank()) return
        scope.launch {
            when (val res = repository.openLibraryGroup(libraryId)) {
                is ApiResult.Success -> {
                    val conv = res.value.conversation
                    if (conv != null) {
                        _uiState.update { it.copy(selectedTab = ImMainTab.Conversations) }
                        openConversation(conv.id)
                        onOpened()
                    } else {
                        val msg = "无法进入协作群聊，请稍后重试"
                        _uiState.update { it.copy(errorMessage = msg) }
                        onError(msg)
                    }
                }

                is ApiResult.Failure -> {
                    _uiState.update { it.copy(errorMessage = res.error.message) }
                    onError(res.error.message)
                }
            }
        }
    }

    fun openConversation(convId: String) {
        if (convId.isBlank()) return
        openRoomJob?.cancel()
        repository.setActiveConversation(convId)
        _uiState.update { cur ->
            val existing = cur.conversations.firstOrNull { it.id == convId }
            cur.copy(
                activeConversationId = convId,
                activeConversation = existing ?: cur.activeConversation,
                isLoadingMessages = true,
                messagesError = null,
                composerText = "",
                composerCursorOffset = 0,
                composerSelectionVersion = cur.composerSelectionVersion + 1L,
                replyTarget = null,
                mentionUserIds = emptyList(),
                mentionAll = false,
                showMentionPicker = false,
                isAtBottom = true,
                hasUnreadBelow = false,
                groupActionError = null,
                statusMessage = null,
            )
        }

        openRoomJob = scope.launch {
            repository.loadConversationDetail(convId)
            val msgRes = repository.loadMessages(convId, limit = 30)
            _uiState.update {
                it.copy(
                    isLoadingMessages = false,
                    messagesError = (msgRes as? ApiResult.Failure)?.error?.message,
                )
            }
            if (msgRes is ApiResult.Success) {
                val maxSeq = msgRes.value.itemsOrEmpty().maxOfOrNull { it.seq }
                    ?: _uiState.value.activeConversation?.lastSeq
                repository.markRead(convId, lastReadSeq = maxSeq)
            }
        }
    }

    fun closeConversation(preserveStatusMessage: Boolean = false) {
        openRoomJob?.cancel()
        loadOlderJob?.cancel()
        repository.setActiveConversation(null)
        _uiState.update {
            it.copy(
                activeConversationId = null,
                activeConversation = null,
                activeMessages = emptyList(),
                activeMembers = emptyList(),
                composerText = "",
                composerCursorOffset = 0,
                composerSelectionVersion = it.composerSelectionVersion + 1L,
                replyTarget = null,
                mentionUserIds = emptyList(),
                mentionAll = false,
                showMentionPicker = false,
                hasUnreadBelow = false,
                messagesError = null,
                groupActionError = null,
                statusMessage = if (preserveStatusMessage) it.statusMessage else null,
            )
        }
    }

    fun loadOlderMessages() {
        val state = _uiState.value
        val convId = state.activeConversationId ?: return
        if (!state.hasMoreHistory || state.isLoadingOlder || state.isLoadingMessages) return
        val earliestSeq = state.activeMessages.minOfOrNull { it.seq } ?: return

        loadOlderJob?.cancel()
        loadOlderJob = scope.launch {
            _uiState.update { it.copy(isLoadingOlder = true) }
            val res = repository.loadMessages(convId, beforeSeq = earliestSeq, limit = 30)
            val errMsg = (res as? ApiResult.Failure)?.error?.message
            _uiState.update {
                it.copy(
                    isLoadingOlder = false,
                    messagesError = errMsg,
                    errorMessage = errMsg ?: it.errorMessage,
                )
            }
        }
    }

    fun onListAtBottomChanged(atBottom: Boolean) {
        val cur = _uiState.value
        if (cur.isAtBottom == atBottom && (!atBottom || !cur.hasUnreadBelow)) return
        _uiState.update {
            it.copy(
                isAtBottom = atBottom,
                hasUnreadBelow = if (atBottom) false else it.hasUnreadBelow,
            )
        }
        val convId = cur.activeConversationId
        if (atBottom && convId != null && (cur.hasUnreadBelow || (cur.activeConversation?.unreadCount ?: 0) > 0)) {
            val latestSeq = cur.activeMessages.maxOfOrNull { it.seq } ?: cur.activeConversation?.lastSeq
            scope.launch {
                repository.markRead(convId, lastReadSeq = latestSeq)
            }
        }
    }

    // ── 消息输入、引用、@提及与 5 类发送 ──────────────────────────

    fun onComposerTextChange(value: String) {
        val prev = _uiState.value.composerText
        val isGroup = _uiState.value.activeConversation?.isDm == false
        val shouldOpenMention = isGroup && value.length > prev.length && value.endsWith("@")
        _uiState.update {
            it.copy(
                composerText = value,
                showMentionPicker = if (shouldOpenMention) true else it.showMentionPicker,
            )
        }
    }

    fun toggleMentionPicker(visible: Boolean) {
        _uiState.update { it.copy(showMentionPicker = visible) }
    }

    fun addMentionMember(member: ImMemberDto) {
        _uiState.update { cur ->
            val name = member.usernameOrFallback
            val baseText = cur.composerText
            val nextText = if (baseText.endsWith("@")) {
                "$baseText$name "
            } else {
                val sep = if (baseText.isEmpty() || baseText.endsWith(" ")) "" else " "
                "$baseText$sep@$name "
            }
            val nextIds = if (member.userId in cur.mentionUserIds) {
                cur.mentionUserIds
            } else {
                cur.mentionUserIds + member.userId
            }
            cur.copy(
                composerText = nextText,
                composerCursorOffset = nextText.length,
                composerSelectionVersion = cur.composerSelectionVersion + 1L,
                mentionUserIds = nextIds,
                showMentionPicker = false,
            )
        }
    }

    fun selectMentionAll() {
        _uiState.update { cur ->
            val baseText = cur.composerText
            val nextText = if (baseText.endsWith("@")) {
                "${baseText}所有人 "
            } else {
                val sep = if (baseText.isEmpty() || baseText.endsWith(" ")) "" else " "
                "$baseText$sep@所有人 "
            }
            cur.copy(
                composerText = nextText,
                composerCursorOffset = nextText.length,
                composerSelectionVersion = cur.composerSelectionVersion + 1L,
                mentionAll = true,
                showMentionPicker = false,
            )
        }
    }

    fun clearMentions() {
        _uiState.update { it.copy(mentionUserIds = emptyList(), mentionAll = false) }
    }

    fun setReplyTarget(msg: ImMessageDto?) {
        _uiState.update { it.copy(replyTarget = msg) }
    }

    fun sendTextMessage() {
        val state = _uiState.value
        val convId = state.activeConversationId ?: return
        val content = state.composerText.trim()
        if (content.isEmpty() || state.isSending) return
        if (state.activeConversation?.archived == true) return

        val req = SendMessageRequestDto(
            msgType = "text",
            content = content,
            replyToId = state.replyTarget?.id,
            mentionUserIds = if (state.activeConversation?.isDm == true) emptyList() else state.mentionUserIds,
            mentionAll = if (state.activeConversation?.isDm == true) false else state.mentionAll,
            clientMsgId = clientMsgIdGenerator(),
        )
        sendPayload(convId, req, clearComposer = true)
    }

    fun sendAttachment(
        filename: String,
        mimeType: String,
        sizeBytes: Long,
        kind: String = "auto",
        inputStreamProvider: () -> InputStream,
    ) {
        val state = _uiState.value
        val convId = state.activeConversationId ?: return
        if (state.isUploadingAttachment || state.activeConversation?.archived == true) return
        val replyToId = state.replyTarget?.id

        scope.launch {
            _uiState.update { it.copy(isUploadingAttachment = true, errorMessage = null) }
            when (
                val upRes = repository.uploadAttachment(
                    convId = convId,
                    filename = filename,
                    mimeType = mimeType,
                    sizeBytes = sizeBytes,
                    kind = kind,
                    inputStreamProvider = inputStreamProvider,
                )
            ) {
                is ApiResult.Success -> {
                    val att = upRes.value
                    _uiState.update { it.copy(isUploadingAttachment = false) }
                    val req = SendMessageRequestDto(
                        msgType = if (att.kind == "image") "image" else "file",
                        content = "",
                        attachmentId = att.attachmentId,
                        replyToId = replyToId,
                        clientMsgId = clientMsgIdGenerator(),
                    )
                    sendPayload(convId, req, clearComposer = false)
                }

                is ApiResult.Failure -> {
                    _uiState.update { it.copy(isUploadingAttachment = false) }
                    val conv = _uiState.value.activeConversation
                    if (!handlePrivacyBlock(upRes.error, fallbackUserId = conv?.peerUserId, fallbackUsername = conv?.peerUsername)) {
                        _uiState.update { it.copy(errorMessage = upRes.error.message) }
                    }
                }
            }
        }
    }

    fun sendLibraryCard(libraryId: String, caption: String = "") {
        val state = _uiState.value
        val convId = state.activeConversationId ?: return
        if (libraryId.isBlank() || state.activeConversation?.archived == true) return
        val req = SendMessageRequestDto(
            msgType = "library_card",
            content = caption.trim(),
            libraryId = libraryId,
            replyToId = state.replyTarget?.id,
            clientMsgId = clientMsgIdGenerator(),
        )
        sendPayload(convId, req, clearComposer = false)
    }

    fun sendNodeCard(libraryId: String, nodeId: String, caption: String = "") {
        val state = _uiState.value
        val convId = state.activeConversationId ?: return
        if (libraryId.isBlank() || nodeId.isBlank() || state.activeConversation?.archived == true) return
        val req = SendMessageRequestDto(
            msgType = "node_card",
            content = caption.trim(),
            libraryId = libraryId,
            nodeId = nodeId,
            replyToId = state.replyTarget?.id,
            clientMsgId = clientMsgIdGenerator(),
        )
        sendPayload(convId, req, clearComposer = false)
    }

    fun loadLibraryNodesForShare(libraryId: String) {
        if (libraryId.isBlank()) return
        shareNodesJob?.cancel()
        shareNodesJob = scope.launch {
            _uiState.update {
                it.copy(
                    shareNodes = emptyList(),
                    isLoadingShareNodes = true,
                    shareNodesError = null,
                )
            }
            when (val res = repository.fetchLibraryNodes(libraryId)) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(
                        shareNodes = res.value.nodesOrEmpty(),
                        isLoadingShareNodes = false,
                        shareNodesError = null,
                    )
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(
                        isLoadingShareNodes = false,
                        shareNodesError = res.error.message,
                    )
                }
            }
        }
    }

    fun recallMessage(msgId: String) {
        scope.launch {
            when (val res = repository.recallMessage(msgId)) {
                is ApiResult.Success -> _uiState.update {
                    it.copy(statusMessage = "消息已撤回")
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(errorMessage = res.error.message)
                }
            }
        }
    }

    // ── 自建群管理 ───────────────────────────────────────────────

    fun renameActiveGroup(newName: String, onSuccess: () -> Unit = {}) {
        val convId = _uiState.value.activeConversationId ?: return
        val clean = newName.trim()
        if (clean.isEmpty()) {
            _uiState.update { it.copy(groupActionError = "群名称不能为空") }
            return
        }
        scope.launch {
            _uiState.update { it.copy(isMutatingGroup = true, groupActionError = null) }
            when (val res = repository.renameGroup(convId, clean)) {
                is ApiResult.Success -> {
                    _uiState.update {
                        it.copy(isMutatingGroup = false, statusMessage = "已修改群名称")
                    }
                    onSuccess()
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(isMutatingGroup = false, groupActionError = res.error.message)
                }
            }
        }
    }

    fun addMembersToActiveGroup(
        userIds: List<Long> = emptyList(),
        usernames: List<String> = emptyList(),
        onSuccess: () -> Unit = {},
    ) {
        val convId = _uiState.value.activeConversationId ?: return
        if (userIds.isEmpty() && usernames.isEmpty()) return
        scope.launch {
            _uiState.update { it.copy(isMutatingGroup = true, groupActionError = null) }
            when (val res = repository.addGroupMembers(convId, userIds, usernames)) {
                is ApiResult.Success -> {
                    _uiState.update {
                        it.copy(
                            isMutatingGroup = false,
                            statusMessage = "已邀请 ${res.value.addedUserIdsOrEmpty().size} 位成员入群",
                        )
                    }
                    onSuccess()
                }

                is ApiResult.Failure -> {
                    _uiState.update { it.copy(isMutatingGroup = false) }
                    if (!handlePrivacyBlock(res.error)) {
                        _uiState.update { it.copy(groupActionError = res.error.message) }
                    }
                }
            }
        }
    }

    fun removeMemberFromActiveGroup(
        memberUserId: Long,
        onLeftOrDissolved: () -> Unit = {},
    ) {
        val convId = _uiState.value.activeConversationId ?: return
        val isSelf = memberUserId == _uiState.value.currentUserId
        scope.launch {
            _uiState.update { it.copy(isMutatingGroup = true, groupActionError = null) }
            when (val res = repository.removeGroupMember(convId, memberUserId)) {
                is ApiResult.Success -> {
                    _uiState.update {
                        it.copy(
                            isMutatingGroup = false,
                            statusMessage = if (isSelf) "已退出群聊" else "已移出该成员",
                        )
                    }
                    if (isSelf || res.value.dissolved) {
                        onLeftOrDissolved()
                    }
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(isMutatingGroup = false, groupActionError = res.error.message)
                }
            }
        }
    }

    fun dissolveActiveGroup(onDissolved: () -> Unit = {}) {
        val convId = _uiState.value.activeConversationId ?: return
        scope.launch {
            _uiState.update { it.copy(isMutatingGroup = true, groupActionError = null) }
            when (val res = repository.dissolveGroup(convId)) {
                is ApiResult.Success -> {
                    _uiState.update {
                        it.copy(isMutatingGroup = false, statusMessage = "群聊已解散")
                    }
                    onDissolved()
                }

                is ApiResult.Failure -> _uiState.update {
                    it.copy(isMutatingGroup = false, groupActionError = res.error.message)
                }
            }
        }
    }

    // ── 提示条与隐私弹窗控制 ─────────────────────────────────────

    fun showStatusMessage(message: String) {
        _uiState.update { it.copy(statusMessage = message) }
    }

    fun clearGroupActionError() {
        _uiState.update { it.copy(groupActionError = null) }
    }

    fun dismissPrivacyBlockPrompt() {
        _uiState.update { it.copy(privacyBlockPrompt = null) }
    }

    fun dismissStatusMessage() {
        _uiState.update { it.copy(statusMessage = null) }
    }

    fun dismissErrorMessage() {
        _uiState.update { it.copy(errorMessage = null) }
    }

    private fun sendPayload(
        convId: String,
        req: SendMessageRequestDto,
        clearComposer: Boolean,
    ) {
        scope.launch {
            _uiState.update { it.copy(isSending = true, errorMessage = null) }
            when (val res = repository.sendMessage(convId, req)) {
                is ApiResult.Success -> _uiState.update { cur ->
                    cur.copy(
                        isSending = false,
                        composerText = if (clearComposer) "" else cur.composerText,
                        composerCursorOffset = if (clearComposer) 0 else cur.composerCursorOffset,
                        composerSelectionVersion = if (clearComposer) {
                            cur.composerSelectionVersion + 1L
                        } else {
                            cur.composerSelectionVersion
                        },
                        replyTarget = null,
                        mentionUserIds = if (clearComposer) emptyList() else cur.mentionUserIds,
                        mentionAll = if (clearComposer) false else cur.mentionAll,
                        showMentionPicker = false,
                    )
                }

                is ApiResult.Failure -> {
                    _uiState.update { it.copy(isSending = false) }
                    val conv = _uiState.value.activeConversation
                    if (!handlePrivacyBlock(res.error, fallbackUserId = conv?.peerUserId, fallbackUsername = conv?.peerUsername)) {
                        _uiState.update { it.copy(errorMessage = res.error.message) }
                    }
                }
            }
        }
    }

    private fun handlePrivacyBlock(
        error: ApiError,
        fallbackUserId: Long? = null,
        fallbackUsername: String? = null,
    ): Boolean {
        val isPrivacyBlock = error.httpStatus == 403 && (
            error.code == ImErrorHelper.CODE_STRANGER_DM_BLOCKED ||
                error.code == ImErrorHelper.CODE_STRANGER_GROUP_BLOCKED
        )
        if (!isPrivacyBlock) return false
        val parsed = ImErrorHelper.parseBlockedUsers(error.rawBody)
        val users = if (parsed.isNotEmpty()) {
            parsed
        } else if (fallbackUserId != null && fallbackUserId > 0L) {
            listOf(ImBlockedUserDto(fallbackUserId, fallbackUsername.orEmpty().ifBlank { "用户#$fallbackUserId" }))
        } else {
            emptyList()
        }
        _uiState.update {
            it.copy(
                privacyBlockPrompt = ImPrivacyBlockPrompt(
                    code = error.code,
                    message = error.message,
                    blockedUsers = users,
                ),
            )
        }
        return true
    }

    override fun onCleared() {
        super.onCleared()
        repoObserveJob?.cancel()
        signalObserveJob?.cancel()
        openRoomJob?.cancel()
        loadOlderJob?.cancel()
        searchJob?.cancel()
        shareNodesJob?.cancel()
    }

    companion object {
        fun factory(
            repository: ImRepository,
            ownerUserName: String,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T {
                    require(modelClass.isAssignableFrom(ImViewModel::class.java)) {
                        "未知的 ViewModel: ${modelClass.name}"
                    }
                    return ImViewModel(
                        repository = repository,
                        ownerUserName = ownerUserName,
                    ) as T
                }
            }
    }
}
