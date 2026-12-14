package com.example.myapplication.ui.feature.im

import com.example.myapplication.data.auth.InMemorySessionStore
import com.example.myapplication.data.auth.Session
import com.example.myapplication.data.im.ImAttachmentDownloader
import com.example.myapplication.data.im.ImImageDecoder
import com.example.myapplication.data.im.ImRealtimeClient
import com.example.myapplication.data.im.ImRepository
import com.example.myapplication.data.im.ImTimeHelper
import com.example.myapplication.data.remote.ApiClient
import com.example.myapplication.data.remote.ApiError
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.ImApi
import com.example.myapplication.data.remote.dto.AcceptFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.AddGroupMembersResponseDto
import com.example.myapplication.data.remote.dto.CreateFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.DeleteFriendResponseDto
import com.example.myapplication.data.remote.dto.DissolveGroupResponseDto
import com.example.myapplication.data.remote.dto.ImBlockedUserDto
import com.example.myapplication.data.remote.dto.ImConversationDetailResponseDto
import com.example.myapplication.data.remote.dto.ImConversationDto
import com.example.myapplication.data.remote.dto.ImConversationListResponseDto
import com.example.myapplication.data.remote.dto.ImConversationPatchDto
import com.example.myapplication.data.remote.dto.ImFriendDto
import com.example.myapplication.data.remote.dto.ImFriendListResponseDto
import com.example.myapplication.data.remote.dto.ImFriendRequestDto
import com.example.myapplication.data.remote.dto.ImFriendRequestListResponseDto
import com.example.myapplication.data.remote.dto.ImMemberDto
import com.example.myapplication.data.remote.dto.ImMessageDto
import com.example.myapplication.data.remote.dto.ImMessageListResponseDto
import com.example.myapplication.data.remote.dto.ImRealtimeEventDto
import com.example.myapplication.data.remote.dto.ImReplyPreviewDto
import com.example.myapplication.data.remote.dto.ImSettingsDto
import com.example.myapplication.data.remote.dto.ImSingleConversationResponseDto
import com.example.myapplication.data.remote.dto.MarkReadResponseDto
import com.example.myapplication.data.remote.dto.RejectFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.RemoveGroupMemberResponseDto
import com.example.myapplication.data.remote.dto.SendMessageRequestDto
import com.example.myapplication.data.remote.dto.SendMessageResponseDto
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ImViewModelTest {

    private class FakeRealtimeClient : ImRealtimeClient(
        baseUrl = "http://127.0.0.1:8000",
        sessionStore = InMemorySessionStore(Session("tok", "alice")),
    ) {
        var startedCount = 0
        var stoppedCount = 0
        private var eventCallback: ((ImRealtimeEventDto) -> Unit)? = null
        private var reconnectCallback: (() -> Unit)? = null

        override fun start(onEvent: (ImRealtimeEventDto) -> Unit, onReconnected: () -> Unit) {
            startedCount++
            eventCallback = onEvent
            reconnectCallback = onReconnected
        }

        override fun stop() {
            stoppedCount++
            eventCallback = null
            reconnectCallback = null
        }

        fun emit(event: ImRealtimeEventDto) {
            eventCallback?.invoke(event)
        }

        fun triggerReconnect() {
            reconnectCallback?.invoke()
        }
    }

    private class FakeImApi : ImApi(
        ApiClient("http://127.0.0.1:8000", InMemorySessionStore(Session("tok", "alice"))),
    ) {
        val sentRequests = mutableListOf<Pair<String, SendMessageRequestDto>>()
        val markReadCalls = mutableListOf<Pair<String, Long?>>()
        val friendRequestCalls = mutableListOf<Long?>()
        var imageFetchCalls = 0

        var conversationsResponder: suspend () -> ApiResult<ImConversationListResponseDto> = {
            ApiResult.Success(
                ImConversationListResponseDto(
                    currentUserId = 1L,
                    items = listOf(
                        sampleConv("conv_dm_1", "dm", "bob", unread = 2, lastSeq = 5, readSeq = 3),
                        sampleConv("conv_grp_1", "group", "刷题小组", unread = 1, lastSeq = 8, readSeq = 7, myRole = "owner"),
                        sampleConv("conv_lg_1", "library_group", "高数协作库", unread = 0, lastSeq = 4, readSeq = 4, libraryId = "lib_1"),
                    ),
                    totalUnreadCount = 3,
                    pendingFriendRequests = 1,
                ),
            )
        }
        var settingsResponder: suspend () -> ApiResult<ImSettingsDto> = {
            ApiResult.Success(ImSettingsDto(userId = 1L, allowStrangerDmRaw = true, allowStrangerGroupInviteRaw = true))
        }
        var friendsResponder: suspend () -> ApiResult<ImFriendListResponseDto> = {
            ApiResult.Success(ImFriendListResponseDto(items = listOf(ImFriendDto(2L, "bob", dmConversationId = "conv_dm_1"))))
        }
        var friendRequestsResponder: suspend () -> ApiResult<ImFriendRequestListResponseDto> = {
            ApiResult.Success(
                ImFriendRequestListResponseDto(
                    incoming = listOf(
                        ImFriendRequestDto(
                            id = "fr_in_1",
                            fromUserId = 3L,
                            fromUsername = "carol",
                            toUserId = 1L,
                            toUsername = "alice",
                            note = "一起复习线代",
                            status = "pending",
                        ),
                    ),
                    outgoing = emptyList(),
                    pendingIncomingCount = 1,
                ),
            )
        }
        var openDmResponder: suspend (Long?, String?) -> ApiResult<ImSingleConversationResponseDto> = { uid, _ ->
            ApiResult.Success(ImSingleConversationResponseDto(sampleConv("conv_dm_${uid ?: 0}", "dm", "user_$uid")))
        }
        var createGroupResponder: suspend (String, List<Long>) -> ApiResult<ImConversationDetailResponseDto> = { name, _ ->
            ApiResult.Success(
                ImConversationDetailResponseDto(
                    conversation = sampleConv("conv_new_grp", "group", name, myRole = "owner"),
                    members = listOf(ImMemberDto(1L, "alice", "owner", isFriend = false)),
                ),
            )
        }
        var detailResponder: suspend (String) -> ApiResult<ImConversationDetailResponseDto> = { cid ->
            ApiResult.Success(
                ImConversationDetailResponseDto(
                    conversation = sampleConv(cid, "group", "刷题小组", myRole = "owner"),
                    members = listOf(
                        ImMemberDto(1L, "alice", "owner"),
                        ImMemberDto(2L, "bob", "member", isFriend = true),
                    ),
                ),
            )
        }
        var messagesResponder: suspend (String, Long?, Long?) -> ApiResult<ImMessageListResponseDto> = { cid, _, _ ->
            ApiResult.Success(
                ImMessageListResponseDto(
                    items = listOf(
                        ImMessageDto(
                            id = "msg_1",
                            conversationId = cid,
                            seq = 1L,
                            senderId = 2L,
                            senderName = "bob",
                            msgType = "text",
                            content = "你好",
                        ),
                    ),
                    hasMore = false,
                    recalledIds = emptyList(),
                ),
            )
        }
        var sendMessageResponder: suspend (String, SendMessageRequestDto) -> ApiResult<SendMessageResponseDto> = { cid, req ->
            ApiResult.Success(
                SendMessageResponseDto(
                    message = ImMessageDto(
                        id = "msg_sent_${sentRequests.size}",
                        conversationId = cid,
                        seq = 10L + sentRequests.size,
                        senderId = 1L,
                        senderName = "alice",
                        msgType = req.msgType,
                        content = req.content,
                        replyTo = req.replyToId?.let { ImReplyPreviewDto(id = it, seq = 1L, senderId = 2L, senderName = "bob", preview = "你好") },
                        mentionUserIds = req.mentionUserIds,
                        mentionAll = req.mentionAll,
                        clientMsgId = req.clientMsgId,
                    ),
                ),
            )
        }

        override suspend fun listConversations(type: String) = conversationsResponder()
        override suspend fun getSettings() = settingsResponder()
        override suspend fun updateSettings(allowStrangerDm: Boolean?, allowStrangerGroupInvite: Boolean?) =
            ApiResult.Success(
                ImSettingsDto(
                    userId = 1L,
                    allowStrangerDmRaw = allowStrangerDm ?: true,
                    allowStrangerGroupInviteRaw = allowStrangerGroupInvite ?: true,
                ),
            )
        override suspend fun listFriends() = friendsResponder()
        override suspend fun listFriendRequests() = friendRequestsResponder()
        override suspend fun sendFriendRequest(targetUserId: Long?, targetUsername: String?, note: String): ApiResult<CreateFriendRequestResponseDto> {
            friendRequestCalls += targetUserId
            return ApiResult.Success(
                CreateFriendRequestResponseDto(
                    autoAccepted = false,
                    request = ImFriendRequestDto(
                        id = "fr_out_${targetUserId ?: 0}",
                        fromUserId = 1L,
                        fromUsername = "alice",
                        toUserId = targetUserId ?: 0L,
                        toUsername = targetUsername ?: "u_$targetUserId",
                        note = note,
                        status = "pending",
                    ),
                ),
            )
        }
        override suspend fun acceptFriendRequest(requestId: String): ApiResult<AcceptFriendRequestResponseDto> {
            friendRequestsResponder = { ApiResult.Success(ImFriendRequestListResponseDto(emptyList(), emptyList(), 0)) }
            friendsResponder = {
                ApiResult.Success(
                    ImFriendListResponseDto(
                        items = listOf(
                            ImFriendDto(2L, "bob", dmConversationId = "conv_dm_1"),
                            ImFriendDto(3L, "carol"),
                        ),
                    ),
                )
            }
            return ApiResult.Success(
                AcceptFriendRequestResponseDto(
                    request = ImFriendRequestDto(id = requestId, status = "accepted"),
                    friend = ImFriendDto(3L, "carol"),
                ),
            )
        }
        override suspend fun rejectFriendRequest(requestId: String): ApiResult<RejectFriendRequestResponseDto> {
            friendRequestsResponder = { ApiResult.Success(ImFriendRequestListResponseDto(emptyList(), emptyList(), 0)) }
            return ApiResult.Success(RejectFriendRequestResponseDto(ImFriendRequestDto(id = requestId, status = "rejected")))
        }
        override suspend fun deleteFriend(friendUserId: Long) =
            ApiResult.Success(DeleteFriendResponseDto(deleted = true, friendUserId = friendUserId))
        override suspend fun openDm(targetUserId: Long?, targetUsername: String?) =
            openDmResponder(targetUserId, targetUsername)
        override suspend fun createGroup(name: String, memberUserIds: List<Long>, memberUsernames: List<String>) =
            createGroupResponder(name, memberUserIds)
        override suspend fun getConversationDetail(convId: String) = detailResponder(convId)
        override suspend fun listMessages(convId: String, beforeSeq: Long?, afterSeq: Long?, limit: Int) =
            messagesResponder(convId, beforeSeq, afterSeq)
        override suspend fun sendMessage(convId: String, request: SendMessageRequestDto): ApiResult<SendMessageResponseDto> {
            sentRequests += convId to request
            return sendMessageResponder(convId, request)
        }
        override suspend fun markRead(convId: String, lastReadSeq: Long?): ApiResult<MarkReadResponseDto> {
            markReadCalls += convId to lastReadSeq
            return ApiResult.Success(
                MarkReadResponseDto(
                    conversationId = convId,
                    lastReadSeq = lastReadSeq ?: 10L,
                    unreadCount = 0,
                    hasUnreadMention = false,
                    totalUnreadCount = 0,
                ),
            )
        }
        override suspend fun fetchImageBytes(attachmentId: String): ApiResult<ByteArray> {
            imageFetchCalls++
            return ApiResult.Success(byteArrayOf(7, 8, 9))
        }
    }

    private fun testScope(): CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)

    @Test
    fun `会话筛选、总未读与好友申请聚合角标 totalBadgeCount 计算正确`() {
        val api = FakeImApi()
        val sse = FakeRealtimeClient()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = sse, scope = scope)
        repo.start("alice")
        val vm = ImViewModel(repository = repo, ownerUserName = "alice", scopeOverride = scope)

        // 总未读 3 + 待处理好友申请 1 = 4
        assertEquals(1L, vm.uiState.value.currentUserId)
        assertEquals(3, vm.uiState.value.totalUnreadCount)
        assertEquals(1, vm.uiState.value.pendingFriendRequests)
        assertEquals(4, vm.uiState.value.totalBadgeCount)
        assertEquals(3, vm.uiState.value.filteredConversations.size)

        vm.selectFilter(ImConversationFilter.Dm)
        assertEquals(listOf("conv_dm_1"), vm.uiState.value.filteredConversations.map { it.id })

        vm.selectFilter(ImConversationFilter.Group)
        assertEquals(listOf("conv_grp_1"), vm.uiState.value.filteredConversations.map { it.id })

        vm.selectFilter(ImConversationFilter.LibraryGroup)
        assertEquals(listOf("conv_lg_1"), vm.uiState.value.filteredConversations.map { it.id })
    }

    @Test
    fun `隐私拦截 E-IM-003 与 E-IM-004 弹出 blocked_users 并支持一键发送好友申请`() {
        val api = FakeImApi()
        api.openDmResponder = { _, _ ->
            ApiResult.Failure(
                ApiError(
                    code = "E-IM-003",
                    message = "对方已关闭陌生人私聊，请先添加好友",
                    httpStatus = 403,
                    rawBody = """{"detail":"[E-IM-003] 对方已关闭陌生人私聊","blocked_users":[{"user_id":88,"username":"stranger_a"}]}""",
                ),
            )
        }
        api.createGroupResponder = { _, _ ->
            ApiResult.Failure(
                ApiError(
                    code = "E-IM-004",
                    message = "对方已关闭陌生人拉群，请先添加好友",
                    httpStatus = 403,
                    rawBody = """{"detail":"[E-IM-004] 对方已关闭陌生人拉群","blocked_users":[{"user_id":89,"username":"stranger_b"}]}""",
                ),
            )
        }

        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = FakeRealtimeClient(), scope = scope)
        repo.start("alice")
        val vm = ImViewModel(repository = repo, ownerUserName = "alice", scopeOverride = scope)

        // 1. DM 隐私拦截 -> blocked_users 解析
        vm.openDm(targetUserId = 88L)
        val dmBlock = vm.uiState.value.privacyBlockPrompt
        assertNotNull(dmBlock)
        assertEquals("E-IM-003", dmBlock?.code)
        assertEquals(listOf(ImBlockedUserDto(88L, "stranger_a")), dmBlock?.blockedUsers)

        // 一键发送好友申请
        vm.sendFriendRequest(targetUserId = 88L, targetUsername = "stranger_a")
        assertEquals(listOf<Long?>(88L), api.friendRequestCalls)

        // 2. 建群隐私拦截 E-IM-004
        vm.createGroup(name = "算法群", memberUserIds = listOf(89L))
        val grpBlock = vm.uiState.value.privacyBlockPrompt
        assertNotNull(grpBlock)
        assertEquals("E-IM-004", grpBlock?.code)
        assertEquals(listOf(ImBlockedUserDto(89L, "stranger_b")), grpBlock?.blockedUsers)
    }

    @Test
    fun `同意与拒绝好友申请即时更新好友列表与未处理计数`() {
        val api = FakeImApi()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = FakeRealtimeClient(), scope = scope)
        repo.start("alice")
        val vm = ImViewModel(repository = repo, ownerUserName = "alice", scopeOverride = scope)

        assertEquals(1, vm.uiState.value.incomingRequests.size)
        assertEquals(1, vm.uiState.value.friends.size)

        vm.acceptFriendRequest("fr_in_1")
        assertEquals(0, vm.uiState.value.incomingRequests.size)
        assertEquals(0, vm.uiState.value.pendingFriendRequests)
        assertEquals(2, vm.uiState.value.friends.size)
        assertEquals(3, vm.uiState.value.totalBadgeCount)
    }

    @Test
    fun `发送文本含引用回复与 at 成员，并与 SSE 推送按 client_msg_id 去重`() {
        val api = FakeImApi()
        val sse = FakeRealtimeClient()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = sse, scope = scope)
        repo.start("alice")
        var cidSeq = 0
        val vm = ImViewModel(
            repository = repo,
            ownerUserName = "alice",
            clientMsgIdGenerator = { "c_test_${++cidSeq}" },
            scopeOverride = scope,
        )

        vm.openConversation("conv_grp_1")
        assertEquals("conv_grp_1", vm.uiState.value.activeConversationId)
        assertTrue(api.markReadCalls.any { it.first == "conv_grp_1" })

        val targetMsg = vm.uiState.value.activeMessages.first()
        vm.setReplyTarget(targetMsg)
        vm.onComposerTextChange("看这里 @")
        assertTrue(vm.uiState.value.showMentionPicker)
        vm.addMentionMember(ImMemberDto(2L, "bob", "member"))
        assertFalse(vm.uiState.value.showMentionPicker)
        assertTrue(vm.uiState.value.composerText.contains("@bob "))
        assertEquals(listOf(2L), vm.uiState.value.mentionUserIds)

        vm.sendTextMessage()
        assertEquals(1, api.sentRequests.size)
        val sentReq = api.sentRequests.single().second
        assertEquals("text", sentReq.msgType)
        assertEquals("msg_1", sentReq.replyToId)
        assertEquals(listOf(2L), sentReq.mentionUserIds)
        assertEquals("c_test_1", sentReq.clientMsgId)
        assertEquals("", vm.uiState.value.composerText)
        assertNull(vm.uiState.value.replyTarget)

        val countAfterSend = vm.uiState.value.activeMessages.size
        // SSE 回推同一条消息（相同 client_msg_id / id）绝不重复渲染
        sse.emit(
            ImRealtimeEventDto(
                type = ImRealtimeEventDto.TYPE_MESSAGE_CREATED,
                conversationId = "conv_grp_1",
                message = ImMessageDto(
                    id = "msg_sent_1",
                    conversationId = "conv_grp_1",
                    seq = 11L,
                    senderId = 1L,
                    senderName = "alice",
                    msgType = "text",
                    content = sentReq.content,
                    clientMsgId = "c_test_1",
                ),
            ),
        )
        assertEquals(countAfterSend, vm.uiState.value.activeMessages.size)
    }

    @Test
    fun `实时 im_message_created 与 im_message_recalled 更新列表、脱敏引用并维护 recalledIds 墓碑`() {
        val api = FakeImApi()
        val sse = FakeRealtimeClient()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = sse, scope = scope)
        repo.start("alice")
        val vm = ImViewModel(repository = repo, ownerUserName = "alice", scopeOverride = scope)

        vm.openConversation("conv_grp_1")

        // 1. 他人发来一条新消息并 @alice（1L）
        sse.emit(
            ImRealtimeEventDto(
                type = ImRealtimeEventDto.TYPE_MESSAGE_CREATED,
                conversationId = "conv_grp_1",
                message = ImMessageDto(
                    id = "msg_99",
                    conversationId = "conv_grp_1",
                    seq = 9L,
                    senderId = 2L,
                    senderName = "bob",
                    msgType = "text",
                    content = "有题讨论 @alice",
                    mentionUserIds = listOf(1L),
                ),
                conversationPatch = ImConversationPatchDto(
                    lastSeq = 9L,
                    lastMessagePreview = "有题讨论 @alice",
                    lastSenderId = 2L,
                    lastSenderName = "bob",
                ),
            ),
        )
        // 再来一条引用 msg_99 的消息
        sse.emit(
            ImRealtimeEventDto(
                type = ImRealtimeEventDto.TYPE_MESSAGE_CREATED,
                conversationId = "conv_grp_1",
                message = ImMessageDto(
                    id = "msg_100",
                    conversationId = "conv_grp_1",
                    seq = 10L,
                    senderId = 2L,
                    senderName = "bob",
                    msgType = "text",
                    content = "补充一句",
                    replyTo = ImReplyPreviewDto(id = "msg_99", seq = 9L, senderId = 2L, senderName = "bob", preview = "有题讨论 @alice"),
                ),
            ),
        )
        assertTrue(vm.uiState.value.activeMessages.any { it.id == "msg_99" })

        // 2. 收到撤回事件 -> 原消息清空 + 引用消息动态脱敏 + 写入 recalledIds 墓碑
        sse.emit(
            ImRealtimeEventDto(
                type = ImRealtimeEventDto.TYPE_MESSAGE_RECALLED,
                conversationId = "conv_grp_1",
                messageId = "msg_99",
                seq = 9L,
                recalledBy = 2L,
                recalledByName = "bob",
                lastMessagePreview = "bob 撤回了一条消息",
            ),
        )

        val recalledMsg = vm.uiState.value.activeMessages.first { it.id == "msg_99" }
        assertTrue(recalledMsg.isRecalled)
        assertEquals("", recalledMsg.contentOrEmpty())
        assertTrue("msg_99" in repo.state.value.recalledIds)

        val quotingMsg = vm.uiState.value.activeMessages.first { it.id == "msg_100" }
        assertTrue(quotingMsg.replyTo?.isRecalled == true)
        assertEquals("该消息已撤回", quotingMsg.replyTo?.previewOrFallback)

        // 3. 乱序旧事件再次到达 msg_99（含明文 conversation_patch），被 recalledIds 墓碑挡住不会复活正文与会话预览
        sse.emit(
            ImRealtimeEventDto(
                type = ImRealtimeEventDto.TYPE_MESSAGE_CREATED,
                conversationId = "conv_grp_1",
                message = ImMessageDto(
                    id = "msg_99",
                    conversationId = "conv_grp_1",
                    seq = 9L,
                    senderId = 2L,
                    senderName = "bob",
                    msgType = "text",
                    content = "试图复活的正文",
                    mentionUserIds = listOf(1L),
                ),
                conversationPatch = ImConversationPatchDto(
                    lastSeq = 9L,
                    lastMessagePreview = "试图复活的明文预览",
                    lastSenderId = 2L,
                    lastSenderName = "bob",
                ),
            ),
        )
        val stillRecalled = vm.uiState.value.activeMessages.first { it.id == "msg_99" }
        assertTrue(stillRecalled.isRecalled)
        assertEquals("", stillRecalled.contentOrEmpty())
        val convAfterStale = repo.state.value.conversations.first { it.id == "conv_grp_1" }
        assertFalse(
            "已撤回或乱序旧消息绝不可覆盖会话预览为复活明文",
            convAfterStale.previewOrEmpty().contains("试图复活"),
        )
    }

    @Test
    fun `clear 自增代际、停 SSE、清图缓存并丢弃旧账号在途响应`() = runBlocking {
        val api = FakeImApi()
        val gate = CompletableDeferred<ApiResult<ImConversationListResponseDto>>()
        api.conversationsResponder = { gate.await() }

        val sse = FakeRealtimeClient()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = sse, scope = scope)

        // 预热一条图片缓存
        val firstFetch = repo.getOrFetchImageBytes("att_cache_1")
        assertTrue(firstFetch.isSuccess)
        assertEquals(1, api.imageFetchCalls)
        // 第二次命中 LRU 缓存不发网络请求
        assertTrue(repo.getOrFetchImageBytes("att_cache_1").isSuccess)
        assertEquals(1, api.imageFetchCalls)

        // 账号 alice 发起在途会话刷新
        val refreshJob = scope.launch { repo.start("alice") }
        val genBefore = repo.currentGeneration()

        // 登出/切号调用 clear()
        repo.clear()
        assertTrue(repo.currentGeneration() > genBefore)
        assertTrue(sse.stoppedCount >= 1)

        // 旧账号在途响应姗姗来迟 -> 必须被代际屏障丢弃，绝不污染清空后的状态
        gate.complete(
            ApiResult.Success(
                ImConversationListResponseDto(
                    currentUserId = 999L,
                    items = listOf(sampleConv("conv_stale", "dm", "ghost")),
                    totalUnreadCount = 9,
                ),
            ),
        )
        refreshJob.join()

        assertEquals(0L, repo.state.value.currentUserId)
        assertTrue(repo.state.value.conversations.isEmpty())
        assertEquals(0, repo.state.value.totalBadgeCount)

        // 缓存已被 evictAll 清空，再次取图会重新请求网络
        assertTrue(repo.getOrFetchImageBytes("att_cache_1").isSuccess)
        assertEquals(2, api.imageFetchCalls)
    }

    @Test
    fun `ImImageDecoder 2-pass 降采样计算满足 2048px 与 25MP 防 OOM 边界`() {
        assertEquals(1, ImImageDecoder.computeInSampleSize(1024, 768))
        assertEquals(2, ImImageDecoder.computeInSampleSize(4096, 3072))
        assertEquals(4, ImImageDecoder.computeInSampleSize(8192, 2000))
        // 超过 25MP 的极端解压炸弹直接拒绝（返回 null）
        assertNull(ImImageDecoder.computeInSampleSizeOrNull(8192, 6144))
        assertNull(ImImageDecoder.computeInSampleSizeOrNull(6000, 5000))
        assertNull(ImImageDecoder.computeInSampleSizeOrNull(0, 100))
    }

    @Test
    fun `切号后旧账号僵尸 ImViewModel 被 sessionUserName 门禁隔离，绝不镜像新账号状态或误调 markRead`() {
        val api = FakeImApi()
        val sse = FakeRealtimeClient()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = sse, scope = scope)

        // 1. Alice 登录并打开会话
        repo.start("alice")
        val aliceVm = ImViewModel(repository = repo, ownerUserName = "alice", scopeOverride = scope)
        aliceVm.openConversation("conv_grp_1")
        assertEquals("conv_grp_1", aliceVm.uiState.value.activeConversationId)

        // 2. 登出并切换到 Bob（模拟 Activity 作用域 ViewModelStore 仍存活的旧 aliceVm）
        repo.clear()
        assertTrue(aliceVm.uiState.value.conversations.isEmpty())
        assertNull(aliceVm.uiState.value.activeConversationId)

        api.conversationsResponder = {
            ApiResult.Success(
                ImConversationListResponseDto(
                    currentUserId = 2L,
                    items = listOf(sampleConv("conv_bob_1", "dm", "carol", unread = 1, lastSeq = 5, readSeq = 4)),
                    totalUnreadCount = 1,
                    pendingFriendRequests = 0,
                ),
            )
        }
        repo.start("bob")
        val bobVm = ImViewModel(repository = repo, ownerUserName = "bob", scopeOverride = scope)
        bobVm.openConversation("conv_bob_1")
        // Bob 主动上翻（不在底部），此时收到新消息只应显示「有新消息 ↓」而不应自动 markRead
        bobVm.onListAtBottomChanged(false)
        api.markReadCalls.clear()

        // Alice VM 不应镜像 Bob 的任何会话或激活房间
        assertTrue(aliceVm.uiState.value.conversations.isEmpty())
        assertNull(aliceVm.uiState.value.activeConversationId)

        // 推一条给 Bob 当前房间的他人新消息
        sse.emit(
            ImRealtimeEventDto(
                type = ImRealtimeEventDto.TYPE_MESSAGE_CREATED,
                conversationId = "conv_bob_1",
                message = ImMessageDto(
                    id = "msg_bob_new",
                    conversationId = "conv_bob_1",
                    seq = 6L,
                    senderId = 3L,
                    senderName = "carol",
                    msgType = "text",
                    content = "给 Bob 的消息",
                ),
            ),
        )

        assertTrue(bobVm.uiState.value.hasUnreadBelow)
        assertTrue("旧账号 Alice VM 绝不能替 Bob 自动调 markRead", api.markReadCalls.isEmpty())
        assertTrue(aliceVm.uiState.value.conversations.isEmpty())
    }

    @Test
    fun `syncOnReconnect 尾窗刷新在已缓存更早历史且 hasMore 为 false 时不重置 hasMore`() = runBlocking {
        val api = FakeImApi()
        val sse = FakeRealtimeClient()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = sse, scope = scope)
        repo.start("alice")

        // 先加载尾页（seq 4..5, hasMore = true），再向上翻页到底（seq 1..3, hasMore = false）
        api.messagesResponder = { cid, beforeSeq, _ ->
            if (beforeSeq == null) {
                ApiResult.Success(
                    ImMessageListResponseDto(
                        items = listOf(
                            ImMessageDto(id = "m4", conversationId = cid, seq = 4L, senderId = 2L, content = "4"),
                            ImMessageDto(id = "m5", conversationId = cid, seq = 5L, senderId = 2L, content = "5"),
                        ),
                        hasMore = true,
                    ),
                )
            } else {
                ApiResult.Success(
                    ImMessageListResponseDto(
                        items = listOf(
                            ImMessageDto(id = "m1", conversationId = cid, seq = 1L, senderId = 2L, content = "1"),
                            ImMessageDto(id = "m2", conversationId = cid, seq = 2L, senderId = 2L, content = "2"),
                            ImMessageDto(id = "m3", conversationId = cid, seq = 3L, senderId = 2L, content = "3"),
                        ),
                        hasMore = false,
                    ),
                )
            }
        }

        repo.setActiveConversation("conv_grp_1")
        repo.loadMessages("conv_grp_1", limit = 30)
        assertEquals(true, repo.state.value.hasMoreByConv["conv_grp_1"])

        repo.loadMessages("conv_grp_1", beforeSeq = 4L, limit = 30)
        assertEquals(false, repo.state.value.hasMoreByConv["conv_grp_1"])

        // 重连触发尾窗 30 条刷新（返回 seq 4..5 且后端报告 hasMore = true），但本地已有 seq 1 < 4 且已触顶
        repo.syncOnReconnect()
        assertEquals(false, repo.state.value.hasMoreByConv["conv_grp_1"])
    }

    @Test
    fun `ImTimeHelper 时间解析、120s 撤回窗口、体积格式化与附件文件名消毒覆盖边界`() {
        val ms = ImTimeHelper.parseUtcIsoToMs("2026-12-14T08:00:00.123456Z")
        assertNotNull(ms)
        val msNoFrac = ImTimeHelper.parseUtcIsoToMs("2026-12-14T08:00:00Z")
        assertNotNull(msNoFrac)
        assertEquals(123L, ms!! - msNoFrac!!)
        assertNull(ImTimeHelper.parseUtcIsoToMs("not-a-timestamp"))

        assertTrue(ImTimeHelper.isWithinRecallWindow("2026-12-14T08:00:00Z", nowMs = msNoFrac + 119_000L))
        assertFalse(ImTimeHelper.isWithinRecallWindow("2026-12-14T08:00:00Z", nowMs = msNoFrac + 121_000L))

        assertEquals("512 B", ImTimeHelper.formatFileSize(512L))
        assertEquals("2.0 KB", ImTimeHelper.formatFileSize(2048L))
        assertEquals("1.5 MB", ImTimeHelper.formatFileSize(1536L * 1024L))

        // 文件名消毒：剥离路径、bidi RLO 欺骗字符，并截断超长名同时保留扩展名
        val bidiName = "../dir/report\u202efdp.exe.pdf"
        val cleanBidi = ImAttachmentDownloader.sanitizeFilename(bidiName)
        assertFalse(cleanBidi.contains("\u202e"))
        assertFalse(cleanBidi.contains("/"))
        assertTrue(cleanBidi.endsWith(".pdf"))

        val longName = "a".repeat(140) + ".docx"
        val cleanLong = ImAttachmentDownloader.sanitizeFilename(longName)
        assertTrue(cleanLong.length <= 100)
        assertTrue(cleanLong.endsWith(".docx"))
    }

    @Test
    fun `addMentionMember 与 selectMentionAll 推进 composerCursorOffset 与版本到文本末尾，发送后归零`() {
        val api = FakeImApi()
        val sse = FakeRealtimeClient()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = sse, scope = scope)
        repo.start("alice")
        val vm = ImViewModel(repository = repo, ownerUserName = "alice", scopeOverride = scope)

        vm.openConversation("conv_grp_1")
        val initialVer = vm.uiState.value.composerSelectionVersion

        // 1. 键入 "@" 后选择成员 im_web -> 文本为 "@im_web "，光标落在末尾（length = 8）且版本号递增
        vm.onComposerTextChange("@")
        vm.addMentionMember(ImMemberDto(9L, "im_web", "member"))
        assertEquals("@im_web ", vm.uiState.value.composerText)
        assertEquals("@im_web ".length, vm.uiState.value.composerCursorOffset)
        assertTrue(vm.uiState.value.composerSelectionVersion > initialVer)

        val verAfterMember = vm.uiState.value.composerSelectionVersion
        // 2. 继续选择 @所有人 -> 文本追加 "@所有人 "，光标推进到新文本末尾且版本号再次递增
        vm.selectMentionAll()
        assertEquals("@im_web @所有人 ", vm.uiState.value.composerText)
        assertEquals("@im_web @所有人 ".length, vm.uiState.value.composerCursorOffset)
        assertTrue(vm.uiState.value.composerSelectionVersion > verAfterMember)

        val verAfterAll = vm.uiState.value.composerSelectionVersion
        // 3. 发送消息后清空输入框，光标归 0 且版本号递增
        vm.sendTextMessage()
        assertEquals("", vm.uiState.value.composerText)
        assertEquals(0, vm.uiState.value.composerCursorOffset)
        assertTrue(vm.uiState.value.composerSelectionVersion > verAfterAll)
    }

    @Test
    fun `切换 Tab、进入会话与退出会话均自动清除遗留的 statusMessage`() {
        val api = FakeImApi()
        val sse = FakeRealtimeClient()
        val scope = testScope()
        val repo = ImRepository(imApi = api, realtimeClient = sse, scope = scope)
        repo.start("alice")
        val vm = ImViewModel(repository = repo, ownerUserName = "alice", scopeOverride = scope)

        vm.showStatusMessage("好友申请已发送")
        assertEquals("好友申请已发送", vm.uiState.value.statusMessage)
        vm.selectTab(ImMainTab.Contacts)
        assertNull("切换消息/通讯录 Tab 应清除旧状态提示", vm.uiState.value.statusMessage)

        vm.showStatusMessage("已同意好友申请")
        vm.openConversation("conv_grp_1")
        assertNull("进入会话应清除旧状态提示", vm.uiState.value.statusMessage)

        vm.showStatusMessage("消息已撤回")
        assertEquals("消息已撤回", vm.uiState.value.statusMessage)
        vm.closeConversation()
        assertNull("返回会话列表应清除旧状态提示", vm.uiState.value.statusMessage)

        vm.openConversation("conv_grp_1")
        vm.showStatusMessage("群聊已解散")
        vm.closeConversation(preserveStatusMessage = true)
        assertEquals("退群或解散返回列表时应保留终态提示供 3 秒自动消隐", "群聊已解散", vm.uiState.value.statusMessage)
    }

    companion object {
        private fun sampleConv(
            id: String,
            type: String,
            name: String,
            unread: Int = 0,
            lastSeq: Long = 1L,
            readSeq: Long = 1L,
            myRole: String = "member",
            libraryId: String? = null,
        ) = ImConversationDto(
            id = id,
            type = type,
            name = name,
            displayName = name,
            libraryId = libraryId,
            myRole = myRole,
            memberCount = 2,
            lastSeq = lastSeq,
            lastReadSeq = readSeq,
            unreadCount = unread,
            lastMessageAt = "2026-12-14T08:00:00.000000Z",
        )
    }
}
