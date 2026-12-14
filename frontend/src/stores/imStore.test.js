/**
 * imStore 单元测试（TDD）：
 *   - 无 token 时零请求、零定时器
 *   - 初始化与角标计算（totalUnreadMessages + pendingFriendRequests，>99 -> '99+'）
 *   - 4 类 SSE 事件：im_message_created / im_message_recalled / im_conversation_updated / im_friend_event
 *   - 未知会话防抖补拉、read_synced 精确游标同步、member_removed 区分被踢 vs 他人退群
 *   - client_msg_id 去重与 recalledIds 墓碑防复活 + 动态引用脱敏
 *   - 60-LRU objectURL 缓存淘汰即 URL.revokeObjectURL + reset() 全量清态与释放
 *   - syncOnReconnect() 刷新会话 + 增量/尾部拉取 + 合并 recalled_ids
 *   - fetchImAttachmentBlob 错误 Blob 解析后端 detail & /api/v1/im/* 不注 X-Library-Id
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../api/im.js', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    listImConversations: vi.fn(),
    getImConversation: vi.fn(),
    listImMessages: vi.fn(),
    sendImMessage: vi.fn(),
    markImConversationRead: vi.fn(),
    recallImMessage: vi.fn(),
    openImDm: vi.fn(),
    createImGroup: vi.fn(),
    openImLibraryGroup: vi.fn(),
    renameImGroup: vi.fn(),
    addImGroupMembers: vi.fn(),
    removeImGroupMember: vi.fn(),
    dissolveImGroup: vi.fn(),
    listImFriends: vi.fn(),
    listImFriendRequests: vi.fn(),
    sendImFriendRequest: vi.fn(),
    acceptImFriendRequest: vi.fn(),
    rejectImFriendRequest: vi.fn(),
    deleteImFriend: vi.fn(),
    getImSettings: vi.fn(),
    updateImSettings: vi.fn(),
    uploadImAttachment: vi.fn(),
    fetchImAttachmentBlob: vi.fn(),
  }
})

import {
  listImConversations,
  getImConversation,
  listImMessages,
  sendImMessage,
  markImConversationRead,
  recallImMessage,
  openImDm,
  listImFriends,
  listImFriendRequests,
  fetchImAttachmentBlob,
} from '../api/im.js'
import { apiClient } from '../api/index.js'
import { setActiveLibraryId } from '../api/libraryContext.js'
import { useImStore } from './imStore.js'

function memoryStorage() {
  const m = new Map()
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)) },
    removeItem: (k) => { m.delete(k) },
    clear: () => { m.clear() },
  }
}

function makeConv(overrides = {}) {
  return {
    id: 'conv_1',
    type: 'group',
    name: '高数讨论群',
    display_name: '高数讨论群',
    owner_id: 1,
    library_id: null,
    archived: false,
    peer_user_id: null,
    peer_username: null,
    my_role: 'owner',
    member_count: 3,
    last_seq: 5,
    last_read_seq: 3,
    unread_count: 2,
    last_mention_seq: 0,
    has_unread_mention: false,
    last_message_at: '2026-12-14T10:00:00Z',
    last_message_preview: '上一条消息',
    last_sender_id: 2,
    last_sender_name: 'bob',
    created_at: '2026-12-14T09:00:00Z',
    updated_at: '2026-12-14T10:00:00Z',
    ...overrides,
  }
}

function makeMsg(overrides = {}) {
  return {
    id: 'msg_1',
    conversation_id: 'conv_1',
    seq: 1,
    sender_id: 2,
    sender_name: 'bob',
    msg_type: 'text',
    content: '你好',
    payload: {},
    attachment_id: null,
    reply_to: null,
    mention_user_ids: [],
    mention_all: false,
    is_recalled: false,
    recalled_at: null,
    recalled_by: null,
    recalled_by_name: null,
    client_msg_id: null,
    created_at: '2026-12-14T10:00:00Z',
    ...overrides,
  }
}

let createUrlSeq = 0
let createObjectURLSpy
let revokeObjectURLSpy

beforeEach(() => {
  createUrlSeq = 0
  vi.stubGlobal('localStorage', memoryStorage())
  createObjectURLSpy = vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:im-test-${++createUrlSeq}`)
  revokeObjectURLSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})

  listImConversations.mockResolvedValue({
    data: {
      current_user_id: 1,
      items: [makeConv()],
      total_unread_count: 2,
      pending_friend_requests: 1,
    },
  })
  getImConversation.mockResolvedValue({
    data: {
      conversation: makeConv(),
      members: [
        { user_id: 1, username: 'alice', role: 'owner', joined_at: '2026-12-14T09:00:00Z', is_friend: false },
        { user_id: 2, username: 'bob', role: 'member', joined_at: '2026-12-14T09:01:00Z', is_friend: true },
      ],
    },
  })
  listImMessages.mockResolvedValue({
    data: { items: [], has_more: false, recalled_ids: [] },
  })
  markImConversationRead.mockResolvedValue({
    data: {
      conversation_id: 'conv_1',
      last_read_seq: 5,
      unread_count: 0,
      has_unread_mention: false,
      total_unread_count: 0,
    },
  })
  listImFriends.mockResolvedValue({ data: { items: [] } })
  listImFriendRequests.mockResolvedValue({
    data: { incoming: [], outgoing: [], pending_incoming_count: 0 },
  })
  fetchImAttachmentBlob.mockImplementation(async (attId) => new Blob([`bin:${attId}`], { type: 'image/png' }))

  setActivePinia(createPinia())
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('imStore 未登录守卫与初始化角标', () => {
  it('无 token 时 init() 与 syncOnReconnect() 零请求、零定时器', async () => {
    vi.useFakeTimers()
    const store = useImStore()

    await store.init()
    await store.syncOnReconnect()

    expect(listImConversations).not.toHaveBeenCalled()
    expect(listImMessages).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
    expect(store.initialized).toBe(false)
  })

  it('有 token 时 init() 拉取会话并正确计算总角标（含 >99 -> 99+）', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    listImConversations.mockResolvedValueOnce({
      data: {
        current_user_id: 1,
        items: [makeConv({ unread_count: 98 })],
        total_unread_count: 98,
        pending_friend_requests: 3,
      },
    })
    const store = useImStore()

    await store.init()

    expect(store.initialized).toBe(true)
    expect(store.currentUserId).toBe(1)
    expect(store.totalUnreadMessages).toBe(98)
    expect(store.pendingFriendRequests).toBe(3)
    expect(store.totalBadgeCount).toBe(101)
    expect(store.badgeLabel).toBe('99+')
  })
})

describe('imStore 4 类 SSE 事件处理', () => {
  it('im_message_created：已知会话追加去重、未读与 @我 标记、当前激活时自动标已读', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()

    // 预加载 conv_1 消息
    store.messagesByConv.conv_1 = [makeMsg({ id: 'msg_5', seq: 5, client_msg_id: 'c_5' })]

    // 1. 不在 IM 视图时收到他人 @我 消息 -> 追加 + 未读增加 + has_unread_mention = true
    store.setImViewActive(false)
    store.applyEvent({
      type: 'im_message_created',
      conversation_id: 'conv_1',
      message: makeMsg({
        id: 'msg_6',
        seq: 6,
        sender_id: 2,
        sender_name: 'bob',
        content: '@alice 来看下',
        mention_user_ids: [1],
        client_msg_id: 'c_6',
      }),
      conversation_patch: {
        last_seq: 6,
        last_message_at: '2026-12-14T10:05:00Z',
        last_message_preview: '@alice 来看下',
        last_sender_id: 2,
        last_sender_name: 'bob',
      },
    })

    expect(store.messagesByConv.conv_1.map((m) => m.id)).toEqual(['msg_5', 'msg_6'])
    expect(store.conversations[0].unread_count).toBe(3)
    expect(store.conversations[0].has_unread_mention).toBe(true)

    // 重复投递同一 client_msg_id -> 幂等去重
    store.applyEvent({
      type: 'im_message_created',
      conversation_id: 'conv_1',
      message: makeMsg({ id: 'msg_6', seq: 6, sender_id: 2, content: '@alice 来看下', client_msg_id: 'c_6' }),
      conversation_patch: { last_seq: 6, last_message_at: '2026-12-14T10:05:00Z', last_message_preview: '@alice 来看下' },
    })
    expect(store.messagesByConv.conv_1).toHaveLength(2)

    // 2. 在 IM 视图且正打开 conv_1 -> 收到新消息自动标已读
    store.setImViewActive(true)
    store.activeConversationId = 'conv_1'
    store.applyEvent({
      type: 'im_message_created',
      conversation_id: 'conv_1',
      message: makeMsg({ id: 'msg_7', seq: 7, sender_id: 2, content: '补充一句' }),
      conversation_patch: { last_seq: 7, last_message_at: '2026-12-14T10:06:00Z', last_message_preview: '补充一句' },
    })

    expect(markImConversationRead).toHaveBeenCalledWith('conv_1', 7)
    expect(store.conversations[0].unread_count).toBe(0)
  })

  it('im_message_created 遇到未知会话 -> 防抖补拉会话列表且 reset() 清除待发定时器', async () => {
    vi.useFakeTimers()
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()
    listImConversations.mockClear()

    store.applyEvent({
      type: 'im_message_created',
      conversation_id: 'conv_unknown_99',
      message: makeMsg({ id: 'msg_u1', conversation_id: 'conv_unknown_99', seq: 1 }),
      conversation_patch: { last_seq: 1 },
    })
    // 连续触发只合并为 1 次防抖拉取
    store.applyEvent({
      type: 'im_message_created',
      conversation_id: 'conv_unknown_99',
      message: makeMsg({ id: 'msg_u2', conversation_id: 'conv_unknown_99', seq: 2 }),
      conversation_patch: { last_seq: 2 },
    })

    expect(listImConversations).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(300)
    expect(listImConversations).toHaveBeenCalledTimes(1)

    // 再次触发后立刻 reset() -> 零残留定时器
    store.applyEvent({
      type: 'im_message_created',
      conversation_id: 'conv_unknown_100',
      message: makeMsg({ id: 'msg_u3', conversation_id: 'conv_unknown_100', seq: 1 }),
    })
    expect(vi.getTimerCount()).toBe(1)
    store.reset()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('im_message_recalled：写入 recalledIds 墓碑、脱敏子引用、释放附件 URL 且防止旧拉取复活', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()

    const url = await store.getAttachmentObjectUrl('att_img_1')
    expect(url).toBe('blob:im-test-1')

    store.messagesByConv.conv_1 = [
      makeMsg({
        id: 'msg_10',
        seq: 10,
        msg_type: 'image',
        attachment_id: 'att_img_1',
        payload: { attachment_id: 'att_img_1', filename: 'a.png' },
      }),
      makeMsg({
        id: 'msg_11',
        seq: 11,
        content: '回复图片',
        reply_to: {
          id: 'msg_10',
          seq: 10,
          sender_id: 2,
          sender_name: 'bob',
          msg_type: 'image',
          preview: '[图片]',
          is_recalled: false,
        },
      }),
    ]

    store.applyEvent({
      type: 'im_message_recalled',
      conversation_id: 'conv_1',
      message_id: 'msg_10',
      seq: 10,
      recalled_by: 2,
      recalled_by_name: 'bob',
      last_message_preview: 'bob 撤回了一条消息',
    })

    expect(store.recalledIds.has('msg_10')).toBe(true)
    expect(store.messagesByConv.conv_1[0].is_recalled).toBe(true)
    expect(store.messagesByConv.conv_1[0].attachment_id).toBeNull()
    expect(store.messagesByConv.conv_1[1].reply_to.is_recalled).toBe(true)
    expect(store.messagesByConv.conv_1[1].reply_to.preview).toBe('该消息已撤回')
    expect(revokeObjectURLSpy).toHaveBeenCalledWith('blob:im-test-1')
    expect(store.conversations[0].last_message_preview).toBe('bob 撤回了一条消息')

    // 迟到的旧响应不能复活已撤回消息
    listImMessages.mockResolvedValueOnce({
      data: {
        items: [makeMsg({ id: 'msg_10', seq: 10, content: '旧正文', is_recalled: false })],
        has_more: false,
        recalled_ids: [],
      },
    })
    await store.loadMessages('conv_1')
    const merged = store.messagesByConv.conv_1.find((m) => m.id === 'msg_10')
    expect(merged.is_recalled).toBe(true)
    expect(merged.content).toBe('')
  })

  it('im_conversation_updated：read_synced 精确同步；member_removed 区分自己被踢 vs 他人离开', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()
    store.activeConversationId = 'conv_1'
    listImConversations.mockClear()

    // 1. read_synced 精确同步，不触发冗余全量拉取
    store.applyEvent({
      type: 'im_conversation_updated',
      action: 'read_synced',
      conversation_id: 'conv_1',
      last_read_seq: 5,
      unread_count: 0,
      has_unread_mention: false,
    })
    expect(store.conversations[0].last_read_seq).toBe(5)
    expect(store.conversations[0].unread_count).toBe(0)
    expect(store.conversations[0].has_unread_mention).toBe(false)
    expect(listImConversations).not.toHaveBeenCalled()

    // 2. 他人退群 -> 保留会话并刷新详情
    store.applyEvent({
      type: 'im_conversation_updated',
      action: 'member_removed',
      conversation_id: 'conv_1',
      removed_user_id: 2,
    })
    expect(store.conversations).toHaveLength(1)
    expect(store.activeConversationId).toBe('conv_1')
    expect(getImConversation).toHaveBeenCalledWith('conv_1')

    // 3. 自己被踢/退群 -> 移除会话并清空 activeConversationId
    store.applyEvent({
      type: 'im_conversation_updated',
      action: 'member_removed',
      conversation_id: 'conv_1',
      removed_user_id: 1,
    })
    expect(store.conversations).toHaveLength(0)
    expect(store.activeConversationId).toBe('')
  })

  it('im_friend_event 触发好友申请与好友列表同步', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    listImFriendRequests.mockResolvedValueOnce({
      data: {
        incoming: [{ id: 'fr_1', from_user_id: 3, from_username: 'carol', status: 'pending', note: 'hi' }],
        outgoing: [],
        pending_incoming_count: 1,
      },
    })
    const store = useImStore()
    await store.init()

    store.applyEvent({
      type: 'im_friend_event',
      action: 'request_received',
      request_id: 'fr_1',
      user_id: 3,
      username: 'carol',
    })

    await vi.waitFor(() => {
      expect(listImFriendRequests).toHaveBeenCalled()
    })
    expect(store.incomingRequests).toHaveLength(1)
    expect(store.pendingFriendRequests).toBe(1)
  })
})

describe('imStore 60-LRU objectURL 缓存、重连补偿与 reset()', () => {
  it('60-LRU 命中刷新顺序，第 61 个淘汰最久未使用并调 URL.revokeObjectURL；reset() 全部释放', async () => {
    const store = useImStore()

    for (let i = 1; i <= 60; i += 1) {
      await store.getAttachmentObjectUrl(`att_${i}`)
    }
    expect(revokeObjectURLSpy).not.toHaveBeenCalled()

    // 再次访问 att_1 使其成为最近使用 -> 接下来最久未使用的是 att_2
    const cachedFirst = await store.getAttachmentObjectUrl('att_1')
    expect(cachedFirst).toBe('blob:im-test-1')
    expect(fetchImAttachmentBlob).toHaveBeenCalledTimes(60)

    // 插入第 61 个 -> 应淘汰 att_2（对应 blob:im-test-2）
    await store.getAttachmentObjectUrl('att_61')
    expect(revokeObjectURLSpy).toHaveBeenCalledTimes(1)
    expect(revokeObjectURLSpy).toHaveBeenCalledWith('blob:im-test-2')

    // reset() 释放剩余全部 60 个 URL
    store.reset()
    expect(revokeObjectURLSpy).toHaveBeenCalledTimes(61)
    expect(Object.keys(store.objectUrls)).toHaveLength(0)
  })

  it('syncOnReconnect() 拉会话 + 对活跃会话按 after_seq 增量拉取并合并 recalled_ids', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()

    store.activeConversationId = 'conv_1'
    store.messagesByConv.conv_1 = [
      makeMsg({ id: 'msg_4', seq: 4, content: '旧4' }),
      makeMsg({ id: 'msg_5', seq: 5, content: '旧5' }),
    ]

    listImMessages.mockResolvedValueOnce({
      data: {
        items: [makeMsg({ id: 'msg_6', seq: 6, content: '断线期间新消息' })],
        has_more: false,
        recalled_ids: ['msg_4'],
      },
    })

    await store.syncOnReconnect()

    expect(listImMessages).toHaveBeenCalledWith('conv_1', { after_seq: 5, limit: 30 })
    const msgs = store.messagesByConv.conv_1
    expect(msgs.map((m) => m.id)).toEqual(['msg_4', 'msg_5', 'msg_6'])
    expect(msgs[0].is_recalled).toBe(true)
    expect(store.recalledIds.has('msg_4')).toBe(true)
  })

  it('/api/v1/im/* 请求不注入 X-Library-Id，且 fetchImAttachmentBlob 解析 Blob 错误体中的 detail', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    setActiveLibraryId('lib_should_not_leak')

    let capturedConfig = null
    const origAdapter = apiClient.defaults.adapter
    apiClient.defaults.adapter = async (config) => {
      capturedConfig = config
      return { data: { items: [] }, status: 200, statusText: 'OK', headers: {}, config }
    }
    try {
      await apiClient.get('/api/v1/im/conversations')
      const headers = capturedConfig?.headers
      const libHeader = typeof headers?.get === 'function' ? headers.get('X-Library-Id') : headers?.['X-Library-Id']
      expect(libHeader).toBeUndefined()
    } finally {
      apiClient.defaults.adapter = origAdapter
      setActiveLibraryId('')
    }

    // 验证真实的 fetchImAttachmentBlob Blob 错误解析逻辑
    const realIm = await vi.importActual('../api/im.js')
    const origAdapter2 = apiClient.defaults.adapter
    apiClient.defaults.adapter = async (config) => {
      const err = new Error('Request failed with status code 404')
      err.config = config
      err.response = {
        status: 404,
        data: {
          text: async () => JSON.stringify({ detail: '[E-IM-010] 附件不存在' }),
        },
      }
      throw err
    }
    try {
      await expect(realIm.fetchImAttachmentBlob('att_missing')).rejects.toMatchObject({
        response: { data: { detail: '[E-IM-010] 附件不存在' } },
      })
    } finally {
      apiClient.defaults.adapter = origAdapter2
    }
  })
})

describe('chatStore SSE 接线（hasConnectedOnce 防双拉）与 authStore 登出清态', () => {
  class FakeEventSource {
    static instances = []
    constructor(url) {
      this.url = url
      this.closed = false
      this.onopen = null
      this.onmessage = null
      this.onerror = null
      FakeEventSource.instances.push(this)
    }
    close() { this.closed = true }
  }

  it('首连不双拉 syncOnReconnect，断线重连后触发补偿，且转发 4 类 im_* SSE 事件；登出清态', async () => {
    vi.useFakeTimers()
    FakeEventSource.instances = []
    vi.stubGlobal('EventSource', FakeEventSource)
    localStorage.setItem('ai_tutor_token', 'jwt-1')

    const origAdapter = apiClient.defaults.adapter
    apiClient.defaults.adapter = async (config) => ({
      data: config.url === '/api/health' ? { status: 'ok', boot_id: 'b1' } : {},
      status: 200,
      statusText: 'OK',
      headers: {},
      config,
    })

    try {
      const { useChatStore } = await import('./chatStore.js')
      const { useAuthStore } = await import('./authStore.js')
      const chatStore = useChatStore()
      const imStore = useImStore()
      const authStore = useAuthStore()

      await chatStore.init()
      expect(listImConversations).toHaveBeenCalledTimes(1)
      expect(FakeEventSource.instances).toHaveLength(1)

      // 首连 onopen：不重复拉会话
      FakeEventSource.instances[0].onopen()
      await vi.advanceTimersByTimeAsync(0)
      expect(listImConversations).toHaveBeenCalledTimes(1)

      // 转发 im_conversation_updated (read_synced)
      FakeEventSource.instances[0].onmessage({
        data: JSON.stringify({
          type: 'im_conversation_updated',
          action: 'read_synced',
          conversation_id: 'conv_1',
          last_read_seq: 5,
          unread_count: 0,
          has_unread_mention: false,
        }),
      })
      expect(imStore.conversations[0].unread_count).toBe(0)

      // 断线 -> 5s 后重连 -> 第二次 onopen 触发 syncOnReconnect()
      FakeEventSource.instances[0].onerror()
      await vi.advanceTimersByTimeAsync(5000)
      expect(FakeEventSource.instances).toHaveLength(2)
      FakeEventSource.instances[1].onopen()
      await vi.advanceTimersByTimeAsync(0)
      expect(listImConversations).toHaveBeenCalledTimes(2)

      // 缓存一个附件 URL 后登出 -> 必须 reset() 并 revokeObjectURL
      await imStore.getAttachmentObjectUrl('att_logout_test')
      authStore.logout()
      expect(imStore.conversations).toEqual([])
      expect(imStore.initialized).toBe(false)
      expect(revokeObjectURLSpy).toHaveBeenCalledWith('blob:im-test-1')

      chatStore.dispose()
    } finally {
      apiClient.defaults.adapter = origAdapter
    }
  })
})

describe('Code Review 回归：防误标已读、竞态收敛与单向用户同步', () => {
  function deferred() {
    let resolve, reject
    const promise = new Promise((res, rej) => { resolve = res; reject = rej })
    return { promise, resolve, reject }
  }

  it('Req 1: 停留在 contacts Tab 或页面隐藏时收到新消息不误标已读；切回 messages Tab 时才标已读', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()

    store.activeConversationId = 'conv_1'
    store.setActiveTab('contacts')
    store.setImViewActive(true)
    expect(markImConversationRead).not.toHaveBeenCalled()

    // 1. 停在 contacts Tab 时收到新消息 -> 不调用 markRead，未读累加
    store.applyEvent({
      type: 'im_message_created',
      conversation_id: 'conv_1',
      message: makeMsg({ id: 'msg_c6', seq: 6, sender_id: 2, content: '你在吗', mention_user_ids: [1] }),
      conversation_patch: { last_seq: 6, last_message_at: '2026-12-14T10:10:00Z', last_message_preview: '你在吗' },
    })
    expect(markImConversationRead).not.toHaveBeenCalled()
    expect(store.conversations[0].unread_count).toBe(3)
    expect(store.conversations[0].has_unread_mention).toBe(true)

    // 2. 切回 messages Tab 但页面 hidden -> 仍不误标已读
    const visSpy = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    try {
      store.setActiveTab('messages')
      expect(markImConversationRead).not.toHaveBeenCalled()
      store.applyEvent({
        type: 'im_message_created',
        conversation_id: 'conv_1',
        message: makeMsg({ id: 'msg_c7', seq: 7, sender_id: 2, content: '后台消息' }),
        conversation_patch: { last_seq: 7, last_message_at: '2026-12-14T10:11:00Z', last_message_preview: '后台消息' },
      })
      expect(markImConversationRead).not.toHaveBeenCalled()
      expect(store.conversations[0].unread_count).toBe(4)
    } finally {
      visSpy.mockRestore()
    }

    // 3. 页面恢复可见并切换回 messages Tab -> 自动标记已读
    store.setActiveTab('contacts')
    store.setActiveTab('messages')
    expect(markImConversationRead).toHaveBeenCalledWith('conv_1', 7)
    expect(store.conversations[0].unread_count).toBe(0)
  })

  it('Req 2a: 乱序旧 read_synced 被忽略；有效 read_synced 单调合并本地新到消息未读数', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()

    // 当前 last_seq=6, last_read_seq=4, last_mention_seq=6
    store.conversations[0].last_seq = 6
    store.conversations[0].last_read_seq = 4
    store.conversations[0].unread_count = 2
    store.conversations[0].last_mention_seq = 6
    store.conversations[0].has_unread_mention = true

    // 旧游标 read_synced (last_read_seq=3 < 4) -> 整条忽略
    store.applyEvent({
      type: 'im_conversation_updated',
      action: 'read_synced',
      conversation_id: 'conv_1',
      last_read_seq: 3,
      unread_count: 0,
      has_unread_mention: false,
    })
    expect(store.conversations[0].last_read_seq).toBe(4)
    expect(store.conversations[0].unread_count).toBe(2)
    expect(store.conversations[0].has_unread_mention).toBe(true)

    // 新游标 read_synced (last_read_seq=5, ev.unread_count=0)，但本地已通过 SSE 收到 seq=6 (含 @我)
    store.applyEvent({
      type: 'im_conversation_updated',
      action: 'read_synced',
      conversation_id: 'conv_1',
      last_read_seq: 5,
      unread_count: 0,
      has_unread_mention: false,
    })
    expect(store.conversations[0].last_read_seq).toBe(5)
    expect(store.conversations[0].unread_count).toBe(1)
    expect(store.conversations[0].has_unread_mention).toBe(true)
  })

  it('Req 2b: loadMessages(replace) 保留并发新到 SSE 消息，且旧会话加载不提前关闭 loadingMessages', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()

    const d1 = deferred()
    const d2 = deferred()
    listImMessages.mockReturnValueOnce(d1.promise).mockReturnValueOnce(d2.promise)

    // 先触发 conv_1 加载，期间 SSE 推入 seq=10
    const p1 = store.loadMessages('conv_1')
    store.messagesByConv.conv_1 = [makeMsg({ id: 'msg_10', seq: 10, content: '并发新消息' })]
    // 紧接着切到 conv_2 发起第二次加载
    const p2 = store.loadMessages('conv_2')
    expect(store.loadingMessages).toBe(true)

    // conv_1 旧请求先返回 (只含 seq=1..5) -> 保留 seq=10 且不误关 conv_2 的 loadingMessages
    d1.resolve({ data: { items: [makeMsg({ id: 'msg_5', seq: 5, content: '历史5' })], has_more: false, recalled_ids: [] } })
    await p1
    expect(store.messagesByConv.conv_1.map((m) => m.id)).toEqual(['msg_5', 'msg_10'])
    expect(store.loadingMessages).toBe(true)

    d2.resolve({ data: { items: [], has_more: false, recalled_ids: [] } })
    await p2
    expect(store.loadingMessages).toBe(false)
  })

  it('Req 2c: 过期的 fetchConversations 不覆盖新建会话也不清空 activeConversationId', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const store = useImStore()
    await store.init()

    const staleList = deferred()
    listImConversations.mockReturnValueOnce(staleList.promise)
    const stalePromise = store.fetchConversations()

    // 期间新建并选中 DM 会话 conv_dm_new
    const dmConv = makeConv({ id: 'conv_dm_new', type: 'dm', display_name: 'carol', unread_count: 0, last_seq: 0, last_read_seq: 0 })
    openImDm.mockResolvedValueOnce({ data: { conversation: dmConv } })
    getImConversation.mockResolvedValueOnce({ data: { conversation: dmConv, members: [] } })
    await store.openDmAndSelect({ target_user_id: 3 })
    expect(store.activeConversationId).toBe('conv_dm_new')

    // 过期列表返回（不含 conv_dm_new）-> 不得擦除新会话与 activeConversationId
    staleList.resolve({
      data: {
        current_user_id: 1,
        items: [makeConv()],
        total_unread_count: 2,
        pending_friend_requests: 0,
      },
    })
    await stalePromise

    expect(store.activeConversationId).toBe('conv_dm_new')
    expect(store.conversations.some((c) => c.id === 'conv_dm_new')).toBe(true)
  })

  it('Req 4 & Opt 5: authStore.setUser 单向同步 currentUserId；删会话释放附件 URL；撤回最新消息更新预览', async () => {
    localStorage.setItem('ai_tutor_token', 'jwt-1')
    const { useAuthStore } = await import('./authStore.js')
    const authStore = useAuthStore()
    const store = useImStore()

    authStore.setUser({ id: 42, username: 'neo' })
    expect(store.currentUserId).toBe(42)

    await store.init()
    const url = await store.getAttachmentObjectUrl('att_conv_del')
    expect(url).toBe('blob:im-test-1')

    store.messagesByConv.conv_1 = [
      makeMsg({
        id: 'msg_5',
        seq: 5,
        sender_id: 1,
        sender_name: 'alice',
        msg_type: 'image',
        attachment_id: 'att_conv_del',
        payload: { attachment_id: 'att_conv_del' },
      }),
    ]
    recallImMessage.mockResolvedValueOnce({
      data: {
        message: {
          ...store.messagesByConv.conv_1[0],
          is_recalled: true,
          content: '',
          payload: {},
          attachment_id: null,
          recalled_by: 1,
          recalled_by_name: 'alice',
        },
      },
    })
    await store.recallMessage('msg_5')
    expect(store.conversations[0].last_message_preview).toBe('alice 撤回了一条消息')

    // 再缓存一条该会话内的图片附件并触发 deleted -> 释放 objectURL
    const url2 = await store.getAttachmentObjectUrl('att_conv_del_2')
    store.messagesByConv.conv_1.push(
      makeMsg({ id: 'msg_6', seq: 6, msg_type: 'image', attachment_id: 'att_conv_del_2', payload: { attachment_id: 'att_conv_del_2' } }),
    )
    store.applyEvent({
      type: 'im_conversation_updated',
      action: 'deleted',
      conversation_id: 'conv_1',
    })
    expect(revokeObjectURLSpy).toHaveBeenCalledWith(url2)
  })
})


