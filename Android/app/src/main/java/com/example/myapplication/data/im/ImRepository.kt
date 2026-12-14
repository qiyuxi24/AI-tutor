package com.example.myapplication.data.im

import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.ImApi
import com.example.myapplication.data.remote.dto.AcceptFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.AddGroupMembersResponseDto
import com.example.myapplication.data.remote.dto.CreateFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.DeleteFriendResponseDto
import com.example.myapplication.data.remote.dto.DissolveGroupResponseDto
import com.example.myapplication.data.remote.dto.ImAttachmentDto
import com.example.myapplication.data.remote.dto.ImConversationDetailResponseDto
import com.example.myapplication.data.remote.dto.ImConversationDto
import com.example.myapplication.data.remote.dto.ImConversationListResponseDto
import com.example.myapplication.data.remote.dto.ImFriendDto
import com.example.myapplication.data.remote.dto.ImFriendListResponseDto
import com.example.myapplication.data.remote.dto.ImFriendRequestDto
import com.example.myapplication.data.remote.dto.ImFriendRequestListResponseDto
import com.example.myapplication.data.remote.dto.ImGraphNodesResponseDto
import com.example.myapplication.data.remote.dto.ImMemberDto
import com.example.myapplication.data.remote.dto.ImMessageDto
import com.example.myapplication.data.remote.dto.ImMessageListResponseDto
import com.example.myapplication.data.remote.dto.ImRealtimeEventDto
import com.example.myapplication.data.remote.dto.ImSettingsDto
import com.example.myapplication.data.remote.dto.ImSingleConversationResponseDto
import com.example.myapplication.data.remote.dto.ImUserSearchResponseDto
import com.example.myapplication.data.remote.dto.MarkReadResponseDto
import com.example.myapplication.data.remote.dto.RejectFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.RemoveGroupMemberResponseDto
import com.example.myapplication.data.remote.dto.SendMessageRequestDto
import com.example.myapplication.data.remote.dto.SendMessageResponseDto
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.io.InputStream
import java.util.concurrent.atomic.AtomicLong

/**
 * 进程级 IM 状态快照。
 */
data class ImRepoState(
    val sessionUserName: String = "",
    val currentUserId: Long = 0L,
    val conversations: List<ImConversationDto> = emptyList(),
    val messagesByConv: Map<String, List<ImMessageDto>> = emptyMap(),
    val hasMoreByConv: Map<String, Boolean> = emptyMap(),
    val membersByConv: Map<String, List<ImMemberDto>> = emptyMap(),
    val recalledIds: Set<String> = emptySet(),
    val friends: List<ImFriendDto> = emptyList(),
    val incomingRequests: List<ImFriendRequestDto> = emptyList(),
    val outgoingRequests: List<ImFriendRequestDto> = emptyList(),
    val pendingFriendRequests: Int = 0,
    val settings: ImSettingsDto = ImSettingsDto(),
    val activeConversationId: String? = null,
    val isLoadingConversations: Boolean = false,
    val conversationsError: String? = null,
) {
    val totalUnreadCount: Int
        get() = conversations.sumOf { it.unreadCount.coerceAtLeast(0) }

    val totalBadgeCount: Int
        get() = totalUnreadCount + pendingFriendRequests.coerceAtLeast(0)
}

/**
 * 给 ViewModel 消费的轻量实时事件通知（如：当前房间收到他人新消息、当前群被移出/解散）。
 */
sealed interface ImRepoSignal {
    data class NewIncomingMessage(val conversationId: String, val message: ImMessageDto) : ImRepoSignal
    data class ConversationRemoved(val conversationId: String, val reason: String) : ImRepoSignal
}

