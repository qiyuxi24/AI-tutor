package com.example.myapplication.data.remote

import com.example.myapplication.data.auth.InMemorySessionStore
import com.example.myapplication.data.auth.Session
import com.example.myapplication.data.im.ImRealtimeClient
import com.example.myapplication.data.remote.dto.ImAttachmentDto
import com.example.myapplication.data.remote.dto.ImBlockedUserDto
import com.example.myapplication.data.remote.dto.ImConversationListResponseDto
import com.example.myapplication.data.remote.dto.ImErrorHelper
import com.example.myapplication.data.remote.dto.ImFriendListResponseDto
import com.example.myapplication.data.remote.dto.ImFriendRequestListResponseDto
import com.example.myapplication.data.remote.dto.ImLibraryCardPayload
import com.example.myapplication.data.remote.dto.ImMessageDto
import com.example.myapplication.data.remote.dto.ImMessageListResponseDto
import com.example.myapplication.data.remote.dto.ImRealtimeEventDto
import com.example.myapplication.data.remote.dto.ImSettingsDto
import com.example.myapplication.data.remote.dto.ImUserSearchResponseDto
import com.google.gson.Gson
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicInteger

class ImApiTest {

    private val gson = Gson()

    @Test
    fun `全量反序列化 IM DTO 含缺失字段空安全、撤回引用、分享卡片与 blocked_users`() {
        // 1. 会话列表与 current_user_id
        val convListJson = """
            {
              "current_user_id": 42,
              "total_unread_count": 5,
              "pending_friend_requests": 2,
              "items": [
                {
                  "id": "conv_dm_1",
                  "type": "dm",
                  "name": "",
                  "display_name": "bob",
                  "owner_id": null,
                  "library_id": null,
                  "archived": false,
                  "peer_user_id": 9,
                  "peer_username": "bob",
                  "my_role": "member",
                  "member_count": 2,
                  "last_seq": 10,
                  "last_read_seq": 7,
                  "unread_count": 3,
                  "last_mention_seq": 0,
                  "has_unread_mention": false,
                  "last_message_at": "2026-12-14T08:00:00.000000Z",
                  "last_message_preview": "一起刷题吗",
                  "last_sender_id": 9,
                  "last_sender_name": "bob"
                },
                {
                  "id": "conv_lg_1",
                  "type": "library_group",
                  "name": "高等数学协作库",
                  "display_name": "高等数学协作库",
                  "owner_id": 42,
                  "library_id": "lib_math_1",
                  "archived": true,
                  "my_role": "owner",
                  "member_count": 4,
                  "last_seq": 20,
                  "last_read_seq": 18,
                  "unread_count": 2,
                  "last_mention_seq": 19,
                  "has_unread_mention": true,
                  "last_message_preview": "[知识点] 洛必达法则"
                }
              ]
            }
        """.trimIndent()
        val convList = gson.fromJson(convListJson, ImConversationListResponseDto::class.java)
        assertEquals(42L, convList.currentUserId)
        assertEquals(5, convList.totalUnreadCount)
        assertEquals(2, convList.pendingFriendRequests)
        assertEquals(2, convList.itemsOrEmpty().size)
        assertEquals("bob", convList.itemsOrEmpty()[0].resolvedTitle())
        assertTrue(convList.itemsOrEmpty()[1].archived)
        assertTrue(convList.itemsOrEmpty()[1].hasUnreadMention)
        assertEquals("lib_math_1", convList.itemsOrEmpty()[1].libraryId)

        // 2. 消息列表：含 reply_to 已撤回、library_card、node_card、image、file 与 recalled_ids
        val msgListJson = """
            {
              "has_more": true,
              "recalled_ids": ["msg_old_recalled"],
              "items": [
                {
                  "id": "msg_1",
                  "conversation_id": "conv_lg_1",
                  "seq": 18,
                  "sender_id": 9,
                  "sender_name": "bob",
                  "msg_type": "text",
                  "content": "@alice 看下这题",
                  "payload": {},
                  "reply_to": {
                    "id": "msg_17",
                    "seq": 17,
                    "sender_id": 42,
                    "sender_name": "alice",
                    "msg_type": "text",
                    "preview": "该消息已撤回",
                    "is_recalled": true
                  },
                  "mention_user_ids": [42],
                  "mention_all": false,
                  "is_recalled": false,
                  "client_msg_id": "cli_1",
                  "created_at": "2026-12-14T08:01:00.000000Z"
                },
                {
                  "id": "msg_2",
                  "conversation_id": "conv_lg_1",
                  "seq": 19,
                  "sender_id": 42,
                  "sender_name": "alice",
                  "msg_type": "library_card",
                  "content": "推荐这个库",
                  "payload": {
                    "library_id": "lib_pub_9",
                    "name": "线代冲刺",
                    "subject": "数学",
                    "description": "矩阵与特征值",
                    "visibility": "public",
                    "owner_username": "prof_chen",
                    "node_count": 32,
                    "doc_count": 5,
                    "question_count": 20,
                    "fork_count": 7
                  }
                },
                {
                  "id": "msg_3",
                  "conversation_id": "conv_lg_1",
                  "seq": 20,
                  "sender_id": 42,
                  "sender_name": "alice",
                  "msg_type": "node_card",
                  "content": "",
                  "payload": {
                    "library_id": "lib_math_1",
                    "library_name": "高等数学协作库",
                    "visibility": "private",
                    "node_id": "n_lhopital",
                    "node_name": "洛必达法则",
                    "subject": "数学",
                    "summary": "0/0 与 ∞/∞ 型未定式求极限",
                    "section_count": 3
                  }
                }
              ]
            }
        """.trimIndent()
        val msgList = gson.fromJson(msgListJson, ImMessageListResponseDto::class.java)
        assertTrue(msgList.hasMore)
        assertEquals(listOf("msg_old_recalled"), msgList.recalledIdsOrEmpty())
        assertEquals(3, msgList.itemsOrEmpty().size)

        val m1 = msgList.itemsOrEmpty()[0]
        assertTrue(m1.replyTo?.isRecalled == true)
        assertEquals("该消息已撤回", m1.replyTo?.preview)
        assertEquals(listOf(42L), m1.mentionUserIdsOrEmpty())

        val m2 = msgList.itemsOrEmpty()[1]
        val libCard = m2.libraryCardPayload()
        assertNotNull(libCard)
        assertEquals("lib_pub_9", libCard?.libraryId)
        assertEquals("线代冲刺", libCard?.name)
        assertEquals("public", libCard?.visibility)
        assertEquals(32, libCard?.nodeCount)
        assertEquals(7, libCard?.forkCount)

        val m3 = msgList.itemsOrEmpty()[2]
        val nodeCard = m3.nodeCardPayload()
        assertNotNull(nodeCard)
        assertEquals("lib_math_1", nodeCard?.libraryId)
        assertEquals("n_lhopital", nodeCard?.nodeId)
        assertEquals("洛必达法则", nodeCard?.nodeName)
        assertEquals(3, nodeCard?.sectionCount)

        // 3. 省略全部可选字段时不抛 NPE
        val emptyConv = gson.fromJson("{}", ImConversationListResponseDto::class.java)
        assertTrue(emptyConv.itemsOrEmpty().isEmpty())
        val emptyFriends = gson.fromJson("{}", ImFriendListResponseDto::class.java)
        assertTrue(emptyFriends.itemsOrEmpty().isEmpty())
        val emptyReq = gson.fromJson("{}", ImFriendRequestListResponseDto::class.java)
        assertTrue(emptyReq.incomingOrEmpty().isEmpty())
        assertTrue(emptyReq.outgoingOrEmpty().isEmpty())
        val emptySearch = gson.fromJson("{}", ImUserSearchResponseDto::class.java)
        assertTrue(emptySearch.itemsOrEmpty().isEmpty())
        val emptySettings = gson.fromJson("{}", ImSettingsDto::class.java)
        assertTrue(emptySettings.allowStrangerDm)
        assertTrue(emptySettings.allowStrangerGroupInvite)

        // 4. blocked_users 解析（E-IM-003 / E-IM-004，含缺失 username 空安全）
        val blockedBody = """
            {
              "detail": "[E-IM-004] 对方已关闭陌生人拉群，请先添加好友",
              "blocked_users": [
                {"user_id": 11, "username": "carol"},
                {"user_id": 12}
              ]
            }
        """.trimIndent()
        val parsedErr = ApiErrorParser.parse(403, blockedBody)
        assertEquals("E-IM-004", parsedErr.code)
        assertEquals(403, parsedErr.httpStatus)
        val blocked = ImErrorHelper.parseBlockedUsers(parsedErr.rawBody)
        assertEquals(
            listOf(ImBlockedUserDto(11L, "carol"), ImBlockedUserDto(12L, null)),
            blocked,
        )
        assertEquals("用户#12", blocked[1].usernameOrFallback)
    }

