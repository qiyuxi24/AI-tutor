import axios from 'axios'
import { fmt, ErrorDefs } from '../utils/errorCodes.js'
import { getActiveLibraryId, setActiveLibraryId } from './libraryContext.js'

export { getActiveLibraryId, setActiveLibraryId }

const LIBRARY_SCOPED_PREFIXES = [
  '/api/v1/knowledge',
  '/api/v1/kb',
  '/api/v1/quiz',
  '/api/v1/rag',
]

function isLibraryScopedUrl(url) {
  if (!url) return false
  let path = String(url)
  if (/^https?:\/\//i.test(path)) {
    try {
      path = new URL(path).pathname
    } catch {
      return false
    }
  }
  return LIBRARY_SCOPED_PREFIXES.some(
    (prefix) => path === prefix || path.startsWith(prefix + '/') || path.startsWith(prefix + '?')
  )
}

function hasExplicitLibraryHeader(headers) {
  if (!headers) return false
  if (typeof headers.has === 'function' && headers.has('X-Library-Id')) return true
  if (typeof headers.get === 'function' && headers.get('X-Library-Id')) return true
  return Object.keys(headers).some(
    (k) => k.toLowerCase() === 'x-library-id' && headers[k] != null && headers[k] !== ''
  )
}

// 创建axios实例
// 不设 baseURL，使用相对路径走 Vite 代理（开发环境）或同源部署（生产环境）
// timeout 设为 300s，因为 LLM API 调用可能需要较长时间（含 function calling 多轮）
export const apiClient = axios.create({
  timeout: 300000,
})

// ═══ 公共工具 ═══

/**
 * 401 时的统一处理：清除凭据 + 回到登录墙
 * axios 拦截器和 fetch 流式请求共用此逻辑
 *
 * ⚠️ localStorage 与 Pinia **必须一起清**：authStore 的 token 只在初始化时读过一次
 * localStorage，只清 localStorage 的话 isLoggedIn 仍为 true，用户会停在
 * "看似已登录、但每个请求都 401"的半死状态。
 */
async function handleUnauthorized() {
  // ponytail: 不比对"请求发出时用的 token"，并发旧请求的 401 会把刚换来的新 token
  // 也清掉一次（代价 = 多一次重载，不会坏）。要消除就把请求时的 token 记进
  // config，401 时比对不一致直接忽略。
  let hadSession = Boolean(localStorage.getItem('ai_tutor_token'))
  localStorage.removeItem('ai_tutor_token')
  localStorage.removeItem('ai_tutor_user')
  try {
    // 动态 import 打断 api ↔ store 的静态循环依赖（调用时两边都已加载完毕）
    const { useAuthStore } = await import('../stores/authStore.js')
    const authStore = useAuthStore()
    if (authStore.isLoggedIn) hadSession = true
    authStore.logout()
  } catch {
    // 无活跃 pinia 的场合忽略：localStorage 已清，下面按需重载即可
  }
  // 仅在原先确实持有会话（localStorage token 或 Pinia 登录态）时整页重载回到登录墙：
  //   - 未登录态误发请求返回 401（两端均空）→ 绝不 reload，杜绝无限刷新死循环；
  //   - 另一标签页清了 localStorage、本页 Pinia 仍登录 → 触发一次 reload 回到登录墙。
  if (hadSession) {
    window.location.reload()
  }
}

// ═══ 请求拦截器：自动附加 JWT token 与库作用域 X-Library-Id ═══
apiClient.interceptors.request.use((config) => {
  const token = localStorage.getItem('ai_tutor_token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  if (
    !config.skipLibraryHeader
    && isLibraryScopedUrl(config.url)
    && !hasExplicitLibraryHeader(config.headers)
    && !config.params?.library_id
  ) {
    const libId = getActiveLibraryId()
    if (libId) {
      config.headers['X-Library-Id'] = libId
    }
  }
  return config
})

// 登录/注册接口的 401 是"账号密码错"，不是"会话过期"。
// 必须豁免：否则弹窗里输错密码会触发 handleUnauthorized → 整页重载 → 页面被刷掉、
// 输错密码的提示一闪而过。（/auth/me 不豁免，它 401 就是 token 真的失效了）
// change-password 也豁免：后端旧密码错误返回 400，但万一返回 401（或 token 恰好过期），
// 重载会把用户直接踢回登录墙，改密码的上下文全丢。
const AUTH_ENDPOINTS = ['/auth/login', '/auth/register', '/auth/change-password']

// ═══ 响应拦截器：401 时清除 token 并静默重登 ═══
apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    const url = error.config?.url || ''
    if (error.response?.status === 401 && !AUTH_ENDPOINTS.some((p) => url.includes(p))) {
      handleUnauthorized()
    }
    return Promise.reject(error)
  }
)

// 健康检查
export const healthCheck = () => apiClient.get('/api/health')

// ═══ 用户画像（结构化 v2）═══

