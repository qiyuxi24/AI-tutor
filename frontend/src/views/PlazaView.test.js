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
import PlazaView from './PlazaView.vue'

const PLAZA_ITEMS = [
  {
    id: 'lib_pub_ds',
    name: '数据结构核心精讲',
    subject: '数据结构',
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
  if (mounted) {
    mounted.destroy()
    mounted = null
  }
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
})
