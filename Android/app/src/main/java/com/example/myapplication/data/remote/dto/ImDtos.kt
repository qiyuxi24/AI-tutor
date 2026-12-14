package com.example.myapplication.data.remote.dto

import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.annotations.SerializedName

/**
 * 即时通讯（IM）全量空安全 DTO。
 *
 * 契约真值：
 * - `backend/app/api/v1/im.py`
 * - `backend/app/core/im/{friends,conversations,messages,attachments}.py`
 * - `backend/app/core/event_bus.py`
 *
 * ⚠️ Gson 反序列化约定：所有列表字段与可选对象字段均声明为可空并提供 `*OrEmpty()` 辅助函数，
 * 避免 Gson `Unsafe` 实例化缺失字段的 JSON 时绕过 Kotlin 默认值引发 `NullPointerException`。
 */

// ── 隐私设置 & 用户搜索 ──────────────────────────────────────────

data class ImSettingsDto(
    @SerializedName("user_id") val userId: Long = 0L,
    @SerializedName("allow_stranger_dm") val allowStrangerDmRaw: Boolean? = null,
    @SerializedName("allow_stranger_group_invite") val allowStrangerGroupInviteRaw: Boolean? = null,
) {
    val allowStrangerDm: Boolean get() = allowStrangerDmRaw ?: true
    val allowStrangerGroupInvite: Boolean get() = allowStrangerGroupInviteRaw ?: true
}

data class UpdateImSettingsRequestDto(
    @SerializedName("allow_stranger_dm") val allowStrangerDm: Boolean? = null,
    @SerializedName("allow_stranger_group_invite") val allowStrangerGroupInvite: Boolean? = null,
)

data class ImUserSearchItemDto(
    @SerializedName("user_id") val userId: Long = 0L,
    @SerializedName("username") val username: String? = null,
    @SerializedName("is_friend") val isFriend: Boolean = false,
    @SerializedName("pending_request_direction") val pendingRequestDirection: String? = null,
    @SerializedName("pending_request_id") val pendingRequestId: String? = null,
    @SerializedName("allow_stranger_dm") val allowStrangerDmRaw: Boolean? = null,
    @SerializedName("allow_stranger_group_invite") val allowStrangerGroupInviteRaw: Boolean? = null,
) {
    val usernameOrFallback: String get() = username?.takeIf { it.isNotBlank() } ?: "用户#$userId"
    val allowStrangerDm: Boolean get() = allowStrangerDmRaw ?: true
    val allowStrangerGroupInvite: Boolean get() = allowStrangerGroupInviteRaw ?: true
}

data class ImUserSearchResponseDto(
    @SerializedName("items") val items: List<ImUserSearchItemDto>? = null,
) {
    fun itemsOrEmpty(): List<ImUserSearchItemDto> = items.orEmpty()
}

// ── 好友与好友申请 ───────────────────────────────────────────────

data class ImFriendDto(
    @SerializedName("user_id") val userId: Long = 0L,
    @SerializedName("username") val username: String? = null,
    @SerializedName("created_at") val createdAt: String? = null,
    @SerializedName("dm_conversation_id") val dmConversationId: String? = null,
) {
    val usernameOrFallback: String get() = username?.takeIf { it.isNotBlank() } ?: "用户#$userId"
}

data class ImFriendListResponseDto(
    @SerializedName("items") val items: List<ImFriendDto>? = null,
) {
    fun itemsOrEmpty(): List<ImFriendDto> = items.orEmpty()
}

data class ImFriendRequestDto(
    @SerializedName("id") val id: String = "",
    @SerializedName("from_user_id") val fromUserId: Long = 0L,
    @SerializedName("from_username") val fromUsername: String? = null,
    @SerializedName("to_user_id") val toUserId: Long = 0L,
    @SerializedName("to_username") val toUsername: String? = null,
    @SerializedName("note") val note: String? = null,
    @SerializedName("status") val status: String? = null,
    @SerializedName("created_at") val createdAt: String? = null,
    @SerializedName("handled_at") val handledAt: String? = null,
) {
    val fromUsernameOrFallback: String get() = fromUsername?.takeIf { it.isNotBlank() } ?: "用户#$fromUserId"
    val toUsernameOrFallback: String get() = toUsername?.takeIf { it.isNotBlank() } ?: "用户#$toUserId"
    fun noteOrEmpty(): String = note.orEmpty()
}

