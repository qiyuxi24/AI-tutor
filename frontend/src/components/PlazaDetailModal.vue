<script setup>
/**
 * PlazaDetailModal.vue — 广场知识库脱敏只读预览弹窗
 *
 * 严格对齐 GET /api/v1/plaza/{library_id} DTO：
 *   - library: LibrarySummary（含 node_count / doc_count / question_count / fork_count / already_forked_library_id）
 *   - graph: { nodes: [{ id, name, subject, summary }], edges: [{ from_node, to_node, relation, label }] }
 *   - kb_tree: 递归目录树 [{ id, name, type, children? }]
 *   - sample_quizzes: [{ id, type, question, options, knowledge_point, difficulty }]
 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { getPlazaDetail, makeIdempotencyKey } from '../api/libraries.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import { formatError } from '../utils/errorCodes.js'
import { notifyError, notifySuccess } from '../utils/feedback.js'
import { resolveLibrarySubjects } from '../utils/librarySubjects.js'
import { clearPlazaCache } from '../utils/plazaCache.js'
import { useModalDialog } from '../utils/useModalDialog.js'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  libraryId: { type: String, default: '' },
})

const emit = defineEmits(['close', 'forked', 'open-library'])

const libraryStore = useLibraryStore()
const dialogRef = ref(null)
const titleId = `plaza-detail-title-${Math.random().toString(36).slice(2, 8)}`

const { handleDialogClose } = useModalDialog(
  dialogRef,
  () => props.visible,
  () => emit('close'),
)

const COLD_LOADING_DELAY_MS = 150

const showLoading = ref(false)
const loadError = ref('')
const loadedLibraryId = ref('')
const detail = ref(null)
const activeTab = ref('graph')
const forking = ref(false)

const hasDetail = computed(
  () => Boolean(props.libraryId) && loadedLibraryId.value === props.libraryId && detail.value !== null,
)
const activeDetail = computed(() => (hasDetail.value ? detail.value : null))
const lib = computed(() => activeDetail.value?.library || null)
const libSubjects = computed(() => resolveLibrarySubjects(lib.value))
const nodes = computed(() => activeDetail.value?.graph?.nodes || [])
const edges = computed(() => activeDetail.value?.graph?.edges || [])
const sampleQuizzes = computed(() => activeDetail.value?.sample_quizzes || [])
const alreadyForkedId = computed(
  () => activeDetail.value?.already_forked_library_id || lib.value?.already_forked_library_id || null,
)

const nodeNameMap = computed(() => {
  const m = new Map()
  for (const n of nodes.value) m.set(n.id, n.name || n.id)
  return m
})

const flatKbTree = computed(() => {
  const out = []
  function walk(list, depth = 0) {
    for (const item of list || []) {
      out.push({ ...item, depth })
      if (item.children?.length) walk(item.children, depth + 1)
    }
  }
  walk(activeDetail.value?.kb_tree || [], 0)
  return out
})

const kbFileCount = computed(
  () => flatKbTree.value.filter((item) => item.type !== 'folder').length,
)

function hasLeadingOptionKey(content, key) {
  if (!content || !key) return false
  return (
    content.startsWith(`${key}.`) ||
    content.startsWith(`${key}、`) ||
    content.startsWith(`${key} `) ||
    content.startsWith(`${key})`) ||
    content.startsWith(`${key}）`)
  )
}

/**
 * 兼容后端样例题选项的全部形态（与 Android LibraryDtos.kt 对齐）：
 *   - 规范单选/多选（schema.py）：{ value: "A", label: "选项正文" } -> "A. 选项正文"
 *   - 规范判断：{ label: "正确", value: "正确" } -> "正确"
 *   - 兼容历史倒置形态：{ label: "A", value: "选项正文" } / { label: "C", value: "e" } -> "A. 选项正文" / "C. e"
 *   - 兼容 text 键或纯字符串：{ label: "A", text: "AVL 树" } -> "A. AVL 树"
 */
function formatQuizOption(opt) {
  if (typeof opt === 'string') return opt
  if (!opt || typeof opt !== 'object') return ''
  const label = String(opt.label ?? '').trim()
  const text = String(opt.text ?? '').trim()
  const value = String(opt.value ?? '').trim()
  if (text) {
    const prefix = label || value
    return prefix && prefix !== text && !hasLeadingOptionKey(text, prefix)
      ? `${prefix}. ${text}`
      : text
  }
  if (label && value) {
    if (label === value) return label
    if (hasLeadingOptionKey(label, value)) return label
    if (hasLeadingOptionKey(value, label)) return value
    const valueIsKey =
      (/^[A-Z]$/.test(value) && !/^[A-Z]$/.test(label)) ||
      (value.length <= 3 && label.length > value.length && !/^[A-Z]$/.test(label))
    return valueIsKey ? `${value}. ${label}` : `${label}. ${value}`
  }
  return value || label
}