/** 获取用户画像（渲染 Markdown + 结构化数据 + 完整度） */
export const getProfile = () => apiClient.get('/api/v1/profile')

/** 兼容旧接口：以 Markdown 文本更新画像（全量替换 / 追加） */
export const updateProfile = (content, op = 'replace') =>
  apiClient.put('/api/v1/profile', { content, op })

/** 追加内容到用户画像（解析合并，只补空缺字段 + 追加观察笔记） */
export const appendProfile = (content) =>
  apiClient.put('/api/v1/profile', { content, op: 'append' })

/** 结构化全量更新画像（表单编辑提交） */
export const saveProfileData = (data) =>
  apiClient.patch('/api/v1/profile', { data })

/** 添加 AI 观察笔记（结构化，带时间戳） */
export const addProfileNote = (content) =>
  apiClient.post('/api/v1/profile/notes', { content })

/** 删除观察笔记 */
export const deleteProfileNote = (noteId) =>
  apiClient.delete(`/api/v1/profile/notes/${noteId}`)

// ═══ 用户头像 ═══
// 必须走 axios 取二进制：原生 <img src="/api/..."> 带不上 Authorization 头
//（token 在 localStorage，由上面的请求拦截器挂），直接写 URL 会 401。
// 调用方拿 blob 后转 objectURL 交给 <img>，见 utils/avatar.js。

/** 取头像图片；未设置时后端返回 404（调用方按"没有头像"处理） */
export const getAvatarBlob = () =>
  apiClient.get('/api/v1/profile/avatar', { responseType: 'blob' })

/** 上传 / 替换头像（multipart，字段名沿用知识库上传约定：file） */
export const uploadAvatarFile = (file) => {
  const form = new FormData()
  form.append('file', file)
  return apiClient.post('/api/v1/profile/avatar', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 60000,
  })
}

/** 恢复默认头像 */
export const deleteAvatar = () => apiClient.delete('/api/v1/profile/avatar')

// ═══ 用户模型管理（每用户自有对话模型）═══
// Key 只在新建/改 Key 时上行一次，之后后端一律只回掩码（api_key_masked）。

/** 取模型列表 + 当前使用 / 当前生效档位 + 系统默认档 */
export const listLlmModels = () => apiClient.get('/api/v1/llm/models')

/** 新建模型 */
export const createLlmModel = (payload) => apiClient.post('/api/v1/llm/models', payload)

/** 改接入参数（会退回"未验证"）/ 停用恢复 */
export const updateLlmModel = (modelId, payload) =>
  apiClient.patch(`/api/v1/llm/models/${modelId}`, payload)

/** 删除模型 */
export const deleteLlmModel = (modelId) => apiClient.delete(`/api/v1/llm/models/${modelId}`)

/** 连通性测试：后端真打一次最小请求，最长等 20s */
export const testLlmModel = (modelId) =>
  apiClient.post(`/api/v1/llm/models/${modelId}/test`, null, { timeout: 30000 })

/** 设为当前使用的模型 */
export const activateLlmModel = (modelId) =>
  apiClient.post(`/api/v1/llm/models/${modelId}/activate`)

/** 取消激活 → 回落系统默认档（对话框里「用系统默认」就是它） */
export const deactivateLlmModel = () =>
  apiClient.post('/api/v1/llm/models/deactivate')

/**
 * 流式发送对话消息（两阶段分离）
 *
 * 阶段1：SSE 逐 token 推送文本回复
 * 阶段2：后台自动执行工具调用 + 图谱分析
 *
 * @param {Array} messages - 完整对话历史 [{role, content}, ...]
 * @param {Object} callbacks - 回调函数集合
 * @param {Function} callbacks.onToken - 收到新 token 时调用 (token: string)
 * @param {Function} callbacks.onThinking - AI 思考过程 (text: string)
 * @param {Function} callbacks.onToolStart - 工具开始执行 (data: {tool, args_head, round})
 * @param {Function} callbacks.onToolResult - 工具执行完毕 (data: {tool, ok, summary, duration_ms, round})
 * @param {Function} callbacks.onAgentStart - Agent 循环开始 (data: {max_rounds})
 * @param {Function} callbacks.onAgentDone - Agent 循环结束 (data: {rounds, total_llm_calls})
 * @param {Function} callbacks.onDone - 流式完成时调用 (fullReply: string)
 * @param {Function} callbacks.onError - 出错时调用 (error: string)
 * @param {string} currentNode - 当前教学位置的知识点 ID（可选）
 * @param {Object|null} sel - 对话选区（见 chatStore.buildSelectionPayload）
 *   `{kb_node_ids, kb_node_name, context_node_ids}`；null = 未选任何资料/知识点
 * @param {string} convId - 前端对话 ID（多端登录下按对话串行；缺省 = 不串行）
 * @param {Object} [options] - 可选库上下文 `{ libraryId?, crossLibrary? }`
 * @returns {AbortController} 用于取消请求
 */
