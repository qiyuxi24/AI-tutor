<script setup>
/**
 * PlazaView.vue — 知识库广场一级页面
 *
 * 复用全站 .page-scroll / .page-inner--wide / .page-head 骨架与 1px 描边卡片语言。
 * 支持：关键词搜索、学科筛选 Chip、热度/最新排序、分页、只读预览弹窗与一键 Fork 切库。
 */
import { onMounted, ref } from 'vue'
import {
  listPlazaLibraries,
  listPlazaSubjects,
  makeIdempotencyKey,
} from '../api/libraries.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import { formatError } from '../utils/errorCodes.js'
import { notifyError, notifySuccess } from '../utils/feedback.js'
import PlazaDetailModal from '../components/PlazaDetailModal.vue'
import AppIcon from '../components/AppIcon.vue'

const emit = defineEmits(['open-library', 'join-invite'])

const libraryStore = useLibraryStore()

const items = ref([])
const subjects = ref([])
const loading = ref(false)
const loadError = ref('')
const queryText = ref('')
const activeSubject = ref('')
const sortBy = ref('popular') // 'popular' | 'recent'
const page = ref(1)
const pageSize = 12
const pagination = ref({ page: 1, page_size: pageSize, total_items: 0, total_pages: 1 })

const previewId = ref('')
const previewVisible = ref(false)
const forkingId = ref('')

async function loadSubjects() {
  try {
    const { data } = await listPlazaSubjects()
    subjects.value = Array.isArray(data?.subjects) ? data.subjects : []
  } catch {
    subjects.value = []
  }
}

let plazaSeq = 0

async function loadPlaza(targetPage = page.value) {
  const seq = ++plazaSeq
  loading.value = true
  loadError.value = ''
  page.value = targetPage
  try {
    const { data } = await listPlazaLibraries({
      q: queryText.value.trim(),
      subject: activeSubject.value,
      sort: sortBy.value,
      page: targetPage,
      page_size: pageSize,
    })
    if (seq !== plazaSeq) return
    items.value = Array.isArray(data?.items) ? data.items : []
    pagination.value = data?.pagination || {
      page: targetPage,
      page_size: pageSize,
      total_items: items.value.length,
      total_pages: 1,
    }
  } catch (e) {
    if (seq !== plazaSeq) return
    items.value = []
    loadError.value = formatError(e, { action: '加载广场列表' })
  } finally {
    if (seq === plazaSeq) loading.value = false
  }
}

function handleSearch() {
  loadPlaza(1)
}

function selectSubject(subj) {
  if (activeSubject.value === subj) return
  activeSubject.value = subj
  loadPlaza(1)
}

function selectSort(nextSort) {
  if (sortBy.value === nextSort) return
  sortBy.value = nextSort
  loadPlaza(1)
}

function openPreview(lib) {
  previewId.value = lib.id
  previewVisible.value = true
}

async function handleOpenExisting(targetLibId) {
  if (!targetLibId) return
  await libraryStore.switchLibrary(targetLibId)
  emit('open-library', targetLibId)
}

async function handleCardFork(lib) {
  if (!lib?.id || forkingId.value) return
  forkingId.value = lib.id
  const idemKey = makeIdempotencyKey('fork')
  try {
    const res = await libraryStore.forkAndSwitch(lib.id, {}, idemKey)
    const newLib = res?.library
    notifySuccess(`已 Fork「${newLib?.name || lib.name}」并切换进入`)
    if (newLib?.id) emit('open-library', newLib.id)
  } catch (e) {
    notifyError(formatError(e, { action: 'Fork 知识库' }))
  } finally {
    forkingId.value = ''
  }
}

onMounted(() => {
  loadSubjects()
  loadPlaza(1)
})
</script>

