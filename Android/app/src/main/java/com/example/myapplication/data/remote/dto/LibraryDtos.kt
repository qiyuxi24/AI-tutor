package com.example.myapplication.data.remote.dto

import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.annotations.SerializedName

/**
 * 知识库与广场发现相关 DTO。
 *
 * 协议真值：
 *  - 我的知识库列表 / Fork → `backend/app/api/v1/libraries.py` & `backend/app/core/library_store.py` & `library_fork.py`
 *  - 知识库广场列表 / 学科 / 脱敏只读预览 → `backend/app/api/v1/plaza.py`
 *
 * ⚠️ Gson 反序列化约定：所有列表字段与可选引用字段必须声明为可空并提供 `*OrEmpty()` 辅助函数，
 * 防止 Gson 通过 `Unsafe` 实例化缺少字段的 JSON 时绕过 Kotlin 非空默认值导致 `NullPointerException`。
 */

data class LibrarySummaryDto(
    @SerializedName("id") val id: String = "",
    @SerializedName("name") val name: String = "",
    @SerializedName("subject") val subject: String? = null,
    @SerializedName("description") val description: String? = null,
    @SerializedName("visibility") val visibility: String? = null,
    @SerializedName("is_default") val isDefault: Boolean = false,
    @SerializedName("owner_id") val ownerId: Long = 0L,
    @SerializedName("owner_username") val ownerUsername: String? = null,
    @SerializedName("my_role") val myRole: String? = null,
    @SerializedName("forked_from") val forkedFrom: String? = null,
    @SerializedName("forked_from_name") val forkedFromName: String? = null,
    @SerializedName("forked_from_owner") val forkedFromOwner: String? = null,
    @SerializedName("fork_count") val forkCount: Int = 0,
    @SerializedName("node_count") val nodeCount: Int = 0,
    @SerializedName("doc_count") val docCount: Int = 0,
    @SerializedName("question_count") val questionCount: Int = 0,
    @SerializedName("member_count") val memberCount: Int = 1,
    @SerializedName("published_at") val publishedAt: String? = null,
    @SerializedName("already_forked_library_id") val alreadyForkedLibraryId: String? = null,
) {
    fun subjectOrEmpty(): String = subject.orEmpty()
    fun descriptionOrEmpty(): String = description.orEmpty()
    fun ownerUsernameOrEmpty(): String = ownerUsername.orEmpty()
    fun forkedFromNameOrEmpty(): String = forkedFromName.orEmpty()
    fun forkedFromOwnerOrEmpty(): String = forkedFromOwner.orEmpty()
    val isPublic: Boolean get() = visibility == "public"
    val isForked: Boolean get() = !forkedFrom.isNullOrBlank()
    val isOwned: Boolean get() = myRole == "owner"
}

data class PaginationDto(
    @SerializedName("page") val page: Int = 1,
    @SerializedName("page_size") val pageSize: Int = 20,
    @SerializedName("total_items") val totalItems: Int = 0,
    @SerializedName("total_pages") val totalPages: Int = 1,
)

data class LibraryListResponseDto(
    @SerializedName("items") val items: List<LibrarySummaryDto>? = null,
    @SerializedName("default_library_id") val defaultLibraryId: String? = null,
    @SerializedName("pagination") val pagination: PaginationDto? = null,
) {
    fun itemsOrEmpty(): List<LibrarySummaryDto> = items.orEmpty()
}

data class PlazaListResponseDto(
    @SerializedName("items") val items: List<LibrarySummaryDto>? = null,
    @SerializedName("pagination") val pagination: PaginationDto? = null,
) {
    fun itemsOrEmpty(): List<LibrarySummaryDto> = items.orEmpty()
}

data class PlazaSubjectDto(
    @SerializedName("subject") val subject: String = "",
    @SerializedName("count") val count: Int = 0,
)

data class PlazaSubjectsResponseDto(
    @SerializedName("subjects") val subjects: List<PlazaSubjectDto>? = null,
) {
    fun subjectsOrEmpty(): List<PlazaSubjectDto> = subjects.orEmpty()
}

data class PlazaPreviewNodeDto(
    @SerializedName("id") val id: String = "",
    @SerializedName("name") val name: String? = null,
    @SerializedName("subject") val subject: String? = null,
    @SerializedName("summary") val summary: String? = null,
    @SerializedName("tags") val tags: List<String>? = null,
    @SerializedName("mastery") val mastery: Int = 0,
    @SerializedName("has_sections") val hasSections: Boolean = false,
) {
    fun tagsOrEmpty(): List<String> = tags.orEmpty()
}

data class PlazaPreviewEdgeDto(
    @SerializedName("from_node") val fromNode: String = "",
    @SerializedName("to_node") val toNode: String = "",
    @SerializedName("relation") val relation: String? = null,
    @SerializedName("label") val label: String? = null,
)

