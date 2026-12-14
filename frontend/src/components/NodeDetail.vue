<script setup>
/**
 * NodeDetail.vue — 节点详情弹窗
 *
 * 职责：展示节点详情 + 阅读/编辑正文（老节点单 MD / 小节化节点的某一节）。
 *
 * 正文的阅读与编辑**不再由本组件实现**：交给 `DocWorkspace`（与知识库页共用同一个组件，
 * 也是全站唯一的 Markdown 编辑入口，编辑器为开源 Vditor）。本组件只负责：
 *   · 左侧栏（小节列表 + 试题分组）与「哪一节被选中」；
 *   · 把「当前这节的正文」包装成 DocWorkspace 要的 doc 对象 + 三个适配器；
 *   · 节点特有的东西：去学习 / 小节学习状态条。
 *
 * 为什么小节也要能编辑：小节化（2026-09-27）之后正文在多个平行 MD 里，没有主文件，
 * 于是旧的「编辑」按钮对这类节点直接隐藏 —— 结果是**大部分节点根本没编辑入口**。
 * 2026-11-15 补上 `PUT /knowledge/node/{id}/section/{sid}` 后两处口径一致。
 *
 * 去耦设计（保留）：
 *   - 老节点的正文保存仍通过 emit('save-content', { nodeId, content, onResult }) 交给父组件
 *     （父组件走 Store → 刷新图谱）；小节正文直接走 `saveNodeSection`（与 fetchNodeSection 同层，
 *     都是 kb.js 的封装，不裸调 apiClient）。
 *   - 组件不 import store。
 *
 * Props:
 *   nodeInfo: Object  — 节点详情数据
 *   visible: Boolean  — 弹窗显示状态
 *   sourceDocId: Number|String — 当前在图谱里高亮的资料 doc_id（命中来源的小节/题目加醒目样式）
 *
 * Emits:
 *   close: ()                  — 关闭弹窗
 *   refresh: ()                — 请求父组件刷新数据
 *   save-content: ({ nodeId, content, onResult }) — 保存老节点单 MD（父组件调用 Store）
 *   open-quiz: ({...})         — 去出题页
 *   go-learn: (nodeId)         — 带着这个节点去对话里学习
 *   open-lecture: ({ docId, at }) — 从「视频出处」跳到课时页（父组件负责切视图）
 */

import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { getActivePinia } from 'pinia'
// ★ 保存操作由父组件通过 Store 处理；此处只读小节正文/试题列表与触发生成（走 kb.js 封装，不裸调 apiClient）
import { fetchNodeDetail, fetchNodeSection, fetchNodeQuizzes, generateSectionQuiz, saveNodeSection, updateSectionLearn } from '../api/kb.js'
import {
  acquireNodeLock,
  getNodeLock,
  makeIdempotencyKey,
  releaseNodeLock,
  releaseNodeLockKeepalive,
} from '../api/libraries.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import { formatError } from '../utils/errorCodes.js'
import { confirmAction, notifyError, notifySuccess, notifyWarning } from '../utils/feedback.js'
import { useDetailPrefs } from '../utils/detailPrefs.js'
import DocWorkspace from './DocWorkspace.vue'
import VideoSourceCard from './VideoSourceCard.vue'
import SidePanel from './SidePanel.vue'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  nodeInfo: { type: Object, default: null },
  visible: { type: Boolean, default: false },
  // 来源高亮：当前在图谱里高亮的资料 doc_id（来自知识库右键「在图谱中显示」）。
  // 非空时，属于这份资料的小节与题目会加醒目样式，并自动打开第一个命中小节。
  sourceDocId: { type: [Number, String], default: null },
})

const emit = defineEmits(['close', 'refresh', 'save-content', 'open-quiz', 'go-learn', 'open-lecture', 'forked'])

const libraryStore = getActivePinia() ? useLibraryStore() : null
const canWrite = computed(() => (libraryStore ? libraryStore.canWrite : true))
const canStudy = computed(() => (libraryStore ? libraryStore.canStudy : true))
const isOwner = computed(() => (libraryStore ? libraryStore.isOwner : true))

function currentUserId() {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem('ai_tutor_user') : null
    return raw ? JSON.parse(raw)?.id ?? null : null
  } catch {
    return null
  }
}

// ─── 节点版本号、署名与乐观并发冲突态 ───
const currentVersion = ref(1)
const localAttribution = ref({ created_by_name: '', updated_by_name: '' })
const versionConflict = ref(false)
const versionConflictMsg = ref('')
const evictedDraft = ref('')
const forkingForStudy = ref(false)

const displayVersion = computed(() => currentVersion.value || props.nodeInfo?.version || 1)
const displayCreatedBy = computed(
  () => localAttribution.value.created_by_name || props.nodeInfo?.created_by_name || ''
)
const displayUpdatedBy = computed(
  () => localAttribution.value.updated_by_name || props.nodeInfo?.updated_by_name || ''
)

// ─── 节点编辑锁（进入编辑抢锁、45s 心跳、5min 无操作停心跳、lock_token 释锁、pagehide keepalive）───
const HEARTBEAT_MS = 45_000
const IDLE_TIMEOUT_MS = 5 * 60 * 1000
const myLockToken = ref('')
const myLockNodeId = ref('')
const myLockLibraryId = ref('')
const forceUnlocking = ref(false)
let heartbeatTimer = null
let lastActivityAt = 0
let unloadBound = false
let unregisterSwitchGuard = null

function isWorkspaceEditing() {
  const v = workspaceRef.value?.isEditing
  if (typeof v === 'object' && v !== null && 'value' in v) return Boolean(v.value)
  return Boolean(v)
}

const activeLock = computed(() => {
  const id = props.nodeInfo?.id
  if (!id) return null
  // libraryStore 为唯一锁真源：避免释锁/TTL 清空后回落陈旧的 props.nodeInfo.lock 导致横幅粘死
  if (libraryStore) {
    return libraryStore.nodeLocks[id] || null
  }
  return props.nodeInfo?.lock?.locked ? props.nodeInfo.lock : null
})

const isMyLock = computed(() => {
  const lk = activeLock.value
  if (!lk?.locked) return false
  if (myLockToken.value && myLockNodeId.value === props.nodeInfo?.id) return true
  if (lk.is_mine) return true
  const uid = currentUserId()
  return uid != null && lk.holder_id != null && Number(lk.holder_id) === Number(uid)
})

const lockedByOther = computed(() => !!activeLock.value?.locked && !isMyLock.value)
const lockReadonlyReason = computed(() => {
  if (!lockedByOther.value) return ''
  const who = activeLock.value?.holder_name || '其他协作者'
  return `${who} 正在编辑此节点`
})

function syncLockToStore(lockData) {
  if (!libraryStore || !lockData || !props.nodeInfo?.id) return
  libraryStore.applyLockEvent({
    ...lockData,
    node_id: lockData.node_id || props.nodeInfo.id,
    library_id: lockData.library_id || libraryStore.activeLibraryId,
  })
}

function stopHeartbeat() {
  if (heartbeatTimer) {
    clearInterval(heartbeatTimer)
    heartbeatTimer = null
  }
}

function handleUnloadRelease() {
  const nid = myLockNodeId.value
  const tok = myLockToken.value
  const libId = myLockLibraryId.value || libraryStore?.activeLibraryId || ''
  if (!nid || !tok) return
  // 一次性消费：防止 beforeunload + pagehide 成对触发发出双 DELETE
  myLockToken.value = ''
  myLockNodeId.value = ''
  myLockLibraryId.value = ''
  stopHeartbeat()
  releaseNodeLockKeepalive(nid, tok, libId)
}