data class ImFriendRequestListResponseDto(
    @SerializedName("incoming") val incoming: List<ImFriendRequestDto>? = null,
    @SerializedName("outgoing") val outgoing: List<ImFriendRequestDto>? = null,
    @SerializedName("pending_incoming_count") val pendingIncomingCount: Int = 0,
) {
    fun incomingOrEmpty(): List<ImFriendRequestDto> = incoming.orEmpty()
    fun outgoingOrEmpty(): List<ImFriendRequestDto> = outgoing.orEmpty()
}

data class CreateFriendRequestDto(
    @SerializedName("target_user_id") val targetUserId: Long? = null,
    @SerializedName("target_username") val targetUsername: String? = null,
    @SerializedName("note") val note: String = "",
)

data class CreateFriendRequestResponseDto(
    @SerializedName("auto_accepted") val autoAccepted: Boolean = false,
    @SerializedName("request") val request: ImFriendRequestDto? = null,
    @SerializedName("friend") val friend: ImFriendDto? = null,
)

data class AcceptFriendRequestResponseDto(
    @SerializedName("request") val request: ImFriendRequestDto? = null,
    @SerializedName("friend") val friend: ImFriendDto? = null,
)

data class RejectFriendRequestResponseDto(
    @SerializedName("request") val request: ImFriendRequestDto? = null,
)

data class DeleteFriendResponseDto(
    @SerializedName("deleted") val deleted: Boolean = false,
    @SerializedName("friend_user_id") val friendUserId: Long = 0L,
)

// ── 会话与成员 ───────────────────────────────────────────────────

data class ImConversationDto(
    @SerializedName("id") val id: String = "",
    @SerializedName("type") val type: String = "dm",
    @SerializedName("name") val name: String? = null,
    @SerializedName("display_name") val displayName: String? = null,
    @SerializedName("owner_id") val ownerId: Long? = null,
    @SerializedName("library_id") val libraryId: String? = null,
    @SerializedName("archived") val archived: Boolean = false,
    @SerializedName("peer_user_id") val peerUserId: Long? = null,
    @SerializedName("peer_username") val peerUsername: String? = null,
    @SerializedName("my_role") val myRole: String? = null,
    @SerializedName("member_count") val memberCount: Int = 0,
    @SerializedName("last_seq") val lastSeq: Long = 0L,
    @SerializedName("last_read_seq") val lastReadSeq: Long = 0L,
    @SerializedName("unread_count") val unreadCount: Int = 0,
    @SerializedName("last_mention_seq") val lastMentionSeq: Long = 0L,
    @SerializedName("has_unread_mention") val hasUnreadMention: Boolean = false,
    @SerializedName("last_message_at") val lastMessageAt: String? = null,
    @SerializedName("last_message_preview") val lastMessagePreview: String? = null,
    @SerializedName("last_sender_id") val lastSenderId: Long? = null,
    @SerializedName("last_sender_name") val lastSenderName: String? = null,
    @SerializedName("created_at") val createdAt: String? = null,
    @SerializedName("updated_at") val updatedAt: String? = null,
) {
    val isDm: Boolean get() = type == "dm"
    val isGroup: Boolean get() = type == "group"
    val isLibraryGroup: Boolean get() = type == "library_group"
    val isOwner: Boolean get() = myRole == "owner"

    fun resolvedTitle(): String =
        displayName?.takeIf { it.isNotBlank() }
            ?: peerUsername?.takeIf { it.isNotBlank() }
            ?: name?.takeIf { it.isNotBlank() }
            ?: when (type) {
                "dm" -> "私聊"
                "library_group" -> "协作知识库群"
                else -> "学习群聊"
            }

    fun previewOrEmpty(): String = lastMessagePreview.orEmpty()
    fun sortTimestamp(): String = lastMessageAt?.takeIf { it.isNotBlank() }
        ?: updatedAt?.takeIf { it.isNotBlank() }
        ?: createdAt.orEmpty()
}

