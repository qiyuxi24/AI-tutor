package com.example.myapplication.data.remote

import com.example.myapplication.data.remote.dto.AcceptFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.AddGroupMembersRequestDto
import com.example.myapplication.data.remote.dto.AddGroupMembersResponseDto
import com.example.myapplication.data.remote.dto.CreateFriendRequestDto
import com.example.myapplication.data.remote.dto.CreateFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.CreateGroupRequestDto
import com.example.myapplication.data.remote.dto.DeleteFriendResponseDto
import com.example.myapplication.data.remote.dto.DissolveGroupResponseDto
import com.example.myapplication.data.remote.dto.ImAttachmentDto
import com.example.myapplication.data.remote.dto.ImConversationDetailResponseDto
import com.example.myapplication.data.remote.dto.ImConversationListResponseDto
import com.example.myapplication.data.remote.dto.ImFriendListResponseDto
import com.example.myapplication.data.remote.dto.ImFriendRequestListResponseDto
import com.example.myapplication.data.remote.dto.ImGraphNodesResponseDto
import com.example.myapplication.data.remote.dto.ImMessageListResponseDto
import com.example.myapplication.data.remote.dto.ImSettingsDto
import com.example.myapplication.data.remote.dto.ImSingleConversationResponseDto
import com.example.myapplication.data.remote.dto.ImUserSearchResponseDto
import com.example.myapplication.data.remote.dto.MarkReadRequestDto
import com.example.myapplication.data.remote.dto.MarkReadResponseDto
import com.example.myapplication.data.remote.dto.OpenDmRequestDto
import com.example.myapplication.data.remote.dto.RejectFriendRequestResponseDto
import com.example.myapplication.data.remote.dto.RemoveGroupMemberResponseDto
import com.example.myapplication.data.remote.dto.RenameGroupRequestDto
import com.example.myapplication.data.remote.dto.SendMessageRequestDto
import com.example.myapplication.data.remote.dto.SendMessageResponseDto
import com.example.myapplication.data.remote.dto.UpdateImSettingsRequestDto
import java.io.InputStream
import java.io.OutputStream
import java.net.URLEncoder

/**
 * 即时通讯 REST 与流式附件接口（全量对齐 `backend/app/api/v1/im.py`）。
 *
 * 所有请求统一经由 [ApiClient]（单一认证 / 401 / 错误解析出口）；
 * `/api/v1/im` 路由绝不附带 `X-Library-Id` 请求头。
 */
open class ImApi(private val api: ApiClient) {

    // ── 1-3. 用户搜索与陌生人隐私设置 ─────────────────────────────

    open suspend fun searchUsers(
        query: String,
        limit: Int = 20,
    ): ApiResult<ImUserSearchResponseDto> = api.get(
        path = "/api/v1/im/users/search?q=${encodeQuery(query.trim())}&limit=$limit",
        type = ImUserSearchResponseDto::class.java,
    )

    open suspend fun getSettings(): ApiResult<ImSettingsDto> = api.get(
        path = "/api/v1/im/settings",
        type = ImSettingsDto::class.java,
    )

    open suspend fun updateSettings(
        allowStrangerDm: Boolean? = null,
        allowStrangerGroupInvite: Boolean? = null,
    ): ApiResult<ImSettingsDto> = api.patch(
        path = "/api/v1/im/settings",
        body = UpdateImSettingsRequestDto(
            allowStrangerDm = allowStrangerDm,
            allowStrangerGroupInvite = allowStrangerGroupInvite,
        ),
        type = ImSettingsDto::class.java,
    )

    // ── 4-9. 好友体系 ────────────────────────────────────────────

    open suspend fun listFriends(): ApiResult<ImFriendListResponseDto> = api.get(
        path = "/api/v1/im/friends",
        type = ImFriendListResponseDto::class.java,
    )

    open suspend fun listFriendRequests(): ApiResult<ImFriendRequestListResponseDto> = api.get(
        path = "/api/v1/im/friend-requests",
        type = ImFriendRequestListResponseDto::class.java,
    )

