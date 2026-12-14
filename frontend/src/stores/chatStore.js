/**
 * chatStore.js — 全局状态管理（对话 + 知识图谱）
 *
 * 架构原则：
 *   1. 单一数据源：图谱数据（knowledgeNodes / knowledgeEdges）仅在此 Store 中管理
 *   2. 组件通过 props 消费数据，通过 emit 触发操作
 *   3. 所有图谱 CRUD 操作统一走 Store 方法，组件不直接调用 apiClient
 *   4. SSE 实时更新 + 用户操作后 3 秒抑制机制，避免双重刷新
 *
 * 对话持久化策略（**真相在服务端**，2026-10-31 / 架构审查 P0-1）：
 *   - 历史真相 = 服务端 `conversations.db`：`/chat*` 按 conv_id 从库里组装历史，
 *     回合结束由后端落库（`chat_service._persist_turn`）
 *   - localStorage = **离线缓存**：每次变更立即写，只为秒开/断网可读，
 *     不再上行（曾经"全量 sync"是第二个写入口 → 换设备/清缓存即丢上下文）
 *   - init 时对齐一次：上行本地副本（老用户迁移）+ 采纳服务端权威 + 剔除墓碑
 *   - 空对话（messages.length === 0）不持久化
 *
 * 数据流：
 *   Store.fetchGraph() → knowledgeNodes / knowledgeEdges
 *        ↓ (props)
 *   ForceGraph.vue（纯渲染 + 交互）
 *        ↓ (emit: graph-changed / graph-action)
 *   HomeView.vue（编排层）
 *        ↓ (调用 Store 方法)
 *   Store.xxxGraphAction() → apiClient → 后端 → publish("graph_updated")
 *        ↓                                           ↓
 *   refreshGraph() ←────────────────────── SSE / 轮询
 */

import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { ElMessage } from 'element-plus'
import { sendMessageStream, apiClient } from '../api/index.js'
import { useLibraryStore } from './libraryStore.js'
import { useImStore } from './imStore.js'
// 注：空回复文案改用 E-CLIENT-008（`clientError('CHAT_EMPTY')`）——比通用 E-COMM-007
// 更准确，且直接指向「可重试」；因此不再需要 fmt / ErrorDefs。
import { clientError } from '../utils/errorCodes.js'
import { normalizeEdges } from '../utils/graphNormalize.js'
import { toSec, toMs } from '../utils/time.js'

// 按 user_id 隔离 localStorage，防止切换账号后对话历史泄露
const _uid = (() => {
  try {
    const u = JSON.parse(localStorage.getItem('ai_tutor_user') || 'null')
    return u?.id || 'guest'
  } catch { return 'guest' }
})()
const STORAGE_KEY_CONVERSATIONS = `ai_tutor_conversations_${_uid}`
const STORAGE_KEY_CURRENT = `ai_tutor_current_${_uid}`

/**
 * 开发态信号：后端进程已重载（uvicorn --reload 重启）。
 *
 * 前端代码改动由 Vite HMR 负责；后端代码改动没有任何 HMR 通道，
 * 但**进程重启必然掐断所有 TCP 连接** → 常驻 SSE 断线后重连成功是必要条件，
 * 但**不充分**：网络抖动、反代 300s 读超时同样会断线重连（TODO §2 P1 实测误报）。
 * 因此判据是 `/api/health` 的 `boot_id`（进程级 UUID）真的变了 ——
 * 见 `_checkBackendBoot`。
 * HomeView 监听本事件 → 局部重挂当前视图 + 重拉图谱。
 */
export const BACKEND_RELOADED_EVENT = 'backend-reloaded'

// SSE 断线重连退避：首断 5s，每次翻倍，60s 封顶。
// 定值重连（原实现固定 5s、无上限）在后端长时间不可用时会以 12 次/分的频率
// 无限刷请求，且**登出后依旧继续**（A3-1）。
const SSE_RECONNECT_BASE_MS = 5000
const SSE_RECONNECT_MAX_MS = 60000

// 回前台补偿的去重窗口：`visibilitychange` 与 `focus` 常成对到达（切标签页通常两个都发），
// 没有它每次切换都会打两轮请求。
// ⚠️ 必须是**模块级**状态，不能放 store 闭包：事件源是全局（document/window），
// 而 store 实例可能不止一个（HMR 重挂、测试里每个用例新建）。放在闭包里，旧的、
// 没 dispose 的实例会被同一次事件一起唤醒，去重也就形同虚设 —— 2026-11-10 实测踩到。
const APPEAR_MIN_INTERVAL_MS = 2000
// 建图进度轮询间隔。建图是分钟级任务，3 秒足够"看得出在动"又不会打爆后端
// （后端每次要算一遍 content_status 计数，是纯 SQLite 查询）。
const GRAPH_STATUS_POLL_MS = 3000
let _lastAppearAt = 0   // 模块级：所有 store 实例共享同一个去重窗口
// 全局只挂**一份**监听器，转发给"当前活跃"的 store 实例（见 _installAppearListener）。
// 为什么不每个实例各挂一份：事件源是 document/window 这种全局对象，N 个实例就是
// N 个监听器同时被唤醒 —— 去重窗口只能挡掉时间上的重复，挡不掉"N 个实例各拉一次"。
let _appearTarget = null
let _appearAttached = false

function _appearDispatch() {
  _appearTarget?.()
}

function _attachAppearOnce() {
  if (_appearAttached) return
  if (typeof document === 'undefined' || typeof window === 'undefined') return
  document.addEventListener('visibilitychange', _appearDispatch)
  window.addEventListener('focus', _appearDispatch)
  _appearAttached = true
}

function _detachAppear() {
  if (!_appearAttached) return
  document.removeEventListener('visibilitychange', _appearDispatch)
  window.removeEventListener('focus', _appearDispatch)
  _appearAttached = false
}

// 后端 graph_middleware.SUBJECT_UNCLASSIFIED 的对应值。
// 「未分类」= 无学科归属节点的合成分组名，不是真实学科（不出现在学科列表里，
// 但作为一个可选分组出现在 subjectSummaries 中）。
const UNCLASSIFIED_SUBJECT = '未分类'

// 学习路径空值（建议顺序看板）：未选学科 / 拉取失败时用它。
// 冻结：消费方（PathBoard.vue）永远拿到同一结构，不会有人就地改它。
const EMPTY_PATH_BOARD = Object.freeze({
  items: [], recommended: [], stats: {}, subject: null, board: null,
})

function generateId() {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 8)
}

// 时间戳单位换算（秒 ↔ 毫秒）唯一实现在 utils/time.js —— 别再在这里另定义阈值，
// 历史上第二份阈值（1e11）与这份（1e12）差一个数量级，会把「老的秒」和「新的毫秒」
// 判成同一档。re-export 只是让既有调用方沿用原导入路径。
export { toSec, toMs }

function todayLabel(date) {
  const d = new Date(date)
  const now = new Date()
  const sameDay = d.toDateString() === now.toDateString()
  const yesterday = new Date(now)
  yesterday.setDate(yesterday.getDate() - 1)
  const sameYesterday = d.toDateString() === yesterday.toDateString()
  if (sameDay) return '今天'
  if (sameYesterday) return '昨天'
  return `${d.getMonth() + 1}/${d.getDate()}`
}

