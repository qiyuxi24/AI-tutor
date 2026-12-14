<script setup>
/**
 * ImShareCardModal.vue — 分享知识库卡片 / 知识点卡片选择弹窗（原生 <dialog closedby="any">）
 *
 * 隐私边界（对齐后端 E-IM-011）：
 *   - 公开库（visibility === 'public'）在任意会话均可分享；
 *   - 私有库仅在其对应的 library_group 内允许选择，其他会话下禁用并给出清晰标注提示。
 */
import { computed, ref, watch } from 'vue'
import { searchLibraryNodesForCard } from '../../api/im.js'
import { listPlazaLibraries } from '../../api/libraries.js'
import { useLibraryStore } from '../../stores/libraryStore.js'
import { formatError } from '../../utils/errorCodes.js'
import { splitDisplaySubjects } from '../../utils/librarySubjects.js'
import { useModalDialog } from '../../utils/useModalDialog.js'
import AppIcon from '../AppIcon.vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  conversation: { type: Object, default: null },
})

const emit = defineEmits(['close', 'share'])

const libraryStore = useLibraryStore()
const dialogRef = ref(null)
const titleId = `im-share-title-${Math.random().toString(36).slice(2, 8)}`

const { handleDialogClose } = useModalDialog(
  dialogRef,
  () => props.visible,
  () => emit('close'),
)

const tab = ref('library_card') // 'library_card' | 'node_card'
const plazaQuery = ref('')
const plazaItems = ref([])
const searchingPlaza = ref(false)

const selectedLibId = ref('')
const nodeQuery = ref('')
const nodes = ref([])
const loadingNodes = ref(false)
const nodesError = ref('')
const selectedNodeId = ref('')
const caption = ref('')

function isLibraryShareable(lib) {
  if (!lib) return false
  if (lib.visibility === 'public') return true
  return (
    props.conversation?.type === 'library_group'
    && String(props.conversation?.library_id || '') === String(lib.id || '')
  )
}

function librarySubjectsOf(lib) {
  return splitDisplaySubjects(lib, 3)
}

const mergedLibraries = computed(() => {
  const map = new Map()
  for (const l of libraryStore.libraries || []) {
    map.set(l.id, { ...l, _source: 'mine' })
  }
  for (const p of plazaItems.value || []) {
    if (!map.has(p.id)) {
      map.set(p.id, { ...p, visibility: 'public', _source: 'plaza' })
    }
  }
  return [...map.values()]
})

const selectedLib = computed(() =>
  mergedLibraries.value.find((l) => l.id === selectedLibId.value) || null,
)

const canSubmit = computed(() => {
  if (!selectedLib.value || !isLibraryShareable(selectedLib.value)) return false
  if (tab.value === 'node_card') return Boolean(selectedNodeId.value)
  return true
})

async function loadNodesForSelectedLib() {
  if (!selectedLibId.value || tab.value !== 'node_card') return
  loadingNodes.value = true
  nodesError.value = ''
  try {
    const { data } = await searchLibraryNodesForCard(selectedLibId.value, nodeQuery.value.trim(), 50)
    nodes.value = Array.isArray(data?.nodes) ? data.nodes : []
    if (selectedNodeId.value && !nodes.value.some((n) => n.id === selectedNodeId.value)) {
      selectedNodeId.value = ''
    }
  } catch (err) {
    nodes.value = []
    nodesError.value = formatError(err, { action: '加载知识点列表' })
  } finally {
    loadingNodes.value = false
  }
}

async function handleSearchPlaza() {
  searchingPlaza.value = true
  try {
    const { data } = await listPlazaLibraries({
      q: plazaQuery.value.trim(),
      page: 1,
      page_size: 20,
    })
    plazaItems.value = Array.isArray(data?.items) ? data.items : []
  } catch {
    plazaItems.value = []
  } finally {
    searchingPlaza.value = false
  }
}

