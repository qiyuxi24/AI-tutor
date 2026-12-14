<script setup>
/**
 * LibraryCollabModal.vue — 知识库多人协作与 Fork 血缘弹窗 + 独立「输入邀请码加入」小弹窗
 *
 * mode='manage'（默认）：
 *   - Tab 1「成员与邀请」：成员列表（改权 / 移除 / 成员主动退出）、用户名直接邀请、128-bit 邀请码（生成 / 复制 / 撤销）
 *   - Tab 2「血缘与贡献」：向上祖先链（含私有/已删降级快照）、向下公开派生、贡献者统计表
 * mode='join'：
 *   - 独立小弹窗：输入 128-bit 邀请码 → 领取并自动切入该知识库
 *
 * 严格使用原生 <dialog closedby="any"> + useModalDialog（Modern Web Guidance），图标全部走 AppIcon。
 */
import { computed, onUnmounted, reactive, ref, watch } from 'vue'
import {
  acceptLibraryInvite,
  addLibraryMember,
  createLibraryInvite,
  getLibraryLineage,
  listLibraryInvites,
  listLibraryMembers,
  removeLibraryMember,
  revokeLibraryInvite,
  updateLibraryMemberRole,
} from '../api/libraries.js'
import { useAuthStore } from '../stores/authStore.js'
import { useLibraryStore } from '../stores/libraryStore.js'
import { formatError } from '../utils/errorCodes.js'
import { confirmAction, notifyError, notifySuccess } from '../utils/feedback.js'
import { useModalDialog } from '../utils/useModalDialog.js'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  /** 'manage' | 'join' */
  mode: { type: String, default: 'manage' },
  library: { type: Object, default: null },
})

const emit = defineEmits(['close', 'joined', 'open-plaza-preview', 'open-library', 'left-library', 'open-im-group'])

const authStore = useAuthStore()
const libraryStore = useLibraryStore()
const dialogRef = ref(null)
const titleId = `lib-collab-title-${Math.random().toString(36).slice(2, 8)}`

const { handleDialogClose } = useModalDialog(
  dialogRef,
  () => props.visible,
  () => emit('close'),
)

const isJoinMode = computed(() => props.mode === 'join')
const targetLib = computed(() =>
  props.library?.id
    ? libraryStore.libraries.find((l) => l.id === props.library.id) || props.library
    : libraryStore.activeLibrary,
)
const isOwner = computed(() => targetLib.value?.my_role === 'owner')
const myUserId = computed(() => authStore.user?.id ?? null)

const activeTab = ref('members') // 'members' | 'lineage'

const COLD_LOADING_DELAY_MS = 150

// ─── 成员与邀请状态 ───
const showMembersLoading = ref(false)
const membersError = ref('')
const loadedMembersLibId = ref('')
const ownerInfo = ref(null)
const members = ref([])
const invites = ref([])
const inviteForm = reactive({ username: '', role: 'viewer' })
const invitingUser = ref(false)
const codeForm = reactive({ role: 'viewer', max_uses: 1, expires_hours: 168 })
const creatingCode = ref(false)
const busyMemberId = ref(null)
const revokingCode = ref('')

// ─── 血缘与贡献状态 ───
const showLineageLoading = ref(false)
const lineageError = ref('')
const loadedLineageLibId = ref('')
const lineage = ref(null)

// ─── 独立领码加入状态 ───
const joinCode = ref('')
const joining = ref(false)
const joinError = ref('')

const hasMembersData = computed(
  () => Boolean(targetLib.value?.id) && loadedMembersLibId.value === targetLib.value.id,
)
const hasLineageData = computed(
  () => Boolean(targetLib.value?.id) && loadedLineageLibId.value === targetLib.value.id && lineage.value !== null,
)

let membersSeq = 0
let lineageSeq = 0
let membersLoadingTimer = null
let lineageLoadingTimer = null

function clearMembersTimer() {
  if (membersLoadingTimer != null) {
    clearTimeout(membersLoadingTimer)
    membersLoadingTimer = null
  }
}

function clearLineageTimer() {
  if (lineageLoadingTimer != null) {
    clearTimeout(lineageLoadingTimer)
    lineageLoadingTimer = null
  }
}

function resetMembersState() {
  loadedMembersLibId.value = ''
  ownerInfo.value = null
  members.value = []
  invites.value = []
  membersError.value = ''
  showMembersLoading.value = false
}

