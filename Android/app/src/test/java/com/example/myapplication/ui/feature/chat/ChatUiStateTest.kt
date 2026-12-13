package com.example.myapplication.ui.feature.chat

import com.example.myapplication.data.auth.InMemorySessionStore
import com.example.myapplication.data.auth.Session
import com.example.myapplication.data.chat.ChatMessage
import com.example.myapplication.data.chat.ChatRepository
import com.example.myapplication.data.chat.ConversationRepository
import com.example.myapplication.data.chat.InMemoryConversationPrefs
import com.example.myapplication.data.library.InMemoryLibraryPrefs
import com.example.myapplication.data.library.LibraryRepository
import com.example.myapplication.data.remote.ApiClient
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.ChatApi
import com.example.myapplication.data.remote.ConversationApi
import com.example.myapplication.data.remote.LibraryApi
import com.example.myapplication.data.remote.dto.LibraryListResponseDto
import com.example.myapplication.data.remote.dto.LibrarySummaryDto
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatUiStateTest {

    @Test
    fun `headerTitle 优先展示服务端或重命名标题，否则从首条提问截取`() {
        val renamed = ChatUiState(
            conversationTitle = "线性代数期末复习",
            messages = listOf(ChatMessage("1", ChatMessage.Role.User, "随便问一个很长的问题")),
        )
        assertEquals("线性代数期末复习", renamed.headerTitle)

        val defaultServerTitle = ChatUiState(
            conversationTitle = "新对话",
            messages = listOf(ChatMessage("1", ChatMessage.Role.User, "请帮我总结二叉树遍历的核心思路")),
        )
        assertEquals("请帮我总结二叉树遍历的核心思路", defaultServerTitle.headerTitle)

        val empty = ChatUiState()
        assertEquals("AI Tutor", empty.headerTitle)
        assertFalse(empty.canNewChat)

        val active = empty.copy(messages = listOf(ChatMessage("1", ChatMessage.Role.User, "你好")))
        assertTrue(active.canNewChat)
    }

    @Test
    fun `ChatViewModel 切换知识库时同步更新顶栏库名并清空旧资料上下文与目录树`() = runBlocking {
        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                val json = when (req.url.encodedPath) {
                    "/api/v1/conversations" -> """{"conversations":[],"tombstones":[]}"""
                    "/api/v1/kb/tree" -> """{"tree":[{"id":1,"name":"高数笔记.pdf","type":"file","is_leaf":true}]}"""
                    "/api/v1/kb/context" -> """{"node_ids":[1],"file_count":1,"node_id":1}"""
                    else -> """{"status":"ok"}"""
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

        val sessionStore = InMemorySessionStore(Session("tok", "alice"))
        val fakeLibApi = object : LibraryApi(ApiClient("http://127.0.0.1:8000", sessionStore, client = okClient)) {
            override suspend fun listLibraries(page: Int, pageSize: Int): ApiResult<LibraryListResponseDto> =
                ApiResult.Success(
                    LibraryListResponseDto(
                        items = listOf(
                            LibrarySummaryDto(id = "lib_1", name = "高等数学", myRole = "owner", isDefault = true),
                            LibrarySummaryDto(id = "lib_2", name = "操作系统", myRole = "owner", isDefault = false),
                        ),
                        defaultLibraryId = "lib_1",
                    ),
                )
        }
        val libRepo = LibraryRepository(fakeLibApi, InMemoryLibraryPrefs())
        libRepo.refresh("alice")

        val apiClient = ApiClient(
            baseUrl = "http://127.0.0.1:8000",
            sessionStore = sessionStore,
            client = okClient,
            activeLibraryIdProvider = { libRepo.currentLibraryId },
        )
        val convRepo = ConversationRepository(ConversationApi(apiClient), InMemoryConversationPrefs())
        val chatRepo = ChatRepository(ChatApi("http://127.0.0.1:8000", sessionStore, client = okClient))

        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val vm = ChatViewModel(
            chatRepository = chatRepo,
            conversationRepository = convRepo,
            userName = "alice",
            libraryRepository = libRepo,
            scopeOverride = scope,
        )

        assertEquals("高等数学", vm.uiState.value.activeLibraryName)

        // 加载旧库资料树并选中上下文
        vm.loadKbTree()
        // ApiClient 走 Dispatchers.IO，等待状态落稳
        var waited = 0
        while (vm.uiState.value.kbTree.isEmpty() && waited < 40) {
            kotlinx.coroutines.delay(25)
            waited++
        }
        assertEquals(1, vm.uiState.value.kbTree.size)

        vm.selectKbNode(1L, "高数笔记.pdf")
        waited = 0
        while (vm.uiState.value.kbContext == null && waited < 40) {
            kotlinx.coroutines.delay(25)
            waited++
        }
        assertEquals("高数笔记.pdf", vm.uiState.value.kbContext?.name)

        // 切换知识库 → 顶栏库名刷新，且旧资料树与已选资料范围全部清空
        libRepo.selectLibrary("lib_2")
        assertEquals("操作系统", vm.uiState.value.activeLibraryName)
        assertNull(vm.uiState.value.kbContext)
        assertTrue(vm.uiState.value.kbTree.isEmpty())
    }

    @Test
    fun `ChatViewModel 在途 loadKbTree 于切库后才返回时丢弃旧库过期响应`() = runBlocking {
        val gate = java.util.concurrent.CountDownLatch(1)
        val entered = java.util.concurrent.CountDownLatch(1)

        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                val json = when (req.url.encodedPath) {
                    "/api/v1/conversations" -> """{"conversations":[],"tombstones":[]}"""
                    "/api/v1/kb/tree" -> {
                        entered.countDown()
                        gate.await(3, java.util.concurrent.TimeUnit.SECONDS)
                        """{"tree":[{"id":99,"name":"旧库高数讲义.pdf","type":"file","is_leaf":true}]}"""
                    }
                    else -> """{"status":"ok"}"""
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

        val sessionStore = InMemorySessionStore(Session("tok", "alice"))
        val fakeLibApi = object : LibraryApi(ApiClient("http://127.0.0.1:8000", sessionStore, client = okClient)) {
            override suspend fun listLibraries(page: Int, pageSize: Int): ApiResult<LibraryListResponseDto> =
                ApiResult.Success(
                    LibraryListResponseDto(
                        items = listOf(
                            LibrarySummaryDto(id = "lib_1", name = "高等数学", myRole = "owner", isDefault = true),
                            LibrarySummaryDto(id = "lib_2", name = "操作系统", myRole = "owner", isDefault = false),
                        ),
                        defaultLibraryId = "lib_1",
                    ),
                )
        }
        val libRepo = LibraryRepository(fakeLibApi, InMemoryLibraryPrefs())
        libRepo.refresh("alice")

        val apiClient = ApiClient(
            baseUrl = "http://127.0.0.1:8000",
            sessionStore = sessionStore,
            client = okClient,
            activeLibraryIdProvider = { libRepo.currentLibraryId },
        )
        val convRepo = ConversationRepository(ConversationApi(apiClient), InMemoryConversationPrefs())
        val chatRepo = ChatRepository(ChatApi("http://127.0.0.1:8000", sessionStore, client = okClient))

        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val vm = ChatViewModel(
            chatRepository = chatRepo,
            conversationRepository = convRepo,
            userName = "alice",
            libraryRepository = libRepo,
            scopeOverride = scope,
        )

        // 在 lib_1 发起 loadKbTree，请求卡在网络层
        vm.loadKbTree()
        assertTrue(entered.await(2, java.util.concurrent.TimeUnit.SECONDS))

        // 切换到 lib_2，再放行旧请求响应
        libRepo.selectLibrary("lib_2")
        gate.countDown()
        kotlinx.coroutines.delay(150)

        assertEquals("操作系统", vm.uiState.value.activeLibraryName)
        assertTrue("切库后旧库在途响应必须被丢弃", vm.uiState.value.kbTree.isEmpty())
        assertFalse(vm.uiState.value.isLoadingKbTree)
    }
}