    @Test
    fun `ImApi 全部路径携带 Bearer 且不注入 X-Library-Id，支持流式上传与下载`() = runBlocking {
        val capturedLibHeaders = linkedMapOf<String, String?>()
        val capturedAuthHeaders = linkedMapOf<String, String?>()
        var uploadMultipartBody = ""

        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                val key = "${req.method} ${req.url.encodedPath}${req.url.encodedQuery?.let { "?$it" }.orEmpty()}"
                capturedLibHeaders[key] = req.header("X-Library-Id")
                capturedAuthHeaders[key] = req.header("Authorization")

                if (req.url.encodedPath == "/api/v1/im/attachments" && req.method == "POST") {
                    val buf = Buffer()
                    req.body?.writeTo(buf)
                    uploadMultipartBody = buf.readUtf8()
                    return@addInterceptor Response.Builder()
                        .request(req)
                        .protocol(Protocol.HTTP_1_1)
                        .code(201)
                        .message("Created")
                        .body(
                            """{"attachment_id":"att_1","conversation_id":"conv_1","kind":"image","filename":"pic.png","mime_type":"image/png","size_bytes":4,"width":2,"height":2}"""
                                .toResponseBody("application/json".toMediaType()),
                        )
                        .build()
                }
                if (req.url.encodedPath == "/api/v1/im/attachments/att_1") {
                    return@addInterceptor Response.Builder()
                        .request(req)
                        .protocol(Protocol.HTTP_1_1)
                        .code(200)
                        .message("OK")
                        .body(byteArrayOf(1, 2, 3, 4).toResponseBody("application/octet-stream".toMediaType()))
                        .build()
                }
                val json = when (req.url.encodedPath) {
                    "/api/v1/im/conversations" -> """{"current_user_id":7,"items":[],"total_unread_count":0,"pending_friend_requests":0}"""
                    "/api/v1/im/settings" -> """{"user_id":7,"allow_stranger_dm":true,"allow_stranger_group_invite":false}"""
                    "/api/v1/knowledge/graph" -> """{"nodes":[{"id":"n1","name":"微积分","subject":"数学","summary":"导数与积分"}],"edges":[]}"""
                    else -> """{"items":[]}"""
                }
                Response.Builder()
                    .request(req)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .body(json.toResponseBody("application/json".toMediaType()))
                    .build()
            }
            .build()