function resetLineageState() {
  loadedLineageLibId.value = ''
  lineage.value = null
  lineageError.value = ''
  showLineageLoading.value = false
}

const ROLE_LABELS = {
  owner: '所有者',
  editor: '编辑者',
  viewer: '只读成员',
  former: '历史贡献者',
}

async function loadMembersAndInvites() {
  const libId = targetLib.value?.id
  if (!libId) return
  const seq = ++membersSeq
  const isCold = loadedMembersLibId.value !== libId
  clearMembersTimer()
  if (isCold) {
    resetMembersState()
    membersLoadingTimer = setTimeout(() => {
      if (seq === membersSeq && loadedMembersLibId.value !== libId) {
        showMembersLoading.value = true
      }
    }, COLD_LOADING_DELAY_MS)
  } else {
    showMembersLoading.value = false
  }
  membersError.value = ''
  try {
    const reqs = [listLibraryMembers(libId)]
    if (isOwner.value) reqs.push(listLibraryInvites(libId))
    const [mRes, iRes] = await Promise.all(reqs)
    if (seq !== membersSeq) return
    ownerInfo.value = mRes.data?.owner || null
    members.value = Array.isArray(mRes.data?.members) ? mRes.data.members : []
    invites.value = iRes ? (Array.isArray(iRes.data?.invites) ? iRes.data.invites : []) : []
    loadedMembersLibId.value = libId
  } catch (e) {
    if (seq !== membersSeq) return
    const msg = formatError(e, { action: '加载成员列表' })
    if (loadedMembersLibId.value !== libId) {
      membersError.value = msg
    } else {
      notifyError(msg)
    }
  } finally {
    if (seq === membersSeq) {
      clearMembersTimer()
      showMembersLoading.value = false
    }
  }
}

async function loadLineage() {
  const libId = targetLib.value?.id
  if (!libId) return
  const seq = ++lineageSeq
  const isCold = loadedLineageLibId.value !== libId || lineage.value === null
  clearLineageTimer()
  if (isCold) {
    resetLineageState()
    lineageLoadingTimer = setTimeout(() => {
      if (seq === lineageSeq && loadedLineageLibId.value !== libId) {
        showLineageLoading.value = true
      }
    }, COLD_LOADING_DELAY_MS)
  } else {
    showLineageLoading.value = false
  }
  lineageError.value = ''
  try {
    const { data } = await getLibraryLineage(libId)
    if (seq !== lineageSeq) return
    lineage.value = data || null
    loadedLineageLibId.value = libId
  } catch (e) {
    if (seq !== lineageSeq) return
    const msg = formatError(e, { action: '加载血缘与贡献统计' })
    if (loadedLineageLibId.value !== libId) {
      lineageError.value = msg
    } else {
      notifyError(msg)
    }
  } finally {
    if (seq === lineageSeq) {
      clearLineageTimer()
      showLineageLoading.value = false
    }
  }
}

watch(
  [() => props.visible, () => props.mode, () => targetLib.value?.id],
  ([vis, _mode, libId], prev) => {
    const prevLibId = prev?.[2]
    if (!vis) {
      membersSeq += 1
      lineageSeq += 1
      clearMembersTimer()
      clearLineageTimer()
      showMembersLoading.value = false
      showLineageLoading.value = false
      return
    }
    if (isJoinMode.value) {
      membersSeq += 1
      lineageSeq += 1
      clearMembersTimer()
      clearLineageTimer()
      showMembersLoading.value = false
      showLineageLoading.value = false
      joinCode.value = ''
      joinError.value = ''
      return
    }
    if (prevLibId !== undefined && prevLibId !== libId) {
      membersSeq += 1
      lineageSeq += 1
      clearMembersTimer()
      clearLineageTimer()
    }
    if (loadedMembersLibId.value && loadedMembersLibId.value !== libId) {
      resetMembersState()
    }
    if (loadedLineageLibId.value && loadedLineageLibId.value !== libId) {
      resetLineageState()
    }
    inviteForm.username = ''
    inviteForm.role = 'viewer'
    if (activeTab.value !== 'members') {
      activeTab.value = 'members'
    } else {
      loadMembersAndInvites()
    }
  },
  { immediate: true },
)

watch(activeTab, (tab) => {
  if (!props.visible || isJoinMode.value) return
  if (tab === 'lineage') loadLineage()
  else loadMembersAndInvites()
})