/**
 * IM 账号隔离状态中心（单一事实源）。
 *
 * 关键不变量：
 * - [sessionGeneration] 原子代际计数器：登出或切号调 [clear] 立即自增，所有在途 REST/缓存响应发现代际变化即丢弃；
 * - [recalledIds] 撤回墓碑集合：防止旧缓存/乱序事件把已撤回消息复活，并同步脱敏 `reply_to` 预览；
 * - 16 MB [ImByteLruCache] 缓存图片字节，[clear] 时 `evictAll()` 彻底清空；
 * - [syncOnReconnect] 在 SSE 重连或前后台恢复时刷新会话列表、好友申请与当前活跃房间尾部 30 条 + `recalled_ids`。
 */
class ImRepository(
    val imApi: ImApi,
    private val realtimeClient: ImRealtimeClient,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    val imageCache: ImByteLruCache = ImByteLruCache(),
) {
    private val _state = MutableStateFlow(ImRepoState())
    val state: StateFlow<ImRepoState> = _state.asStateFlow()

    private val _signals = MutableSharedFlow<ImRepoSignal>(extraBufferCapacity = 32)
    val signals: SharedFlow<ImRepoSignal> = _signals.asSharedFlow()

    private val sessionGeneration = AtomicLong(0L)
    private val lock = Any()
    private var lifecycleJob: kotlinx.coroutines.Job? = null

    @Volatile
    private var currentUserName: String = ""

    fun currentGeneration(): Long = sessionGeneration.get()

    /**
     * 登录后或切换账号时启动：若账号变更先清旧状态并自增代际，再起 SSE 并首拉会话/好友/申请/隐私设置。
     */
    fun start(userName: String) {
        val cleanUser = userName.trim()
        if (cleanUser.isEmpty()) {
            clear()
            return
        }

        val gen: Long
        synchronized(lock) {
            if (currentUserName != cleanUser) {
                realtimeClient.stop()
                gen = sessionGeneration.incrementAndGet()
                currentUserName = cleanUser
                imageCache.evictAll()
                _state.value = ImRepoState(
                    sessionUserName = cleanUser,
                    isLoadingConversations = true,
                )
            } else {
                gen = sessionGeneration.get()
                if (_state.value.sessionUserName != cleanUser) {
                    _state.update { it.copy(sessionUserName = cleanUser) }
                }
            }
        }

        realtimeClient.start(
            onEvent = { event ->
                if (sessionGeneration.get() == gen) {
                    onRealtimeEvent(event, gen)
                }
            },
            onReconnected = {
                if (sessionGeneration.get() == gen) {
                    scope.launch { syncOnReconnect() }
                }
            },
        )

        synchronized(lock) {
            lifecycleJob?.cancel()
            lifecycleJob = scope.launch {
                if (sessionGeneration.get() != gen) return@launch
                refreshConversations()
                if (sessionGeneration.get() != gen) return@launch
                refreshSettings()
                if (sessionGeneration.get() != gen) return@launch
                refreshFriends()
                if (sessionGeneration.get() != gen) return@launch
                refreshFriendRequests()
            }
        }
    }

    /**
     * SSE 重连或前后台恢复时触发增量补偿：刷新会话、好友申请与当前活跃房间尾部 30 条 + `recalled_ids`。
     */
    suspend fun syncOnReconnect() {
        val gen = sessionGeneration.get()
        if (currentUserName.isBlank()) return
        refreshConversations()
        if (sessionGeneration.get() != gen) return
        refreshFriendRequests()
        if (sessionGeneration.get() != gen) return
        refreshFriends()
        val activeId = _state.value.activeConversationId
        if (!activeId.isNullOrBlank() && sessionGeneration.get() == gen) {
            loadConversationDetail(activeId)
            if (sessionGeneration.get() != gen) return
            loadMessages(activeId, limit = 30)
        }
    }

    /**
     * 登出 / 401 / 切号清理：同步取消 SSE、自增代际屏障、清空 16MB 图缓存与全部内存态。
     */
    fun clear() {
        synchronized(lock) {
            realtimeClient.stop()
            lifecycleJob?.cancel()
            lifecycleJob = null
            sessionGeneration.incrementAndGet()
            currentUserName = ""
            imageCache.evictAll()
            _state.value = ImRepoState()
        }
    }

    fun setActiveConversation(convId: String?) {
        _state.update { it.copy(activeConversationId = convId) }
    }

    // ── REST 操作封装（全量带 sessionGeneration 屏障）─────────────

    suspend fun refreshConversations(): ApiResult<ImConversationListResponseDto> {
        val gen = sessionGeneration.get()
        _state.update { it.copy(isLoadingConversations = it.conversations.isEmpty(), conversationsError = null) }
        val res = imApi.listConversations(type = "all")
        if (sessionGeneration.get() != gen) return res

        when (res) {
            is ApiResult.Success -> {
                val sorted = sortConversations(res.value.itemsOrEmpty())
                _state.update { cur ->
                    cur.copy(
                        currentUserId = res.value.currentUserId.takeIf { it > 0L } ?: cur.currentUserId,
                        conversations = sorted,
                        pendingFriendRequests = res.value.pendingFriendRequests,
                        isLoadingConversations = false,
                        conversationsError = null,
                    )
                }
            }

            is ApiResult.Failure -> {
                _state.update { cur ->
                    cur.copy(
                        isLoadingConversations = false,
                        conversationsError = res.error.message,
                    )
                }
            }
        }
        return res
    }

    suspend fun refreshSettings(): ApiResult<ImSettingsDto> {
        val gen = sessionGeneration.get()
        val res = imApi.getSettings()
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            _state.update { cur ->
                cur.copy(
                    currentUserId = res.value.userId.takeIf { it > 0L } ?: cur.currentUserId,
                    settings = res.value,
                )
            }
        }
        return res
    }

    suspend fun updateSettings(
        allowStrangerDm: Boolean? = null,
        allowStrangerGroupInvite: Boolean? = null,
    ): ApiResult<ImSettingsDto> {
        val gen = sessionGeneration.get()
        val res = imApi.updateSettings(allowStrangerDm, allowStrangerGroupInvite)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            _state.update { it.copy(settings = res.value) }
        }
        return res
    }

    suspend fun refreshFriends(): ApiResult<ImFriendListResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.listFriends()
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            _state.update { it.copy(friends = res.value.itemsOrEmpty()) }
        }
        return res
    }

    suspend fun refreshFriendRequests(): ApiResult<ImFriendRequestListResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.listFriendRequests()
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            val inc = res.value.incomingOrEmpty()
            val out = res.value.outgoingOrEmpty()
            _state.update {
                it.copy(
                    incomingRequests = inc,
                    outgoingRequests = out,
                    pendingFriendRequests = res.value.pendingIncomingCount.coerceAtLeast(inc.size),
                )
            }
        }
        return res
    }

    suspend fun searchUsers(query: String): ApiResult<ImUserSearchResponseDto> =
        imApi.searchUsers(query = query)

    suspend fun sendFriendRequest(
        targetUserId: Long? = null,
        targetUsername: String? = null,
        note: String = "",
    ): ApiResult<CreateFriendRequestResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.sendFriendRequest(targetUserId, targetUsername, note)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            refreshFriendRequests()
            if (res.value.autoAccepted) {
                refreshFriends()
            }
        }
        return res
    }

    suspend fun acceptFriendRequest(requestId: String): ApiResult<AcceptFriendRequestResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.acceptFriendRequest(requestId)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            refreshFriendRequests()
            refreshFriends()
        }
        return res
    }

    suspend fun rejectFriendRequest(requestId: String): ApiResult<RejectFriendRequestResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.rejectFriendRequest(requestId)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            refreshFriendRequests()
        }
        return res
    }

    suspend fun deleteFriend(friendUserId: Long): ApiResult<DeleteFriendResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.deleteFriend(friendUserId)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            _state.update { cur ->
                cur.copy(friends = cur.friends.filterNot { it.userId == friendUserId })
            }
        }
        return res
    }

    suspend fun openDm(
        targetUserId: Long? = null,
        targetUsername: String? = null,
    ): ApiResult<ImSingleConversationResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.openDm(targetUserId, targetUsername)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            res.value.conversation?.let { upsertConversation(it) }
        }
        return res
    }

    suspend fun createGroup(
        name: String,
        memberUserIds: List<Long> = emptyList(),
        memberUsernames: List<String> = emptyList(),
    ): ApiResult<ImConversationDetailResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.createGroup(name, memberUserIds, memberUsernames)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            applyConversationDetail(res.value)
        }
        return res
    }

    suspend fun openLibraryGroup(libraryId: String): ApiResult<ImConversationDetailResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.openLibraryGroup(libraryId)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            applyConversationDetail(res.value)
        }
        return res
    }

    suspend fun loadConversationDetail(convId: String): ApiResult<ImConversationDetailResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.getConversationDetail(convId)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            applyConversationDetail(res.value)
        }
        return res
    }

    suspend fun renameGroup(convId: String, name: String): ApiResult<ImSingleConversationResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.renameGroup(convId, name)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            res.value.conversation?.let { upsertConversation(it) }
        }
        return res
    }

    suspend fun addGroupMembers(
        convId: String,
        userIds: List<Long> = emptyList(),
        usernames: List<String> = emptyList(),
    ): ApiResult<AddGroupMembersResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.addGroupMembers(convId, userIds, usernames)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            val conv = res.value.conversation
            if (conv != null) upsertConversation(conv)
            _state.update { cur ->
                cur.copy(membersByConv = cur.membersByConv + (convId to res.value.membersOrEmpty()))
            }
        }
        return res
    }

    suspend fun removeGroupMember(
        convId: String,
        memberUserId: Long,
    ): ApiResult<RemoveGroupMemberResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.removeGroupMember(convId, memberUserId)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            val isSelf = memberUserId == _state.value.currentUserId
            if (res.value.dissolved || isSelf) {
                removeConversationLocally(convId)
            } else {
                loadConversationDetail(convId)
            }
        }
        return res
    }

    suspend fun dissolveGroup(convId: String): ApiResult<DissolveGroupResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.dissolveGroup(convId)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            removeConversationLocally(convId)
        }
        return res
    }

    suspend fun loadMessages(
        convId: String,
        beforeSeq: Long? = null,
        afterSeq: Long? = null,
        limit: Int = 30,
    ): ApiResult<ImMessageListResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.listMessages(convId, beforeSeq = beforeSeq, afterSeq = afterSeq, limit = limit)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            val incomingRecalled = res.value.recalledIdsOrEmpty()
            val fetched = res.value.itemsOrEmpty()
            _state.update { cur ->
                val nextRecalled = cur.recalledIds + incomingRecalled
                val existing = cur.messagesByConv[convId].orEmpty()
                val merged = mergeMessages(
                    existing = existing,
                    incoming = fetched,
                    recalledIds = nextRecalled,
                )
                val prevHasMore = cur.hasMoreByConv[convId]
                val nextHasMore = when {
                    beforeSeq != null -> res.value.hasMore
                    afterSeq != null -> prevHasMore ?: false
                    else -> {
                        val existingEarliest = existing.firstOrNull()?.seq
                        val fetchedEarliest = fetched.firstOrNull()?.seq
                        if (prevHasMore == false &&
                            existingEarliest != null &&
                            fetchedEarliest != null &&
                            existingEarliest < fetchedEarliest
                        ) {
                            false
                        } else {
                            res.value.hasMore
                        }
                    }
                }
                cur.copy(
                    recalledIds = nextRecalled,
                    messagesByConv = cur.messagesByConv + (convId to merged),
                    hasMoreByConv = cur.hasMoreByConv + (convId to nextHasMore),
                )
            }
        }
        return res
    }

    suspend fun sendMessage(
        convId: String,
        request: SendMessageRequestDto,
    ): ApiResult<SendMessageResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.sendMessage(convId, request)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            val msg = res.value.message
            if (msg != null) {
                applyMessageLocally(convId, msg, fromSelfSend = true)
            }
        }
        return res
    }

    suspend fun markRead(
        convId: String,
        lastReadSeq: Long? = null,
    ): ApiResult<MarkReadResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.markRead(convId, lastReadSeq)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            val data = res.value
            _state.update { cur ->
                val updatedConvs = cur.conversations.map { conv ->
                    if (conv.id == convId) {
                        conv.copy(
                            lastReadSeq = maxOf(conv.lastReadSeq, data.lastReadSeq),
                            unreadCount = data.unreadCount,
                            hasUnreadMention = data.hasUnreadMention,
                        )
                    } else {
                        conv
                    }
                }
                cur.copy(conversations = updatedConvs)
            }
        }
        return res
    }

    suspend fun recallMessage(msgId: String): ApiResult<SendMessageResponseDto> {
        val gen = sessionGeneration.get()
        val res = imApi.recallMessage(msgId)
        if (sessionGeneration.get() != gen) return res
        if (res is ApiResult.Success) {
            val msg = res.value.message
            if (msg != null) {
                applyRecallLocally(
                    convId = msg.conversationId,
                    messageId = msg.id,
                    recalledBy = msg.recalledBy,
                    recalledByName = msg.recalledByName,
                    lastMessagePreview = null,
                )
            }
        }
        return res
    }

    suspend fun uploadAttachment(
        convId: String,
        filename: String,
        mimeType: String,
        sizeBytes: Long,
        kind: String = "auto",
        inputStreamProvider: () -> InputStream,
    ): ApiResult<ImAttachmentDto> = imApi.uploadAttachment(
        convId = convId,
        filename = filename,
        mimeType = mimeType,
        sizeBytes = sizeBytes,
        kind = kind,
        inputStreamProvider = inputStreamProvider,
    )

    suspend fun getOrFetchImageBytes(attachmentId: String): ApiResult<ByteArray> {
        if (attachmentId.isBlank()) {
            return ApiResult.Failure(com.example.myapplication.data.remote.ApiError("E-IM-010", "附件不存在"))
        }
        imageCache.get(attachmentId)?.let { return ApiResult.Success(it) }
        val gen = sessionGeneration.get()
        val res = imApi.fetchImageBytes(attachmentId)
        if (res is ApiResult.Success && sessionGeneration.get() == gen) {
            imageCache.put(attachmentId, res.value)
        }
        return res
    }

    suspend fun fetchLibraryNodes(libraryId: String): ApiResult<ImGraphNodesResponseDto> =
        imApi.fetchLibraryNodes(libraryId)

    // ── SSE 实时事件分发 ─────────────────────────────────────────

    internal fun onRealtimeEvent(
        event: ImRealtimeEventDto,
        expectedGeneration: Long = sessionGeneration.get(),
    ) {
        if (sessionGeneration.get() != expectedGeneration) return
        when (event.type) {
            ImRealtimeEventDto.TYPE_MESSAGE_CREATED -> {
                val msg = event.message ?: return
                val convId = event.conversationId?.takeIf { it.isNotBlank() } ?: msg.conversationId
                if (convId.isBlank()) return
                val existed = _state.value.conversations.any { it.id == convId }
                applyMessageLocally(
                    convId = convId,
                    msg = msg,
                    fromSelfSend = false,
                    patch = event.conversationPatch,
                )
                if (!existed) {
                    scope.launch { refreshConversations() }
                }
                val me = _state.value.currentUserId
                if (msg.senderId != me) {
                    _signals.tryEmit(ImRepoSignal.NewIncomingMessage(convId, msg))
                }
            }

            ImRealtimeEventDto.TYPE_MESSAGE_RECALLED -> {
                val convId = event.conversationId.orEmpty()
                val msgId = event.messageId.orEmpty()
                if (convId.isBlank() || msgId.isBlank()) return
                applyRecallLocally(
                    convId = convId,
                    messageId = msgId,
                    recalledBy = event.recalledBy,
                    recalledByName = event.recalledByName,
                    lastMessagePreview = event.lastMessagePreview,
                )
                // 群聊撤回可能改变后端重算的 has_unread_mention，顺带静默同步会话列表
                val conv = _state.value.conversations.firstOrNull { it.id == convId }
                if (conv != null && !conv.isDm) {
                    scope.launch { refreshConversations() }
                }
            }

            ImRealtimeEventDto.TYPE_CONVERSATION_UPDATED -> {
                val convId = event.conversationId.orEmpty()
                when (event.action) {
                    "read_synced" -> {
                        if (convId.isBlank()) return
                        _state.update { cur ->
                            val nextConvs = cur.conversations.map { conv ->
                                if (conv.id == convId) {
                                    conv.copy(
                                        lastReadSeq = event.lastReadSeq?.let { maxOf(conv.lastReadSeq, it) }
                                            ?: conv.lastReadSeq,
                                        unreadCount = event.unreadCount ?: conv.unreadCount,
                                        hasUnreadMention = event.hasUnreadMention ?: conv.hasUnreadMention,
                                    )
                                } else {
                                    conv
                                }
                            }
                            cur.copy(conversations = nextConvs)
                        }
                    }

                    "deleted" -> {
                        if (convId.isBlank()) return
                        val wasActive = _state.value.activeConversationId == convId
                        removeConversationLocally(convId)
                        if (wasActive) {
                            _signals.tryEmit(ImRepoSignal.ConversationRemoved(convId, "该群聊已解散"))
                        }
                    }

                    "member_removed" -> {
                        if (convId.isBlank()) return
                        val me = _state.value.currentUserId
                        if (event.removedUserId != null && event.removedUserId == me) {
                            val wasActive = _state.value.activeConversationId == convId
                            removeConversationLocally(convId)
                            if (wasActive) {
                                _signals.tryEmit(ImRepoSignal.ConversationRemoved(convId, "您已被移出该群聊"))
                            }
                        } else {
                            scope.launch {
                                refreshConversations()
                                if (_state.value.activeConversationId == convId) {
                                    loadConversationDetail(convId)
                                }
                            }
                        }
                    }

                    else -> {
                        scope.launch {
                            refreshConversations()
                            if (convId.isNotBlank() && _state.value.activeConversationId == convId) {
                                loadConversationDetail(convId)
                            }
                        }
                    }
                }
            }

            ImRealtimeEventDto.TYPE_FRIEND_EVENT -> {
                scope.launch {
                    refreshFriendRequests()
                    refreshFriends()
                }
            }
        }
    }

    // ── 内部状态合并与墓碑保障 ───────────────────────────────────

    private fun applyConversationDetail(detail: ImConversationDetailResponseDto) {
        val conv = detail.conversation ?: return
        upsertConversation(conv)
        _state.update { cur ->
            cur.copy(membersByConv = cur.membersByConv + (conv.id to detail.membersOrEmpty()))
        }
    }

    private fun upsertConversation(conv: ImConversationDto) {
        _state.update { cur ->
            val exists = cur.conversations.any { it.id == conv.id }
            val next = if (exists) {
                cur.conversations.map { if (it.id == conv.id) conv else it }
            } else {
                listOf(conv) + cur.conversations
            }
            cur.copy(conversations = sortConversations(next))
        }
    }

    private fun removeConversationLocally(convId: String) {
        _state.update { cur ->
            cur.copy(
                conversations = cur.conversations.filterNot { it.id == convId },
                messagesByConv = cur.messagesByConv - convId,
                hasMoreByConv = cur.hasMoreByConv - convId,
                membersByConv = cur.membersByConv - convId,
                activeConversationId = if (cur.activeConversationId == convId) null else cur.activeConversationId,
            )
        }
    }

    private fun applyMessageLocally(
        convId: String,
        msg: ImMessageDto,
        fromSelfSend: Boolean,
        patch: com.example.myapplication.data.remote.dto.ImConversationPatchDto? = null,
    ) {
        _state.update { cur ->
            val alreadyInTombstone = msg.id in cur.recalledIds
            val nextRecalled = if (msg.isRecalled) cur.recalledIds + msg.id else cur.recalledIds
            val safeMsg = applyTombstones(msg, nextRecalled)
            val existing = cur.messagesByConv[convId].orEmpty()
            val mergedMsgs = mergeMessages(existing, listOf(safeMsg), nextRecalled)
            val me = cur.currentUserId
            val isMine = fromSelfSend || (me > 0L && safeMsg.senderId == me)
            val incomingSeq = patch?.lastSeq ?: safeMsg.seq

            val updatedConvs = cur.conversations.map { conv ->
                if (conv.id != convId) {
                    conv
                } else {
                    val nextSeq = maxOf(conv.lastSeq, incomingSeq)
                    val nextReadSeq = if (isMine) maxOf(conv.lastReadSeq, nextSeq) else conv.lastReadSeq
                    val nextUnread = (nextSeq - nextReadSeq).coerceAtLeast(0L).toInt()
                    val mentionsMe = !isMine && !safeMsg.isRecalled && (
                        safeMsg.mentionAll || (me > 0L && me in safeMsg.mentionUserIdsOrEmpty())
                    )
                    val nextMentionSeq = if (mentionsMe) maxOf(conv.lastMentionSeq, safeMsg.seq) else conv.lastMentionSeq
                    val nextHasMention = if (isMine) false else (conv.hasUnreadMention || nextMentionSeq > nextReadSeq)

                    val isLatestOrNewer = incomingSeq >= conv.lastSeq
                    val nextLastMessageAt = if (isLatestOrNewer) {
                        patch?.lastMessageAt ?: safeMsg.createdAt ?: conv.lastMessageAt
                    } else {
                        conv.lastMessageAt
                    }
                    val nextPreview = if (isLatestOrNewer) {
                        if (safeMsg.isRecalled) {
                            if (alreadyInTombstone && conv.previewOrEmpty().contains("撤回了一条消息")) {
                                conv.lastMessagePreview
                            } else {
                                fallbackPreview(safeMsg)
                            }
                        } else {
                            patch?.lastMessagePreview ?: fallbackPreview(safeMsg)
                        }
                    } else {
                        conv.lastMessagePreview
                    }
                    val nextLastSenderId = if (isLatestOrNewer) {
                        patch?.lastSenderId ?: safeMsg.senderId
                    } else {
                        conv.lastSenderId
                    }
                    val nextLastSenderName = if (isLatestOrNewer) {
                        patch?.lastSenderName ?: safeMsg.senderName ?: conv.lastSenderName
                    } else {
                        conv.lastSenderName
                    }

                    conv.copy(
                        lastSeq = nextSeq,
                        lastReadSeq = nextReadSeq,
                        unreadCount = nextUnread,
                        lastMentionSeq = nextMentionSeq,
                        hasUnreadMention = nextHasMention,
                        lastMessageAt = nextLastMessageAt,
                        lastMessagePreview = nextPreview,
                        lastSenderId = nextLastSenderId,
                        lastSenderName = nextLastSenderName,
                    )
                }
            }

            cur.copy(
                recalledIds = nextRecalled,
                messagesByConv = cur.messagesByConv + (convId to mergedMsgs),
                conversations = sortConversations(updatedConvs),
            )
        }
    }

    private fun applyRecallLocally(
        convId: String,
        messageId: String,
        recalledBy: Long?,
        recalledByName: String?,
        lastMessagePreview: String?,
    ) {
        _state.update { cur ->
            val nextRecalled = cur.recalledIds + messageId
            val existing = cur.messagesByConv[convId].orEmpty()
            val updatedMsgs = existing.map { m ->
                var current = m
                if (current.id == messageId) {
                    current.attachmentId?.let { imageCache.remove(it) }
                    current = current.copy(
                        isRecalled = true,
                        content = "",
                        payload = null,
                        attachmentId = null,
                        mentionUserIds = emptyList(),
                        mentionAll = false,
                        recalledBy = recalledBy ?: current.recalledBy,
                        recalledByName = recalledByName ?: current.recalledByName,
                    )
                }
                val reply = current.replyTo
                if (reply != null && reply.id == messageId && !reply.isRecalled) {
                    current = current.copy(
                        replyTo = reply.copy(
                            isRecalled = true,
                            preview = "该消息已撤回",
                        ),
                    )
                }
                current
            }
            val updatedConvs = if (lastMessagePreview != null) {
                cur.conversations.map { conv ->
                    if (conv.id == convId) conv.copy(lastMessagePreview = lastMessagePreview) else conv
                }
            } else {
                cur.conversations
            }
            cur.copy(
                recalledIds = nextRecalled,
                messagesByConv = if (convId in cur.messagesByConv) {
                    cur.messagesByConv + (convId to updatedMsgs)
                } else {
                    cur.messagesByConv
                },
                conversations = updatedConvs,
            )
        }
    }

    private fun mergeMessages(
        existing: List<ImMessageDto>,
        incoming: List<ImMessageDto>,
        recalledIds: Set<String>,
    ): List<ImMessageDto> {
        val byId = LinkedHashMap<String, ImMessageDto>()
        val clientIdToMsgId = HashMap<String, String>()

        fun putNormalized(raw: ImMessageDto) {
            val normalized = applyTombstones(raw, recalledIds)
            val cid = normalized.clientMsgId?.takeIf { it.isNotBlank() }
            if (cid != null) {
                val prevId = clientIdToMsgId[cid]
                if (prevId != null && prevId != normalized.id) {
                    byId.remove(prevId)
                }
                clientIdToMsgId[cid] = normalized.id
            }
            val existingMsg = byId[normalized.id]
            byId[normalized.id] = if (existingMsg != null && existingMsg.isRecalled && !normalized.isRecalled) {
                existingMsg
            } else {
                normalized
            }
        }

        for (m in existing) putNormalized(m)
        for (m in incoming) putNormalized(m)

        return byId.values.sortedWith(compareBy<ImMessageDto>({ it.seq }, { it.id }))
    }

    private fun applyTombstones(msg: ImMessageDto, recalledIds: Set<String>): ImMessageDto {
        var result = msg
        if (result.id in recalledIds && !result.isRecalled) {
            result = result.copy(
                isRecalled = true,
                content = "",
                payload = null,
                attachmentId = null,
                mentionUserIds = emptyList(),
                mentionAll = false,
            )
        }
        val reply = result.replyTo
        if (reply != null && reply.id in recalledIds && !reply.isRecalled) {
            result = result.copy(
                replyTo = reply.copy(
                    isRecalled = true,
                    preview = "该消息已撤回",
                ),
            )
        }
        return result
    }

    private fun sortConversations(items: List<ImConversationDto>): List<ImConversationDto> =
        items.sortedWith(
            compareByDescending<ImConversationDto> { it.sortTimestamp() }
                .thenByDescending { it.id },
        )

    private fun fallbackPreview(msg: ImMessageDto): String {
        if (msg.isRecalled) {
            val who = msg.recalledByName?.takeIf { it.isNotBlank() } ?: msg.senderNameOrFallback
            return "$who 撤回了一条消息"
        }
        return when (msg.msgType) {
            "text" -> msg.contentOrEmpty().replace(Regex("[\\r\\n]+"), " ").trim().take(60)
            "image" -> "[图片]"
            "file" -> msg.filePayload()?.filename?.let { "[文件] $it" } ?: "[文件]"
            "library_card" -> msg.libraryCardPayload()?.name?.let { "[知识库] $it" } ?: "[知识库]"
            "node_card" -> msg.nodeCardPayload()?.nodeName?.let { "[知识点] $it" } ?: "[知识点]"
            else -> ""
        }
    }
}
