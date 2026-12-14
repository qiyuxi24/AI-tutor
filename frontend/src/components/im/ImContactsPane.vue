<script setup>
/**
 * ImContactsPane.vue — 通讯录、好友申请、用户搜索与内联陌生人隐私设置
 *
 * 约定（spec/SPEC-im-web-ui.md）：
 *   - 两个陌生人隐私开关（allow_stranger_dm / allow_stranger_group_invite）内联展示、即时保存，不单建冗余弹窗。
 *   - 发起私聊遇 403 [E-IM-003] 展示结构化 blocked_users 并提供一键「发送好友申请」。
 *   - 全部文本纯 {{}} 渲染，图标统一走 AppIcon。
 */
import { onMounted, reactive, ref } from 'vue'
import { extractPrivacyBlockedUsers, searchImUsers } from '../../api/im.js'
import { useImStore } from '../../stores/imStore.js'
import { formatError } from '../../utils/errorCodes.js'
import { confirmAction, notifyError, notifySuccess } from '../../utils/feedback.js'
import AppIcon from '../AppIcon.vue'

const emit = defineEmits(['opened-conversation'])

const imStore = useImStore()

const searchQuery = ref('')
const searching = ref(false)
const searchError = ref('')
const searchResults = ref([])
const hasSearched = ref(false)

const privacySaving = ref(false)
const busyActionKey = ref('')

// 403 [E-IM-003] 陌生人私聊拦截提示与一键加好友恢复态
const dmBlockedInfo = reactive({
  message: '',
  users: [],
  sentIds: {},
})

onMounted(() => {
  imStore.fetchFriends().catch(() => {})
  imStore.fetchFriendRequests().catch(() => {})
  imStore.fetchSettings().catch(() => {})
})

async function handleTogglePrivacy(field) {
  if (privacySaving.value) return
  privacySaving.value = true
  try {
    const nextVal = !imStore.settings[field]
    await imStore.saveSettings({ [field]: nextVal })
    notifySuccess('隐私设置已保存')
  } catch (err) {
    notifyError(formatError(err, { action: '保存隐私设置' }))
  } finally {
    privacySaving.value = false
  }
}

async function handleSearch() {
  const q = searchQuery.value.trim()
  if (!q) {
    searchResults.value = []
    hasSearched.value = false
    searchError.value = ''
    return
  }
  searching.value = true
  searchError.value = ''
  dmBlockedInfo.message = ''
  dmBlockedInfo.users = []
  try {
    const { data } = await searchImUsers(q, 20)
    searchResults.value = Array.isArray(data?.items) ? data.items : []
    hasSearched.value = true
  } catch (err) {
    searchError.value = formatError(err, { action: '搜索用户' })
  } finally {
    searching.value = false
  }
}

async function handleStartDm(user) {
  if (!user?.user_id) return
  const key = `dm:${user.user_id}`
  if (busyActionKey.value === key) return
  busyActionKey.value = key
  dmBlockedInfo.message = ''
  dmBlockedInfo.users = []
  try {
    const conv = await imStore.openDmAndSelect({ target_user_id: user.user_id })
    if (conv) emit('opened-conversation', conv.id)
  } catch (err) {
    const blocked = extractPrivacyBlockedUsers(err)
    if (blocked.length) {
      dmBlockedInfo.message = formatError(err, { action: '发起私聊' })
      dmBlockedInfo.users = blocked
    } else {
      notifyError(formatError(err, { action: '发起私聊' }))
    }
  } finally {
    busyActionKey.value = ''
  }
}

async function handleSendFriendRequest(targetUser) {
  if (!targetUser?.user_id) return
  const key = `req:${targetUser.user_id}`
  if (busyActionKey.value === key) return
  busyActionKey.value = key
  try {
    const res = await imStore.sendFriendRequest({
      target_user_id: targetUser.user_id,
      note: '',
    })
    dmBlockedInfo.sentIds = { ...dmBlockedInfo.sentIds, [targetUser.user_id]: true }
    // 同步更新搜索列表项状态
    const hit = searchResults.value.find((u) => u.user_id === targetUser.user_id)
    if (hit) {
      if (res?.auto_accepted) {
        hit.is_friend = true
        hit.pending_request_direction = null
      } else {
        hit.pending_request_direction = 'outgoing'
        hit.pending_request_id = res?.request?.id || null
      }
    }
    notifySuccess(
      res?.auto_accepted
        ? `已与 ${targetUser.username} 自动成为好友`
        : `已向 ${targetUser.username} 发送好友申请`,
    )
  } catch (err) {
    notifyError(formatError(err, { action: '发送好友申请' }))
  } finally {
    busyActionKey.value = ''
  }
}

