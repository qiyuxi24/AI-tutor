package com.example.myapplication.data.remote

import com.example.myapplication.data.remote.dto.ForkLibraryRequestDto
import com.example.myapplication.data.remote.dto.ForkLibraryResponseDto
import com.example.myapplication.data.remote.dto.LibraryListResponseDto
import com.example.myapplication.data.remote.dto.PlazaDetailResponseDto
import com.example.myapplication.data.remote.dto.PlazaListResponseDto
import com.example.myapplication.data.remote.dto.PlazaSubjectsResponseDto
import java.net.URLEncoder

/**
 * 知识库与广场发现 REST 接口。
 *
 * 契约真值：`backend/app/api/v1/libraries.py` 与 `backend/app/api/v1/plaza.py`。
 * 所有请求经由 [ApiClient]（单一认证 / 401 / 429 出口）。
 */
open class LibraryApi(private val api: ApiClient) {

    open suspend fun listLibraries(
        page: Int = 1,
        pageSize: Int = 50,
    ): ApiResult<LibraryListResponseDto> =
        api.get(
            path = "/api/v1/libraries?page=$page&page_size=$pageSize",
            type = LibraryListResponseDto::class.java,
        )

    open suspend fun listPlaza(
        q: String = "",
        subject: String = "",
        sort: String = "popular",
        page: Int = 1,
        pageSize: Int = 20,
    ): ApiResult<PlazaListResponseDto> {
        val params = buildList {
            if (q.isNotBlank()) add("q=${encodeQuery(q.trim())}")
            if (subject.isNotBlank()) add("subject=${encodeQuery(subject.trim())}")
            add("sort=${encodeQuery(sort.ifBlank { "popular" })}")
            add("page=$page")
            add("page_size=$pageSize")
        }.joinToString("&")
        return api.get(
            path = "/api/v1/plaza?$params",
            type = PlazaListResponseDto::class.java,
        )
    }

    open suspend fun listPlazaSubjects(): ApiResult<PlazaSubjectsResponseDto> =
        api.get(
            path = "/api/v1/plaza/subjects",
            type = PlazaSubjectsResponseDto::class.java,
        )

    open suspend fun getPlazaDetail(libraryId: String): ApiResult<PlazaDetailResponseDto> =
        api.get(
            path = "/api/v1/plaza/${encodeSegment(libraryId)}",
            type = PlazaDetailResponseDto::class.java,
        )

    open suspend fun forkLibrary(
        libraryId: String,
        idempotencyKey: String,
        request: ForkLibraryRequestDto = ForkLibraryRequestDto(),
    ): ApiResult<ForkLibraryResponseDto> =
        api.post(
            path = "/api/v1/libraries/${encodeSegment(libraryId)}/fork",
            body = request,
            type = ForkLibraryResponseDto::class.java,
            extraHeaders = if (idempotencyKey.isNotBlank()) {
                mapOf("Idempotency-Key" to idempotencyKey)
            } else {
                emptyMap()
            },
        )

    private fun encodeSegment(segment: String): String =
        URLEncoder.encode(segment, "UTF-8").replace("+", "%20")

    private fun encodeQuery(value: String): String =
        URLEncoder.encode(value, "UTF-8")
}