const QUIZ_TYPE_LABELS = {
  single: '单选',
  multiple: '多选',
  judge: '判断',
  fill: '填空',
  short_answer: '简答',
}

const RELATION_LABELS = {
  prerequisite: '先修',
  related: '相关',
  confusion: '易混淆',
  extension: '扩展',
}

let detailSeq = 0
let loadingTimer = null

function clearLoadingTimer() {
  if (loadingTimer != null) {
    clearTimeout(loadingTimer)
    loadingTimer = null
  }
}

async function fetchDetail() {
  const targetId = props.libraryId
  if (!targetId) return
  const seq = ++detailSeq
  const isCold = loadedLibraryId.value !== targetId || detail.value === null
  clearLoadingTimer()
  if (isCold) {
    detail.value = null
    loadedLibraryId.value = ''
    showLoading.value = false
    loadingTimer = setTimeout(() => {
      if (seq === detailSeq && loadedLibraryId.value !== targetId) {
        showLoading.value = true
      }
    }, COLD_LOADING_DELAY_MS)
  } else {
    showLoading.value = false
  }
  loadError.value = ''
  try {
    const { data } = await getPlazaDetail(targetId)
    if (seq !== detailSeq) return
    detail.value = data || null
    loadedLibraryId.value = targetId
  } catch (e) {
    if (seq !== detailSeq) return
    const msg = formatError(e, { action: '加载知识库预览' })
    if (loadedLibraryId.value !== targetId) {
      detail.value = null
      loadError.value = msg
    } else {
      notifyError(msg)
    }
  } finally {
    if (seq === detailSeq) {
      clearLoadingTimer()
      showLoading.value = false
    }
  }
}

watch(
  [() => props.visible, () => props.libraryId],
  ([vis, id]) => {
    if (!vis) {
      detailSeq += 1
      clearLoadingTimer()
      showLoading.value = false
      return
    }
    if (id) {
      if (loadedLibraryId.value && loadedLibraryId.value !== id) {
        detail.value = null
        loadedLibraryId.value = ''
        loadError.value = ''
      }
      activeTab.value = 'graph'
      fetchDetail()
    }
  },
  { immediate: true },
)

onUnmounted(() => {
  detailSeq += 1
  clearLoadingTimer()
})

async function handleFork() {
  if (!props.libraryId || forking.value) return
  forking.value = true
  const idemKey = makeIdempotencyKey('fork')
  try {
    const res = await libraryStore.forkAndSwitch(props.libraryId, {}, idemKey)
    clearPlazaCache()
    const newLib = res?.library
    const libName = newLib?.name || lib.value?.name || '知识库'
    loadedLibraryId.value = ''
    notifySuccess(`已 Fork「${libName}」到我的库`)
    emit('forked', newLib)
    if (newLib?.id) emit('open-library', newLib.id)
    emit('close')
  } catch (e) {
    notifyError(formatError(e, { action: 'Fork 知识库' }))
  } finally {
    forking.value = false
  }
}

