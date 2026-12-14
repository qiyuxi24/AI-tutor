<script setup>
/**
 * ImGroupManageModal.vue — 群聊信息与成员管理弹窗（原生 <dialog closedby="any">）
 *
 * 支持：
 *   - 自建群（group）：群主改群名、活跃成员拉人（含 403 [E-IM-004] blocked_users 一键加好友）、
 *     群主踢人、主动退群、群主解散群聊；
 *   - 知识库协作群（library_group）：展示绑定知识库信息、实时成员列表与只读协作管理提示。
 */
import { computed, reactive, ref, watch } from 'vue'
import { extractPrivacyBlockedUsers, searchImUsers } from '../../api/im.js'
import { useImStore } from '../../stores/imStore.js'
import { formatError } from '../../utils/errorCodes.js'
import { confirmAction, notifyError, notifySuccess } from '../../utils/feedback.js'
import { useModalDialog } from '../../utils/useModalDialog.js'
import AppIcon from '../AppIcon.vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  conversation: { type: Object, default: null },
})

const emit = defineEmits(['close'])

const imStore = useImStore()
const dialogRef = ref(null)
const titleId = `im-grp-title-${Math.random().toString(36).slice(2, 8)}`

const { handleDialogClose } = useModalDialog(
  dialogRef,
  () => props.visible,
  () => emit('close'),
)

const conv = computed(() => props.conversation || imStore.activeConversation)
const isLibraryGroup = computed(() => conv.value?.type === 'library_group')
const isCustomGroup = computed(() => conv.value?.type === 'group')
const isOwner = computed(() => conv.value?.my_role === 'owner')
const isArchived = computed(() => Boolean(conv.value?.archived))
const members = computed(() => (conv.value?.id ? imStore.membersByConv[conv.value.id] || [] : []))
const myUid = computed(() => imStore.currentUserId)

const nameDraft = ref('')
const renaming = ref(false)

const inviteQuery = ref('')
const searching = ref(false)
const searchResults = ref([])
const inviteError = ref('')
const blockedUsers = ref([])
const sentFriendIds = reactive({})
const invitingId = ref(null)
const busyMemberId = ref(null)
const busyDanger = ref(false)

const existingMemberIds = computed(() => new Set(members.value.map((m) => Number(m.user_id))))

watch(
  [() => props.visible, () => conv.value?.id],
  ([vis, cid]) => {
    if (!vis || !cid) return
    nameDraft.value = conv.value?.name || conv.value?.display_name || ''
    inviteQuery.value = ''
    searchResults.value = []
    inviteError.value = ''
    blockedUsers.value = []
    for (const k of Object.keys(sentFriendIds)) delete sentFriendIds[k]
    imStore.fetchConversationDetail(cid).catch(() => {})
  },
  { immediate: true },
)

async function handleRename() {
  const next = nameDraft.value.trim()
  if (!conv.value?.id || !next || renaming.value) return
  if (next === conv.value.name) return
  renaming.value = true
  try {
    await imStore.renameGroup(conv.value.id, next)
    notifySuccess('群名称已更新')
  } catch (err) {
    notifyError(formatError(err, { action: '修改群名称' }))
  } finally {
    renaming.value = false
  }
}

async function handleSearchInvitees() {
  const q = inviteQuery.value.trim()
  if (!q) {
    searchResults.value = []
    return
  }
  searching.value = true
  inviteError.value = ''
  blockedUsers.value = []
  try {
    const { data } = await searchImUsers(q, 20)
    searchResults.value = Array.isArray(data?.items) ? data.items : []
  } catch (err) {
    inviteError.value = formatError(err, { action: '搜索用户' })
  } finally {
    searching.value = false
  }
}

async function handleInviteUser(user) {
  if (!conv.value?.id || !user?.user_id || invitingId.value === user.user_id) return
  invitingId.value = user.user_id
  inviteError.value = ''
  blockedUsers.value = []
  try {
    await imStore.addGroupMembers(conv.value.id, { user_ids: [user.user_id] })
    notifySuccess(`已邀请 ${user.username} 加入群聊`)
  } catch (err) {
    inviteError.value = formatError(err, { action: '邀请入群' })
    blockedUsers.value = extractPrivacyBlockedUsers(err)
  } finally {
    invitingId.value = null
  }
}

async function handleQuickFriendRequest(user) {
  if (!user?.user_id) return
  try {
    const res = await imStore.sendFriendRequest({ target_user_id: user.user_id, note: '' })
    sentFriendIds[user.user_id] = res?.auto_accepted ? 'accepted' : 'sent'
    notifySuccess(
      res?.auto_accepted
        ? `已与 ${user.username} 成为好友，可再次邀请`
        : `已向 ${user.username} 发送好友申请`,
    )
  } catch (err) {
    notifyError(formatError(err, { action: '发送好友申请' }))
  }
}

