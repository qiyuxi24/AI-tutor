<script setup>
/**
 * LibraryManageModal.vue — 新建 / 编辑知识库、发布到广场/撤回、删库弹窗
 *
 * 采用原生 <dialog closedby="any"> + showModal()（Modern Web Guidance），
 * 仅允许库所有者修改/发布/删除；仅剩 1 个自有库时禁用删除并提示「至少保留一个知识库」。
 */
import { computed, reactive, ref, watch } from 'vue'
import {
  createLibrary,
  deleteLibrary,
  publishLibrary,
  unpublishLibrary,
  updateLibrary,
} from '../api/libraries.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import { formatError } from '../utils/errorCodes.js'
import { confirmAction, notifyError, notifySuccess } from '../utils/feedback.js'
import {
  MAX_LIBRARY_SUBJECTS,
  normalizeSubjectsInput,
  resolveLibrarySubjects,
} from '../utils/librarySubjects.js'
import { clearPlazaCache } from '../utils/plazaCache.js'
import { useModalDialog } from '../utils/useModalDialog.js'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  /** 'create' | 'edit' */
  mode: { type: String, default: 'create' },
  library: { type: Object, default: null },
})

const emit = defineEmits(['close', 'created', 'updated', 'deleted'])

const libraryStore = useLibraryStore()
const dialogRef = ref(null)
const titleId = `lib-manage-title-${Math.random().toString(36).slice(2, 8)}`

const { handleDialogClose } = useModalDialog(
  dialogRef,
  () => props.visible,
  () => emit('close'),
)

const form = reactive({
  name: '',
  subjects: [],
  description: '',
})
const subjectDraft = ref('')
const saving = ref(false)
const publishing = ref(false)
const deleting = ref(false)
const formError = ref('')

const liveLibrary = computed(() =>
  props.library?.id
    ? libraryStore.libraries.find((l) => l.id === props.library.id) || props.library
    : null,
)
const isEdit = computed(() => props.mode === 'edit' && !!liveLibrary.value)
const isPublic = computed(() => liveLibrary.value?.visibility === 'public')
const isLastOwned = computed(() => libraryStore.ownedLibraries.length <= 1)
const isSubjectLimitReached = computed(() => form.subjects.length >= MAX_LIBRARY_SUBJECTS)
const suggestedNodeSubjects = computed(() =>
  isEdit.value
    ? normalizeSubjectsInput(liveLibrary.value?.node_subjects || [], { maxCount: Infinity })
    : [],
)
const hasUnselectedNodeSubjects = computed(() =>
  suggestedNodeSubjects.value.some((s) => !form.subjects.includes(s)),
)

function addSubjects(rawList) {
  form.subjects = normalizeSubjectsInput([...form.subjects, ...rawList])
}

function addSingleSubject(subj) {
  if (!subj || isSubjectLimitReached.value) return
  addSubjects([subj])
}

function removeSubject(subj) {
  form.subjects = form.subjects.filter((s) => s !== subj)
}

function commitSubjectDraft() {
  const raw = subjectDraft.value
  if (!raw.trim()) {
    subjectDraft.value = ''
    return
  }
  const tokens = normalizeSubjectsInput(raw, { maxCount: MAX_LIBRARY_SUBJECTS })
  if (tokens.length) addSubjects(tokens)
  subjectDraft.value = ''
}

function handleSubjectKeydown(e) {
  if (e.isComposing) return
  if (e.key === 'Enter' || e.key === ',' || e.key === '，') {
    e.preventDefault()
    commitSubjectDraft()
  }
}

function handleSubjectInput(e) {
  const val = e?.target?.value ?? subjectDraft.value
  if (!/[,，]/.test(val)) return
  const parts = val.split(/[,，]/)
  const endsWithSep = /[,，]\s*$/.test(val)
  const completed = endsWithSep ? parts : parts.slice(0, -1)
  const tail = endsWithSep ? '' : (parts[parts.length - 1] || '')
  const tokens = normalizeSubjectsInput(completed, { maxCount: MAX_LIBRARY_SUBJECTS })
  if (tokens.length) addSubjects(tokens)
  subjectDraft.value = isSubjectLimitReached.value ? '' : tail
}

function importNodeSubjects() {
  if (!suggestedNodeSubjects.value.length || isSubjectLimitReached.value) return
  addSubjects(suggestedNodeSubjects.value)
}

