<script setup>
/**
 * KbView.vue — 知识库（活动栏「知识库」入口）
 *
 * 只有一态：左窄栏文件树（KbPanel，page-mode）+ 右侧常驻阅读/编辑区（DocWorkspace）。
 *
 * 视频导入不再是一个并列页面 / 子页签：历史导入的视频与讲义本来就以文件树节点的形式
 * 显示在这里，所以「添加资料 → 视频课程导入」直接在**本页原地弹对话框**
 * （`VideoImportDialog`），导入完成关掉即可，树随 SSE `kb_updated`（store.kbEpoch）自动刷新。
 *
 * 右侧工作区是**数据源无关**的 `DocWorkspace`（与节点详情共用同一个组件）：本页只
 * 提供三个适配器函数（读正文 / 存正文 / 取原件），渲染与编辑交互全在组件里。
 *
 * 「在图谱中显示」的副作用（切视图 + 高亮）、课时页下钻都属 HomeView，本组件只转发意图。
 */
import { computed, ref } from 'vue'
import { getActivePinia } from 'pinia'
import KbPanel from '../components/KbPanel.vue'
import DocWorkspace from '../components/DocWorkspace.vue'
import SidePanel from '../components/SidePanel.vue'
import VideoImportDialog from '../components/VideoImportDialog.vue'
import { getKbNodeRaw, getKbNodeText, saveKbNodeText } from '../api/kb.js'
import { useLibraryStore } from '../stores/libraryStore.js'

const emit = defineEmits(['show-in-graph', 'open-lecture'])
const libraryStore = getActivePinia() ? useLibraryStore() : null
const canWrite = computed(() => (libraryStore ? libraryStore.canWrite : true))

/** 左栏宽度：与图谱页共用同一个 storage key 会让两处互相改宽度，故用独立的 kb-page */
const treeWidth = ref(280)
const treeCollapsed = ref(false)

const openedDoc = ref(null)
const workspaceRef = ref(null)

/** 视频导入对话框（就地弹出，不再整页切换） */
const importOpen = ref(false)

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
          @open-import="importOpen = true"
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
    </div>

    <!-- 视频课程导入：原地弹窗，导入完关闭，知识库树自动刷新 -->
    <VideoImportDialog v-model="importOpen" @open-lecture="(e) => emit('open-lecture', e)" />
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
</style>
