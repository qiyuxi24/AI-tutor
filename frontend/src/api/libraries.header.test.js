/**
 * apiClient 请求拦截器 X-Library-Id 注入 + sendMessageStream 透传单测：
 *   - /api/v1/knowledge|kb|quiz|rag 自动注入 X-Library-Id
 *   - /api/v1/plaza|auth|libraries|profile|/api/health 不注入
 *   - 显式 headers['X-Library-Id'] / params.library_id / skipLibraryHeader=true 优先不覆盖
 *   - sendMessageStream 第 6 个可选参数透传 library_id 与 cross_library
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { apiClient, sendMessageStream } from './index.js'
import { setActiveLibraryId } from './libraryContext.js'

function memoryStorage() {
  const m = new Map()
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)) },
    removeItem: (k) => { m.delete(k) },
    clear: () => { m.clear() },
  }
}

/** 通过自定义 adapter 捕获最终经请求拦截器处理后的 config */
async function captureRequestConfig(requestFn) {
  let captured = null
  const origAdapter = apiClient.defaults.adapter
  apiClient.defaults.adapter = async (config) => {
    captured = config
    return { data: {}, status: 200, statusText: 'OK', headers: {}, config }
  }
  try {
    await requestFn()
  } finally {
    apiClient.defaults.adapter = origAdapter
  }
  return captured
}

function readHeader(headers, name) {
  if (!headers) return undefined
  if (typeof headers.get === 'function') return headers.get(name)
  const lower = name.toLowerCase()
  const key = Object.keys(headers).find((k) => k.toLowerCase() === lower)
  return key ? headers[key] : undefined
}

beforeEach(() => {
  vi.stubGlobal('localStorage', memoryStorage())
  localStorage.setItem('ai_tutor_token', 'jwt-test')
  setActiveLibraryId('lib_active_01')
})

