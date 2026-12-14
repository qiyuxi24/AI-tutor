/**
 * imStore.js — 即时通讯全局状态（单一事实源）
 *
 * 职责：
 *   1. 管理会话列表（dm / group / library_group）、实时成员、分页消息、好友/申请与陌生人隐私设置。
 *   2. 维护 60 条上限的 LRU objectURL 缓存，淘汰与 reset() 时严格调用 URL.revokeObjectURL 防内存泄漏。
 *   3. 维护 recalledIds 墓碑集，防旧分页/乱序响应复活已撤回消息，并同步脱敏引用气泡。
 *   4. 消费来自 chatStore 单一 SSE 通道的 4 类 IM 瞬态事件（im_message_created / im_message_recalled /
 *      im_conversation_updated / im_friend_event），并在重连/回前台时执行增量与撤回补偿。
 *   5. 未登录（无 token）时零请求、零定时器；单向由 authStore.setUser 同步 currentUserId，彻底无循环依赖。
 */
import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import {
  listImConversations,
  getImConversation,
  listImMessages,
  sendImMessage,
  markImConversationRead,
  recallImMessage,
  openImDm,
  createImGroup,
  openImLibraryGroup,
  renameImGroup,
  addImGroupMembers,
  removeImGroupMember,
  dissolveImGroup,
  listImFriends,
  listImFriendRequests,
  sendImFriendRequest,
  acceptImFriendRequest,
  rejectImFriendRequest,
  deleteImFriend,
  getImSettings,
  updateImSettings,
  uploadImAttachment,
  fetchImAttachmentBlob,
  makeClientMsgId,
} from '../api/im.js'

const MAX_OBJECT_URL_CACHE = 60
const UNKNOWN_CONV_DEBOUNCE_MS = 250
const RECALLED_REPLY_PREVIEW = '该消息已撤回'

function hasAuthToken() {
  try {
    return typeof localStorage !== 'undefined' && Boolean(localStorage.getItem('ai_tutor_token'))
  } catch {
    return false
  }
}

function readStoredUserId() {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem('ai_tutor_user') : null
    if (!raw) return null
    const parsed = JSON.parse(raw)
    const id = parsed?.id ?? parsed?.user_id
    return id != null ? Number(id) : null
  } catch {
    return null
  }
}

function convSortTs(conv) {
  const raw = conv?.last_message_at || conv?.updated_at || conv?.created_at || ''
  if (!raw) return 0
  const t = Date.parse(raw)
  return Number.isFinite(t) ? t : 0
}

function sortConversations(list) {
  return [...list].sort((a, b) => {
    const diff = convSortTs(b) - convSortTs(a)
    if (diff !== 0) return diff
    return String(b.id || '').localeCompare(String(a.id || ''))
  })
}

function redactMessageObject(msg, info = {}) {
  return {
    ...msg,
    content: '',
    payload: {},
    attachment_id: null,
    mention_user_ids: [],
    mention_all: false,
    is_recalled: true,
    recalled_at: info.recalled_at ?? msg.recalled_at ?? null,
    recalled_by: info.recalled_by ?? msg.recalled_by ?? null,
    recalled_by_name: info.recalled_by_name ?? msg.recalled_by_name ?? null,
  }
}