    open suspend fun sendFriendRequest(
        targetUserId: Long? = null,
        targetUsername: String? = null,
        note: String = "",
    ): ApiResult<CreateFriendRequestResponseDto> {
        val (normalizedId, normalizedUsername) = normalizeTargetUser(targetUserId, targetUsername)
        return api.post(
            path = "/api/v1/im/friend-requests",
            body = CreateFriendRequestDto(
                targetUserId = normalizedId,
                targetUsername = normalizedUsername,
                note = note,
            ),
            type = CreateFriendRequestResponseDto::class.java,
        )
    }

    open suspend fun acceptFriendRequest(requestId: String): ApiResult<AcceptFriendRequestResponseDto> =
        api.post(
            path = "/api/v1/im/friend-requests/${encodeSegment(requestId)}/accept",
            body = emptyMap<String, Any>(),
            type = AcceptFriendRequestResponseDto::class.java,
        )

    open suspend fun rejectFriendRequest(requestId: String): ApiResult<RejectFriendRequestResponseDto> =
        api.post(
            path = "/api/v1/im/friend-requests/${encodeSegment(requestId)}/reject",
            body = emptyMap<String, Any>(),
            type = RejectFriendRequestResponseDto::class.java,
        )

    open suspend fun deleteFriend(friendUserId: Long): ApiResult<DeleteFriendResponseDto> =
        api.delete(
            path = "/api/v1/im/friends/$friendUserId",
            type = DeleteFriendResponseDto::class.java,
        )

    // ── 10-18. 会话管理 ──────────────────────────────────────────

    open suspend fun listConversations(
        type: String = "all",
    ): ApiResult<ImConversationListResponseDto> = api.get(
        path = "/api/v1/im/conversations?type=${encodeQuery(type.ifBlank { "all" })}",
        type = ImConversationListResponseDto::class.java,
    )

    open suspend fun openDm(
        targetUserId: Long? = null,
        targetUsername: String? = null,
    ): ApiResult<ImSingleConversationResponseDto> {
        val (normalizedId, normalizedUsername) = normalizeTargetUser(targetUserId, targetUsername)
        return api.post(
            path = "/api/v1/im/conversations/dm",
            body = OpenDmRequestDto(
                targetUserId = normalizedId,
                targetUsername = normalizedUsername,
            ),
            type = ImSingleConversationResponseDto::class.java,
        )
    }

    open suspend fun createGroup(
        name: String,
        memberUserIds: List<Long> = emptyList(),
        memberUsernames: List<String> = emptyList(),
    ): ApiResult<ImConversationDetailResponseDto> = api.post(
        path = "/api/v1/im/conversations/group",
        body = CreateGroupRequestDto(
            name = name,
            memberUserIds = memberUserIds,
            memberUsernames = memberUsernames,
        ),
        type = ImConversationDetailResponseDto::class.java,
    )

    open suspend fun openLibraryGroup(libraryId: String): ApiResult<ImConversationDetailResponseDto> =
        api.post(
            path = "/api/v1/im/conversations/library/${encodeSegment(libraryId)}",
            body = emptyMap<String, Any>(),
            type = ImConversationDetailResponseDto::class.java,
        )

    open suspend fun getConversationDetail(convId: String): ApiResult<ImConversationDetailResponseDto> =
        api.get(
            path = "/api/v1/im/conversations/${encodeSegment(convId)}",
            type = ImConversationDetailResponseDto::class.java,
        )

    open suspend fun renameGroup(
        convId: String,
        name: String,
    ): ApiResult<ImSingleConversationResponseDto> = api.patch(
        path = "/api/v1/im/conversations/${encodeSegment(convId)}",
        body = RenameGroupRequestDto(name = name),
        type = ImSingleConversationResponseDto::class.java,
    )

    open suspend fun addGroupMembers(
        convId: String,
        userIds: List<Long> = emptyList(),
        usernames: List<String> = emptyList(),
    ): ApiResult<AddGroupMembersResponseDto> = api.post(
        path = "/api/v1/im/conversations/${encodeSegment(convId)}/members",
        body = AddGroupMembersRequestDto(userIds = userIds, usernames = usernames),
        type = AddGroupMembersResponseDto::class.java,
    )

    open suspend fun removeGroupMember(
        convId: String,
        memberUserId: Long,
    ): ApiResult<RemoveGroupMemberResponseDto> = api.delete(
        path = "/api/v1/im/conversations/${encodeSegment(convId)}/members/$memberUserId",
        type = RemoveGroupMemberResponseDto::class.java,
    )