data class ImConversationListResponseDto(
    @SerializedName("current_user_id") val currentUserId: Long = 0L,
    @SerializedName("items") val items: List<ImConversationDto>? = null,
    @SerializedName("total_unread_count") val totalUnreadCount: Int = 0,
    @SerializedName("pending_friend_requests") val pendingFriendRequests: Int = 0,
) {
    fun itemsOrEmpty(): List<ImConversationDto> = items.orEmpty()
}

data class ImMemberDto(
    @SerializedName("user_id") val userId: Long = 0L,
    @SerializedName("username") val username: String? = null,
    @SerializedName("role") val role: String? = null,
    @SerializedName("joined_at") val joinedAt: String? = null,
    @SerializedName("is_friend") val isFriend: Boolean = false,
) {
    val usernameOrFallback: String get() = username?.takeIf { it.isNotBlank() } ?: "用户#$userId"
    val isOwner: Boolean get() = role == "owner"
}

data class ImSingleConversationResponseDto(
    @SerializedName("conversation") val conversation: ImConversationDto? = null,
)

data class ImConversationDetailResponseDto(
    @SerializedName("conversation") val conversation: ImConversationDto? = null,
    @SerializedName("members") val members: List<ImMemberDto>? = null,
) {
    fun membersOrEmpty(): List<ImMemberDto> = members.orEmpty()
}

data class OpenDmRequestDto(
    @SerializedName("target_user_id") val targetUserId: Long? = null,
    @SerializedName("target_username") val targetUsername: String? = null,
)

data class CreateGroupRequestDto(
    @SerializedName("name") val name: String,
    @SerializedName("member_user_ids") val memberUserIds: List<Long> = emptyList(),
    @SerializedName("member_usernames") val memberUsernames: List<String> = emptyList(),
)

data class RenameGroupRequestDto(
    @SerializedName("name") val name: String,
)

data class AddGroupMembersRequestDto(
    @SerializedName("user_ids") val userIds: List<Long> = emptyList(),
    @SerializedName("usernames") val usernames: List<String> = emptyList(),
)

data class AddGroupMembersResponseDto(
    @SerializedName("conversation") val conversation: ImConversationDto? = null,
    @SerializedName("members") val members: List<ImMemberDto>? = null,
    @SerializedName("added_user_ids") val addedUserIds: List<Long>? = null,
) {
    fun membersOrEmpty(): List<ImMemberDto> = members.orEmpty()
    fun addedUserIdsOrEmpty(): List<Long> = addedUserIds.orEmpty()
}

data class RemoveGroupMemberResponseDto(
    @SerializedName("removed_user_id") val removedUserId: Long = 0L,
    @SerializedName("dissolved") val dissolved: Boolean = false,
    @SerializedName("new_owner_id") val newOwnerId: Long? = null,
)

data class DissolveGroupResponseDto(
    @SerializedName("deleted") val deleted: Boolean = false,
    @SerializedName("conversation_id") val conversationId: String? = null,
)

// ── 消息、引用、附件与卡片 Payload ──────────────────────────────

data class ImReplyPreviewDto(
    @SerializedName("id") val id: String = "",
    @SerializedName("seq") val seq: Long = 0L,
    @SerializedName("sender_id") val senderId: Long = 0L,
    @SerializedName("sender_name") val senderName: String? = null,
    @SerializedName("msg_type") val msgType: String? = null,
    @SerializedName("preview") val preview: String? = null,
    @SerializedName("is_recalled") val isRecalled: Boolean = false,
) {
    val senderNameOrFallback: String get() = senderName?.takeIf { it.isNotBlank() } ?: "用户#$senderId"
    val previewOrFallback: String get() = if (isRecalled) "该消息已撤回" else preview.orEmpty()
}

data class ImImagePayload(
    val attachmentId: String,
    val filename: String,
    val mimeType: String,
    val sizeBytes: Long,
    val width: Int,
    val height: Int,
)

data class ImFilePayload(
    val attachmentId: String,
    val filename: String,
    val mimeType: String,
    val sizeBytes: Long,
)

