<script setup>
/**
 * ImSidebar.vue — 消息工作区左侧栏（消息会话列表 / 通讯录切换 + 会话筛选 + 新建入口）
 *
 * 严格遵循设计系统 Token 与单一图标出口（AppIcon），纯模板文本渲染。
 */
import { computed } from 'vue'
import { useImStore } from '../../stores/imStore.js'
import AppIcon from '../AppIcon.vue'

const emit = defineEmits(['create-dm', 'create-group', 'select-conversation'])

const imStore = useImStore()

const FILTERS = [
  { id: 'all', label: '全部' },
  { id: 'library_group', label: '协作群' },
  { id: 'group', label: '群聊' },
  { id: 'dm', label: '私聊' },
]

const totalUnreadLabel = computed(() => {
  const n = imStore.totalUnreadMessages
  if (n <= 0) return ''
  return n > 99 ? '99+' : String(n)
})

const pendingReqLabel = computed(() => {
  const n = imStore.pendingFriendRequests
  if (n <= 0) return ''
  return n > 99 ? '99+' : String(n)
})

function formatShortTime(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  if (d.toDateString() === now.toDateString()) {
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  }
  const yesterday = new Date(now)
  yesterday.setDate(yesterday.getDate() - 1)
  if (d.toDateString() === yesterday.toDateString()) return '昨天'
  return `${d.getMonth() + 1}/${d.getDate()}`
}

function formatUnread(n) {
  const count = Number(n) || 0
  if (count <= 0) return ''
  return count > 99 ? '99+' : String(count)
}

function convAvatarText(conv) {
  const name = (conv?.display_name || conv?.name || '?').trim()
  return name.slice(0, 1).toUpperCase()
}

function handleTabSwitch(tab) {
  imStore.setActiveTab(tab)
  if (tab === 'contacts') {
    imStore.fetchFriends().catch(() => {})
    imStore.fetchFriendRequests().catch(() => {})
    imStore.fetchSettings().catch(() => {})
  }
}

function handleSelectConv(conv) {
  emit('select-conversation', conv.id)
}
</script>

