package com.example.myapplication.data.remote

import com.example.myapplication.data.auth.SessionStore
import com.google.gson.Gson
import com.google.gson.JsonParseException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Dispatcher
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream

/**
 * 所有 REST 请求的唯一出口。
 *
 * 单一事实源的理由与后端一致（AGENTS.md「单一事实源 / 唯一出口」）：baseUrl、Authorization
 * 头、超时、错误解析这四件事**只能有一处实现**。散到各 Api 类里，迟早出现
 * "某个接口忘了带 token"或"某个接口把错误吞成 null"。
 *
 * 这一层只做传输与解析，不含业务语义；业务在各自的 Repository。
 */
class ApiClient(
    baseUrl: String,
    private val sessionStore: SessionStore,
    private val gson: Gson = Gson(),
    private val client: OkHttpClient = defaultClient(),
    private val onUnauthorized: (() -> Unit)? = null,
    private val activeLibraryIdProvider: (() -> String?)? = null,
) {

    /** 暴露给 ChatApi 共用同一个 OkHttpClient 连接池与超时口径。 */
    val httpClient: OkHttpClient get() = client

    /** 去掉尾部斜杠，避免拼出 `http://host//api/...`。 */
    private val base = baseUrl.trimEnd('/')

    /**
     * 发一个 GET 并解析成 [T]。
     *
     * @param authenticated 是否带 `Authorization: Bearer`。取公钥、登录这两个
     *   接口不需要（也没有）token，其余全要。
     */
    suspend fun <T> get(
        path: String,
        type: Class<T>,
        authenticated: Boolean = true,
    ): ApiResult<T> = execute(
        path = path,
        requestBuilder = Request.Builder().url(base + path).get(),
        type = type,
        authenticated = authenticated,
    )

    /** 发一个 POST（JSON body）并解析成 [T]。 */
    suspend fun <T> post(
        path: String,
        body: Any,
        type: Class<T>,
        authenticated: Boolean = true,
        extraHeaders: Map<String, String> = emptyMap(),
    ): ApiResult<T> = executeJson(
        method = "POST",
        path = path,
        body = body,
        type = type,
        authenticated = authenticated,
        extraHeaders = extraHeaders,
    )

    /** 发一个 PATCH（JSON body）并解析成 [T]。 */
    suspend fun <T> patch(
        path: String,
        body: Any,
        type: Class<T>,
        authenticated: Boolean = true,
    ): ApiResult<T> = executeJson(
        method = "PATCH",
        path = path,
        body = body,
        type = type,
        authenticated = authenticated,
    )

    /** 发一个 DELETE 并解析成 [T]。 */
    suspend fun <T> delete(
        path: String,
        type: Class<T>,
        authenticated: Boolean = true,
    ): ApiResult<T> = execute(
        path = path,
        requestBuilder = Request.Builder().url(base + path).delete(),
        type = type,
        authenticated = authenticated,
    )

    /**
     * 流式 multipart/form-data 上传，绝不将大文件一次性读入堆内存。
     */
    suspend fun <T> postMultipartStream(
        path: String,
        formFields: Map<String, String>,
        fileFieldName: String,
        filename: String,
        mimeType: String,
        sizeBytes: Long,
        inputStreamProvider: () -> InputStream,
        type: Class<T>,
        authenticated: Boolean = true,
    ): ApiResult<T> {
        val mediaType: MediaType = mimeType.toMediaTypeOrNull() ?: OCTET_STREAM_MEDIA
        val streamingBody = object : RequestBody() {
            override fun contentType(): MediaType = mediaType

            override fun contentLength(): Long = if (sizeBytes >= 0L) sizeBytes else -1L

            override fun writeTo(sink: BufferedSink) {
                inputStreamProvider().use { input ->
                    val buffer = ByteArray(STREAM_BUFFER_BYTES)
                    while (true) {
                        val read = input.read(buffer)
                        if (read < 0) break
                        if (read > 0) {
                            sink.write(buffer, 0, read)
                        }
                    }
                }
            }
        }

        val multipart = MultipartBody.Builder().setType(MultipartBody.FORM)
        for ((k, v) in formFields) {
            multipart.addFormDataPart(k, v)
        }
        multipart.addFormDataPart(fileFieldName, filename, streamingBody)

        return execute(
            path = path,
            requestBuilder = Request.Builder().url(base + path).post(multipart.build()),
            type = type,
            authenticated = authenticated,
        )
    }

    /**
     * 受限字节读取（用于图片缩略图/原图拉取），超过 [maxBytes] 立即中止防止 OOM。
     */
    suspend fun getBytes(
        path: String,
        maxBytes: Long = DEFAULT_MAX_IMAGE_BYTES,
        authenticated: Boolean = true,
    ): ApiResult<ByteArray> = withContext(Dispatchers.IO) {
        val requestBuilder = Request.Builder().url(base + path).get()
        applyAuthAndHeaders(requestBuilder, path, authenticated)
        try {
            client.newCall(requestBuilder.build()).execute().use { response ->
                if (!response.isSuccessful) {
                    val bodyText = response.body?.string()
                    if (authenticated && response.code == 401) {
                        onUnauthorized?.invoke()
                    }
                    return@withContext ApiResult.Failure(
                        ApiErrorParser.parse(
                            httpStatus = response.code,
                            body = bodyText,
                            retryAfterHeader = response.header("Retry-After"),
                        ),
                    )
                }

                val body = response.body
                    ?: return@withContext ApiResult.Failure(
                        ApiError(ApiError.LOCAL_PARSE, "服务器返回了空文件"),
                    )
                val declaredLen = body.contentLength()
                if (declaredLen > maxBytes) {
                    return@withContext ApiResult.Failure(
                        ApiError(ApiError.LOCAL_HTTP, "文件体积超出限制"),
                    )
                }

                val out = ByteArrayOutputStream(
                    if (declaredLen in 1L..maxBytes) declaredLen.toInt() else 8192,
                )
                val buffer = ByteArray(STREAM_BUFFER_BYTES)
                var total = 0L
                body.byteStream().use { input ->
                    while (true) {
                        val read = input.read(buffer)
                        if (read < 0) break
                        total += read
                        if (total > maxBytes) {
                            return@withContext ApiResult.Failure(
                                ApiError(ApiError.LOCAL_HTTP, "文件体积超出限制"),
                            )
                        }
                        out.write(buffer, 0, read)
                    }
                }
                ApiResult.Success(out.toByteArray())
            }
        } catch (e: IOException) {
            ApiResult.Failure(
                ApiError(ApiError.LOCAL_NETWORK, "无法连接服务器，请检查网络与后端是否已启动"),
            )
        }
    }

    /**
     * 64 KB 流式下载到调用方提供的 [outputStream]，返回写入总字节数。
     */
    suspend fun downloadToStream(
        path: String,
        outputStream: OutputStream,
        maxBytes: Long = DEFAULT_MAX_FILE_BYTES,
        authenticated: Boolean = true,
    ): ApiResult<Long> = withContext(Dispatchers.IO) {
        val requestBuilder = Request.Builder().url(base + path).get()
        applyAuthAndHeaders(requestBuilder, path, authenticated)
        try {
            client.newCall(requestBuilder.build()).execute().use { response ->
                if (!response.isSuccessful) {
                    val bodyText = response.body?.string()
                    if (authenticated && response.code == 401) {
                        onUnauthorized?.invoke()
                    }
                    return@withContext ApiResult.Failure(
                        ApiErrorParser.parse(
                            httpStatus = response.code,
                            body = bodyText,
                            retryAfterHeader = response.header("Retry-After"),
                        ),
                    )
                }

                val body = response.body
                    ?: return@withContext ApiResult.Failure(
                        ApiError(ApiError.LOCAL_PARSE, "服务器返回了空文件"),
                    )
                val declaredLen = body.contentLength()
                if (declaredLen > maxBytes) {
                    return@withContext ApiResult.Failure(
                        ApiError(ApiError.LOCAL_HTTP, "文件体积超出限制"),
                    )
                }

                val buffer = ByteArray(STREAM_BUFFER_BYTES)
                var total = 0L
                body.byteStream().use { input ->
                    while (true) {
                        val read = input.read(buffer)
                        if (read < 0) break
                        total += read
                        if (total > maxBytes) {
                            return@withContext ApiResult.Failure(
                                ApiError(ApiError.LOCAL_HTTP, "文件体积超出限制"),
                            )
                        }
                        outputStream.write(buffer, 0, read)
                    }
                    outputStream.flush()
                }
                ApiResult.Success(total)
            }
        } catch (e: IOException) {
            ApiResult.Failure(
                ApiError(ApiError.LOCAL_NETWORK, "下载失败，请检查网络连接"),
            )
        }
    }

    private suspend fun <T> executeJson(
        method: String,
        path: String,
        body: Any,
        type: Class<T>,
        authenticated: Boolean,
        extraHeaders: Map<String, String> = emptyMap(),
    ): ApiResult<T> {
        val json = gson.toJson(body)
        return execute(
            path = path,
            requestBuilder = Request.Builder()
                .url(base + path)
                .method(method, json.toRequestBody(JSON_MEDIA)),
            type = type,
            authenticated = authenticated,
            extraHeaders = extraHeaders,
        )
    }

    private fun applyAuthAndHeaders(
        requestBuilder: Request.Builder,
        path: String,
        authenticated: Boolean,
        extraHeaders: Map<String, String> = emptyMap(),
    ) {
        if (authenticated) {
            val token = sessionStore.read()?.token
            if (!token.isNullOrBlank()) {
                requestBuilder.header("Authorization", "Bearer $token")
            }
            if (shouldAttachLibraryHeader(path)) {
                val activeLibId = activeLibraryIdProvider?.invoke()
                if (!activeLibId.isNullOrBlank()) {
                    requestBuilder.header("X-Library-Id", activeLibId)
                }
            }
        }
        for ((name, value) in extraHeaders) {
            if (name.isNotBlank() && value.isNotBlank()) {
                requestBuilder.header(name, value)
            }
        }
    }

    private suspend fun <T> execute(
        path: String,
        requestBuilder: Request.Builder,
        type: Class<T>,
        authenticated: Boolean,
        extraHeaders: Map<String, String> = emptyMap(),
    ): ApiResult<T> = withContext(Dispatchers.IO) {
        applyAuthAndHeaders(requestBuilder, path, authenticated, extraHeaders)

        try {
            client.newCall(requestBuilder.build()).execute().use { response ->
                val bodyText = response.body?.string()

                if (!response.isSuccessful) {
                    if (authenticated && response.code == 401) {
                        onUnauthorized?.invoke()
                    }
                    return@withContext ApiResult.Failure(
                        ApiErrorParser.parse(
                            httpStatus = response.code,
                            body = bodyText,
                            retryAfterHeader = response.header("Retry-After"),
                        ),
                    )
                }

                if (bodyText.isNullOrBlank()) {
                    return@withContext ApiResult.Failure(
                        ApiError(ApiError.LOCAL_PARSE, "服务器返回了空内容"),
                    )
                }

                try {
                    ApiResult.Success(gson.fromJson(bodyText, type))
                } catch (e: JsonParseException) {
                    // 后端 200 但 body 形状变了（字段重命名 / 换了序列化器）。
                    // 报出来比静默给 null 好查得多。
                    ApiResult.Failure(
                        ApiError(ApiError.LOCAL_PARSE, "返回格式无法解析：${e.message}"),
                    )
                }
            }
        } catch (e: IOException) {
            // 网络不通 / 超时 / 连接被拒。区分开"服务器拒绝"与"根本没连上"。
            ApiResult.Failure(
                ApiError(ApiError.LOCAL_NETWORK, "无法连接服务器，请检查网络与后端是否已启动"),
            )
        }
    }

    companion object {
        private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()
        private val OCTET_STREAM_MEDIA = "application/octet-stream".toMediaType()
        private const val STREAM_BUFFER_BYTES = 64 * 1024
        private const val DEFAULT_MAX_IMAGE_BYTES = 10L * 1024 * 1024
        private const val DEFAULT_MAX_FILE_BYTES = 25L * 1024 * 1024

        /**
         * 需要自动附带 `X-Library-Id` 请求头的路径前缀白名单。
         *
         * 统一在 [ApiClient] 出口注入，确保 `GET /api/v1/kb/tree` 与 `POST /api/v1/kb/context`
         * 以及图谱/题库/RAG 请求全部按当前激活知识库隔离；`/api/v1/plaza`、`/api/v1/auth`、
         * `/api/v1/libraries`、`/api/v1/im` 不属于单库上下文作用域，绝不注入。
         */
        private val LIBRARY_SCOPED_PREFIXES = listOf(
            "/api/v1/knowledge",
            "/api/v1/kb",
            "/api/v1/quiz",
            "/api/v1/rag",
        )

        internal fun shouldAttachLibraryHeader(path: String): Boolean =
            LIBRARY_SCOPED_PREFIXES.any { prefix ->
                path == prefix || path.startsWith("$prefix/") || path.startsWith("$prefix?")
            }

        /**
         * REST 与 SSE **共用同一份配置**（不另建 client，否则连接池与超时各一套）。
         *
         * - 并发上限：`maxRequestsPerHost = 16`，避免 IM SSE + AI 对话 SSE + 多图缩略图同时拉取
         *   饿死 OkHttp 默认 5 并发/host 池。
         * - 超时口径：对话流式响应可能几十秒才出第一个字（模型思考），所以读超时给到
         *   120s；连接超时 15s，局域网内连不上要快速失败而不是让用户干等。
         */
        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .dispatcher(Dispatcher().apply { maxRequestsPerHost = 16 })
            .connectTimeout(15, java.util.concurrent.TimeUnit.SECONDS)
            .readTimeout(120, java.util.concurrent.TimeUnit.SECONDS)
            .writeTimeout(30, java.util.concurrent.TimeUnit.SECONDS)
            .build()
    }
}
