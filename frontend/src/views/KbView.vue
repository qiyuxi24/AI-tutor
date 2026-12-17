<script setup>
/**
 * KbView.vue — 知识库（活动栏「知识库」入口）
 *
 * 两个子页签共用这一页（合并初衷：视频导入本质是「往知识库里加资料」，单列一个
 * 一级入口只是多一个图标，不合心智模型）：
 *   - 「资料文件」：左窄栏文件树 + 右侧大阅读/编辑区，与图谱页右侧那个窄栏 KbPanel
 *     共用同一份目录树组件，但职责不同 —— 那侧是「边看图边挑资料」（单击选中、双击
 *     弹只读预览），这里是「集中阅读与修改资料」（单击即送正文到右侧常驻工作区）。
 *   - 「视频导入」：原独立一级页 LectureImportView，原样嵌入（课程库 + 导入台）。
 *
 * 右侧工作区是**数据源无关**的 `DocWorkspace`（与节点详情共用同一个组件）：本页只
 * 提供三个适配器函数（读正文 / 存正文 / 取原件），渲染与编辑交互全在组件里。
 *
 * 「在图谱中显示」的副作用（切视图 + 高亮）属 HomeView，本组件只转发意图。
 */
import { computed, ref } from 'vue'
import { getActivePinia } from 'pinia'
import KbPanel from '../components/KbPanel.vue'
import DocWorkspace from '../components/DocWorkspace.vue'
import SidePanel from '../components/SidePanel.vue'
import LectureImportView from './LectureImportView.vue'
import AppIcon from '../components/AppIcon.vue'
import { getKbNodeRaw, getKbNodeText, saveKbNodeText } from '../api/kb.js'
import { useLibraryStore } from '../stores/libraryStore.js'

const props = defineProps({
  /** 当前子页签：'files' 资料文件 / 'import' 视频导入（v-model:tab） */
  tab: { type: String, default: 'files' },
})

const emit = defineEmits(['show-in-graph', 'open-lecture', 'update:tab'])
const libraryStore = getActivePinia() ? useLibraryStore() : null
const canWrite = computed(() => (libraryStore ? libraryStore.canWrite : true))

/** 左栏宽度：与图谱页共用同一个 storage key 会让两处互相改宽度，故用独立的 kb-page */
const treeWidth = ref(280)
const treeCollapsed = ref(false)

const openedDoc = ref(null)
const workspaceRef = ref(null)

/**
 * 读正文。`doc.full` 由工作区在「进入编辑」时置上 —— 编辑必须拿全文，
 * 预览仍用后端默认的 20K 截断（大文件进编辑不卡）。
 */
async function loadText(doc) {
  const { data } = await getKbNodeText(doc.id, !!doc.full)
  return {
    text: data?.markdown || '',
    totalChars: data?.total_chars ?? 0,
    truncated: !!data?.truncated,
    editable: canWrite.value && !!data?.editable,
  }
}

async function saveText(doc, text) {
  await saveKbNodeText(doc.id, text)
}

/** 取原件字节（PDF/Word/Excel/图片真预览）；历史文件没有原件 → 抛 404，工作区静默回落正文 */
async function loadRaw(doc) {
  const { data } = await getKbNodeRaw(doc.id)
  return data
}

/**
 * 切换文件前先问编辑区「脏不脏」——未保存的修改不能因为点一下左侧就没了。
 * 判断在子组件里（它持有 editText/originalText），本组件只负责"要不要切"。
 */
function handleOpenFile(doc) {
  if (openedDoc.value?.id === doc.id) return
  if (workspaceRef.value?.canLeave?.() === false) return
  openedDoc.value = doc
}

function handleMovedDocs(movedSet) {
  if (openedDoc.value && movedSet?.has(Number(openedDoc.value.id))) {
    openedDoc.value = null
  }
}

/**
 * 打开的是不是「结构化讲义」（目录树里带 `lecture: true`）。
 * 只在此时显示「看讲义」——普通上传的 md 没有时间轴，给入口只会点出 404。
 */
const isLecture = computed(() => openedDoc.value?.lecture === true)
</script>

<template>
  <div class="kbv">
    <!-- 顶部子页签：资料文件 / 视频导入（同一知识库页的两种用法） -->
    <div class="kbv-tabs" role="tablist">
      <button
        type="button"
        class="kbv-tab"
        role="tab"
        :class="{ active: tab === 'files' }"
        :aria-selected="tab === 'files'"
        @click="emit('update:tab', 'files')"
      >
        <AppIcon name="database" :size="14" />
        <span>资料文件</span>
      </button>
      <button
        type="button"
        class="kbv-tab"
        role="tab"
        :class="{ active: tab === 'import' }"
        :aria-selected="tab === 'import'"
        @click="emit('update:tab', 'import')"
      >
        <AppIcon name="film" :size="14" />
        <span>视频导入</span>
      </button>
    </div>

    <div class="kbv-body">
      <template v-if="tab === 'files'">
        <SidePanel
          side="left"
          storage-key="kb-page"
          label="文件列表"
          :width="treeWidth"
          :min="220"
          :max="420"
          v-model:width="treeWidth"
          v-model:collapsed="treeCollapsed"
        >
          <KbPanel
            page-mode
            @show-in-graph="emit('show-in-graph', $event)"
            @open-file="handleOpenFile"
            @moved="handleMovedDocs"
          />
        </SidePanel>

        <DocWorkspace
          ref="workspaceRef"
          :doc="openedDoc"
          :can-edit="canWrite"
          :load-text="loadText"
          :save-text="saveText"
          :load-raw="loadRaw"
          :lecture="isLecture"
          empty-title="从左侧选择一个文件开始阅读"
          empty-hint="Markdown / 纯文本可以直接在右侧编辑并保存"
          @open-lecture="(doc) => emit('open-lecture', { docId: doc.id, title: doc.name })"
        />
      </template>

      <!-- 视频导入：原一级页原样嵌入；它的「去知识库」= 切回资料文件页签 -->
      <LectureImportView
        v-else
        class="kbv-import"
        @go-kb="emit('update:tab', 'files')"
        @open-lecture="(e) => emit('open-lecture', e)"
      />
    </div>
  </div>
</template>

<style scoped>
/* 纵向：顶部页签 + 两栏正文（左栏由 SidePanel 自己的宽度控制，右栏吃剩余宽度）。 */
.kbv {
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--color-bg-page);
  overflow: hidden;
}

/* ── 顶部子页签：与图谱页学科/学习路径 tab 同一套读法 ── */
.kbv-tabs {
  flex-shrink: 0;
  display: flex;
  gap: 4px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--color-border);
}
.kbv-tab {
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 6px 12px;
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  font-family: inherit;
  font-size: var(--font-size-xs);
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}
.kbv-tab:hover { background: var(--color-bg-hover); color: var(--color-text-primary); }
.kbv-tab.active {
  background: var(--color-accent-light);
  color: var(--color-accent);
  font-weight: 600;
}
.kbv-tab svg { flex-shrink: 0; opacity: 0.65; }
.kbv-tab.active svg { opacity: 1; }

.kbv-body {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: stretch;
  overflow: hidden;
}

.kbv :deep(.doc-ws) {
  border: none;
  border-radius: 0;
}

/* 视频导入是自带左右两栏的整页组件，让它吃满正文区 */
.kbv-import {
  flex: 1;
  min-width: 0;
}
</style>