data class ImLibraryCardPayload(
    val libraryId: String,
    val name: String,
    val subject: String,
    val description: String,
    val visibility: String,
    val ownerUsername: String,
    val nodeCount: Int,
    val docCount: Int,
    val questionCount: Int,
    val forkCount: Int,
    val subjects: List<String>? = null,
) {
    val isPublic: Boolean get() = visibility == "public"
    fun resolvedSubjects(): List<String> = LibrarySubjectPolicy.resolveSubjects(subjects, subject)
}

data class ImNodeCardPayload(
    val libraryId: String,
    val libraryName: String,
    val visibility: String,
    val nodeId: String,
    val nodeName: String,
    val subject: String,
    val summary: String,
    val sectionCount: Int,
) {
    val isPublic: Boolean get() = visibility == "public"
}

data class ImMessageDto(
    @SerializedName("id") val id: String = "",
    @SerializedName("conversation_id") val conversationId: String = "",
    @SerializedName("seq") val seq: Long = 0L,
    @SerializedName("sender_id") val senderId: Long = 0L,
    @SerializedName("sender_name") val senderName: String? = null,
    @SerializedName("msg_type") val msgType: String = "text",
    @SerializedName("content") val content: String? = null,
    @SerializedName("payload") val payload: JsonObject? = null,
    @SerializedName("attachment_id") val attachmentId: String? = null,
    @SerializedName("reply_to") val replyTo: ImReplyPreviewDto? = null,
    @SerializedName("mention_user_ids") val mentionUserIds: List<Long>? = null,
    @SerializedName("mention_all") val mentionAll: Boolean = false,
    @SerializedName("is_recalled") val isRecalled: Boolean = false,
    @SerializedName("recalled_at") val recalledAt: String? = null,
    @SerializedName("recalled_by") val recalledBy: Long? = null,
    @SerializedName("recalled_by_name") val recalledByName: String? = null,
    @SerializedName("client_msg_id") val clientMsgId: String? = null,
    @SerializedName("created_at") val createdAt: String? = null,
) {
    val senderNameOrFallback: String get() = senderName?.takeIf { it.isNotBlank() } ?: "用户#$senderId"
    fun contentOrEmpty(): String = content.orEmpty()
    fun mentionUserIdsOrEmpty(): List<Long> = mentionUserIds.orEmpty()

    fun imagePayload(): ImImagePayload? {
        if (msgType != "image" || isRecalled) return null
        val p = payload
        val attId = attachmentId?.takeIf { it.isNotBlank() }
            ?: p.optString("attachment_id").takeIf { it.isNotBlank() }
            ?: return null
        return ImImagePayload(
            attachmentId = attId,
            filename = p.optString("filename").ifBlank { "image.png" },
            mimeType = p.optString("mime_type").ifBlank { "image/png" },
            sizeBytes = p.optLong("size_bytes"),
            width = p.optInt("width"),
            height = p.optInt("height"),
        )
    }

    fun filePayload(): ImFilePayload? {
        if (msgType != "file" || isRecalled) return null
        val p = payload
        val attId = attachmentId?.takeIf { it.isNotBlank() }
            ?: p.optString("attachment_id").takeIf { it.isNotBlank() }
            ?: return null
        return ImFilePayload(
            attachmentId = attId,
            filename = p.optString("filename").ifBlank { "attachment" },
            mimeType = p.optString("mime_type").ifBlank { "application/octet-stream" },
            sizeBytes = p.optLong("size_bytes"),
        )
    }

    fun libraryCardPayload(): ImLibraryCardPayload? {
        if (msgType != "library_card" || isRecalled) return null
        val p = payload ?: return null
        val lid = p.optString("library_id")
        if (lid.isBlank()) return null
        return ImLibraryCardPayload(
            libraryId = lid,
            name = p.optString("name").ifBlank { "未命名知识库" },
            subject = p.optString("subject"),
            description = p.optString("description"),
            visibility = p.optString("visibility").ifBlank { "private" },
            ownerUsername = p.optString("owner_username"),
            nodeCount = p.optInt("node_count"),
            docCount = p.optInt("doc_count"),
            questionCount = p.optInt("question_count"),
            forkCount = p.optInt("fork_count"),
            subjects = p.optStringListOrNull("subjects"),
        )
    }

    fun nodeCardPayload(): ImNodeCardPayload? {
        if (msgType != "node_card" || isRecalled) return null
        val p = payload ?: return null
        val lid = p.optString("library_id")
        val nid = p.optString("node_id")
        if (lid.isBlank() || nid.isBlank()) return null
        return ImNodeCardPayload(
            libraryId = lid,
            libraryName = p.optString("library_name"),
            visibility = p.optString("visibility").ifBlank { "private" },
            nodeId = nid,
            nodeName = p.optString("node_name").ifBlank { nid },
            subject = p.optString("subject"),
            summary = p.optString("summary"),
            sectionCount = p.optInt("section_count"),
        )
    }
}

