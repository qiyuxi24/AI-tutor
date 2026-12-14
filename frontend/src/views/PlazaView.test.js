/**
 * PlazaView + PlazaDetailModal 单测（TDD）：
 *   - 广场列表加载与真实字段渲染（node_count / doc_count / question_count / fork_count）
 *   - 搜索、学科筛选 Chip、热度/最新排序重新查询
 *   - 区分加载失败重试态与空态
 *   - 点击预览打开 PlazaDetailModal，渲染真实字段 graph.nodes / edges(from_node/to_node) / kb_tree / sample_quizzes(question)
 *   - 一键 Fork（带 Idempotency-Key）→ 刷新库列表 → 自动切库并通知打开；已 Fork 展示「已 Fork · 去打开」+「再 Fork 一份」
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

vi.mock('../api/libraries.js', () => ({
  listLibraries: vi.fn(),
  listPlazaLibraries: vi.fn(),
  listPlazaSubjects: vi.fn(),
  getPlazaDetail: vi.fn(),
  forkLibrary: vi.fn(),
  makeIdempotencyKey: vi.fn(() => 'fork_test_idem_001'),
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
  listPlazaLibraries,
  listPlazaSubjects,
  getPlazaDetail,
  forkLibrary,
} from '../api/libraries.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import PlazaView, { clearPlazaCache } from './PlazaView.vue'

const PLAZA_ITEMS = [
  {
    id: 'lib_pub_ds',
    name: '数据结构核心精讲',
    subject: '数据结构',
    subjects: ['数据结构', '算法', '图论', '动态规划', '离散数学'],
    description: '涵盖链表、树、图与排序算法的完整知识图谱',
    visibility: 'public',
    owner_id: 2,
    owner_username: 'teacher_li',
    my_role: 'public_viewer',
    fork_count: 18,
    node_count: 24,
    doc_count: 5,
    question_count: 42,
    member_count: 1,
    published_at: '2026-12-01T10:00:00Z',
    already_forked_library_id: null,
  },
  {
    id: 'lib_pub_os',
    name: '操作系统原理',
    subject: '操作系统',
    description: '进程调度、死锁与虚拟内存',
    visibility: 'public',
    owner_id: 3,
    owner_username: 'prof_wang',
    my_role: 'public_viewer',
    fork_count: 7,
    node_count: 15,
    doc_count: 2,
    question_count: 19,
    member_count: 1,
    published_at: '2026-12-05T10:00:00Z',
    already_forked_library_id: 'lib_my_fork_os',
  },
]

const PLAZA_DETAIL = {
  library: { ...PLAZA_ITEMS[0] },
  graph: {
    nodes: [
      { id: 'n_tree', name: '二叉树', subject: '数据结构', summary: '每个节点最多有两个子节点', mastery: 0 },
      { id: 'n_bst', name: '二叉搜索树', subject: '数据结构', summary: '左小右大的有序二叉树', mastery: 0 },
    ],
    edges: [
      { from_node: 'n_tree', to_node: 'n_bst', relation: 'prerequisite', label: '先修' },
    ],
  },
  kb_tree: [
    {
      id: 10,
      name: '第三章 树',
      type: 'folder',
      children: [{ id: 11, name: '二叉树笔记.md', type: 'file' }],
    },
  ],
  sample_quizzes: [
    {
      id: 101,
      type: 'single',
      question: '满二叉树第 k 层最多有多少个节点？',
      options: [
        { value: 'A', label: '时间复杂度为 O(n)' },
        { value: 'B', label: 'AVL 树' },
        { label: 'C', value: 'e' },
        { label: 'D', text: 'AVL 平衡因子' },
        'E. 纯字符串选项',
        null,
      ],
      knowledge_point: 'n_tree',
      difficulty: 'easy',
    },
    {
      id: 102,
      type: 'judge',
      question: '满二叉树一定是完全二叉树。',
      options: [
        { label: '正确', value: '正确' },
        { label: '错误', value: '错误' },
      ],
      knowledge_point: 'n_tree',
      difficulty: 'easy',
    },
  ],
}

const flush = async (n = 6) => {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

function mountPlaza(onOpenLibrary = vi.fn()) {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const pinia = createPinia()
  setActivePinia(pinia)
  const app = createApp({
    render: () => h(PlazaView, { onOpenLibrary }),
  })
  app.use(pinia)
  app.mount(host)
  return {
    host,
    pinia,
    onOpenLibrary,
    destroy() {
      app.unmount()
      host.remove()
    },
  }
}

let mounted

beforeEach(() => {
  clearPlazaCache()
  listPlazaSubjects.mockResolvedValue({
    data: { subjects: [{ subject: '数据结构', count: 3 }, { subject: '操作系统', count: 1 }] },
  })
  listPlazaLibraries.mockResolvedValue({
    data: {
      items: PLAZA_ITEMS,
      pagination: { page: 1, page_size: 12, total_items: 2, total_pages: 1 },
    },
  })
  getPlazaDetail.mockResolvedValue({ data: PLAZA_DETAIL })
  listLibraries.mockResolvedValue({
    data: {
      items: [
        { id: 'lib_default', name: '我的默认库', my_role: 'owner', is_default: true },
        { id: 'lib_forked_new', name: '数据结构核心精讲', my_role: 'owner', is_default: false },
      ],
      default_library_id: 'lib_default',
    },
  })
  forkLibrary.mockResolvedValue({
    data: {
      library: { id: 'lib_forked_new', name: '数据结构核心精讲', my_role: 'owner' },
      stats: { nodes: 24, docs: 5, questions: 42 },
    },
  })
})

afterEach(() => {
  vi.useRealTimers()
  if (mounted) {
    mounted.destroy()
    mounted = null
  }
  clearPlazaCache()
  document.body.innerHTML = ''
  vi.clearAllMocks()
})

describe('PlazaView 发现、筛选与错误空态', () => {
  it('渲染公开库卡片真实字段（question_count / node_count / doc_count / fork_count）与已 Fork 态', async () => {
    mounted = mountPlaza()
    await flush()

    const text = mounted.host.textContent
    expect(text).toContain('数据结构核心精讲')
    expect(text).toContain('teacher_li')
    expect(text).toContain('24')
    expect(text).toContain('42 题')
    expect(text).toContain('18 Fork')
    // 第二张卡已 Fork
    expect(text).toContain('已 Fork · 去打开')
  })

  it('点击学科 Chip、切换排序与输入搜索触发对应查询参数', async () => {
    mounted = mountPlaza()
    await flush()

    // 点击「数据结构」学科筛选 chip
    const chip = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('数据结构') && b.classList.contains('plaza-chip')
    )
    expect(chip).toBeTruthy()
    chip.click()
    await flush()
    expect(listPlazaLibraries).toHaveBeenLastCalledWith(
      expect.objectContaining({ subject: '数据结构', page: 1 })
    )

    // 切到「最新发布」排序
    const recentBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('最新发布')
    )
    expect(recentBtn).toBeTruthy()
    recentBtn.click()
    await flush()
    expect(listPlazaLibraries).toHaveBeenLastCalledWith(
      expect.objectContaining({ sort: 'recent', subject: '数据结构' })
    )

    // 搜索关键词提交
    const input = mounted.host.querySelector('input[type="search"]')
    expect(input).toBeTruthy()
    input.value = '二叉树'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    const form = input.closest('form')
    form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await flush()
    expect(listPlazaLibraries).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: '二叉树', page: 1 })
    )
  })

  it('区分加载失败（含重试按钮）与无结果空态', async () => {
    listPlazaLibraries.mockRejectedValueOnce(new Error('network error'))
    mounted = mountPlaza()
    await flush()

    expect(mounted.host.textContent).toContain('加载失败')
    const retryBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('重试')
    )
    expect(retryBtn).toBeTruthy()

    // 点击重试返回空列表 -> 切换为空态
    listPlazaLibraries.mockResolvedValueOnce({
      data: { items: [], pagination: { page: 1, page_size: 12, total_items: 0, total_pages: 1 } },
    })
    retryBtn.click()
    await flush()
    expect(mounted.host.textContent).toContain('暂无匹配公开知识库')
  })

  it('卡片展示多学科标签（最多 3 个 + +N 溢出徽标与 tooltip）', async () => {
    mounted = mountPlaza()
    await flush()

    const firstCard = mounted.host.querySelector('.plaza-card')
    expect(firstCard).toBeTruthy()
    const subjectTags = [...firstCard.querySelectorAll('.pc-subjects .tag-primary')].map((el) =>
      el.textContent.trim(),
    )
    expect(subjectTags).toEqual(['数据结构', '算法', '图论'])

    const moreBadge = firstCard.querySelector('.pc-subject-more')
    expect(moreBadge).toBeTruthy()
    expect(moreBadge.textContent.trim()).toBe('+2')
    expect(moreBadge.getAttribute('title')).toContain('动态规划')
    expect(moreBadge.getAttribute('title')).toContain('离散数学')
  })

  it('零闪烁体验：快响应冷加载不闪骨架屏，慢冷加载 160ms 后才显示骨架屏', async () => {
    vi.useFakeTimers()
    let resolveList
    let resolveSubjects
    listPlazaLibraries.mockImplementationOnce(
      () => new Promise((resolve) => { resolveList = resolve }),
    )
    listPlazaSubjects.mockImplementationOnce(
      () => new Promise((resolve) => { resolveSubjects = resolve }),
    )

    mounted = mountPlaza()
    await nextTick()

    // 100ms 时仍无骨架屏闪烁
    vi.advanceTimersByTime(100)
    await nextTick()
    expect(mounted.host.querySelector('.plaza-skeleton')).toBeNull()

    // 超过 160ms 后才展示冷加载骨架屏
    vi.advanceTimersByTime(70)
    await nextTick()
    expect(mounted.host.querySelectorAll('.plaza-skeleton')).toHaveLength(6)

    // 并发响应就绪后一次性替换，骨架屏消失
    resolveSubjects({ data: { subjects: [{ subject: '数据结构', count: 3 }] } })
    resolveList({
      data: {
        items: PLAZA_ITEMS,
        pagination: { page: 1, page_size: 12, total_items: 2, total_pages: 1 },
      },
    })
    await flush()
    expect(mounted.host.querySelector('.plaza-skeleton')).toBeNull()
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(2)
  })

  it('零闪烁交互：点击标签/排序/搜索/翻页期间不卸载网格、不闪骨架屏，仅超 180ms 显示 .is-refreshing', async () => {
    vi.useFakeTimers()
    mounted = mountPlaza()
    await flush()
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(2)

    // 点击学科标签触发挂起请求
    let resolveTag
    listPlazaLibraries.mockImplementationOnce(
      () => new Promise((resolve) => { resolveTag = resolve }),
    )
    const chip = [...mounted.host.querySelectorAll('.plaza-chip')].find((b) =>
      b.textContent.includes('操作系统'),
    )
    expect(chip).toBeTruthy()
    chip.click()
    await nextTick()

    // 立即检查：旧卡片仍在 DOM 中，没有骨架屏，也没有 is-refreshing
    const grid = mounted.host.querySelector('.plaza-grid')
    expect(grid).toBeTruthy()
    expect(mounted.host.querySelector('.plaza-skeleton')).toBeNull()
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(2)
    expect(grid.classList.contains('is-refreshing')).toBe(false)

    // 120ms 内不降透明
    vi.advanceTimersByTime(120)
    await nextTick()
    expect(grid.classList.contains('is-refreshing')).toBe(false)

    // 超过 180ms 才加 .is-refreshing，且仍无骨架屏
    vi.advanceTimersByTime(80)
    await nextTick()
    expect(mounted.host.querySelector('.plaza-skeleton')).toBeNull()
    expect(mounted.host.querySelector('.plaza-grid').classList.contains('is-refreshing')).toBe(true)

    // 响应返回后更新内容并清除 .is-refreshing
    resolveTag({
      data: {
        items: [PLAZA_ITEMS[1]],
        pagination: { page: 1, page_size: 12, total_items: 1, total_pages: 1 },
      },
    })
    await flush()
    expect(mounted.host.querySelector('.plaza-grid').classList.contains('is-refreshing')).toBe(false)
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(1)
    expect(mounted.host.textContent).toContain('操作系统原理')
  })

  it('重进广场命中同用户 SWR 缓存立绘零闪烁，并在后台静默刷新', async () => {
    mounted = mountPlaza()
    await flush()
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(2)

    // 卸载离开广场
    mounted.destroy()
    mounted = null

    // 再次进入广场，接口挂起中仍应立绘缓存内容且无骨架屏
    let resolveRevalidate
    listPlazaLibraries.mockImplementationOnce(
      () => new Promise((resolve) => { resolveRevalidate = resolve }),
    )
    listPlazaSubjects.mockImplementationOnce(
      () => new Promise((resolve) => resolve({ data: { subjects: [{ subject: '数据结构', count: 3 }] } })),
    )

    mounted = mountPlaza()
    await nextTick()
    expect(mounted.host.querySelector('.plaza-skeleton')).toBeNull()
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(2)
    expect(mounted.host.textContent).toContain('数据结构核心精讲')

    // 后台刷新返回更新后的数据，静默替换
    resolveRevalidate({
      data: {
        items: [PLAZA_ITEMS[1]],
        pagination: { page: 1, page_size: 12, total_items: 1, total_pages: 1 },
      },
    })
    await flush()
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(1)
    expect(mounted.host.textContent).toContain('操作系统原理')
  })

  it('温加载翻页失败与切学科失败自动回滚 page / activeSubject，按钮保持可重试', async () => {
    listPlazaLibraries.mockResolvedValueOnce({
      data: {
        items: PLAZA_ITEMS,
        pagination: { page: 1, page_size: 12, total_items: 24, total_pages: 2 },
      },
    })
    mounted = mountPlaza()
    await flush()

    // 1. 第 1 页 -> 点「下一页」失败 -> page 回滚回 1，「下一页」保持可用且再次点击可重试成功
    listPlazaLibraries.mockRejectedValueOnce(new Error('page 2 fail'))
    const nextBtn = [...mounted.host.querySelectorAll('.plaza-pager button')].find((b) =>
      b.textContent.includes('下一页'),
    )
    expect(nextBtn).toBeTruthy()
    expect(nextBtn.disabled).toBe(false)
    nextBtn.click()
    await flush()

    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(2)
    expect(nextBtn.disabled).toBe(false)

    listPlazaLibraries.mockResolvedValueOnce({
      data: {
        items: [PLAZA_ITEMS[1]],
        pagination: { page: 2, page_size: 12, total_items: 24, total_pages: 2 },
      },
    })
    nextBtn.click()
    await flush()
    expect(listPlazaLibraries).toHaveBeenLastCalledWith(expect.objectContaining({ page: 2 }))
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(1)

    // 2. 点击学科 Chip 失败 -> activeSubject 回滚，再次点击同一 Chip 可重新发起请求
    listPlazaLibraries.mockRejectedValueOnce(new Error('subject fail'))
    const osChip = [...mounted.host.querySelectorAll('.plaza-chip')].find((b) =>
      b.textContent.includes('操作系统'),
    )
    expect(osChip).toBeTruthy()
    osChip.click()
    await flush()
    expect(osChip.classList.contains('active')).toBe(false)

    listPlazaLibraries.mockResolvedValueOnce({
      data: {
        items: [PLAZA_ITEMS[1]],
        pagination: { page: 1, page_size: 12, total_items: 1, total_pages: 1 },
      },
    })
    osChip.click()
    await flush()
    expect(osChip.classList.contains('active')).toBe(true)
    expect(listPlazaLibraries).toHaveBeenLastCalledWith(
      expect.objectContaining({ subject: '操作系统', page: 1 }),
    )
  })

  it('冷加载学科与列表同失败后点击重试会重新加载学科 Chip；冷加载中途点排序也不丢学科 Chip', async () => {
    // 场景 A：冷加载双失败 -> 点击「重试」恢复学科 Chip 与列表
    listPlazaSubjects.mockRejectedValueOnce(new Error('subj offline'))
    listPlazaLibraries.mockRejectedValueOnce(new Error('list offline'))
    mounted = mountPlaza()
    await flush()
    expect(mounted.host.querySelectorAll('.plaza-chip')).toHaveLength(0)

    listPlazaSubjects.mockResolvedValueOnce({
      data: { subjects: [{ subject: '数据结构', count: 3 }] },
    })
    listPlazaLibraries.mockResolvedValueOnce({
      data: {
        items: PLAZA_ITEMS,
        pagination: { page: 1, page_size: 12, total_items: 2, total_pages: 1 },
      },
    })
    const retryBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('重试'),
    )
    retryBtn.click()
    await flush()
    expect(mounted.host.querySelectorAll('.plaza-chip').length).toBeGreaterThan(0)
    expect(mounted.host.textContent).toContain('数据结构')

    // 场景 B：新冷加载挂起期间提前点「最新发布」排序，首屏返回的 subjects 仍应保留
    mounted.destroy()
    mounted = null
    clearPlazaCache()

    let resolveInitSubjects
    let resolveInitList
    listPlazaSubjects.mockImplementationOnce(
      () => new Promise((resolve) => { resolveInitSubjects = resolve }),
    )
    listPlazaLibraries.mockImplementationOnce(
      () => new Promise((resolve) => { resolveInitList = resolve }),
    )

    mounted = mountPlaza()
    await nextTick()

    // 在 loadInitial 尚未返回前点击「最新发布」
    listPlazaLibraries.mockResolvedValueOnce({
      data: {
        items: [PLAZA_ITEMS[1]],
        pagination: { page: 1, page_size: 12, total_items: 1, total_pages: 1 },
      },
    })
    const recentBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('最新发布'),
    )
    recentBtn.click()
    await flush()

    resolveInitSubjects({ data: { subjects: [{ subject: '操作系统', count: 5 }] } })
    resolveInitList({
      data: {
        items: PLAZA_ITEMS,
        pagination: { page: 1, page_size: 12, total_items: 2, total_pages: 1 },
      },
    })
    await flush()
    expect(mounted.host.querySelectorAll('.plaza-chip').length).toBeGreaterThan(0)
    expect(mounted.host.textContent).toContain('操作系统')
    // 列表仍保持用户选中的「最新发布」结果（1 张卡），不被过期 init 覆盖
    expect(mounted.host.querySelectorAll('.plaza-card')).toHaveLength(1)
  })
})

describe('PlazaDetailModal 只读预览与一键 Fork 切库', () => {
  it('点预览加载真实 DTO（nodes / from_node->to_node / kb_tree / sample_quizzes.question）并一键 Fork 切入新库', async () => {
    const onOpenLibrary = vi.fn()
    mounted = mountPlaza(onOpenLibrary)
    await flush()

    const previewBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.trim() === '预览'
    )
    expect(previewBtn).toBeTruthy()
    previewBtn.click()
    await flush()

    expect(getPlazaDetail).toHaveBeenCalledWith('lib_pub_ds')
    const dialog = mounted.host.querySelector('dialog')
    expect(dialog).toBeTruthy()
    expect(dialog.textContent).toContain('二叉树')
    expect(dialog.textContent).toContain('二叉搜索树')
    expect(dialog.textContent).toContain('先修')

    // 切到「参考资料」Tab：计数仅统计文件数（1），不把目录节点算成资料数
    const kbTab = [...dialog.querySelectorAll('[role="tab"]')].find((t) =>
      t.textContent.includes('参考资料')
    )
    expect(kbTab.textContent).toContain('参考资料 (1)')
    kbTab.click()
    await flush()
    expect(dialog.textContent).toContain('第三章 树')
    expect(dialog.textContent).toContain('二叉树笔记.md')

    // 切到「样例题目」Tab -> 必须兼容规范 {value,label}、字母前缀正文、倒置 {label,value}、text 键与判断题
    const quizTab = [...dialog.querySelectorAll('[role="tab"]')].find((t) =>
      t.textContent.includes('样例题目')
    )
    quizTab.click()
    await flush()
    expect(dialog.textContent).toContain('满二叉树第 k 层最多有多少个节点？')
    expect(dialog.textContent).toContain('A. 时间复杂度为 O(n)')
    expect(dialog.textContent).toContain('B. AVL 树')
    expect(dialog.textContent).toContain('C. e')
    expect(dialog.textContent).toContain('D. AVL 平衡因子')
    expect(dialog.textContent).toContain('E. 纯字符串选项')
    expect(dialog.textContent).not.toContain('时间复杂度为 O(n). A')
    expect(dialog.textContent).not.toContain('正确. 正确')

    // 点击「一键 Fork 到我的库」
    const forkBtn = [...dialog.querySelectorAll('button')].find((b) =>
      b.textContent.includes('一键 Fork 到我的库')
    )
    expect(forkBtn).toBeTruthy()
    forkBtn.click()
    await vi.waitFor(() => {
      expect(onOpenLibrary).toHaveBeenCalledWith('lib_forked_new')
    })

    expect(forkLibrary).toHaveBeenCalledWith('lib_pub_ds', {}, 'fork_test_idem_001')
    const libStore = useLibraryStore()
    expect(libStore.activeLibraryId).toBe('lib_forked_new')
  })

  it('PlazaDetailModal 头部展示全部多学科标签，且同库重开走 SWR 零闪烁', async () => {
    vi.useFakeTimers()
    mounted = mountPlaza()
    await flush()

    const previewBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.trim() === '预览',
    )
    previewBtn.click()
    await flush()

    const dialog = mounted.host.querySelector('dialog')
    const headerTags = [...dialog.querySelectorAll('.pd-subjects .tag-primary')].map((el) =>
      el.textContent.trim(),
    )
    expect(headerTags).toEqual(['数据结构', '算法', '图论', '动态规划', '离散数学'])

    // 关闭再重开同一个库，即使刷新请求挂起超过 200ms 也不闪「正在加载只读预览」
    const closeBtn = dialog.querySelector('button[aria-label="关闭预览"]')
    closeBtn.click()
    await flush()

    let resolveReopen
    getPlazaDetail.mockImplementationOnce(
      () => new Promise((resolve) => { resolveReopen = resolve }),
    )
    previewBtn.click()
    await nextTick()
    vi.advanceTimersByTime(250)
    await nextTick()

    expect(dialog.textContent).toContain('二叉树')
    expect(dialog.textContent).not.toContain('正在加载只读预览')

    resolveReopen({ data: PLAZA_DETAIL })
    await flush()
  })

  it('PlazaDetailModal 从 lib_pub_ds 切到 lib_pub_os 挂起加载期间清空旧库标题与节点，防止跨库残留', async () => {
    mounted = mountPlaza()
    await flush()

    const previewBtns = [...mounted.host.querySelectorAll('button')].filter(
      (b) => b.textContent.trim() === '预览',
    )
    expect(previewBtns).toHaveLength(2)

    // 先打开 lib_pub_ds
    previewBtns[0].click()
    await flush()
    const dialog = mounted.host.querySelector('dialog')
    expect(dialog.textContent).toContain('数据结构核心精讲')
    expect(dialog.textContent).toContain('二叉树')

    // 关闭后切换预览 lib_pub_os（请求挂起）
    dialog.querySelector('button[aria-label="关闭预览"]').click()
    await flush()

    let resolveOsDetail
    getPlazaDetail.mockImplementationOnce(
      () => new Promise((resolve) => { resolveOsDetail = resolve }),
    )
    previewBtns[1].click()
    await nextTick()

    expect(dialog.textContent).not.toContain('数据结构核心精讲')
    expect(dialog.textContent).not.toContain('二叉树')

    resolveOsDetail({
      data: {
        library: { ...PLAZA_ITEMS[1] },
        graph: {
          nodes: [{ id: 'n_proc', name: '进程调度', subject: '操作系统', summary: 'CPU 调度算法' }],
          edges: [],
        },
        kb_tree: [],
        sample_quizzes: [],
      },
    })
    await flush()
    expect(dialog.textContent).toContain('操作系统原理')
    expect(dialog.textContent).toContain('进程调度')
  })
})