watch(
  () => props.visible,
  async (vis) => {
    if (!vis) return
    tab.value = 'library_card'
    caption.value = ''
    nodeQuery.value = ''
    nodes.value = []
    selectedNodeId.value = ''
    plazaQuery.value = ''
    if (!libraryStore.loaded) {
      await libraryStore.fetchLibraries().catch(() => {})
    }
    const firstAllowed =
      mergedLibraries.value.find(
        (l) => props.conversation?.library_id && l.id === props.conversation.library_id && isLibraryShareable(l),
      ) || mergedLibraries.value.find((l) => isLibraryShareable(l))
    selectedLibId.value = firstAllowed?.id || ''
  },
  { immediate: true },
)

watch([tab, selectedLibId], ([curTab, libId], [, prevLibId]) => {
  if (libId !== prevLibId) {
    nodeQuery.value = ''
  }
  if (props.visible && curTab === 'node_card' && libId) {
    selectedNodeId.value = ''
    loadNodesForSelectedLib()
  }
})

function handleSelectLibrary(lib) {
  if (!isLibraryShareable(lib)) return
  selectedLibId.value = lib.id
}

function handleConfirmShare() {
  if (!canSubmit.value) return
  emit('share', {
    msg_type: tab.value,
    library_id: selectedLibId.value,
    node_id: tab.value === 'node_card' ? selectedNodeId.value : undefined,
    content: caption.value.trim(),
  })
  emit('close')
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="im-sc-dialog"
    closedby="any"
    :aria-labelledby="titleId"
    @close="handleDialogClose"
  >
    <div class="modal-header">
      <h1 :id="titleId" class="modal-title">分享学习卡片</h1>
      <button type="button" class="modal-close" aria-label="关闭弹窗" @click="emit('close')">
        <AppIcon name="x" :size="16" />
      </button>
    </div>

    <div class="im-sc-tabs" role="tablist" aria-label="卡片类型">
      <button
        type="button"
        role="tab"
        class="im-sc-tab"
        :class="{ active: tab === 'library_card' }"
        :aria-selected="tab === 'library_card'"
        @click="tab = 'library_card'"
      >
        <AppIcon name="bookOpen" :size="14" />
        <span>知识库卡片</span>
      </button>
      <button
        type="button"
        role="tab"
        class="im-sc-tab"
        :class="{ active: tab === 'node_card' }"
        :aria-selected="tab === 'node_card'"
        @click="tab = 'node_card'"
      >
        <AppIcon name="graph" :size="14" />
        <span>知识点卡片</span>
      </button>
    </div>

    <div class="modal-body im-sc-body">
      <form class="im-sc-search" @submit.prevent="handleSearchPlaza">
        <input
          v-model="plazaQuery"
          type="search"
          class="input-default"
          aria-label="搜索广场公开知识库"
          placeholder="可选：搜索广场公开知识库加入候选…"
        />
        <button type="submit" class="btn btn-secondary btn-sm" :disabled="searchingPlaza">
          {{ searchingPlaza ? '搜索中…' : '搜广场' }}
        </button>
      </form>

      <!-- 知识库列表 -->
      <section class="im-sc-block">
        <div class="im-sc-label">选择知识库</div>
        <ul v-if="mergedLibraries.length" class="im-sc-list">
          <li v-for="lib in mergedLibraries" :key="lib.id">
            <button
              type="button"
              class="im-sc-row"
              :class="{
                selected: selectedLibId === lib.id,
                disabled: !isLibraryShareable(lib),
              }"
              :disabled="!isLibraryShareable(lib)"
              @click="handleSelectLibrary(lib)"
            >
              <div class="im-sc-row-main">
                <span class="im-sc-name">{{ lib.name }}</span>
                <span
                  class="tag tag-sm"
                  :class="lib.visibility === 'public' ? 'tag-success' : 'tag-warning'"
                >
                  {{ lib.visibility === 'public' ? '公开' : '私有' }}
                </span>
                <div v-if="librarySubjectsOf(lib).all.length" class="im-sc-subjects">
                  <span
                    v-for="subj in librarySubjectsOf(lib).visible"
                    :key="subj"
                    class="tag tag-primary tag-sm"
                  >
                    {{ subj }}
                  </span>
                  <span
                    v-if="librarySubjectsOf(lib).overflowCount > 0"
                    class="tag tag-plain tag-sm"
                    :title="librarySubjectsOf(lib).overflowTitle"
                  >
                    +{{ librarySubjectsOf(lib).overflowCount }}
                  </span>
                </div>
              </div>
              <span v-if="!isLibraryShareable(lib)" class="field-hint">
                私有库仅限其对应协作群内分享
              </span>
              <AppIcon v-else-if="selectedLibId === lib.id" name="check" :size="14" />
            </button>
          </li>
        </ul>
        <p v-else class="field-hint">暂无可分享的知识库。</p>
      </section>

      <!-- 知识点选择（仅 node_card） -->
      <section v-if="tab === 'node_card' && selectedLibId" class="im-sc-block">
        <div class="im-sc-label">选择知识点</div>
        <form class="im-sc-search" @submit.prevent="loadNodesForSelectedLib">
          <input
            v-model="nodeQuery"
            type="search"
            class="input-default"
            aria-label="筛选知识点"
            placeholder="输入知识点名称筛选…"
          />
          <button type="submit" class="btn btn-secondary btn-sm" :disabled="loadingNodes">
            筛选
          </button>
        </form>

        <div v-if="loadingNodes" class="field-hint" role="status">正在加载知识点…</div>
        <p v-else-if="nodesError" class="field-error" role="alert">{{ nodesError }}</p>
        <ul v-else-if="nodes.length" class="im-sc-list">
          <li v-for="n in nodes" :key="n.id">
            <button
              type="button"
              class="im-sc-row"
              :class="{ selected: selectedNodeId === n.id }"
              @click="selectedNodeId = n.id"
            >
              <div class="im-sc-row-main">
                <span class="im-sc-name">{{ n.name }}</span>
                <span v-if="n.subject" class="tag tag-primary tag-sm">{{ n.subject }}</span>
              </div>
              <AppIcon v-if="selectedNodeId === n.id" name="check" :size="14" />
            </button>
          </li>
        </ul>
        <p v-else class="field-hint">该知识库暂无匹配的知识点。</p>
      </section>

      <div class="field">
        <label class="field-label" for="im-sc-caption">附言（可选）</label>
        <input
          id="im-sc-caption"
          v-model="caption"
          type="text"
          class="input-default"
          maxlength="200"
          placeholder="附带一句推荐语或说明…"
        />
      </div>
    </div>

    <div class="modal-footer">
      <button type="button" class="btn btn-secondary btn-sm" @click="emit('close')">取消</button>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        :disabled="!canSubmit"
        @click="handleConfirmShare"
      >
        <AppIcon name="send" :size="13" />
        <span>发送卡片</span>
      </button>
    </div>
  </dialog>