<template>
  <div class="page-scroll">
    <div class="page-inner page-inner--wide">
      <header class="page-head">
        <div>
          <h1 class="page-title">知识库广场</h1>
          <p class="page-sub">探索公开课程知识库，先预览图谱与样题，一键 Fork 为自己的学习空间</p>
        </div>
        <div class="plaza-head-actions">
          <button type="button" class="btn btn-secondary btn-sm" @click="emit('join-invite')">
            <AppIcon name="link" :size="14" />
            <span>输入邀请码加入</span>
          </button>
          <button
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="loading"
            @click="loadPlaza(page)"
          >
            <AppIcon name="refresh" :size="14" />
            <span>刷新</span>
          </button>
        </div>
      </header>

      <!-- 搜索与排序栏 -->
      <section class="plaza-toolbar" aria-label="筛选与排序">
        <form class="plaza-search-form" @submit.prevent="handleSearch">
          <div class="plaza-search-box">
            <AppIcon class="plaza-search-icon" name="search" :size="15" />
            <input
              v-model="queryText"
              type="search"
              class="plaza-search-input"
              aria-label="搜索公开知识库"
              placeholder="搜索知识库名称、学科、简介或作者…"
            />
          </div>
          <button type="submit" class="btn btn-primary btn-sm">搜索</button>
        </form>

        <div class="plaza-sort" role="group" aria-label="排序方式">
          <button
            type="button"
            class="plaza-sort-btn"
            :class="{ active: sortBy === 'popular' }"
            @click="selectSort('popular')"
          >
            热度最高
          </button>
          <button
            type="button"
            class="plaza-sort-btn"
            :class="{ active: sortBy === 'recent' }"
            @click="selectSort('recent')"
          >
            最新发布
          </button>
        </div>
      </section>

      <!-- 学科筛选 Chip 行 -->
      <div v-if="subjects.length" class="plaza-chips" role="group" aria-label="按学科筛选">
        <button
          type="button"
          class="plaza-chip"
          :class="{ active: activeSubject === '' }"
          @click="selectSubject('')"
        >
          全部学科
        </button>
        <button
          v-for="s in subjects"
          :key="s.subject"
          type="button"
          class="plaza-chip"
          :class="{ active: activeSubject === s.subject }"
          @click="selectSubject(s.subject)"
        >
          <span>{{ s.subject }}</span>
          <span class="plaza-chip-count">{{ s.count }}</span>
        </button>
      </div>

      <!-- 加载骨架屏 -->
      <div v-if="loading" class="plaza-grid" role="status" aria-busy="true" aria-label="加载广场知识库">
        <div v-for="i in 6" :key="i" class="card plaza-skeleton">
          <div class="sk-line sk-title"></div>
          <div class="sk-line sk-desc"></div>
          <div class="sk-line sk-meta"></div>
        </div>
      </div>

      <!-- 错误重试态（与空态严格区分） -->
      <div v-else-if="loadError" class="empty-state plaza-error" role="alert">
        <div class="empty-state-icon"><AppIcon name="alertCircle" :size="32" /></div>
        <div class="empty-state-title">广场加载失败</div>
        <p class="empty-state-desc">{{ loadError }}</p>
        <div class="empty-state-action">
          <button type="button" class="btn btn-primary btn-sm" @click="loadPlaza(page)">重试</button>
        </div>
      </div>

      <!-- 空态 -->
      <div v-else-if="!items.length" class="empty-state" role="status">
        <div class="empty-state-icon"><AppIcon name="compass" :size="32" /></div>
        <div class="empty-state-title">暂无匹配公开知识库</div>
        <p class="empty-state-desc">尝试更换搜索关键词或学科筛选条件，也可以把自己的知识库发布到广场。</p>
      </div>

      <!-- 知识库卡片网格 -->
      <template v-else>
        <div class="plaza-grid">
          <article v-for="lib in items" :key="lib.id" class="card plaza-card">
            <div class="pc-head">
              <h2 class="pc-name" :title="lib.name">{{ lib.name }}</h2>
              <span v-if="lib.subject" class="tag tag-primary tag-sm">{{ lib.subject }}</span>
            </div>

            <div class="pc-author">
              <AppIcon name="user" :size="12" />
              <span>@{{ lib.owner_username || '未知作者' }}</span>
              <span v-if="lib.forked_from_name" class="pc-lineage" :title="`Fork 自 ${lib.forked_from_name}`">
                <AppIcon name="gitBranch" :size="11" />
                Fork 自 {{ lib.forked_from_name }}
              </span>
            </div>

            <p class="pc-desc">{{ lib.description || '作者暂未填写简介' }}</p>

            <div class="pc-stats">
              <span>{{ lib.node_count ?? 0 }} 知识点</span>
              <span>·</span>
              <span>{{ lib.doc_count ?? 0 }} 资料</span>
              <span>·</span>
              <span>{{ lib.question_count ?? 0 }} 题</span>
              <span>·</span>
              <span class="pc-forks">
                <AppIcon name="gitFork" :size="12" />
                {{ lib.fork_count ?? 0 }} Fork
              </span>
            </div>

            <div class="pc-actions">
              <button type="button" class="btn btn-secondary btn-sm" @click="openPreview(lib)">
                预览
              </button>

              <template v-if="lib.my_role === 'owner'">
                <button
                  type="button"
                  class="btn btn-primary-soft btn-sm"
                  @click="handleOpenExisting(lib.id)"
                >
                  我的库 · 去打开
                </button>
              </template>
              <template v-else-if="lib.already_forked_library_id">
                <button
                  type="button"
                  class="btn btn-primary btn-sm"
                  @click="handleOpenExisting(lib.already_forked_library_id)"
                >
                  已 Fork · 去打开
                </button>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm"
                  :disabled="forkingId === lib.id"
                  @click="handleCardFork(lib)"
                >
                  {{ forkingId === lib.id ? 'Fork 中…' : '再 Fork' }}
                </button>
              </template>
              <button
                v-else
                type="button"
                class="btn btn-primary btn-sm"
                :disabled="forkingId === lib.id"
                @click="handleCardFork(lib)"
              >
                <AppIcon name="gitFork" :size="13" />
                <span>{{ forkingId === lib.id ? 'Fork 中…' : '一键 Fork' }}</span>
              </button>
            </div>
          </article>
        </div>

        <!-- 分页 -->
        <nav v-if="pagination.total_pages > 1" class="plaza-pager" aria-label="分页导航">
          <button
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="page <= 1"
            @click="loadPlaza(page - 1)"
          >
            上一页
          </button>
          <span class="plaza-pager-info">
            第 {{ pagination.page }} / {{ pagination.total_pages }} 页（共 {{ pagination.total_items }} 个库）
          </span>
          <button
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="page >= pagination.total_pages"
            @click="loadPlaza(page + 1)"
          >
            下一页
          </button>
        </nav>
      </template>
    </div>

    <PlazaDetailModal
      :visible="previewVisible"
      :library-id="previewId"
      @close="previewVisible = false"
      @open-library="(id) => emit('open-library', id)"
    />
  </div>