<template>
  <aside class="im-sidebar" aria-label="消息与通讯录导航">
    <!-- 顶部主切换 + 新建按钮 -->
    <div class="im-sb-head">
      <div class="im-sb-tabs" role="tablist" aria-label="消息导航">
        <button
          type="button"
          role="tab"
          class="im-sb-tab"
          :class="{ active: imStore.activeTab === 'messages' }"
          :aria-selected="imStore.activeTab === 'messages'"
          @click="handleTabSwitch('messages')"
        >
          <AppIcon name="messagesSquare" :size="14" />
          <span>消息</span>
          <span v-if="totalUnreadLabel" class="im-pill-badge">{{ totalUnreadLabel }}</span>
        </button>
        <button
          type="button"
          role="tab"
          class="im-sb-tab"
          :class="{ active: imStore.activeTab === 'contacts' }"
          :aria-selected="imStore.activeTab === 'contacts'"
          @click="handleTabSwitch('contacts')"
        >
          <AppIcon name="users" :size="14" />
          <span>通讯录</span>
          <span v-if="pendingReqLabel" class="im-pill-badge">{{ pendingReqLabel }}</span>
        </button>
      </div>

      <div class="im-sb-actions">
        <button
          type="button"
          class="btn btn-icon im-sb-icon-btn"
          title="发起私聊"
          aria-label="发起私聊"
          @click="emit('create-dm')"
        >
          <AppIcon name="userPlus" :size="15" />
        </button>
        <button
          type="button"
          class="btn btn-icon im-sb-icon-btn"
          title="创建群聊"
          aria-label="创建群聊"
          @click="emit('create-group')"
        >
          <AppIcon name="plus" :size="15" />
        </button>
      </div>
    </div>

    <!-- Tab 1：会话列表 -->
    <template v-if="imStore.activeTab === 'messages'">
      <div class="im-sb-filters" role="group" aria-label="会话类型筛选">
        <button
          v-for="f in FILTERS"
          :key="f.id"
          type="button"
          class="im-filter-chip"
          :class="{ active: imStore.activeConvFilter === f.id }"
          @click="imStore.activeConvFilter = f.id"
        >
          {{ f.label }}
        </button>
      </div>

      <div class="im-sb-list">
        <div v-if="imStore.loadingConversations && !imStore.conversations.length" class="im-sb-state" role="status">
          <div v-for="i in 5" :key="i" class="im-sk-row"></div>
        </div>

        <div v-else-if="imStore.conversationsError && !imStore.conversations.length" class="im-sb-state im-sb-state--error" role="alert">
          <p>{{ imStore.conversationsError }}</p>
          <button type="button" class="btn btn-secondary btn-sm" @click="imStore.fetchConversations()">
            重试
          </button>
        </div>

        <div v-else-if="!imStore.filteredConversations.length" class="im-sb-empty" role="status">
          <AppIcon name="messagesSquare" :size="26" />
          <p class="im-sb-empty-title">暂无会话</p>
          <p class="im-sb-empty-desc">发起私聊、创建学习群，或加入知识库协作群开始交流</p>
          <button type="button" class="btn btn-primary-soft btn-sm" @click="emit('create-dm')">
            <AppIcon name="plus" :size="13" />
            <span>发起会话</span>
          </button>
        </div>

        <ul v-else class="im-conv-ul" role="list">
          <li v-for="conv in imStore.filteredConversations" :key="conv.id">
            <button
              type="button"
              class="im-conv-item"
              :class="{
                active: imStore.activeConversationId === conv.id,
                archived: conv.archived,
              }"
              @click="handleSelectConv(conv)"
            >
              <div class="im-conv-avatar" :class="`is-${conv.type}`">
                <AppIcon v-if="conv.type === 'library_group'" name="bookOpen" :size="16" />
                <AppIcon v-else-if="conv.type === 'group'" name="users" :size="16" />
                <span v-else>{{ convAvatarText(conv) }}</span>
              </div>

              <div class="im-conv-main">
                <div class="im-conv-top">
                  <span class="im-conv-name" :title="conv.display_name">{{ conv.display_name }}</span>
                  <span v-if="conv.type === 'library_group'" class="tag tag-primary tag-sm im-conv-tag">协作</span>
                  <span v-if="conv.archived" class="tag tag-warning tag-sm im-conv-tag">已归档</span>
                  <span class="im-conv-time">{{ formatShortTime(conv.last_message_at || conv.updated_at) }}</span>
                </div>

                <div class="im-conv-bottom">
                  <p class="im-conv-preview">
                    <span v-if="conv.has_unread_mention" class="im-mention-tag">[有人@我]</span>
                    <span>{{ conv.last_message_preview || '暂无消息' }}</span>
                  </p>
                  <span v-if="conv.unread_count > 0" class="im-unread-badge">
                    {{ formatUnread(conv.unread_count) }}
                  </span>
                </div>
              </div>
            </button>
          </li>
        </ul>
      </div>
    </template>

    <!-- Tab 2：通讯录概览 -->
    <div v-else class="im-sb-contacts-summary">
      <div class="im-cs-card">
        <div class="im-cs-row">
          <span class="im-cs-label">
            <AppIcon name="userPlus" :size="14" />
            <span>待处理申请</span>
          </span>
          <span class="im-cs-val" :class="{ highlight: imStore.pendingFriendRequests > 0 }">
            {{ imStore.pendingFriendRequests }}
          </span>
        </div>
        <div class="im-cs-row">
          <span class="im-cs-label">
            <AppIcon name="userCheck" :size="14" />
            <span>我的好友</span>
          </span>
          <span class="im-cs-val">{{ imStore.friends.length }}</span>
        </div>
        <div class="im-cs-row">
          <span class="im-cs-label">
            <AppIcon name="shield" :size="14" />
            <span>陌生人私聊</span>
          </span>
          <span class="tag tag-sm" :class="imStore.settings.allow_stranger_dm ? 'tag-success' : 'tag-warning'">
            {{ imStore.settings.allow_stranger_dm ? '允许' : '仅好友' }}
          </span>
        </div>
        <div class="im-cs-row">
          <span class="im-cs-label">
            <AppIcon name="shield" :size="14" />
            <span>陌生人拉群</span>
          </span>
          <span class="tag tag-sm" :class="imStore.settings.allow_stranger_group_invite ? 'tag-success' : 'tag-warning'">
            {{ imStore.settings.allow_stranger_group_invite ? '允许' : '仅好友' }}
          </span>
        </div>
      </div>

      <p class="im-cs-hint">
        在右侧通讯录面板中可搜索用户、处理好友申请、管理好友，并随时调整陌生人隐私防线。
      </p>

      <div class="im-cs-quick">
        <button type="button" class="btn btn-secondary btn-sm btn-block" @click="emit('create-dm')">
          <AppIcon name="messagesSquare" :size="14" />
          <span>发起新私聊</span>
        </button>
        <button type="button" class="btn btn-primary-soft btn-sm btn-block" @click="emit('create-group')">
          <AppIcon name="users" :size="14" />
          <span>创建学习群聊</span>
        </button>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.im-sidebar {
  width: 286px;
  min-width: 240px;
  max-width: 340px;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--color-bg-card);
  border-right: 1px solid var(--color-border-default);
  flex-shrink: 0;
}

