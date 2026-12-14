package com.example.myapplication.data

import android.content.Context
import com.example.myapplication.BuildConfig
import com.example.myapplication.data.auth.AuthRepository
import com.example.myapplication.data.auth.EncryptedSessionStore
import com.example.myapplication.data.auth.SessionStore
import com.example.myapplication.data.chat.ChatRepository
import com.example.myapplication.data.chat.ConversationPrefs
import com.example.myapplication.data.chat.ConversationRepository
import com.example.myapplication.data.chat.SharedPreferencesConversationPrefs
import com.example.myapplication.data.im.ImRealtimeClient
import com.example.myapplication.data.im.ImRepository
import com.example.myapplication.data.library.LibraryPrefs
import com.example.myapplication.data.library.LibraryRepository
import com.example.myapplication.data.library.SharedPreferencesLibraryPrefs
import com.example.myapplication.data.remote.ApiClient
import com.example.myapplication.data.remote.AuthApi
import com.example.myapplication.data.remote.ChatApi
import com.example.myapplication.data.remote.ConversationApi
import com.example.myapplication.data.remote.ImApi
import com.example.myapplication.data.remote.LibraryApi

/**
 * 手写依赖容器（不用 Hilt）。
 *
 * **实例只在这里创建一次**（懒加载），由 `AiTutorApplication` 持有：
 * OkHttp 的连接池、token 存储、公钥缓存、IM 长连接都必须进程内唯一，
 * 并在统一的 [handleUnauthorized] 回调中同步清理 IM、知识库与认证状态。
 */
class AppContainer(context: Context) {

    private val appContext = context.applicationContext

    /** 会话存储：加密落盘（JWT + 用户名）。 */
    val sessionStore: SessionStore by lazy { EncryptedSessionStore(appContext) }

    val libraryPrefs: LibraryPrefs by lazy { SharedPreferencesLibraryPrefs(appContext) }

    /**
     * 共享 401/403 会话失效收口：同步停 IM SSE 并清代际与图缓存、清知识库内存态、回登录页。
     */
    private val handleUnauthorized: () -> Unit = {
        imRepository.clear()
        libraryRepository.clear()
        authRepository.onUnauthorized()
    }

    /** 网络唯一出口。baseUrl 来自 `build.gradle.kts` 的 BuildConfig。 */
    val apiClient: ApiClient by lazy {
        ApiClient(
            baseUrl = BuildConfig.API_BASE_URL,
            sessionStore = sessionStore,
            onUnauthorized = handleUnauthorized,
            activeLibraryIdProvider = { libraryRepository.currentLibraryId },
        )
    }

    val libraryApi: LibraryApi by lazy { LibraryApi(apiClient) }

    val libraryRepository: LibraryRepository by lazy {
        LibraryRepository(api = libraryApi, prefs = libraryPrefs)
    }

    val authApi: AuthApi by lazy { AuthApi(apiClient) }

    val authRepository: AuthRepository by lazy {
        AuthRepository(authApi = authApi, sessionStore = sessionStore)
    }

    /**
     * 对话接口：共用 [apiClient] 持有的 `OkHttpClient` 连接池。
     */
    val chatApi: ChatApi by lazy {
        ChatApi(
            baseUrl = BuildConfig.API_BASE_URL,
            sessionStore = sessionStore,
            client = apiClient.httpClient,
            onUnauthorized = handleUnauthorized,
            activeLibraryIdProvider = { libraryRepository.currentLibraryId },
        )
    }

    val chatRepository: ChatRepository by lazy { ChatRepository(chatApi) }

    val conversationPrefs: ConversationPrefs by lazy {
        SharedPreferencesConversationPrefs(appContext)
    }

    val conversationApi: ConversationApi by lazy { ConversationApi(apiClient) }

    val conversationRepository: ConversationRepository by lazy {
        ConversationRepository(api = conversationApi, prefs = conversationPrefs)
    }

    // ── 即时通讯（IM）依赖 ────────────────────────────────────────

    val imApi: ImApi by lazy { ImApi(apiClient) }

    val imRealtimeClient: ImRealtimeClient by lazy {
        ImRealtimeClient(
            baseUrl = BuildConfig.API_BASE_URL,
            sessionStore = sessionStore,
            baseClient = apiClient.httpClient,
            onUnauthorized = handleUnauthorized,
        )
    }

    val imRepository: ImRepository by lazy {
        ImRepository(
            imApi = imApi,
            realtimeClient = imRealtimeClient,
        )
    }
}
