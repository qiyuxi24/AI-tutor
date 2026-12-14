package com.example.myapplication.ui.feature.im

import com.example.myapplication.data.remote.dto.ImBlockedUserDto
import com.example.myapplication.data.remote.dto.ImConversationDto
import com.example.myapplication.data.remote.dto.ImFriendDto
import com.example.myapplication.data.remote.dto.ImFriendRequestDto
import com.example.myapplication.data.remote.dto.ImGraphNodeSummaryDto
import com.example.myapplication.data.remote.dto.ImMemberDto
import com.example.myapplication.data.remote.dto.ImMessageDto
import com.example.myapplication.data.remote.dto.ImSettingsDto
import com.example.myapplication.data.remote.dto.ImUserSearchItemDto

/** 顶部主切换：消息列表 / 通讯录。 */
enum class ImMainTab(val label: String) {
    Conversations("消息"),
    Contacts("通讯录"),
}

/** 会话列表筛选胶囊。 */
enum class ImConversationFilter(val label: String, val typeValue: String?) {
    All("全部", null),
    Dm("私聊", "dm"),
    Group("自建群", "group"),
    LibraryGroup("协作群", "library_group"),
}

/**
 * 陌生人隐私拦截（`E-IM-003` / `E-IM-004`）提示模型，用于展示被拦截用户并提供一键加好友按钮。
 */
data class ImPrivacyBlockPrompt(
    val code: String,
    val message: String,
    val blockedUsers: List<ImBlockedUserDto>,
)

/**
 * 「消息」模块与聊天室详情页的全部不可变 UI 状态。
 */
data class ImUiState(
    val selectedTab: ImMainTab = ImMainTab.Conversations,
    val conversationFilter: ImConversationFilter = ImConversationFilter.All,
    val currentUserId: Long = 0L,
    val conversations: List<ImConversationDto> = emptyList(),
    val totalUnreadCount: Int = 0,
    val pendingFriendRequests: Int = 0,
    val friends: List<ImFriendDto> = emptyList(),
    val incomingRequests: List<ImFriendRequestDto> = emptyList(),
    val outgoingRequests: List<ImFriendRequestDto> = emptyList(),
    val settings: ImSettingsDto = ImSettingsDto(),
    val isLoadingConversations: Boolean = false,
    val isRefreshing: Boolean = false,
    val conversationsError: String? = null,
    val isUpdatingSettings: Boolean = false,
    // 通讯录搜索
    val searchQuery: String = "",
    val searchResults: List<ImUserSearchItemDto> = emptyList(),
    val isSearchingUsers: Boolean = false,
    val searchError: String? = null,
    val hasSearched: Boolean = false,
    // 当前打开的聊天室
    val activeConversationId: String? = null,
    val activeConversation: ImConversationDto? = null,
    val activeMembers: List<ImMemberDto> = emptyList(),
    val activeMessages: List<ImMessageDto> = emptyList(),
    val hasMoreHistory: Boolean = false,
    val isLoadingMessages: Boolean = false,
    val isLoadingOlder: Boolean = false,
    val messagesError: String? = null,
    // 输入区、引用、@提及
    val composerText: String = "",
    val composerCursorOffset: Int = 0,
    val composerSelectionVersion: Long = 0L,
    val replyTarget: ImMessageDto? = null,
    val mentionUserIds: List<Long> = emptyList(),
    val mentionAll: Boolean = false,
    val showMentionPicker: Boolean = false,
    val isSending: Boolean = false,
    val isUploadingAttachment: Boolean = false,
    val isAtBottom: Boolean = true,
    val hasUnreadBelow: Boolean = false,
    // 分享知识点卡片节点加载
    val shareNodes: List<ImGraphNodeSummaryDto> = emptyList(),
    val isLoadingShareNodes: Boolean = false,
    val shareNodesError: String? = null,
    // 群管理操作态
    val isMutatingGroup: Boolean = false,
    val groupActionError: String? = null,
    // 全局提示与隐私拦截 CTA
    val privacyBlockPrompt: ImPrivacyBlockPrompt? = null,
    val statusMessage: String? = null,
    val errorMessage: String? = null,
) {
    val totalBadgeCount: Int
        get() = totalUnreadCount.coerceAtLeast(0) + pendingFriendRequests.coerceAtLeast(0)

    val filteredConversations: List<ImConversationDto>
        get() {
            val typeFilter = conversationFilter.typeValue ?: return conversations
            return conversations.filter { it.type == typeFilter }
        }

    val isInChatRoom: Boolean
        get() = activeConversationId != null
}