function buildSubjectsPayload() {
  if (subjectDraft.value.trim()) {
    commitSubjectDraft()
  }
  const normalized = normalizeSubjectsInput(form.subjects)
  form.subjects = normalized
  return {
    subjects: [...normalized],
    subject: normalized[0] || '',
  }
}

watch(
  [() => props.visible, () => props.mode, () => liveLibrary.value?.id],
  ([vis]) => {
    if (!vis) return
    formError.value = ''
    subjectDraft.value = ''
    if (isEdit.value) {
      form.name = liveLibrary.value?.name || ''
      form.subjects = resolveLibrarySubjects(liveLibrary.value)
      form.description = liveLibrary.value?.description || ''
    } else {
      form.name = ''
      form.subjects = []
      form.description = ''
    }
  },
  { immediate: true },
)

async function handleSubmit() {
  const name = form.name.trim()
  if (!name) {
    formError.value = '请输入知识库名称'
    return
  }
  saving.value = true
  formError.value = ''
  const subjectFields = buildSubjectsPayload()
  try {
    if (isEdit.value) {
      const { data } = await updateLibrary(liveLibrary.value.id, {
        name,
        ...subjectFields,
        description: form.description.trim(),
      })
      clearPlazaCache()
      await libraryStore.fetchLibraries()
      notifySuccess('知识库信息已更新')
      emit('updated', data)
      emit('close')
    } else {
      const { data } = await createLibrary({
        name,
        ...subjectFields,
        description: form.description.trim(),
      })
      await libraryStore.fetchLibraries()
      if (data?.id) {
        await libraryStore.switchLibrary(data.id, { force: true })
      }
      notifySuccess(`已创建知识库「${name}」`)
      emit('created', data)
      emit('close')
    }
  } catch (e) {
    formError.value = formatError(e, { action: isEdit.value ? '更新知识库' : '创建知识库' })
  } finally {
    saving.value = false
  }
}

async function handleToggleVisibility() {
  if (!isEdit.value || publishing.value) return
  publishing.value = true
  formError.value = ''
  const target = liveLibrary.value
  try {
    if (isPublic.value) {
      const ok = await confirmAction(
        `确定将「${target.name}」从广场撤回为私有吗？他人已 Fork 的副本不受影响。`,
      )
      if (!ok) return
      const { data } = await unpublishLibrary(target.id)
      clearPlazaCache()
      await libraryStore.fetchLibraries()
      notifySuccess('已撤回为私有知识库')
      emit('updated', data)
    } else {
      const subjectFields = buildSubjectsPayload()
      const { data } = await publishLibrary(target.id, {
        ...subjectFields,
        description: form.description.trim(),
      })
      clearPlazaCache()
      await libraryStore.fetchLibraries()
      notifySuccess('已发布到知识库广场')
      emit('updated', data)
    }
  } catch (e) {
    const msg = formatError(e, { action: isPublic.value ? '撤回发布' : '发布到广场' })
    formError.value = msg
    notifyError(msg)
  } finally {
    publishing.value = false
  }
}

