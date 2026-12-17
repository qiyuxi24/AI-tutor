<script setup>
/**
 * KbView.vue — 知识库（活动栏「知识库」入口）
 *
 * 一页两态（合并初衷：视频导入本质是「往知识库里加资料」，单列一个一级入口只是多一个
 * 图标，不合心智模型）：
 *   - 资料文件：左窄栏文件树（KbPanel，page-mode）+ 右侧常驻阅读/编辑区（DocWorkspace）。
 *   - 视频导入：从文件树顶部「添加资料 → 视频课程导入」进入，整块换成导入台
 *     （原独立一级页 LectureImportView，原样嵌入），顶部给一条「返回资料文件」。
 *
 * 「资料文件 / 视频导入」这一态由父级 `v-model:tab` 驱动（HomeView 持有 `kbTab`）——
 * 这样课时页「返回」能落回你进来时的那个态（见 HomeView.backFromLecture）。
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
  /** 当前态：'files' 资料文件 / 'import' 视频导入（v-model:tab） */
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
            @open-import="emit('update:tab', 'import')"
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

      <!-- 视频导入：从「添加资料 → 视频课程导入」进来，整块换成导入台；顶部一条返回 -->
      <div v-else class="kbv-import-wrap">
        <div class="kbv-import-bar">
          <button type="button" class="kbv-back" @click="emit('update:tab', 'files')">
            <AppIcon name="chevronLeft" :size="14" />
            返回资料文件
          </button>
        </div>
        <LectureImportView
          class="kbv-import"
          @go-kb="emit('update:tab', 'files')"
          @open-lecture="(e) => emit('open-lecture', e)"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 两栏：左栏由 SidePanel 自己的宽度控制，右栏吃剩余宽度。 */
.kbv {
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--color-bg-page);
  overflow: hidden;
}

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

/* ── 视频导入态：一条返回栏 + 吃满剩余高度的导入台 ── */
.kbv-import-wrap {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.kbv-import-bar {
  flex-shrink: 0;
  padding: 6px 10px;
  border-bottom: 1px solid var(--color-border);
}
.kbv-back {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 4px 10px 4px 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  font-family: inherit;
  font-size: var(--font-size-xs);
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}
.kbv-back:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-primary);
}
.kbv-import {
  flex: 1;
  min-width: 0;
  min-height: 0;
}
</style>