export const useChatStore = defineStore('chat', () => {
  const libraryStore = useLibraryStore()
  const imStore = useImStore()
  // ─── 对话状态 ───
  const conversations = ref([])
  const currentId = ref(null)
  const currentNode = ref('')  // 当前教学位置的知识点 ID（可选）
  const loading = ref(false)
  // 对话上下文选区（用户选进输入框的知识库资料/知识点）不在这里 —— 它挂在对话对象上
  // （`conv.selection`），由下方 `selection` computed 暴露。放在这里的任何全局 ref 都会
  // 让 A 对话的选区串到 B 对话去（旧 `kbContext` 就是这么错的）。
  // 知识库变更序号：视频课程导入等**后台长任务**完成后由 SSE 递增，
  // 知识库面板 watch 它来重新拉目录树（导入是分钟级任务，请求早已返回，只能靠推送）
  const kbEpoch = ref(0)
  // 视频课程导入进度（**瞬态**：后端不落库，晚到就没有意义）→ 导入页 watch 它渲染步骤条。
  // 只保留最后一条：步骤条是"当前状态"而不是历史。
  const importProgress = ref(null)
  // 正在建图的学科名（空串 = 没有在建图）。**只用于 UI 状态**（按钮转圈/文案），
  // 不承担"结果是否到达"——结果一律以 `graph_updated` 通知为准（见 generateSubjectGraph）。
  const graphGenerating = ref('')
  // 建图进度 {total, filled, percent}（null = 没有在建图 / 还没拿到）。
  // 只由 `GET /kb/graph/status` 轮询喂，**不承担完成判定**（同 graphGenerating）。
  const graphBuildProgress = ref(null)

  // ─── 知识图谱状态 ───
  const knowledgeNodes = ref([])
  const knowledgeEdges = ref([])
  const graphLoaded = ref(false)
  const graphError = ref('')
  // 学科维度：每个学科单独一张图。一次只渲染一个学科（按选中渲染），
  // 不再提供"全量"视图——全量会让图谱随学习不断生长、最终压垮画布与提示词。
  const subjects = ref([])           // 真实学科名列表（不含「未分类」）
  const subjectSummaries = ref([])   // 学科 + 分量统计 [{subject, node_count, mastered_count, mastery_avg}]
  const currentSubject = ref(null)   // 当前选中学科；null = 未选（画布空态，不拉全量）

  // 学习路径（图谱页左侧导航的一个 tab）：一条完整建议顺序 + 每个知识点的前置 / 追溯软提示。
  // 只在 tab 打开时拉取（fetchPathBoard），不在 fetchGraph 里预取 —— 大图会白跑一次。
  // 「下一步」的唯一真值 = pathBoard.recommended 的首项，不再另设全图推荐状态。
  const pathBoard = ref(EMPTY_PATH_BOARD)
  const pathBoardLoading = ref(false)

  // 跨学科总览（学科侧栏顶部汇总行）：/knowledge/stats 无参响应的 overall，
  // 在 fetchSubjects() 里顺手带出，零额外请求。
  const graphOverall = ref(null)   // {node_count, mastered_count, mastery_avg, ...} | null

  // CRUD 操作后 3 秒内忽略 SSE 的 graph_updated 事件，避免双重刷新
  let sseSuppressTimer = null
  // 建图进度轮询句柄（null = 没在轮询）。**必须在 dispose 里清**（A3-3）。
  let graphPollTimer = null

  // ─── 与服务端对齐（只在 init 跑一次） ───
  // 真相归属 = 服务端（2026-10-31，P0-1）：常规对话由 `/chat*` 落库，这里上传本地副本
  // **只是老用户迁移入口**（第一次登录新版本时把 localStorage 里的历史送上去）。
  // 之后 persist 只写本地缓存，不再上行 —— 否则双写又回来了。
  let syncPending = false

  /**
   * 上行本地副本（迁移）并采纳服务端权威状态。
   *
   * 服务端返回的是库里真实状态：本地那份若是旧快照会被拒（不覆盖新消息），
   * 已删对话会出现在 `tombstones` 里（服务端墓碑拒绝写入，本地也要跟着删，
   * 否则下次同步又会把它推上去）。
   */
  async function syncWithServer() {
    if (syncPending) return
    syncPending = true
    try {
      const nonEmpty = conversations.value
        .filter(c => c.messages.length > 0)
        .map(c => ({
          id: c.id,
          title: c.title,
          messages: c.messages,
          // 上行边界：本地毫秒 → 后端秒（后端据此判断这份快照是不是旧的）
          createdAt: toSec(c.createdAt),
          updatedAt: toSec(c.updatedAt || c.createdAt),
        }))
      const { data } = await apiClient.post('/api/v1/conversations/sync', {
        conversations: nonEmpty,
      })
      adoptRemote(data?.conversations, data?.tombstones)
    } catch {
      // 离线 / 未登录：本地缓存继续用，下次 init 再对齐
    } finally {
      syncPending = false
    }
  }

  /**
   * 采纳后端返回的权威版本 —— 防覆盖的**另一半**。
   *
   * 后端 sync 返回的是库里真实状态：本地那份若是旧快照会被拒绝写入，此时必须用
   * 后端的版本刷回来，否则用户在另一端看到的是旧消息、以为消息丢了。
   * 正在流式生成的对话不动（本地才是最新的）。
   *
   * @param {Array} remote   服务端全量对话
   * @param {string[]} tombstones 服务端已删对话 id（本地必须同步删掉）
   */
  function adoptRemote(remote, tombstones = []) {
    let changed = false

    // 墓碑优先：先删本地副本，否则下一步的"服务端没有 = 本地新建"会误判
    if (Array.isArray(tombstones) && tombstones.length) {
      const gone = new Set(tombstones)
      const before = conversations.value.length
      conversations.value = conversations.value.filter(c => !gone.has(c.id))
      if (conversations.value.length !== before) {
        changed = true
        if (gone.has(currentId.value)) {
          currentId.value = conversations.value[0]?.id || ''
        }
      }
    }

    if (!Array.isArray(remote) || remote.length === 0) {
      if (changed) persist()
      return
    }

    for (const r of remote) {
      if (loading.value && r.id === currentId.value) continue
      // 兼容两种命名：本地上行的 payload 是 camelCase，后端 _all_conversations
      // 返回的是 snake_case（updated_at/created_at）——只认一种会让 remoteAt 恒为 0，
      // 远程较新的版本永远判不出来（缺陷 C-4）。
      // 采纳边界：后端秒还原成毫秒，才能与本地（毫秒）比较、供 todayLabel 正确分组。
      const remoteAt = toMs(Number(r.updatedAt ?? r.updated_at) || 0)
      const remoteCreatedAt = toMs(Number(r.createdAt ?? r.created_at) || 0) || Date.now()
      const local = conversations.value.find(c => c.id === r.id)
      if (!local) {
        conversations.value.push({
          id: r.id,
          title: r.title,
          messages: r.messages || [],
          createdAt: remoteCreatedAt,
          updatedAt: remoteAt,
        })
        changed = true
        continue
      }
      const localAt = Number(local.updatedAt) || Number(local.createdAt) || 0
      if (remoteAt > localAt) {
        local.messages = r.messages || []
        local.title = r.title
        local.updatedAt = remoteAt
        changed = true
      }
    }
    if (changed) persist()
  }

  /**
   * 墓碑删除后端对话（P0-1/S3）
   *
   * 服务端是软删：行留着当墓碑，另一台设备下次对齐时才知道"这条被删了"，
   * 否则它会把本地副本再推上来（复活）。所以这里必须真的发出去、且失败要可见。
   * @returns {Promise<boolean>} 是否删除成功（离线/失败 → false，本地仍删）
   */
  async function deleteFromBackend(convId) {
    try {
      await apiClient.delete(`/api/v1/conversations/${encodeURIComponent(convId)}`)
      return true
    } catch {
      return false
    }
  }

  // ════════════════════════════════════════════════════════════════
  //  图谱数据获取
  // ════════════════════════════════════════════════════════════════

  /**
   * 从后端按需获取图谱数据，统一做字段映射。
   * 请求粒度由当前学科/板块状态决定（middleware 按需切片）：
   *   - 未选学科   → 清空画布（不再拉全量，见下方注释）
   *   - 仅学科     → 整学科图
   *   - 学科+板块  → 板块局部子图
   *
   * 边的 source/target 在后端可能是 from_node/to_node，统一转为 source/target。
   *
   * @param {boolean} force - 强制刷新（忽略 graphLoaded 守卫）
   */
  async function fetchGraph(force = false) {
    if (!force && graphLoaded.value) return
    // 一次只渲染一个学科：未选中学科时不请求全量图（避免图谱无限生长），直接清空画布。
    // 选中动作由 ensureSubjectSelected() 在学科列表就绪后自动完成。
    if (!currentSubject.value) {
      knowledgeNodes.value = []
      knowledgeEdges.value = []
      graphError.value = ''
      graphLoaded.value = true
      return
    }
    try {
      const { data } = await apiClient.get('/api/v1/knowledge/graph', {
        params: { subject: currentSubject.value },
      })
      knowledgeNodes.value = (data.nodes || []).map(n => ({
        ...n,
        level: (n.tags || []).find(t => ['一级','二级','三级'].includes(t)) || '一级'
      }))
      // ★ 字段映射的唯一实现 = utils/graphNormalize.normalizeEdge
      // （原先这里 / forceGraphEngine / ForceGraph.vue 各写一遍，漏改一处就画不出边）
      knowledgeEdges.value = normalizeEdges(data.edges)
      graphLoaded.value = true
      graphError.value = ''
      // 注：路径类数据（建议顺序）改在「学习路径」tab 打开时按需拉（fetchPathBoard）——
      // 原先这里无条件拉全量拓扑序（每个节点的 name/mastery/summary），
      // 而消费它的图内高亮已撤掉 → 白跑一次请求。
      // 学科分量统计由 refreshGraph → fetchSubjects 刷新（那里也发 GET /knowledge/stats）。
    } catch (e) {
      graphError.value = clientError('GRAPH_LOAD')
    }
  }

  /**
   * 获取「学习路径」分层看板数据：当前切片的先修分层。
   *
   * 切片口径**必须与 fetchGraph 一致**（同一 subject/board），否则面板里会出现
   * 画布上没有的知识点、而画布上的又不在表里。
   * 只在切到「学习路径」tab 时调（见 HomeView 的 watch），不做预取。
   */
  async function fetchPathBoard() {
    if (!currentSubject.value) {
      pathBoard.value = EMPTY_PATH_BOARD
      return
    }
    pathBoardLoading.value = true
    try {
      // 只按学科切片。**不要**在这里引用 currentBoard：store 里根本没有这个状态
      // （前端目前没有板块选择器），引用它会在请求发出前就抛 ReferenceError —— 而下面的
      // catch 会把它当成“拉取失败”静默降级 —— 表现为学习路径面板永远是空态。
      // 2026-09-29 实测：/knowledge/path-board 本身 200、返回 9 条，store 却始终是 EMPTY_PATH_BOARD。
      // 后端的 board 参数继续保留，将来加了板块选择器再把这里补上。
      const { data } = await apiClient.get('/api/v1/knowledge/path-board', {
        params: { subject: currentSubject.value },
      })
      pathBoard.value = data || EMPTY_PATH_BOARD
    } catch (e) {
      // 拉取失败不影响图谱使用：降级为空表（面板自己显示空态），但要留痕 ——
      // 静默吞错会让这种“永远空态”极难定位。
      console.warn('[path-board] 拉取失败，学习路径降级为空表', e)
      pathBoard.value = EMPTY_PATH_BOARD
    } finally {
      pathBoardLoading.value = false
    }
  }

  /**
   * 获取学科列表 + 每个学科的分量统计（学科侧栏数据源）。
   *
   * 单请求来源：/knowledge/stats 的 by_subject 已含全部学科及聚合
   * （唯一实现 = graph_middleware.compute_stats），因此不必再设 subjects 接口。
   * 同一响应的 overall 顺手存进 graphOverall（跨学科汇总行用），零额外请求。
   *
   * by_subject 可能含「未分类」（无学科归属节点的合成项）：保留在
   * subjectSummaries 供侧栏渲染，但从 subjects 剔除——subjects 的契约是
   * "真实学科名列表"（不含「未分类」）。
   */
  async function fetchSubjects() {
    try {
      const { data } = await apiClient.get('/api/v1/knowledge/stats')
      // unclassified 标记「未分类」合成项，供侧栏做差异化渲染（无需组件再认字符串）
      subjectSummaries.value = (data.by_subject || []).map(s => ({
        ...s,
        unclassified: s.subject === UNCLASSIFIED_SUBJECT,
      }))
      subjects.value = subjectSummaries.value
        .map(s => s.subject)
        .filter(s => s && s !== UNCLASSIFIED_SUBJECT)
      graphOverall.value = data.overall || null
    } catch {
      // 静默失败
    }
  }

  /**
   * 保证「当前选中学科」始终有效——一次只渲染一个学科，不允许停在全量视图。
   *
   * 三种情况：
   *   - 已选且仍存在            → 不动
   *   - 已选但已消失（学科被删或改名）→ 回退到第一个学科
   *   - 未选（首次进入/图从空变非空）→ 自动选中第一个学科
   * 学科列表为空（新用户、图空）→ 保持 null，画布空态由 fetchGraph 处理。
   *
   * @returns {Promise<boolean>} 本次是否**已经动过图**（拉取或清空）。true = 调用方
   *   别再 fetchGraph（后两个分支内部已经做过）；false = 当前学科原样保留、这里
   *   没碰图，由调用方自己决定拉不拉。
   */
  async function ensureSubjectSelected() {
    const names = subjectSummaries.value.map(s => s.subject)
    if (currentSubject.value && names.includes(currentSubject.value)) return false
    currentSubject.value = null   // 置空，避免 setSubject 因"值未变"提前返回
    if (names.length) {
      await setSubject(names[0])
    } else {
      await fetchGraph(true)      // 无学科 → 清空画布
    }
    return true
  }

  /**
   * 切换当前查看的学科（每个学科单独一张图）。
   * @param {string|null} subject - 学科名（含「未分类」）；null = 未选中（画布空态）
   */
  async function setSubject(subject) {
    if (currentSubject.value === subject) return
    currentSubject.value = subject || null
    graphLoaded.value = false
    await fetchGraph(true)
  }

  // 图谱只渲染最小节点（原子知识点）与关系边：主题层与聚合下钻已下线（2026-09-27）。
  const displayNodes = computed(() => knowledgeNodes.value)
  const displayEdges = computed(() => knowledgeEdges.value)

  /**
   * 从学科书籍生成知识图谱（AI 直接写库）。
   * 勾选文件夹时，新节点会归入该文件夹同名的知识板块。
   *
   * ⚠️ **不要把 HTTP 响应当作"建完了"**（2026-11-10 修）：建图实测要 15 分钟量级，
   * 而这里（以及 axios 默认、Vite 代理）的 timeout 是 300s —— 长任务必然先超时；
   * 用户中途切页面 / 刷新 / 断线时响应更是没人接。旧实现把 `fetchGraph` 挂在响应之后，
   * 于是后台明明建完了、前端却纹丝不动，**只能手动刷新**。
   *
   * 现在：响应只当"顺手拿到的明细"（小书秒回时有用），**完成信号一律以
   * `graph_updated` 通知为准**（后端在 `finally` 里 `notify` 落库再推，见
   * `api/v1/kb.py::generate_graph`）。超时/断线在这里**不当失败** —— 那是"结果还没到"。
   *
   * @param {string} subject - 学科名（如 '数据结构'）
   * @param {number[]} nodeIds - KB 中的文件/文件夹节点 ID 列表
   * @returns {Promise<Object|null>} 响应体；未拿到（超时等）→ null
   */
  async function generateSubjectGraph(subject, nodeIds) {
    graphGenerating.value = subject
    graphBuildProgress.value = null
    startGraphStatusPoll()   // 进度条从"还在跑"就开始喂，别等刷新
    try {
      const { data } = await apiClient.post('/api/v1/kb/graph/generate', {
        subject,
        node_ids: nodeIds,
      }, { timeout: 300000 })  // 生成可能较慢
      return data
    } catch (e) {
      // 超时（ECONNABORTED）/ 代理掐断 / 断网：**不是建图失败**，后端仍在跑，
      // 结果会由 graph_updated 通知送达。真失败也走同一条通知（payload.ok=false）。
      console.warn('[graph-generate] 未拿到响应，等待 graph_updated 通知：', e?.message || e)
      return null
    }
  }

  /**
   * 删除整个学科图谱（节点 / 关系 / 主题 / 节点正文），**知识库中的教材原文不受影响**。
   *
   * 删除后走 refreshGraph：重拉学科列表 + ensureSubjectSelected —— 当前学科已消失时
   * 自动回退到剩余的第一个学科（该分支已存在，见 ensureSubjectSelected 注释）。
   *
   * @param {string} subject - 学科名（「未分类」是后端合成分组，会被后端 400 拒绝）
   * @returns {Promise<Object>} API 响应（deleted_nodes / deleted_edges / deleted_themes）
   */
  async function deleteSubjectGraph(subject) {
    const { data } = await apiClient.delete('/api/v1/knowledge/graph', { params: { subject } })
    await refreshGraph(true)
    return data
  }

  /**
   * 学科改名：只改课名（节点 subject + tags 里的旧名 + 主题树归属），知识点内容不动。
   *
   * 正看着的就是被改名的学科时，**先**把本地 currentSubject 换成新名再刷新 —— 否则
   * refreshGraph 里的 ensureSubjectSelected 发现旧名已不存在，会把视图切到别的学科。
   *
   * @param {string} oldName
   * @param {string} newName
   * @returns {Promise<Object>} API 响应（renamed_nodes / renamed_themes）
   */
  async function renameSubject(oldName, newName) {
    const { data } = await apiClient.patch('/api/v1/knowledge/subject', {
      old_name: oldName,
      new_name: newName,
    })
    if (currentSubject.value === oldName) currentSubject.value = newName
    await refreshGraph(true)
    return data
  }

  /**
   * 刷新图谱数据。
   * 强制重新 fetch，如果是用户操作触发的刷新则抑制 SSE 3 秒避免双重刷新。
   *
   * @param {boolean} fromUserAction - 是否由用户操作（CRUD）触发
   */
  async function refreshGraph(fromUserAction = false) {
    // 学科列表与分量统计可能因 CRUD 变化（新增学科、节点数变动）→ 刷新收藏栏
    await fetchSubjects()
    // 图从空变非空（如对话中新建首个节点）时自动选中学科，否则会停在空态。
    //
    // 只拉一次：ensureSubjectSelected 自己动过图时（自动选中 → setSubject → fetchGraph(true)；
    // 或列表为空 → fetchGraph(true) 清画布）不必再补。这里是 refreshGraph 不是 init，
    // **不能**靠 graphLoaded 守卫兜底 —— 那次传的是 force=true，守卫根本不生效，
    // 旧实现因此在未选学科时连发 2 个图请求（第二个纯浪费）。
    // 反过来，返回 false 表示当前学科原样保留、那边没碰图 —— refreshGraph 的定位是
    // "后台数据变了必须重拉"，这次 force 由这里补上（graphLoaded 已 true 也要拉）。
    const refreshedByEnsure = await ensureSubjectSelected()
    if (!refreshedByEnsure) {
      graphLoaded.value = false
      await fetchGraph(true)
    }
    if (fromUserAction) {
      suppressSSE()
    }
  }

  /**
   * 获取单个节点详情（供 HomeView 双击节点时调用）
   * @param {string} nodeId
   * @returns {Promise<Object>} 节点详情对象
   */
  async function fetchNodeDetail(nodeId) {
    const { data } = await apiClient.get(`/api/v1/knowledge/node/${nodeId}`)
    return data
  }

  /**
   * 搜知识点（对话输入框 @ 面板用）。
   *
   * 为什么必须走后端：前端手上只有**当前学科**的切片（`knowledgeNodes` 是
   * `GET /knowledge/graph?subject=…` 的结果）。在输入框里选知识点不该被"我现在在看
   * 哪个学科"限制 —— 用户可能想引用另一个学科的点。
   *
   * 失败返回空数组而不是抛：候选面板是增强项，搜不到就让他继续打字，别弹错误框。
   *
   * @param {string} q - 关键词（空串 = 列最近该学的若干）
   * @param {number} limit
   * @returns {Promise<Array<{id,name,subject,board,summary,mastery}>>}
   */
  async function searchKnowledgeNodes(q = '', limit = 20) {
    try {
      const { data } = await apiClient.get('/api/v1/knowledge/nodes', {
        params: { q, limit },
      })
      return data?.nodes || []
    } catch {
      return []
    }
  }

  // ════════════════════════════════════════════════════════════════
  //  图谱 CRUD 操作（统一入口，组件不应直接调用 apiClient）
  // ════════════════════════════════════════════════════════════════

  /**
   * 创建新节点
   * @param {{ name: string, tags: string[], content?: string }} payload
   * @returns {Promise<Object>} API 响应
   */
  async function createNode(payload) {
    const { data } = await apiClient.post('/api/v1/knowledge/node', payload)
    await refreshGraph(true)
    return data
  }

  /**
   * 更新节点基本信息（名称、标签）
   * @param {string} nodeId
   * @param {{ name?: string, tags?: string[] }} payload
   */
  async function updateNodeInfo(nodeId, payload) {
    await apiClient.put(`/api/v1/knowledge/node/${encodeURIComponent(nodeId)}/info`, payload)
    await refreshGraph(true)
  }

  /**
   * 更新节点内容（Markdown，支持可选乐观并发版本号 expected_version）
   * @param {string} nodeId
   * @param {string | { content: string, expected_version?: number }} payload
   * @param {number|null} [expectedVersion]
   */
  async function updateNodeContent(nodeId, payload, expectedVersion = null) {
    const body = typeof payload === 'string'
      ? { content: payload, ...(expectedVersion != null ? { expected_version: expectedVersion } : {}) }
      : {
          ...(payload || {}),
          ...(expectedVersion != null && payload?.expected_version == null
            ? { expected_version: expectedVersion }
            : {}),
        }
    const { data } = await apiClient.put(`/api/v1/knowledge/node/${nodeId}`, body)
    await refreshGraph(true)
    return data
  }

  /**
   * 删除节点及其所有关联边
   * @param {string} nodeId
   */
  async function deleteNode(nodeId) {
    await apiClient.delete(`/api/v1/knowledge/node/${encodeURIComponent(nodeId)}`)
    await refreshGraph(true)
  }

  /**
   * 创建边
   * @param {{ from: string, to: string, relation?: string, label?: string }} payload
   * @returns {Promise<Object>} API 响应
   */
  async function createEdge(payload) {
    const { data } = await apiClient.post('/api/v1/knowledge/edge', payload)
    await refreshGraph(true)
    return data
  }

  /**
   * 更新边信息（使用数据库 ID，避免索引竞态）
   * @param {number} edgeId - 边的数据库主键 ID
   * @param {{ relation?: string, label?: string }} payload
   */
  async function updateEdge(edgeId, payload) {
    await apiClient.put(`/api/v1/knowledge/edge/${edgeId}`, payload)
    await refreshGraph(true)
  }

  /**
   * 删除边（使用数据库 ID，避免索引竞态）
   * @param {number} edgeId - 边的数据库主键 ID
   */
  async function deleteEdge(edgeId) {
    await apiClient.delete(`/api/v1/knowledge/edge/${edgeId}`)
    await refreshGraph(true)
  }

  // ════════════════════════════════════════════════════════════════
  //  SSE 实时推送
  // ════════════════════════════════════════════════════════════════

  /** 抑制 SSE：CRUD 操作后调用，3 秒内忽略 SSE 事件 */
  function suppressSSE() {
    if (sseSuppressTimer) clearTimeout(sseSuppressTimer)
    sseSuppressTimer = setTimeout(() => { sseSuppressTimer = null }, 3000)
  }

  // ─── 计算属性 ───
  const currentConversation = computed(() =>
    conversations.value.find((c) => c.id === currentId.value) || null
  )

  const currentMessages = computed(() => currentConversation.value?.messages ?? [])

  const currentTitle = computed(() => {
    if (!currentConversation.value) return '新对话'
    return currentConversation.value.title
  })

  const hasConversations = computed(() =>
    conversations.value.some(c => c.messages.length > 0)
  )

  /**
   * 刷新后把「建图还在跑」这个状态接回来（TODO §11.3 / §11.4-B）。
   *
   * 为什么需要：建图已后台化（后端 `runtime.spawn`，见 `api/v1/kb.py::generate_graph`），
   * 刷新/关页**不再取消**它 —— 但 `graphGenerating` 是纯内存 ref，刷新后归零，
   * 按钮显示"一键生成图谱"。用户再点一次会撞 409「上一次建图尚未完成」，
   * 而且完全不知道还要等多久。旧实现在这里靠"任务被取消"掩盖了问题，现在瞒不住了。
   *
   * 只问一次、失败静默：状态查询是锦上添花，**绝不能**把 init 搞挂
   * （后端没升级 / 网络抖动 / 未登录都当"没有在跑"）。
   *
   * 拿到 building=true 后**顺手开轮询**（`GRAPH_STATUS_POLL_MS`）—— 一次快照只能
   * 说明"在跑"，分钟级任务用户要看到数字在动；进度只喂 `graphBuildProgress`，
   * 完成与否仍由 `graph_updated` 通知收口。
   */
  async function restoreGraphBuildStatus() {
    let data = null
    try {
      ({ data } = await apiClient.get('/api/v1/kb/graph/status'))
    } catch { return }
    if (!data?.building) return
    // 学科名可能为空（刚占位、老调用方没传学科）→ 仍要算"生成中"。
    // 占位文案选「上次任务」而不是「生成中」：按钮模板是
    // `生成中（${graphGenerating}）`（KbPanel.vue），套「生成中」会变成"生成中（生成中）"。
    graphGenerating.value = data.subject || '上次任务'
    graphBuildProgress.value = data.progress || null
    startGraphStatusPoll()
  }

  /** 停掉建图进度轮询（幂等）。dispose / 建图完成时都要调。 */
  function stopGraphStatusPoll() {
    if (graphPollTimer) {
      clearInterval(graphPollTimer)
      graphPollTimer = null
    }
  }

  /**
   * 开始轮询建图进度（幂等：已在轮询就不重复挂）。
   *
   * 后端 `GET /kb/graph/status` 的 `progress` 是**增量补全**口径 —— 已有学科会并轨，
   * 所以百分比不是从 0 开始，UI 必须同时显示 `filled/total` 绝对数。
   * `building` 翻 false 就停表：再轮询没有意义（完成提示由 `graph_updated` 给）。
   *
   * **进度推进时顺手重拉画布**（2026-11-16）：建图是分钟级任务，画布原先只在收尾的
   * `graph_updated` 时才刷新 —— 整个过程九个字"生成中"，看着像卡死。现在按
   * `total`（阶段①落了新骨架）/ `filled`（阶段②写完了某个概念）的变化重拉一次，
   * 新节点由内核的入场过渡从半径 0 长出来，骨架转实心 = 这个知识点写完了。
   * 只在数字**变了**时拉：3 秒一拍，多数拍子没有变化，不能无脑刷。
   *
   * 用 `refreshGraph`（而非 `fetchGraph`）：**首次建图时 `currentSubject` 还是 null**
   * （学科列表要等阶段①写入骨架后才有这个学科），靠 refreshGraph → fetchSubjects →
   * ensureSubjectSelected 自动把新学科选中并上屏。这也是最该看到"它在长"的场景。
   * 用户正在看**别的**学科时不动作 —— 后台建的不该掀掉眼前的图。
   */
  function startGraphStatusPoll() {
    if (graphPollTimer) return
    graphPollTimer = setInterval(async () => {
      let data = null
      try {
        ({ data } = await apiClient.get('/api/v1/kb/graph/status'))
      } catch { return }   // 抖动不惩罚：下一拍继续问
      if (!data?.building) {
        graphBuildProgress.value = null
        stopGraphStatusPoll()
        return
      }
      const next = data.progress || null
      const prev = graphBuildProgress.value
      graphBuildProgress.value = next
      const advanced = next && (!prev || next.total !== prev.total || next.filled !== prev.filled)
      const watchingOther = currentSubject.value && data.subject
        && data.subject !== currentSubject.value
      if (advanced && !watchingOther) refreshGraph()
    }, GRAPH_STATUS_POLL_MS)
  }

  // ─── 分组历史（按日期）───
  // 只展示有内容的对话，空对话不出现在历史列表中
  const groupedConversations = computed(() => {
    const groups = {}
    for (const c of conversations.value) {
      // 跳过空对话（防御性过滤，正常情况 persist 已过滤）
      if (c.messages.length === 0) continue
      const label = todayLabel(c.createdAt)
      if (!groups[label]) groups[label] = []
      groups[label].push(c)
    }
    return groups
  })

  // ─── 初始化：本地缓存先上屏，再与服务端对齐（服务端权威） ───
  async function init() {
    // 第 1 步：读 localStorage。解析失败 / 结构异常 → 视为"本地为空"继续，
    // **不再**用一个 try 把后面的「对齐 / 建新对话」全吞掉（缺陷 C-3）。
    // 本地只是**离线快照**：先上屏避免白屏，第 2 步就被服务端状态覆盖。
    let saved = []
    try {
      const raw = localStorage.getItem(STORAGE_KEY_CONVERSATIONS)
      if (raw) {
        const parsed = JSON.parse(raw)
        saved = Array.isArray(parsed) ? parsed.filter(c => c.messages?.length > 0) : []
      }
    } catch {
      saved = []
    }
    conversations.value = saved

    // 第 1.5 步：严格先校验并确立 activeLibraryId，再并发拉取图谱与建图状态，
    // 消除首屏 X-Library-Id 竞态（失败内部降级，不阻断后续初始化）。
    await libraryStore.init()

    // ── 首屏三组请求并发发出（2026-11-16）──
    // 旧实现是一条串行 await 链：一次刷新要等 4 个来回才连得上 SSE。但三者之间
    // **没有**数据依赖，只有组**内**才有（见各组注释）：
    //   ① 会话组        只碰 conversations / currentId / currentNode
    //   ② 学科组        只碰 subjectSummaries / subjects / currentSubject / 图谱
    //   ③ 建图状态组    只碰 graphGenerating / graphBuildProgress（+ 进度轮询）
    // 四个被调用函数各自 try/catch 吞错（见 syncWithServer / fetchSubjects /
    // fetchGraph / restoreGraphBuildStatus），因此这里不存在 rejection 路径 ——
    // Promise.all 不会因为某一组失败而提前短路，降级行为与串行版逐条一致。
    const sessionGroup = (async () => {
      // 第 2 步：与服务端对齐（P0-1/C3a）
      //   上行本地副本 = 老用户迁移入口；返回的是库里权威状态（旧快照被拒、墓碑被剔除）。
      //   对齐完成后本地缓存不再承担"真相"角色，只是下一次离线的底稿。
      await syncWithServer()

      // 第 3 步：恢复当前对话（本地选中的那条若还在就用它，否则取最新一条）
      // ⚠️ 必须留在 sync 之后：两处读的都是**对齐后**的 conversations。
      const cid = localStorage.getItem(STORAGE_KEY_CURRENT)
      if (cid && conversations.value.some((c) => c.id === cid)) {
        currentId.value = cid
      } else if (conversations.value.length > 0) {
        currentId.value = conversations.value[0].id
      }

      // 第 3 步：仍没有当前对话（本地和后端都没有数据）→ 自动创建新对话
      if (!currentId.value) {
        const conv = {
          id: generateId(),
          title: '新对话',
          messages: [],
          createdAt: Date.now(),
        }
        conversations.value.unshift(conv)
        currentId.value = conv.id
      }

      // 回填当前教学位置（缺陷 B-4）：以当前对话的 nodeId 绑定为准，否则刷新后
      // 学习模式会丢失（currentNode 从不持久化）。
      currentNode.value = currentConversation.value?.nodeId || ''
    })()

    const subjectGroup = (async () => {
      // 一次性加载知识图谱：先取学科列表并自动选中一个
      // （一次只渲染一个学科，不再默认拉全量）
      //
      // ensureSubjectSelected 会告诉我们「它自己已经动过图了」：自动选中学科（走
      // setSubject → fetchGraph(true)）与学科为空（清画布）这两个分支内部都已处理，
      // 这里就不必再补一次。只有「当前学科本来就有效、那边什么都没做」时由这里拉。
      // ⚠️ 组内两层顺序都不能动：ensureSubjectSelected 读 subjectSummaries，
      //    必须先 fetchSubjects 落地（②③ 是强依赖）。
      await fetchSubjects()
      if (!(await ensureSubjectSelected())) await fetchGraph()
    })()

    // 建图状态：与上面两组**无数据依赖**，只写 graphGenerating / graphBuildProgress。
    // 建图是后台任务：刷新后要问一次"还在跑吗"，否则按钮显示空闲、用户再点撞 409。
    const buildStatusGroup = restoreGraphBuildStatus()
    // IM 初始会话与未读角标：仅在已持有 token 时并发拉取（未登录零请求、零定时器）。
    const imGroup = localStorage.getItem('ai_tutor_token') ? imStore.init() : Promise.resolve()

    await Promise.all([sessionGroup, subjectGroup, buildStatusGroup, imGroup])

    // 切库联动：切库时清空对话选区并刷新新库学科与图谱（由 libraryStore 按 key 注册，无反向依赖）
    libraryStore.registerAfterSwitchHandler('chat', async () => {
      clearSelection()
      currentSubject.value = null
      graphLoaded.value = false
      await refreshGraph()
    })

    // 连接 SSE，后端数据变更时自动刷新图谱
    // ⚠️ 必须最后：连上就可能立刻收到事件，不能早于上面三组把状态就位。
    // （init = "开始工作"的唯一入口，顺带解除 dispose/disconnectSSE 的永久断开，
    //  否则开发态 HMR 重挂 HomeView 后就再也连不上了）
    sseStopped = false
    hasConnectedOnce = false
    connectSSE()
    // 回前台补偿：切回标签页时补拉一次（后台冻结/睡眠期间推的事件可能没人接）
    _installAppearListener()
  }

  // ─── SSE：监听后端数据变更，自动刷新图谱 ───
  let sseSource = null
  let sseReconnectTimer = null
  // 已确认的后端进程标识（/api/health 的 boot_id）。null = 还没取到过。
  // 判据只能是它变了：断线重连成功与"后端重载"不是同一件事（TODO §2 P1）。
  let sseBootId = null
  let sseStopped = false   // 已显式断开（登出 / 视图卸载）→ 禁止一切（重）连接
  let hasConnectedOnce = false   // 区分首连与断线重连：防首连双拉 IM 会话
  let sseReconnectDelay = SSE_RECONNECT_BASE_MS

  /** 关连接 + 清重连定时器（只清资源，不改"是否允许连接"的意愿） */
  function _closeSSE() {
    if (sseReconnectTimer) {
      clearTimeout(sseReconnectTimer)
      sseReconnectTimer = null
    }
    if (sseSource) {
      sseSource.close()
      sseSource = null
    }
  }

  /**
   * 比对后端进程标识：变了才认为"后端重载了"。
   *
   * 为什么不能只看"重连成功"：前端长连接会因为**网络抖动**、反代读超时、
   * 后台标签页被冻结等原因断开再连上，后端进程却一直没变 —— 旧实现把这些
   * 一律判成重载，于是长耗时回答结束时误弹「后端已重载」并强制重挂视图
   * （TODO §2 P1，2026-11-03 实测）。
   *
   * 拿不到 boot_id（后端还没升级 / 请求失败）→ **什么都不做**：宁可漏一次刷新，
   * 也不要误报一次（误报会冲掉用户正在填的作答）。生产环境不发信号。
   */
  async function _checkBackendBoot() {
    let bootId = null
    try {
      const { data } = await apiClient.get('/api/health')
      bootId = data?.boot_id || null
    } catch { return }
    if (!bootId) return
    const prev = sseBootId
    sseBootId = bootId
    if (prev === null || prev === bootId) return   // 首次取到 / 进程没换
    if (import.meta.env.DEV) {
      window.dispatchEvent(new CustomEvent(BACKEND_RELOADED_EVENT))
    }
  }

  function connectSSE() {
    if (sseStopped) return
    // 清理旧连接和重连定时器
    _closeSSE()
    // 必须已登录才连接 SSE（后端强制认证）
    const token = localStorage.getItem('ai_tutor_token')
    if (!token) return
    try {
      const url = `/api/v1/knowledge/events?token=${encodeURIComponent(token)}`
      sseSource = new EventSource(url)
      sseSource.onopen = () => {
        const isReconnect = hasConnectedOnce
        hasConnectedOnce = true
        sseReconnectDelay = SSE_RECONNECT_BASE_MS   // 连上了 → 退避复位
        // 首连与重连都要补拉离线通知（A2-3）：出题是后台任务（~40s 才回），
        // 断线窗口里产生的 quiz_ready 只能靠后端落库那条路救回来。
        fetchPendingNotices()
        // 首连只记 boot_id；之后每次连上比一次，变了才是真重载。
        _checkBackendBoot()
        // 仅在断线重连后执行 IM 增量与撤回补偿（首连已由 init() 拉过，避免双拉）。
        if (isReconnect) {
          imStore.syncOnReconnect()
        }
      }
      sseSource.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data)
          if (data.type === 'graph_updated') {
            handleGraphUpdated(data)
          } else if (data.type === 'node_lock_changed') {
            // 多人共写节点编辑锁变更（瞬态）→ 转发给唯一真源 libraryStore
            libraryStore.applyLockEvent(data)
          } else if (
            data.type === 'im_message_created'
            || data.type === 'im_message_recalled'
            || data.type === 'im_conversation_updated'
            || data.type === 'im_friend_event'
          ) {
            // IM 实时事件（瞬态，persist=False）→ 转发给唯一真源 imStore
            imStore.applyEvent(data)
          } else if (data.type === 'quiz_ready') {
            // 对话内出题完成（后台任务，约 40s 后到达）→ 追加一条题目消息
            handleQuizReady(data)
          } else if (data.type === 'kb_updated') {
            // 知识库变更完成（视频课程导入等分钟级后台任务）→ 通知知识库面板刷新
            handleKbUpdated(data)
          } else if (data.type === 'import_progress') {
            // 导入进度（瞬态）→ 视频导入页的步骤条消费；其余页面不关心
            importProgress.value = data
          } else if (data.type === 'error') {
            console.warn(`[SSE Error] ${data.code} | ${data.module}: ${data.message}`, data.detail || '')
            // 后台任务（如课程导入）的失败只能经这条通道到达 → 必须浮出来，
            // 否则用户点了「导入」后永远等不到任何结果，也无法区分成功与失败
            if (data.message) ElMessage.error(data.message)
          }
        } catch { /* ignore parse errors */ }
      }
      sseSource.onerror = () => {
        // 断线原因可能是后端重载、网络抖动、后端挂了 —— 这里**不**做任何判断，
        // 一律先退避重连；重连成功后由 _checkBackendBoot 比对 boot_id 才知道
        // 究竟是不是换了进程（判断放在"能拿到证据"的那一侧）。
        _closeSSE()
        if (sseStopped) return
        // 退避重连：5s → 10s → … → 60s 封顶（后端久挂时不刷屏、不烧电）
        sseReconnectTimer = setTimeout(() => connectSSE(), sseReconnectDelay)
        sseReconnectDelay = Math.min(sseReconnectDelay * 2, SSE_RECONNECT_MAX_MS)
      }
    } catch {
      // SSE 不支持时静默失败
    }
  }

  /**
   * 对话内出题完成（后台异步，约 40s 后到达）→ 往**对应知识点的学习对话**追加一条题目消息。
   *
   * 为什么走这条常驻连接而不是对话 SSE：出题是后台任务，对话的流式响应早已结束，
   * 40 秒后才有结果，只能由 /knowledge/events 这条长连接送达（见后端 quiz_ready 事件）。
   *
   * ⚠️ **归属校验（2026-09-30 修）**：原实现直接塞进"当前打开的那个对话"。但出题要 ~40s，
   * 用户完全可能在这 40s 内又点了另一个知识点的「去学习」—— 于是 A 的题卡会出现在 B 的对话里
   * （现场：点「最小代价生成树」却收到一张写着「图的存储结构」的题卡，看起来像"题目出错了"）。
   * 现在按 `nodeId` 找它所属的那段学习对话，找不到就不塞（题仍在题库/节点侧边栏里）。
   */
  function handleQuizReady(data) {
    const conv = _quizTargetConversation(data)
    if (!conv) {
      console.warn(`[quiz_ready] 找不到属于知识点 ${data.node_id || '(未知)'} 的学习对话，`
                   + '已忽略这条推送（题目仍可在节点详情侧边栏看到）')
      return
    }
    if (!data.ok) {
      // 不能让 AI 说的"稍等片刻"变成永远没有下文，失败也要给个交代
      renderAssistant(conv, {
        role: 'assistant',
        content: `（出题没能完成：${data.message || '请稍后再试'}）`,
        thinking: [], tools: [],
      })
      return
    }
    renderAssistant(conv, {
      role: 'assistant',
      content: formatQuizMessage(data),
      thinking: [], tools: [],
      quiz: data.questions || [],   // 留字段：P1 换成可点选项卡片时直接用
    })
  }

  /**
   * 这道题该落到哪段对话：①按 `nodeId` 找学习对话；②退到当前对话（仅在节点对得上或事件没带节点时）。
   * 返回 null = 不该显示（没人认领）。
   */
  function _quizTargetConversation(data) {
    const qNode = data.node_id || ''
    if (qNode) {
      const own = conversations.value.find(c => c.nodeId === qNode)
      if (own) return own
    }
    // 没有带节点的事件（老后端）/ 找不到对应对话 → 只在当前对话"正学的就是它"时才收
    if (!qNode || qNode === currentNode.value) return currentConversation.value || null
    return null
  }

  /**
   * 出题消息的**引导语**。题目本身交给 `QuizCard` 卡片渲染
   * （点选项 → 提交，不再让学生手打 "B"），所以这里**不**列题干与选项 ——
   * 否则同一道题会在气泡里出现两遍（文本一遍 + 卡片一遍）。
   *
   * 标题带上**小节名**：一个知识点有多节、每节都可能出题，只写节点名的话连续几张卡
   * 分不清是哪一节的（2026-09-30 用户反馈"怎么一直在出题"时的困惑点之一）。
   */
  function formatQuizMessage(data) {
    const n = (data.questions || []).length
    const where = [data.subject || '这个知识点', data.section_title]
      .filter(Boolean).join(' · ')
    return [
      `**来，检验一下刚才学的「${where}」**`,
      '',
      `下面 ${n} 道题直接在卡片里作答：选好后点「提交」，我来判分。`,
    ].join('\n')
  }

  /**
   * 知识库变更完成（视频课程导入等**分钟级后台任务**）→ 递增 `kbEpoch`。
   *
   * 为什么不用请求响应：导入要下载 + 转写，请求早就返回了（返回的只是"已开始"），
   * 结果只能靠推送。面板 watch `kbEpoch` → 重新拉目录树，无需轮询。
   */
  function handleKbUpdated(data) {
    kbEpoch.value += 1
    if (data?.filename) ElMessage.success(`已导入知识库：${data.filename}`)
  }

  /**
   * 图谱变更通知（含"建图任务跑完了"）→ 刷新画布 + 结束生成中状态 + 报告结果。
   *
   * ⚠️ 与旧实现的两处关键差异：
   *   1. **建图完成的通知不受 3 秒抑制**。抑制的动机是"自己刚做完 CRUD，别再拉一遍"，
   *      而建图是分钟级后台任务 —— 它完成时那个 3 秒窗口早过了；反过来，若用户
   *      碰巧在这 3 秒内做了别的 CRUD，旧实现会把**建图完成**这条通知一起吃掉，
   *      结果就是"建完了但界面不动"（本 bug 的成因之一）。
   *   2. 建图失败/跳过**要告诉用户**（GQ-25）：后端在 payload 里带了
   *      `ok` / `error` / `failed_docs` / `skipped_docs`，用户等 15 分钟不能只收到
   *      一句"什么都没有"。
   *
   * `subject` 只在"就是当前正在看的学科"时才切视图 —— 后台建别的学科不该把当前画布掀掉。
   */
  function handleGraphUpdated(data) {
    // 库列表变更通知（Fork / 受邀协作）：豁免 3 秒 CRUD 抑制并刷新库列表
    const isLibraryEvent = data?.action === 'library_forked' || data?.action === 'library_invited'
    if (isLibraryEvent) {
      libraryStore.fetchLibraries().catch(() => {})
      if (data.library_id && libraryStore.activeLibraryId && data.library_id !== libraryStore.activeLibraryId) {
        return
      }
      return refreshGraph()
    }
    // 忽略非当前活跃库的图谱更新噪音
    if (data?.library_id && libraryStore.activeLibraryId && data.library_id !== libraryStore.activeLibraryId) {
      return
    }
    const isGraphBuild = data && typeof data.ok === 'boolean'
    if (!isGraphBuild && sseSuppressTimer) return   // 自身 CRUD 的重复通知，照旧抑制
    if (isGraphBuild) {
      graphGenerating.value = ''
      // 建图结束（成功 / 失败 / 中断都算）→ 停表并清进度
      stopGraphStatusPoll()
      graphBuildProgress.value = null
      if (data.ok) {
        const parts = [`新增 ${data.created_nodes || 0} 个知识点`]
        if (data.created_edges) parts.push(`${data.created_edges} 条关系`)
        if (data.merged_nodes) parts.push(`并入 ${data.merged_nodes} 个已有节点`)
        ElMessage.success(`「${data.subject}」图谱生成完成：${parts.join('、')}`)
        // 未处理的资料必须点名（GQ-25）：用户以为全建好了，其实有几本没进图
        const missed = [...(data.failed_docs || []), ...(data.skipped_docs || [])]
        if (missed.length) {
          ElMessage.warning(`${missed.length} 份资料未入图：${missed.slice(0, 5).join('、')}`
                            + (missed.length > 5 ? ' 等' : ''))
        }
        if (data.subject) currentSubject.value = data.subject   // 切到刚建好的学科
      } else if (data.error) {
        ElMessage.error(`「${data.subject}」图谱生成失败：${data.error}`)
      }
    }
    return refreshGraph()
  }

  /**
   * 补拉离线期间产生的通知（A2-3）。
   *
   * 为什么需要：出题是后台任务（约 40s 才回），这段时间里用户可能关掉页面或断网，
   * 实时推送就无处可投（后端 notify 找不到订阅队列）。后端会把这类通知先落库
   * （`pending_notices`），本函数在 SSE 建连/重连后取走，复用实时事件的同一套分发分支。
   * 后端"取走即标记已投递"，因此不会与实时推送重复渲染同一张题卡。
   */
  async function fetchPendingNotices() {
    try {
      const { data } = await apiClient.get('/api/v1/knowledge/notices/pending')
      for (const notice of data?.notices || []) {
        if (notice.type === 'quiz_ready') handleQuizReady(notice)
        else if (notice.type === 'graph_updated') handleGraphUpdated(notice)
        else if (notice.type === 'kb_updated') handleKbUpdated(notice)
        else if (notice.type === 'error') {
          console.warn(`[SSE Error] ${notice.code} | ${notice.module}: ${notice.message}`,
                       notice.detail || '')
          if (notice.message) ElMessage.error(notice.message)
        }
      }
    } catch {
      // 补拉失败不影响实时通道：通知仍在库里，下次连上再取
    }
  }

  /**
   * 回前台补偿（2026-11-10，TODO §2 P1）：切回标签页时补拉一次。
   *
   * 为什么需要：常驻 SSE 在**后台标签页被冻结 / 系统睡眠 / 网络切换**后，可能处于
   * "看起来还连着、其实收不到"的状态（浏览器不会立刻触发 onerror）。此时后端推的
   * 通知就落进了 `pending_notices` 等着被取，而用户看到的界面一直停在旧数据上 ——
   * 与本次建图 bug 是同一类体验（"它就是不动，得手动刷新"）。
   *
   * 只做两件最便宜的事：补拉离线通知 + 刷新图谱。**不重连**（重连由 boot_id 那套负责）：
   * 连接若真断了，onerror 会自己走退避重连，这里重复触发只会打架。
   */
  async function _onAppearAgain() {
    if (sseStopped) return
    if (document.visibilityState !== 'visible') return
    const now = Date.now()
    // 成对事件去重（窗口是模块级的，见 APPEAR_MIN_INTERVAL_MS 处的说明）
    if (now - _lastAppearAt < APPEAR_MIN_INTERVAL_MS) return
    _lastAppearAt = now
    await fetchPendingNotices()
    await refreshGraph()
    if (localStorage.getItem('ai_tutor_token')) {
      imStore.syncOnReconnect()
    }
  }

  /** 把"当前活跃实例"登记到唯一的全局监听器上（旧实例自动失效，无需它自己清理）。 */
  function _installAppearListener() {
    _appearTarget = _onAppearAgain
    _attachAppearOnce()
    // 新的一次 init = 重新开始工作，应当允许立刻补偿一次（不受上一次会话的窗口影响）。
    _lastAppearAt = 0
  }

  /** 只摘自己那一份：若活跃实例已经不是自己，摘掉监听器会打断别人。 */
  function _removeAppearListener() {
    if (_appearTarget === _onAppearAgain) {
      _appearTarget = null
      _detachAppear()
    }
  }

  /**
   * 「去学习」：以某个知识点为教学内容开一轮学习 —— 新建对话 + 记下当前知识点 + 发首条消息。
   *
   * 为什么要发一条消息（而不是只设状态）：后端的小节级教学上下文（【学习模式】段落）
   * 是**组装 system prompt 时**按 `current_node` 现算的（见 chat_service._build_learn_block），
   * 不发请求就不会生成；发一条"开始学习"正好触发它，AI 据此从对应小节开讲。
   */
  async function startLearning(nodeId, name = '') {
    if (!nodeId) return
    newConversation()
    currentNode.value = nodeId      // 放在 newConversation 之后：防止被它重置
    // 给这段对话打上"正在学哪个知识点"的标记：出题是后台任务（~40s），回来时得靠它
    // 把题卡投回**正确的**对话（见 handleQuizReady / _quizTargetConversation）
    const conv = currentConversation.value
    if (conv) {
      // 只打标记，**不**在这里 persist：此刻 messages 仍为空，persist 会把
      // localStorage 的对话键写成 "[]" 覆盖历史（缺陷 C-1）。真正的落盘交给
      // 紧随其后的 send()（它会先写入消息再 persist）。
      conv.nodeId = nodeId
    }
    await send(`开始学习「${name || nodeId}」`)
  }

  /**
   * 断开 SSE 并**禁止再重连**（登出 / 视图卸载调用，A3-1）。
   *
   * 与"_closeSSE"的区别：那个只是换连接，这个是"这条连接不要了"。
   * 想重新连上必须再走 init()（它会复位 sseStopped）——登录成功后本就整页重载，
   * 天然满足；这样就不存在"登出后旧会话仍在后台重连"的窗口。
   */
  function disconnectSSE() {
    sseStopped = true
    hasConnectedOnce = false
    _closeSSE()
  }

  /**
   * 视图卸载 / 登出：释放全部常驻资源（SSE、定时器、在途流）。可重复调用。
   *
   * 为什么必须有一个统一出口：SSE 抑制（3s）、流式落盘节流、SSE 重连
   * 三处各挂一个裸 setTimeout，没有任何地方成组清理 —— 组件卸载后定时器
   * 仍会戳 store（A3-3）。
   */
  function dispose() {
    disconnectSSE()
    _removeAppearListener()
    stopGraphStatusPoll()
    imStore.clearTimers()
    if (sseSuppressTimer) {
      clearTimeout(sseSuppressTimer)
      sseSuppressTimer = null
    }
    if (streamPersistTimer) {
      clearTimeout(streamPersistTimer)
      streamPersistTimer = null
    }
    if (streamController) {
      streamController.abort()
      streamController = null
    }
    loading.value = false
  }

  // ─── 持久化（只写本地缓存） ───
  // 真相在服务端（P0-1）：对话内容由 `/chat*` 落库，这里写 localStorage 只为
  // 离线/秒开。**不再上行** —— 否则"前端全量 sync"会重新变成第二个写入口，
  // 正是这次改造要删掉的东西。空对话（messages.length === 0）不存储。
  function persist() {
    // 过滤掉空对话，只有有内容的对话才持久化
    const nonEmpty = conversations.value.filter(c => c.messages.length > 0)
    localStorage.setItem(STORAGE_KEY_CONVERSATIONS, JSON.stringify(nonEmpty))
    // 如果当前对话是空对话，不存储 currentId（下次加载时会自动创建新对话）
    const curConv = conversations.value.find(c => c.id === currentId.value)
    if (curConv && curConv.messages.length > 0) {
      localStorage.setItem(STORAGE_KEY_CURRENT, currentId.value)
    } else {
      // 当前对话为空 → **移除**键（不再写空串）。空串会被下次 init 当成一个
      // "存在但无效"的 id，既匹配不到对话、又覆盖掉上一个有效选择（缺陷 C-2）。
      localStorage.removeItem(STORAGE_KEY_CURRENT)
    }
  }

  // ─── 当前对话是否为空（无任何消息） ───
  const isCurrentEmpty = computed(() => {
    const c = currentConversation.value
    return c ? c.messages.length === 0 : true
  })

  // ─── 新对话 ───
  // 核心规则：
  //   1. 只有有内容的对话才存储到 localStorage
  //   2. 新建对话的前提：当前对话不是空对话（已有内容）
  //   3. 创建新对话时，自动删除上一个空对话（如果存在）
  //   4. 空对话不持久化——persist() 内部会过滤掉空对话
  function newConversation() {
    // 规则 2：如果当前对话已经是空的新对话，不创建
    if (currentConversation.value && currentConversation.value.messages.length === 0) {
      return currentConversation.value
    }

    // 清理所有残留的空对话（切换对话时可能留下，或异常情况）
    conversations.value = conversations.value.filter(c => c.messages.length > 0)

    const conv = {
      id: generateId(),
      title: '新对话',
      messages: [],
      createdAt: Date.now(),
    }
    conversations.value.unshift(conv)
    currentId.value = conv.id
    // 新对话没有知识点绑定 → 清空当前教学位置（缺陷 B-3）。
    currentNode.value = ''
    // 注意：空对话不持久化！persist() 会过滤 messages.length === 0 的对话
    persist()
    return conv
  }

  // ─── 切换对话 ───
  // 规则：如果当前对话是空对话，切换时自动删除它
  function switchConversation(id) {
    // 如果切换目标就是当前对话，不做任何事
    if (currentId.value === id) return

    // 当前对话为空 → 删除它（不留空对话在列表中）
    if (currentConversation.value && currentConversation.value.messages.length === 0) {
      const curIdx = conversations.value.findIndex(c => c.id === currentId.value)
      if (curIdx !== -1) conversations.value.splice(curIdx, 1)
    }

    currentId.value = id
    // 回填"正在学哪个知识点"（缺陷 B-2）：以目标对话的 nodeId 绑定为准。
    currentNode.value = conversations.value.find(c => c.id === id)?.nodeId || ''
    persist()
  }

  // ─── 删除对话 ───
  async function deleteConversation(id) {
    const idx = conversations.value.findIndex((c) => c.id === id)
    if (idx === -1) return
    conversations.value.splice(idx, 1)
    if (currentId.value === id) {
      // 如果删除的是当前对话，自动创建新对话
      const conv = {
        id: generateId(),
        title: '新对话',
        messages: [],
        createdAt: Date.now(),
      }
      conversations.value.unshift(conv)
      currentId.value = conv.id
    }
    persist()
    // 墓碑删除（S3）：服务端软删，对端下次对齐才删得掉本地副本。
    // 失败（离线）不阻断本地删除 —— 下次 init 对齐时它会回来，用户看得见。
    await deleteFromBackend(id)
  }

  // ─── 重命名对话 ───
  /**
   * 只改标题。
   *
   * 旧实现靠"前端全量 sync 顺带带上 title"；P0-1 之后 persist 不再上行，
   * 所以标题走自己的 `PATCH /conversations/{id}`（标题是元数据，不影响历史归属）。
   *
   * @param {string} id
   * @param {string} title - 已 trim 的非空标题
   */
  async function renameConversation(id, title) {
    const conv = conversations.value.find((c) => c.id === id)
    if (!conv || conv.title === title) return
    conv.title = title
    persist()
    try {
      await apiClient.patch(`/api/v1/conversations/${encodeURIComponent(id)}`, { title })
    } catch {
      // 离线 / 未落库：本地标题仍然显示，下次对齐时以服务端为准
    }
  }

  // ─── 对话上下文选区（知识库资料 + 知识点）───
  //
  // 为什么挂在对话对象上而不是一个全局 ref：选区**决定下一次请求带什么**，如果它是全局的，
  // 切对话后 A 对话的选区会悄悄作用到 B 对话（旧实现就是这样 —— `kbContext` 是个裸 ref，
  // 切对话既不清空也不恢复，且没有任何 UI 渲染它）。`conv.nodeId` 已经是"每对话绑定"
  // 的既有范式，这里照抄。
  //
  // 选区是**跨轮次常驻**的（不是只对下一条生效）：用户选了三份资料就是"这段对话都看这三份"，
  // 每问一句都要重新选一遍会很烦。要撤销就点 chip 上的 ×。
  const selection = computed(() => currentConversation.value?.selection || null)

  /**
   * 改当前对话的选区。传 null / 空选区 = 清空。
   * @param {{docs?: Array, nodes?: Array}|null} sel
   *   docs:  [{id, name, path?, type, fileCount?}] 知识库文件/文件夹（id 为数字）
   *   nodes: [{id, name, subject?}] 图谱知识点（id 为字符串）
   */
  function setSelection(sel) {
    const conv = currentConversation.value
    if (!conv) return
    const docs = (sel?.docs || []).filter(d => d && d.id != null)
    const nodes = (sel?.nodes || []).filter(n => n && n.id)
    if (!docs.length && !nodes.length) {
      delete conv.selection
    } else {
      conv.selection = { docs, nodes }
    }
    persist()
  }

  /** 往选区里加/去重一条（chip 是逐个加的，重复选同一项不该出现两个 chip）。 */
  function toggleSelectionItem(kind, item) {
    const conv = currentConversation.value
    if (!conv) return
    const cur = conv.selection || {}
    const list = [...(cur[kind] || [])]
    const idx = list.findIndex(x => x.id === item.id)
    if (idx === -1) list.push(item)
    else list.splice(idx, 1)
    setSelection({ ...cur, [kind]: list })
  }

  function clearSelection() {
    setSelection(null)
  }

  /**
   * 把选区翻译成请求参数。
   *
   * `kb_node_ids` 是**后端已经有的字段**（原本只表达"检索范围"），现在承担两件事：
   * 收窄检索 + 整篇注入（见 backend `chat_service._build_selected_docs`）。
   * 空数组**必须原样发**（不能 `|| null`）：后端把 `[]` 定义成"选了范围但里面没文件 →
   * 检索不到任何东西"，而 `null` 是"不限范围"。旧实现 `kb?.nodeIds || null` 正好把
   * 这两种语义搞反了 —— 用户清空选区后反而变成全库检索。
   */
  function buildSelectionPayload() {
    const sel = selection.value
    if (!sel) return { kb_node_ids: null, kb_node_name: null, context_node_ids: null }
    const docIds = (sel.docs || []).map(d => d.id)
    const nodeIds = (sel.nodes || []).map(n => n.id)
    return {
      kb_node_ids: docIds.length ? docIds : null,
      kb_node_name: (sel.docs || []).map(d => d.name).join('、') || null,
      context_node_ids: nodeIds.length ? nodeIds : null,
    }
  }

  // ─── 流式请求的 AbortController（用于取消） ───
  let streamController = null

  // 每次 send() 递增：流回调据此判断"这个事件是不是属于当前这次流"。
  // 旧流被 abort 后仍可能有一个迟到事件挤进来，序号不匹配就丢弃（缺陷 A 护栏）。
  let streamSeq = 0

  // 流式过程节流落盘（缺陷 A-2）：最少 STREAM_PERSIST_THROTTLE_MS 间隔写一次
  // localStorage/后端，保证学生在流中途 F5 时正文已落盘（而非只在 onDone 才写）。
  const STREAM_PERSIST_THROTTLE_MS = 1500
  let streamPersistTimer = null
  let streamPersistLast = 0

  /** 节流版 persist：首次立即写，之后按窗口合并（尾写不丢最后一次变更）。 */
  function throttledPersist() {
    const now = Date.now()
    const elapsed = now - streamPersistLast
    if (elapsed >= STREAM_PERSIST_THROTTLE_MS) {
      streamPersistLast = now
      persist()
    } else if (!streamPersistTimer) {
      streamPersistTimer = setTimeout(() => {
        streamPersistTimer = null
        streamPersistLast = Date.now()
        persist()
      }, STREAM_PERSIST_THROTTLE_MS - elapsed)
    }
  }

  // ─── 流式渲染：把"事件 → 改 store"收敛成一份（回调只负责转交） ───
  /**
   * 用 patch 产出的字段就地替换对话末尾的 assistant 气泡（渲染的单一出口）。
   * 流式回调（onToken/onThinking/onToolStart/onToolResult）都走这里 —— 回调只把
   * 事件数据交给本函数，不再各自重复"取最后一条 → splice 替换"。
   * @param {object} conv - 目标对话
   * @param {(msg: object) => object} patch - 收到末尾消息，返回要合并进去的字段
   */
  function patchLastAssistant(conv, patch) {
    const idx = conv.messages.length - 1
    const msg = conv.messages[idx]
    if (msg && msg.role === 'assistant') {
      conv.messages.splice(idx, 1, { ...msg, ...patch(msg) })
      // 内容在变 → 提升本地修改时刻（多端防覆盖：让这份快照"够新"）
      conv.updatedAt = Date.now()
    }
  }

  /**
   * 落定一条 assistant 消息并持久化（onDone 空回复 / onError / quiz_ready 共用）。
   * @param {object} conv - 目标对话
   * @param {object} msg - 完整消息对象（字段由调用方按事件语义给出）
   * @param {boolean} [replaceLast] - true=先 pop 掉末尾占位气泡再 push（onDone/onError）
   */
  function renderAssistant(conv, msg, replaceLast = false) {
    if (replaceLast) conv.messages.pop()
    conv.messages.push({ ts: Date.now(), ...msg })
    conv.updatedAt = Date.now()
    persist()
  }

  // ─── 发送消息（流式） ───
  async function send(text) {
    if (!text.trim()) return

    // 如果没有对话则自动创建
    let conv = currentConversation.value
    if (!conv) {
      conv = conversations.value[0]
      if (!conv) conv = newConversation()
      currentId.value = conv.id
    }

    const now = Date.now()
    // 追加用户消息
    conv.messages.push({ role: 'user', content: text, ts: now })
    // 内容变化 → 提升本地修改时刻（多端防覆盖：后端据此判断这份快照是不是旧的）
    conv.updatedAt = now

    // 如果是第一条消息，自动用前 20 字设定标题
    // 此时对话从"空"变为"有内容"，需要持久化
    if (conv.messages.length === 1) {
      conv.title = text.length > 20 ? text.slice(0, 20) + '…' : text
    }

    // 添加占位 AI 消息（流式填充 + 工具/思考事件挂载）
    conv.messages.push({ role: 'assistant', content: '', tools: [], thinking: [], ts: now })
    loading.value = true
    // 对话已有内容，持久化（persist 内部会过滤空对话，此对话现在不会被过滤）
    persist()

    // 新一次发送前先掐掉上一次在途的流（A3-2）：否则两条流会同时往同一个气泡写
    // token（用户连点/重试时表现为"内容来回跳"），且旧流的 onDone 会把新气泡覆盖掉。
    if (streamController) {
      streamController.abort()
      streamController = null
    }

    // 本次流的序号：回调据此判断事件是否属于当前这次流（缺陷 A 护栏）
    const seq = ++streamSeq

    // 使用流式 API
    streamController = sendMessageStream(
      // 不含占位消息的对话历史。**照旧全量上行**：服务端有 conv_id 时只取最后一条 user
      // （库才是真相），这份全量只在"服务端还没有这个对话"时用于一次性 bootstrap。
      // ponytail: 等存量对话都迁完，可收窄成 [最后一条 user]，届时记得同步改后端契约。
      conv.messages.slice(0, -1),
      {
        // 每收到一个 token，追加到占位消息；同时**节流落盘**（缺陷 A-2）：
        // 流中途刷新也不会丢正文（原先只有 onDone 才 persist）。
        onToken: (token) => {
          patchLastAssistant(conv, (msg) => ({ content: msg.content + token }))
          throttledPersist()
        },
        // AI 思考过程
        onThinking: (text) => {
          patchLastAssistant(conv, (msg) => {
            const thinking = msg.thinking || []
            // 后端自 2026-11-15 起按 chunk **逐片**推思考（原先整段调用结束才推一帧），
            // 这里拼回同一块：`MessageBubble` 是 `v-for` 渲染 thinking 数组、
            // 一片一个 `.thinking-block`，逐片 push 会变成一行一个碎片。
            if (thinking.length) thinking[thinking.length - 1] += text
            else thinking.push(text)
            return { thinking }
          })
          throttledPersist()
        },
        // 工具开始执行
        onToolStart: (data) =>
          patchLastAssistant(conv, (msg) => {
            const tools = msg.tools || []
            tools.push({ ...data, status: 'running', result: null })
            return { tools }
          }),
        // 工具执行完毕
        onToolResult: (data) => {
          patchLastAssistant(conv, (msg) => ({
            tools: (msg.tools || []).map((t) =>
              t.tool === data.tool && t.round === data.round && t.status === 'running'
                ? { ...t, status: data.ok ? 'done' : 'error', result: data }
                : t
            ),
          }))
          throttledPersist()
        },
        // Agent 循环结束：后端在 loop 收尾（loop_stop=natural）就发这个事件，
        // 远早于 [DONE]（后者在 _analyze_and_apply 之后才发，可能晚数十秒）。
        // 收到即收口 loading 并把正文落盘（缺陷 A-1：否则「AI 思考中…」一直转）。
        onAgentDone: () => {
          if (seq !== streamSeq) return   // 旧流迟到的事件，忽略
          patchLastAssistant(conv, () => ({ ts: Date.now() }))
          loading.value = false
          persist()
        },
        // 流式完成
        onDone: (fullReply) => {
          loading.value = false
          streamController = null
          if (fullReply) {
            persist()
          } else {
            // 空回复 = 一个 token 都没收到（事件投递失败 / 收尾丢帧）。旧版在这里静默删掉
            // 占位气泡，结果"对话没有反应"且没有任何线索（2026-09-26 排查成本极高的根因之一）。
            // 失败必须留下可见痕迹：failed=true 让 MessageBubble 渲染「↻ 重试」按钮（配 retryLast）。
            renderAssistant(conv, {
              role: 'assistant',
              content: clientError('CHAT_EMPTY'),
              failed: true,
            }, true)
          }
        },
        // 出错
        onError: (errorMsg) => {
          loading.value = false
          streamController = null
          // 移除占位消息，替换为错误消息
          renderAssistant(conv, { role: 'assistant', content: errorMsg }, true)
        },
      },
      // 以**对话绑定**为准（缺陷 B-1）：否则切走再切回、或刷新后 currentNode 丢失时，
      // 会带着错误的知识点（或空）去请求。
      conv.nodeId || currentNode.value || '',
      // 选区也以**当前对话**为准（同 B-1 的理由）：切对话后不能带上另一个对话的选区。
      buildSelectionPayload(),
      conv.id, // 多端串行键：同一对话的请求在后端排队，避免两端同时改同一份历史
      {
        libraryId: libraryStore.activeLibraryId || undefined,
        crossLibrary: libraryStore.effectiveCrossLibrary,
      },
    )
  }

  /**
   * 主动停止本轮生成（输入区"停止"按钮）。
   *
   * 与 `dispose()` 的区别：那个是登出/卸载时的收尾（连 SSE、定时器一起拆），
   * 这里只掐掉当前这条流并收口 UI —— 用户点"停止"之后还要继续问下一句。
   *
   * 占位气泡里已经流出来的正文**保留**：那是用户已经看到的内容，抹掉等于"我读的
   * 一半凭空消失"。只在完全没收到 token 时补一句提示，免得留一个空气泡。
   */
  function stopGenerating() {
    if (!loading.value) return
    const conv = currentConversation.value
    if (streamController) {
      streamController.abort()
      streamController = null
    }
    loading.value = false
    if (conv) {
      const last = conv.messages[conv.messages.length - 1]
      if (last && last.role === 'assistant' && !last.content) {
        last.content = '（已停止生成）'
        last.failed = false
      }
      conv.updatedAt = Date.now()
    }
    persist()
  }

  /**
   * 重试上一次失败的回答：撤掉失败气泡与对应的提问，用同一句话重发。
   * 只处理「最后两条是 user + failed assistant」的情形，正常对话不受影响。
   */
  function retryLast() {
    const conv = currentConversation.value
    if (!conv || loading.value) return
    const msgs = conv.messages
    if (msgs.length < 2) return
    const last = msgs[msgs.length - 1]
    const prev = msgs[msgs.length - 2]
    if (last?.role !== 'assistant' || !last.failed || prev?.role !== 'user') return
    const text = prev.content
    msgs.splice(msgs.length - 2, 2)
    send(text)
  }

  return {
    // 对话
    conversations,
    currentId,
    currentNode,
    loading,
    selection,
    setSelection,
    toggleSelectionItem,
    clearSelection,
    buildSelectionPayload,
    kbEpoch,
    importProgress,
    graphGenerating,
    graphBuildProgress,
    currentConversation,
    currentMessages,
    currentTitle,
    hasConversations,
    groupedConversations,
    isCurrentEmpty,
    init,
    newConversation,
    switchConversation,
    deleteConversation,
    renameConversation,
    send,
    stopGenerating,
    retryLast,
    startLearning,
    // 生命周期（A3）：登出 / 卸载时释放 SSE、定时器与在途流
    disconnectSSE,
    dispose,
    // 图谱数据
    knowledgeNodes,
    knowledgeEdges,
    graphLoaded,
    graphError,
    subjects,
    subjectSummaries,
    currentSubject,
    displayNodes,
    displayEdges,
    ensureSubjectSelected,
    fetchGraph,
    refreshGraph,
    fetchNodeDetail,
    searchKnowledgeNodes,
    fetchSubjects,
    setSubject,
    generateSubjectGraph,
    deleteSubjectGraph,
    renameSubject,
    // 学习路径（建议顺序看板）
    pathBoard,
    pathBoardLoading,
    fetchPathBoard,
    // 跨学科总览（学科侧栏顶部汇总行）
    graphOverall,
    // 图谱 CRUD（统一入口）
    createNode,
    updateNodeInfo,
    updateNodeContent,
    deleteNode,
    createEdge,
    updateEdge,
    deleteEdge,
  }
})