onUnmounted(() => {
  membersSeq += 1
  lineageSeq += 1
  clearMembersTimer()
  clearLineageTimer()
})

async function handleAddMember() {
  const username = inviteForm.username.trim()
  if (!username || !targetLib.value?.id || invitingUser.value) return
  invitingUser.value = true
  try {
    await addLibraryMember(targetLib.value.id, { username, role: inviteForm.role })
    inviteForm.username = ''
    notifySuccess(`已添加协作者 ${username}`)
    await Promise.all([loadMembersAndInvites(), libraryStore.fetchLibraries().catch(() => {})])
  } catch (e) {
    notifyError(formatError(e, { action: '邀请成员' }))
  } finally {
    invitingUser.value = false
  }
}

async function handleRoleChange(member, nextRole) {
  if (!targetLib.value?.id || !member || member.role === nextRole) return
  busyMemberId.value = member.user_id
  try {
    await updateLibraryMemberRole(targetLib.value.id, member.user_id, nextRole)
    member.role = nextRole
    notifySuccess(`已将 ${member.username} 调整为「${ROLE_LABELS[nextRole] || nextRole}」`)
  } catch (e) {
    notifyError(formatError(e, { action: '修改角色' }))
    loadMembersAndInvites()
  } finally {
    busyMemberId.value = null
  }
}

async function handleRemoveOrLeave(member) {
  if (!targetLib.value?.id || !member) return
  const leftId = targetLib.value.id
  const leftName = targetLib.value.name
  const isSelf = myUserId.value != null && Number(member.user_id) === Number(myUserId.value)
  const msg = isSelf
    ? `确定退出协作知识库「${leftName}」吗？退出后需重新受邀才能访问。`
    : `确定将成员「${member.username}」移出知识库吗？`
  const ok = await confirmAction(msg)
  if (!ok) return

  busyMemberId.value = member.user_id
  try {
    await removeLibraryMember(leftId, member.user_id)
    if (isSelf) {
      await libraryStore.fetchLibraries()
      notifySuccess(`已退出「${leftName}」`)
      emit('left-library', leftId)
      emit('close')
    } else {
      notifySuccess(`已移除成员 ${member.username}`)
      await Promise.all([loadMembersAndInvites(), libraryStore.fetchLibraries().catch(() => {})])
    }
  } catch (e) {
    notifyError(formatError(e, { action: isSelf ? '退出协作' : '移除成员' }))
  } finally {
    busyMemberId.value = null
  }
}

async function handleCreateInvite() {
  if (!targetLib.value?.id || creatingCode.value) return
  creatingCode.value = true
  try {
    const { data } = await createLibraryInvite(targetLib.value.id, {
      role: codeForm.role,
      max_uses: Number(codeForm.max_uses) || 0,
      expires_hours: Number(codeForm.expires_hours) || 168,
    })
    if (data) invites.value = [data, ...invites.value]
    notifySuccess('已生成邀请码')
  } catch (e) {
    notifyError(formatError(e, { action: '生成邀请码' }))
  } finally {
    creatingCode.value = false
  }
}

async function copyInviteCode(code) {
  try {
    await navigator.clipboard.writeText(code)
    notifySuccess('邀请码已复制到剪贴板')
  } catch {
    notifyError('复制失败，请手动选中复制')
  }
}

async function handleRevokeInvite(code) {
  if (!targetLib.value?.id || revokingCode.value) return
  const ok = await confirmAction(`确定撤销邀请码「${code}」吗？撤销后将立即失效。`)
  if (!ok) return
  revokingCode.value = code
  try {
    await revokeLibraryInvite(targetLib.value.id, code)
    invites.value = invites.value.filter((i) => i.code !== code)
    notifySuccess('已撤销邀请码')
  } catch (e) {
    notifyError(formatError(e, { action: '撤销邀请码' }))
  } finally {
    revokingCode.value = ''
  }
}

async function handleAcceptJoin() {
  const code = joinCode.value.trim()
  if (!code || joining.value) return
  joining.value = true
  joinError.value = ''
  try {
    const { data } = await acceptLibraryInvite(code)
    await libraryStore.fetchLibraries()
    const joinedLib = data?.library
    if (joinedLib?.id) {
      await libraryStore.switchLibrary(joinedLib.id, { force: true })
    }
    notifySuccess(`已加入知识库「${joinedLib?.name || ''}」`)
    emit('joined', joinedLib)
    emit('close')
  } catch (e) {
    joinError.value = formatError(e, { action: '领取邀请码' })
  } finally {
    joining.value = false
  }
}