        val apiClient = ApiClient(
            baseUrl = "http://127.0.0.1:8000",
            sessionStore = InMemorySessionStore(Session("jwt-im-1", "alice")),
            client = okClient,
            activeLibraryIdProvider = { "lib_active_99" },
        )
        val imApi = ImApi(apiClient)

        val convRes = imApi.listConversations() as ApiResult.Success
        assertEquals(7L, convRes.value.currentUserId)

        val settingsRes = imApi.getSettings() as ApiResult.Success
        assertFalse(settingsRes.value.allowStrangerGroupInvite)

        val uploadRes = imApi.uploadAttachment(
            convId = "conv_1",
            filename = "pic.png",
            mimeType = "image/png",
            sizeBytes = 4L,
            kind = "image",
            inputStreamProvider = { ByteArrayInputStream(byteArrayOf(10, 20, 30, 40)) },
        ) as ApiResult.Success<ImAttachmentDto>
        assertEquals("att_1", uploadRes.value.attachmentId)
        assertTrue(uploadMultipartBody.contains("name=\"conversation_id\""))
        assertTrue(uploadMultipartBody.contains("conv_1"))
        assertTrue(uploadMultipartBody.contains("filename=\"pic.png\""))

        val imgBytes = imApi.fetchImageBytes("att_1") as ApiResult.Success
        assertEquals(listOf<Byte>(1, 2, 3, 4), imgBytes.value.toList())