async function handleOpenExistingFork() {
  if (!alreadyForkedId.value) return
  await libraryStore.switchLibrary(alreadyForkedId.value)
  emit('open-library', alreadyForkedId.value)
  emit('close')
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="pd-dialog"
    closedby="any"
    :aria-labelledby="titleId"
    @close="handleDialogClose"
  >
    <div class="modal-header pd-header">
      <div class="pd-head-main">
        <div class="pd-title-row">
          <h1 :id="titleId" class="modal-title">{{ lib?.name || '知识库预览' }}</h1>
        </div>
        <div v-if="libSubjects.length" class="pd-subjects">
          <span v-for="subj in libSubjects" :key="subj" class="tag tag-primary tag-sm">
            {{ subj }}
          </span>
        </div>
        <div v-if="lib" class="pd-meta">
          <span>作者 @{{ lib.owner_username || '未知' }}</span>
          <span>·</span>
          <span>{{ lib.node_count ?? nodes.length }} 知识点</span>
          <span>·</span>
          <span>{{ lib.doc_count ?? 0 }} 资料</span>
          <span>·</span>
          <span>{{ lib.question_count ?? sampleQuizzes.length }} 题</span>
          <span>·</span>
          <span>{{ lib.fork_count ?? 0 }} Fork</span>
          <template v-if="lib.forked_from_name">
            <span>·</span>
            <span class="pd-lineage">
              <AppIcon name="gitBranch" :size="12" />
              Fork 自 {{ lib.forked_from_name }}
              <template v-if="lib.forked_from_owner">（@{{ lib.forked_from_owner }}）</template>
            </span>
          </template>
        </div>
      </div>
      <button type="button" class="modal-close" aria-label="关闭预览" @click="emit('close')">
        <AppIcon name="x" :size="16" />
      </button>
    </div>

    <div class="modal-body pd-body">
      <p v-if="lib?.description" class="pd-desc">{{ lib.description }}</p>

      <div v-if="!hasDetail && showLoading" class="pd-state" role="status" aria-busy="true">
        正在加载只读预览…
      </div>

      <div v-else-if="!hasDetail && loadError" class="pd-state pd-state--error" role="alert">
        <p>{{ loadError }}</p>
        <button type="button" class="btn btn-secondary btn-sm" @click="fetchDetail">重试</button>
      </div>

      <div v-else-if="!hasDetail" class="pd-state pd-state--pending" aria-hidden="true"></div>

      <template v-else-if="detail">
        <!-- Tab 切换栏 -->
        <div class="pd-tabs" role="tablist" aria-label="知识库预览内容">
          <button
            type="button"
            role="tab"
            class="pd-tab"
            :class="{ active: activeTab === 'graph' }"
            :aria-selected="activeTab === 'graph'"
            @click="activeTab = 'graph'"
          >
            <AppIcon name="graph" :size="14" />
            <span>知识图谱 ({{ nodes.length }})</span>
          </button>
          <button
            type="button"
            role="tab"
            class="pd-tab"
            :class="{ active: activeTab === 'kb' }"
            :aria-selected="activeTab === 'kb'"
            @click="activeTab = 'kb'"
          >
            <AppIcon name="folder" :size="14" />
            <span>参考资料 ({{ kbFileCount }})</span>
          </button>
          <button
            type="button"
            role="tab"
            class="pd-tab"
            :class="{ active: activeTab === 'quiz' }"
            :aria-selected="activeTab === 'quiz'"
            @click="activeTab = 'quiz'"
          >
            <AppIcon name="quiz" :size="14" />
            <span>样例题目 ({{ sampleQuizzes.length }})</span>
          </button>
        </div>

        <!-- Tab 1：图谱节点与关系边 -->
        <div v-if="activeTab === 'graph'" role="tabpanel" class="pd-panel">
          <div v-if="!nodes.length" class="empty-state">该知识库暂无图谱知识点</div>
          <template v-else>
            <ul class="pd-node-list">
              <li v-for="n in nodes" :key="n.id" class="pd-node-card">
                <div class="pd-node-top">
                  <span class="pd-node-name">{{ n.name }}</span>
                  <span v-if="n.subject" class="tag tag-sm">{{ n.subject }}</span>
                </div>
                <p v-if="n.summary" class="pd-node-summary">{{ n.summary }}</p>
              </li>
            </ul>
            <div v-if="edges.length" class="pd-edges">
              <h2 class="pd-subhead">关系边（{{ edges.length }}）</h2>
              <ul class="pd-edge-list">
                <li v-for="(e, idx) in edges" :key="idx" class="pd-edge-item">
                  <span>{{ nodeNameMap.get(e.from_node) || e.from_node }}</span>
                  <span class="pd-edge-rel">{{ e.label || RELATION_LABELS[e.relation] || e.relation || '关联' }}</span>
                  <span>{{ nodeNameMap.get(e.to_node) || e.to_node }}</span>
                </li>
              </ul>
            </div>
          </template>
        </div>

        <!-- Tab 2：资料目录树 -->
        <div v-else-if="activeTab === 'kb'" role="tabpanel" class="pd-panel">
          <div v-if="!flatKbTree.length" class="empty-state">该知识库暂无上传资料</div>
          <ul v-else class="pd-tree-list">
            <li
              v-for="item in flatKbTree"
              :key="item.id"
              class="pd-tree-row"
              :style="{ paddingLeft: item.depth * 18 + 8 + 'px' }"
            >
              <AppIcon :name="item.type === 'folder' ? 'folder' : 'fileText'" :size="14" />
              <span>{{ item.name }}</span>
            </li>
          </ul>
        </div>

        <!-- Tab 3：脱敏样例题目（仅题干与选项，无答案） -->
        <div v-else role="tabpanel" class="pd-panel">
          <div v-if="!sampleQuizzes.length" class="empty-state">该知识库暂无样例题目</div>
          <ul v-else class="pd-quiz-list">
            <li v-for="q in sampleQuizzes" :key="q.id" class="pd-quiz-card">
              <div class="pd-quiz-head">
                <span class="tag tag-primary tag-sm">{{ QUIZ_TYPE_LABELS[q.type] || q.type }}</span>
                <span v-if="q.difficulty" class="tag tag-plain tag-sm">{{ q.difficulty }}</span>
                <span v-if="q.knowledge_point" class="pd-quiz-kp">
                  {{ nodeNameMap.get(q.knowledge_point) || q.knowledge_point }}
                </span>
              </div>
              <p class="pd-quiz-question">{{ q.question }}</p>
              <ul v-if="q.options?.length" class="pd-quiz-opts">
                <li v-for="(opt, i) in q.options" :key="i">
                  {{ formatQuizOption(opt) }}
                </li>
              </ul>
            </li>
          </ul>
        </div>
      </template>
    </div>

    <div class="modal-footer pd-footer">
      <button type="button" class="btn btn-secondary btn-sm" @click="emit('close')">关闭</button>
      <template v-if="alreadyForkedId">
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          :disabled="forking"
          @click="handleFork"
        >
          <AppIcon name="gitFork" :size="14" />
          <span>{{ forking ? 'Fork 中…' : '再 Fork 一份' }}</span>
        </button>
        <button type="button" class="btn btn-primary btn-sm" @click="handleOpenExistingFork">
          <AppIcon name="bookOpen" :size="14" />
          <span>已 Fork · 去打开</span>
        </button>
      </template>
      <button
        v-else
        type="button"
        class="btn btn-primary btn-sm"
        :disabled="forking || !hasDetail || !!loadError"
        @click="handleFork"
      >
        <AppIcon name="gitFork" :size="14" />
        <span>{{ forking ? 'Fork 中…' : '一键 Fork 到我的库' }}</span>
      </button>
    </div>
  </dialog>
</template>

<style scoped>
.pd-dialog {
  margin: auto;
  padding: 0;
  width: min(760px, 94vw);
  max-height: 86vh;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  box-shadow: var(--shadow-popup);
  overflow: hidden;
}

.pd-dialog[open] {
  display: flex;
  flex-direction: column;
}

.pd-dialog:modal {
  overscroll-behavior: contain;
}

.pd-dialog::backdrop {
  background: var(--color-bg-overlay);
  overflow: hidden;
  overscroll-behavior: contain;
}

.pd-header {
  align-items: flex-start;
}

.pd-head-main {
  flex: 1 1 auto;
  min-width: 0;
}

.pd-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.pd-subjects {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}

.pd-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
  font-size: var(--font-size-xs);
  color: var(--color-text-secondary);
}

