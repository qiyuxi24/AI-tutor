/**
 * im.js — 即时通讯 API 客户端（对齐 backend/app/api/v1/im.py 全部 24 个端点）
 *
 * 约定：
 *   - 复用全局 apiClient（自动携带 Bearer token，不注入 X-Library-Id，已在 api/index.js 隔离）
 *   - 附件下载使用 responseType: 'blob'，错误响应经 Blob.text() 解析后端 detail，不向 <img> 暴露无鉴权 URL
 *   - 客户端幂等键 makeClientMsgId() 用于防弱网/连点重复发送
 */
import { apiClient } from './index.js'

const enc = (v) => encodeURIComponent(String(v ?? ''))

/** 生成稳定客户端消息幂等键（≤ 64 字符） */
export function makeClientMsgId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `cmsg_${crypto.randomUUID()}`
  }
  return `cmsg_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
}

// ═══ 1-3. 用户搜索与隐私设置 ═══

/** 搜索活跃非系统用户（附好友 / 待处理申请 / 陌生人隐私状态） */
export const searchImUsers = (q, limit = 20) =>
  apiClient.get('/api/v1/im/users/search', {
    params: { q: String(q ?? ''), limit },
    skipLibraryHeader: true,
  })

/** 获取当前用户陌生人隐私设置 */
export const getImSettings = () =>
  apiClient.get('/api/v1/im/settings', { skipLibraryHeader: true })

/** 更新当前用户陌生人隐私设置 */
export const updateImSettings = (payload) =>
  apiClient.patch('/api/v1/im/settings', payload, { skipLibraryHeader: true })

// ═══ 4-9. 好友体系 ═══

/** 列出好友（按 username ASC，含既有 DM 会话 ID） */
export const listImFriends = () =>
  apiClient.get('/api/v1/im/friends', { skipLibraryHeader: true })

/** 列出待处理收/发好友申请及未处理数 */
export const listImFriendRequests = () =>
  apiClient.get('/api/v1/im/friend-requests', { skipLibraryHeader: true })

/** 发起好友申请（双向申请自动成友返回 200，新建返回 201） */
export const sendImFriendRequest = (payload) =>
  apiClient.post('/api/v1/im/friend-requests', payload, { skipLibraryHeader: true })

/** 同意好友申请 */
export const acceptImFriendRequest = (requestId) =>
  apiClient.post(`/api/v1/im/friend-requests/${enc(requestId)}/accept`, null, {
    skipLibraryHeader: true,
  })

/** 拒绝好友申请 */
export const rejectImFriendRequest = (requestId) =>
  apiClient.post(`/api/v1/im/friend-requests/${enc(requestId)}/reject`, null, {
    skipLibraryHeader: true,
  })

/** 双向删除好友（不删历史 DM 会话） */
export const deleteImFriend = (friendUserId) =>
  apiClient.delete(`/api/v1/im/friends/${enc(friendUserId)}`, { skipLibraryHeader: true })

// ═══ 10-18. 三类会话（dm / group / library_group） ═══

/** 列出会话（读期自动对齐 library_group，含 current_user_id / total_unread_count / pending_friend_requests） */
export const listImConversations = (type = 'all') =>
  apiClient.get('/api/v1/im/conversations', {
    params: { type },
    skipLibraryHeader: true,
  })

/** 幂等打开或创建 1v1 私聊（遇 E-IM-003 返 403 + blocked_users） */
export const openImDm = (payload) =>
  apiClient.post('/api/v1/im/conversations/dm', payload, { skipLibraryHeader: true })

/** 创建自建群（遇 E-IM-004 返 403 + blocked_users） */
export const createImGroup = (payload) =>
  apiClient.post('/api/v1/im/conversations/group', payload, { skipLibraryHeader: true })

/** 幂等进入/开启知识库协作群 */
export const openImLibraryGroup = (libraryId) =>
  apiClient.post(`/api/v1/im/conversations/library/${enc(libraryId)}`, null, {
    skipLibraryHeader: true,
  })

/** 获取单个会话详情与实时成员列表 */
export const getImConversation = (convId) =>
  apiClient.get(`/api/v1/im/conversations/${enc(convId)}`, { skipLibraryHeader: true })

/** 自建群群主改名 */
export const renameImGroup = (convId, name) =>
  apiClient.patch(`/api/v1/im/conversations/${enc(convId)}`, { name }, {
    skipLibraryHeader: true,
  })

/** 自建群拉人（遇 E-IM-004 返 403 + blocked_users） */
export const addImGroupMembers = (convId, payload) =>
  apiClient.post(`/api/v1/im/conversations/${enc(convId)}/members`, payload, {
    skipLibraryHeader: true,
  })

/** 主动退群或群主踢人 */
export const removeImGroupMember = (convId, memberUserId) =>
  apiClient.delete(`/api/v1/im/conversations/${enc(convId)}/members/${enc(memberUserId)}`, {
    skipLibraryHeader: true,
  })

/** 群主解散自建群 */
export const dissolveImGroup = (convId) =>
  apiClient.delete(`/api/v1/im/conversations/${enc(convId)}`, { skipLibraryHeader: true })

// ═══ 19-22. 消息、已读与撤回 ═══

/** 拉取会话消息（before_seq / after_seq 互斥，返回 items / has_more / recalled_ids） */
export const listImMessages = (convId, params = {}) => {
  const cleanParams = {}
  if (params.before_seq != null) cleanParams.before_seq = params.before_seq
  if (params.after_seq != null) cleanParams.after_seq = params.after_seq
  if (params.limit != null) cleanParams.limit = params.limit
  return apiClient.get(`/api/v1/im/conversations/${enc(convId)}/messages`, {
    params: cleanParams,
    skipLibraryHeader: true,
  })
}

/** 发送 5 类消息（text / image / file / library_card / node_card） */
export const sendImMessage = (convId, payload) =>
  apiClient.post(`/api/v1/im/conversations/${enc(convId)}/messages`, payload, {
    skipLibraryHeader: true,
  })

/** 单调推进已读游标 */
export const markImConversationRead = (convId, lastReadSeq = null) =>
  apiClient.post(
    `/api/v1/im/conversations/${enc(convId)}/read`,
    lastReadSeq != null ? { last_read_seq: lastReadSeq } : {},
    { skipLibraryHeader: true },
  )

/** 撤回消息（发送者 120s 内或群主不限时） */
export const recallImMessage = (msgId) =>
  apiClient.post(`/api/v1/im/messages/${enc(msgId)}/recall`, null, {
    skipLibraryHeader: true,
  })

// ═══ 23-24. 流式安全附件上传与鉴权下载 ═══

/** 流式上传附件（multipart FormData，kind 默认 'auto'） */
export const uploadImAttachment = (conversationId, file, kind = 'auto') => {
  const form = new FormData()
  form.append('conversation_id', String(conversationId))
  form.append('file', file)
  form.append('kind', String(kind || 'auto'))
  return apiClient.post('/api/v1/im/attachments', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
    skipLibraryHeader: true,
  })
}

/**
 * 鉴权拉取附件二进制 Blob（绝不直接把无鉴权 URL 放进 <img> / window.open）。
 * 当响应为非 2xx 时，axios 在 responseType='blob' 下会把 JSON 错误体包在 Blob 里，
 * 此处显式经 Blob.text() 解析后端 detail 并回填，便于 formatError 直接展示错误码。
 */
export async function fetchImAttachmentBlob(attachmentId, { download = false } = {}) {
  try {
    const res = await apiClient.get(`/api/v1/im/attachments/${enc(attachmentId)}`, {
      params: download ? { download: 1 } : {},
      responseType: 'blob',
      timeout: 120000,
      skipLibraryHeader: true,
    })
    return res.data
  } catch (err) {
    const raw = err?.response?.data
    if (raw && typeof raw.text === 'function') {
      try {
        const text = await raw.text()
        const parsed = JSON.parse(text)
        if (parsed && typeof parsed === 'object') {
          err.response.data = parsed
        }
      } catch {
        // 非 JSON 错误体保留原状
      }
    }
    throw err
  }
}

/**
 * 列出指定知识库的知识点列表（供 ImShareCardModal 选择知识点卡片，显式传 X-Library-Id）
 */
export const searchLibraryNodesForCard = (libraryId, q = '', limit = 50) =>
  apiClient.get('/api/v1/knowledge/nodes', {
    params: { q, limit },
    headers: libraryId ? { 'X-Library-Id': String(libraryId) } : {},
  })

/**
 * 提取 403 [E-IM-003/004] 隐私拦截响应中的 blocked_users 数组（无则返回空数组）
 */
export function extractPrivacyBlockedUsers(err) {
  if (err?.response?.status !== 403) return []
  const list = err?.response?.data?.blocked_users
  return Array.isArray(list) ? list : []
}