function isAccessibleInMyLibraries(libId) {
  if (!libId) return false
  return libraryStore.libraries.some((l) => l.id === libId)
}

async function handleOpenMyLibrary(libId) {
  if (!libId) return
  const switched = await libraryStore.switchLibrary(libId)
  if (switched === false) return
  emit('open-library', libId)
  emit('close')
}

function formatDate(iso) {
  if (!iso) return ''
  try {
    return new Date(iso).toLocaleDateString()
  } catch {
    return iso
  }
}
</script>

<template>
  <dialog
    ref="dialogRef"
    class="lc-dialog"
    :class="{ 'lc-dialog--join': isJoinMode }"
    closedby="any"
    :aria-labelledby="titleId"
    @close="handleDialogClose"
  >
    <!-- 模式 A：独立「输入邀请码加入」小弹窗 -->
    <template v-if="isJoinMode">
      <div class="modal-header">
        <h1 :id="titleId" class="modal-title">输入邀请码加入知识库</h1>
        <button type="button" class="modal-close" aria-label="关闭弹窗" @click="emit('close')">
          <AppIcon name="x" :size="16" />
        </button>
      </div>
      <form class="lc-join-form" @submit.prevent="handleAcceptJoin">
        <div class="modal-body lc-join-body">
          <div class="field">
            <label class="field-label" for="lc-invite-code">邀请码</label>
            <input
              id="lc-invite-code"
              v-model="joinCode"
              type="text"
              class="input-default lc-mono"
              placeholder="粘贴以 inv_ 开头的 128-bit 邀请码"
              autofocus
              required
            />
            <span class="field-hint">向知识库所有者索取邀请码，加入后自动切换到该协作库。</span>
          </div>
          <p v-if="joinError" class="field-error" role="alert">{{ joinError }}</p>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-secondary btn-sm" @click="emit('close')">取消</button>
          <button type="submit" class="btn btn-primary btn-sm" :disabled="joining || !joinCode.trim()">
            {{ joining ? '加入中…' : '加入知识库' }}
          </button>
        </div>
      </form>
    </template>

    <!-- 模式 B：协作与血缘双 Tab 主弹窗 -->
    <template v-else>
      <div class="modal-header">
        <div class="lc-head-info">
          <h1 :id="titleId" class="modal-title">协作与血缘 · {{ targetLib?.name || '' }}</h1>
        </div>
        <button type="button" class="modal-close" aria-label="关闭弹窗" @click="emit('close')">
          <AppIcon name="x" :size="16" />
        </button>
      </div>

      <div class="lc-tabs" role="tablist" aria-label="协作与血缘">
        <button
          type="button"
          role="tab"
          class="lc-tab"
          :class="{ active: activeTab === 'members' }"
          :aria-selected="activeTab === 'members'"
          @click="activeTab = 'members'"
        >
          <AppIcon name="users" :size="14" />
          <span>成员与邀请</span>
        </button>
        <button
          type="button"
          role="tab"
          class="lc-tab"
          :class="{ active: activeTab === 'lineage' }"
          :aria-selected="activeTab === 'lineage'"
          @click="activeTab = 'lineage'"
        >
          <AppIcon name="gitBranch" :size="14" />
          <span>血缘与贡献</span>
        </button>
      </div>

      <div class="modal-body lc-body">
        <!-- Tab 1：成员与邀请 -->
        <div v-if="activeTab === 'members'" role="tabpanel" class="lc-pane">
          <div v-if="!hasMembersData && showMembersLoading" class="lc-state" role="status">正在加载成员与邀请…</div>
          <div v-else-if="!hasMembersData && membersError" class="lc-state lc-state--error" role="alert">
            <span>{{ membersError }}</span>
            <button type="button" class="btn btn-secondary btn-sm" @click="loadMembersAndInvites">重试</button>
          </div>
          <div v-else-if="!hasMembersData" class="lc-state lc-state--pending" aria-hidden="true"></div>
          <template v-else>
            <!-- 所有者邀请表单 -->
            <form v-if="isOwner" class="lc-inline-form" @submit.prevent="handleAddMember">
              <input
                v-model="inviteForm.username"
                type="text"
                class="input-default lc-grow"
                aria-label="被邀请用户名"
                placeholder="输入用户名直接添加协作者…"
              />
              <select v-model="inviteForm.role" class="input-default lc-role-select" aria-label="协作者权限">
                <option value="viewer">只读成员</option>
                <option value="editor">编辑者</option>
              </select>
              <button
                type="submit"
                class="btn btn-primary btn-sm"
                :disabled="invitingUser || !inviteForm.username.trim()"
              >
                <AppIcon name="plus" :size="13" />
                <span>{{ invitingUser ? '添加中…' : '邀请' }}</span>
              </button>
            </form>

            <!-- 成员列表 -->
            <section class="lc-block">
              <div class="lc-block-head">
                <h2 class="lc-block-title">成员列表（{{ (ownerInfo ? 1 : 0) + members.length }}）</h2>
                <button
                  v-if="targetLib?.id"
                  type="button"
                  class="btn btn-primary-soft btn-sm"
                  @click="emit('open-im-group', targetLib.id)"
                >
                  <AppIcon name="messagesSquare" :size="13" />
                  <span>进入协作群聊</span>
                </button>
              </div>
              <ul class="lc-list">
                <li v-if="ownerInfo" class="lc-row">
                  <div class="lc-row-main">
                    <AppIcon name="user" :size="14" />
                    <span class="lc-username">{{ ownerInfo.username }}</span>
                    <span class="tag tag-primary tag-sm">所有者</span>
                  </div>
                </li>
                <li v-for="m in members" :key="m.user_id" class="lc-row">
                  <div class="lc-row-main">
                    <AppIcon name="user" :size="14" />
                    <span class="lc-username">{{ m.username }}</span>
                    <span v-if="!isOwner" class="tag tag-sm">{{ ROLE_LABELS[m.role] || m.role }}</span>
                  </div>
                  <div class="lc-row-actions">
                    <template v-if="isOwner">
                      <select
                        :value="m.role"
                        class="input-default lc-role-select lc-role-select--sm"
                        :disabled="busyMemberId === m.user_id"
                        :aria-label="`修改 ${m.username} 权限`"
                        @change="handleRoleChange(m, $event.target.value)"
                      >
                        <option value="viewer">只读成员</option>
                        <option value="editor">编辑者</option>
                      </select>
                      <button
                        type="button"
                        class="btn btn-ghost btn-sm lc-danger-btn"
                        :disabled="busyMemberId === m.user_id"
                        @click="handleRemoveOrLeave(m)"
                      >
                        移除
                      </button>
                    </template>
                    <button
                      v-else-if="myUserId != null && Number(m.user_id) === Number(myUserId)"
                      type="button"
                      class="btn btn-secondary btn-sm lc-danger-btn"
                      :disabled="busyMemberId === m.user_id"
                      @click="handleRemoveOrLeave(m)"
                    >
                      <AppIcon name="logOut" :size="13" />
                      <span>退出协作</span>
                    </button>
                  </div>
                </li>
              </ul>
              <p v-if="!members.length" class="field-hint">当前还没有其他协作成员。</p>
            </section>

            <!-- 邀请码管理（仅所有者） -->
            <section v-if="isOwner" class="lc-block">
              <div class="lc-block-head">
                <h2 class="lc-block-title">邀请码（128-bit）</h2>
                <div class="lc-code-creator">
                  <select v-model="codeForm.role" class="input-default lc-role-select lc-role-select--sm" aria-label="邀请码权限">
                    <option value="viewer">只读</option>
                    <option value="editor">编辑</option>
                  </select>
                  <select v-model.number="codeForm.max_uses" class="input-default lc-role-select lc-role-select--sm" aria-label="可用次数">
                    <option :value="1">1 次</option>
                    <option :value="5">5 次</option>
                    <option :value="20">20 次</option>
                    <option :value="0">不限次</option>
                  </select>
                  <select v-model.number="codeForm.expires_hours" class="input-default lc-role-select lc-role-select--sm" aria-label="有效期">
                    <option :value="24">24 小时</option>
                    <option :value="168">7 天</option>
                    <option :value="720">30 天</option>
                  </select>
                  <button
                    type="button"
                    class="btn btn-primary-soft btn-sm"
                    :disabled="creatingCode"
                    @click="handleCreateInvite"
                  >
                    {{ creatingCode ? '生成中…' : '生成邀请码' }}
                  </button>
                </div>
              </div>

              <ul v-if="invites.length" class="lc-list">
                <li v-for="inv in invites" :key="inv.code" class="lc-row">
                  <div class="lc-invite-main">
                    <code class="lc-code">{{ inv.code }}</code>
                    <div class="lc-invite-meta">
                      <span class="tag tag-sm">{{ ROLE_LABELS[inv.role] || inv.role }}</span>
                      <span>
                        已用 {{ inv.used_count }} / {{ inv.max_uses === 0 ? '∞' : inv.max_uses }}
                      </span>
                      <span v-if="inv.is_expired" class="tag tag-danger tag-sm">已过期</span>
                      <span v-else-if="inv.expires_at">有效期至 {{ formatDate(inv.expires_at) }}</span>
                    </div>
                  </div>
                  <div class="lc-row-actions">
                    <button
                      type="button"
                      class="btn btn-secondary btn-sm"
                      @click="copyInviteCode(inv.code)"
                    >
                      <AppIcon name="copy" :size="12" />
                      <span>复制</span>
                    </button>
                    <button
                      type="button"
                      class="btn btn-ghost btn-sm lc-danger-btn"
                      :disabled="revokingCode === inv.code"
                      @click="handleRevokeInvite(inv.code)"
                    >
                      撤销
                    </button>
                  </div>
                </li>
              </ul>
              <p v-else class="field-hint">暂未生成有效邀请码。</p>
            </section>
          </template>
        </div>

        <!-- Tab 2：血缘与贡献 -->
        <div v-else role="tabpanel" class="lc-pane">
          <div v-if="!hasLineageData && showLineageLoading" class="lc-state" role="status">正在加载血缘与贡献统计…</div>
          <div v-else-if="!hasLineageData && lineageError" class="lc-state lc-state--error" role="alert">
            <span>{{ lineageError }}</span>
            <button type="button" class="btn btn-secondary btn-sm" @click="loadLineage">重试</button>
          </div>
          <div v-else-if="!hasLineageData" class="lc-state lc-state--pending" aria-hidden="true"></div>
          <template v-else-if="lineage">
            <!-- 上游祖先链 -->
            <section class="lc-block">
              <h2 class="lc-block-title">上游 Fork 血缘链</h2>
              <ol v-if="lineage.ancestors?.length" class="lc-ancestors">
                <li v-for="anc in lineage.ancestors" :key="`${anc.depth}-${anc.library_id}`" class="lc-row">
                  <div class="lc-row-main">
                    <span class="tag tag-plain tag-sm">L{{ anc.depth }}</span>
                    <span class="lc-username">{{ anc.name || '未命名源库' }}</span>
                    <span v-if="anc.owner_username" class="field-hint">@{{ anc.owner_username }}</span>
                    <span v-if="!anc.accessible" class="tag tag-warning tag-sm">
                      私有或已删（静态快照）
                    </span>
                  </div>
                  <template v-if="anc.accessible">
                    <button
                      v-if="isAccessibleInMyLibraries(anc.library_id)"
                      type="button"
                      class="btn btn-ghost btn-sm"
                      @click="handleOpenMyLibrary(anc.library_id)"
                    >
                      打开
                    </button>
                    <button
                      v-else
                      type="button"
                      class="btn btn-ghost btn-sm"
                      @click="emit('open-plaza-preview', anc.library_id)"
                    >
                      预览
                    </button>
                  </template>
                </li>
              </ol>
              <p v-else class="field-hint">原创知识库（无上游 Fork 来源）。</p>
            </section>

            <!-- 向下公开派生 -->
            <section class="lc-block">
              <h2 class="lc-block-title">
                公开派生库（共被 Fork {{ lineage.fork_count ?? 0 }} 次，公开 {{ lineage.public_forks?.length || 0 }} 个）
              </h2>
              <ul v-if="lineage.public_forks?.length" class="lc-list">
                <li v-for="f in lineage.public_forks" :key="f.library_id" class="lc-row">
                  <div class="lc-row-main">
                    <AppIcon name="gitFork" :size="13" />
                    <span class="lc-username">{{ f.name }}</span>
                    <span class="field-hint">@{{ f.owner_username }}</span>
                    <span class="tag tag-sm">{{ f.fork_count }} Fork</span>
                  </div>
                  <button
                    v-if="isAccessibleInMyLibraries(f.library_id)"
                    type="button"
                    class="btn btn-ghost btn-sm"
                    @click="handleOpenMyLibrary(f.library_id)"
                  >
                    打开
                  </button>
                  <button
                    v-else
                    type="button"
                    class="btn btn-ghost btn-sm"
                    @click="emit('open-plaza-preview', f.library_id)"
                  >
                    预览
                  </button>
                </li>
              </ul>
              <p v-else class="field-hint">暂无公开的下游派生库。</p>
            </section>

            <!-- 贡献者统计表 -->
            <section class="lc-block">
              <h2 class="lc-block-title">贡献者节点统计</h2>
              <table v-if="lineage.contributors?.length" class="lc-table">
                <thead>
                  <tr>
                    <th>成员</th>
                    <th>角色</th>
                    <th class="num">创建节点</th>
                    <th class="num">最近更新</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(c, idx) in lineage.contributors" :key="c.user_id ?? `deleted-${idx}`">
                    <td>{{ c.username }}</td>
                    <td><span class="tag tag-sm">{{ ROLE_LABELS[c.role] || c.role }}</span></td>
                    <td class="num">{{ c.created_nodes }}</td>
                    <td class="num">{{ c.last_updated_nodes }}</td>
                  </tr>
                </tbody>
              </table>
              <p v-else class="field-hint">暂无节点贡献统计。</p>
            </section>
          </template>
        </div>
      </div>

      <div class="modal-footer">
        <button type="button" class="btn btn-secondary btn-sm" @click="emit('close')">关闭</button>
      </div>
    </template>
  </dialog>