async function handleAccept(req) {
  if (!req?.id) return
  const key = `acc:${req.id}`
  busyActionKey.value = key
  try {
    await imStore.acceptFriendRequest(req.id)
    notifySuccess(`已添加 ${req.from_username} 为好友`)
    const hit = searchResults.value.find((u) => u.user_id === req.from_user_id)
    if (hit) {
      hit.is_friend = true
      hit.pending_request_direction = null
      hit.pending_request_id = null
    }
  } catch (err) {
    notifyError(formatError(err, { action: '同意好友申请' }))
  } finally {
    busyActionKey.value = ''
  }
}

async function handleReject(req) {
  if (!req?.id) return
  const key = `rej:${req.id}`
  busyActionKey.value = key
  try {
    await imStore.rejectFriendRequest(req.id)
    notifySuccess('已拒绝好友申请')
  } catch (err) {
    notifyError(formatError(err, { action: '拒绝好友申请' }))
  } finally {
    busyActionKey.value = ''
  }
}

async function handleDeleteFriend(friend) {
  if (!friend?.user_id) return
  const ok = await confirmAction(`确定删除好友「${friend.username}」吗？历史私聊记录仍会保留。`)
  if (!ok) return
  const key = `del:${friend.user_id}`
  busyActionKey.value = key
  try {
    await imStore.deleteFriend(friend.user_id)
    const hit = searchResults.value.find((u) => Number(u.user_id) === Number(friend.user_id))
    if (hit) hit.is_friend = false
    notifySuccess(`已删除好友 ${friend.username}`)
  } catch (err) {
    notifyError(formatError(err, { action: '删除好友' }))
  } finally {
    busyActionKey.value = ''
  }
}
</script>