    open suspend fun dissolveGroup(convId: String): ApiResult<DissolveGroupResponseDto> =
        api.delete(
            path = "/api/v1/im/conversations/${encodeSegment(convId)}",
            type = DissolveGroupResponseDto::class.java,
        )

    // ── 19-22. 消息、已读与撤回 ──────────────────────────────────

    open suspend fun listMessages(
        convId: String,
        beforeSeq: Long? = null,
        afterSeq: Long? = null,
        limit: Int = 30,
    ): ApiResult<ImMessageListResponseDto> {
        val params = buildList {
            if (beforeSeq != null) add("before_seq=$beforeSeq")
            if (afterSeq != null) add("after_seq=$afterSeq")
            add("limit=$limit")
        }.joinToString("&")
        return api.get(
            path = "/api/v1/im/conversations/${encodeSegment(convId)}/messages?$params",
            type = ImMessageListResponseDto::class.java,
        )
    }

    open suspend fun sendMessage(
        convId: String,
        request: SendMessageRequestDto,
    ): ApiResult<SendMessageResponseDto> = api.post(
        path = "/api/v1/im/conversations/${encodeSegment(convId)}/messages",
        body = request,
        type = SendMessageResponseDto::class.java,
    )

    open suspend fun markRead(
        convId: String,
        lastReadSeq: Long? = null,
    ): ApiResult<MarkReadResponseDto> = api.post(
        path = "/api/v1/im/conversations/${encodeSegment(convId)}/read",
        body = MarkReadRequestDto(lastReadSeq = lastReadSeq),
        type = MarkReadResponseDto::class.java,
    )

    open suspend fun recallMessage(msgId: String): ApiResult<SendMessageResponseDto> = api.post(
        path = "/api/v1/im/messages/${encodeSegment(msgId)}/recall",
        body = emptyMap<String, Any>(),
        type = SendMessageResponseDto::class.java,
    )

    // ── 23-24. 流式附件上传与鉴权下载 ────────────────────────────

    open suspend fun uploadAttachment(
        convId: String,
        filename: String,
        mimeType: String,
        sizeBytes: Long,
        kind: String = "auto",
        inputStreamProvider: () -> InputStream,
    ): ApiResult<ImAttachmentDto> = api.postMultipartStream(
        path = "/api/v1/im/attachments",
        formFields = mapOf(
            "conversation_id" to convId,
            "kind" to kind,
        ),
        fileFieldName = "file",
        filename = filename,
        mimeType = mimeType,
        sizeBytes = sizeBytes,
        inputStreamProvider = inputStreamProvider,
        type = ImAttachmentDto::class.java,
    )

    open suspend fun fetchImageBytes(attachmentId: String): ApiResult<ByteArray> = api.getBytes(
        path = "/api/v1/im/attachments/${encodeSegment(attachmentId)}",
        maxBytes = MAX_IMAGE_BYTES,
    )

    open suspend fun downloadFileToOutput(
        attachmentId: String,
        outputStream: OutputStream,
    ): ApiResult<Long> = api.downloadToStream(
        path = "/api/v1/im/attachments/${encodeSegment(attachmentId)}?download=1",
        outputStream = outputStream,
        maxBytes = MAX_FILE_BYTES,
    )

    // ── 分享知识点卡片前拉取指定知识库节点列表 ────────────────────

    open suspend fun fetchLibraryNodes(libraryId: String): ApiResult<ImGraphNodesResponseDto> =
        api.get(
            path = "/api/v1/knowledge/graph?library_id=${encodeQuery(libraryId)}",
            type = ImGraphNodesResponseDto::class.java,
        )

    private fun normalizeTargetUser(
        targetUserId: Long?,
        targetUsername: String?,
    ): Pair<Long?, String?> {
        val validId = targetUserId?.takeIf { it > 0L }
        return if (validId != null) {
            validId to null
        } else {
            null to targetUsername?.trim()?.takeIf { it.isNotEmpty() }
        }
    }

    private fun encodeSegment(segment: String): String =
        URLEncoder.encode(segment, "UTF-8").replace("+", "%20")

    private fun encodeQuery(value: String): String =
        URLEncoder.encode(value, "UTF-8")

    companion object {
        const val MAX_IMAGE_BYTES = 10L * 1024 * 1024
        const val MAX_FILE_BYTES = 20L * 1024 * 1024
    }
}