</template>

<style scoped>
.plaza-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.plaza-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.plaza-search-form {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1 1 320px;
  max-width: 520px;
}

.plaza-search-box {
  position: relative;
  flex: 1 1 auto;
  display: flex;
  align-items: center;
}

.plaza-search-icon {
  position: absolute;
  left: 10px;
  color: var(--color-text-placeholder);
  pointer-events: none;
}

.plaza-search-input {
  width: 100%;
  height: 34px;
  padding: 0 12px 0 32px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  font-size: 13px;
  outline: none;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.plaza-search-input:focus {
  border-color: var(--color-border-focus);
  box-shadow: 0 0 0 2px var(--color-primary-ring);
}

.plaza-sort {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-card);
}

.plaza-sort-btn {
  padding: 5px 12px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.plaza-sort-btn.active {
  background: var(--color-primary-soft);
  color: var(--color-primary);
}

.plaza-chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 18px;
}

.plaza-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-full);
  background: var(--color-bg-card);
  color: var(--color-text-secondary);
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s, color 0.15s;
}

.plaza-chip:hover {
  border-color: var(--color-primary-light);
  color: var(--color-text-primary);
}

.plaza-chip.active {
  border-color: var(--color-primary);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-weight: 600;
}

.plaza-chip-count {
  font-size: 11px;
  opacity: 0.75;
}

.plaza-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 16px;
}

.plaza-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px;
  transition: border-color 0.15s;
}

.plaza-card:hover {
  border-color: var(--color-primary-light);
}

.pc-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.pc-name {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--color-text-primary);
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pc-author {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--color-text-placeholder);
}

.pc-lineage {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  color: var(--color-primary);
}

.pc-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--color-text-secondary);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 40px;
}

.pc-stats {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--color-text-secondary);
  padding-top: 8px;
  border-top: 1px solid var(--color-border-soft);
}

.pc-forks {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-weight: 500;
}

.pc-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: auto;
  padding-top: 4px;
}

.plaza-skeleton {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sk-line {
  height: 14px;
  border-radius: var(--radius-sm);
  background: var(--color-bg-hover);
  animation: sk-pulse 1.2s ease-in-out infinite;
}

.sk-title { width: 65%; height: 18px; }
.sk-desc { width: 95%; height: 36px; }
.sk-meta { width: 55%; }

@keyframes sk-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.45; }
}

.plaza-error .empty-state-icon {
  color: var(--color-danger);
}

.plaza-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  margin-top: 24px;
}

.plaza-pager-info {
  font-size: 12px;
  color: var(--color-text-secondary);
}
</style>
