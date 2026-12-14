package com.example.myapplication.data.im

import com.example.myapplication.data.auth.SessionStore
import com.example.myapplication.data.remote.ApiClient
import com.example.myapplication.data.remote.dto.ImRealtimeEventDto
import com.google.gson.Gson
import com.google.gson.JsonParseException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.Call
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.IOException
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicLong

/**
 * 统一实时事件流客户端（连接 `GET /api/v1/knowledge/events`）。
 *
 * 严格约束：
 * - 认证只走 `Authorization: Bearer <jwt>` 请求头，绝不拼 `?token=`；
 * - 派生独立 `readTimeout(45, SECONDS)` 客户端（服务端每 15s 发 `: keepalive`，45s 静默即判死链重连）；
 * - 按 W3C SSE 规范累积连续 `data:` 行直至空行，忽略注释帧 `: keepalive` 与非 `im_*` 事件；
 * - 断线或首连失败后指数退避重连（2s → 30s），建连恢复后触发 [onReconnected] 补齐离线增量；
 * - [generation] 原子代际令牌：在 [stop] 与 [start] 时自增，确保旧代际 401/403/事件绝不跨会话污染；
 * - 持有 `activeCall`，调用 [stop] 时同步执行 `call.cancel()` 避免旧连接跨账号泄漏。
 */
open class ImRealtimeClient(
    baseUrl: String,
    private val sessionStore: SessionStore,
    baseClient: OkHttpClient = ApiClient.defaultClient(),
    private val gson: Gson = Gson(),
    private val onUnauthorized: (() -> Unit)? = null,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    private val initialBackoffMs: Long = 2_000L,
    private val maxBackoffMs: Long = 30_000L,
) {
    private val base = baseUrl.trimEnd('/')

    private val sseClient: OkHttpClient = baseClient.newBuilder()
        .readTimeout(45, TimeUnit.SECONDS)
        .build()

    private val lock = Any()
    private val generation = AtomicLong(0L)
    private var job: Job? = null
    private var activeCall: Call? = null
    @Volatile
    private var running: Boolean = false

    open fun start(
        onEvent: (ImRealtimeEventDto) -> Unit,
        onReconnected: () -> Unit = {},
    ) {
        stop()
        synchronized(lock) {
            val myGen = generation.incrementAndGet()
            running = true
            job = scope.launch {
                runLoop(myGen = myGen, onEvent = onEvent, onReconnected = onReconnected)
            }
        }
    }

    /**
     * 立即停止长连接：自增代际、同步取消底层 OkHttp `Call` 与重连协程。
     */
    open fun stop() {
        val callToCancel: Call?
        val jobToCancel: Job?
        synchronized(lock) {
            generation.incrementAndGet()
            running = false
            callToCancel = activeCall
            activeCall = null
            jobToCancel = job
            job = null
        }
        callToCancel?.cancel()
        jobToCancel?.cancel()
    }

    private suspend fun isCurrentGeneration(myGen: Long): Boolean =
        running && myGen == generation.get() && currentCoroutineContext().isActive

    private suspend fun runLoop(
        myGen: Long,
        onEvent: (ImRealtimeEventDto) -> Unit,
        onReconnected: () -> Unit,
    ) {
        var backoffMs = initialBackoffMs
        var needsReconnectSync = false

        while (isCurrentGeneration(myGen)) {
            val token = sessionStore.read()?.token?.takeIf { it.isNotBlank() }
            if (token == null) {
                if (myGen == generation.get()) {
                    running = false
                }
                return
            }

            val request = Request.Builder()
                .url("$base/api/v1/knowledge/events")
                .header("Accept", "text/event-stream")
                .header("Cache-Control", "no-cache")
                .header("Authorization", "Bearer $token")
                .get()
                .build()

            val call = sseClient.newCall(request)
            synchronized(lock) {
                if (!running || myGen != generation.get()) {
                    call.cancel()
                    return
                }
                activeCall = call
            }

            var stopPermanently = false
            try {
                call.execute().use { response ->
                    if (!isCurrentGeneration(myGen)) return@use

                    if (response.code == 401 || response.code == 403) {
                        stopPermanently = true
                        if (isCurrentGeneration(myGen)) {
                            running = false
                            onUnauthorized?.invoke()
                        }
                        return@use
                    }
                    if (!response.isSuccessful) {
                        needsReconnectSync = true
                        return@use
                    }

                    // 建连成功：重置退避；若此前发生过断线或首连失败，通知上层补齐增量
                    backoffMs = initialBackoffMs
                    if (needsReconnectSync && isCurrentGeneration(myGen)) {
                        onReconnected()
                    }
                    // 一旦本次连接成功建立，后续任何断开再重连都需要触发补偿同步
                    needsReconnectSync = true

                    val source = response.body?.source() ?: return@use
                    val dataBuffer = StringBuilder()

                    while (isCurrentGeneration(myGen)) {
                        val rawLine = source.readUtf8Line() ?: break
                        val line = rawLine.removeSuffix("\r")
                        when {
                            line.isEmpty() -> {
                                if (dataBuffer.isNotEmpty()) {
                                    val payload = dataBuffer.toString()
                                    dataBuffer.setLength(0)
                                    parseEventPayload(payload)?.let { event ->
                                        if (isCurrentGeneration(myGen)) {
                                            onEvent(event)
                                        }
                                    }
                                }
                            }

                            line.startsWith(":") -> {
                                // `: keepalive` 等注释帧直接跳过
                            }

                            line.startsWith("data:") -> {
                                val content = line.removePrefix("data:").let {
                                    if (it.startsWith(" ")) it.substring(1) else it
                                }
                                if (dataBuffer.isNotEmpty()) {
                                    dataBuffer.append('\n')
                                }
                                dataBuffer.append(content)
                            }
                        }
                    }

                    // 服务端关闭流前未补末尾空行时冲刷残留帧
                    if (dataBuffer.isNotEmpty() && isCurrentGeneration(myGen)) {
                        parseEventPayload(dataBuffer.toString())?.let { event ->
                            if (isCurrentGeneration(myGen)) {
                                onEvent(event)
                            }
                        }
                    }
                }
            } catch (_: CancellationException) {
                return
            } catch (_: IOException) {
                needsReconnectSync = true
            } finally {
                synchronized(lock) {
                    if (activeCall === call) {
                        activeCall = null
                    }
                }
            }

            if (stopPermanently || !isCurrentGeneration(myGen)) {
                return
            }

            delay(backoffMs)
            backoffMs = (backoffMs * 2L).coerceAtMost(maxBackoffMs)
        }
    }

    internal fun parseEventPayload(rawPayload: String): ImRealtimeEventDto? {
        val payload = rawPayload.trim()
        if (payload.isEmpty() || payload == "[DONE]") return null
        val parsed = try {
            gson.fromJson(payload, ImRealtimeEventDto::class.java)
        } catch (_: JsonParseException) {
            return null
        } ?: return null
        return parsed.takeIf { it.type in ImRealtimeEventDto.IM_TYPES }
    }

    internal fun parseEventLine(rawLine: String): ImRealtimeEventDto? {
        val line = rawLine.removeSuffix("\r")
        if (line.isBlank() || line.startsWith(":")) return null
        if (!line.startsWith("data:")) return null
        return parseEventPayload(line.removePrefix("data:"))
    }
}