</template>

<style scoped>
.im-sc-dialog {
  margin: auto;
  padding: 0;
  width: min(560px, 94vw);
  max-height: 84vh;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  box-shadow: var(--shadow-popup);
  overflow: hidden;
}

.im-sc-dialog[open] {
  display: flex;
  flex-direction: column;
}

.im-sc-dialog:modal {
  overscroll-behavior: contain;
}

.im-sc-dialog::backdrop {
  background: var(--color-bg-overlay);
  overflow: hidden;
  overscroll-behavior: contain;
}

.im-sc-tabs {
  display: flex;
  gap: 6px;
  padding: 8px 20px;
  border-bottom: 1px solid var(--color-border-default);
  background: var(--color-bg-page);
  flex-shrink: 0;
}

.im-sc-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.im-sc-tab:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-primary);
}

.im-sc-tab.active {
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-weight: 600;
}

.im-sc-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.im-sc-search {
  display: flex;
  align-items: center;
  gap: 8px;
}

.im-sc-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.im-sc-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--color-text-secondary);
}

.im-sc-list {
  list-style: none;
  max-height: 190px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.im-sc-row {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--color-border-soft);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
  color: var(--color-text-primary);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.im-sc-row:hover:not(:disabled) {
  background: var(--color-bg-hover);
}

.im-sc-row.selected {
  background: var(--color-primary-soft);
  border-color: var(--color-primary-ring);
}

.im-sc-row.disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.im-sc-row-main {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-wrap: wrap;
}

.im-sc-name {
  font-weight: 500;
}

.im-sc-subjects {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}
</style>
