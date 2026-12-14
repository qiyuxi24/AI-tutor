package com.example.myapplication.data.remote

import com.example.myapplication.data.auth.InMemorySessionStore
import com.example.myapplication.data.auth.Session
import com.example.myapplication.data.chat.ChatMessage
import com.example.myapplication.data.chat.ChatRepository
import com.example.myapplication.data.remote.dto.ChatRequest
import com.example.myapplication.data.remote.dto.ForkLibraryResponseDto
import com.example.myapplication.data.remote.dto.LibraryListResponseDto
import com.example.myapplication.data.remote.dto.PlazaDetailResponseDto
import com.example.myapplication.data.remote.dto.PlazaListResponseDto
import com.example.myapplication.data.remote.dto.PlazaSubjectsResponseDto
import com.example.myapplication.data.remote.dto.StatusResponse
import com.google.gson.Gson
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LibraryApiTest {

    private val gson = Gson()

    @Test
    fun `反序列化我的知识库列表真实后端 JSON 夹具`() {
        val json = """
            {
              "items": [
                {
                  "id": "lib_a1b2c3",
                  "name": "高等数学精讲",
                  "subject": "数学",
                  "description": "微积分与级数",
                  "visibility": "public",
                  "is_default": true,
                  "owner_id": 7,
                  "owner_username": "alice",
                  "my_role": "owner",
                  "forked_from": null,
                  "forked_from_name": "",
                  "forked_from_owner": "",
                  "fork_count": 12,
                  "node_count": 34,
                  "doc_count": 5,
                  "question_count": 18,
                  "member_count": 2,
                  "published_at": "2026-11-20T08:30:00Z"
                },
                {
                  "id": "lib_collab_1",
                  "name": "线性代数共享库",
                  "subject": "数学",
                  "description": "组队备考",
                  "visibility": "private",
                  "is_default": false,
                  "owner_id": 9,
                  "owner_username": "bob",
                  "my_role": "editor",
                  "forked_from": "lib_origin_1",
                  "forked_from_name": "线代原版",
                  "forked_from_owner": "prof_chen",
                  "fork_count": 0,
                  "node_count": 20,
                  "doc_count": 3,
                  "question_count": 9,
                  "member_count": 4,
                  "published_at": null
                }
              ],
              "default_library_id": "lib_a1b2c3",
              "pagination": {
                "page": 1,
                "page_size": 50,
                "total_items": 2,
                "total_pages": 1
              }
            }
        """.trimIndent()

        val parsed = gson.fromJson(json, LibraryListResponseDto::class.java)
        assertEquals("lib_a1b2c3", parsed.defaultLibraryId)
        assertEquals(2, parsed.itemsOrEmpty().size)
        assertEquals(1, parsed.pagination?.totalPages)

        val first = parsed.itemsOrEmpty()[0]
        assertEquals("owner", first.myRole)
        assertTrue(first.isDefault)
        assertEquals(18, first.questionCount)
        assertEquals(34, first.nodeCount)
        assertEquals(5, first.docCount)
        assertEquals(12, first.forkCount)

        val second = parsed.itemsOrEmpty()[1]
        assertEquals("editor", second.myRole)
        assertEquals("lib_origin_1", second.forkedFrom)
        assertEquals("线代原版", second.forkedFromName)
        assertEquals("prof_chen", second.forkedFromOwner)
    }

    @Test
    fun `反序列化广场列表与详情预览真实 JSON 含 from_node 与字符串难度`() {
        val listJson = """
            {
              "items": [
                {
                  "id": "lib_pub_1",
                  "name": "操作系统冲刺",
                  "subject": "计算机",
                  "description": "进程、内存与文件系统",
                  "visibility": "public",
                  "is_default": false,
                  "owner_id": 3,
                  "owner_username": "teacher_li",
                  "my_role": "public_viewer",
                  "fork_count": 42,
                  "node_count": 28,
                  "doc_count": 6,
                  "question_count": 15,
                  "member_count": 1,
                  "already_forked_library_id": "lib_my_copy_1"
                }
              ],
              "pagination": {"page": 1, "page_size": 20, "total_items": 21, "total_pages": 2}
            }
        """.trimIndent()

        val listParsed = gson.fromJson(listJson, PlazaListResponseDto::class.java)
        assertEquals(1, listParsed.itemsOrEmpty().size)
        assertEquals("lib_my_copy_1", listParsed.itemsOrEmpty()[0].alreadyForkedLibraryId)
        assertEquals(2, listParsed.pagination?.totalPages)

        val detailJson = """
            {
              "library": {
                "id": "lib_pub_1",
                "name": "操作系统冲刺",
                "subject": "计算机",
                "owner_username": "teacher_li",
                "my_role": "public_viewer",
                "question_count": 15,
                "already_forked_library_id": "lib_my_copy_1"
              },
              "graph": {
                "nodes": [
                  {
                    "id": "n_1",
                    "name": "虚拟内存",
                    "subject": "计算机",
                    "summary": "分页与段页式管理",
                    "tags": ["核心", "高频"],
                    "mastery": 0,
                    "has_sections": true
                  }
                ],
                "edges": [
                  {
                    "from_node": "n_1",
                    "to_node": "n_2",
                    "relation": "depends_on",
                    "label": "依赖"
                  }
                ]
              },
              "kb_tree": [
                {
                  "id": 101,
                  "name": "讲义目录",
                  "type": "folder",
                  "is_leaf": false,
                  "children": [
                    {"id": 102, "name": "第3章内存.pdf", "type": "file", "is_leaf": true, "file_type": "pdf"}
                  ]
                }
              ],
              "sample_quizzes": [
                {
                  "id": 501,
                  "type": "single",
                  "question": "页表项中有效位的作用是什么？",
                  "options": [
                    {"label": "判断页面是否在物理内存中", "value": "A"},
                    {"label": "记录页面最近访问时间", "value": "B"}
                  ],
                  "difficulty": "medium",
                  "knowledge_point": "n_1"
                },
                {
                  "id": 502,
                  "type": "multiple",
                  "question": "哪些属于进程状态？",
                  "options": [
                    {"label": "A", "value": "就绪"},
                    {"label": "B", "text": "运行"},
                    "C. 阻塞"
                  ],
                  "difficulty": "hard",
                  "knowledge_point": "进程管理"
                }
              ]
            }
        """.trimIndent()

        val detail = gson.fromJson(detailJson, PlazaDetailResponseDto::class.java)
        assertEquals("lib_my_copy_1", detail.resolvedAlreadyForkedLibraryId())
        assertEquals(1, detail.graph?.nodesOrEmpty()?.size)
        assertEquals(listOf("核心", "高频"), detail.graph?.nodesOrEmpty()?.first()?.tagsOrEmpty())
        val edge = detail.graph?.edgesOrEmpty()?.single()
        assertEquals("n_1", edge?.fromNode)
        assertEquals("n_2", edge?.toNode)
        assertEquals("depends_on", edge?.relation)
        assertEquals("依赖", edge?.label)
        assertEquals(1, detail.kbTreeOrEmpty().size)
        assertEquals(1, detail.kbTreeOrEmpty().first().childrenOrEmpty().size)
        assertEquals("pdf", detail.kbTreeOrEmpty().first().childrenOrEmpty().first().fileTypeOrEmpty())

        assertEquals(2, detail.sampleQuizzesOrEmpty().size)
        val quiz1 = detail.sampleQuizzesOrEmpty()[0]
        assertEquals(501L, quiz1.id)
        assertEquals("single", quiz1.type)
        assertEquals("medium", quiz1.difficulty)
        assertEquals("页表项中有效位的作用是什么？", quiz1.question)
        assertEquals("n_1", quiz1.knowledgePoint)
        assertEquals(
            listOf("A. 判断页面是否在物理内存中", "B. 记录页面最近访问时间"),
            quiz1.optionLabelsOrEmpty(),
        )

        val quiz2 = detail.sampleQuizzesOrEmpty()[1]
        assertEquals(502L, quiz2.id)
        assertEquals("multiple", quiz2.type)
        assertEquals(
            listOf("A. 就绪", "B. 运行", "C. 阻塞"),
            quiz2.optionLabelsOrEmpty(),
        )
    }

    @Test
    fun `单字符选项正文在规范与历史倒置两种结构下均保持键在前值在后`() {
        val json = """
            {
              "sample_quizzes": [
                {
                  "id": 601,
                  "type": "single",
                  "question": "重要极限 lim(x->0) sin(x)/x 等于？",
                  "options": [
                    {"value": "A", "label": "0"},
                    {"value": "B", "label": "1"},
                    {"value": "C", "label": "e"},
                    {"value": "D", "label": "不存在"}
                  ]
                },
                {
                  "id": 602,
                  "type": "single",
                  "question": "历史倒置单字符选项兼容",
                  "options": [
                    {"label": "A", "value": "0"},
                    {"label": "C", "value": "e"}
                  ]
                }
              ]
            }
        """.trimIndent()
        val detail = gson.fromJson(json, PlazaDetailResponseDto::class.java)
        assertEquals(
            listOf("A. 0", "B. 1", "C. e", "D. 不存在"),
            detail.sampleQuizzesOrEmpty()[0].optionLabelsOrEmpty(),
        )
        assertEquals(
            listOf("A. 0", "C. e"),
            detail.sampleQuizzesOrEmpty()[1].optionLabelsOrEmpty(),
        )
    }

    @Test
    fun `反序列化 Fork 响应并验证缺失列表字段不触发空指针`() {
        val forkJson = """
            {
              "library": {
                "id": "lib_fork_99",
                "name": "操作系统冲刺",
                "subject": "计算机",
                "my_role": "owner",
                "forked_from": "lib_pub_1",
                "forked_from_name": "操作系统冲刺",
                "forked_from_owner": "teacher_li",
                "node_count": 28,
                "doc_count": 6,
                "question_count": 15
              },
              "stats": {
                "nodes_copied": 28,
                "edges_copied": 40,
                "docs_copied": 6,
                "questions_copied": 15,
                "graph_chunks_copied": 60,
                "doc_chunks_copied": 120
              }
            }
        """.trimIndent()

        val forkResp = gson.fromJson(forkJson, ForkLibraryResponseDto::class.java)
        assertEquals("lib_fork_99", forkResp.library?.id)
        assertEquals("lib_pub_1", forkResp.library?.forkedFrom)
        assertEquals(28, forkResp.stats?.nodesCopied)
        assertEquals(15, forkResp.stats?.questionsCopied)

        // 省略所有列表字段时 *OrEmpty() 不应抛出 NPE
        val emptyList = gson.fromJson("{}", LibraryListResponseDto::class.java)
        assertTrue(emptyList.itemsOrEmpty().isEmpty())

        val emptyPlaza = gson.fromJson("{}", PlazaListResponseDto::class.java)
        assertTrue(emptyPlaza.itemsOrEmpty().isEmpty())

        val emptySubjects = gson.fromJson("{}", PlazaSubjectsResponseDto::class.java)
        assertTrue(emptySubjects.subjectsOrEmpty().isEmpty())

        val emptyDetail = gson.fromJson("""{"graph":{"nodes":[{"id":"n1"}]},"kb_tree":[{"id":9,"name":"目录","type":"folder"}]}""", PlazaDetailResponseDto::class.java)
        assertEquals("", emptyDetail.kbTreeOrEmpty().single().fileTypeOrEmpty())
        assertEquals("", emptyDetail.kbTreeOrEmpty().single().statusOrEmpty())
        assertTrue(emptyDetail.sampleQuizzesOrEmpty().isEmpty())
        assertTrue(emptyDetail.graph?.edgesOrEmpty().orEmpty().isEmpty())
        assertTrue(emptyDetail.graph?.nodesOrEmpty()?.first()?.tagsOrEmpty().orEmpty().isEmpty())
    }

    @Test
    fun `ApiClient 仅对知识库作用域路径自动注入 X-Library-Id，广场与认证不注入`() = runBlocking {
        val capturedHeaders = linkedMapOf<String, String?>()

        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                capturedHeaders["${req.method} ${req.url.encodedPath}"] = req.header("X-Library-Id")
                Response.Builder()
                    .request(req)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .body("""{"status":"ok"}""".toResponseBody("application/json".toMediaType()))
                    .build()
            }
            .build()

        val client = ApiClient(
            baseUrl = "http://127.0.0.1:8000",
            sessionStore = InMemorySessionStore(Session("jwt-tok", "alice")),
            client = okClient,
            activeLibraryIdProvider = { "lib_active_42" },
        )

        client.get("/api/v1/kb/tree", StatusResponse::class.java)
        client.post("/api/v1/kb/context", mapOf("node_id" to 1L), StatusResponse::class.java)
        client.get("/api/v1/knowledge/graph", StatusResponse::class.java)
        client.get("/api/v1/quiz/questions", StatusResponse::class.java)
        client.post("/api/v1/rag/search", mapOf("q" to "test"), StatusResponse::class.java)
        client.get("/api/v1/plaza?page=1", StatusResponse::class.java)
        client.get("/api/v1/plaza/lib_pub_1", StatusResponse::class.java)
        client.get("/api/v1/libraries?page=1&page_size=50", StatusResponse::class.java)
        client.post("/api/v1/auth/login", mapOf("u" to "a"), StatusResponse::class.java, authenticated = false)

        assertEquals("lib_active_42", capturedHeaders["GET /api/v1/kb/tree"])
        assertEquals("lib_active_42", capturedHeaders["POST /api/v1/kb/context"])
        assertEquals("lib_active_42", capturedHeaders["GET /api/v1/knowledge/graph"])
        assertEquals("lib_active_42", capturedHeaders["GET /api/v1/quiz/questions"])
        assertEquals("lib_active_42", capturedHeaders["POST /api/v1/rag/search"])

        assertNull(capturedHeaders["GET /api/v1/plaza"])
        assertNull(capturedHeaders["GET /api/v1/plaza/lib_pub_1"])
        assertNull(capturedHeaders["GET /api/v1/libraries"])
        assertNull(capturedHeaders["POST /api/v1/auth/login"])
    }

    @Test
    fun `LibraryApi 正确编码查询参数并为 Fork 携带 Idempotency-Key 与空对象体`() = runBlocking {
        val urls = mutableListOf<String>()
        var forkIdemHeader: String? = null
        var forkBodyText = ""

        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                urls += "${req.method} ${req.url.encodedPath}${req.url.encodedQuery?.let { "?$it" }.orEmpty()}"
                if (req.url.encodedPath.endsWith("/fork")) {
                    forkIdemHeader = req.header("Idempotency-Key")
                    val buf = Buffer()
                    req.body?.writeTo(buf)
                    forkBodyText = buf.readUtf8()
                }
                val respJson = when {
                    req.url.encodedPath == "/api/v1/plaza/subjects" -> """{"subjects":[{"subject":"数学","count":5}]}"""
                    req.url.encodedPath.endsWith("/fork") -> """{"library":{"id":"lib_new","name":"副本","my_role":"owner"},"stats":{"nodes_copied":3}}"""
                    else -> """{"items":[],"pagination":{"page":1,"page_size":20,"total_items":0,"total_pages":1}}"""
                }
                Response.Builder()
                    .request(req)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .body(respJson.toResponseBody("application/json".toMediaType()))
                    .build()
            }
            .build()

        val api = LibraryApi(
            ApiClient(
                baseUrl = "http://127.0.0.1:8000",
                sessionStore = InMemorySessionStore(Session("tok", "alice")),
                client = okClient,
            ),
        )

        api.listLibraries()
        api.listPlaza(q = "微积分", subject = "数学", sort = "recent", page = 2, pageSize = 15)
        val subjectsRes = api.listPlazaSubjects() as ApiResult.Success
        api.getPlazaDetail("lib_pub_1")
        val forkRes = api.forkLibrary("lib_pub_1", idempotencyKey = "uuid-key-777") as ApiResult.Success

        assertEquals(1, subjectsRes.value.subjectsOrEmpty().size)
        assertEquals("lib_new", forkRes.value.library?.id)
        assertEquals("uuid-key-777", forkIdemHeader)
        assertEquals("{}", forkBodyText)
        assertTrue(urls[0] == "GET /api/v1/libraries?page=1&page_size=50")
        assertTrue(urls[1].startsWith("GET /api/v1/plaza?"))
        assertTrue(urls[1].contains("sort=recent"))
        assertTrue(urls[1].contains("page=2"))
        assertTrue(urls[1].contains("page_size=15"))
        assertEquals("GET /api/v1/plaza/subjects", urls[2])
        assertEquals("GET /api/v1/plaza/lib_pub_1", urls[3])
        assertEquals("POST /api/v1/libraries/lib_pub_1/fork", urls[4])
    }

    @Test
    fun `ChatApi 与 ChatRepository 同步透传 X-Library-Id 头与 library_id 请求体`() = runBlocking {
        var headerLibId: String? = null
        var bodyText = ""

        val okClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val req = chain.request()
                headerLibId = req.header("X-Library-Id")
                val buf = Buffer()
                req.body?.writeTo(buf)
                bodyText = buf.readUtf8()
                Response.Builder()
                    .request(req)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .body("data: [DONE]\n\n".toResponseBody("text/event-stream".toMediaType()))
                    .build()
            }
            .build()

        val chatApi = ChatApi(
            baseUrl = "http://127.0.0.1:8000",
            sessionStore = InMemorySessionStore(Session("tok", "alice")),
            client = okClient,
            activeLibraryIdProvider = { "lib_fallback_1" },
        )
        val repo = ChatRepository(chatApi)

        repo.send(
            history = listOf(ChatMessage("u1", ChatMessage.Role.User, "解释特征值")),
            convId = "conv-1",
            libraryId = "lib_explicit_9",
        ).toList()

        assertEquals("lib_explicit_9", headerLibId)
        val parsed = gson.fromJson(bodyText, ChatRequest::class.java)
        assertEquals("lib_explicit_9", parsed.libraryId)

        // 不显式传 libraryId 时回落 activeLibraryIdProvider
        repo.send(
            history = listOf(ChatMessage("u2", ChatMessage.Role.User, "继续")),
            convId = "conv-1",
        ).toList()

        assertEquals("lib_fallback_1", headerLibId)
        val parsedFallback = gson.fromJson(bodyText, ChatRequest::class.java)
        assertEquals("lib_fallback_1", parsedFallback.libraryId)
    }
}