        val out = ByteArrayOutputStream()
        val dlRes = imApi.downloadFileToOutput("att_1", out) as ApiResult.Success
        assertEquals(4L, dlRes.value)
        assertEquals(listOf<Byte>(1, 2, 3, 4), out.toByteArray().toList())

        val nodesRes = imApi.fetchLibraryNodes("lib_share_5") as ApiResult.Success
        assertEquals(1, nodesRes.value.nodesOrEmpty().size)
        assertEquals("n1", nodesRes.value.nodesOrEmpty().first().id)

        // 验证 /api/v1/im/* 全部带 Bearer 且绝不注入 X-Library-Id
        assertEquals("Bearer jwt-im-1", capturedAuthHeaders["GET /api/v1/im/conversations?type=all"])
        assertNull(capturedLibHeaders["GET /api/v1/im/conversations?type=all"])
        assertNull(capturedLibHeaders["GET /api/v1/im/settings"])
        assertNull(capturedLibHeaders["POST /api/v1/im/attachments"])
        assertNull(capturedLibHeaders["GET /api/v1/im/attachments/att_1"])
        assertNull(capturedLibHeaders["GET /api/v1/im/attachments/att_1?download=1"])
        assertEquals("Bearer jwt-im-1", capturedAuthHeaders["POST /api/v1/im/attachments"])
        assertEquals("Bearer jwt-im-1", capturedAuthHeaders["GET /api/v1/im/attachments/att_1"])