.im-sb-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 10px 10px 8px;
  border-bottom: 1px solid var(--color-border-soft);
  flex-shrink: 0;
}

.im-sb-tabs {
  display: flex;
  gap: 4px;
  flex: 1;
  min-width: 0;
}

.im-sb-tab {
  flex: 1;
  min-width: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 6px 8px;
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.im-sb-tab:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-primary);
}

.im-sb-tab.active {
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-weight: 600;
}

.im-pill-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: var(--radius-full);
  background: var(--color-danger);
  color: var(--color-text-inverse);
  font-size: 10px;
  font-weight: 600;
  line-height: 1;
}

.im-sb-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.im-sb-icon-btn {
  width: 28px;
  height: 28px;
}

.im-sb-filters {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--color-border-soft);
  flex-shrink: 0;
}

.im-filter-chip {
  flex: 1;
  padding: 4px 6px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-secondary);
  font-size: 12px;
  cursor: pointer;
  transition: background 0.12s, color 0.12s, border-color 0.12s;
  white-space: nowrap;
}

.im-filter-chip:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-primary);
}

.im-filter-chip.active {
  background: var(--color-primary-soft);
  border-color: var(--color-primary-ring);
  color: var(--color-primary);
  font-weight: 600;
}

.im-sb-list {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 6px;
}

.im-sb-state {
  padding: 12px 6px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.im-sb-state--error {
  align-items: center;
  text-align: center;
  color: var(--color-danger);
  font-size: 13px;
  padding: 24px 12px;
}

.im-sk-row {
  height: 54px;
  border-radius: var(--radius-md);
  background: var(--color-bg-hover);
}

.im-sb-empty {
  padding: 36px 16px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 8px;
  color: var(--color-text-placeholder);
}

.im-sb-empty-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--color-text-secondary);
}

.im-sb-empty-desc {
  font-size: 12px;
  line-height: 1.5;
  margin-bottom: 4px;
}

.im-conv-ul {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.im-conv-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-primary);
  text-align: left;
  cursor: pointer;
  transition: background 0.12s, border-color 0.12s;
}

.im-conv-item:hover {
  background: var(--color-bg-hover);
}

.im-conv-item.active {
  background: var(--color-primary-soft);
  border-color: var(--color-primary-ring);
}

.im-conv-item.archived {
  opacity: 0.78;
}

.im-conv-avatar {
  width: 36px;
  height: 36px;
  border-radius: var(--radius-md);
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  font-size: 14px;
  font-weight: 600;
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
  border: 1px solid var(--color-border-default);
}

.im-conv-avatar.is-library_group {
  background: var(--color-primary-soft);
  border-color: var(--color-primary-ring);
  color: var(--color-primary);
}

.im-conv-avatar.is-group {
  background: var(--color-info-soft);
  border-color: transparent;
  color: var(--color-info);
}

.im-conv-main {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.im-conv-top {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.im-conv-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.im-conv-tag {
  flex-shrink: 0;
}

.im-conv-time {
  flex-shrink: 0;
  font-size: 11px;
  color: var(--color-text-placeholder);
  font-variant-numeric: tabular-nums;
}

.im-conv-bottom {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.im-conv-preview {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--color-text-secondary);
}

.im-mention-tag {
  color: var(--color-danger);
  font-weight: 600;
  margin-right: 4px;
}

.im-unread-badge {
  flex-shrink: 0;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: var(--radius-full);
  background: var(--color-danger);
  color: var(--color-text-inverse);
  font-size: 11px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  line-height: 1;
}

.im-sb-contacts-summary {
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.im-cs-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
}

.im-cs-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: var(--color-text-secondary);
}

.im-cs-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.im-cs-val {
  font-weight: 600;
  color: var(--color-text-primary);
  font-variant-numeric: tabular-nums;
}

.im-cs-val.highlight {
  color: var(--color-danger);
}

.im-cs-hint {
  font-size: 12px;
  line-height: 1.6;
  color: var(--color-text-placeholder);
}

.im-cs-quick {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
</style>