export const useImStore = defineStore('im', () => {
  // ─── 核心状态 ───
  const conversations = ref([])
  const activeConversationId = ref('')
  const activeTab = ref('messages') // 'messages' | 'contacts'
  const activeConvFilter = ref('all') // 'all' | 'library_group' | 'group' | 'dm'
  const imViewActive = ref(false)

  /** { [convId]: MemberDTO[] } */
  const membersByConv = ref({})
  /** { [convId]: MessageDTO[] } */
  const messagesByConv = ref({})
  /** { [convId]: boolean } */
  const hasMoreByConv = ref({})

  const loadingConversations = ref(false)
  const conversationsError = ref('')
  const loadingMessages = ref(false)
  const loadingMore = ref(false)

  const friends = ref([])
  const incomingRequests = ref([])
  const outgoingRequests = ref([])
  const pendingFriendRequests = ref(0)

  const settings = ref({
    allow_stranger_dm: true,
    allow_stranger_group_invite: true,
  })
  const settingsLoaded = ref(false)

  const serverCurrentUserId = ref(null)
  const explicitCurrentUserId = ref(null)
  const initialized = ref(false)
  const recalledIds = ref(new Set())

  /** 响应式映射 { [attachmentId]: objectUrl }，供图片缩略图/灯箱渲染 */
  const objectUrls = ref({})

  // ─── 内部非响应式资源句柄（必须在 reset / clearTimers 中清理） ───
  const objectUrlLru = new Map() // attachmentId -> objectUrl（按 LRU 插入顺序维护）
  const objectUrlInflight = new Map() // attachmentId -> Promise<string>
  let unknownConvTimer = null
  let sessionGen = 0
  let convListEpoch = 0
  let loadMsgSeq = 0
  let reconnectInFlight = null
  let initInFlight = null

  /** 单向接收 authStore.setUser / logout 同步的当前用户 ID（无反向 import） */
  function setCurrentUserId(uid) {
    explicitCurrentUserId.value = uid != null ? Number(uid) : null
  }

  // ─── 派生属性 ───
  const currentUserId = computed(() => {
    if (serverCurrentUserId.value != null) return Number(serverCurrentUserId.value)
    if (explicitCurrentUserId.value != null) return Number(explicitCurrentUserId.value)
    return readStoredUserId()
  })

  /** 统一可见性守卫：仅当 IM 视图激活、处于消息 Tab、正打开目标会话且页面可见时才视为正在查看 */
  function isActivelyViewingConv(convId) {
    if (!convId) return false
    const pageVisible = typeof document === 'undefined' || document.visibilityState !== 'hidden'
    return (
      imViewActive.value
      && activeTab.value === 'messages'
      && activeConversationId.value === convId
      && pageVisible
    )
  }

  const activeConversation = computed(
    () => conversations.value.find((c) => c.id === activeConversationId.value) || null,
  )
  const activeMembers = computed(() => membersByConv.value[activeConversationId.value] || [])
  const activeMessages = computed(() => messagesByConv.value[activeConversationId.value] || [])
  const activeHasMore = computed(() => Boolean(hasMoreByConv.value[activeConversationId.value]))

  const filteredConversations = computed(() => {
    if (activeConvFilter.value === 'all') return conversations.value
    return conversations.value.filter((c) => c.type === activeConvFilter.value)
  })

  const totalUnreadMessages = computed(() =>
    conversations.value.reduce((sum, c) => sum + Math.max(0, Number(c.unread_count) || 0), 0),
  )

  const totalBadgeCount = computed(
    () => totalUnreadMessages.value + Math.max(0, Number(pendingFriendRequests.value) || 0),
  )

  const badgeLabel = computed(() => {
    const n = totalBadgeCount.value
    if (n <= 0) return ''
    return n > 99 ? '99+' : String(n)
  })

  // ─── 内部辅助 ───
  function clearTimers() {
    if (unknownConvTimer != null) {
      clearTimeout(unknownConvTimer)
      unknownConvTimer = null
    }
  }

  function _scheduleConversationRefresh() {
    if (!hasAuthToken()) return
    if (unknownConvTimer != null) return
    unknownConvTimer = setTimeout(() => {
      unknownConvTimer = null
      fetchConversations().catch(() => {})
    }, UNKNOWN_CONV_DEBOUNCE_MS)
  }

  function _safeRevoke(url) {
    if (!url) return
    try {
      if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(url)
      }
    } catch {
      // 忽略环境差异
    }
  }

  function revokeAttachmentUrl(attachmentId) {
    if (!attachmentId) return
    const key = String(attachmentId)
    const url = objectUrlLru.get(key)
    if (url) {
      _safeRevoke(url)
      objectUrlLru.delete(key)
    }
    if (key in objectUrls.value) {
      const next = { ...objectUrls.value }
      delete next[key]
      objectUrls.value = next
    }
  }

  function clearObjectUrlCache() {
    for (const url of objectUrlLru.values()) {
      _safeRevoke(url)
    }
    objectUrlLru.clear()
    objectUrlInflight.clear()
    objectUrls.value = {}
  }

  function _markRecalledIds(ids) {
    if (!Array.isArray(ids) || !ids.length) return
    let changed = false
    const next = new Set(recalledIds.value)
    for (const raw of ids) {
      const id = String(raw || '').trim()
      if (id && !next.has(id)) {
        next.add(id)
        changed = true
      }
    }
    if (changed) recalledIds.value = next
  }

  function _applyRecallTombstone(convId, msgId, info = {}) {
    if (!msgId) return
    _markRecalledIds([msgId])

    const applyToConv = (cid) => {
      const list = messagesByConv.value[cid]
      if (!Array.isArray(list) || !list.length) return
      let mutated = false
      const updated = list.map((m) => {
        let cur = m
        if (cur.id === msgId) {
          const oldAttId = cur.attachment_id || cur.payload?.attachment_id
          if (oldAttId) revokeAttachmentUrl(oldAttId)
          cur = redactMessageObject(cur, info)
          mutated = true
        }
        if (cur.reply_to && cur.reply_to.id === msgId && !cur.reply_to.is_recalled) {
          cur = {
            ...cur,
            reply_to: {
              ...cur.reply_to,
              is_recalled: true,
              preview: RECALLED_REPLY_PREVIEW,
            },
          }
          mutated = true
        }
        return cur
      })
      if (mutated) {
        messagesByConv.value = { ...messagesByConv.value, [cid]: updated }
      }
    }

    if (convId) {
      applyToConv(convId)
    } else {
      for (const cid of Object.keys(messagesByConv.value)) {
        applyToConv(cid)
      }
    }
  }

  function _normalizeMessage(raw) {
    if (!raw || !raw.id) return null
    let msg = { ...raw }
    if (msg.is_recalled) {
      _markRecalledIds([msg.id])
    } else if (recalledIds.value.has(msg.id)) {
      msg = redactMessageObject(msg)
    }
    if (msg.reply_to && recalledIds.value.has(msg.reply_to.id) && !msg.reply_to.is_recalled) {
      msg = {
        ...msg,
        reply_to: {
          ...msg.reply_to,
          is_recalled: true,
          preview: RECALLED_REPLY_PREVIEW,
        },
      }
    }
    return msg
  }

  function _upsertMessages(convId, incoming, { replace = false } = {}) {
    const prevList = messagesByConv.value[convId] || []
    const incomingList = Array.isArray(incoming) ? incoming : []
    let existing = prevList
    if (replace) {
      if (incomingList.length) {
        const maxIncomingSeq = Math.max(...incomingList.map((m) => Number(m?.seq) || 0))
        existing = prevList.filter((m) => (Number(m?.seq) || 0) > maxIncomingSeq)
      } else {
        existing = []
      }
    }
    const byId = new Map()
    const clientKeyToId = new Map()

    const addOne = (raw) => {
      const norm = _normalizeMessage(raw)
      if (!norm) return
      if (norm.client_msg_id) {
        const cKey = `${norm.sender_id}:${norm.client_msg_id}`
        const prevId = clientKeyToId.get(cKey)
        if (prevId && prevId !== norm.id) {
          byId.delete(prevId)
        }
        clientKeyToId.set(cKey, norm.id)
      }
      const prev = byId.get(norm.id)
      if (prev && prev.is_recalled && !norm.is_recalled) {
        byId.set(norm.id, prev)
      } else {
        byId.set(norm.id, norm)
      }
    }

    for (const m of existing) addOne(m)
    for (const m of incomingList) addOne(m)

    const merged = [...byId.values()].sort((a, b) => {
      const seqDiff = (Number(a.seq) || 0) - (Number(b.seq) || 0)
      if (seqDiff !== 0) return seqDiff
      return String(a.created_at || '').localeCompare(String(b.created_at || ''))
    })

    messagesByConv.value = { ...messagesByConv.value, [convId]: merged }
  }

  function _upsertConversation(convDto) {
    if (!convDto?.id) return
    const idx = conversations.value.findIndex((c) => c.id === convDto.id)
    const next = [...conversations.value]
    if (idx === -1) next.push(convDto)
    else next.splice(idx, 1, { ...next[idx], ...convDto })
    conversations.value = sortConversations(next)
  }

  function _removeConversationLocal(convId) {
    if (!convId) return
    conversations.value = conversations.value.filter((c) => c.id !== convId)
    if (convId in messagesByConv.value) {
      const msgs = messagesByConv.value[convId] || []
      for (const m of msgs) {
        const attId = m?.attachment_id || m?.payload?.attachment_id
        if (attId) revokeAttachmentUrl(attId)
      }
      const nextMsgs = { ...messagesByConv.value }
      delete nextMsgs[convId]
      messagesByConv.value = nextMsgs
    }
    if (convId in membersByConv.value) {
      const nextMems = { ...membersByConv.value }
      delete nextMems[convId]
      membersByConv.value = nextMems
    }
    if (convId in hasMoreByConv.value) {
      const nextMore = { ...hasMoreByConv.value }
      delete nextMore[convId]
      hasMoreByConv.value = nextMore
    }
    if (activeConversationId.value === convId) {
      activeConversationId.value = ''
    }
  }

  // ─── 60-LRU 鉴权附件 objectURL 缓存 ───
  async function getAttachmentObjectUrl(attachmentId) {
    const key = String(attachmentId || '').trim()
    if (!key) return ''

    if (objectUrlLru.has(key)) {
      const existing = objectUrlLru.get(key)
      objectUrlLru.delete(key)
      objectUrlLru.set(key, existing)
      return existing
    }

    if (objectUrlInflight.has(key)) {
      return objectUrlInflight.get(key)
    }

    const gen = sessionGen
    const task = (async () => {
      try {
        const blob = await fetchImAttachmentBlob(key)
        if (gen !== sessionGen) return ''
        const url = URL.createObjectURL(blob)
        if (gen !== sessionGen) {
          _safeRevoke(url)
          return ''
        }
        objectUrlLru.set(key, url)
        const nextUrls = { ...objectUrls.value, [key]: url }
        while (objectUrlLru.size > MAX_OBJECT_URL_CACHE) {
          const oldestKey = objectUrlLru.keys().next().value
          const oldestUrl = objectUrlLru.get(oldestKey)
          objectUrlLru.delete(oldestKey)
          _safeRevoke(oldestUrl)
          delete nextUrls[oldestKey]
        }
        objectUrls.value = nextUrls
        return url
      } finally {
        if (objectUrlInflight.get(key) === task) {
          objectUrlInflight.delete(key)
        }
      }
    })()

    objectUrlInflight.set(key, task)
    return task
  }

  /** 安全下载文件：强转 application/octet-stream Blob + <a download>，严禁 window.open */
  async function downloadAttachment(attachmentId, filename = 'download') {
    const rawBlob = await fetchImAttachmentBlob(attachmentId, { download: true })
    const safeBlob = new Blob([rawBlob], { type: 'application/octet-stream' })
    const url = URL.createObjectURL(safeBlob)
    try {
      const a = document.createElement('a')
      a.href = url
      a.download = filename || 'download'
      a.rel = 'noopener noreferrer'
      a.style.display = 'none'
      document.body.appendChild(a)
      a.click()
      a.remove()
    } finally {
      setTimeout(() => _safeRevoke(url), 1000)
    }
  }

  // ─── 生命周期：初始化 / 重连补偿 / 清理 ───
  async function fetchConversations() {
    if (!hasAuthToken()) return []
    const gen = sessionGen
    const epoch = ++convListEpoch
    loadingConversations.value = true
    conversationsError.value = ''
    try {
      const { data } = await listImConversations('all')
      if (gen !== sessionGen || epoch !== convListEpoch) return conversations.value
      if (data?.current_user_id != null) {
        serverCurrentUserId.value = Number(data.current_user_id)
      }
      const items = Array.isArray(data?.items) ? data.items : []
      conversations.value = sortConversations(items)
      if (data?.pending_friend_requests != null) {
        pendingFriendRequests.value = Number(data.pending_friend_requests) || 0
      }
      if (
        activeConversationId.value
        && !conversations.value.some((c) => c.id === activeConversationId.value)
      ) {
        activeConversationId.value = ''
      }
      initialized.value = true
      return conversations.value
    } catch (err) {
      if (gen === sessionGen && epoch === convListEpoch) {
        conversationsError.value = err?.response?.data?.detail || err?.message || '会话列表加载失败'
      }
      throw err
    } finally {
      if (gen === sessionGen && epoch === convListEpoch) {
        loadingConversations.value = false
      }
    }
  }

  async function init() {
    if (!hasAuthToken()) return
    if (initInFlight) return initInFlight
    initInFlight = (async () => {
      try {
        await fetchConversations()
      } catch {
        // 首屏初始化容错：不阻断主工作区加载
      } finally {
        initInFlight = null
      }
    })()
    return initInFlight
  }

  async function ensureInitialized() {
    if (!hasAuthToken()) return
    if (!initialized.value) {
      await init()
    }
  }

  async function syncOnReconnect() {
    if (!hasAuthToken()) return
    if (reconnectInFlight) return reconnectInFlight
    const gen = sessionGen
    reconnectInFlight = (async () => {
      try {
        await fetchConversations()
        if (gen !== sessionGen) return
        const cid = activeConversationId.value
        if (cid && conversations.value.some((c) => c.id === cid)) {
          const existing = messagesByConv.value[cid] || []
          const maxSeq = existing.length
            ? Math.max(...existing.map((m) => Number(m.seq) || 0))
            : 0
          const params = maxSeq > 0 ? { after_seq: maxSeq, limit: 30 } : { limit: 30 }
          const { data } = await listImMessages(cid, params)
          if (gen !== sessionGen) return
          const items = Array.isArray(data?.items) ? data.items : []
          const recIds = Array.isArray(data?.recalled_ids) ? data.recalled_ids : []
          if (recIds.length) {
            for (const rid of recIds) _applyRecallTombstone(cid, rid)
          }
          if (maxSeq > 0 && data?.has_more) {
            // 断线期间增量超过 30 条：回拉最新尾部 30 条保持视图最新
            const tailRes = await listImMessages(cid, { limit: 30 })
            if (gen !== sessionGen) return
            const tailData = tailRes.data || {}
            for (const rid of tailData.recalled_ids || []) _applyRecallTombstone(cid, rid)
            _upsertMessages(cid, tailData.items || [], { replace: true })
            hasMoreByConv.value = { ...hasMoreByConv.value, [cid]: Boolean(tailData.has_more) }
          } else {
            _upsertMessages(cid, items)
            if (maxSeq === 0) {
              hasMoreByConv.value = { ...hasMoreByConv.value, [cid]: Boolean(data?.has_more) }
            }
          }
          const conv = conversations.value.find((c) => c.id === cid)
          if (isActivelyViewingConv(cid) && conv && (conv.unread_count > 0 || conv.has_unread_mention)) {
            markConversationRead(cid, conv.last_seq).catch(() => {})
          }
        }
        if (activeTab.value === 'contacts') {
          await Promise.all([
            fetchFriendRequests().catch(() => {}),
            fetchFriends().catch(() => {}),
          ])
        }
      } catch {
        // 补偿拉取失败静默降级，等待下一次重连或手动刷新
      } finally {
        reconnectInFlight = null
      }
    })()
    return reconnectInFlight
  }

  function setImViewActive(active) {
    imViewActive.value = Boolean(active)
    if (isActivelyViewingConv(activeConversationId.value)) {
      const conv = activeConversation.value
      if (conv && (conv.unread_count > 0 || conv.has_unread_mention)) {
        markConversationRead(conv.id, conv.last_seq).catch(() => {})
      }
    }
  }

  function setActiveTab(tab) {
    activeTab.value = tab
    if (tab === 'messages' && isActivelyViewingConv(activeConversationId.value)) {
      const conv = activeConversation.value
      if (conv && (conv.unread_count > 0 || conv.has_unread_mention)) {
        markConversationRead(conv.id, conv.last_seq).catch(() => {})
      }
    }
  }

  // ─── 会话详情与消息读写 ───
  async function fetchConversationDetail(convId) {
    if (!convId || !hasAuthToken()) return null
    const gen = sessionGen
    const { data } = await getImConversation(convId)
    if (gen !== sessionGen) return null
    if (data?.conversation) _upsertConversation(data.conversation)
    if (Array.isArray(data?.members)) {
      membersByConv.value = { ...membersByConv.value, [convId]: data.members }
    }
    return data
  }

  async function loadMessages(convId) {
    if (!convId || !hasAuthToken()) return []
    const gen = sessionGen
    const reqSeq = ++loadMsgSeq
    loadingMessages.value = true
    try {
      const { data } = await listImMessages(convId, { limit: 30 })
      if (gen !== sessionGen) return []
      for (const rid of data?.recalled_ids || []) {
        _applyRecallTombstone(convId, rid)
      }
      _upsertMessages(convId, data?.items || [], { replace: true })
      hasMoreByConv.value = { ...hasMoreByConv.value, [convId]: Boolean(data?.has_more) }
      return messagesByConv.value[convId] || []
    } finally {
      if (gen === sessionGen && reqSeq === loadMsgSeq) {
        loadingMessages.value = false
      }
    }
  }

  async function loadOlderMessages(convId) {
    if (!convId || loadingMore.value || !hasMoreByConv.value[convId]) return []
    const current = messagesByConv.value[convId] || []
    if (!current.length) return []
    const oldestSeq = Math.min(...current.map((m) => Number(m.seq) || 0))
    if (oldestSeq <= 1) {
      hasMoreByConv.value = { ...hasMoreByConv.value, [convId]: false }
      return []
    }
    const gen = sessionGen
    loadingMore.value = true
    try {
      const { data } = await listImMessages(convId, { before_seq: oldestSeq, limit: 30 })
      if (gen !== sessionGen) return []
      for (const rid of data?.recalled_ids || []) {
        _applyRecallTombstone(convId, rid)
      }
      _upsertMessages(convId, data?.items || [])
      hasMoreByConv.value = { ...hasMoreByConv.value, [convId]: Boolean(data?.has_more) }
      return data?.items || []
    } finally {
      if (gen === sessionGen) loadingMore.value = false
    }
  }

  async function markConversationRead(convId, lastReadSeq = null) {
    if (!convId || !hasAuthToken()) return null
    const conv = conversations.value.find((c) => c.id === convId)
    const targetSeq = lastReadSeq != null ? Number(lastReadSeq) : (conv?.last_seq ?? null)
    if (conv && targetSeq != null) {
      conv.last_read_seq = Math.max(Number(conv.last_read_seq) || 0, targetSeq)
      conv.unread_count = Math.max(0, (Number(conv.last_seq) || 0) - conv.last_read_seq)
      conv.has_unread_mention = (Number(conv.last_mention_seq) || 0) > conv.last_read_seq
    }
    const { data } = await markImConversationRead(convId, targetSeq)
    if (conv && data) {
      conv.last_read_seq = Number(data.last_read_seq ?? conv.last_read_seq)
      conv.unread_count = Number(data.unread_count ?? 0)
      conv.has_unread_mention = Boolean(data.has_unread_mention)
    }
    return data
  }

  async function selectConversation(convId) {
    if (!convId) {
      activeConversationId.value = ''
      return
    }
    activeTab.value = 'messages'
    activeConversationId.value = convId
    await Promise.all([
      loadMessages(convId).catch(() => {}),
      fetchConversationDetail(convId).catch(() => {}),
    ])
    const conv = conversations.value.find((c) => c.id === convId)
    if (isActivelyViewingConv(convId) && conv && (conv.unread_count > 0 || conv.has_unread_mention)) {
      await markConversationRead(convId, conv.last_seq).catch(() => {})
    }
  }

  async function sendMessage(convId, payload) {
    const body = {
      ...payload,
      client_msg_id: payload.client_msg_id || makeClientMsgId(),
    }
    const { data } = await sendImMessage(convId, body)
    const msg = data?.message
    if (msg) {
      _upsertMessages(convId, [msg])
      const conv = conversations.value.find((c) => c.id === convId)
      if (conv) {
        conv.last_seq = Math.max(Number(conv.last_seq) || 0, Number(msg.seq) || 0)
        conv.last_read_seq = Math.max(Number(conv.last_read_seq) || 0, Number(msg.seq) || 0)
        conv.unread_count = Math.max(0, conv.last_seq - conv.last_read_seq)
        conv.last_message_at = msg.created_at
        conv.last_sender_id = msg.sender_id
        conv.last_sender_name = msg.sender_name
        if (msg.msg_type === 'text') conv.last_message_preview = String(msg.content || '').slice(0, 60)
        else if (msg.msg_type === 'image') conv.last_message_preview = '[图片]'
        else if (msg.msg_type === 'file') conv.last_message_preview = `[文件] ${msg.payload?.filename || ''}`.trim()
        else if (msg.msg_type === 'library_card') conv.last_message_preview = `[知识库] ${msg.payload?.name || ''}`.trim()
        else if (msg.msg_type === 'node_card') conv.last_message_preview = `[知识点] ${msg.payload?.node_name || ''}`.trim()
        conversations.value = sortConversations(conversations.value)
      }
    }
    return msg
  }

  async function sendAttachment(convId, file, { kind = 'auto', content = '', replyToId = null } = {}) {
    const { data: uploaded } = await uploadImAttachment(convId, file, kind)
    const msgType = uploaded.kind === 'image' ? 'image' : 'file'
    return sendMessage(convId, {
      msg_type: msgType,
      attachment_id: uploaded.attachment_id,
      content,
      reply_to_id: replyToId || undefined,
    })
  }

  async function recallMessage(msgId) {
    const { data } = await recallImMessage(msgId)
    const msg = data?.message
    if (msg) {
      _applyRecallTombstone(msg.conversation_id, msg.id, {
        recalled_at: msg.recalled_at,
        recalled_by: msg.recalled_by,
        recalled_by_name: msg.recalled_by_name,
      })
      const conv = conversations.value.find((c) => c.id === msg.conversation_id)
      if (conv && Number(msg.seq) === Number(conv.last_seq)) {
        conv.last_message_preview = `${msg.recalled_by_name || '成员'} 撤回了一条消息`
      }
    }
    return msg
  }

  // ─── 会话创建与管理 ───
  async function openDmAndSelect(payload) {
    const { data } = await openImDm(payload)
    const conv = data?.conversation
    if (conv) {
      convListEpoch += 1
      _upsertConversation(conv)
      await selectConversation(conv.id)
    }
    return conv
  }

  async function createGroupAndSelect(payload) {
    const { data } = await createImGroup(payload)
    const conv = data?.conversation
    if (conv) {
      convListEpoch += 1
      _upsertConversation(conv)
      if (Array.isArray(data?.members)) {
        membersByConv.value = { ...membersByConv.value, [conv.id]: data.members }
      }
      await selectConversation(conv.id)
    }
    return data
  }

  async function openLibraryGroupAndSelect(libraryId) {
    const { data } = await openImLibraryGroup(libraryId)
    const conv = data?.conversation
    if (conv) {
      convListEpoch += 1
      _upsertConversation(conv)
      if (Array.isArray(data?.members)) {
        membersByConv.value = { ...membersByConv.value, [conv.id]: data.members }
      }
      await selectConversation(conv.id)
    }
    return data
  }

  async function renameGroup(convId, name) {
    const { data } = await renameImGroup(convId, name)
    if (data?.conversation) _upsertConversation(data.conversation)
    return data?.conversation
  }

  async function addGroupMembers(convId, payload) {
    const { data } = await addImGroupMembers(convId, payload)
    if (data?.conversation) _upsertConversation(data.conversation)
    if (Array.isArray(data?.members)) {
      membersByConv.value = { ...membersByConv.value, [convId]: data.members }
    }
    return data
  }

  async function removeGroupMember(convId, memberUserId) {
    const { data } = await removeImGroupMember(convId, memberUserId)
    const isSelf = currentUserId.value != null && Number(memberUserId) === Number(currentUserId.value)
    if (data?.dissolved || isSelf) {
      _removeConversationLocal(convId)
    } else {
      await fetchConversationDetail(convId).catch(() => {})
    }
    return data
  }

  async function dissolveGroup(convId) {
    const { data } = await dissolveImGroup(convId)
    _removeConversationLocal(convId)
    return data
  }

  // ─── 好友与隐私设置 ───
  async function fetchFriends() {
    if (!hasAuthToken()) return []
    const { data } = await listImFriends()
    friends.value = Array.isArray(data?.items) ? data.items : []
    return friends.value
  }

  async function fetchFriendRequests() {
    if (!hasAuthToken()) return { incoming: [], outgoing: [] }
    const { data } = await listImFriendRequests()
    incomingRequests.value = Array.isArray(data?.incoming) ? data.incoming : []
    outgoingRequests.value = Array.isArray(data?.outgoing) ? data.outgoing : []
    pendingFriendRequests.value = Number(data?.pending_incoming_count ?? incomingRequests.value.length) || 0
    return data
  }

  async function sendFriendRequest(payload) {
    const { data } = await sendImFriendRequest(payload)
    await Promise.all([
      fetchFriendRequests().catch(() => {}),
      data?.auto_accepted ? fetchFriends().catch(() => {}) : Promise.resolve(),
    ])
    return data
  }

  async function acceptFriendRequest(requestId) {
    const { data } = await acceptImFriendRequest(requestId)
    await Promise.all([
      fetchFriendRequests().catch(() => {}),
      fetchFriends().catch(() => {}),
    ])
    return data
  }

  async function rejectFriendRequest(requestId) {
    const { data } = await rejectImFriendRequest(requestId)
    await fetchFriendRequests().catch(() => {})
    return data
  }

  async function deleteFriend(friendUserId) {
    const { data } = await deleteImFriend(friendUserId)
    friends.value = friends.value.filter((f) => Number(f.user_id) !== Number(friendUserId))
    return data
  }

  async function fetchSettings() {
    if (!hasAuthToken()) return settings.value
    const { data } = await getImSettings()
    if (data) {
      settings.value = {
        allow_stranger_dm: Boolean(data.allow_stranger_dm),
        allow_stranger_group_invite: Boolean(data.allow_stranger_group_invite),
      }
      settingsLoaded.value = true
    }
    return settings.value
  }

  async function saveSettings(patch) {
    const prev = { ...settings.value }
    settings.value = { ...settings.value, ...patch }
    try {
      const { data } = await updateImSettings(patch)
      if (data) {
        settings.value = {
          allow_stranger_dm: Boolean(data.allow_stranger_dm),
          allow_stranger_group_invite: Boolean(data.allow_stranger_group_invite),
        }
      }
      settingsLoaded.value = true
      return settings.value
    } catch (err) {
      settings.value = prev
      throw err
    }
  }

  // ─── SSE 事件分发 ───
  function applyEvent(ev) {
    if (!ev || !ev.type) return

    if (ev.type === 'im_message_created') {
      const convId = String(ev.conversation_id || '')
      const msg = ev.message
      const patch = ev.conversation_patch || {}
      if (!convId || !msg) return

      if (convId in messagesByConv.value || activeConversationId.value === convId) {
        _upsertMessages(convId, [msg])
      }

      const conv = conversations.value.find((c) => c.id === convId)
      if (!conv) {
        _scheduleConversationRefresh()
        return
      }

      const newSeq = Number(patch.last_seq ?? msg.seq ?? conv.last_seq) || 0
      conv.last_seq = Math.max(Number(conv.last_seq) || 0, newSeq)
      if (patch.last_message_at != null) conv.last_message_at = patch.last_message_at
      else if (msg.created_at) conv.last_message_at = msg.created_at
      if (patch.last_message_preview != null) conv.last_message_preview = patch.last_message_preview
      if (patch.last_sender_id != null) conv.last_sender_id = patch.last_sender_id
      if (patch.last_sender_name != null) conv.last_sender_name = patch.last_sender_name

      const myUid = currentUserId.value
      const isMine = myUid != null && Number(msg.sender_id) === Number(myUid)
      const isViewingNow = isActivelyViewingConv(convId)

      if (isMine) {
        conv.last_read_seq = Math.max(Number(conv.last_read_seq) || 0, newSeq)
        conv.unread_count = Math.max(0, conv.last_seq - conv.last_read_seq)
        conv.has_unread_mention = (Number(conv.last_mention_seq) || 0) > conv.last_read_seq
      } else if (isViewingNow) {
        conv.last_read_seq = Math.max(Number(conv.last_read_seq) || 0, newSeq)
        conv.unread_count = 0
        conv.has_unread_mention = false
        markConversationRead(convId, newSeq).catch(() => {})
      } else {
        conv.unread_count = Math.max(0, conv.last_seq - (Number(conv.last_read_seq) || 0))
        const mentionIds = Array.isArray(msg.mention_user_ids) ? msg.mention_user_ids : []
        const mentionedMe =
          Boolean(msg.mention_all)
          || (myUid != null && mentionIds.some((id) => Number(id) === Number(myUid)))
        if (mentionedMe) {
          conv.last_mention_seq = Math.max(Number(conv.last_mention_seq) || 0, newSeq)
          conv.has_unread_mention = true
        }
      }

      conversations.value = sortConversations(conversations.value)
      return
    }

    if (ev.type === 'im_message_recalled') {
      const convId = String(ev.conversation_id || '')
      const msgId = String(ev.message_id || '')
      _applyRecallTombstone(convId, msgId, {
        recalled_by: ev.recalled_by ?? null,
        recalled_by_name: ev.recalled_by_name ?? null,
      })
      const conv = conversations.value.find((c) => c.id === convId)
      if (conv) {
        if (ev.last_message_preview != null) {
          conv.last_message_preview = ev.last_message_preview
        }
        if (
          conv.has_unread_mention
          && ev.seq != null
          && Number(ev.seq) === Number(conv.last_mention_seq)
        ) {
          _scheduleConversationRefresh()
        }
      }
      return
    }

    if (ev.type === 'im_conversation_updated') {
      const action = String(ev.action || '')
      const convId = String(ev.conversation_id || '')

      if (action === 'read_synced') {
        const conv = conversations.value.find((c) => c.id === convId)
        if (conv) {
          const prevRead = Number(conv.last_read_seq) || 0
          const nextRead = Number(ev.last_read_seq ?? prevRead)
          if (nextRead < prevRead) return
          conv.last_read_seq = nextRead
          const localUnread = Math.max(0, (Number(conv.last_seq) || 0) - conv.last_read_seq)
          const evUnread = ev.unread_count != null ? Math.max(0, Number(ev.unread_count)) : 0
          conv.unread_count = Math.max(localUnread, evUnread)
          const localMentionUnread = (Number(conv.last_mention_seq) || 0) > conv.last_read_seq
          conv.has_unread_mention = localMentionUnread || Boolean(ev.has_unread_mention)
        }
        return
      }

      if (action === 'deleted') {
        _removeConversationLocal(convId)
        return
      }

      if (action === 'member_removed') {
        const removedUid = ev.removed_user_id != null ? Number(ev.removed_user_id) : null
        const myUid = currentUserId.value
        if (removedUid != null && myUid != null && removedUid === Number(myUid)) {
          _removeConversationLocal(convId)
        } else {
          if (activeConversationId.value === convId) {
            fetchConversationDetail(convId).catch(() => {})
          } else {
            _scheduleConversationRefresh()
          }
        }
        return
      }

      // created / renamed / member_added 等
      if (activeConversationId.value === convId) {
        fetchConversationDetail(convId).catch(() => {})
      }
      _scheduleConversationRefresh()
      return
    }

    if (ev.type === 'im_friend_event') {
      fetchFriendRequests().catch(() => {})
      if (ev.action === 'request_accepted' || ev.action === 'friend_removed') {
        fetchFriends().catch(() => {})
      }
    }
  }

  function reset() {
    sessionGen += 1
    convListEpoch += 1
    loadMsgSeq += 1
    clearTimers()
    clearObjectUrlCache()
    conversations.value = []
    activeConversationId.value = ''
    activeTab.value = 'messages'
    activeConvFilter.value = 'all'
    imViewActive.value = false
    membersByConv.value = {}
    messagesByConv.value = {}
    hasMoreByConv.value = {}
    loadingConversations.value = false
    conversationsError.value = ''
    loadingMessages.value = false
    loadingMore.value = false
    friends.value = []
    incomingRequests.value = []
    outgoingRequests.value = []
    pendingFriendRequests.value = 0
    settings.value = {
      allow_stranger_dm: true,
      allow_stranger_group_invite: true,
    }
    settingsLoaded.value = false
    serverCurrentUserId.value = null
    explicitCurrentUserId.value = null
    initialized.value = false
    recalledIds.value = new Set()
    reconnectInFlight = null
    initInFlight = null
  }

  return {
    // state
    conversations,
    activeConversationId,
    activeTab,
    activeConvFilter,
    imViewActive,
    membersByConv,
    messagesByConv,
    hasMoreByConv,
    loadingConversations,
    conversationsError,
    loadingMessages,
    loadingMore,
    friends,
    incomingRequests,
    outgoingRequests,
    pendingFriendRequests,
    settings,
    settingsLoaded,
    initialized,
    recalledIds,
    objectUrls,
    // getters
    currentUserId,
    activeConversation,
    activeMembers,
    activeMessages,
    activeHasMore,
    filteredConversations,
    totalUnreadMessages,
    totalBadgeCount,
    badgeLabel,
    // lifecycle
    init,
    ensureInitialized,
    syncOnReconnect,
    setImViewActive,
    setActiveTab,
    setCurrentUserId,
    isActivelyViewingConv,
    clearTimers,
    reset,
    // conversations & messages
    fetchConversations,
    fetchConversationDetail,
    selectConversation,
    loadMessages,
    loadOlderMessages,
    markConversationRead,
    sendMessage,
    sendAttachment,
    recallMessage,
    openDmAndSelect,
    createGroupAndSelect,
    openLibraryGroupAndSelect,
    renameGroup,
    addGroupMembers,
    removeGroupMember,
    dissolveGroup,
    // friends & settings
    fetchFriends,
    fetchFriendRequests,
    sendFriendRequest,
    acceptFriendRequest,
    rejectFriendRequest,
    deleteFriend,
    fetchSettings,
    saveSettings,
    // attachments
    getAttachmentObjectUrl,
    revokeAttachmentUrl,
    downloadAttachment,
    // sse
    applyEvent,
  }
})
