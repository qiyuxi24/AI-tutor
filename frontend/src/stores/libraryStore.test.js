/**
 * libraryStore 单元测试：
 *   - fail-closed 未加载态（loaded=false 绝不默认给 owner 写权限）
 *   - my_role（owner / editor / viewer / public_viewer）派生权限
 *   - init() 持久化恢复与陈旧 ID 回退 default_library_id
 *   - switchLibrary() 切库自动关闭跨库检索、递增 libraryEpoch、清锁状态
 *   - applyLockEvent() 按服务端 ttl_seconds 调度本地过期定时器（不粘死）
 *   - reset() 切账号彻底清态与清除定时器
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

vi.mock('../api/libraries.js', () => ({
  listLibraries: vi.fn(),
  forkLibrary: vi.fn(),
}))

import { listLibraries } from '../api/libraries.js'
import { getActiveLibraryId, setActiveLibraryId } from '../api/libraryContext.js'
import { useLibraryStore } from './libraryStore.js'

function memoryStorage() {
  const m = new Map()
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)) },
    removeItem: (k) => { m.delete(k) },
    clear: () => { m.clear() },
  }
}

const SAMPLE_LIBS = [
  {
    id: 'lib_own_1',
    name: '数据结构主库',
    subject: '数据结构',
    visibility: 'private',
    is_default: true,
    owner_id: 1,
    owner_username: 'alice',
    my_role: 'owner',
    node_count: 12,
    doc_count: 3,
    question_count: 8,
    member_count: 1,
  },
  {
    id: 'lib_own_2',
    name: '操作系统笔记',
    subject: '操作系统',
    visibility: 'public',
    is_default: false,
    owner_id: 1,
    owner_username: 'alice',
    my_role: 'owner',
    node_count: 5,
    doc_count: 1,
    question_count: 2,
    member_count: 2,
  },
  {
    id: 'lib_edit',
    name: '高数共写库',
    subject: '高等数学',
    visibility: 'private',
    is_default: false,
    owner_id: 2,
    owner_username: 'bob',
    my_role: 'editor',
    node_count: 20,
    doc_count: 4,
    question_count: 10,
    member_count: 3,
  },
  {
    id: 'lib_view',
    name: '线代只读库',
    subject: '线性代数',
    visibility: 'private',
    is_default: false,
    owner_id: 3,
    owner_username: 'carol',
    my_role: 'viewer',
    node_count: 6,
    doc_count: 2,
    question_count: 0,
    member_count: 2,
  },
  {
    id: 'lib_pub',
    name: '公开广场库',
    subject: '编译原理',
    visibility: 'public',
    is_default: false,
    owner_id: 4,
    owner_username: 'dave',
    my_role: 'public_viewer',
    node_count: 9,
    doc_count: 1,
    question_count: 4,
    member_count: 1,
  },
]

beforeEach(() => {
  vi.stubGlobal('localStorage', memoryStorage())
  localStorage.setItem('ai_tutor_user', JSON.stringify({ id: 1, username: 'alice' }))
  setActiveLibraryId('')
  setActivePinia(createPinia())
  listLibraries.mockResolvedValue({
    data: {
      items: SAMPLE_LIBS,
      default_library_id: 'lib_own_1',
      pagination: { page: 1, page_size: 100, total_items: SAMPLE_LIBS.length, total_pages: 1 },
    },
  })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('libraryStore fail-closed 与角色派生权限', () => {
  it('未加载完成前 fail-closed：activeRole=viewer，禁止写/学/跨库', () => {
    const store = useLibraryStore()
    expect(store.loaded).toBe(false)
    expect(store.activeRole).toBe('viewer')
    expect(store.isOwner).toBe(false)
    expect(store.canWrite).toBe(false)
    expect(store.canStudy).toBe(false)
    expect(store.effectiveCrossLibrary).toBe(false)
  })

  it('按 my_role 严格派生 owner / editor / viewer / public_viewer 权限', async () => {
    const store = useLibraryStore()
    await store.init()

    // owner
    expect(store.activeLibraryId).toBe('lib_own_1')
    expect(store.activeRole).toBe('owner')
    expect(store.isOwner).toBe(true)
    expect(store.canWrite).toBe(true)
    expect(store.canStudy).toBe(true)
    expect(store.ownedLibraries.map((l) => l.id)).toEqual(['lib_own_1', 'lib_own_2'])
    expect(store.sharedLibraries.map((l) => l.id)).toEqual(['lib_edit', 'lib_view', 'lib_pub'])

    // editor: 可写但不可学（E-LIB-004）、不可跨库
    await store.switchLibrary('lib_edit', { syncChat: false })
    expect(store.activeRole).toBe('editor')
    expect(store.isOwner).toBe(false)
    expect(store.canWrite).toBe(true)
    expect(store.canStudy).toBe(false)
    expect(store.effectiveCrossLibrary).toBe(false)

    // viewer: 只读
    await store.switchLibrary('lib_view', { syncChat: false })
    expect(store.activeRole).toBe('viewer')
    expect(store.isOwner).toBe(false)
    expect(store.canWrite).toBe(false)
    expect(store.canStudy).toBe(false)

    // public_viewer: 只读
    await store.switchLibrary('lib_pub', { syncChat: false })
    expect(store.activeRole).toBe('public_viewer')
    expect(store.isOwner).toBe(false)
    expect(store.canWrite).toBe(false)
    expect(store.canStudy).toBe(false)
  })
})

describe('libraryStore 初始化、持久化和切库联动', () => {
  it('localStorage 缓存有效 ID 时优先恢复，并同步模块级 activeLibraryId', async () => {
    localStorage.setItem('ai_tutor_active_lib_1', 'lib_own_2')
    const store = useLibraryStore()
    await store.init()

    expect(store.activeLibraryId).toBe('lib_own_2')
    expect(getActiveLibraryId()).toBe('lib_own_2')
    expect(store.loaded).toBe(true)
  })

  it('localStorage 缓存的 ID 已被删或被移出协作时，回退至 default_library_id', async () => {
    localStorage.setItem('ai_tutor_active_lib_1', 'lib_deleted_999')
    const store = useLibraryStore()
    await store.init()

    expect(store.activeLibraryId).toBe('lib_own_1')
    expect(localStorage.getItem('ai_tutor_active_lib_1')).toBe('lib_own_1')
    expect(getActiveLibraryId()).toBe('lib_own_1')
  })

  it('切到非自有库时自动关闭 crossLibrarySearch 并递增 libraryEpoch', async () => {
    const store = useLibraryStore()
    await store.init()

    store.setCrossLibrarySearch(true)
    expect(store.crossLibrarySearch).toBe(true)
    expect(store.effectiveCrossLibrary).toBe(true)

    const epochBefore = store.libraryEpoch
    await store.switchLibrary('lib_edit', { syncChat: false })

    expect(store.libraryEpoch).toBe(epochBefore + 1)
    expect(store.crossLibrarySearch).toBe(false)
    expect(store.effectiveCrossLibrary).toBe(false)
    expect(localStorage.getItem('ai_tutor_active_lib_1')).toBe('lib_edit')
    expect(getActiveLibraryId()).toBe('lib_edit')
  })

  it('fetchLibraries 发现当前活跃库已被删或被移出时，自动回退并触发 afterSwitchHandlers', async () => {
    const store = useLibraryStore()
    await store.init()
    await store.switchLibrary('lib_own_2', { syncChat: false })

    const onSwitched = vi.fn()
    store.registerAfterSwitchHandler('chat', onSwitched)
    const epochBefore = store.libraryEpoch

    // 后端返回列表中不再包含 lib_own_2（被删或被踢出协作）
    const remaining = SAMPLE_LIBS.filter((l) => l.id !== 'lib_own_2')
    listLibraries.mockResolvedValueOnce({
      data: {
        items: remaining,
        default_library_id: 'lib_own_1',
        pagination: { page: 1, page_size: 100, total_items: remaining.length, total_pages: 1 },
      },
    })

    await store.fetchLibraries()

    expect(store.activeLibraryId).toBe('lib_own_1')
    expect(store.libraryEpoch).toBe(epochBefore + 1)
    expect(onSwitched).toHaveBeenCalledTimes(1)
    expect(onSwitched).toHaveBeenCalledWith('lib_own_1')
  })
})

describe('libraryStore 节点锁状态与本地 TTL 过期 + reset 清态', () => {
  it('applyLockEvent 按服务端 ttl_seconds 调度本地过期自动清除，且不依赖客户端墙钟', async () => {
    vi.useFakeTimers()
    const store = useLibraryStore()
    await store.init()

    store.applyLockEvent({
      library_id: 'lib_own_1',
      node_id: 'n_btree',
      section_id: 's1',
      locked: true,
      holder_id: 2,
      holder_name: 'bob',
      ttl_seconds: 60,
    })

    expect(store.nodeLocks['n_btree']).toMatchObject({
      locked: true,
      holder_id: 2,
      holder_name: 'bob',
      section_id: 's1',
    })

    // 59 秒仍在
    await vi.advanceTimersByTimeAsync(59_000)
    expect(store.nodeLocks['n_btree']?.locked).toBe(true)

    // 满 60 秒自动清除，防止锁状态粘死
    await vi.advanceTimersByTimeAsync(1_000)
    expect(store.nodeLocks['n_btree']).toBeUndefined()
  })

  it('忽略非当前活跃库的锁事件，且 locked: false 立即清理', async () => {
    vi.useFakeTimers()
    const store = useLibraryStore()
    await store.init()

    store.applyLockEvent({
      library_id: 'lib_other',
      node_id: 'n_other',
      locked: true,
      holder_id: 2,
      holder_name: 'bob',
      ttl_seconds: 30,
    })
    expect(store.nodeLocks['n_other']).toBeUndefined()

    store.applyLockEvent({
      library_id: 'lib_own_1',
      node_id: 'n_1',
      locked: true,
      holder_id: 2,
      holder_name: 'bob',
      ttl_seconds: 120,
    })
    expect(store.nodeLocks['n_1']?.locked).toBe(true)

    store.applyLockEvent({
      library_id: 'lib_own_1',
      node_id: 'n_1',
      locked: false,
      holder_id: null,
      holder_name: '',
      ttl_seconds: 0,
    })
    expect(store.nodeLocks['n_1']).toBeUndefined()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('reset() 彻底清空内存态、模块级 activeLibraryId 与挂起的锁定时器', async () => {
    vi.useFakeTimers()
    const store = useLibraryStore()
    await store.init()
    store.setCrossLibrarySearch(true)
    store.applyLockEvent({
      library_id: 'lib_own_1',
      node_id: 'n_1',
      locked: true,
      holder_id: 2,
      holder_name: 'bob',
      ttl_seconds: 120,
    })
    expect(vi.getTimerCount()).toBe(1)

    store.reset()

    expect(store.libraries).toEqual([])
    expect(store.activeLibraryId).toBe('')
    expect(store.loaded).toBe(false)
    expect(store.crossLibrarySearch).toBe(false)
    expect(store.nodeLocks).toEqual({})
    expect(getActiveLibraryId()).toBe('')
    expect(vi.getTimerCount()).toBe(0)
  })
})