async function handleDelete() {
  if (!isEdit.value || isLastOwned.value || deleting.value) return
  const targetId = liveLibrary.value.id
  const targetName = liveLibrary.value.name
  const ok = await confirmAction(
    `确定永久删除知识库「${targetName}」吗？该库下的全部知识点、资料文件与题库将被清空，且不可撤销。`,
  )
  if (!ok) return
  deleting.value = true
  formError.value = ''
  try {
    await deleteLibrary(targetId)
    clearPlazaCache()
    await libraryStore.fetchLibraries()
    notifySuccess(`已删除知识库「${targetName}」`)
    emit('deleted', targetId)
    emit('close')
  } catch (e) {
    const msg = formatError(e, { action: '删除知识库' })
    formError.value = msg
    notifyError(msg)
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="lm-dialog"
    closedby="any"
    :aria-labelledby="titleId"
    @close="handleDialogClose"
  >
    <div class="modal-header">
      <h1 :id="titleId" class="modal-title">
        {{ isEdit ? '管理知识库' : '新建知识库' }}
      </h1>
      <button type="button" class="modal-close" aria-label="关闭弹窗" @click="emit('close')">
        <AppIcon name="x" :size="16" />
      </button>
    </div>

    <form class="lm-form" @submit.prevent="handleSubmit">
      <div class="modal-body lm-body">
        <div class="field">
          <label class="field-label" for="lm-name">知识库名称</label>
          <input
            id="lm-name"
            v-model="form.name"
            type="text"
            class="input-default"
            maxlength="100"
            placeholder="例如：数据结构与算法（2026 秋）"
            autofocus
            required
          />
        </div>

        <div class="field">
          <div class="lm-field-head">
            <label class="field-label" for="lm-subject-input">学科标签（选填）</label>
            <span class="lm-subject-counter" :class="{ 'is-full': isSubjectLimitReached }">
              {{ form.subjects.length }}/{{ MAX_LIBRARY_SUBJECTS }}
            </span>
          </div>

          <div v-if="form.subjects.length" class="lm-subject-chips" role="list" aria-label="已选学科标签">
            <span
              v-for="subj in form.subjects"
              :key="subj"
              class="tag tag-primary tag-sm lm-subject-chip"
              role="listitem"
            >
              <span class="lm-subject-chip-text">{{ subj }}</span>
              <button
                type="button"
                class="lm-chip-remove"
                :aria-label="`移除学科 ${subj}`"
                @click="removeSubject(subj)"
              >
                <AppIcon name="x" :size="11" />
              </button>
            </span>
          </div>

          <div class="lm-subject-input-row">
            <input
              id="lm-subject-input"
              v-model="subjectDraft"
              type="text"
              class="input-default"
              maxlength="160"
              :disabled="isSubjectLimitReached"
              :placeholder="
                isSubjectLimitReached
                  ? '已达上限（最多 5 个学科标签）'
                  : '输入学科名，按回车或逗号添加（每个最多 24 字）'
              "
              @keydown="handleSubjectKeydown"
              @input="handleSubjectInput"
            />
            <button
              type="button"
              class="btn btn-secondary btn-sm lm-subject-add-btn"
              :disabled="isSubjectLimitReached || !subjectDraft.trim()"
              @click="commitSubjectDraft"
            >
              <AppIcon name="plus" :size="13" />
              <span>添加</span>
            </button>
          </div>

          <div v-if="suggestedNodeSubjects.length" class="lm-suggestions">
            <div class="lm-suggestions-head">
              <span class="field-hint">库内知识点学科</span>
              <button
                type="button"
                class="btn btn-ghost btn-sm lm-import-btn"
                :disabled="isSubjectLimitReached || !hasUnselectedNodeSubjects"
                @click="importNodeSubjects"
              >
                <AppIcon name="layers" :size="12" />
                <span>导入库内学科</span>
              </button>
            </div>
            <div class="lm-suggest-list">
              <button
                v-for="subj in suggestedNodeSubjects"
                :key="subj"
                type="button"
                class="lm-suggest-chip"
                :class="{ selected: form.subjects.includes(subj) }"
                :disabled="form.subjects.includes(subj) || isSubjectLimitReached"
                @click="addSingleSubject(subj)"
              >
                <AppIcon :name="form.subjects.includes(subj) ? 'check' : 'plus'" :size="11" />
                <span>{{ subj }}</span>
              </button>
            </div>
          </div>
        </div>

        <div class="field">
          <label class="field-label" for="lm-desc">简介（选填）</label>
          <textarea
            id="lm-desc"
            v-model="form.description"
            class="input-default lm-textarea"
            rows="3"
            maxlength="1000"
            placeholder="说明适用课程、包含哪些资料与知识图谱范围…"
          ></textarea>
        </div>

        <p v-if="formError" class="field-error" role="alert">{{ formError }}</p>

        <!-- 编辑模式：广场发布与危险区 -->
        <template v-if="isEdit">
          <section class="lm-section">
            <div class="lm-section-head">
              <div class="lm-section-info">
                <div class="lm-section-title">
                  <AppIcon :name="isPublic ? 'globe' : 'lock'" :size="14" />
                  <span>{{ isPublic ? '已发布到知识库广场' : '当前为私密知识库' }}</span>
                </div>
                <p class="field-hint">
                  {{
                    isPublic
                      ? '登录用户均可在广场只读预览并 Fork；撤回不影响已 Fork 的副本。'
                      : '仅你本人及受邀协作成员可访问；发布后将在广场公开展示。'
                  }}
                </p>
              </div>
              <button
                type="button"
                class="btn btn-sm"
                :class="isPublic ? 'btn-secondary' : 'btn-primary-soft'"
                :disabled="publishing"
                @click="handleToggleVisibility"
              >
                <AppIcon :name="isPublic ? 'lock' : 'globe'" :size="13" />
                <span>{{ publishing ? '处理中…' : isPublic ? '撤回私有' : '发布到广场' }}</span>
              </button>
            </div>
          </section>

          <section class="lm-section lm-section--danger">
            <div class="lm-section-head">
              <div class="lm-section-info">
                <div class="lm-section-title lm-danger-title">
                  <AppIcon name="trash" :size="14" />
                  <span>删除此知识库</span>
                </div>
                <p class="field-hint">
                  {{
                    isLastOwned
                      ? '至少保留一个知识库，无法删除最后一个自有库。'
                      : '将永久删除该库下全部知识点、资料文件与题库，不可恢复。'
                  }}
                </p>
              </div>
              <button
                type="button"
                class="btn btn-sm btn-danger"
                :disabled="isLastOwned || deleting"
                :title="isLastOwned ? '至少保留一个知识库' : '永久删除该知识库'"
                @click="handleDelete"
              >
                <span>{{ deleting ? '删除中…' : '删除知识库' }}</span>
              </button>
            </div>
          </section>
        </template>
      </div>

      <div class="modal-footer">
        <button type="button" class="btn btn-secondary btn-sm" @click="emit('close')">取消</button>
        <button type="submit" class="btn btn-primary btn-sm" :disabled="saving">
          {{ saving ? '保存中…' : isEdit ? '保存修改' : '创建知识库' }}
        </button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.lm-dialog {
  margin: auto;
  padding: 0;
  width: min(520px, 92vw);
  max-height: 86vh;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  box-shadow: var(--shadow-popup);
  overflow: hidden;
}

.lm-dialog[open] {
  display: flex;
  flex-direction: column;
}

.lm-dialog:modal {
  overscroll-behavior: contain;
}

.lm-dialog::backdrop {
  background: var(--color-bg-overlay);
  overflow: hidden;
  overscroll-behavior: contain;
}

.lm-form {
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1 1 auto;
}

.lm-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.lm-textarea {
  resize: vertical;
  min-height: 76px;
}

.lm-field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.lm-subject-counter {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--color-text-placeholder);
}

.lm-subject-counter.is-full {
  color: var(--color-primary);
  font-weight: 600;
}

.lm-subject-chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.lm-subject-chip {
  padding-right: 4px;
}

.lm-chip-remove {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  padding: 0;
  border: none;
  border-radius: var(--radius-full);
  background: transparent;
  color: inherit;
  cursor: pointer;
  opacity: 0.75;
  transition: background 0.12s, opacity 0.12s;
}

.lm-chip-remove:hover {
  background: var(--color-primary-ring);
  opacity: 1;
}

.lm-subject-input-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.lm-subject-add-btn {
  flex-shrink: 0;
  height: 36px;
}

.lm-suggestions {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border: 1px dashed var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
}

.lm-suggestions-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.lm-import-btn {
  padding: 2px 8px;
  font-size: 12px;
  color: var(--color-primary);
}

.lm-suggest-list {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.lm-suggest-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-full);
  background: var(--color-bg-card);
  color: var(--color-text-secondary);
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.12s, color 0.12s, background 0.12s;
}

.lm-suggest-chip:hover:not(:disabled) {
  border-color: var(--color-primary-light);
  color: var(--color-primary);
}

.lm-suggest-chip.selected {
  border-color: transparent;
  background: var(--color-primary-soft);
  color: var(--color-primary);
}

.lm-suggest-chip:disabled {
  opacity: 0.65;
  cursor: default;
}

.lm-section {
  padding: 12px 14px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
}

.lm-section--danger {
  border-color: var(--color-danger-soft);
  background: var(--color-danger-soft);
}

.lm-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.lm-section-info {
  flex: 1 1 auto;
  min-width: 0;
}

.lm-section-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
  margin-bottom: 2px;
}

.lm-danger-title {
  color: var(--color-danger);
}
</style>