afterEach(() => {
  setActiveLibraryId('')
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('apiClient X-Library-Id 请求拦截器', () => {
  it.each([
    '/api/v1/knowledge/graph',
    '/api/v1/knowledge/stats',
    '/api/v1/kb/tree',
    '/api/v1/quiz/stats',
    '/api/v1/rag/search',
  ])('自动为库作用域接口 %s 注入 X-Library-Id', async (url) => {
    const cfg = await captureRequestConfig(() => apiClient.get(url))
    expect(readHeader(cfg.headers, 'X-Library-Id')).toBe('lib_active_01')
  })

  it.each([
    '/api/v1/plaza',
    '/api/v1/plaza/subjects',
    '/api/v1/auth/me',
    '/api/v1/libraries',
    '/api/v1/libraries/lib_1/members',
    '/api/v1/profile',
    '/api/health',
  ])('不对非库作用域接口 %s 注入 X-Library-Id', async (url) => {
    const cfg = await captureRequestConfig(() => apiClient.get(url))
    expect(readHeader(cfg.headers, 'X-Library-Id')).toBeUndefined()
  })

  it('显式指定 headers["X-Library-Id"] 时不被活跃库覆盖', async () => {
    const cfg = await captureRequestConfig(() =>
      apiClient.get('/api/v1/knowledge/graph', {
        headers: { 'X-Library-Id': 'lib_explicit_99' },
      })
    )
    expect(readHeader(cfg.headers, 'X-Library-Id')).toBe('lib_explicit_99')
  })

  it('显式指定 params.library_id 时不注入 X-Library-Id', async () => {
    const cfg = await captureRequestConfig(() =>
      apiClient.get('/api/v1/knowledge/graph', {
        params: { library_id: 'lib_param_88' },
      })
    )
    expect(readHeader(cfg.headers, 'X-Library-Id')).toBeUndefined()
  })

  it('设置 skipLibraryHeader: true 时跳过注入', async () => {
    const cfg = await captureRequestConfig(() =>
      apiClient.get('/api/v1/knowledge/graph', { skipLibraryHeader: true })
    )
    expect(readHeader(cfg.headers, 'X-Library-Id')).toBeUndefined()
  })

  it('activeLibraryId 为空时不注入 X-Library-Id', async () => {
    setActiveLibraryId('')
    const cfg = await captureRequestConfig(() => apiClient.get('/api/v1/knowledge/graph'))
    expect(readHeader(cfg.headers, 'X-Library-Id')).toBeUndefined()
  })
})

describe('sendMessageStream 透传 libraryId 与 crossLibrary', () => {
  it('传入第 6 参数 options 时在请求体透传 library_id 和 cross_library', async () => {
    const calls = []
    vi.stubGlobal('fetch', vi.fn((url, opts) => {
      calls.push({ url, headers: opts.headers, body: JSON.parse(opts.body) })
      return new Promise(() => {})
    }))

    sendMessageStream(
      [{ role: 'user', content: '跨库检索问题' }],
      {},
      '',
      null,
      'conv-1',
      { libraryId: 'lib_active_01', crossLibrary: true }
    )
    await Promise.resolve()

    expect(calls).toHaveLength(1)
    expect(calls[0].body.library_id).toBe('lib_active_01')
    expect(calls[0].body.cross_library).toBe(true)
    expect(calls[0].headers['X-Library-Id']).toBe('lib_active_01')
  })

  it('旧调用方不传第 6 参数时保持兼容，cross_library 默认为 false', async () => {
    const calls = []
    vi.stubGlobal('fetch', vi.fn((url, opts) => {
      calls.push({ url, headers: opts.headers, body: JSON.parse(opts.body) })
      return new Promise(() => {})
    }))

    sendMessageStream([{ role: 'user', content: '普通提问' }], {}, '', null, 'conv-2')
    await Promise.resolve()

    expect(calls).toHaveLength(1)
    expect(calls[0].body.cross_library).toBe(false)
  })
})

describe('401 响应拦截器防未登录无限刷新回归', () => {
  it('未登录（localStorage 无 token）遇 401 不触发 window.location.reload', async () => {
    await import('../stores/authStore.js')
    localStorage.removeItem('ai_tutor_token')
    const reload = vi.fn()
    vi.stubGlobal('window', { location: { reload } })

    const origAdapter = apiClient.defaults.adapter
    apiClient.defaults.adapter = async (config) => {
      const err = new Error('Request failed with status code 401')
      err.config = config
      err.response = { status: 401, data: { detail: '未登录' } }
      throw err
    }
    try {
      await expect(apiClient.get('/api/v1/llm/models')).rejects.toThrow()
      // handleUnauthorized 内部有动态 import，稍等一拍确保未异步误调 reload
      await new Promise((r) => setTimeout(r, 30))
    } finally {
      apiClient.defaults.adapter = origAdapter
    }

    expect(reload).not.toHaveBeenCalled()
  })

  it('原本持有 token 时会话过期 401 清除凭据并触发一次 reload（并发 401 去重）', async () => {
    localStorage.setItem('ai_tutor_token', 'expired-jwt')
    const reload = vi.fn()
    vi.stubGlobal('window', { location: { reload } })

    const origAdapter = apiClient.defaults.adapter
    apiClient.defaults.adapter = async (config) => {
      const err = new Error('Request failed with status code 401')
      err.config = config
      err.response = { status: 401, data: { detail: 'token expired' } }
      throw err
    }
    try {
      await Promise.allSettled([
        apiClient.get('/api/v1/llm/models'),
        apiClient.get('/api/v1/knowledge/stats'),
      ])
      await vi.waitFor(() => {
        expect(reload).toHaveBeenCalledTimes(1)
      })
      await new Promise((r) => setTimeout(r, 20))
      expect(reload).toHaveBeenCalledTimes(1)
    } finally {
      apiClient.defaults.adapter = origAdapter
    }

    expect(localStorage.getItem('ai_tutor_token')).toBeNull()
  })

  it('其他标签页清掉 localStorage 但本页 Pinia 仍登录时，遇 401 仍触发一次 reload 回到登录墙', async () => {
    const { createPinia, setActivePinia } = await import('pinia')
    const { useAuthStore } = await import('../stores/authStore.js')
    setActivePinia(createPinia())
    const authStore = useAuthStore()
    authStore.token = 'stale-in-memory-token'
    localStorage.removeItem('ai_tutor_token')

    const reload = vi.fn()
    vi.stubGlobal('window', { location: { reload } })

    const origAdapter = apiClient.defaults.adapter
    apiClient.defaults.adapter = async (config) => {
      const err = new Error('Request failed with status code 401')
      err.config = config
      err.response = { status: 401, data: { detail: 'token expired' } }
      throw err
    }
    try {
      await expect(apiClient.get('/api/v1/llm/models')).rejects.toThrow()
      await vi.waitFor(() => {
        expect(reload).toHaveBeenCalledTimes(1)
      })
    } finally {
      apiClient.defaults.adapter = origAdapter
      setActivePinia(undefined)
    }

    expect(authStore.isLoggedIn).toBe(false)
  })
})