        // 校验 ApiClient 默认 Dispatcher 并发度提升至 16
        assertEquals(16, ApiClient.defaultClient().dispatcher.maxRequestsPerHost)
    }

    @Test
    fun `ImRealtimeClient 解析 im 事件 SSE 帧并忽略 keepalive 与非 IM 事件，使用 Bearer 头绝不拼 query token`() = runBlocking {
        var capturedAuth: String? = null
        var capturedQuery: String? = null
        val ssePayload = buildString {
            append(": keepalive\n\n")
            append("data: {\"type\":\"graph_updated\",\"library_id\":\"lib_1\"}\n\n")
            append("data: {\"type\":\"im_message_created\",\"conversation_id\":\"conv_1\",\"message\":{\"id\":\"m1\",\"conversation_id\":\"conv_1\",\"seq\":3,\"sender_id\":9,\"sender_name\":\"bob\",\"msg_type\":\"text\",\"content\":\"hi\"}}\n\n")
            append("data: {\"type\":\"im_message_recalled\",\"conversation_id\":\"conv_1\",\"message_id\":\"m1\",\"seq\":3,\"recalled_by\":9,\"recalled_by_name\":\"bob\"}\n\n")
            append("data: {\"type\":\"im_conversation_updated\",\"action\":\"read_synced\",\"conversation_id\":\"conv_1\",\"last_read_seq\":3,\"unread_count\":0,\"has_unread_mention\":false}\n\n")
            append("data: {\"type\":\"im_friend_event\",\"action\":\"request_received\",\"request_id\":\"fr_1\",\"user_id\":9,\"username\":\"bob\"}\n\n")
        }

        val delivered = mutableListOf<ImRealtimeEventDto>()
        val doneSignal = CompletableDeferred<Unit>()
        val requestCount = AtomicInteger(0)

        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                capturedAuth = req.header("Authorization")
                capturedQuery = req.url.encodedQuery
                if (requestCount.incrementAndGet() == 1) {
                    Response.Builder()
                        .request(req)
                        .protocol(Protocol.HTTP_1_1)
                        .code(200)
                        .message("OK")
                        .body(ssePayload.toResponseBody("text/event-stream".toMediaType()))
                        .build()
                } else {
                    // 第二次重连触发前已被 stop() 取消，若意外进入则返回 401 立刻结束
                    Response.Builder()
                        .request(req)
                        .protocol(Protocol.HTTP_1_1)
                        .code(401)
                        .message("Unauthorized")
                        .body("""{"detail":"expired"}""".toResponseBody("application/json".toMediaType()))
                        .build()
                }
            }
            .build()

        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val sseClient = ImRealtimeClient(
            baseUrl = "http://127.0.0.1:8000",
            sessionStore = InMemorySessionStore(Session("jwt-sse-secret", "alice")),
            baseClient = okClient,
            scope = scope,
            initialBackoffMs = 5_000L,
        )

        sseClient.start(
            onEvent = { ev ->
                delivered += ev
                if (delivered.size == 4) {
                    sseClient.stop()
                    doneSignal.complete(Unit)
                }
            },
        )

        withTimeout(3_000L) { doneSignal.await() }
        scope.cancel()

        assertEquals("Bearer jwt-sse-secret", capturedAuth)
        assertNull("绝不能把 JWT 放到 query 参数 ?token=", capturedQuery)
        assertEquals(
            listOf("im_message_created", "im_message_recalled", "im_conversation_updated", "im_friend_event"),
            delivered.map { it.type },
        )
        assertEquals("m1", delivered[0].message?.id)
        assertEquals("m1", delivered[1].messageId)
        assertEquals("read_synced", delivered[2].action)
        assertEquals("request_received", delivered[3].action)
    }

    @Test
    fun `ImRealtimeClient 遇 HTTP 401 与 403 立即停止重试并回调 onUnauthorized`() = runBlocking {
        for (statusCode in listOf(401, 403)) {
            val attempts = AtomicInteger(0)
            val unauthSignal = CompletableDeferred<Unit>()
            val okClient = OkHttpClient.Builder()
                .addInterceptor { chain ->
                    attempts.incrementAndGet()
                    Response.Builder()
                        .request(chain.request())
                        .protocol(Protocol.HTTP_1_1)
                        .code(statusCode)
                        .message("Denied")
                        .body("""{"detail":"[E-AUTH-005] 身份凭证无效"}""".toResponseBody("application/json".toMediaType()))
                        .build()
                }
                .build()

            val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
            val sseClient = ImRealtimeClient(
                baseUrl = "http://127.0.0.1:8000",
                sessionStore = InMemorySessionStore(Session("bad-jwt", "alice")),
                baseClient = okClient,
                onUnauthorized = { unauthSignal.complete(Unit) },
                scope = scope,
                initialBackoffMs = 10L,
            )

            sseClient.start(onEvent = {})
            withTimeout(3_000L) { unauthSignal.await() }
            // 等 100ms 确认不会发起第二次重试
            kotlinx.coroutines.delay(100L)
            assertEquals("HTTP $statusCode 不应触发重连", 1, attempts.get())
            sseClient.stop()
            scope.cancel()
        }
    }

    @Test
    fun `ImApi sendFriendRequest 与 openDm 规范化 target_user_id 与 target_username 互斥传参`() = runBlocking {
        val capturedBodies = mutableListOf<Pair<String, String>>()
        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                val buf = Buffer()
                req.body?.writeTo(buf)
                capturedBodies += req.url.encodedPath to buf.readUtf8()
                val resp = if (req.url.encodedPath.endsWith("/dm")) {
                    """{"conversation":{"id":"conv_1","type":"dm"}}"""
                } else {
                    """{"auto_accepted":false,"request":{"id":"fr_1","status":"pending"}}"""
                }
                Response.Builder()
                    .request(req)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .body(resp.toResponseBody("application/json".toMediaType()))
                    .build()
            }
            .build()

        val imApi = ImApi(
            ApiClient("http://127.0.0.1:8000", InMemorySessionStore(Session("tok", "alice")), client = okClient),
        )

        imApi.sendFriendRequest(targetUserId = 42L, targetUsername = "bob", note = "hi")
        imApi.sendFriendRequest(targetUserId = 0L, targetUsername = "  carol  ", note = "")
        imApi.openDm(targetUserId = 42L, targetUsername = "bob")
        imApi.openDm(targetUserId = -1L, targetUsername = "  dave ")

        assertEquals(4, capturedBodies.size)
        // targetUserId > 0 -> 仅发 target_user_id，剥离 target_username
        assertTrue(capturedBodies[0].second.contains("\"target_user_id\":42"))
        assertFalse(capturedBodies[0].second.contains("target_username"))
        assertTrue(capturedBodies[2].second.contains("\"target_user_id\":42"))
        assertFalse(capturedBodies[2].second.contains("target_username"))

        // targetUserId <= 0 -> 省略 target_user_id，仅发修剪后的 target_username
        assertFalse(capturedBodies[1].second.contains("target_user_id"))
        assertTrue(capturedBodies[1].second.contains("\"target_username\":\"carol\""))
        assertFalse(capturedBodies[3].second.contains("target_user_id"))
        assertTrue(capturedBodies[3].second.contains("\"target_username\":\"dave\""))
    }

    @Test
    fun `ImRealtimeClient 旧代际 401 在 stop 与重启后绝不误触发新会话 onUnauthorized，且支持多行 data 帧与首连失败后重连回调`() = runBlocking {
        // 1. 代际隔离：旧连接的 401 响应在 stop()+start() 之后到达，不得触发 onUnauthorized
        val firstReqEntered = CompletableDeferred<Unit>()
        val releaseFirstReq = CompletableDeferred<Unit>()
        val secondReqDelivered = CompletableDeferred<Unit>()
        val unauthCount = AtomicInteger(0)
        val reqNum = AtomicInteger(0)

        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val n = reqNum.incrementAndGet()
                val req = chain.request()
                if (n == 1) {
                    firstReqEntered.complete(Unit)
                    runBlocking { releaseFirstReq.await() }
                    Response.Builder()
                        .request(req)
                        .protocol(Protocol.HTTP_1_1)
                        .code(401)
                        .message("Unauthorized")
                        .body("""{"detail":"stale"}""".toResponseBody("application/json".toMediaType()))
                        .build()
                } else {
                    // 多行 W3C data 帧（跨两行拼成一个完整 JSON）
                    val multiLineSse =
                        "data: {\"type\":\"im_friend_event\",\n" +
                            "data: \"action\":\"request_received\",\"request_id\":\"fr_ml\",\"user_id\":5}\n\n"
                    Response.Builder()
                        .request(req)
                        .protocol(Protocol.HTTP_1_1)
                        .code(200)
                        .message("OK")
                        .body(multiLineSse.toResponseBody("text/event-stream".toMediaType()))
                        .build()
                }
            }
            .build()

        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val sseClient = ImRealtimeClient(
            baseUrl = "http://127.0.0.1:8000",
            sessionStore = InMemorySessionStore(Session("tok", "alice")),
            baseClient = okClient,
            onUnauthorized = { unauthCount.incrementAndGet() },
            scope = scope,
            initialBackoffMs = 5_000L,
        )

        sseClient.start(onEvent = {})
        withTimeout(3_000L) { firstReqEntered.await() }

        // 切号：stop + 重新 start，再放行旧代际的 401
        val received = mutableListOf<ImRealtimeEventDto>()
        sseClient.start(
            onEvent = { ev ->
                received += ev
                sseClient.stop()
                secondReqDelivered.complete(Unit)
            },
        )
        releaseFirstReq.complete(Unit)
        withTimeout(3_000L) { secondReqDelivered.await() }
        kotlinx.coroutines.delay(80L)

        assertEquals("旧代际 401 绝不应触发 onUnauthorized", 0, unauthCount.get())
        assertEquals(1, received.size)
        assertEquals("fr_ml", received.single().requestId)

        // 2. 首次建连失败（503），第二次建连成功时应触发 onReconnected
        val retryAttempt = AtomicInteger(0)
        val reconnectedSignal = CompletableDeferred<Unit>()
        val retryOkClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                if (retryAttempt.incrementAndGet() == 1) {
                    Response.Builder()
                        .request(req)
                        .protocol(Protocol.HTTP_1_1)
                        .code(503)
                        .message("Unavailable")
                        .body("".toResponseBody("text/plain".toMediaType()))
                        .build()
                } else {
                    Response.Builder()
                        .request(req)
                        .protocol(Protocol.HTTP_1_1)
                        .code(200)
                        .message("OK")
                        .body(": keepalive\n\n".toResponseBody("text/event-stream".toMediaType()))
                        .build()
                }
            }
            .build()

        val retrySse = ImRealtimeClient(
            baseUrl = "http://127.0.0.1:8000",
            sessionStore = InMemorySessionStore(Session("tok", "alice")),
            baseClient = retryOkClient,
            scope = scope,
            initialBackoffMs = 15L,
        )
        retrySse.start(
            onEvent = {},
            onReconnected = {
                retrySse.stop()
                reconnectedSignal.complete(Unit)
            },
        )
        withTimeout(3_000L) { reconnectedSignal.await() }
        assertTrue(retryAttempt.get() >= 2)
        scope.cancel()
    }

    @Test
    fun `ImLibraryCardPayload 支持多学科列表解析、去重修剪与旧版 subject 回落`() {
        val multiCardMsg = gson.fromJson(
            """
            {
              "id": "msg_lib_multi",
              "conversation_id": "conv_1",
              "seq": 21,
              "sender_id": 7,
              "msg_type": "library_card",
              "payload": {
                "library_id": "lib_m1",
                "name": "考研冲刺",
                "subject": "数学",
                "subjects": [" 数学 ", "英语", "数学", "  ", "专业课"],
                "description": "多学科复习",
                "visibility": "public",
                "owner_username": "alice",
                "node_count": 10,
                "doc_count": 3,
                "question_count": 12,
                "fork_count": 4
              }
            }
            """.trimIndent(),
            ImMessageDto::class.java,
        )
        val multiPayload = multiCardMsg.libraryCardPayload()
        assertNotNull(multiPayload)
        assertEquals(listOf("数学", "英语", "专业课"), multiPayload?.resolvedSubjects())

        // subjects 含数字/布尔/null 等非字符串元素时应严格忽略
        val mixedTypesMsg = gson.fromJson(
            """
            {
              "id": "msg_lib_mixed",
              "conversation_id": "conv_1",
              "seq": 23,
              "sender_id": 7,
              "msg_type": "library_card",
              "payload": {
                "library_id": "lib_m_mix",
                "name": "混合类型测试",
                "subjects": [123, true, null, "数学", {"nested": 1}, "物理"],
                "visibility": "public"
              }
            }
            """.trimIndent(),
            ImMessageDto::class.java,
        )
        assertEquals(listOf("数学", "物理"), mixedTypesMsg.libraryCardPayload()?.resolvedSubjects())

        // subjects 为空列表时回落 legacy subject
        val legacyFallbackMsg = gson.fromJson(
            """
            {
              "id": "msg_lib_legacy",
              "conversation_id": "conv_1",
              "seq": 22,
              "sender_id": 7,
              "msg_type": "library_card",
              "payload": {
                "library_id": "lib_m2",
                "name": "旧版库卡片",
                "subject": "  物理  ",
                "subjects": [],
                "visibility": "private"
              }
            }
            """.trimIndent(),
            ImMessageDto::class.java,
        )
        assertEquals(listOf("物理"), legacyFallbackMsg.libraryCardPayload()?.resolvedSubjects())

        // 直接构造且两者为空白时返回空列表
        val emptyPayload = ImLibraryCardPayload(
            libraryId = "lib_m3",
            name = "空学科库",
            subject = "   ",
            description = "",
            visibility = "private",
            ownerUsername = "",
            nodeCount = 0,
            docCount = 0,
            questionCount = 0,
            forkCount = 0,
            subjects = listOf(" ", ""),
        )
        assertTrue(emptyPayload.resolvedSubjects().isEmpty())
    }
}