data class ImMessageListResponseDto(
    @SerializedName("items") val items: List<ImMessageDto>? = null,
    @SerializedName("has_more") val hasMore: Boolean = false,
    @SerializedName("recalled_ids") val recalledIds: List<String>? = null,
) {
    fun itemsOrEmpty(): List<ImMessageDto> = items.orEmpty()
    fun recalledIdsOrEmpty(): List<String> = recalledIds.orEmpty()
}

data class SendMessageRequestDto(
    @SerializedName("msg_type") val msgType: String = "text",
    @SerializedName("content") val content: String? = null,
    @SerializedName("attachment_id") val attachmentId: String? = null,
    @SerializedName("library_id") val libraryId: String? = null,
    @SerializedName("node_id") val nodeId: String? = null,
    @SerializedName("reply_to_id") val replyToId: String? = null,
    @SerializedName("mention_user_ids") val mentionUserIds: List<Long> = emptyList(),
    @SerializedName("mention_all") val mentionAll: Boolean = false,
    @SerializedName("client_msg_id") val clientMsgId: String? = null,
)

data class SendMessageResponseDto(
    @SerializedName("message") val message: ImMessageDto? = null,
)

data class MarkReadRequestDto(
    @SerializedName("last_read_seq") val lastReadSeq: Long? = null,
)

data class MarkReadResponseDto(
    @SerializedName("conversation_id") val conversationId: String = "",
    @SerializedName("last_read_seq") val lastReadSeq: Long = 0L,
    @SerializedName("unread_count") val unreadCount: Int = 0,
    @SerializedName("has_unread_mention") val hasUnreadMention: Boolean = false,
    @SerializedName("total_unread_count") val totalUnreadCount: Int = 0,
)

data class ImAttachmentDto(
    @SerializedName("attachment_id") val attachmentId: String = "",
    @SerializedName("conversation_id") val conversationId: String = "",
    @SerializedName("kind") val kind: String = "",
    @SerializedName("filename") val filename: String = "",
    @SerializedName("mime_type") val mimeType: String = "",
    @SerializedName("size_bytes") val sizeBytes: Long = 0L,
    @SerializedName("width") val width: Int? = null,
    @SerializedName("height") val height: Int? = null,
)

// ── 分享知识点查询（GET /api/v1/knowledge/graph?library_id=<id>）──

data class ImGraphNodeSummaryDto(
    @SerializedName("id") val id: String = "",
    @SerializedName("name") val name: String? = null,
    @SerializedName("subject") val subject: String? = null,
    @SerializedName("summary") val summary: String? = null,
) {
    val displayName: String get() = name?.takeIf { it.isNotBlank() } ?: id
}

data class ImGraphNodesResponseDto(
    @SerializedName("nodes") val nodes: List<ImGraphNodeSummaryDto>? = null,
) {
    fun nodesOrEmpty(): List<ImGraphNodeSummaryDto> = nodes.orEmpty()
}

// ── 隐私拦截错误载荷（E-IM-003 / E-IM-004）──────────────────────

data class ImBlockedUserDto(
    @SerializedName("user_id") val userId: Long = 0L,
    @SerializedName("username") val username: String? = null,
) {
    val usernameOrFallback: String
        get() = username?.takeIf { it.isNotBlank() } ?: "用户#$userId"
}

