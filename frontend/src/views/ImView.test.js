/**
 * ImView + 子组件集成单测（原生 createApp + jsdom，无 @vue/test-utils）：
 *   - 会话切换清未读 + 纯 {{}} 渲染防 XSS
 *   - 文本发送、引用回复、撤回（含子消息引用动态脱敏）
 *   - 群聊 @ 成员浮层选择器带 mention_user_ids 发送
 *   - 已归档 library_group 只读横条与输入区禁用
 *   - 通讯录内联陌生人隐私开关即时保存
 *   - 陌生人 403 [E-IM-003] 展示 blocked_users 与一键发送好友申请
 *   - 5 类消息（含鉴权 Blob 图片/文件下载、library_card / node_card 渲染与点击事件）
 *   - ActivityBar 消息角标 + LibraryCollabModal「进入协作群聊」入口
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../api/index.js', () => ({
  sendMessageStream: vi.fn(() => ({ abort: vi.fn() })),
  apiClient: {
    get: vi.fn(() => Promise.resolve({ data: {} })),
    post: vi.fn(() => Promise.resolve({ data: {} })),
    put: vi.fn(() => Promise.resolve({ data: {} })),
    patch: vi.fn(() => Promise.resolve({ data: {} })),
    delete: vi.fn(() => Promise.resolve({ data: {} })),
  },
}))

vi.mock('../api/im.js', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    searchImUsers: vi.fn(),
    getImSettings: vi.fn(),
    updateImSettings: vi.fn(),
    listImFriends: vi.fn(),
    listImFriendRequests: vi.fn(),
    sendImFriendRequest: vi.fn(),
    acceptImFriendRequest: vi.fn(),
    rejectImFriendRequest: vi.fn(),
    deleteImFriend: vi.fn(),
    listImConversations: vi.fn(),
    openImDm: vi.fn(),
    createImGroup: vi.fn(),
    openImLibraryGroup: vi.fn(),
    getImConversation: vi.fn(),
    renameImGroup: vi.fn(),
    addImGroupMembers: vi.fn(),
    removeImGroupMember: vi.fn(),
    dissolveImGroup: vi.fn(),
    listImMessages: vi.fn(),
    sendImMessage: vi.fn(),
    markImConversationRead: vi.fn(),
    recallImMessage: vi.fn(),
    uploadImAttachment: vi.fn(),
    fetchImAttachmentBlob: vi.fn(),
    searchLibraryNodesForCard: vi.fn(),
  }
})

vi.mock('../api/libraries.js', () => ({
  listLibraries: vi.fn(() => Promise.resolve({ data: { items: [] } })),
  listPlazaLibraries: vi.fn(() => Promise.resolve({ data: { items: [] } })),
  listLibraryMembers: vi.fn(() => Promise.resolve({ data: { owner: { user_id: 1, username: 'alice' }, members: [] } })),
  listLibraryInvites: vi.fn(() => Promise.resolve({ data: { invites: [] } })),
  getLibraryLineage: vi.fn(() => Promise.resolve({ data: {} })),
  addLibraryMember: vi.fn(),
  updateLibraryMemberRole: vi.fn(),
  removeLibraryMember: vi.fn(),
  createLibraryInvite: vi.fn(),
  revokeLibraryInvite: vi.fn(),
  acceptLibraryInvite: vi.fn(),
  forkLibrary: vi.fn(),
  makeIdempotencyKey: vi.fn(() => 'idem_1'),
}))

vi.mock('../utils/feedback.js', () => ({
  notifySuccess: vi.fn(),
  notifyError: vi.fn(),
  notifyInfo: vi.fn(),
  notifyWarning: vi.fn(),
  confirmAction: vi.fn(() => true),
}))

import {
  searchImUsers,
  getImSettings,
  updateImSettings,
  listImFriends,
  listImFriendRequests,
  sendImFriendRequest,
  listImConversations,
  openImDm,
  getImConversation,
  renameImGroup,
  listImMessages,
  sendImMessage,
  markImConversationRead,
  recallImMessage,
  fetchImAttachmentBlob,
  searchLibraryNodesForCard,
} from '../api/im.js'
import { useImStore } from '../stores/imStore.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import ImView from './ImView.vue'
import ActivityBar from '../components/ActivityBar.vue'
import LibraryCollabModal from '../components/LibraryCollabModal.vue'

function memoryStorage() {
  const m = new Map()
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)) },
    removeItem: (k) => { m.delete(k) },
    clear: () => { m.clear() },
  }
}

const flush = async (n = 8) => {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

const CONV_GROUP = {
  id: 'conv_grp_1',
  type: 'group',
  name: '算法冲刺群',
  display_name: '算法冲刺群',
  owner_id: 1,
  library_id: null,
  archived: false,
  my_role: 'owner',
  member_count: 2,
  last_seq: 4,
  last_read_seq: 2,
  unread_count: 2,
  last_mention_seq: 4,
  has_unread_mention: true,
  last_message_at: '2026-12-14T10:00:00Z',
  last_message_preview: '@alice 请看笔记',
  last_sender_id: 2,
  last_sender_name: 'bob',
  created_at: '2026-12-14T09:00:00Z',
  updated_at: '2026-12-14T10:00:00Z',
}

const CONV_ARCHIVED = {
  id: 'conv_lib_arch',
  type: 'library_group',
  name: '已删课程库',
  display_name: '已删课程库',
  owner_id: 1,
  library_id: 'lib_deleted_1',
  archived: true,
  my_role: 'owner',
  member_count: 2,
  last_seq: 1,
  last_read_seq: 1,
  unread_count: 0,
  last_mention_seq: 0,
  has_unread_mention: false,
  last_message_at: '2026-12-13T10:00:00Z',
  last_message_preview: '历史记录',
  last_sender_id: 1,
  last_sender_name: 'alice',
  created_at: '2026-12-13T09:00:00Z',
  updated_at: '2026-12-13T10:00:00Z',
}

const GROUP_MEMBERS = [
  { user_id: 1, username: 'alice', role: 'owner', joined_at: '2026-12-14T09:00:00Z', is_friend: false },
  { user_id: 2, username: 'bob', role: 'member', joined_at: '2026-12-14T09:01:00Z', is_friend: true },
]

const GROUP_MESSAGES = [
  {
    id: 'msg_1',
    conversation_id: 'conv_grp_1',
    seq: 1,
    sender_id: 2,
    sender_name: 'bob',
    msg_type: 'text',
    content: '<img src=x onerror=alert(1)> 普通文本',
    payload: {},
    attachment_id: null,
    reply_to: null,
    mention_user_ids: [],
    mention_all: false,
    is_recalled: false,
    created_at: new Date().toISOString(),
  },
  {
    id: 'msg_2',
    conversation_id: 'conv_grp_1',
    seq: 2,
    sender_id: 1,
    sender_name: 'alice',
    msg_type: 'image',
    content: '架构草图',
    payload: { attachment_id: 'att_img_9', filename: 'arch.png', mime_type: 'image/png', size_bytes: 1024, width: 100, height: 100 },
    attachment_id: 'att_img_9',
    reply_to: null,
    mention_user_ids: [],
    mention_all: false,
    is_recalled: false,
    created_at: new Date().toISOString(),
  },
  {
    id: 'msg_3',
    conversation_id: 'conv_grp_1',
    seq: 3,
    sender_id: 2,
    sender_name: 'bob',
    msg_type: 'library_card',
    content: '推荐这个公开库',
    payload: {
      library_id: 'lib_pub_1',
      name: '数据结构精讲',
      subject: '数据结构',
      subjects: ['数据结构', '算法', '图论', '动态规划'],
      description: '完整树与图讲义',
      visibility: 'public',
      owner_username: 'teacher_li',
      node_count: 20,
      doc_count: 4,
      question_count: 30,
      fork_count: 9,
    },
    attachment_id: null,
    reply_to: null,
    mention_user_ids: [],
    mention_all: false,
    is_recalled: false,
    created_at: new Date().toISOString(),
  },
  {
    id: 'msg_4',
    conversation_id: 'conv_grp_1',
    seq: 4,
    sender_id: 2,
    sender_name: 'bob',
    msg_type: 'node_card',
    content: '',
    payload: {
      library_id: 'lib_pub_1',
      library_name: '数据结构精讲',
      visibility: 'public',
      node_id: 'n_avl',
      node_name: 'AVL 平衡二叉树',
      subject: '数据结构',
      summary: '任意节点左右子树高度差不超过 1',
      section_count: 3,
    },
    attachment_id: null,
    reply_to: null,
    mention_user_ids: [1],
    mention_all: false,
    is_recalled: false,
    created_at: new Date().toISOString(),
  },
  {
    id: 'msg_5',
    conversation_id: 'conv_grp_1',
    seq: 5,
    sender_id: 2,
    sender_name: 'bob',
    msg_type: 'file',
    content: '',
    payload: { attachment_id: 'att_file_5', filename: 'notes.pdf', mime_type: 'application/pdf', size_bytes: 2048 },
    attachment_id: 'att_file_5',
    reply_to: null,
    mention_user_ids: [],
    mention_all: false,
    is_recalled: false,
    created_at: new Date().toISOString(),
  },
]

let mounted
let urlSeq = 0

function mountComponent(Comp, props = {}) {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const pinia = createPinia()
  setActivePinia(pinia)
  const app = createApp({
    render: () => h(Comp, props),
  })
  app.use(pinia)
  app.directive('click-outside', {})
  app.mount(host)
  return {
    host,
    pinia,
    destroy() {
      app.unmount()
      host.remove()
    },
  }
}

beforeEach(() => {
  urlSeq = 0
  vi.stubGlobal('localStorage', memoryStorage())
  localStorage.setItem('ai_tutor_token', 'jwt-test')
  localStorage.setItem('ai_tutor_user', JSON.stringify({ id: 1, username: 'alice' }))
  vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:im-view-${++urlSeq}`)
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})

  listImConversations.mockResolvedValue({
    data: {
      current_user_id: 1,
      items: [{ ...CONV_GROUP }, { ...CONV_ARCHIVED }],
      total_unread_count: 2,
      pending_friend_requests: 1,
    },
  })
  getImConversation.mockImplementation(async (cid) => ({
    data: {
      conversation: cid === CONV_ARCHIVED.id ? { ...CONV_ARCHIVED } : { ...CONV_GROUP },
      members: GROUP_MEMBERS,
    },
  }))
  listImMessages.mockImplementation(async (cid) => ({
    data: {
      items: cid === CONV_ARCHIVED.id ? [] : GROUP_MESSAGES.map((m) => ({ ...m })),
      has_more: false,
      recalled_ids: [],
    },
  }))
  markImConversationRead.mockResolvedValue({
    data: {
      conversation_id: 'conv_grp_1',
      last_read_seq: 4,
      unread_count: 0,
      has_unread_mention: false,
      total_unread_count: 0,
    },
  })
  sendImMessage.mockImplementation(async (cid, payload) => ({
    data: {
      message: {
        id: 'msg_sent_new',
        conversation_id: cid,
        seq: 6,
        sender_id: 1,
        sender_name: 'alice',
        msg_type: payload.msg_type || 'text',
        content: payload.content || '',
        payload: {},
        attachment_id: null,
        reply_to: payload.reply_to_id
          ? { id: payload.reply_to_id, seq: 1, sender_id: 2, sender_name: 'bob', msg_type: 'text', preview: '原文', is_recalled: false }
          : null,
        mention_user_ids: payload.mention_user_ids || [],
        mention_all: Boolean(payload.mention_all),
        is_recalled: false,
        client_msg_id: payload.client_msg_id,
        created_at: new Date().toISOString(),
      },
    },
  }))
  recallImMessage.mockResolvedValue({
    data: {
      message: {
        id: 'msg_1',
        conversation_id: 'conv_grp_1',
        seq: 1,
        sender_id: 2,
        sender_name: 'bob',
        msg_type: 'text',
        content: '',
        payload: {},
        attachment_id: null,
        is_recalled: true,
        recalled_by: 1,
        recalled_by_name: 'alice',
        recalled_at: new Date().toISOString(),
      },
    },
  })
  fetchImAttachmentBlob.mockResolvedValue(new Blob(['img-bytes'], { type: 'image/png' }))
  listImFriends.mockResolvedValue({ data: { items: [] } })
  listImFriendRequests.mockResolvedValue({
    data: { incoming: [], outgoing: [], pending_incoming_count: 0 },
  })
  getImSettings.mockResolvedValue({
    data: { user_id: 1, allow_stranger_dm: true, allow_stranger_group_invite: true },
  })
  updateImSettings.mockImplementation(async (patch) => ({
    data: {
      user_id: 1,
      allow_stranger_dm: patch.allow_stranger_dm ?? true,
      allow_stranger_group_invite: patch.allow_stranger_group_invite ?? true,
    },
  }))
  searchImUsers.mockResolvedValue({
    data: {
      items: [
        {
          user_id: 9,
          username: 'strict_user',
          is_friend: false,
          pending_request_direction: null,
          pending_request_id: null,
          allow_stranger_dm: false,
          allow_stranger_group_invite: false,
        },
      ],
    },
  })
  sendImFriendRequest.mockResolvedValue({
    data: {
      auto_accepted: false,
      request: { id: 'fr_new', from_user_id: 1, to_user_id: 9, status: 'pending' },
      friend: null,
    },
  })
})

afterEach(() => {
  if (mounted) {
    mounted.destroy()
    mounted = null
  }
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('ImView 会话、消息、防 XSS、引用/撤回与 @ 提及', () => {
  it('切换会话清未读、纯文本防 XSS 渲染、图片经 Blob 加载、卡片点击向外 emit', async () => {
    const onOpenLibraryCard = vi.fn()
    const onOpenNodeCard = vi.fn()
    mounted = mountComponent(ImView, { onOpenLibraryCard, onOpenNodeCard })
    await flush()

    // 侧栏显示未读与 [有人@我]
    expect(mounted.host.textContent).toContain('算法冲刺群')
    expect(mounted.host.textContent).toContain('[有人@我]')

    // 点击进入会话 -> 清未读
    const convBtn = [...mounted.host.querySelectorAll('.im-conv-item')].find((b) =>
      b.textContent.includes('算法冲刺群'),
    )
    convBtn.click()
    await flush()

    expect(markImConversationRead).toHaveBeenCalledWith('conv_grp_1', 4)
    // XSS payload 被渲染为纯文本，不会注入恶意 <img>
    expect(mounted.host.textContent).toContain('<img src=x onerror=alert(1)> 普通文本')
    expect(mounted.host.querySelector('img[src="x"]')).toBeNull()

    // 图片经 fetchImAttachmentBlob + objectURL 渲染（绝非裸 /api/ URL）
    expect(fetchImAttachmentBlob).toHaveBeenCalledWith('att_img_9')
    const thumb = mounted.host.querySelector('.im-img-thumb')
    expect(thumb).toBeTruthy()
    expect(thumb.getAttribute('src')).toMatch(/^blob:im-view-/)

    // 文件下载走安全 Blob
    const dlBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.trim() === '下载',
    )
    expect(dlBtn).toBeTruthy()
    dlBtn.click()
    await flush()
    expect(fetchImAttachmentBlob).toHaveBeenCalledWith('att_file_5', { download: true })

    // 点击知识库卡片 & 知识点卡片 -> emit 对应 payload
    const cards = [...mounted.host.querySelectorAll('.im-share-card')]
    expect(cards).toHaveLength(2)
    cards[0].click()
    cards[1].click()
    expect(onOpenLibraryCard).toHaveBeenCalledWith(expect.objectContaining({ library_id: 'lib_pub_1', name: '数据结构精讲' }))
    expect(onOpenNodeCard).toHaveBeenCalledWith(expect.objectContaining({ library_id: 'lib_pub_1', node_id: 'n_avl' }))
  })

  it('群聊 @ 成员选择器带 mention_user_ids 发送，引用与撤回完整生效', async () => {
    mounted = mountComponent(ImView)
    await flush()

    const convBtn = [...mounted.host.querySelectorAll('.im-conv-item')].find((b) =>
      b.textContent.includes('算法冲刺群'),
    )
    convBtn.click()
    await flush()

    // 点击引用第一条消息
    const replyBtn = mounted.host.querySelector('button[aria-label="引用回复"]')
    expect(replyBtn).toBeTruthy()
    replyBtn.click()
    await flush()
    expect(mounted.host.textContent).toContain('回复 bob')

    // 点击工具栏 @成员 按钮 -> 选中 bob
    const atBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('@成员'),
    )
    atBtn.click()
    await flush()
    const bobOpt = [...mounted.host.querySelectorAll('[role="option"]')].find((b) =>
      b.textContent.includes('bob'),
    )
    expect(bobOpt).toBeTruthy()
    bobOpt.click()
    await flush()

    // 输入正文并发送
    const textarea = mounted.host.querySelector('textarea[aria-label="消息输入框"]')
    textarea.value = '@bob 看一下这个推导'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    const sendBtn = mounted.host.querySelector('.im-send-btn')
    sendBtn.click()
    await flush()

    expect(sendImMessage).toHaveBeenCalledWith(
      'conv_grp_1',
      expect.objectContaining({
        msg_type: 'text',
        content: '@bob 看一下这个推导',
        reply_to_id: 'msg_1',
        mention_user_ids: [2],
        mention_all: false,
      }),
    )

    // 撤回 msg_1（群主权限）-> 展示已撤回灰字条
    const recallBtn = mounted.host.querySelector('button[aria-label="撤回消息"]')
    expect(recallBtn).toBeTruthy()
    recallBtn.click()
    await flush()
    expect(recallImMessage).toHaveBeenCalledWith('msg_1')
    expect(mounted.host.textContent).toContain('你撤回了一条消息')
  })

  it('已归档 library_group 展示只读横条并禁用输入区', async () => {
    mounted = mountComponent(ImView)
    await flush()

    const archBtn = [...mounted.host.querySelectorAll('.im-conv-item')].find((b) =>
      b.textContent.includes('已删课程库'),
    )
    archBtn.click()
    await flush()

    expect(mounted.host.textContent).toContain('已归档为只读历史')
    const textarea = mounted.host.querySelector('textarea[aria-label="消息输入框"]')
    expect(textarea.disabled).toBe(true)
    const sendBtn = mounted.host.querySelector('.im-send-btn')
    expect(sendBtn.disabled).toBe(true)
  })
})

describe('ImContactsPane 内联隐私开关与 403 [E-IM-003] 一键加好友', () => {
  it('内联陌生人隐私开关即时保存；新建私聊遇 403 [E-IM-003] 展示 blocked_users 一键发申请', async () => {
    mounted = mountComponent(ImView)
    await flush()

    // 切换到「通讯录」Tab
    const contactsTab = [...mounted.host.querySelectorAll('[role="tab"]')].find((t) =>
      t.textContent.includes('通讯录'),
    )
    contactsTab.click()
    await flush()

    // 两个内联开关直接存在（无需打开弹窗）
    const dmSwitch = mounted.host.querySelector('button[role="switch"][aria-label="允许陌生人直接私聊"]')
    const grpSwitch = mounted.host.querySelector('button[role="switch"][aria-label="允许陌生人拉我进群"]')
    expect(dmSwitch).toBeTruthy()
    expect(grpSwitch).toBeTruthy()
    expect(dmSwitch.getAttribute('aria-checked')).toBe('true')

    dmSwitch.click()
    await flush()
    expect(updateImSettings).toHaveBeenCalledWith({ allow_stranger_dm: false })
    expect(dmSwitch.getAttribute('aria-checked')).toBe('false')

    // 打开「发起私聊」弹窗并触发 403 [E-IM-003] + blocked_users
    openImDm.mockRejectedValueOnce({
      response: {
        status: 403,
        data: {
          detail: '[E-IM-003] 用户 strict_user 已关闭陌生人私聊',
          blocked_users: [{ user_id: 9, username: 'strict_user' }],
        },
      },
    })

    const newDmBtn = mounted.host.querySelector('button[aria-label="发起私聊或创建群聊"]')
    newDmBtn.click()
    await flush()

    const dialog = mounted.host.querySelector('.im-dialog')
    const searchInput = dialog.querySelector('input[aria-label="搜索用户名"]')
    searchInput.value = 'strict_user'
    searchInput.dispatchEvent(new Event('input', { bubbles: true }))
    searchInput.closest('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await flush()

    const candBtn = [...dialog.querySelectorAll('.im-cand-row')].find((b) =>
      b.textContent.includes('strict_user'),
    )
    candBtn.click()
    await flush()

    const submitBtn = [...dialog.querySelectorAll('button')].find((b) =>
      b.textContent.trim() === '进入私聊',
    )
    submitBtn.click()
    await flush()

    expect(dialog.textContent).toContain('[E-IM-003]')
    const quickReqBtn = [...dialog.querySelectorAll('button')].find((b) =>
      b.textContent.includes('发送好友申请'),
    )
    expect(quickReqBtn).toBeTruthy()
    quickReqBtn.click()
    await flush()

    expect(sendImFriendRequest).toHaveBeenCalledWith({ target_user_id: 9, note: '' })
  })
})

describe('ActivityBar 消息角标与 LibraryCollabModal 协作群入口', () => {
  it('ActivityBar 渲染「消息」Tab 与总未读角标（含 99+ 上限）', async () => {
    mounted = mountComponent(ActivityBar, { activeView: 'chat' })
    const imStore = useImStore()
    imStore.conversations = [{ ...CONV_GROUP, unread_count: 100 }]
    imStore.pendingFriendRequests = 2
    await flush()

    const imBtn = mounted.host.querySelector('button[title="消息"]')
    expect(imBtn).toBeTruthy()
    expect(imBtn.textContent).toContain('99+')
  })

  it('LibraryCollabModal 成员 Tab 提供「进入协作群聊」按钮并 emit open-im-group', async () => {
    const onOpenImGroup = vi.fn()
    mounted = mountComponent(LibraryCollabModal, {
      visible: true,
      mode: 'manage',
      library: { id: 'lib_collab_9', name: '操作系统协作库', my_role: 'owner' },
      onOpenImGroup,
    })
    await flush()

    const btn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('进入协作群聊'),
    )
    expect(btn).toBeTruthy()
    btn.click()
    expect(onOpenImGroup).toHaveBeenCalledWith('lib_collab_9')
  })

  it('ImShareCardModal 在普通群聊中禁用私有库、允许公开库并支持选择知识点发送 node_card', async () => {
    searchLibraryNodesForCard.mockResolvedValueOnce({
      data: {
        nodes: [{ id: 'node_dp', name: '动态规划', subject: '算法', summary: '状态转移' }],
      },
    })
    mounted = mountComponent(ImView)
    const libStore = useLibraryStore()
    libStore.loaded = true
    libStore.libraries = [
      { id: 'lib_priv_1', name: '我的私有笔记', subject: '数学', visibility: 'private', my_role: 'owner' },
      { id: 'lib_pub_2', name: '公开算法库', subject: '算法', visibility: 'public', my_role: 'owner' },
    ]
    await flush()

    // 打开普通自建群
    const convBtn = [...mounted.host.querySelectorAll('.im-conv-item')].find((b) =>
      b.textContent.includes('算法冲刺群'),
    )
    convBtn.click()
    await flush()

    // 点击「分享卡片」按钮
    const shareBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('分享卡片'),
    )
    shareBtn.click()
    await flush()

    const shareDialog = mounted.host.querySelector('.im-sc-dialog')
    const privRow = [...shareDialog.querySelectorAll('.im-sc-row')].find((b) =>
      b.textContent.includes('我的私有笔记'),
    )
    const pubRow = [...shareDialog.querySelectorAll('.im-sc-row')].find((b) =>
      b.textContent.includes('公开算法库'),
    )
    expect(privRow.disabled).toBe(true)
    expect(pubRow.disabled).toBe(false)

    // 切换到「知识点卡片」Tab 并选择动态规划发送
    const nodeTab = [...shareDialog.querySelectorAll('[role="tab"]')].find((t) =>
      t.textContent.includes('知识点卡片'),
    )
    nodeTab.click()
    await flush()

    expect(searchLibraryNodesForCard).toHaveBeenCalledWith('lib_pub_2', '', 50)
    const nodeRow = [...shareDialog.querySelectorAll('.im-sc-row')].find((b) =>
      b.textContent.includes('动态规划'),
    )
    expect(nodeRow).toBeTruthy()
    nodeRow.click()
    await flush()

    const confirmBtn = [...shareDialog.querySelectorAll('button')].find((b) =>
      b.textContent.includes('发送卡片'),
    )
    confirmBtn.click()
    await flush()

    expect(sendImMessage).toHaveBeenCalledWith(
      'conv_grp_1',
      expect.objectContaining({
        msg_type: 'node_card',
        library_id: 'lib_pub_2',
        node_id: 'node_dp',
      }),
    )
  })

  it('ImGroupManageModal 打开仅请求一次详情（防 watch 死循环）、不清空编辑输入并支持改名，协作群关闭按钮右对齐', async () => {
    renameImGroup.mockResolvedValueOnce({
      data: { conversation: { ...CONV_GROUP, name: '新群名', display_name: '新群名' } },
    })
    mounted = mountComponent(ImView)
    await flush()

    const convBtn = [...mounted.host.querySelectorAll('.im-conv-item')].find((b) =>
      b.textContent.includes('算法冲刺群'),
    )
    convBtn.click()
    await flush()

    // 清零计数，再打开群管理弹窗
    getImConversation.mockClear()
    const manageBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('群管理'),
    )
    manageBtn.click()
    await flush(12)

    // 关键回归断言：只拉取 1 次详情，绝不因 _upsertConversation 触发 watch 死循环
    expect(getImConversation).toHaveBeenCalledTimes(1)
    expect(getImConversation).toHaveBeenCalledWith('conv_grp_1')

    const gmDialog = mounted.host.querySelector('.im-gm-dialog')
    const nameInput = gmDialog.querySelector('#im-gm-name')
    expect(nameInput.getAttribute('maxlength')).toBe('40')
    nameInput.value = '新群名'
    nameInput.dispatchEvent(new Event('input', { bubbles: true }))
    const inviteInput = gmDialog.querySelector('input[aria-label="搜索要邀请的用户名"]')
    inviteInput.value = 'carol'
    inviteInput.dispatchEvent(new Event('input', { bubbles: true }))
    // 即使会话列表再次更新（如 SSE 推送新消息），输入中的群名与搜索词也绝不被重置
    useImStore().applyEvent({
      type: 'im_conversation_updated',
      action: 'read_synced',
      conversation_id: 'conv_grp_1',
      last_read_seq: 4,
      unread_count: 0,
      has_unread_mention: false,
    })
    await flush(6)
    expect(nameInput.value).toBe('新群名')
    expect(inviteInput.value).toBe('carol')

    const saveBtn = [...gmDialog.querySelectorAll('button')].find((b) =>
      b.textContent.includes('保存群名'),
    )
    saveBtn.click()
    await flush()

    expect(renameImGroup).toHaveBeenCalledWith('conv_grp_1', '新群名')

    // 切到协作群（library_group）验证关闭按钮具备右对齐类
    const archBtn = [...mounted.host.querySelectorAll('.im-conv-item')].find((b) =>
      b.textContent.includes('已删课程库'),
    )
    archBtn.click()
    await flush()
    const libInfoBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('成员信息'),
    )
    libInfoBtn.click()
    await flush()
    const closeBtn = gmDialog.querySelector('.im-gm-close-btn')
    expect(closeBtn).toBeTruthy()
    expect(closeBtn.textContent.trim()).toBe('关闭')
  })

  it('Code Review 回归：@选人单次插入、自身 @所有人 不标红、图片失败可重试、群名 maxlength=40', async () => {
    fetchImAttachmentBlob.mockRejectedValueOnce(new Error('network fail'))
    listImMessages.mockResolvedValueOnce({
      data: {
        items: [
          {
            id: 'msg_own_all',
            conversation_id: 'conv_grp_1',
            seq: 1,
            sender_id: 1,
            sender_name: 'alice',
            msg_type: 'text',
            content: '@所有人 今晚复习',
            payload: {},
            attachment_id: null,
            reply_to: null,
            mention_user_ids: [],
            mention_all: true,
            is_recalled: false,
            created_at: new Date().toISOString(),
          },
          {
            id: 'msg_img_fail',
            conversation_id: 'conv_grp_1',
            seq: 2,
            sender_id: 2,
            sender_name: 'bob',
            msg_type: 'image',
            content: '',
            payload: { attachment_id: 'att_fail_1', filename: 'broken.png' },
            attachment_id: 'att_fail_1',
            reply_to: null,
            mention_user_ids: [],
            mention_all: false,
            is_recalled: false,
            created_at: new Date().toISOString(),
          },
        ],
        has_more: false,
        recalled_ids: [],
      },
    })

    mounted = mountComponent(ImView)
    await flush()

    const convBtn = [...mounted.host.querySelectorAll('.im-conv-item')].find((b) =>
      b.textContent.includes('算法冲刺群'),
    )
    convBtn.click()
    await flush()

    // 1. 自己发出的 @所有人 不渲染 danger mention badge / highlight
    const firstBubble = mounted.host.querySelector('.im-bubble')
    expect(firstBubble.classList.contains('is-mention')).toBe(false)
    expect(mounted.host.querySelector('.im-msg-meta .tag-danger')).toBeNull()

    // 2. 图片加载失败出现重试按钮，点击可恢复加载
    const retryImgBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('重试加载'),
    )
    expect(retryImgBtn).toBeTruthy()
    fetchImAttachmentBlob.mockResolvedValueOnce(new Blob(['ok'], { type: 'image/png' }))
    retryImgBtn.click()
    await flush()
    expect(mounted.host.querySelector('.im-img-thumb')).toBeTruthy()

    // 3. @选人 mousedown + click 只插入一次 @bob
    const atBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('@成员'),
    )
    atBtn.click()
    await flush()
    const bobOpt = [...mounted.host.querySelectorAll('[role="option"]')].find((b) =>
      b.textContent.includes('bob'),
    )
    bobOpt.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }))
    bobOpt.click()
    await flush()
    const textarea = mounted.host.querySelector('textarea[aria-label="消息输入框"]')
    expect(textarea.value).toBe('@bob ')

    // 4. 左侧栏顶部仅保留单一「+」新建入口，通讯录概览无重复新建按钮；打开弹窗切群聊校验 maxlength=40
    const actionBtns = mounted.host.querySelectorAll('.im-sb-actions button')
    expect(actionBtns.length).toBe(1)
    const newConvBtn = mounted.host.querySelector('button[aria-label="发起私聊或创建群聊"]')
    expect(newConvBtn).toBeTruthy()
    newConvBtn.click()
    await flush()
    const createDialog = mounted.host.querySelector('.im-dialog')
    const grpTab = [...createDialog.querySelectorAll('[role="tab"]')].find((t) =>
      t.textContent.includes('创建群聊'),
    )
    expect(grpTab).toBeTruthy()
    grpTab.click()
    await flush()
    const grpInput = mounted.host.querySelector('#im-group-name-input')
    expect(grpInput.getAttribute('maxlength')).toBe('40')

    // 切到通讯录 Tab 验证左侧概览不再渲染重复的「发起新私聊 / 创建学习群聊」按钮
    const contactsTab = [...mounted.host.querySelectorAll('.im-sb-tab')].find((t) =>
      t.textContent.includes('通讯录'),
    )
    contactsTab.click()
    await flush()
    expect(mounted.host.querySelector('.im-cs-quick')).toBeNull()
  })

  it('IM 知识库卡片（ImChatPane）与分享选择弹窗（ImShareCardModal）展示多学科标签（最多 3 个 + +N）', async () => {
    mounted = mountComponent(ImView)
    const libStore = useLibraryStore()
    libStore.loaded = true
    libStore.libraries = [
      {
        id: 'lib_pub_multi',
        name: '计算机考研全科',
        subject: '数据结构',
        subjects: ['数据结构', '操作系统', '计算机网络', '组成原理', '算法'],
        visibility: 'public',
        my_role: 'owner',
      },
    ]
    await flush()

    const convBtn = [...mounted.host.querySelectorAll('.im-conv-item')].find((b) =>
      b.textContent.includes('算法冲刺群'),
    )
    convBtn.click()
    await flush()

    // 1. ImChatPane 的 library_card 显示前 3 个学科 + +1
    const libCard = mounted.host.querySelector('.im-share-card')
    const cardTags = [...libCard.querySelectorAll('.im-scard-subjects .tag-primary')].map((el) =>
      el.textContent.trim(),
    )
    expect(cardTags).toEqual(['数据结构', '算法', '图论'])
    expect(libCard.textContent).toContain('+1')

    // 2. ImShareCardModal 的知识库列表显示前 3 个学科 + +2
    const shareBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('分享卡片'),
    )
    shareBtn.click()
    await flush()

    const shareDialog = mounted.host.querySelector('.im-sc-dialog')
    const multiRow = [...shareDialog.querySelectorAll('.im-sc-row')].find((b) =>
      b.textContent.includes('计算机考研全科'),
    )
    expect(multiRow).toBeTruthy()
    const rowTags = [...multiRow.querySelectorAll('.im-sc-subjects .tag-primary')].map((el) =>
      el.textContent.trim(),
    )
    expect(rowTags).toEqual(['数据结构', '操作系统', '计算机网络'])
    expect(multiRow.textContent).toContain('+2')
  })
})
