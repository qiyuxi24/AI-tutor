/**
 * NodeDetail + DocWorkspace 节点编辑锁与乐观并发冲突单测（TDD）：
 *   1. 纯阅读不抢锁，展示 version 与 created_by_name / updated_by_name 署名
 *   2. 点击「编辑」经 DocWorkspace.beforeEdit 调 POST /lock 抢锁，退出时携带 lock_token 调 DELETE /lock 释锁
 *   3. 抢锁遇 409 [E-LIB-008] 保持只读，展示「{holder_name} 正在编辑此节点」，owner 展示「强制解锁」
 *   4. 保存透传 expected_version，遇 409 [E-LIB-009] 保留草稿不丢字并展示「刷新最新内容」操作条
 *   5. !canStudy 隐藏「去学习」与小节学习条，替换为「Fork 后开始学习」；!canWrite 隐藏编辑按钮
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../api/libraries.js', () => ({
  listLibraries: vi.fn(),
  getNodeLock: vi.fn(),
  acquireNodeLock: vi.fn(),
  releaseNodeLock: vi.fn(),
  releaseNodeLockKeepalive: vi.fn(),
  forkLibrary: vi.fn(),
  makeIdempotencyKey: vi.fn(() => 'fork_nd_001'),
}))

vi.mock('../api/kb.js', () => ({
  fetchNodeDetail: vi.fn(),
  fetchNodeSection: vi.fn(),
  fetchNodeQuizzes: vi.fn(() => Promise.resolve({ data: { quizzes: [] } })),
  generateSectionQuiz: vi.fn(),
  saveNodeSection: vi.fn(),
  updateSectionLearn: vi.fn(),
  getNodeVideoSources: vi.fn(() => Promise.resolve({ data: { sources: [] } })),
}))

vi.mock('../utils/feedback.js', () => ({
  notifySuccess: vi.fn(),
  notifyError: vi.fn(),
  notifyInfo: vi.fn(),
  notifyWarning: vi.fn(),
  confirmAction: vi.fn(() => true),
}))

// 用轻量 textarea 替身替代 Vditor，测试真实的 DocWorkspace + NodeDetail 交互与草稿保留
vi.mock('./DocEditor.vue', () => ({
  default: {
    name: 'DocEditor',
    props: ['modelValue', 'mode'],
    emits: ['update:modelValue', 'ready'],
    template:
      '<textarea class="test-editor-input" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
}))

vi.mock('./VideoSourceCard.vue', () => ({
  default: { name: 'VideoSourceCard', render: () => null },
}))

import {
  listLibraries,
  getNodeLock,
  acquireNodeLock,
  releaseNodeLock,
} from '../api/libraries.js'
import { fetchNodeDetail, fetchNodeSection, saveNodeSection } from '../api/kb.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import NodeDetail from './NodeDetail.vue'

const SAMPLE_NODE = {
  id: 'n_quicksort',
  name: '快速排序',
  has_sections: true,
  version: 5,
  created_by: 1,
  created_by_name: 'alice',
  updated_by: 2,
  updated_by_name: 'bob',
  lock: { locked: false, node_id: 'n_quicksort' },
  sections: [
    { id: 's1', title: '分治思想', kind: 'definition', status: 'filled', learn: {} },
    { id: 's2', title: '复杂度分析', kind: 'method', status: 'filled', learn: {} },
  ],
}

const flush = async (n = 6) => {
  for (let i = 0; i < n; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

async function mountNodeDetail({ role = 'owner', nodeInfo = SAMPLE_NODE, onSaveContent = null } = {}) {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const pinia = createPinia()
  setActivePinia(pinia)

  listLibraries.mockResolvedValue({
    data: {
      items: [
        {
          id: 'lib_1',
          name: '算法库',
          owner_id: role === 'owner' ? 1 : 9,
          owner_username: role === 'owner' ? 'alice' : 'owner_x',
          my_role: role,
          is_default: true,
        },
      ],
      default_library_id: 'lib_1',
    },
  })
  const libStore = useLibraryStore()
  await libStore.init()

  const onClose = vi.fn()
  const onRefresh = vi.fn()
  const app = createApp({
    render: () =>
      h(NodeDetail, {
        nodeInfo,
        visible: true,
        onClose,
        onRefresh,
        ...(onSaveContent ? { onSaveContent } : {}),
      }),
  })
  app.use(pinia)
  app.mount(host)
  await flush(8)
  return {
    host,
    libStore,
    onClose,
    onRefresh,
    destroy() {
      app.unmount()
      host.remove()
    },
  }
}

function findButton(host, text) {
  return [...host.querySelectorAll('button')].find((b) => b.textContent.trim().includes(text))
}

let mounted

beforeEach(() => {
  localStorage.setItem('ai_tutor_user', JSON.stringify({ id: 1, username: 'alice' }))
  fetchNodeSection.mockResolvedValue({
    data: {
      id: 's1',
      title: '分治思想',
      content: '原始内容：选择一个枢轴划分数组。',
      version: 5,
      created_by: 1,
      created_by_name: 'alice',
      updated_by: 2,
      updated_by_name: 'bob',
      lock: { locked: false, node_id: 'n_quicksort' },
    },
  })
  acquireNodeLock.mockResolvedValue({
    data: {
      locked: true,
      node_id: 'n_quicksort',
      library_id: 'lib_1',
      holder_id: 1,
      holder_name: 'alice',
      section_id: 's1',
      ttl_seconds: 120,
      is_mine: true,
      lock_token: 'lt_token_xyz',
    },
  })
  releaseNodeLock.mockResolvedValue({ data: { released: true, node_id: 'n_quicksort' } })
  getNodeLock.mockResolvedValue({ data: { locked: false, node_id: 'n_quicksort' } })
  saveNodeSection.mockResolvedValue({
    data: { status: 'ok', version: 6, updated_by: 1, updated_by_name: 'alice' },
  })
})

afterEach(() => {
  if (mounted) {
    mounted.destroy()
    mounted = null
  }
  document.body.innerHTML = ''
  localStorage.clear()
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('NodeDetail 节点编辑锁与署名', () => {
  it('纯阅读不抢锁，展示版本号与创建/更新署名', async () => {
    mounted = await mountNodeDetail({ role: 'owner' })

    expect(acquireNodeLock).not.toHaveBeenCalled()
    expect(mounted.host.textContent).toContain('v5')
    expect(mounted.host.textContent).toContain('alice')
    expect(mounted.host.textContent).toContain('bob')
  })

  it('点击编辑经 beforeEdit 抢锁；退出编辑携带 lock_token 释锁', async () => {
    mounted = await mountNodeDetail({ role: 'owner' })

    const editBtn = findButton(mounted.host, '编辑')
    expect(editBtn).toBeTruthy()
    editBtn.click()
    await flush(8)

    expect(acquireNodeLock).toHaveBeenCalledWith(
      'n_quicksort',
      expect.objectContaining({ section_id: 's1' }),
    )
    expect(mounted.host.querySelector('.test-editor-input')).toBeTruthy()

    // 点击取消退出编辑 -> 必须携带 lock_token 释锁
    const cancelBtn = findButton(mounted.host, '取消')
    expect(cancelBtn).toBeTruthy()
    cancelBtn.click()
    await flush(6)

    expect(releaseNodeLock).toHaveBeenCalledWith('n_quicksort', 'lt_token_xyz', { libraryId: 'lib_1' })
    expect(mounted.host.querySelector('.test-editor-input')).toBeNull()
  })

  it('抢锁遇 409 [E-LIB-008] 保持只读并展示持锁人，owner 可点击强制解锁', async () => {
    acquireNodeLock.mockRejectedValueOnce({
      response: {
        status: 409,
        data: { detail: '[E-LIB-008] 该知识点正由 bob 编辑中（剩余约 95 秒）' },
      },
    })
    getNodeLock.mockResolvedValueOnce({
      data: {
        locked: true,
        node_id: 'n_quicksort',
        library_id: 'lib_1',
        holder_id: 2,
        holder_name: 'bob',
        section_id: 's1',
        ttl_seconds: 95,
        is_mine: false,
      },
    })

    mounted = await mountNodeDetail({ role: 'owner' })
    findButton(mounted.host, '编辑').click()
    await flush(8)

    // 未进入编辑态
    expect(mounted.host.querySelector('.test-editor-input')).toBeNull()
    expect(mounted.host.textContent).toContain('bob 正在编辑此节点')

    // owner 旁置「强制解锁」
    const forceBtn = findButton(mounted.host, '强制解锁')
    expect(forceBtn).toBeTruthy()
    forceBtn.click()
    await flush(6)
    expect(releaseNodeLock).toHaveBeenCalledWith('n_quicksort')
  })

  it('保存透传 expected_version；遇 409 [E-LIB-009] 保留用户草稿并展示刷新引导', async () => {
    saveNodeSection.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: '[E-LIB-009] 知识点已被他人更新（当前版本 v6），请刷新获取最新版本后再保存',
        },
      },
    })

    mounted = await mountNodeDetail({ role: 'owner' })
    findButton(mounted.host, '编辑').click()
    await flush(8)

    const textarea = mounted.host.querySelector('.test-editor-input')
    expect(textarea).toBeTruthy()
    textarea.value = '我的未保存草稿：快排三数取中优化'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush(4)

    findButton(mounted.host, '保存').click()
    await flush(8)

    expect(saveNodeSection).toHaveBeenCalledWith(
      'n_quicksort',
      's1',
      '我的未保存草稿：快排三数取中优化',
      5,
    )
    // 冲突时仍在编辑态且草稿保留不丢字
    const stillTextarea = mounted.host.querySelector('.test-editor-input')
    expect(stillTextarea).toBeTruthy()
    expect(stillTextarea.value).toBe('我的未保存草稿：快排三数取中优化')
    expect(mounted.host.textContent).toContain('已被他人更新')
    expect(findButton(mounted.host, '刷新最新内容')).toBeTruthy()
  })

  it('viewer 只读库隐藏「去学习」、学习条与编辑按钮，展示「Fork 后开始学习」', async () => {
    mounted = await mountNodeDetail({ role: 'viewer' })

    expect(findButton(mounted.host, '去学习')).toBeUndefined()
    expect(mounted.host.querySelector('.section-learn-bar')).toBeNull()
    expect(findButton(mounted.host, '编辑')).toBeUndefined()
    expect(findButton(mounted.host, 'Fork 后开始学习')).toBeTruthy()
  })

  it('编辑中切换小节原地续约更新 section_id 不断锁，且 45s 心跳自动续约', async () => {
    vi.useFakeTimers()
    mounted = await mountNodeDetail({ role: 'owner' })

    findButton(mounted.host, '编辑').click()
    await flush(8)
    expect(acquireNodeLock).toHaveBeenCalledTimes(1)

    // 45s 心跳续约：必须带 lock_token
    await vi.advanceTimersByTimeAsync(45_000)
    await flush(4)
    expect(acquireNodeLock).toHaveBeenCalledTimes(2)
    expect(acquireNodeLock).toHaveBeenLastCalledWith(
      'n_quicksort',
      expect.objectContaining({ section_id: 's1', lock_token: 'lt_token_xyz' }),
      { libraryId: 'lib_1' },
    )

    // 切到第 2 节：原地续约更新 section_id='s2'，不调用 releaseNodeLock
    const sec2Btn = findButton(mounted.host, '复杂度分析')
    expect(sec2Btn).toBeTruthy()
    sec2Btn.click()
    await flush(8)

    expect(releaseNodeLock).not.toHaveBeenCalled()
    expect(acquireNodeLock).toHaveBeenLastCalledWith(
      'n_quicksort',
      expect.objectContaining({ section_id: 's2', lock_token: 'lt_token_xyz' }),
      expect.anything(),
    )
  })

  it('初始已由他人持锁的节点：SSE 释锁、所有者强释与 TTL 到期均能清除只读横幅并恢复编辑', async () => {
    vi.useFakeTimers()
    const lockedNode = {
      ...SAMPLE_NODE,
      lock: {
        locked: true,
        node_id: 'n_quicksort',
        library_id: 'lib_1',
        holder_id: 2,
        holder_name: 'bob',
        ttl_seconds: 30,
        is_mine: false,
      },
    }
    fetchNodeSection.mockResolvedValue({
      data: {
        id: 's1',
        title: '分治思想',
        content: '原始内容',
        version: 5,
        lock: lockedNode.lock,
      },
    })

    // (1) SSE locked: false 清除横幅
    mounted = await mountNodeDetail({ role: 'owner', nodeInfo: lockedNode })
    expect(mounted.host.textContent).toContain('bob 正在编辑此节点')
    expect(findButton(mounted.host, '编辑').disabled).toBe(true)

    mounted.libStore.applyLockEvent({
      node_id: 'n_quicksort',
      library_id: 'lib_1',
      locked: false,
      reason: 'released',
    })
    await flush(4)
    expect(mounted.host.textContent).not.toContain('bob 正在编辑此节点')
    expect(findButton(mounted.host, '编辑').disabled).toBe(false)

    // (2) 重新持锁后点击「强制解锁」清除横幅
    mounted.libStore.applyLockEvent(lockedNode.lock)
    await flush(4)
    expect(mounted.host.textContent).toContain('bob 正在编辑此节点')
    findButton(mounted.host, '强制解锁').click()
    await flush(6)
    expect(mounted.host.textContent).not.toContain('bob 正在编辑此节点')
    expect(findButton(mounted.host, '编辑').disabled).toBe(false)

    // (3) 重新持锁后 TTL 30s 到期自动清除横幅
    mounted.libStore.applyLockEvent(lockedNode.lock)
    await flush(4)
    expect(mounted.host.textContent).toContain('bob 正在编辑此节点')
    await vi.advanceTimersByTimeAsync(30_000)
    await flush(4)
    expect(mounted.host.textContent).not.toContain('bob 正在编辑此节点')
    expect(findButton(mounted.host, '编辑').disabled).toBe(false)
  })

  it('编辑中被 SSE 强释锁：真正退出编辑态并展示可复制草稿的恢复横幅', async () => {
    mounted = await mountNodeDetail({ role: 'editor' })

    findButton(mounted.host, '编辑').click()
    await flush(8)
    const textarea = mounted.host.querySelector('.test-editor-input')
    expect(textarea).toBeTruthy()
    textarea.value = '被强释前正在写的宝贵草稿'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush(4)

    // 所有者通过 SSE 强制释放锁
    mounted.libStore.applyLockEvent({
      node_id: 'n_quicksort',
      library_id: 'lib_1',
      locked: false,
      reason: 'force_released',
    })
    await flush(8)

    // 必须真正退出编辑态
    expect(mounted.host.querySelector('.test-editor-input')).toBeNull()
    // 展示恢复草稿横幅与复制草稿按钮
    expect(mounted.host.textContent).toContain('编辑锁已被释放')
    expect(findButton(mounted.host, '复制草稿')).toBeTruthy()
  })

  it('老单 MD 节点遇 409 [E-LIB-009] 点「刷新最新内容」重新拉取服务端正文与版本号', async () => {
    const legacyNode = {
      id: 'n_legacy',
      name: '老节点正文',
      has_sections: false,
      content: '旧版正文 v3',
      version: 3,
      created_by: 1,
      created_by_name: 'alice',
      updated_by: 1,
      updated_by_name: 'alice',
      lock: { locked: false, node_id: 'n_legacy' },
    }
    fetchNodeDetail
      .mockResolvedValueOnce({ data: legacyNode }) // startEdit(full:true)
      .mockResolvedValueOnce({
        data: {
          ...legacyNode,
          content: '服务端最新正文 v4',
          version: 4,
          updated_by: 2,
          updated_by_name: 'carol',
        },
      })
    acquireNodeLock.mockResolvedValueOnce({
      data: {
        locked: true,
        node_id: 'n_legacy',
        library_id: 'lib_1',
        holder_id: 1,
        holder_name: 'alice',
        section_id: '',
        ttl_seconds: 120,
        is_mine: true,
        lock_token: 'lt_legacy_1',
      },
    })

    const onSaveContent = vi.fn(({ onResult }) => {
      onResult({
        response: {
          status: 409,
          data: { detail: '[E-LIB-009] 知识点已被他人更新（当前版本 v4）' },
        },
      })
    })

    mounted = await mountNodeDetail({ role: 'owner', nodeInfo: legacyNode, onSaveContent })
    findButton(mounted.host, '编辑').click()
    await flush(8)

    const textarea = mounted.host.querySelector('.test-editor-input')
    textarea.value = '我的冲突草稿'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush(4)

    findButton(mounted.host, '保存').click()
    await flush(8)
    expect(mounted.host.textContent).toContain('已被他人更新')

    findButton(mounted.host, '刷新最新内容').click()
    await flush(8)

    expect(fetchNodeDetail).toHaveBeenCalledWith('n_legacy')
    expect(mounted.host.textContent).toContain('v4')
    expect(mounted.host.textContent).toContain('carol')
    expect(mounted.host.textContent).toContain('服务端最新正文 v4')
  })

  it('beforeEdit 抢锁成功后 loadText 失败时立即释放锁（防锁与心跳泄漏）', async () => {
    mounted = await mountNodeDetail({ role: 'owner' })
    fetchNodeSection.mockRejectedValueOnce(new Error('network down'))

    findButton(mounted.host, '编辑').click()
    await flush(8)

    expect(acquireNodeLock).toHaveBeenCalledTimes(1)
    expect(releaseNodeLock).toHaveBeenCalledWith('n_quicksort', 'lt_token_xyz', { libraryId: 'lib_1' })
    expect(mounted.host.querySelector('.test-editor-input')).toBeNull()
  })
})