function bindUnloadListeners() {
  if (unloadBound || typeof window === 'undefined') return
  window.addEventListener('pagehide', handleUnloadRelease)
  window.addEventListener('beforeunload', handleUnloadRelease)
  unloadBound = true
}

function unbindUnloadListeners() {
  if (!unloadBound || typeof window === 'undefined') return
  window.removeEventListener('pagehide', handleUnloadRelease)
  window.removeEventListener('beforeunload', handleUnloadRelease)
  unloadBound = false
}

function startHeartbeat() {
  stopHeartbeat()
  lastActivityAt = Date.now()
  bindUnloadListeners()
  heartbeatTimer = setInterval(async () => {
    if (!myLockToken.value || !myLockNodeId.value) {
      stopHeartbeat()
      return
    }
    if (Date.now() - lastActivityAt >= IDLE_TIMEOUT_MS) {
      stopHeartbeat()
      notifyWarning('已超过 5 分钟无输入，编辑锁心跳已暂停，请保存或重新进入编辑')
      return
    }
    try {
      const secId = hasSections.value && activeSectionId.value !== LEGACY_DOC.id
        ? activeSectionId.value
        : ''
      const lockOpts = myLockLibraryId.value ? { libraryId: myLockLibraryId.value } : undefined
      const { data } = await acquireNodeLock(myLockNodeId.value, {
        section_id: secId,
        lock_token: myLockToken.value,
      }, lockOpts)
      if (data) syncLockToStore({ ...data, is_mine: true })
    } catch {
      stopHeartbeat()
      myLockToken.value = ''
      myLockNodeId.value = ''
      myLockLibraryId.value = ''
      unbindUnloadListeners()
      notifyWarning('编辑锁续约失败或已被释放，保存前请注意版本冲突')
    }
  }, HEARTBEAT_MS)
}

function noteEditActivity() {
  lastActivityAt = Date.now()
}

async function releaseMyLock() {
  stopHeartbeat()
  unbindUnloadListeners()
  const nid = myLockNodeId.value
  const tok = myLockToken.value
  const libId = myLockLibraryId.value
  myLockNodeId.value = ''
  myLockToken.value = ''
  myLockLibraryId.value = ''
  if (!nid || !tok) return
  try {
    await releaseNodeLock(nid, tok, libId ? { libraryId: libId } : undefined)
  } catch {
    // 锁可能已过期或被强释，忽略释锁异常
  }
  libraryStore?.applyLockEvent({
    node_id: nid,
    library_id: libId || libraryStore.activeLibraryId,
    locked: false,
  })
}