data class PlazaPreviewGraphDto(
    @SerializedName("nodes") val nodes: List<PlazaPreviewNodeDto>? = null,
    @SerializedName("edges") val edges: List<PlazaPreviewEdgeDto>? = null,
) {
    fun nodesOrEmpty(): List<PlazaPreviewNodeDto> = nodes.orEmpty()
    fun edgesOrEmpty(): List<PlazaPreviewEdgeDto> = edges.orEmpty()
}

data class PlazaPreviewQuizDto(
    @SerializedName("id") val id: Long = 0L,
    @SerializedName("type") val type: String? = null,
    @SerializedName("question") val question: String? = null,
    @SerializedName("options") val options: List<JsonElement>? = null,
    @SerializedName("difficulty") val difficulty: String? = null,
    @SerializedName("knowledge_point") val knowledgePoint: String? = null,
) {
    /**
     * 兼容后端 `QuestionOption` 对象数组（`{"label":"内容","value":"A"}` / `{"label":"A","value":"内容"}` / `text`）
     * 与旧版纯字符串数组，绝不因 JSON 形态差异触发解析异常或空指针。
     */
    fun optionLabelsOrEmpty(): List<String> = options.orEmpty().mapNotNull { el ->
        when {
            el.isJsonPrimitive -> el.asString.trim().takeIf { it.isNotBlank() }
            el.isJsonObject -> formatOptionObject(el.asJsonObject)
            else -> null
        }
    }

    private fun formatOptionObject(obj: JsonObject): String? {
        val label = obj.stringOrNull("label")
        val value = obj.stringOrNull("value")
        val text = obj.stringOrNull("text")

        if (text != null) {
            val prefix = label ?: value
            return if (prefix != null && prefix != text && !hasLeadingOptionKey(text, prefix)) {
                "$prefix. $text"
            } else {
                text
            }
        }
        if (label != null && value != null) {
            if (label == value) return label
            if (hasLeadingOptionKey(label, value)) return label
            if (hasLeadingOptionKey(value, label)) return value
            val valueIsUpperKey = value.length == 1 && value[0] in 'A'..'Z'
            val labelIsUpperKey = label.length == 1 && label[0] in 'A'..'Z'
            val valueIsKey =
                (valueIsUpperKey && !labelIsUpperKey) ||
                    (value.length <= 3 && label.length > value.length && !labelIsUpperKey)
            return if (valueIsKey) {
                "$value. $label"
            } else {
                "$label. $value"
            }
        }
        return label ?: value
    }

    private fun hasLeadingOptionKey(content: String, key: String): Boolean =
        content.startsWith("$key.") ||
            content.startsWith("$key、") ||
            content.startsWith("$key ") ||
            content.startsWith("$key)") ||
            content.startsWith("$key）")

    private fun JsonObject.stringOrNull(key: String): String? =
        get(key)?.takeIf { it.isJsonPrimitive }?.asString?.trim()?.takeIf { it.isNotBlank() }
}

data class PlazaDetailResponseDto(
    @SerializedName("library") val library: LibrarySummaryDto? = null,
    @SerializedName("graph") val graph: PlazaPreviewGraphDto? = null,
    @SerializedName("kb_tree") val kbTree: List<KbTreeNodeDto>? = null,
    @SerializedName("sample_quizzes") val sampleQuizzes: List<PlazaPreviewQuizDto>? = null,
    @SerializedName("already_forked_library_id") val alreadyForkedLibraryId: String? = null,
) {
    fun kbTreeOrEmpty(): List<KbTreeNodeDto> = kbTree.orEmpty()
    fun sampleQuizzesOrEmpty(): List<PlazaPreviewQuizDto> = sampleQuizzes.orEmpty()

    /**
     * 兼容后端将 `already_forked_library_id` 放在 `library` 内或响应根部两种位置。
     */
    fun resolvedAlreadyForkedLibraryId(): String? =
        alreadyForkedLibraryId?.takeIf { it.isNotBlank() }
            ?: library?.alreadyForkedLibraryId?.takeIf { it.isNotBlank() }
}

data class ForkLibraryRequestDto(
    @SerializedName("name") val name: String? = null,
    @SerializedName("description") val description: String? = null,
)

data class ForkStatsDto(
    @SerializedName("nodes_copied") val nodesCopied: Int = 0,
    @SerializedName("edges_copied") val edgesCopied: Int = 0,
    @SerializedName("docs_copied") val docsCopied: Int = 0,
    @SerializedName("questions_copied") val questionsCopied: Int = 0,
    @SerializedName("graph_chunks_copied") val graphChunksCopied: Int = 0,
    @SerializedName("doc_chunks_copied") val docChunksCopied: Int = 0,
)

data class ForkLibraryResponseDto(
    @SerializedName("library") val library: LibrarySummaryDto? = null,
    @SerializedName("stats") val stats: ForkStatsDto? = null,
)
