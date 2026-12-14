<script setup>
/**
 * ImCreateModal.vue — 发起私聊 / 创建自建群弹窗（原生 <dialog closedby="any">）
 *
 * 遇 403 [E-IM-003/004] 隐私拦截时展示后端返回的 blocked_users 列表，
 * 并为每位拦截用户提供一键「发送好友申请」按钮。
 */
import { computed, reactive, ref, watch } from 'vue'
import { extractPrivacyBlockedUsers, searchImUsers } from '../../api/im.js'
import { useImStore } from '../../stores/imStore.js'
import { formatError } from '../../utils/errorCodes.js'
import { notifySuccess } from '../../utils/feedback.js'
import { useModalDialog } from '../../utils/useModalDialog.js'
import AppIcon from '../AppIcon.vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  /** 'dm' | 'group' */
  initialMode: { type: String, default: 'dm' },
})

const emit = defineEmits(['close', 'created'])

const imStore = useImStore()
const dialogRef = ref(null)
const titleId = `im-create-title-${Math.random().toString(36).slice(2, 8)}`

const { handleDialogClose } = useModalDialog(
  dialogRef,
  () => props.visible,
  () => emit('close'),
)

const mode = ref('dm')
const groupName = ref('')
const searchQuery = ref('')
const searching = ref(false)
const searchResults = ref([])
const selectedUsers = ref([]) // [{ user_id, username }]

const submitting = ref(false)
const submitError = ref('')
const blockedUsers = ref([])
const sentFriendIds = reactive({})
const sendingFriendId = ref(null)

const candidateList = computed(() => {
  if (searchResults.value.length) return searchResults.value
  return imStore.friends.map((f) => ({
    user_id: f.user_id,
    username: f.username,
    is_friend: true,
    allow_stranger_dm: true,
    allow_stranger_group_invite: true,
  }))
})

watch(
  [() => props.visible, () => props.initialMode],
  ([vis, initMode]) => {
    if (!vis) return
    mode.value = initMode === 'group' ? 'group' : 'dm'
    groupName.value = ''
    searchQuery.value = ''
    searchResults.value = []
    selectedUsers.value = []
    submitError.value = ''
    blockedUsers.value = []
    for (const k of Object.keys(sentFriendIds)) delete sentFriendIds[k]
    imStore.fetchFriends().catch(() => {})
  },
  { immediate: true },
)

function switchMode(nextMode) {
  mode.value = nextMode
  selectedUsers.value = []
  submitError.value = ''
  blockedUsers.value = []
}

async function handleSearch() {
  const q = searchQuery.value.trim()
  if (!q) {
    searchResults.value = []
    return
  }
  searching.value = true
  submitError.value = ''
  try {
    const { data } = await searchImUsers(q, 20)
    searchResults.value = Array.isArray(data?.items) ? data.items : []
  } catch (err) {
    submitError.value = formatError(err, { action: '搜索用户' })
  } finally {
    searching.value = false
  }
}

function isSelected(uid) {
  return selectedUsers.value.some((u) => Number(u.user_id) === Number(uid))
}

function toggleSelectUser(user) {
  if (mode.value === 'dm') {
    selectedUsers.value = [{ user_id: user.user_id, username: user.username }]
    return
  }
  if (isSelected(user.user_id)) {
    selectedUsers.value = selectedUsers.value.filter((u) => Number(u.user_id) !== Number(user.user_id))
  } else {
    selectedUsers.value = [...selectedUsers.value, { user_id: user.user_id, username: user.username }]
  }
}

function removeSelected(uid) {
  selectedUsers.value = selectedUsers.value.filter((u) => Number(u.user_id) !== Number(uid))
}

