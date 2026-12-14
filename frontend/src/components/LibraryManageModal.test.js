/**
 * LibraryManageModal.vue + LibrarySwitcher.vue 多学科标签与多源 watch 单测（TDD）：
 *   - 多学科标签编辑器：Enter / , / ， / 「添加」按钮、去重、24 字截断、5 个上限（n/5）、× 删除
 *   - 编辑态 node_subjects 推荐标签点选 + 一键「导入库内学科」
 *   - create / update / publish 同步提交 subjects[] + subject，且更新/发布/撤回清空广场 SWR 缓存
 *   - 多源 watch 回归：同库 store 刷新不重置未保存表单
 *   - LibrarySwitcher 下拉展示主学科 + +N 溢出徽标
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
  listLibraries: vi.fn(),
  createLibrary: vi.fn(),
  updateLibrary: vi.fn(),
  deleteLibrary: vi.fn(),
  publishLibrary: vi.fn(),
  unpublishLibrary: vi.fn(),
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
  createLibrary,
  updateLibrary,
  publishLibrary,
  unpublishLibrary,
} from '../api/libraries.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import {
  clearPlazaCache,
  makePlazaQueryKey,
  readPlazaCache,
  writePlazaListCache,
} from '../utils/plazaCache.js'
import LibraryManageModal from './LibraryManageModal.vue'
import LibrarySwitcher from './LibrarySwitcher.vue'

const flush = async (n = 8) => {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

let mounted

function mountManage(initialProps = {}) {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const pinia = createPinia()
  setActivePinia(pinia)
  const state = reactive({
    visible: true,
    mode: 'create',
    library: null,
    ...initialProps,
  })
  const app = createApp({
    render: () =>
      h(LibraryManageModal, {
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

function mountSwitcher() {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const pinia = createPinia()
  setActivePinia(pinia)
  const app = createApp({
    render: () => h(LibrarySwitcher),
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
  clearPlazaCache()
  listLibraries.mockResolvedValue({
    data: {
      items: [
        {
          id: 'lib_1',
          name: '计算机核心',
          subject: '数据结构',
          subjects: ['数据结构'],
          node_subjects: ['数据结构', '操作系统', '计算机网络', '算法'],
          description: '核心课程',
          visibility: 'private',
          my_role: 'owner',
          node_count: 12,
          doc_count: 3,
        },
      ],
      default_library_id: 'lib_1',
    },
  })
  createLibrary.mockResolvedValue({
    data: { id: 'lib_new', name: '新建多学科库', subjects: ['高等数学', '线性代数'], subject: '高等数学' },
  })
  updateLibrary.mockResolvedValue({ data: { id: 'lib_1' } })
  publishLibrary.mockResolvedValue({ data: { id: 'lib_1', visibility: 'public' } })
  unpublishLibrary.mockResolvedValue({ data: { id: 'lib_1', visibility: 'private' } })
})

afterEach(() => {
  if (mounted) {
    mounted.destroy()
    mounted = null
  }
  clearPlazaCache()
  document.body.innerHTML = ''
  vi.clearAllMocks()
})

describe('LibraryManageModal 多学科标签编辑器与多源 watch', () => {
  it('支持 Enter / , / ， / 添加按钮录入多学科（去重、5 个上限、× 移除），创建时提交 subjects[] 与 subject', async () => {
    mounted = mountManage({ mode: 'create', library: null })
    await flush()

    const nameInput = mounted.host.querySelector('#lm-name')
    nameInput.value = '考研数学合集'
    nameInput.dispatchEvent(new Event('input', { bubbles: true }))

    const tagInput = mounted.host.querySelector('#lm-subject-input')
    expect(tagInput).toBeTruthy()
    expect(mounted.host.textContent).toContain('0/5')

    // 1) 按 Enter 添加
    tagInput.value = '高等数学'
    tagInput.dispatchEvent(new Event('input', { bubbles: true }))
    tagInput.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    await nextTick()

    // 2) 按英文逗号添加（且重复项自动去重）
    tagInput.value = '高等数学'
    tagInput.dispatchEvent(new Event('input', { bubbles: true }))
    tagInput.dispatchEvent(new KeyboardEvent('keydown', { key: ',', bubbles: true, cancelable: true }))
    await nextTick()

    tagInput.value = '线性代数'
    tagInput.dispatchEvent(new Event('input', { bubbles: true }))
    tagInput.dispatchEvent(new KeyboardEvent('keydown', { key: ',', bubbles: true, cancelable: true }))
    await nextTick()

    // 3) 输入中文逗号直接触发拆词添加
    tagInput.value = '概率论，'
    tagInput.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()

    // 4) 点击「添加」按钮
    tagInput.value = '离散数学'
    tagInput.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    const addBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.trim() === '添加',
    )
    expect(addBtn).toBeTruthy()
    addBtn.click()
    await nextTick()

    // 5) 第 5 个超过 24 字符的标签被截断至 24 字符
    const longTag = '一二三四五六七八九十甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳'
    tagInput.value = longTag
    tagInput.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    addBtn.click()
    await nextTick()

    expect(mounted.host.textContent).toContain('5/5')
    expect(tagInput.disabled).toBe(true)

    // 移除第 5 个长标签
    const chips = [...mounted.host.querySelectorAll('.lm-subject-chip')]
    expect(chips).toHaveLength(5)
    expect(Array.from(chips[4].querySelector('.lm-subject-chip-text').textContent.trim())).toHaveLength(24)
    chips[4].querySelector('.lm-chip-remove').click()
    await nextTick()
    expect(mounted.host.textContent).toContain('4/5')
    expect(tagInput.disabled).toBe(false)

    // 提交创建
    const form = mounted.host.querySelector('form.lm-form')
    form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await flush()

    expect(createLibrary).toHaveBeenCalledWith({
      name: '考研数学合集',
      subjects: ['高等数学', '线性代数', '概率论', '离散数学'],
      subject: '高等数学',
      description: '',
    })
  })

  it('编辑态展示 node_subjects 推荐标签与一键「导入库内学科」，发布与更新清空广场缓存且同库刷新不清空表单', async () => {
    const lib = {
      id: 'lib_1',
      name: '计算机核心',
      subject: '数据结构',
      subjects: ['数据结构'],
      node_subjects: ['数据结构', '操作系统', '计算机网络', '算法'],
      description: '核心课程',
      visibility: 'private',
      my_role: 'owner',
    }
    mounted = mountManage({ mode: 'edit', library: lib })
    const libStore = useLibraryStore()
    libStore.libraries = [{ ...lib }]
    await flush()

    // 同库对象引用更新时，不得覆盖用户正在修改的表单
    const nameInput = mounted.host.querySelector('#lm-name')
    nameInput.value = '计算机核心（修订）'
    nameInput.dispatchEvent(new Event('input', { bubbles: true }))
    libStore.libraries = [{ ...lib, doc_count: 9 }]
    await flush()
    expect(nameInput.value).toBe('计算机核心（修订）')

    // 点击推荐标签与「导入库内学科」
    const suggestChips = [...mounted.host.querySelectorAll('.lm-suggest-chip')]
    expect(suggestChips.length).toBe(4)
    const osChip = suggestChips.find((b) => b.textContent.includes('操作系统'))
    osChip.click()
    await nextTick()
    expect(mounted.host.textContent).toContain('2/5')

    const importBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('导入库内学科'),
    )
    expect(importBtn).toBeTruthy()
    importBtn.click()
    await nextTick()
    expect(mounted.host.textContent).toContain('4/5')

    // 预写入广场缓存，验证发布后缓存被清空
    const qk = makePlazaQueryKey({ page: 1 })
    writePlazaListCache('anonymous', qk, {
      items: [{ id: 'old' }],
      pagination: { page: 1, page_size: 12, total_items: 1, total_pages: 1 },
    })
    expect(readPlazaCache('anonymous', qk).list).not.toBeNull()

    // 点击「发布到广场」
    const pubBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('发布到广场'),
    )
    pubBtn.click()
    await flush()

    expect(publishLibrary).toHaveBeenCalledWith('lib_1', {
      subjects: ['数据结构', '操作系统', '计算机网络', '算法'],
      subject: '数据结构',
      description: '核心课程',
    })
    expect(readPlazaCache('anonymous', qk).list).toBeNull()

    // 再次写入缓存，提交保存修改 -> 清空广场缓存并携带多学科
    writePlazaListCache('anonymous', qk, {
      items: [{ id: 'old2' }],
      pagination: { page: 1, page_size: 12, total_items: 1, total_pages: 1 },
    })
    const form = mounted.host.querySelector('form.lm-form')
    form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await flush()

    expect(updateLibrary).toHaveBeenCalledWith('lib_1', {
      name: '计算机核心（修订）',
      subjects: ['数据结构', '操作系统', '计算机网络', '算法'],
      subject: '数据结构',
      description: '核心课程',
    })
    expect(readPlazaCache('anonymous', qk).list).toBeNull()
  })

  it('撤回已发布知识库为私有后同样清空广场 SWR 缓存', async () => {
    const pubLib = {
      id: 'lib_pub_1',
      name: '公开库',
      subject: '数学',
      subjects: ['数学'],
      visibility: 'public',
      my_role: 'owner',
    }
    mounted = mountManage({ mode: 'edit', library: pubLib })
    const libStore = useLibraryStore()
    libStore.libraries = [{ ...pubLib }]
    await flush()

    const qk = makePlazaQueryKey({ page: 1 })
    writePlazaListCache('anonymous', qk, {
      items: [{ id: 'lib_pub_1' }],
      pagination: { page: 1, page_size: 12, total_items: 1, total_pages: 1 },
    })
    expect(readPlazaCache('anonymous', qk).list).not.toBeNull()

    const unpubBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('撤回私有'),
    )
    expect(unpubBtn).toBeTruthy()
    unpubBtn.click()
    await flush()

    expect(unpublishLibrary).toHaveBeenCalledWith('lib_pub_1')
    expect(readPlazaCache('anonymous', qk).list).toBeNull()
  })

  it('输入框仍有未按回车/添加的学科草稿时，直接点创建/保存/发布会自动提交进 subjects 与 subject', async () => {
    // 1) 创建模式直接提交未按回车的草稿
    mounted = mountManage({ mode: 'create', library: null })
    await flush()

    const nameInput = mounted.host.querySelector('#lm-name')
    nameInput.value = '草稿直提库'
    nameInput.dispatchEvent(new Event('input', { bubbles: true }))

    const tagInput = mounted.host.querySelector('#lm-subject-input')
    expect(tagInput.getAttribute('maxlength')).toBe('160')
    tagInput.value = '量子力学'
    tagInput.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()

    mounted.host
      .querySelector('form.lm-form')
      .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await flush()

    expect(createLibrary).toHaveBeenCalledWith({
      name: '草稿直提库',
      subjects: ['量子力学'],
      subject: '量子力学',
      description: '',
    })

    // 2) 编辑模式直接点「发布到广场」与「保存修改」均自动提交未落盘草稿
    mounted.destroy()
    mounted = null

    const editLib = {
      id: 'lib_draft_1',
      name: '物理库',
      subject: '力学',
      subjects: ['力学'],
      description: '基础物理',
      visibility: 'private',
      my_role: 'owner',
    }
    mounted = mountManage({ mode: 'edit', library: editLib })
    const libStore = useLibraryStore()
    libStore.libraries = [{ ...editLib }]
    await flush()

    const editTagInput = mounted.host.querySelector('#lm-subject-input')
    editTagInput.value = '电磁学'
    editTagInput.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()

    const pubBtn = [...mounted.host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('发布到广场'),
    )
    pubBtn.click()
    await flush()
    expect(publishLibrary).toHaveBeenCalledWith('lib_draft_1', {
      subjects: ['力学', '电磁学'],
      subject: '力学',
      description: '基础物理',
    })

    editTagInput.value = '热力学'
    editTagInput.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()

    mounted.host
      .querySelector('form.lm-form')
      .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await flush()
    expect(updateLibrary).toHaveBeenCalledWith('lib_draft_1', {
      name: '物理库',
      subjects: ['力学', '电磁学', '热力学'],
      subject: '力学',
      description: '基础物理',
    })
  })
})

describe('LibrarySwitcher 多学科主标签与 +N 展示', () => {
  it('下拉选项展示主学科标签与 +N 溢出数量', async () => {
    mounted = mountSwitcher()
    const libStore = useLibraryStore()
    libStore.loaded = true
    libStore.activeLibraryId = 'lib_multi'
    libStore.libraries = [
      {
        id: 'lib_multi',
        name: '综合课程库',
        subject: '数据结构',
        subjects: ['数据结构', '操作系统', '计算机网络'],
        visibility: 'public',
        my_role: 'owner',
        node_count: 10,
        doc_count: 2,
      },
    ]
    await flush()

    const trigger = mounted.host.querySelector('.lib-trigger')
    expect(trigger.getAttribute('title')).toContain('数据结构')
    expect(trigger.getAttribute('title')).toContain('操作系统')
    trigger.click()
    await flush()

    const menuText = mounted.host.querySelector('.lib-menu')?.textContent || ''
    expect(menuText).toContain('数据结构')
    expect(menuText).toContain('+2')
  })
})