async function handleBeforeEdit(doc) {
  if (!canWrite.value) return false
  const nodeId = doc?.nodeId || props.nodeInfo?.id
  if (!nodeId) return false
  const secId = doc?.legacy ? '' : (doc?.sectionId || '')
  try {
    const payload = { section_id: secId }
    if (myLockToken.value && myLockNodeId.value === nodeId) {
      payload.lock_token = myLockToken.value
    }
    const { data } = await acquireNodeLock(nodeId, payload)
    myLockToken.value = data?.lock_token || myLockToken.value
    myLockNodeId.value = nodeId
    myLockLibraryId.value = data?.library_id || libraryStore?.activeLibraryId || ''
    versionConflict.value = false
    versionConflictMsg.value = ''
    evictedDraft.value = ''
    if (data) syncLockToStore({ ...data, is_mine: true })
    startHeartbeat()
    return true
  } catch (e) {
    const status = e?.response?.status
    const detail = String(e?.response?.data?.detail || '')
    if (status === 409 || detail.includes('E-LIB-008')) {
      const m = detail.match(/正由\s*([^\s（(]+)\s*编辑中/)
      if (m) {
        syncLockToStore({
          locked: true,
          node_id: nodeId,
          holder_name: m[1],
          ttl_seconds: 120,
          is_mine: false,
        })
      }
      try {
        const { data: lockInfo } = await getNodeLock(nodeId)
        if (lockInfo?.locked) syncLockToStore(lockInfo)
      } catch {
        // 已用错误文本兜底
      }
      return false
    }
    notifyError(formatError(e, { action: '获取编辑锁' }))
    return false
  }
}

async function handleEditEnd({ reason } = {}) {
  if (reason === 'doc-change' && myLockToken.value && myLockNodeId.value === props.nodeInfo?.id) {
    // 同节点切换小节：原地续约更新 section_id 不断锁（显式携带建锁时的 libraryId）
    const secId = hasSections.value && activeSectionId.value !== LEGACY_DOC.id
      ? activeSectionId.value
      : ''
    const lockOpts = myLockLibraryId.value ? { libraryId: myLockLibraryId.value } : undefined
    try {
      const { data } = await acquireNodeLock(myLockNodeId.value, {
        section_id: secId,
        lock_token: myLockToken.value,
      }, lockOpts)
      if (data) syncLockToStore({ ...data, is_mine: true })
    } catch {
      await releaseMyLock()
    }
    return
  }
  await releaseMyLock()
}

async function handleForceUnlock() {
  const nodeId = props.nodeInfo?.id
  if (!nodeId || !isOwner.value || forceUnlocking.value) return
  const who = activeLock.value?.holder_name || '当前持锁人'
  const ok = await confirmAction(`确定强制解除「${who}」对此节点的编辑锁吗？`)
  if (!ok) return
  forceUnlocking.value = true
  try {
    await releaseNodeLock(nodeId)
    libraryStore?.applyLockEvent({
      node_id: nodeId,
      library_id: libraryStore.activeLibraryId,
      locked: false,
      reason: 'force_released',
    })
    notifySuccess('已强制解除编辑锁')
  } catch (e) {
    notifyError(formatError(e, { action: '强制解锁' }))
  } finally {
    forceUnlocking.value = false
  }
}

async function handleForkForStudy() {
  const libId = libraryStore?.activeLibraryId
  if (!libId || forkingForStudy.value) return
  forkingForStudy.value = true
  const idemKey = makeIdempotencyKey('fork')
  try {
    const res = await libraryStore.forkAndSwitch(libId, {}, idemKey)
    notifySuccess(`已 Fork 为「${res?.library?.name || '我的知识库'}」，现在可以开始学习`)
    emit('forked', res?.library)
    emit('close')
  } catch (e) {
    notifyError(formatError(e, { action: 'Fork 知识库' }))
  } finally {
    forkingForStudy.value = false
  }
}

function isVersionConflictError(err) {
  const status = err?.response?.status
  const detail = String(err?.response?.data?.detail || err?.message || '')
  return status === 409 && detail.includes('E-LIB-009')
}

async function handleRefreshLatest(reloadFn) {
  versionConflict.value = false
  versionConflictMsg.value = ''
  if (typeof reloadFn === 'function') {
    await reloadFn({ keepEditing: false })
  } else {
    await workspaceRef.value?.reloadLatest?.({ keepEditing: false })
  }
  emit('refresh')
}

async function copyConflictDraft(draft) {
  try {
    await navigator.clipboard.writeText(draft || '')
    notifySuccess('已复制当前草稿到剪贴板')
  } catch {
    notifyWarning('复制失败，请手动选中编辑器内文字复制')
  }
}

/** 全屏：把模态撑满视口（阅读长讲义/写长文时的唯一诉求，不换路由也不换组件） */
const fullscreen = ref(false)

/* 节点小节化：仅 nodeInfo.has_sections === true 时启用（老节点行为完全不变） */
const hasSections = computed(() => props.nodeInfo?.has_sections === true)
const sections = computed(() => props.nodeInfo?.sections || [])

/* 阅读模式**恒有**左侧栏（老节点只列一项「正文」）。
   曾经左侧栏只在 has_sections=true 时渲染，而「生成小节」按钮又在栏内
   → 没小节就没有栏、没有栏就没有按钮，小节永远生成不出来（死锁，2026-09-27 修）。 */
const LEGACY_DOC = { id: '__content__', title: '正文', kind: 'custom', status: 'filled' }
const docList = computed(() => (hasSections.value ? sections.value : [LEGACY_DOC]))
const activeSectionId = ref('')
/* 侧栏外观/折叠/拖宽/宽度记忆一律交给全站统一的 SidePanel（与对话历史、图谱导航、出题历史同一套），
   本组件只留一个宽度与折叠态，不再自己写 aside + 折叠条。 */
const sidebarCollapsed = ref(false)
const sideWidth = ref(230)

/* ── 正文交给共用工作区（DocWorkspace）──
   本组件不再渲染正文/编辑器，只回答三个问题：现在该看哪一节、正文从哪读、存到哪。
   这两组适配器就是"知识节点小节"与"知识库文件"的全部差别（见 DocWorkspace 的注释）。 */
const workspaceRef = ref(null)

/** 当前要展示的文档：有小节 = 选中那一节；老节点 = 唯一那篇「正文」 */
const wsDoc = computed(() => {
  const info = props.nodeInfo
  if (!info) return null
  if (!hasSections.value) {
    return { id: info.id, nodeId: info.id, sectionId: '', name: '正文', legacy: true }
  }
  if (!activeSectionId.value) return null
  const s = sections.value.find(x => x.id === activeSectionId.value)
  return {
    // id 参与工作区的 watch：换节即重读（同一节点的不同小节必须是不同 id）
    id: `${info.id}:${activeSectionId.value}`,
    nodeId: info.id,
    sectionId: activeSectionId.value,
    name: s?.title || activeSectionId.value,
  }
})

/** 读正文：小节走 GET .../section/{sid}；老单 MD 在编辑/刷新时走 GET .../node/{id} 拉最新正文与版本号 */
async function wsLoadText(doc) {
  if (doc.legacy) {
    if (doc.refresh || doc.full) {
      const { data } = await fetchNodeDetail(doc.nodeId)
      if (data?.version != null) currentVersion.value = data.version
      if (data?.created_by_name || data?.updated_by_name) {
        localAttribution.value = {
          created_by_name: data.created_by_name || localAttribution.value.created_by_name,
          updated_by_name: data.updated_by_name || localAttribution.value.updated_by_name,
        }
      }
      if (data?.lock) {
        const holdingSelf = !!myLockToken.value && myLockNodeId.value === doc.nodeId
        if (!holdingSelf || (data.lock.locked && !data.lock.is_mine)) {
          syncLockToStore(data.lock)
        }
      }
      return { text: data?.content ?? '', editable: canWrite.value }
    }
    if (props.nodeInfo?.version != null) currentVersion.value = props.nodeInfo.version
    if (props.nodeInfo?.lock) {
      const holdingSelf = !!myLockToken.value && myLockNodeId.value === doc.nodeId
      if (!holdingSelf || (props.nodeInfo.lock.locked && !props.nodeInfo.lock.is_mine)) {
        syncLockToStore(props.nodeInfo.lock)
      }
    }
    return { text: props.nodeInfo?.content || '', editable: canWrite.value }
  }
  const { data } = await fetchNodeSection(doc.nodeId, doc.sectionId)
  if (data?.version != null) currentVersion.value = data.version
  if (data?.created_by_name || data?.updated_by_name) {
    localAttribution.value = {
      created_by_name: data.created_by_name || localAttribution.value.created_by_name,
      updated_by_name: data.updated_by_name || localAttribution.value.updated_by_name,
    }
  }
  if (data?.lock) {
    // 进入编辑拉取全文时已持有本节点锁，不被并发/陈旧的 locked:false 响应覆盖
    const holdingSelf = !!myLockToken.value && myLockNodeId.value === doc.nodeId
    if (!holdingSelf || (data.lock.locked && !data.lock.is_mine)) {
      syncLockToStore(data.lock)
    }
  }
  return {
    text: data?.content || '',
    // 小节写权限受库角色门控（canWrite）
    editable: canWrite.value,
  }
}

/**
 * 存正文（透传 expected_version 乐观并发校验；遇 409 [E-LIB-009] 保草稿并触发刷新横幅）。
 */
async function wsSaveText(doc, text) {
  const expectedVersion = currentVersion.value
  try {
    if (doc.legacy) {
      const saved = await new Promise((resolve, reject) => {
        emit('save-content', {
          nodeId: doc.nodeId,
          content: text,
          expectedVersion,
          onResult: (error, data) => {
            if (error) reject(typeof error === 'string' ? new Error(error) : error)
            else resolve(data)
          },
        })
      })
      if (saved?.version != null) currentVersion.value = saved.version
      if (saved?.updated_by_name) {
        localAttribution.value = { ...localAttribution.value, updated_by_name: saved.updated_by_name }
      }
      versionConflict.value = false
      versionConflictMsg.value = ''
      return
    }
    const { data } = await saveNodeSection(doc.nodeId, doc.sectionId, text, expectedVersion)
    if (data?.version != null) currentVersion.value = data.version
    if (data?.updated_by_name) {
      localAttribution.value = { ...localAttribution.value, updated_by_name: data.updated_by_name }
    }
    versionConflict.value = false
    versionConflictMsg.value = ''
    // 节点详情的 updated_at / content_status 变了 → 让父级重拉（图谱与看板跟着新）
    emit('refresh')
  } catch (e) {
    if (isVersionConflictError(e)) {
      versionConflict.value = true
      versionConflictMsg.value = e?.response?.data?.detail || '节点已被他人更新，点击刷新最新内容'
    }
    throw e
  }
}

/* 试题分组：与小节同侧边栏，懒加载（打开节点详情时请求一次；任意节点都展示） */
const quizzes = ref([])
const quizzesLoading = ref(false)
const quizzesError = ref('')

/* 题型 → 中文短标签（列表项徽标；未知类型兜底显示原值） */
const QUIZ_TYPE_LABELS = {
  single: '单选',
  multiple: '多选',
  judge: '判断',
  fill: '填空',
  short_answer: '简答',
}
function quizTypeLabel(t) {
  return QUIZ_TYPE_LABELS[t] || t
}

/** 题干截断（列表项约 40 字，超出省略；全文放 title 由模板负责） */
function truncateText(s, n = 40) {
  const t = (s || '').trim()
  return t.length > n ? t.slice(0, n) + '…' : t
}

/** 由 section_id 反查小节标题（用于「属 xxx」归属标记） */
function sectionTitle(id) {
  const s = sections.value.find(x => x.id === id)
  return s ? s.title : id
}

/* 小节级溯源：当前选中节带了 sources 就在正文上方标出「来源：资料·章节」
   （条目形状来自 manifest，见 KnowledgeGraph.create_section；老 manifest 无此键 → 空） */
const activeSources = computed(() => {
  const s = sections.value.find(x => x.id === activeSectionId.value)
  return s?.sources || []
})

/* ── 小节学习状态（已懂 / 不懂 / 已读完 / 出题通过）──
   数据源：`nodeInfo.sections[].learn`（后端 manifest 的 learn 子对象）。
   `mark_by` 记“谁标的”：user = 学生自己点的，ai = AI 讲完自动记的（工具 mark_section_understood）。
   本地**乐观更新**：点一下立刻改 UI，不整页重拉；父组件重拉后自动以服务端为准。 */
const DEFAULT_LEARN = { mark: 'unknown', read: false, passed: false, attempts: 0, mark_by: '' }
const localLearn = ref({})        // section_id → learn（本次会话内的乐观值）
const learnBusy = ref('')
const learnError = ref('')

watch(() => props.nodeInfo, () => { localLearn.value = {}; learnError.value = '' })

/** 某小节的学习状态（服务端值 ← 本地乐观值覆盖） */
function learnOf(s) {
  return { ...DEFAULT_LEARN, ...(s.learn || {}), ...(localLearn.value[s.id] || {}) }
}

const activeLearn = computed(() => {
  const s = sections.value.find(x => x.id === activeSectionId.value)
  return s ? learnOf(s) : DEFAULT_LEARN
})

/** 已通过 / 总节数（本地统计 → 标记后立即变） */
const learnProgress = computed(() => {
  const list = sections.value
  if (!list.length) return null
  return { total: list.length, passed: list.filter(s => learnOf(s).passed).length }
})

/** 小节列表上的状态小标签（空文本 = 未标记，不占位）
    「已懂」「不懂」都要区分**谁标的**：AI 讲完自动记的与你自己点的是两回事 */
function learnTag(s) {
  const st = learnOf(s)
  if (st.passed) return { text: '通过', cls: 'lp-passed', title: '已通过出题验证' }
  if (st.mark === 'understood') {
    return st.mark_by === 'ai'
      ? { text: '已懂', cls: 'lp-understood lp-ai', title: 'AI 讲完后自动标记，需出题答对才算通过' }
      : { text: '已懂', cls: 'lp-understood', title: '已标记，进对话时先出题验证' }
  }
  if (st.mark === 'confused') {
    return st.mark_by === 'ai'
      ? { text: '不懂', cls: 'lp-confused lp-ai', title: '连续两次答错，系统已自动标记' }
      : { text: '不懂', cls: 'lp-confused', title: '已标记，进对话时从这里讲' }
  }
  if (st.read) return { text: '已读', cls: 'lp-read', title: '已标记为读完' }
  return { text: '', cls: 'lp-none', title: '未标记' }
}

/** 标记小节状态（已懂 / 不懂 / 已读完）；全部通过时通知父组件刷图谱 */
async function markLearn(sectionId, patch) {
  if (!sectionId || sectionId === LEGACY_DOC.id || learnBusy.value) return
  learnBusy.value = sectionId
  learnError.value = ''
  try {
    const { data } = await updateSectionLearn(props.nodeInfo.id, sectionId, patch)
    localLearn.value = { ...localLearn.value, [sectionId]: data.learn || {} }
    // 掌握度被后端改了（全部小节通过 → 置 100）：通知父组件刷新详情与图谱
    if (data.mastery !== undefined && data.mastery !== props.nodeInfo.mastery) {
      emit('refresh')
    }
  } catch (e) {
    learnError.value = formatError(e)
  } finally {
    learnBusy.value = ''
  }
}

/* 「在图谱中显示」的来源高亮：属于该高亮资料的小节/题目加醒目样式。
   doc_id 比对统一字符串化（后端两处分别来自 JSON 与 SQL，类型不保证一致）。 */
const highlightDocId = computed(() => {
  const id = props.sourceDocId
  return id === null || id === undefined || id === '' ? '' : String(id)
})
function sectionHasSource(s) {
  return !!highlightDocId.value
    && (s.sources || []).some(x => String(x.doc_id) === highlightDocId.value)
}
function quizHasSource(q) {
  return !!highlightDocId.value
    && (q.source_docs || []).some(d => String(d.doc_id) === highlightDocId.value)
}
function sourceLabel(s) {
  const name = s.doc_name || '未知资料'
  return s.section ? `${name} · ${s.section}` : name
}

/**
 * 懒加载该节点的试题：打开节点详情时请求一次。
 * 副作用：更新 quizzes / quizzesLoading / quizzesError。失败不清屏，仅就地在分组内提示。
 */
async function loadQuizzes() {
  quizzesLoading.value = true
  quizzesError.value = ''
  try {
    const { data } = await fetchNodeQuizzes(props.nodeInfo.id)
    quizzes.value = data?.quizzes || []
  } catch (e) {
    quizzes.value = []
    quizzesError.value = formatError(e, { action: '加载试题' })
  } finally {
    quizzesLoading.value = false
  }
}

/** 题目来源文件（侧边栏一行展示；无来源 → 空串不占位） */
function quizDocLabel(q) {
  return (q.source_docs || []).map(d => d.doc_name || `#${d.doc_id}`).join('、')
}

/* 按小节出题：后台生成（~40s），题目会挂到该节。按钮在任务期间禁用防连点。
   40s 后自动刷一次试题列表 —— quiz_ready 事件把题目送进对话，这里只补侧边栏。 */
const sectionQuiz = ref('')          // 正在出题的小节 id（空 = 空闲）
const sectionQuizError = ref('')

async function quizFromSection(s) {
  if (sectionQuiz.value) return
  sectionQuizError.value = ''
  sectionQuiz.value = s.id
  try {
    await generateSectionQuiz(props.nodeInfo.id, s.id)
    setTimeout(() => {
      sectionQuiz.value = ''
      if (props.visible) loadQuizzes()
    }, 45000)
  } catch (e) {
    sectionQuiz.value = ''
    sectionQuizError.value = formatError(e, { action: '本节出题' })
  }
}

/** 点击题目 → 通知父组件跳到出题页并聚焦该题 */
function openQuiz(q) {
  emit('open-quiz', { nodeId: props.nodeInfo.id, nodeName: props.nodeInfo.name, questionId: q.id })
}

/** 「去出题」→ 通知父组件跳到出题页（只带节点名，不带题 id） */
function openQuizCreator() {
  emit('open-quiz', { nodeId: props.nodeInfo.id, nodeName: props.nodeInfo.name })
}

/* kind 是后端软标签（definition/formula/method/example/mistake/custom…），
   只用于挑图标名，未知 kind 落到默认。图形定义在 utils/icons.js。 */
const KIND_ICONS = {
  definition: 'kindDefinition',
  formula: 'kindFormula',
  method: 'kindMethod',
  example: 'kindExample',
  mistake: 'kindMistake',
  _default: 'fileText',
}

/** 侧边栏点击：有 manifest → 切到该小节；老节点 → 只有「正文」一项（正文已在详情里） */
function selectDoc(s) {
  const nextId = hasSections.value ? s.id : LEGACY_DOC.id
  if (nextId === activeSectionId.value) return
  // 未保存的修改不能因为点一下左侧就没了（判断在 DocWorkspace 里）
  if (workspaceRef.value?.canLeave?.() === false) return
  activeSectionId.value = nextId
}

/** 按 kind 取图标名（交给 <AppIcon> 渲染） */
function kindIcon(kind) {
  return KIND_ICONS[kind] || KIND_ICONS._default
}

/* 面板尺寸 / 正文字号来自设置页（模块级单例，改设置即时生效）。
   全屏时不参与尺寸计算（inset:0 铺满），阅读模式带左侧栏故比编辑态宽。 */
const { prefs: detailPrefs } = useDetailPrefs()
const panelStyle = computed(() => {
  if (fullscreen.value) {
    return {
      width: '100vw',
      maxWidth: '100vw',
      height: '100vh',
      maxHeight: '100vh',
      borderRadius: '0',
      '--detail-font-size': `${detailPrefs.value.fontSize}px`,
    }
  }
  return {
    width: `min(${Math.round(880 * detailPrefs.value.scale)}px, 95vw)`,
    maxHeight: `${Math.min(85 * detailPrefs.value.scale, 95)}vh`,
    '--detail-font-size': `${detailPrefs.value.fontSize}px`,
  }
})

/* 换节点 / 数据刷新：`nodeInfo` 是父级每次 fetch 都新建的对象，
   **保存小节后 emit('refresh') 也会走这里** —— 所以不能无条件重置，
   否则用户改完第 3 节、保存，视图会跳回第 1 节（真实 bug，2026-11-15 发现）。

   判据：节点 id 变了才算"换节点"，才回到默认小节；同节点刷新只保留当前小节
   （若它已被删掉，才回落到第一节）。 */
watch(() => props.nodeInfo, (val, old) => {
  if (!val) return
  const sameNode = old && old.id === val.id
  if (!sameNode) {
    if (myLockNodeId.value && myLockNodeId.value !== val.id) releaseMyLock()
    fullscreen.value = false
    versionConflict.value = false
    versionConflictMsg.value = ''
    evictedDraft.value = ''
  }

  currentVersion.value = val.version ?? 1
  localAttribution.value = {
    created_by_name: val.created_by_name || '',
    updated_by_name: val.updated_by_name || '',
  }
  if (val.lock) {
    const holdingSelf = !!myLockToken.value && myLockNodeId.value === val.id
    if (!holdingSelf || (val.lock.locked && !val.lock.is_mine)) {
      syncLockToStore(val.lock)
    }
  }

  // 试题分组：换节点才重置并重拉（同节点刷新不动，免得每次保存都闪一下）
  if (!sameNode) {
    quizzes.value = []
    quizzesError.value = ''
    quizzesLoading.value = false
    sectionQuiz.value = ''
    sectionQuizError.value = ''
    loadQuizzes()
  }

  if (!val.has_sections) {
    activeSectionId.value = LEGACY_DOC.id
    return
  }

  const ids = (val.sections || []).map(s => s.id)
  // 当前小节还在就留着（刷新不该挪动用户的位置）
  if (sameNode && ids.includes(activeSectionId.value)) return

  // 来源高亮时优先打开**第一个属于该资料**的小节（否则默认第一节）
  const hit = (val.sections || []).find(s => sectionHasSource(s))
  if (hit) activeSectionId.value = hit.id
  else if (ids.length) activeSectionId.value = ids[0]
  else activeSectionId.value = ''
}, { immediate: true })

// 弹窗关闭时立即释放所持编辑锁
watch(() => props.visible, (vis) => {
  if (!vis) {
    versionConflict.value = false
    versionConflictMsg.value = ''
    evictedDraft.value = ''
    releaseMyLock()
  }
})

// 若我的锁被所有者通过 SSE 强释：停止心跳、真正退出编辑态，并用可关闭横幅保留草稿供复制恢复
watch(activeLock, (lk) => {
  if (!myLockToken.value || myLockNodeId.value !== props.nodeInfo?.id) return
  if (!lk?.locked || (lk.holder_id != null && !isMyLock.value)) {
    const editingNow = isWorkspaceEditing()
    const draft = editingNow ? (workspaceRef.value?.getDraft?.() || '') : ''
    stopHeartbeat()
    unbindUnloadListeners()
    myLockToken.value = ''
    myLockNodeId.value = ''
    myLockLibraryId.value = ''
    if (editingNow) {
      evictedDraft.value = draft
      notifyWarning('你的编辑锁已被释放，已为你保留草稿')
      workspaceRef.value?.forceExitEdit?.({ preserveDraft: true })
    }
  }
})

function requestClose() {
  if (workspaceRef.value?.canLeave?.() === false) return
  releaseMyLock()
  emit('close')
}

// 弹窗开着时在图谱里换了一份高亮资料 → 直接跳到该资料的第一个小节
watch(() => props.sourceDocId, () => {
  const hit = (props.nodeInfo?.sections || []).find(s => sectionHasSource(s))
  if (hit) activeSectionId.value = hit.id
})

/* Esc 关闭弹窗：window 上挂一次即可（不用 watch(visible) 反复绑/解绑）。
   只在 visible 为真时响应，弹窗关着时不抢别的组件的 Esc。
   全屏时 Esc 先退全屏（一次 Esc 直接关掉正在读的长文太粗暴）。 */
function handleKeydown(e) {
  if (e.key !== 'Escape' || !props.visible) return
  // 编辑器自己也会用 Esc（退出全屏编辑/关弹层），正在编辑时让给它
  if (document.activeElement?.closest?.('.vditor')) return
  if (fullscreen.value) {
    fullscreen.value = false
    return
  }
  requestClose()
}
onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  if (libraryStore?.registerBeforeSwitchGuard) {
    unregisterSwitchGuard = libraryStore.registerBeforeSwitchGuard(async () => {
      if (!props.visible) return true
      if (workspaceRef.value?.canLeave?.() === false) return false
      await releaseMyLock()
      return true
    })
  }
})
onUnmounted(() => {
  window.removeEventListener('keydown', handleKeydown)
  unregisterSwitchGuard?.()
  unregisterSwitchGuard = null
  releaseMyLock()
})