export const sendMessageStream = (
  messages,
  callbacks = {},
  currentNode = '',
  sel = null,
  convId = '',
  options = {},
) => {
  const controller = new AbortController()
  const { onToken, onThinking, onToolStart, onToolResult, onAgentStart, onAgentDone, onDone, onError } = callbacks

  const token = localStorage.getItem('ai_tutor_token')
  const effectiveLibraryId = options?.libraryId || getActiveLibraryId() || null
  const crossLibrary = !!options?.crossLibrary

  // 空数组必须原样发：后端把 `kb_node_ids: []` 定义成"选了范围但里面没文件 → 检索不到
  // 任何东西"，而 `null` 是"不限范围"。旧实现写 `kb?.nodeIds || null`，正好把两者搞反
  // （清空选区反而变成全库检索）。`??` 只兜 null/undefined，不吞空数组。
  const body = JSON.stringify({
    messages,
    current_node: currentNode,
    kb_node_ids: sel?.kb_node_ids ?? null,
    kb_node_name: sel?.kb_node_name ?? null,
    context_node_ids: sel?.context_node_ids ?? null,
    conv_id: convId || null,
    library_id: effectiveLibraryId,
    cross_library: crossLibrary,
  })

  const headers = { 'Content-Type': 'application/json' }
  if (token) {
    headers['Authorization'] = `Bearer ${token}`
  }
  if (effectiveLibraryId) {
    headers['X-Library-Id'] = effectiveLibraryId
  }

  fetch('/api/v1/chat/stream', {
    method: 'POST',
    headers,
    body,
    signal: controller.signal,
  })
    .then(async (response) => {
      if (!response.ok) {
        if (response.status === 401) {
          // 必须先给 UI 一个交代：只 return 的话 onError/onDone 都不触发，
          // chatStore.loading 永远为 true（发送按钮永久禁用、气泡停在"AI 思考中…"），
          // 用户侧就是"对话没反应"（2026-09-26 修）。
          onError?.(fmt(ErrorDefs.COMM.UNKNOWN_RESPONSE,
                        { status: response.status, detail: '登录已过期，已自动重新登录，请重发消息' }))
          handleUnauthorized()
          return
        }
        // 流式错误使用统一的错误码映射
        const text = await response.text().catch(() => '')
        onError?.(fmt(ErrorDefs.COMM.UNKNOWN_RESPONSE, { status: response.status, detail: text || undefined }))
        return
      }

      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      let fullReply = ''
      // 冗余兜底：后端在 [DONE] 前会再带一份最终文本。
      // 正文已改为逐 token 流式下发（llm/stream.py，2026-10-10），但"一片都没收到"
      // 仍可能发生（模型无正文 / 网关不支持流 → 后端只补一帧整段），
      // 那一帧若在事件排空窗口丢失，前端会整条消息都拿不到内容。
      let finalReply = ''
      let buffer = ''

      while (true) {
        const { done, value } = await reader.read()
        if (done) break

        buffer += decoder.decode(value, { stream: true })

        // 解析 SSE 数据行
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''

        for (const line of lines) {
          if (!line.startsWith('data: ')) continue
          const data = line.slice(6).trim()
          if (data === '[DONE]') {
            // 一帧 token 都没收到 → 用冗余帧兜底（否则 onDone 收到空串会当成空回答）
            if (!fullReply && finalReply) {
              fullReply = finalReply
              onToken?.(finalReply)
            }
            onDone?.(fullReply)
            return
          }

          try {
            const parsed = JSON.parse(data)
            // 旧兼容：token 事件（text_delta 转 token 格式）
            if (parsed.token) {
              fullReply += parsed.token
              onToken?.(parsed.token)
            }
            // 新事件类型：按 type 字段路由
            else if (parsed.type === 'thinking') {
              onThinking?.(parsed.text || '')
            }
            else if (parsed.type === 'tool_start') {
              onToolStart?.(parsed)
            }
            else if (parsed.type === 'tool_result') {
              onToolResult?.(parsed)
            }
            else if (parsed.type === 'agent_start') {
              onAgentStart?.(parsed)
            }
            else if (parsed.type === 'agent_done') {
              onAgentDone?.(parsed)
            }
            else if (parsed.type === 'final') {
              // 冗余最终文本（后端在 [DONE] 前补发）：先存下，仅在"一帧 token 都没收到"
              // 时兜底渲染，见下方 [DONE] 处理。
              // （原 `graph_updated` 忽略分支已在重构中移除，未匹配的事件类型本来就自然落空。）
              finalReply = parsed.text || ''
            }
            else if (parsed.error) {
              onError?.(parsed.error)
              return
            }
          } catch {
            // 忽略解析失败的行
          }
        }
      }

      // 流结束但没有 [DONE] 信号
      if (!fullReply && finalReply) {
        fullReply = finalReply
        onToken?.(finalReply)
      }
      onDone?.(fullReply)
    })
    .catch((err) => {
      if (err.name === 'AbortError') return
      onError?.(fmt(ErrorDefs.COMM.NETWORK_ERROR))
    })

  return controller
}