.pd-lineage {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--color-primary);
}

.pd-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding-top: 16px;
  min-height: 280px;
}

.pd-state--pending {
  min-height: 120px;
}

.pd-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-text-secondary);
}

.pd-state {
  padding: 32px 16px;
  text-align: center;
  color: var(--color-text-placeholder);
  font-size: 13px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.pd-state--error {
  color: var(--color-danger);
}

.pd-tabs {
  display: flex;
  gap: 4px;
  border-bottom: 1px solid var(--color-border-default);
  padding-bottom: 6px;
}

.pd-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.12s, color 0.12s;
}

.pd-tab:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-primary);
}

.pd-tab.active {
  background: var(--color-primary-soft);
  color: var(--color-primary);
}

.pd-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.pd-node-list,
.pd-edge-list,
.pd-tree-list,
.pd-quiz-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.pd-node-card,
.pd-quiz-card {
  padding: 10px 12px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
}

.pd-node-top,
.pd-quiz-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.pd-node-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.pd-node-summary {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-text-secondary);
}

.pd-subhead {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
  margin: 0 0 8px;
}

.pd-edge-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  background: var(--color-bg-hover);
  font-size: 12px;
  color: var(--color-text-primary);
}

.pd-edge-rel {
  padding: 1px 6px;
  border-radius: var(--radius-xs);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-size: 11px;
  font-weight: 500;
}

.pd-tree-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--color-text-primary);
}

.pd-tree-row:hover {
  background: var(--color-bg-hover);
}

.pd-quiz-kp {
  font-size: 11px;
  color: var(--color-text-placeholder);
}

.pd-quiz-question {
  margin: 6px 0 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-text-primary);
}

.pd-quiz-opts {
  margin: 6px 0 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--color-text-secondary);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
</style>
