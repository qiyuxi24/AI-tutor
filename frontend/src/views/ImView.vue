<script setup>
/**
 * ImView.vue — 即时通讯一级工作区视图
 *
 * 布局：左栏 ImSidebar（消息会话 / 通讯录切换）+ 右区 ImChatPane 或 ImContactsPane。
 * 统一托管新建会话/群管理/分享卡片原生 <dialog> 弹窗，并把卡片点击事件上报给 HomeView。
 */
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useImStore } from '../stores/imStore.js'
import ImSidebar from '../components/im/ImSidebar.vue'
import ImChatPane from '../components/im/ImChatPane.vue'
import ImContactsPane from '../components/im/ImContactsPane.vue'
import ImCreateModal from '../components/im/ImCreateModal.vue'
import ImGroupManageModal from '../components/im/ImGroupManageModal.vue'
import ImShareCardModal from '../components/im/ImShareCardModal.vue'

const emit = defineEmits(['open-library-card', 'open-node-card'])

const imStore = useImStore()
const chatPaneRef = ref(null)

const showCreateModal = ref(false)
const createModalMode = ref('dm')
const showGroupManage = ref(false)
const showShareCard = ref(false)

onMounted(() => {
  imStore.setImViewActive(true)
  imStore.ensureInitialized()
})

onUnmounted(() => {
  imStore.setImViewActive(false)
})

watch(
  () => imStore.activeConversationId,
  () => {
    showGroupManage.value = false
    showShareCard.value = false
  },
)

function openCreate(mode = 'dm') {
  createModalMode.value = mode
  showCreateModal.value = true
}

function handleSelectConversation(convId) {
  imStore.selectConversation(convId)
}

function handleShareCard(cardPayload) {
  chatPaneRef.value?.sendSharedCard(cardPayload)
}
</script>

<template>
  <div class="im-view" data-view="im">
    <ImSidebar
      @create-dm="openCreate('dm')"
      @create-group="openCreate('group')"
      @select-conversation="handleSelectConversation"
    />

    <main class="im-main">
      <ImContactsPane
        v-if="imStore.activeTab === 'contacts'"
        @opened-conversation="handleSelectConversation"
      />
      <ImChatPane
        v-else
        ref="chatPaneRef"
        @open-group-manage="showGroupManage = true"
        @open-share-card="showShareCard = true"
        @open-library-card="(card) => emit('open-library-card', card)"
        @open-node-card="(card) => emit('open-node-card', card)"
        @create-conversation="openCreate('dm')"
      />
    </main>

    <ImCreateModal
      :visible="showCreateModal"
      :initial-mode="createModalMode"
      @close="showCreateModal = false"
    />

    <ImGroupManageModal
      :visible="showGroupManage"
      :conversation="imStore.activeConversation"
      @close="showGroupManage = false"
    />

    <ImShareCardModal
      :visible="showShareCard"
      :conversation="imStore.activeConversation"
      @close="showShareCard = false"
      @share="handleShareCard"
    />
  </div>
</template>

<style scoped>
.im-view {
  width: 100%;
  height: 100%;
  display: flex;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--color-bg-page);
}

.im-main {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  display: flex;
  overflow: hidden;
}

@media (max-width: 760px) {
  .im-view {
    flex-direction: column;
  }

  .im-view :deep(.im-sidebar) {
    width: 100%;
    max-width: none;
    height: 40%;
    border-right: none;
    border-bottom: 1px solid var(--color-border-default);
  }
}
</style>