<template>
  <section class="im-contacts-pane" aria-label="通讯录与隐私设置">
    <div class="im-contacts-inner">
      <header class="im-contacts-head">
        <h1 class="im-contacts-title">通讯录与陌生人隐私</h1>
        <p class="im-contacts-sub">搜索用户发起私聊或添加好友，随时管理陌生人互动权限</p>
      </header>

      <!-- 内联陌生人隐私设置卡片 -->
      <section class="card im-section-card" aria-label="陌生人隐私设置">
        <div class="card-header im-card-head">
          <div class="im-card-title-row">
            <AppIcon name="shield" :size="16" />
            <h2 class="im-card-title">陌生人隐私防线</h2>
          </div>
          <span class="field-hint">即时生效</span>
        </div>
        <div class="card-body im-privacy-list">
          <div class="im-privacy-row">
            <div class="im-privacy-info">
              <div class="im-privacy-label">允许陌生人直接私聊</div>
              <div class="im-privacy-desc">关闭后，非好友向您发起私聊将被拦截，需先通过好友申请</div>
            </div>
            <button
              type="button"
              role="switch"
              class="im-switch"
              :class="{ checked: imStore.settings.allow_stranger_dm }"
              :aria-checked="String(Boolean(imStore.settings.allow_stranger_dm))"
              aria-label="允许陌生人直接私聊"
              :disabled="privacySaving"
              @click="handleTogglePrivacy('allow_stranger_dm')"
            >
              <span class="im-switch-thumb"></span>
              <span class="im-switch-text">{{ imStore.settings.allow_stranger_dm ? '开启' : '关闭' }}</span>
            </button>
          </div>

          <div class="im-privacy-row">
            <div class="im-privacy-info">
              <div class="im-privacy-label">允许陌生人拉我进群</div>
              <div class="im-privacy-desc">关闭后，非好友无法将您拉入自建群聊（知识库协作群不受影响）</div>
            </div>
            <button
              type="button"
              role="switch"
              class="im-switch"
              :class="{ checked: imStore.settings.allow_stranger_group_invite }"
              :aria-checked="String(Boolean(imStore.settings.allow_stranger_group_invite))"
              aria-label="允许陌生人拉我进群"
              :disabled="privacySaving"
              @click="handleTogglePrivacy('allow_stranger_group_invite')"
            >
              <span class="im-switch-thumb"></span>
              <span class="im-switch-text">{{ imStore.settings.allow_stranger_group_invite ? '开启' : '关闭' }}</span>
            </button>
          </div>
        </div>
      </section>

      <!-- 用户搜索 -->
      <section class="card im-section-card" aria-label="搜索用户">
        <div class="card-header im-card-head">
          <div class="im-card-title-row">
            <AppIcon name="search" :size="16" />
            <h2 class="im-card-title">查找用户</h2>
          </div>
        </div>
        <div class="card-body im-search-body">
          <form class="im-search-form" @submit.prevent="handleSearch">
            <input
              v-model="searchQuery"
              type="search"
              class="input-default im-search-input"
              aria-label="按用户名搜索用户"
              placeholder="输入用户名关键词查找同学或协作者…"
            />
            <button type="submit" class="btn btn-primary btn-sm" :disabled="searching || !searchQuery.trim()">
              {{ searching ? '搜索中…' : '搜索' }}
            </button>
          </form>

          <p v-if="searchError" class="field-error" role="alert">{{ searchError }}</p>

          <!-- 403 [E-IM-003] 陌生人私聊拦截提示 + 一键发送好友申请 -->
          <div v-if="dmBlockedInfo.users.length" class="im-blocked-alert" role="alert">
            <div class="im-blocked-head">
              <AppIcon name="shield" :size="15" />
              <span>{{ dmBlockedInfo.message }}</span>
            </div>
            <ul class="im-blocked-list">
              <li v-for="bu in dmBlockedInfo.users" :key="bu.user_id" class="im-blocked-row">
                <span class="im-blocked-name">{{ bu.username }}</span>
                <button
                  type="button"
                  class="btn btn-primary btn-sm"
                  :disabled="busyActionKey === `req:${bu.user_id}` || dmBlockedInfo.sentIds[bu.user_id]"
                  @click="handleSendFriendRequest(bu)"
                >
                  <AppIcon name="userPlus" :size="13" />
                  <span>{{ dmBlockedInfo.sentIds[bu.user_id] ? '已发送申请' : '发送好友申请' }}</span>
                </button>
              </li>
            </ul>
          </div>

          <ul v-if="searchResults.length" class="im-row-list">
            <li v-for="u in searchResults" :key="u.user_id" class="im-user-row">
              <div class="im-user-meta">
                <span class="im-user-avatar">{{ u.username.slice(0, 1).toUpperCase() }}</span>
                <span class="im-user-name">{{ u.username }}</span>
                <span v-if="u.is_friend" class="tag tag-success tag-sm">好友</span>
                <span v-else-if="u.pending_request_direction === 'outgoing'" class="tag tag-sm">已发申请</span>
                <span v-else-if="u.pending_request_direction === 'incoming'" class="tag tag-primary tag-sm">对方已申请</span>
                <span v-if="!u.is_friend && !u.allow_stranger_dm" class="tag tag-warning tag-sm">仅好友私聊</span>
              </div>
              <div class="im-user-actions">
                <button
                  type="button"
                  class="btn btn-secondary btn-sm"
                  :disabled="busyActionKey === `dm:${u.user_id}`"
                  @click="handleStartDm(u)"
                >
                  <AppIcon name="messagesSquare" :size="13" />
                  <span>发私聊</span>
                </button>
                <button
                  v-if="!u.is_friend && u.pending_request_direction === 'incoming' && u.pending_request_id"
                  type="button"
                  class="btn btn-primary btn-sm"
                  :disabled="busyActionKey === `acc:${u.pending_request_id}`"
                  @click="handleAccept({ id: u.pending_request_id, from_user_id: u.user_id, from_username: u.username })"
                >
                  同意申请
                </button>
                <button
                  v-else-if="!u.is_friend && u.pending_request_direction !== 'outgoing'"
                  type="button"
                  class="btn btn-primary-soft btn-sm"
                  :disabled="busyActionKey === `req:${u.user_id}`"
                  @click="handleSendFriendRequest(u)"
                >
                  <AppIcon name="userPlus" :size="13" />
                  <span>加好友</span>
                </button>
              </div>
            </li>
          </ul>
          <p v-else-if="hasSearched && !searching && !searchError" class="field-hint">
            未找到匹配的活跃用户。
          </p>
        </div>
      </section>

      <!-- 好友申请 -->
      <section class="card im-section-card" aria-label="好友申请">
        <div class="card-header im-card-head">
          <div class="im-card-title-row">
            <AppIcon name="userPlus" :size="16" />
            <h2 class="im-card-title">待处理好友申请（{{ imStore.incomingRequests.length }}）</h2>
          </div>
        </div>
        <div class="card-body im-req-body">
          <ul v-if="imStore.incomingRequests.length" class="im-row-list">
            <li v-for="req in imStore.incomingRequests" :key="req.id" class="im-user-row">
              <div class="im-user-meta">
                <span class="im-user-avatar">{{ (req.from_username || '?').slice(0, 1).toUpperCase() }}</span>
                <div class="im-req-text">
                  <span class="im-user-name">{{ req.from_username }}</span>
                  <span v-if="req.note" class="field-hint">附言：{{ req.note }}</span>
                </div>
              </div>
              <div class="im-user-actions">
                <button
                  type="button"
                  class="btn btn-primary btn-sm"
                  :disabled="busyActionKey === `acc:${req.id}`"
                  @click="handleAccept(req)"
                >
                  同意
                </button>
                <button
                  type="button"
                  class="btn btn-secondary btn-sm"
                  :disabled="busyActionKey === `rej:${req.id}`"
                  @click="handleReject(req)"
                >
                  拒绝
                </button>
              </div>
            </li>
          </ul>
          <p v-else class="field-hint">暂无收到的待处理好友申请。</p>

          <template v-if="imStore.outgoingRequests.length">
            <div class="im-sub-heading">我发出的申请（{{ imStore.outgoingRequests.length }}）</div>
            <ul class="im-row-list">
              <li v-for="req in imStore.outgoingRequests" :key="req.id" class="im-user-row">
                <div class="im-user-meta">
                  <span class="im-user-avatar">{{ (req.to_username || '?').slice(0, 1).toUpperCase() }}</span>
                  <span class="im-user-name">{{ req.to_username }}</span>
                  <span v-if="req.note" class="field-hint">{{ req.note }}</span>
                </div>
                <span class="tag tag-sm">等待通过</span>
              </li>
            </ul>
          </template>
        </div>
      </section>

      <!-- 好友列表 -->
      <section class="card im-section-card" aria-label="好友列表">
        <div class="card-header im-card-head">
          <div class="im-card-title-row">
            <AppIcon name="userCheck" :size="16" />
            <h2 class="im-card-title">我的好友（{{ imStore.friends.length }}）</h2>
          </div>
        </div>
        <div class="card-body">
          <ul v-if="imStore.friends.length" class="im-row-list">
            <li v-for="f in imStore.friends" :key="f.user_id" class="im-user-row">
              <div class="im-user-meta">
                <span class="im-user-avatar">{{ (f.username || '?').slice(0, 1).toUpperCase() }}</span>
                <span class="im-user-name">{{ f.username }}</span>
              </div>
              <div class="im-user-actions">
                <button
                  type="button"
                  class="btn btn-primary-soft btn-sm"
                  :disabled="busyActionKey === `dm:${f.user_id}`"
                  @click="handleStartDm(f)"
                >
                  <AppIcon name="messagesSquare" :size="13" />
                  <span>发私聊</span>
                </button>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm im-danger-text"
                  :disabled="busyActionKey === `del:${f.user_id}`"
                  @click="handleDeleteFriend(f)"
                >
                  删除好友
                </button>
              </div>
            </li>
          </ul>
          <p v-else class="field-hint">还没有好友，可通过上方搜索栏添加好友或直接发起私聊。</p>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.im-contacts-pane {
  flex: 1 1 auto;
  min-width: 0;
  height: 100%;
  overflow-y: auto;
  background: var(--color-bg-page);
}

