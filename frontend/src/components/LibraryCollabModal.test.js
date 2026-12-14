/**
 * LibraryCollabModal.vue 零闪烁与多源 watch 单测（TDD）：
 *   - 多源 watch 防循环/防误清空：libraryStore.libraries 同库刷新不重复请求、不清空邀请输入
 *   - 冷加载 150ms 延迟提示：快响应零「正在加载…」闪烁，慢响应 150ms 后才显示
 *   - 同库重开 / Tab 切换 / 增删后刷新：SWR 保持已有内容挂载不闪烁
 *   - 切换不同知识库：清掉旧库缓存数据防止跨库串态
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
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

vi.mock('../api/libraries.js', () => ({
  listLibraries: vi.fn(() => Promise.resolve({ data: { items: [] } })),
  listLibraryMembers: vi.fn(),
  listLibraryInvites: vi.fn(),
  getLibraryLineage: vi.fn(),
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
  listLibraries,
  listLibraryMembers,
  listLibraryInvites,
  getLibraryLineage,
  addLibraryMember,
} from '../api/libraries.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import LibraryCollabModal from './LibraryCollabModal.vue'

const flush = async (n = 8) => {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

const LIB_A = { id: 'lib_a', name: '数据结构库', my_role: 'owner' }
const LIB_B = { id: 'lib_b', name: '操作系统库', my_role: 'owner' }

let mounted

function mountCollab(initialProps = {}) {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const pinia = createPinia()
  setActivePinia(pinia)
  const state = reactive({
    visible: true,
    mode: 'manage',
    library: LIB_A,
    ...initialProps,
  })
  const app = createApp({
    render: () =>
      h(LibraryCollabModal, {
        visible: state.visible,
        mode: state.mode,
        library: state.library,
        onClose: () => {
          state.visible = false
        },
      }),
  })
  app.use(pinia)
  app.mount(host)
  return {
    host,
    state,
    pinia,
    destroy() {
      app.unmount()
      host.remove()
    },
  }
}

beforeEach(() => {
  listLibraries.mockResolvedValue({ data: { items: [{ ...LIB_A }, { ...LIB_B }] } })
  listLibraryMembers.mockResolvedValue({
    data: {
      owner: { user_id: 1, username: 'alice' },
      members: [{ user_id: 2, username: 'bob', role: 'editor' }],
    },
  })
  listLibraryInvites.mockResolvedValue({
    data: { invites: [] },
  })
  getLibraryLineage.mockResolvedValue({
    data: {
      ancestors: [],
      public_forks: [],
      fork_count: 3,
      contributors: [
        { user_id: 1, username: 'alice', role: 'owner', created_nodes: 12, last_updated_nodes: 12 },
      ],
    },
  })
  addLibraryMember.mockResolvedValue({ data: {} })
})

afterEach(() => {
  vi.useRealTimers()
  if (mounted) {
    mounted.destroy()
    mounted = null
  }
  document.body.innerHTML = ''
  vi.clearAllMocks()
})

describe('LibraryCollabModal 零闪烁与多源 watch 回归', () => {
  it('libraryStore.libraries 刷新同一库对象时不重触发 watch、不清空输入中的邀请用户名', async () => {
    mounted = mountCollab()
    const libStore = useLibraryStore()
    libStore.libraries = [{ ...LIB_A }]
    await flush()

    expect(listLibraryMembers).toHaveBeenCalledTimes(1)

    const input = mounted.host.querySelector('input[aria-label="被邀请用户名"]')
    expect(input).toBeTruthy()
    input.value = 'charlie'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()

    // 模拟 store 刷新返回了新对象引用但同 id
    libStore.libraries = [{ ...LIB_A, member_count: 3 }]
    await flush()

    expect(listLibraryMembers).toHaveBeenCalledTimes(1)
    expect(input.value).toBe('charlie')
  })

  it('冷加载 150ms 延迟提示，且同库切换 Tab、重开与新增成员刷新期间零「正在加载…」闪烁', async () => {
    vi.useFakeTimers()
    let resolveColdMembers
    listLibraryMembers.mockImplementationOnce(
      () => new Promise((resolve) => { resolveColdMembers = resolve }),
    )

    mounted = mountCollab()
    await nextTick()

    // 100ms 内无全屏「正在加载…」闪烁
    vi.advanceTimersByTime(100)
    await nextTick()
    expect(mounted.host.textContent).not.toContain('正在加载成员与邀请')

    // 超过 150ms 后才展示加载提示
    vi.advanceTimersByTime(60)
    await nextTick()
    expect(mounted.host.textContent).toContain('正在加载成员与邀请')

    resolveColdMembers({
      data: {
        owner: { user_id: 1, username: 'alice' },
        members: [{ user_id: 2, username: 'bob', role: 'editor' }],
      },
    })
    await flush()
    expect(mounted.host.textContent).toContain('bob')

    // 切到「血缘与贡献」加载完成后，再切回「成员与邀请」（即使新请求挂起 >300ms 也绝不闪加载态）
    const lineageTab = [...mounted.host.querySelectorAll('[role="tab"]')].find((t) =>
      t.textContent.includes('血缘与贡献'),
    )
    lineageTab.click()
    await flush()
    expect(mounted.host.textContent).toContain('原创知识库')

    let resolveRevalidateMembers
    listLibraryMembers.mockImplementationOnce(
      () => new Promise((resolve) => { resolveRevalidateMembers = resolve }),
    )
    const membersTab = [...mounted.host.querySelectorAll('[role="tab"]')].find((t) =>
      t.textContent.includes('成员与邀请'),
    )
    membersTab.click()
    await nextTick()
    vi.advanceTimersByTime(300)
    await nextTick()
    expect(mounted.host.textContent).toContain('bob')
    expect(mounted.host.textContent).not.toContain('正在加载成员与邀请')

    resolveRevalidateMembers({
      data: {
        owner: { user_id: 1, username: 'alice' },
        members: [{ user_id: 2, username: 'bob', role: 'editor' }],
      },
    })
    await flush()

    // 关闭弹窗再同库重开（接口挂起中仍保留原列表挂载、不闪加载态）
    mounted.state.visible = false
    await flush()

    let resolveReopenMembers
    listLibraryMembers.mockImplementationOnce(
      () => new Promise((resolve) => { resolveReopenMembers = resolve }),
    )
    mounted.state.visible = true
    await nextTick()
    vi.advanceTimersByTime(300)
    await nextTick()
    expect(mounted.host.textContent).toContain('bob')
    expect(mounted.host.textContent).not.toContain('正在加载成员与邀请')

    resolveReopenMembers({
      data: {
        owner: { user_id: 1, username: 'alice' },
        members: [
          { user_id: 2, username: 'bob', role: 'editor' },
          { user_id: 3, username: 'diana', role: 'viewer' },
        ],
      },
    })
    await flush()
    expect(mounted.host.textContent).toContain('diana')
  })

  it('切换到不同知识库时清空旧库数据，不发生跨库串态', async () => {
    vi.useFakeTimers()
    mounted = mountCollab()
    await flush()
    expect(mounted.host.textContent).toContain('bob')

    let resolveLibB
    listLibraryMembers.mockImplementationOnce(
      () => new Promise((resolve) => { resolveLibB = resolve }),
    )
    mounted.state.library = LIB_B
    await nextTick()

    // 旧库成员 bob 已清空，不会错显到 LIB_B
    expect(mounted.host.textContent).not.toContain('bob')
    // 超过 150ms 展示新库冷加载态
    vi.advanceTimersByTime(160)
    await nextTick()
    expect(mounted.host.textContent).toContain('正在加载成员与邀请')

    resolveLibB({
      data: {
        owner: { user_id: 1, username: 'alice' },
        members: [{ user_id: 4, username: 'evan', role: 'viewer' }],
      },
    })
    await flush()
    expect(mounted.host.textContent).toContain('evan')
  })
})
