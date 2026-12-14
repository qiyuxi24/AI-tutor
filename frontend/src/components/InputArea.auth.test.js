/**
 * InputArea.vue 未登录态安全隔离回归单测：
 *   - 未登录时挂载不得请求需要 JWT 的 /api/v1/llm/models（防止 401 刷新死循环）
 *   - 未登录或 libraryStore 未加载时不得展示「他人库只读问答」胶囊
 *   - 登录完成后自动补拉模型标签并显示跨库检索胶囊
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../api/index.js', () => ({
  listLlmModels: vi.fn(() =>
    Promise.resolve({ data: { models: [{ id: 'm1', name: 'MiniMax-M3' }], active_id: 'm1' } })
  ),
  apiClient: {
    get: vi.fn(() => Promise.resolve({ data: {} })),
    post: vi.fn(() => Promise.resolve({ data: {} })),
    put: vi.fn(() => Promise.resolve({ data: {} })),
    patch: vi.fn(() => Promise.resolve({ data: {} })),
    delete: vi.fn(() => Promise.resolve({ data: {} })),
  },
}))

vi.mock('../stores/chatStore', () => ({
  useChatStore: () => ({
    loading: false,
    selection: { docs: [], nodes: [] },
    send: vi.fn(),
    stopGenerating: vi.fn(),
    toggleSelectionItem: vi.fn(),
    clearSelection: vi.fn(),
  }),
}))

vi.mock('../api/libraries.js', () => ({
  listLibraries: vi.fn(() => Promise.resolve({ data: { items: [], default_library_id: '' } })),
}))

import { listLlmModels } from '../api/index.js'
import { useAuthStore } from '../stores/authStore.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import InputArea from './InputArea.vue'

function memoryStorage() {
  const m = new Map()
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)) },
    removeItem: (k) => { m.delete(k) },
    clear: () => { m.clear() },
  }
}

describe('InputArea 未登录态门禁回归', () => {
  let host
  let app

  beforeEach(() => {
    vi.stubGlobal('localStorage', memoryStorage())
    vi.clearAllMocks()
  })

  afterEach(() => {
    app?.unmount()
    host?.remove()
    vi.unstubAllGlobals()
  })

  it('未登录挂载不调用 listLlmModels，且不显示他人库只读问答胶囊；登录后自动拉取', async () => {
    host = document.createElement('div')
    document.body.appendChild(host)
    const pinia = createPinia()
    setActivePinia(pinia)
    const authStore = useAuthStore()
    const libStore = useLibraryStore()

    app = createApp({ render: () => h(InputArea) })
    app.directive('click-outside', {})
    app.use(pinia)
    app.mount(host)
    await nextTick()
    await Promise.resolve()

    expect(listLlmModels).not.toHaveBeenCalled()
    expect(host.textContent).not.toContain('他人库只读问答')
    expect(host.querySelector('.cross-lib-btn')).toBeNull()

    // 模拟登录成功 + 库列表就绪
    authStore.token = 'jwt-ok'
    libStore.loaded = true
    libStore.libraries = [{ id: 'lib_1', my_role: 'owner', name: '主库' }]
    libStore.activeLibraryId = 'lib_1'
    await nextTick()
    await Promise.resolve()

    expect(listLlmModels).toHaveBeenCalledTimes(1)
    expect(host.querySelector('.cross-lib-btn')).toBeTruthy()
    expect(host.textContent).toContain('跨库检索')
  })
})