async function handleKick(member) {
  if (!conv.value?.id || !member?.user_id) return
  const ok = await confirmAction(`确定将「${member.username}」移出群聊吗？`)
  if (!ok) return
  busyMemberId.value = member.user_id
  try {
    await imStore.removeGroupMember(conv.value.id, member.user_id)
    notifySuccess(`已移出 ${member.username}`)
  } catch (err) {
    notifyError(formatError(err, { action: '移出成员' }))
  } finally {
    busyMemberId.value = null
  }
}

async function handleLeave() {
  if (!conv.value?.id || myUid.value == null || busyDanger.value) return
  const ok = await confirmAction(
    isOwner.value
      ? `确定退出群聊「${conv.value.display_name}」吗？群主将自动转让给最早加入的成员；若无其他成员则自动解散。`
      : `确定退出群聊「${conv.value.display_name}」吗？`,
  )
  if (!ok) return
  busyDanger.value = true
  try {
    await imStore.removeGroupMember(conv.value.id, myUid.value)
    notifySuccess('已退出群聊')
    emit('close')
  } catch (err) {
    notifyError(formatError(err, { action: '退出群聊' }))
  } finally {
    busyDanger.value = false
  }
}

async function handleDissolve() {
  if (!conv.value?.id || busyDanger.value) return
  const ok = await confirmAction(`确定解散群聊「${conv.value.display_name}」吗？聊天记录与附件将被彻底清除，不可撤销。`)
  if (!ok) return
  busyDanger.value = true
  try {
    await imStore.dissolveGroup(conv.value.id)
    notifySuccess('群聊已解散')
    emit('close')
  } catch (err) {
    notifyError(formatError(err, { action: '解散群聊' }))
  } finally {
    busyDanger.value = false
  }
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="im-gm-dialog"
    closedby="any"
    :aria-labelledby="titleId"
    @close="handleDialogClose"
  >
    <div class="modal-header">
      <div class="im-gm-head">
        <h1 :id="titleId" class="modal-title">
          {{ isLibraryGroup ? '协作群信息' : '群聊与成员管理' }}
        </h1>
        <span v-if="isLibraryGroup" class="tag tag-primary tag-sm">知识库协作群</span>
        <span v-if="isArchived" class="tag tag-warning tag-sm">已归档</span>
      </div>
      <button type="button" class="modal-close" aria-label="关闭弹窗" @click="emit('close')">
        <AppIcon name="x" :size="16" />
      </button>
    </div>

    <div class="modal-body im-gm-body">
      <!-- 知识库协作群提示 -->
      <div v-if="isLibraryGroup" class="im-gm-lib-banner">
        <AppIcon name="bookOpen" :size="16" />
        <div class="im-gm-lib-text">
          <div class="im-gm-lib-name">绑定知识库：{{ conv?.display_name || conv?.name || '未知知识库' }}</div>
          <p class="field-hint">
            {{
              isArchived
                ? '对应知识库已被删除，本协作群已自动归档为只读历史记录。'
                : '群名称与成员由知识库协作关系实时同步，如需邀请或移除成员请前往知识库「协作与血缘」。'
            }}
          </p>
        </div>
      </div>

      <!-- 自建群群主改名 -->
      <form v-if="isCustomGroup && isOwner && !isArchived" class="im-gm-rename" @submit.prevent="handleRename">
        <label class="field-label" for="im-gm-name">群名称</label>
        <div class="im-gm-inline">
          <input
            id="im-gm-name"
            v-model="nameDraft"
            type="text"
            class="input-default"
            maxlength="40"
            required
          />
          <button
            type="submit"
            class="btn btn-primary btn-sm"
            :disabled="renaming || !nameDraft.trim() || nameDraft.trim() === conv?.name"
          >
            {{ renaming ? '保存中…' : '保存群名' }}
          </button>
        </div>
      </form>

      <!-- 自建群拉人 -->
      <section v-if="isCustomGroup && !isArchived" class="im-gm-section">
        <h2 class="im-gm-sec-title">邀请新成员</h2>
        <form class="im-gm-inline" @submit.prevent="handleSearchInvitees">
          <input
            v-model="inviteQuery"
            type="search"
            class="input-default"
            aria-label="搜索要邀请的用户名"
            placeholder="输入用户名搜索并邀请加入…"
          />
          <button type="submit" class="btn btn-secondary btn-sm" :disabled="searching">
            {{ searching ? '搜索中…' : '搜索' }}
          </button>
        </form>

        <div v-if="blockedUsers.length" class="im-gm-blocked" role="alert">
          <div class="im-gm-blocked-head">
            <AppIcon name="shield" :size="14" />
            <span>{{ inviteError }}</span>
          </div>
          <ul class="im-gm-list">
            <li v-for="bu in blockedUsers" :key="bu.user_id" class="im-gm-row">
              <span>{{ bu.username }}</span>
              <button
                type="button"
                class="btn btn-primary btn-sm"
                :disabled="Boolean(sentFriendIds[bu.user_id])"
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
        <p v-else-if="inviteError" class="field-error" role="alert">{{ inviteError }}</p>

        <ul v-if="searchResults.length" class="im-gm-list">
          <li v-for="u in searchResults" :key="u.user_id" class="im-gm-row">
            <div class="im-gm-user">
              <span>{{ u.username }}</span>
              <span v-if="u.is_friend" class="tag tag-success tag-sm">好友</span>
              <span v-if="!u.is_friend && !u.allow_stranger_group_invite" class="tag tag-warning tag-sm">
                仅好友拉群
              </span>
            </div>
            <span v-if="existingMemberIds.has(Number(u.user_id))" class="tag tag-sm">已在群中</span>
            <button
              v-else
              type="button"
              class="btn btn-primary-soft btn-sm"
              :disabled="invitingId === u.user_id"
              @click="handleInviteUser(u)"
            >
              {{ invitingId === u.user_id ? '邀请中…' : '邀请' }}
            </button>
          </li>
        </ul>
      </section>

      <!-- 成员列表 -->
      <section class="im-gm-section">
        <h2 class="im-gm-sec-title">群成员（{{ members.length }}）</h2>
        <ul class="im-gm-list">
          <li v-for="m in members" :key="m.user_id" class="im-gm-row">
            <div class="im-gm-user">
              <AppIcon name="user" :size="14" />
              <span class="im-gm-uname">{{ m.username }}</span>
              <span v-if="m.role === 'owner'" class="tag tag-primary tag-sm">群主</span>
              <span v-if="myUid != null && Number(m.user_id) === Number(myUid)" class="tag tag-sm">我</span>
              <span v-else-if="m.is_friend" class="tag tag-success tag-sm">好友</span>
            </div>
            <button
              v-if="isCustomGroup && isOwner && !isArchived && Number(m.user_id) !== Number(myUid)"
              type="button"
              class="btn btn-ghost btn-sm im-gm-danger"
              :disabled="busyMemberId === m.user_id"
              @click="handleKick(m)"
            >
              移出
            </button>
          </li>
        </ul>
      </section>
    </div>

    <div class="modal-footer im-gm-footer">
      <div v-if="isCustomGroup" class="im-gm-danger-group">
        <button
          type="button"
          class="btn btn-secondary btn-sm im-gm-danger"
          :disabled="busyDanger"
          @click="handleLeave"
        >
          <AppIcon name="logOut" :size="13" />
          <span>退出群聊</span>
        </button>
        <button
          v-if="isOwner"
          type="button"
          class="btn btn-danger btn-sm"
          :disabled="busyDanger"
          @click="handleDissolve"
        >
          <AppIcon name="trash" :size="13" />
          <span>解散群聊</span>
        </button>
      </div>
      <button type="button" class="btn btn-secondary btn-sm im-gm-close-btn" @click="emit('close')">关闭</button>
    </div>
  </dialog>
</template>

<style scoped>
.im-gm-dialog {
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

.im-gm-dialog[open] {
  display: flex;
  flex-direction: column;
}

.im-gm-dialog:modal {
  overscroll-behavior: contain;
}

.im-gm-dialog::backdrop {
  background: var(--color-bg-overlay);
  overflow: hidden;
  overscroll-behavior: contain;
}

.im-gm-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.im-gm-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.im-gm-lib-banner {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
  color: var(--color-primary);
}

.im-gm-lib-text {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.im-gm-lib-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.im-gm-rename,
.im-gm-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.im-gm-sec-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.im-gm-inline {
  display: flex;
  align-items: center;
  gap: 8px;
}

.im-gm-blocked {
  padding: 10px 12px;
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-md);
  background: var(--color-warning-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.im-gm-blocked-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 500;
}

.im-gm-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.im-gm-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 7px 10px;
  border: 1px solid var(--color-border-soft);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
  font-size: 13px;
}

.im-gm-user {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-wrap: wrap;
}

.im-gm-uname {
  font-weight: 500;
  color: var(--color-text-primary);
}

.im-gm-footer {
  justify-content: space-between;
}

.im-gm-close-btn {
  margin-left: auto;
}

.im-gm-danger-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.im-gm-danger {
  color: var(--color-danger);
}
</style>