/* 掌握程度不再由节点详情手动调整：主信号是出题判分（grade_answer） */
</script>

<template>
  <Transition name="modal">
    <div v-if="visible && nodeInfo" class="modal-overlay" @click.self="requestClose">
      <div class="modal-panel" :style="panelStyle">
        <!-- 顶部栏 -->
        <div class="modal-header">
          <div class="nd-title-wrap">
            <h2 class="modal-title">{{ nodeInfo.name }}</h2>
            <div class="nd-attrib">
              <span class="nd-version-pill">v{{ displayVersion }}</span>
              <span v-if="displayCreatedBy" class="nd-attrib-item">创建：{{ displayCreatedBy }}</span>
              <span v-if="displayUpdatedBy" class="nd-attrib-item">更新：{{ displayUpdatedBy }}</span>
            </div>
          </div>
          <div class="modal-actions">
            <!-- 去学习（仅所有者可学；他人库替换为「Fork 后开始学习」） -->
            <button
              v-if="canStudy"
              class="action-btn learn-btn"
              title="按小节带你过一遍这个知识点"
              @click="emit('go-learn', nodeInfo.id)"
            >
              <AppIcon name="bookOpen" :size="16" />
              去学习
            </button>
            <button
              v-else
              class="action-btn learn-btn"
              :disabled="forkingForStudy"
              title="Fork 到自己名下后即可记录掌握度与学习进度"
              @click="handleForkForStudy"
            >
              <AppIcon name="gitFork" :size="15" />
              {{ forkingForStudy ? 'Fork 中…' : 'Fork 后开始学习' }}
            </button>
            <!-- 全屏：读长讲义/写长文的唯一诉求。只改面板尺寸，不换路由也不换组件 -->
            <button
              class="action-btn icon-only"
              :title="fullscreen ? '退出全屏（Esc）' : '全屏阅读'"
              @click="fullscreen = !fullscreen"
            >
              <AppIcon :name="fullscreen ? 'minimize' : 'maximize'" :size="16" />
            </button>
            <button class="action-btn close-btn" @click="requestClose" title="关闭">
              <AppIcon name="x" :size="18" />
            </button>
          </div>
        </div>

        <!-- 主体：左侧栏（小节 / 试题）复用全站统一的 SidePanel（拖宽 / 折叠 / 宽度记忆），
             不再自带「折叠按钮独占一条空白带」的旧写法；右侧仍是共用工作区 DocWorkspace。 -->
        <div class="sections-layout">
          <SidePanel
            side="left"
            label="小节"
            v-model:width="sideWidth"
            v-model:collapsed="sidebarCollapsed"
            :min="150"
            :max="360"
            storage-key="nodeDetail"
            :style="{ height: 'auto', alignSelf: 'stretch' }"
          >
            <div class="nd-side">
              <div class="nd-side-head">
                <span class="nd-side-title">小节</span>
                <span class="nd-side-count">{{ docList.length }}</span>
                <button
                  v-if="canStudy"
                  type="button"
                  class="nd-quiz-new"
                  title="按这个知识点去出题"
                  @click="openQuizCreator"
                >
                  <AppIcon name="plusCircle" :size="14" />
                  出题
                </button>
              </div>
              <div class="sidebar-body nd-side-body">
                <ul class="sidebar-nav section-list">
                  <li v-for="s in docList" :key="s.id" class="section-row">
                    <button
                      type="button"
                      class="sidebar-item section-item"
                      :class="{ 'is-active': s.id === activeSectionId, 'is-failed': s.status === 'failed',
                                'is-pending': s.status === 'pending', 'is-source-hit': sectionHasSource(s) }"
                      :title="s.title"
                      @click="selectDoc(s)"
                    >
                      <AppIcon class="section-kind-icon" :name="kindIcon(s.kind)" :size="16" />
                      <span class="section-title">{{ s.title }}</span>
                      <!-- 学习状态：通过 > 已懂 > 不懂 > 已读（未标记不占位） -->
                      <span
                        v-if="hasSections && s.id !== LEGACY_DOC.id && learnTag(s).text"
                        class="section-learn-tag"
                        :class="learnTag(s).cls"
                        :title="learnTag(s).title"
                      >{{ learnTag(s).text }}</span>
                    </button>
                    <!-- 按小节出题（需可写且可学；老节点的「正文」项没有小节 id，不显示） -->
                    <button
                      v-if="canWrite && canStudy && hasSections && s.id !== LEGACY_DOC.id"
                      type="button"
                      class="section-quiz-btn"
                      :disabled="!!sectionQuiz"
                      :title="sectionQuiz === s.id ? '出题中，约 40 秒' : '针对本节出一道题'"
                      @click.stop="quizFromSection(s)"
                    >
                      <AppIcon name="plusCircle" :size="13" />
                    </button>
                  </li>
                </ul>
                <p v-if="sectionQuizError" class="save-error section-gen-error">{{ sectionQuizError }}</p>

                <!-- 试题分组（同一侧栏，小节列表下方）：懒加载，点击跳查出题页 -->
                <div class="quiz-group">
                  <div class="sidebar-group-title quiz-group-head">
                    试题<span v-if="quizzes.length" class="quiz-count">{{ quizzes.length }}</span>
                  </div>
                  <p v-if="quizzesLoading" class="section-hint quiz-group-hint">加载中…</p>
                  <p v-else-if="quizzesError" class="save-error section-gen-error">{{ quizzesError }}</p>
                  <template v-else>
                    <ul v-if="quizzes.length" class="quiz-list">
                      <li v-for="q in quizzes" :key="q.id">
                        <button
                          type="button"
                          class="sidebar-item quiz-item"
                          :class="{ 'is-source-hit': quizHasSource(q) }"
                          :title="q.question"
                          @click="openQuiz(q)"
                        >
                          <span class="quiz-item-main">
                            <span class="quiz-type-badge">{{ quizTypeLabel(q.type) }}</span>
                            <span class="quiz-text">{{ truncateText(q.question) }}</span>
                          </span>
                          <span v-if="q.wrong" class="quiz-wrong-mark" title="最近一次作答为错，订正后自动消失">答错过</span>
                          <span v-if="q.section_id" class="quiz-node-mark">属 {{ sectionTitle(q.section_id) }}</span>
                          <span v-if="quizDocLabel(q)" class="quiz-doc-mark">来源：{{ quizDocLabel(q) }}</span>
                        </button>
                      </li>
                    </ul>
                    <div v-else class="quiz-empty">
                      <span>还没有试题</span>
                      <button v-if="canStudy" type="button" class="quiz-goto-btn" @click="openQuizCreator">去出题</button>
                    </div>
                  </template>
                </div>
              </div>
            </div>
          </SidePanel>
          <div class="section-content">
            <template v-if="hasSections">
              <!-- 学习状态操作条：用户自己标记“这一节我懂不懂 / 读完了没”。
                   这里是**用户**的入口；AI 讲完一节也会自动记「已懂」（mark_by='ai'，虚线描边区分）。
                   已懂 ≠ 通过 —— 进对话后会先出题验证（后端口径，见 section_learn）。 -->
              <div v-if="canStudy && activeSectionId && activeSectionId !== LEGACY_DOC.id" class="section-learn-bar">
                <button
                  type="button" class="slb-btn"
                  :class="{ on: activeLearn.mark === 'understood' }"
                  :disabled="learnBusy === activeSectionId"
                  title="标记为已懂，进对话时先出题验证"
                  @click="markLearn(activeSectionId, { mark: 'understood' })"
                >已懂</button>
                <button
                  type="button" class="slb-btn"
                  :class="{ on: activeLearn.mark === 'confused' }"
                  :disabled="learnBusy === activeSectionId"
                  title="标记为不懂，去学习时从这里开始讲"
                  @click="markLearn(activeSectionId, { mark: 'confused' })"
                >不懂</button>
                <label class="slb-read">
                  <input
                    type="checkbox"
                    :checked="activeLearn.read"
                    :disabled="learnBusy === activeSectionId"
                    @change="markLearn(activeSectionId, { read: $event.target.checked })"
                  >
                  已读完
                </label>
                <span v-if="activeLearn.passed" class="slb-passed">✓ 已通过</span>
                <span
                  v-else-if="activeLearn.mark === 'understood' && activeLearn.mark_by === 'ai'"
                  class="slb-ai-mark"
                  title="AI 讲完后自动标记，需出题答对才算通过"
                >待验证</span>
                <span v-if="learnProgress" class="slb-progress">
                  {{ learnProgress.passed }}/{{ learnProgress.total }} 节
                </span>
              </div>
              <div v-else-if="!canStudy && activeSectionId && activeSectionId !== LEGACY_DOC.id" class="nd-fork-hint-bar">
                <AppIcon name="info" :size="13" />
                <span>他人知识库不可直接记录学习状态</span>
                <button
                  type="button"
                  class="nd-fork-inline-btn"
                  :disabled="forkingForStudy"
                  @click="handleForkForStudy"
                >
                  <AppIcon name="gitFork" :size="12" />
                  Fork 后开始学习
                </button>
              </div>
              <p v-if="learnError" class="save-error section-gen-error">{{ learnError }}</p>
              <!-- 小节级溯源：本节的资料来源（无来源不占位） -->
              <p v-if="activeSources.length" class="section-sources">
                来源：
                <span v-for="(s, i) in activeSources" :key="i">{{ sourceLabel(s) }}<span
                  v-if="i < activeSources.length - 1">、</span></span>
              </p>
            </template>

            <!-- 视频出处：这个知识点在课堂视频的哪一分钟讲过（反查 /knowledge/node/{id}/video-sources）。
                 放在小节溯源之后、正文之前 —— 溯源信息聚在一起，读正文前先知道"这话从哪来"。
                 无视频出处的节点**整卡不渲染**（组件内 v-if），所以绝大多数节点看不到它，
                 不会凭空多出一条空区块。 -->
            <VideoSourceCard
              v-if="nodeInfo?.id"
              :node-id="String(nodeInfo.id)"
              @open-lecture="emit('open-lecture', $event)"
            />

            <!-- 正文：阅读/编辑都交给共用工作区（与知识库页同一个组件、同一个编辑器）。
                 节点侧只提供三个适配器：读这节正文 / 存这节正文 / 没有原件。 -->
            <DocWorkspace
              ref="workspaceRef"
              bare
              :doc="wsDoc"
              :load-text="wsLoadText"
              :save-text="wsSaveText"
              :before-edit="handleBeforeEdit"
              :readonly-reason="lockReadonlyReason"
              :can-edit="canWrite"
              empty-title="这个节点还没有正文"
              empty-hint="可以让 AI 在对话里补全，或让它重新做一次小节化"
              @edit-end="handleEditEnd"
              @edit-activity="noteEditActivity"
            >
              <template #readonly-actions>
                <button
                  v-if="lockedByOther && isOwner"
                  type="button"
                  class="nd-force-unlock-btn"
                  :disabled="forceUnlocking"
                  @click="handleForceUnlock"
                >
                  <AppIcon name="unlock" :size="12" />
                  <span>{{ forceUnlocking ? '解锁中…' : '强制解锁' }}</span>
                </button>
              </template>
              <template #conflict="{ draft, reload }">
                <div v-if="versionConflict" class="nd-conflict-bar" role="alert">
                  <AppIcon name="alertCircle" :size="14" />
                  <span class="nd-conflict-text">
                    {{ versionConflictMsg || '节点已被他人更新，点击刷新最新内容' }}
                  </span>
                  <button
                    type="button"
                    class="nd-conflict-btn"
                    @click="copyConflictDraft(draft)"
                  >
                    <AppIcon name="copy" :size="12" />
                    复制草稿
                  </button>
                  <button
                    type="button"
                    class="nd-conflict-btn nd-conflict-btn--primary"
                    @click="handleRefreshLatest(reload)"
                  >
                    <AppIcon name="refresh" :size="12" />
                    刷新最新内容
                  </button>
                </div>
                <div v-else-if="evictedDraft" class="nd-evicted-bar" role="alert">
                  <AppIcon name="alertCircle" :size="14" />
                  <span class="nd-conflict-text">
                    编辑锁已被释放，已为你保留刚才的草稿，可先复制保存再继续编辑。
                  </span>
                  <button
                    type="button"
                    class="nd-conflict-btn"
                    @click="copyConflictDraft(evictedDraft)"
                  >
                    <AppIcon name="copy" :size="12" />
                    复制草稿
                  </button>
                  <button
                    type="button"
                    class="nd-conflict-btn"
                    @click="evictedDraft = ''"
                  >
                    关闭
                  </button>
                </div>
              </template>
            </DocWorkspace>
          </div>
        </div>
      </div>
    </div>
  </Transition>