.im-contacts-inner {
  max-width: 820px;
  margin: 0 auto;
  padding: 24px 28px 40px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.im-contacts-head {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.im-contacts-title {
  font-size: var(--font-size-lg);
  font-weight: 600;
  color: var(--color-text-primary);
}

.im-contacts-sub {
  font-size: 13px;
  color: var(--color-text-secondary);
}

.im-section-card {
  overflow: hidden;
}

.im-card-head {
  padding: 12px 16px;
}

.im-card-title-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--color-text-primary);
}

.im-card-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.im-privacy-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.im-privacy-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.im-privacy-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.im-privacy-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.im-privacy-desc {
  font-size: 12px;
  color: var(--color-text-secondary);
}

.im-switch {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 4px 10px 4px 5px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-full);
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s, color 0.15s;
}

.im-switch:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.im-switch.checked {
  background: var(--color-primary-soft);
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.im-switch-thumb {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: var(--color-text-placeholder);
  transition: background 0.15s;
}

.im-switch.checked .im-switch-thumb {
  background: var(--color-primary);
}

.im-search-body,
.im-req-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.im-search-form {
  display: flex;
  align-items: center;
  gap: 8px;
}

.im-search-input {
  flex: 1 1 auto;
}

.im-blocked-alert {
  padding: 12px 14px;
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-md);
  background: var(--color-warning-soft);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.im-blocked-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 500;
  color: var(--color-text-primary);
}

.im-blocked-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.im-blocked-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
}

.im-blocked-name {
  font-size: 13px;
  font-weight: 600;
}

.im-row-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.im-user-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 10px;
  border: 1px solid var(--color-border-soft);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
}

.im-user-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: wrap;
}

.im-user-avatar {
  width: 28px;
  height: 28px;
  border-radius: var(--radius-sm);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-size: 12px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.im-user-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.im-req-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.im-user-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.im-sub-heading {
  font-size: 12px;
  font-weight: 600;
  color: var(--color-text-secondary);
  margin-top: 4px;
}

.im-danger-text {
  color: var(--color-danger);
}
</style>
