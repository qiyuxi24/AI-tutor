/**
 * `api/index.js` 的 401 处理回归（2026-11-17 真机事故）。
 *
 * 事故：登录墙后面仍挂着外壳子组件（`InputArea` 的 `loadModelLabel` 会拉
 * `/llm/models`），无 token → 必然 401 → `handleUnauthorized` 无条件
 * `location.reload()` → 页面重挂 → 再拉 → 再 401……实测 3 分 40 秒 854 次，
 * 表现为「页面不停刷新」。判据在 nginx 访问日志里：194 次 `GET /` 对 195 次
 * `llm/models`，几乎一个页面文档一次模型列表。
 *
 * 修法：401 时若本地**本来就没有** token，说明已在登录墙上，重载毫无收益 → 直接返回。
 *
 * 跑法：cd frontend && npm test
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const TOKEN_KEY = 'ai_tutor_token'
const USER_KEY = 'ai_tutor_user'

// handleUnauthorized 内部是 `await import('../stores/authStore.js')`。若让这条链走真实现，
// 每次都要现编译 authStore + chatStore + crypto + errorCodes（实测单次 100~300ms，冷启动
// 更久），断言就只能靠猜毫秒数——曾经因此把"没有 token 却重载"的 bug 测成 PASS。
// 这里替身化，让 `await` 在一个微任务内落地，时序完全确定。
// 注意：被测的是"要不要 reload"，不是 logout 的实现，替身不影响结论。
const { logoutMock } = vi.hoisted(() => ({ logoutMock: vi.fn() }))
vi.mock('../stores/authStore.js', () => ({ useAuthStore: () => ({ logout: logoutMock }) }))

/**
 * 等 handleUnauthorized 走完它该做的事（logout 被调用）。
 *
 * `logout()` 之后剩下的判断与 `location.reload()` 都在**同一个微任务**里同步执行，
 * 所以轮询（宏任务）观察到 logout 时，reload 已经发生或已经确定不会发生 —— 这是
 * "不重载"这种否定断言唯一可靠的等待点。
 */
async function untilLogout(ms = 5000) {
  const deadline = Date.now() + ms
  while (Date.now() < deadline) {
    if (logoutMock.mock.calls.length) return true
    await new Promise((r) => setTimeout(r, 10))
  }
  return false
}

/** 让一次请求真的走完拦截器：适配器直接吐 401，不碰网络。 */
function failWith401(config) {
  const err = new Error('Request failed with status code 401')
  err.config = config
  err.response = { status: 401, data: { detail: '[E-AUTH-005] 身份凭证无效或已过期，请重新登录' } }
  return Promise.reject(err)
}

describe('apiClient 401 处理：只在"确实有 token 失效"时重载', () => {
  let reload

  beforeEach(async () => {
    localStorage.clear()
    logoutMock.mockClear()
    reload = vi.fn()
    // jsdom 的 location 不可整体替换，只钉住 reload 这一处副作用
    Object.defineProperty(window, 'location', {
      configurable: true,
      writable: true,
      value: { ...window.location, reload },
    })
    const { apiClient } = await import('./index.js')
    apiClient.defaults.adapter = failWith401
  })

  afterEach(() => {
    vi.resetModules()
  })

  it('本地没有 token 时收到 401：不重载（这是自激刷新的根因）', async () => {
    const { apiClient } = await import('./index.js')
    await expect(apiClient.get('/api/v1/llm/models')).rejects.toBeTruthy()
    expect(await untilLogout()).toBe(true) // 处理链确实跑到了 reload 前一步
    expect(reload).not.toHaveBeenCalled()
  })

  it('本地有 token 时收到 401：清凭据并重载一次', async () => {
    localStorage.setItem(TOKEN_KEY, 'stale.jwt.token')
    localStorage.setItem(USER_KEY, JSON.stringify({ id: 1, username: 'alice' }))
    const { apiClient } = await import('./index.js')
    await expect(apiClient.get('/api/v1/llm/models')).rejects.toBeTruthy()
    expect(await untilLogout()).toBe(true)
    expect(reload).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem(TOKEN_KEY)).toBe(null)
    expect(localStorage.getItem(USER_KEY)).toBe(null)
  })

  it('登录端点的 401 豁免：密码输错不该把页面刷掉', async () => {
    localStorage.setItem(TOKEN_KEY, 'some.token')
    const { apiClient } = await import('./index.js')
    await expect(apiClient.post('/api/v1/auth/login', {})).rejects.toBeTruthy()
    // 豁免路径压根不进 handleUnauthorized —— 等 logout 只会白等到超时，
    // 所以这里以"什么都没发生"为断言，靠一次宏任务确认异步链已排空。
    await new Promise((r) => setTimeout(r, 100))
    expect(logoutMock).not.toHaveBeenCalled()
    expect(reload).not.toHaveBeenCalled()
    // 豁免路径不动凭据（用户只是输错了密码）
    expect(localStorage.getItem(TOKEN_KEY)).toBe('some.token')
  })
})