</template>

<style scoped>
.modal-overlay {
  position: fixed; inset: 0; z-index: 1000;
  background: var(--color-bg-overlay);
  display: flex; align-items: center; justify-content: center;
}

.modal-panel {
  width: min(680px, 95vw); max-height: 85vh;
  background: var(--color-bg-primary); border-radius: var(--radius-xl);
  display: flex; flex-direction: column;
  box-shadow: var(--shadow-popup);
  overflow: hidden;
  transition: width 0.15s ease, max-height 0.15s ease;
}

.modal-header {
  display: flex; align-items: center; justify-content: space-between;
  padding: 18px 24px; border-bottom: 1px solid var(--color-border);
  flex-shrink: 0;
}

/* min-width:0 + ellipsis：窄屏时标题先收缩，别把右侧按钮挤出面板 */
.nd-title-wrap {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.nd-attrib {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11px;
  color: var(--color-text-placeholder);
}
.nd-version-pill {
  padding: 0 6px;
  border-radius: var(--radius-xs);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-weight: 600;
}
.nd-attrib-item {
  white-space: nowrap;
}
.nd-fork-hint-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 24px;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-info-soft);
  color: var(--color-text-secondary);
  font-size: 12px;
}
.nd-fork-inline-btn {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 9px;
  border: 1px solid var(--color-primary);
  border-radius: var(--radius-md);
  background: var(--color-primary);
  color: var(--color-text-inverse);
  font-size: 12px;
  cursor: pointer;
}
.nd-fork-inline-btn:disabled { opacity: 0.6; cursor: not-allowed; }
.nd-force-unlock-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-sm);
  background: var(--color-bg-card);
  color: var(--color-warning);
  font-size: 12px;
  cursor: pointer;
  flex-shrink: 0;
}
.nd-force-unlock-btn:hover:not(:disabled) {
  background: var(--color-warning);
  color: var(--color-text-inverse);
}
.nd-conflict-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 14px;
  border-bottom: 1px solid var(--color-danger);
  background: var(--color-danger-soft);
  color: var(--color-danger);
  font-size: 12px;
  flex-shrink: 0;
}
.nd-evicted-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 14px;
  border-bottom: 1px solid var(--color-warning);
  background: var(--color-warning-soft);
  color: var(--color-warning);
  font-size: 12px;
  flex-shrink: 0;
}
.nd-conflict-text {
  flex: 1 1 auto;
  min-width: 160px;
}
.nd-conflict-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-sm);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  font-size: 12px;
  cursor: pointer;
}
.nd-conflict-btn--primary {
  border-color: var(--color-danger);
  background: var(--color-danger);
  color: var(--color-text-inverse);
}
.modal-title { font-size: 18px; font-weight: 700; color: var(--color-text-primary); margin: 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.modal-actions { display: flex; align-items: center; gap: 8px; }

.action-btn {
  display: flex; align-items: center; gap: 5px;
  padding: 6px 14px; border: 1px solid var(--color-border);
  border-radius: var(--radius-md); background: var(--color-bg-secondary); color: var(--color-text-secondary);
  font-size: 13px; cursor: pointer; transition: all 0.15s;
  white-space: nowrap;
}
.action-btn:hover { background: var(--color-bg-hover); border-color: var(--color-border-light); }
/* 纯图标按钮（全屏/关闭）：不给文字，靠 title 说明，顶部栏因此少一截 */
.icon-only { padding: 6px 8px; }
.close-btn { border: none; background: transparent; color: var(--color-text-muted); padding: 6px; }
.close-btn:hover { background: var(--color-bg-hover); color: var(--color-text-primary); }

/* 侧栏内部：标题行 + 可滚列表。折叠/拖宽/宽度记忆全在 SidePanel，这里不再有折叠条。 */
.nd-side { display: flex; flex-direction: column; flex: 1 1 auto; height: 100%; min-height: 0; }
/* 首行与 SidePanel 的折叠按钮同一行：左内边距由 --sp-head-pad-l 让出（右栏时回落自己的 12px） */
.nd-side-head {
  display: flex; align-items: center; gap: 6px; flex-shrink: 0;
  padding: 11px max(8px, var(--sp-head-pad-r, 0px)) 9px max(12px, var(--sp-head-pad-l, 0px));
  border-bottom: 1px solid var(--color-border);
}
.nd-side-title { font-size: 13px; font-weight: 600; color: var(--color-text-primary); }
.nd-side-count {
  min-width: 18px; padding: 0 5px; border-radius: var(--radius-md);
  background: var(--color-bg-hover); color: var(--color-text-muted);
  font-size: 11px; line-height: 16px; text-align: center;
}
.nd-quiz-new {
  margin-left: auto; display: inline-flex; align-items: center; gap: 4px;
  padding: 3px 8px; border: 1px solid var(--color-border); border-radius: var(--radius-md);
  background: transparent; color: var(--color-text-secondary);
  font-size: 12px; cursor: pointer; transition: all 0.15s;
}
.nd-quiz-new:hover { border-color: var(--color-accent); color: var(--color-accent); }

/* 正文区：内部是 DocWorkspace（阅读 + 编辑），这里只给它一个能撑满的高度容器。
   排版样式（.markdown-body）原先由本组件维护，已随编辑器一起搬进 DocWorkspace —— 
   两个组件各写一套 Markdown 排版正是这次要消除的重复。 */
.section-content {
  flex: 1; min-width: 0; min-height: 0;
  display: flex; flex-direction: column;
}
.save-error { color: var(--color-red); font-size: 13px; margin: 0; }

/* 小节模式：左列表 / 右正文。侧栏与宽度由 SidePanel 提供，
   这里只留弹窗特有的状态色与列表行内部排版。 */
.sections-layout { flex: 1; min-height: 0; display: flex; }
/* SidePanel 的根是 width:auto + height:100%，在这条 flex 行里两处都会落空：
   ① 高度只长到内容高度（不跟右侧对齐）→ 根改 height:auto + align-self:stretch；
   ② 宽度被右侧 flex:1 的正文挤成一条边线 → 内层 .sp-body 禁止收缩，
      根按 .sp-body 的宽度（SidePanel 自己算的，含折叠/拖宽/过渡）定宽。 */
.sections-layout :deep(.sp-body) { flex-shrink: 0; }
.section-gen-error { margin: 8px 0 0; font-size: 12px; }
/* .sidebar-body 已给弹性/滚动/内边距，这里补纵向排列（试题分组要接在小节列表下方） */
.nd-side-body { display: flex; flex-direction: column; }
/* .sidebar-nav 已给纵向列表与间距；ul 自身样式要清掉（含内边距，避免与外层叠成双份） */
.section-list { list-style: none; margin: 0; padding: 0; }
/* 小节行 = 小节按钮 + 「针对本节出题」按钮（行内 flex，按钮不挤走标题） */
.section-row { display: flex; align-items: center; gap: 2px; }
/* 外观来自 .sidebar-item，这里只让按钮在小节行里占满剩余宽度 */
.section-row .section-item { flex: 1; min-width: 0; }
.section-quiz-btn {
  flex-shrink: 0; display: inline-flex; align-items: center; justify-content: center;
  width: 24px; height: 24px; padding: 0; border: none; border-radius: var(--radius-md);
  background: transparent; color: var(--color-text-muted); cursor: pointer;
  opacity: 0.55; transition: all 0.15s;
}
.section-quiz-btn:hover:not(:disabled) { background: var(--color-bg-hover); color: var(--color-accent); opacity: 1; }
.section-quiz-btn:disabled { cursor: not-allowed; opacity: 0.3; }
/* 状态色覆盖 .sidebar-item 的默认/激活外观（hover 与 is-active 由设计系统提供） */
.section-item.is-failed { color: var(--color-red); }        /* 生成失败：警示色 */
.section-item.is-pending { color: var(--color-text-muted); } /* 待生成：次要色 */
/* 来源高亮（「在图谱中显示」命中的资料）—— 放在 .is-active 之后，两者同时命中时以它为准 */
.section-item.is-source-hit { background: var(--color-green-light); color: var(--color-green); font-weight: 600; }
.section-kind-icon { flex-shrink: 0; display: inline-flex; }
.section-title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 试题分组（同一侧栏，小节列表下方）：只用一条分隔线与小节列表分开，不再叠一层内边距 */
.quiz-group { border-top: 1px solid var(--color-border); margin-top: 8px; }
.quiz-group-head { padding: 8px var(--space-sm) var(--space-xs); }
.quiz-count { margin-left: 6px; font-weight: 400; color: var(--color-text-muted); }
.quiz-group-hint { padding: 2px; margin: 0; font-size: 12px; }
.quiz-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 2px; }
/* 紧凑变体：外观（内边距 / 圆角 / hover）沿用 .sidebar-item，只把密度压小 ——
   一行要放题型徽标 + 题干 + 来源，按 .sidebar-item 的 14px 字号会挤掉题干 */