</template>

<style scoped>
.lc-dialog {
  margin: auto;
  padding: 0;
  width: min(680px, 94vw);
  max-height: 86vh;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  box-shadow: var(--shadow-popup);
  overflow: hidden;
}

.lc-dialog--join {
  width: min(440px, 92vw);
}

.lc-dialog[open] {
  display: flex;
  flex-direction: column;
}

.lc-dialog:modal {
  overscroll-behavior: contain;
}

.lc-dialog::backdrop {
  background: var(--color-bg-overlay);
  overflow: hidden;
  overscroll-behavior: contain;
}

.lc-head-info {
  min-width: 0;
  flex: 1 1 auto;
}

.lc-tabs {
  display: flex;
  gap: 6px;
  padding: 8px 24px;
  border-bottom: 1px solid var(--color-border-default);
  background: var(--color-bg-page);
  flex-shrink: 0;
}

.lc-tab {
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

.lc-tab:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-primary);
}

.lc-tab.active {
  background: var(--color-primary-soft);
  color: var(--color-primary);
}

.lc-body,
.lc-join-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.lc-body {
  min-height: 320px;
}

.lc-state--pending {
  min-height: 120px;
}

.lc-join-form {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.lc-pane {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.lc-state {
  padding: 28px 16px;
  text-align: center;
  color: var(--color-text-placeholder);
  font-size: 13px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.lc-state--error {
  color: var(--color-danger);
}

.lc-inline-form {
  display: flex;
  align-items: center;
  gap: 8px;
}

.lc-grow {
  flex: 1 1 auto;
}

.lc-role-select {
  width: auto;
  flex-shrink: 0;
}

.lc-role-select--sm {
  padding: 4px 8px;
  font-size: 12px;
}

.lc-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.lc-block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.lc-block-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.lc-code-creator {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.lc-list,
.lc-ancestors {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.lc-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-page);
}

.lc-row-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: wrap;
}

.lc-username {
  font-size: 13px;
  font-weight: 500;
  color: var(--color-text-primary);
}

.lc-row-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.lc-danger-btn {
  color: var(--color-danger);
}

.lc-invite-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.lc-code,
.lc-mono {
  font-family: var(--font-mono);
  font-size: 12px;
}

.lc-code {
  color: var(--color-text-primary);
  word-break: break-all;
}

.lc-invite-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 11px;
  color: var(--color-text-placeholder);
}

.lc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.lc-table th,
.lc-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--color-border-soft);
  text-align: left;
}

.lc-table th {
  font-size: 12px;
  font-weight: 600;
  color: var(--color-text-secondary);
  background: var(--color-bg-page);
}

.lc-table th.num,
.lc-table td.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
</style>