async function handleSubmit() {
  if (submitting.value) return
  submitError.value = ''
  blockedUsers.value = []

  if (mode.value === 'dm') {
    const target = selectedUsers.value[0]
    const manualName = !target ? searchQuery.value.trim() : ''
    if (!target && !manualName) {
      submitError.value = '请选择要私聊的用户'
      return
    }
    submitting.value = true
    try {
      const payload = target
        ? { target_user_id: target.user_id }
        : { target_username: manualName }
      const conv = await imStore.openDmAndSelect(payload)
      emit('created', conv)
      emit('close')
    } catch (err) {
      submitError.value = formatError(err, { action: '发起私聊' })
      blockedUsers.value = extractPrivacyBlockedUsers(err)
    } finally {
      submitting.value = false
    }
    return
  }

  const cleanName = groupName.value.trim()
  if (!cleanName) {
    submitError.value = '请输入群名称'
    return
  }
  submitting.value = true
  try {
    const res = await imStore.createGroupAndSelect({
      name: cleanName,
      member_user_ids: selectedUsers.value.map((u) => u.user_id),
    })
    notifySuccess(`已创建群聊「${cleanName}」`)
    emit('created', res?.conversation)
    emit('close')
  } catch (err) {
    submitError.value = formatError(err, { action: '创建群聊' })
    blockedUsers.value = extractPrivacyBlockedUsers(err)
  } finally {
    submitting.value = false
  }
}