.quiz-item {
  flex-direction: column;
  align-items: stretch;
  gap: 3px;
  padding: var(--space-xs) var(--space-sm);
  font-size: var(--font-size-sm);
}
.quiz-item.is-source-hit { background: var(--color-green-light); }
.quiz-item-main { display: flex; align-items: center; gap: 6px; min-width: 0; }
.quiz-type-badge {
  flex-shrink: 0; padding: 1px 6px; border-radius: var(--radius-md); font-size: 11px; font-weight: 600;
  background: var(--color-accent-light); color: var(--color-accent);
}
.quiz-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 「答错过」= 该题最近一次作答为错（错题挂知识点，订正答对后后端自动置 false） */
.quiz-wrong-mark {
  align-self: flex-start; flex-shrink: 0; padding: 0 5px; border-radius: var(--radius-md);
  font-size: 11px; font-weight: 600; color: var(--color-red); background: var(--color-red-light);
}
.quiz-node-mark { font-size: 11px; color: var(--color-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.quiz-doc-mark { font-size: 11px; color: var(--color-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.quiz-empty { display: flex; flex-direction: column; gap: 6px; padding: 4px 2px; font-size: 12px; color: var(--color-text-muted); }
.quiz-goto-btn {
  align-self: flex-start; padding: 4px 10px; border: 1px solid var(--color-border);
  border-radius: var(--radius-md); background: var(--color-bg-secondary); color: var(--color-text-secondary);
  font-size: 12px; cursor: pointer; transition: all 0.15s;
}
.quiz-goto-btn:hover { background: var(--color-bg-hover); border-color: var(--color-border-light); color: var(--color-text-primary); }

/* 小节级溯源：正文上方一行浅色来源标注 */
.section-sources {
  margin: 0; padding: 8px 24px; flex-shrink: 0;
  font-size: 12px; color: var(--color-text-muted);
  border-bottom: 1px solid var(--color-border);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.section-hint { padding: 16px 24px; margin: 0; font-size: 13px; color: var(--color-text-muted); }

/* 弹窗动画 */
.modal-enter-active, .modal-leave-active { transition: opacity 0.2s ease; }
.modal-enter-from, .modal-leave-to { opacity: 0; }
.modal-enter-from .modal-panel, .modal-leave-to .modal-panel { transform: scale(0.95); }
/* ── 小节学习状态（用户标记：已懂 / 不懂 / 已读完）──
   从「盒子卡片」改成一条贴边细行：与上面的溯源行、下面的正文保持同一左右内边距，
   少一层描边和底色，读长文时视线不被框住。 */
.section-learn-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px 24px;
  border-bottom: 1px solid var(--color-border);
  font-size: 12px;
}
.slb-btn {
  font-family: inherit;
  font-size: 12px;
  padding: 2px 10px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--color-border-default, #ddd);
  background: transparent;
  color: var(--color-text-secondary);
  cursor: pointer;
}
.slb-btn:hover:not(:disabled) { border-color: var(--color-accent); color: var(--color-text-primary); }
.slb-btn.on {
  border-color: var(--color-accent);
  background: var(--color-accent-light);
  color: var(--color-text-primary);
}
.slb-btn:disabled { opacity: 0.6; cursor: not-allowed; }
.slb-read {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--color-text-secondary);
  cursor: pointer;
}
.slb-read input { margin: 0; cursor: pointer; }
.slb-passed { color: var(--color-green, #22a06b); font-weight: 600; }
.slb-ai-mark { color: var(--color-text-tertiary); }
.slb-progress {
  margin-left: auto;
  font-size: var(--font-size-xs);
  color: var(--color-text-tertiary);
}

.section-learn-tag {
  flex-shrink: 0;
  margin-left: 4px;
  padding: 0 5px;
  border-radius: var(--radius-md);
  font-size: 11px;
  line-height: 15px;
}
.lp-passed { background: var(--color-green-light, rgba(34, 160, 107, 0.15)); color: var(--color-green, #22a06b); }
.lp-understood { background: var(--color-accent-light); color: var(--color-text-secondary); }
.lp-confused { background: var(--color-red-light, rgba(224, 86, 86, 0.15)); color: var(--color-red, #e05656); }
.lp-read { background: var(--color-bg-hover, rgba(127, 127, 127, 0.12)); color: var(--color-text-tertiary); }
/* AI 讲完自动记的「已懂 / 不懂」：同色系加一圈细描边，与“学生自己标的”区分开
   （用 inset box-shadow 而不是 border，避免影响布局尺寸） */
.lp-ai { box-shadow: inset 0 0 0 1px currentColor; }

/* 顶部栏「去学习」：用主色，与工具类按钮（编辑/关闭）区分开 */
.learn-btn {
  border-color: var(--color-accent);
  background: var(--color-accent-light);
  color: var(--color-text-primary);
}
</style>