private data class ImBlockedErrorBody(
    @SerializedName("blocked_users") val blockedUsers: List<ImBlockedUserDto>? = null,
)

object ImErrorHelper {
    const val CODE_STRANGER_DM_BLOCKED = "E-IM-003"
    const val CODE_STRANGER_GROUP_BLOCKED = "E-IM-004"
    const val CODE_RECALL_EXPIRED = "E-IM-008"
    const val CODE_RATE_LIMITED = "E-IM-012"

    private val gson = Gson()

    fun parseBlockedUsers(rawBody: String?): List<ImBlockedUserDto> {
        if (rawBody.isNullOrBlank()) return emptyList()
        return runCatching {
            gson.fromJson(rawBody, ImBlockedErrorBody::class.java)
                ?.blockedUsers
                .orEmpty()
                .filter { it.userId > 0L || !it.username.isNullOrBlank() }
        }.getOrDefault(emptyList())
    }
}

// ── SSE 实时事件载荷（/api/v1/knowledge/events）──────────────────

data class ImConversationPatchDto(
    @SerializedName("last_seq") val lastSeq: Long? = null,
    @SerializedName("last_message_at") val lastMessageAt: String? = null,
    @SerializedName("last_message_preview") val lastMessagePreview: String? = null,
    @SerializedName("last_sender_id") val lastSenderId: Long? = null,
    @SerializedName("last_sender_name") val lastSenderName: String? = null,
)

data class ImRealtimeEventDto(
    @SerializedName("type") val type: String = "",
    @SerializedName("action") val action: String? = null,
    @SerializedName("conversation_id") val conversationId: String? = null,
    @SerializedName("message") val message: ImMessageDto? = null,
    @SerializedName("conversation_patch") val conversationPatch: ImConversationPatchDto? = null,
    @SerializedName("message_id") val messageId: String? = null,
    @SerializedName("seq") val seq: Long? = null,
    @SerializedName("recalled_by") val recalledBy: Long? = null,
    @SerializedName("recalled_by_name") val recalledByName: String? = null,
    @SerializedName("last_message_preview") val lastMessagePreview: String? = null,
    @SerializedName("removed_user_id") val removedUserId: Long? = null,
    @SerializedName("last_read_seq") val lastReadSeq: Long? = null,
    @SerializedName("unread_count") val unreadCount: Int? = null,
    @SerializedName("has_unread_mention") val hasUnreadMention: Boolean? = null,
    @SerializedName("request_id") val requestId: String? = null,
    @SerializedName("user_id") val userId: Long? = null,
    @SerializedName("username") val username: String? = null,
) {
    companion object {
        const val TYPE_MESSAGE_CREATED = "im_message_created"
        const val TYPE_MESSAGE_RECALLED = "im_message_recalled"
        const val TYPE_CONVERSATION_UPDATED = "im_conversation_updated"
        const val TYPE_FRIEND_EVENT = "im_friend_event"

        val IM_TYPES = setOf(
            TYPE_MESSAGE_CREATED,
            TYPE_MESSAGE_RECALLED,
            TYPE_CONVERSATION_UPDATED,
            TYPE_FRIEND_EVENT,
        )
    }
}

private fun JsonObject?.optString(key: String): String =
    runCatching {
        this?.get(key)?.takeIf { it.isJsonPrimitive }?.asString.orEmpty()
    }.getOrDefault("")

private fun JsonObject?.optInt(key: String): Int =
    runCatching {
        this?.get(key)?.takeIf { it.isJsonPrimitive }?.asInt ?: 0
    }.getOrDefault(0)

private fun JsonObject?.optLong(key: String): Long =
    runCatching {
        this?.get(key)?.takeIf { it.isJsonPrimitive }?.asLong ?: 0L
    }.getOrDefault(0L)

private fun JsonObject?.optStringListOrNull(key: String): List<String>? =
    runCatching {
        val el = this?.get(key) ?: return null
        if (!el.isJsonArray) return null
        el.asJsonArray.mapNotNull { item ->
            item?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
        }
    }.getOrNull()