async function handleQuickFriendRequest(user) {
  if (!user?.user_id || sendingFriendId.value === user.user_id) return
  sendingFriendId.value = user.user_id
  try {
    const res = await imStore.sendFriendRequest({ target_user_id: user.user_id, note: '' })
    sentFriendIds[user.user_id] = res?.auto_accepted ? 'accepted' : 'sent'
    notifySuccess(
      res?.auto_accepted
        ? `已与 ${user.username} 自动成为好友，请重新提交`
        : `已向 ${user.username} 发送好友申请`,
    )
  } catch (err) {
    submitError.value = formatError(err, { action: '发送好友申请' })
  } finally {
    sendingFriendId.value = null
  }
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="im-dialog"
    closedby="any"
    :aria-labelledby="titleId"
    @close="handleDialogClose"
  >
    <div class="modal-header">
      <h1 :id="titleId" class="modal-title">
        {{ mode === 'dm' ? '发起私聊' : '创建自建群聊' }}
      </h1>
      <button type="button" class="modal-close" aria-label="关闭弹窗" @click="emit('close')">
        <AppIcon name="x" :size="16" />
      </button>
    </div>

    <div class="im-modal-tabs" role="tablist" aria-label="会话类型">
      <button
        type="button"
        role="tab"
        class="im-modal-tab"
        :class="{ active: mode === 'dm' }"
        :aria-selected="mode === 'dm'"
        @click="switchMode('dm')"
      >
        <AppIcon name="user" :size="14" />
        <span>发起私聊</span>
      </button>
      <button
        type="button"
        role="tab"
        class="im-modal-tab"
        :class="{ active: mode === 'group' }"
        :aria-selected="mode === 'group'"
        @click="switchMode('group')"
      >
        <AppIcon name="users" :size="14" />
        <span>创建群聊</span>
      </button>
    </div>

    <div class="modal-body im-create-body">
      <div v-if="mode === 'group'" class="field">
        <label class="field-label" for="im-group-name-input">群名称</label>
        <input
          id="im-group-name-input"
          v-model="groupName"
          type="text"
          class="input-default"
          maxlength="40"
          placeholder="例如：数据结构期末复习组"
          autofocus
        />
      </div>

      <form class="im-create-search" @submit.prevent="handleSearch">
        <input
          v-model="searchQuery"
          type="search"
          class="input-default"
          aria-label="搜索用户名"
          placeholder="输入用户名搜索，或直接从下方好友列表选择…"
          :autofocus="mode === 'dm'"
        />
        <button type="submit" class="btn btn-secondary btn-sm" :disabled="searching">
          {{ searching ? '搜索中…' : '搜索' }}
        </button>
      </form>

      <!-- 已选用户 Chips -->
      <div v-if="selectedUsers.length" class="im-selected-chips">
        <span v-for="u in selectedUsers" :key="u.user_id" class="tag tag-primary">
          <span>{{ u.username }}</span>
          <button
            type="button"
            class="im-chip-rm"
            :aria-label="`移除 ${u.username}`"
            @click="removeSelected(u.user_id)"
          >
            <AppIcon name="x" :size="11" />
          </button>
        </span>
      </div>

      <!-- 403 [E-IM-003/004] 陌生人隐私拦截与一键发送好友申请 -->
      <div v-if="blockedUsers.length" class="im-blocked-box" role="alert">
        <div class="im-blocked-title">
          <AppIcon name="shield" :size="15" />
          <span>{{ submitError }}</span>
        </div>
        <ul class="im-blocked-ul">
          <li v-for="bu in blockedUsers" :key="bu.user_id" class="im-blocked-li">
            <span>{{ bu.username }}</span>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="sendingFriendId === bu.user_id || Boolean(sentFriendIds[bu.user_id])"
              @click="handleQuickFriendRequest(bu)"
            >
              <AppIcon name="userPlus" :size="13" />
              <span>
                {{
                  sentFriendIds[bu.user_id] === 'accepted'
                    ? '已成为好友'
                    : sentFriendIds[bu.user_id] === 'sent'
                      ? '已发送申请'
                      : '发送好友申请'
                }}
              </span>
            </button>
          </li>
        </ul>
      </div>
      <p v-else-if="submitError" class="field-error" role="alert">{{ submitError }}</p>

      <!-- 候选用户列表 -->
      <div class="im-cand-block">
        <div class="im-cand-label">
          {{ searchResults.length ? '搜索结果' : '我的好友' }}
        </div>
        <ul v-if="candidateList.length" class="im-cand-list">
          <li v-for="u in candidateList" :key="u.user_id">
            <button
              type="button"
              class="im-cand-row"
              :class="{ selected: isSelected(u.user_id) }"
              @click="toggleSelectUser(u)"
            >
              <span class="im-cand-name">{{ u.username }}</span>
              <span v-if="u.is_friend" class="tag tag-success tag-sm">好友</span>
              <span
                v-if="mode === 'dm' && !u.is_friend && u.allow_stranger_dm === false"
                class="tag tag-warning tag-sm"
              >
                仅好友私聊
              </span>
              <span
                v-if="mode === 'group' && !u.is_friend && u.allow_stranger_group_invite === false"
                class="tag tag-warning tag-sm"
              >
                仅好友拉群
              </span>
              <span class="im-cand-check">
                <AppIcon v-if="isSelected(u.user_id)" name="check" :size="14" />
              </span>
            </button>
          </li>
        </ul>
        <p v-else class="field-hint">输入用户名搜索，或在通讯录中先添加好友。</p>
      </div>
    </div>

    <div class="modal-footer">
      <button type="button" class="btn btn-secondary btn-sm" @click="emit('close')">取消</button>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        :disabled="submitting || (mode === 'dm' ? !selectedUsers.length && !searchQuery.trim() : !groupName.trim())"
        @click="handleSubmit"
      >
        {{ submitting ? '处理中…' : (mode === 'dm' ? '进入私聊' : '创建群聊') }}
      </button>
    </div>
  </dialog>
</template>

<style scoped>
.im-dialog {
  margin: auto;
  padding: 0;
  width: min(520px, 94vw);
  max-height: 84vh;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  box-shadow: var(--shadow-popup);
  overflow: hidden;
}

.im-dialog[open] {
  display: flex;
  flex-direction: column;
}

.im-dialog:modal {
  overscroll-behavior: contain;
}

.im-dialog::backdrop {
  background: var(--color-bg-overlay);
  overflow: hidden;
  overscroll-behavior: contain;
}

.im-modal-tabs {
  display: flex;
  gap: 6px;
  padding: 8px 20px;
  border-bottom: 1px solid var(--color-border-default);
  background: var(--color-bg-page);
  flex-shrink: 0;
}

.im-modal-tab {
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

.im-modal-tab:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-primary);
}

.im-modal-tab.active {
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-weight: 600;
}

.im-create-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.im-create-search {
  display: flex;
  align-items: center;
  gap: 8px;
}

.im-selected-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.im-chip-rm {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: none;
  background: transparent;
  color: inherit;
  cursor: pointer;
  padding: 0;
}

.im-blocked-box {
  padding: 12px;
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-md);
  background: var(--color-warning-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.im-blocked-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 500;
}

.im-blocked-ul {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.im-blocked-li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
  font-size: 13px;
}

.im-cand-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.im-cand-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--color-text-secondary);
}

.im-cand-list {
  list-style: none;
  max-height: 220px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.im-cand-row {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--color-border-soft);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
  color: var(--color-text-primary);
  font-size: 13px;
  cursor: pointer;
  text-align: left;
}

.im-cand-row:hover {
  background: var(--color-bg-hover);
}

.im-cand-row.selected {
  background: var(--color-primary-soft);
  border-color: var(--color-primary-ring);
}

.im-cand-name {
  flex: 1 1 auto;
  font-weight: 500;
}

.im-cand-check {
  width: 16px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--color-primary);
}
</style>
