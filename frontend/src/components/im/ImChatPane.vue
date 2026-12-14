<script setup>
/**
 * ImChatPane.vue — 即时通讯聊天主区（消息流 + 5 类消息 + 引用/撤回 + @选人 + 原生 <dialog> 灯箱）
 *
 * 安全与体验约定：
 *   - 全部用户/消息文本均采用 Vue 模板 {{ }} 渲染，严禁 v-html。
 *   - 图片统一经 imStore.getAttachmentObjectUrl() 走 Bearer Blob 60-LRU 缓存加载；
 *     文件下载经 imStore.downloadAttachment() 强制 application/octet-stream + <a download>。
 *   - 归档会话（archived=true）展示只读横条并禁用发送与撤回。
 */
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { extractPrivacyBlockedUsers } from '../../api/im.js'
import { useImStore } from '../../stores/imStore.js'
import { formatError } from '../../utils/errorCodes.js'
import { confirmAction, notifyError, notifySuccess } from '../../utils/feedback.js'
import { splitDisplaySubjects } from '../../utils/librarySubjects.js'
import { useModalDialog } from '../../utils/useModalDialog.js'
import AppIcon from '../AppIcon.vue'

const emit = defineEmits([
  'open-group-manage',
  'open-share-card',
  'open-library-card',
  'open-node-card',
  'create-conversation',
])

const imStore = useImStore()

const RECALL_WINDOW_MS = 120 * 1000
const MAX_EAGER_IMAGE_PREFETCH = 30
const IMAGE_ACCEPT = '.png,.jpg,.jpeg,.webp,.gif'
const FILE_ACCEPT =
  '.pdf,.txt,.md,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.csv,.json,.zip,.py,.ts,.java,.kt,.c,.cpp,.h'

const scrollEl = ref(null)
const textareaEl = ref(null)
const imageInputEl = ref(null)
const fileInputEl = ref(null)

const draftText = ref('')
const sending = ref(false)
const uploading = ref(false)
const replyingTo = ref(null)

// 群内 @成员 选中集合与浮层状态
const selectedMentions = ref([]) // [{ user_id, username }]
const mentionAll = ref(false)
const mentionOpen = ref(false)
const mentionQuery = ref('')
const mentionActiveIdx = ref(0)
const mentionTriggerPos = ref(-1)

// 发送遇 403 [E-IM-003] 陌生人拦截的友好恢复态
const sendBlocked = reactive({
  message: '',
  users: [],
  sentIds: {},
})

// 图片加载失败或未预取状态（避免永久停留在「图片加载中…」与 >60 图 LRU 抖动）
const failedImageIds = ref({})
const loadingImageIds = ref({})

// 图片预览灯箱（原生 <dialog closedby="any">）
const lightboxDialogRef = ref(null)
const lightboxVisible = ref(false)
const lightboxItem = ref(null) // { attachmentId, filename, url }
const lightboxTitleId = `im-lb-title-${Math.random().toString(36).slice(2, 8)}`
const { handleDialogClose: handleLightboxClose } = useModalDialog(
  lightboxDialogRef,
  () => lightboxVisible.value,
  () => {
    lightboxVisible.value = false
    lightboxItem.value = null
  },
)

const conv = computed(() => imStore.activeConversation)
const messages = computed(() => imStore.activeMessages)
const members = computed(() => imStore.activeMembers)
const myUid = computed(() => imStore.currentUserId)
const isGroupConv = computed(() => conv.value?.type === 'group' || conv.value?.type === 'library_group')
const isArchived = computed(() => Boolean(conv.value?.archived))

const mentionCandidates = computed(() => {
  if (!isGroupConv.value) return []
  const kw = mentionQuery.value.trim().toLowerCase()
  const list = []
  if (!kw || '所有人'.includes(kw) || 'all'.includes(kw)) {
    list.push({ key: '__all__', isAll: true, user_id: null, username: '所有人' })
  }
  for (const m of members.value) {
    if (myUid.value != null && Number(m.user_id) === Number(myUid.value)) continue
    if (!kw || String(m.username || '').toLowerCase().includes(kw)) {
      list.push({ key: String(m.user_id), isAll: false, user_id: m.user_id, username: m.username })
    }
  }
  return list
})

function isMine(msg) {
  return myUid.value != null && Number(msg?.sender_id) === Number(myUid.value)
}

function isMentionedMe(msg) {
  if (!msg || msg.is_recalled || isMine(msg)) return false
  if (msg.mention_all) return true
  if (myUid.value == null) return false
  return (msg.mention_user_ids || []).some((id) => Number(id) === Number(myUid.value))
}

function canRecall(msg) {
  if (!msg || msg.is_recalled || isArchived.value) return false
  if (isGroupConv.value && conv.value?.my_role === 'owner') return true
  if (!isMine(msg)) return false
  const ts = Date.parse(msg.created_at || '')
  if (!Number.isFinite(ts)) return true
  return Date.now() - ts <= RECALL_WINDOW_MS
}

function recallLabel(msg) {
  if (myUid.value != null && Number(msg.recalled_by) === Number(myUid.value)) {
    return '你撤回了一条消息'
  }
  return `${msg.recalled_by_name || '成员'} 撤回了一条消息`
}

function formatMsgTime(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  const now = new Date()
  if (d.toDateString() === now.toDateString()) return `${hh}:${mm}`
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`
}

function formatBytes(bytes) {
  const n = Number(bytes) || 0
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(2)} MB`
}

function previewForReply(msg) {
  if (!msg) return ''
  if (msg.msg_type === 'text') return String(msg.content || '').slice(0, 60)
  if (msg.msg_type === 'image') return '[图片]'
  if (msg.msg_type === 'file') return `[文件] ${msg.payload?.filename || ''}`.trim()
  if (msg.msg_type === 'library_card') return `[知识库] ${msg.payload?.name || ''}`.trim()
  if (msg.msg_type === 'node_card') return `[知识点] ${msg.payload?.node_name || ''}`.trim()
  return ''
}

function attachmentIdOf(msg) {
  return msg?.attachment_id || msg?.payload?.attachment_id || ''
}

function libraryCardSubjects(payload) {
  return splitDisplaySubjects(payload, 3)
}

function loadImageAttachment(attId) {
  if (!attId || imStore.objectUrls[attId] || loadingImageIds.value[attId]) return
  loadingImageIds.value = { ...loadingImageIds.value, [attId]: true }
  if (failedImageIds.value[attId]) {
    const nextFail = { ...failedImageIds.value }
    delete nextFail[attId]
    failedImageIds.value = nextFail
  }
  imStore
    .getAttachmentObjectUrl(attId)
    .catch(() => {
      failedImageIds.value = { ...failedImageIds.value, [attId]: true }
    })
    .finally(() => {
      const nextLoad = { ...loadingImageIds.value }
      delete nextLoad[attId]
      loadingImageIds.value = nextLoad
    })
}

function ensureImagesLoaded(list) {
  // 仅对最新 30 张图片消息做自动预取，避免历史消息超过 60 张时触发 LRU 抖动
  const imageAttIds = []
  for (let i = (list || []).length - 1; i >= 0 && imageAttIds.length < MAX_EAGER_IMAGE_PREFETCH; i -= 1) {
    const m = list[i]
    if (m.is_recalled || m.msg_type !== 'image') continue
    const attId = attachmentIdOf(m)
    if (attId) imageAttIds.push(attId)
  }
  for (const attId of imageAttIds) {
    if (!imStore.objectUrls[attId] && !failedImageIds.value[attId] && !loadingImageIds.value[attId]) {
      loadImageAttachment(attId)
    }
  }
}

async function scrollToBottom() {
  await nextTick()
  const el = scrollEl.value
  if (el) el.scrollTop = el.scrollHeight
}

// 切换会话时重置编辑态并滚底
watch(
  () => conv.value?.id,
  () => {
    draftText.value = ''
    replyingTo.value = null
    selectedMentions.value = []
    mentionAll.value = false
    mentionOpen.value = false
    mentionQuery.value = ''
    sendBlocked.message = ''
    sendBlocked.users = []
    sendBlocked.sentIds = {}
    failedImageIds.value = {}
    loadingImageIds.value = {}
    scrollToBottom()
  },
)

// 监听消息列表变化：加载图片 blob + 新消息平滑滚底
watch(
  () => messages.value,
  (list, prev) => {
    ensureImagesLoaded(list)
    const prevLast = prev?.[prev.length - 1]?.id
    const nextLast = list?.[list.length - 1]?.id
    if (nextLast && nextLast !== prevLast) {
      const el = scrollEl.value
      const nearBottom = !el || el.scrollHeight - el.scrollTop - el.clientHeight < 140
      if (nearBottom) scrollToBottom()
    }
  },
  { immediate: true },
)

async function handleLoadOlder() {
  if (!conv.value?.id) return
  const el = scrollEl.value
  const prevHeight = el ? el.scrollHeight : 0
  try {
    await imStore.loadOlderMessages(conv.value.id)
    await nextTick()
    if (el) {
      el.scrollTop = Math.max(0, el.scrollHeight - prevHeight)
    }
  } catch (err) {
    notifyError(formatError(err, { action: '加载更早消息' }))
  }
}

function startReply(msg) {
  if (isArchived.value || msg?.is_recalled) return
  replyingTo.value = msg
  textareaEl.value?.focus()
}

async function handleRecall(msg) {
  if (!msg?.id || !canRecall(msg)) return
  const ok = await confirmAction('确定撤回这条消息吗？')
  if (!ok) return
  try {
    await imStore.recallMessage(msg.id)
  } catch (err) {
    notifyError(formatError(err, { action: '撤回消息' }))
  }
}

async function openLightbox(msg) {
  const attId = attachmentIdOf(msg)
  if (!attId) return
  let url = imStore.objectUrls[attId] || ''
  if (!url) {
    try {
      url = await imStore.getAttachmentObjectUrl(attId)
    } catch (err) {
      notifyError(formatError(err, { action: '加载图片' }))
      return
    }
  }
  lightboxItem.value = {
    attachmentId: attId,
    filename: msg.payload?.filename || 'image.png',
    url,
  }
  lightboxVisible.value = true
}

async function handleDownloadFile(attId, filename) {
  if (!attId) return
  try {
    await imStore.downloadAttachment(attId, filename || 'download')
  } catch (err) {
    notifyError(formatError(err, { action: '下载附件' }))
  }
}

// ─── @ 成员浮层选择器 ───
function openMentionPickerFromToolbar() {
  if (!isGroupConv.value || isArchived.value) return
  if (mentionOpen.value) {
    mentionOpen.value = false
    return
  }
  mentionQuery.value = ''
  mentionActiveIdx.value = 0
  mentionTriggerPos.value = -1
  mentionOpen.value = true
}

function handleTextInput(e) {
  if (!isGroupConv.value) return
  const val = e.target.value
  const caret = e.target.selectionStart ?? val.length
  const prefix = val.slice(0, caret)
  const atIdx = prefix.lastIndexOf('@')
  if (atIdx >= 0) {
    const afterAt = prefix.slice(atIdx + 1)
    if (!/\s/.test(afterAt) && afterAt.length <= 32) {
      mentionTriggerPos.value = atIdx
      mentionQuery.value = afterAt
      mentionActiveIdx.value = 0
      mentionOpen.value = true
      return
    }
  }
  mentionOpen.value = false
  mentionTriggerPos.value = -1
}

function selectMentionCandidate(cand) {
  if (!cand) return
  const label = `@${cand.username} `
  if (mentionTriggerPos.value >= 0) {
    const el = textareaEl.value
    const caret = el?.selectionStart ?? draftText.value.length
    draftText.value =
      draftText.value.slice(0, mentionTriggerPos.value) + label + draftText.value.slice(caret)
  } else {
    draftText.value = `${draftText.value}${draftText.value && !draftText.value.endsWith(' ') ? ' ' : ''}${label}`
  }

  if (cand.isAll) {
    mentionAll.value = true
  } else if (cand.user_id != null) {
    if (!selectedMentions.value.some((m) => Number(m.user_id) === Number(cand.user_id))) {
      selectedMentions.value = [...selectedMentions.value, { user_id: cand.user_id, username: cand.username }]
    }
  }
  mentionOpen.value = false
  mentionQuery.value = ''
  mentionTriggerPos.value = -1
  nextTick(() => textareaEl.value?.focus())
}

function removeMentionChip(uid) {
  if (uid === '__all__') {
    mentionAll.value = false
    return
  }
  selectedMentions.value = selectedMentions.value.filter((m) => Number(m.user_id) !== Number(uid))
}

function handleKeydown(e) {
  if (mentionOpen.value && mentionCandidates.value.length) {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      mentionActiveIdx.value = (mentionActiveIdx.value + 1) % mentionCandidates.value.length
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      mentionActiveIdx.value =
        (mentionActiveIdx.value - 1 + mentionCandidates.value.length) % mentionCandidates.value.length
      return
    }
    if (e.key === 'Enter') {
      e.preventDefault()
      selectMentionCandidate(mentionCandidates.value[mentionActiveIdx.value] || mentionCandidates.value[0])
      return
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      mentionOpen.value = false
      return
    }
  }

  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    handleSendText()
  }
}

function _clearSendBlocked() {
  sendBlocked.message = ''
  sendBlocked.users = []
}

function _handleSendError(err, action) {
  const blocked = extractPrivacyBlockedUsers(err)
  if (blocked.length) {
    sendBlocked.message = formatError(err, { action })
    sendBlocked.users = blocked
  } else {
    notifyError(formatError(err, { action }))
  }
}

async function handleSendText() {
  if (!conv.value?.id || isArchived.value || sending.value) return
  const text = draftText.value.trim()
  if (!text) return
  sending.value = true
  _clearSendBlocked()
  try {
    await imStore.sendMessage(conv.value.id, {
      msg_type: 'text',
      content: text,
      reply_to_id: replyingTo.value?.id || undefined,
      mention_user_ids: isGroupConv.value ? selectedMentions.value.map((m) => m.user_id) : [],
      mention_all: isGroupConv.value ? mentionAll.value : false,
    })
    draftText.value = ''
    replyingTo.value = null
    selectedMentions.value = []
    mentionAll.value = false
    mentionOpen.value = false
    await scrollToBottom()
  } catch (err) {
    _handleSendError(err, '发送消息')
  } finally {
    sending.value = false
  }
}

async function handleFileSelected(event, kind) {
  const file = event.target?.files?.[0]
  event.target.value = ''
  if (!file || !conv.value?.id || isArchived.value || uploading.value) return
  uploading.value = true
  _clearSendBlocked()
  try {
    await imStore.sendAttachment(conv.value.id, file, {
      kind,
      replyToId: replyingTo.value?.id || null,
    })
    replyingTo.value = null
    await scrollToBottom()
  } catch (err) {
    _handleSendError(err, kind === 'image' ? '发送图片' : '发送文件')
  } finally {
    uploading.value = false
  }
}

async function handleSendBlockedFriendRequest(user) {
  if (!user?.user_id) return
  try {
    const res = await imStore.sendFriendRequest({ target_user_id: user.user_id, note: '' })
    sendBlocked.sentIds = { ...sendBlocked.sentIds, [user.user_id]: true }
    notifySuccess(
      res?.auto_accepted
        ? `已与 ${user.username} 成为好友，可继续发送消息`
        : `已向 ${user.username} 发送好友申请`,
    )
  } catch (err) {
    notifyError(formatError(err, { action: '发送好友申请' }))
  }
}

/** 供父级 ImView 转发分享卡片提交 */
async function sendSharedCard(cardPayload) {
  if (!conv.value?.id || isArchived.value) return
  _clearSendBlocked()
  try {
    await imStore.sendMessage(conv.value.id, {
      ...cardPayload,
      reply_to_id: replyingTo.value?.id || undefined,
    })
    replyingTo.value = null
    await scrollToBottom()
  } catch (err) {
    _handleSendError(err, '发送分享卡片')
  }
}

defineExpose({ sendSharedCard })
</script>

<template>
  <section class="im-chat-pane" aria-label="聊天窗口">
    <!-- 未选中会话空态 -->
    <div v-if="!conv" class="im-chat-empty">
      <div class="empty-state">
        <div class="empty-state-icon"><AppIcon name="messagesSquare" :size="36" /></div>
        <div class="empty-state-title">选择一个会话开始交流</div>
        <p class="empty-state-desc">支持好友/陌生人私聊、自建学习群、知识库协作群，以及知识点与知识库卡片直达</p>
        <div class="empty-state-action">
          <button type="button" class="btn btn-primary btn-sm" @click="emit('create-conversation')">
            <AppIcon name="plus" :size="14" />
            <span>发起私聊或建群</span>
          </button>
        </div>
      </div>
    </div>

    <template v-else>
      <!-- 顶部会话栏 -->
      <header class="im-chat-header">
        <div class="im-ch-left">
          <h1 class="im-ch-title">{{ conv.display_name }}</h1>
          <span v-if="conv.type === 'library_group'" class="tag tag-primary tag-sm">知识库协作群</span>
          <span v-else-if="conv.type === 'group'" class="tag tag-info tag-sm">群聊</span>
          <span v-else class="tag tag-sm">私聊</span>
          <span v-if="isGroupConv" class="im-ch-count">{{ conv.member_count }} 人</span>
          <span v-if="isArchived" class="tag tag-warning tag-sm">已归档</span>
        </div>

        <div class="im-ch-actions">
          <button
            v-if="isGroupConv"
            type="button"
            class="btn btn-secondary btn-sm"
            @click="emit('open-group-manage')"
          >
            <AppIcon name="users" :size="14" />
            <span>{{ conv.type === 'library_group' ? '成员信息' : '群管理' }}</span>
          </button>
        </div>
      </header>

      <!-- 归档只读横条 -->
      <div v-if="isArchived" class="im-archived-banner" role="status">
        <AppIcon name="info" :size="15" />
        <span>对应知识库已删除，当前协作群已归档为只读历史，无法发送新消息或撤回历史消息。</span>
      </div>

      <!-- 消息流 -->
      <div ref="scrollEl" class="im-messages-scroll" role="log" aria-live="polite">
        <div v-if="imStore.activeHasMore" class="im-load-more">
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            :disabled="imStore.loadingMore"
            @click="handleLoadOlder"
          >
            {{ imStore.loadingMore ? '加载中…' : '加载更早消息' }}
          </button>
        </div>

        <div v-if="imStore.loadingMessages && !messages.length" class="im-msg-state" role="status">
          正在加载聊天记录…
        </div>
        <div v-else-if="!messages.length" class="im-msg-state" role="status">
          还没有消息，发一句打个招呼吧
        </div>

        <ol v-else class="im-msg-list">
          <li
            v-for="msg in messages"
            :key="msg.id"
            class="im-msg-item"
            :class="{
              'is-mine': !msg.is_recalled && isMine(msg),
              'is-recalled': msg.is_recalled,
            }"
          >
            <!-- 已撤回提示条 -->
            <div v-if="msg.is_recalled" class="im-recalled-pill">
              {{ recallLabel(msg) }}
            </div>

            <!-- 正常消息体 -->
            <div v-else class="im-bubble-wrap">
              <div class="im-msg-meta">
                <span class="im-msg-sender">{{ msg.sender_name }}</span>
                <span v-if="isMentionedMe(msg)" class="tag tag-danger tag-sm">
                  {{ msg.mention_all ? '@所有人' : '@了你' }}
                </span>
                <span class="im-msg-time">{{ formatMsgTime(msg.created_at) }}</span>
              </div>

              <div class="im-bubble-row">
                <div class="im-bubble" :class="{ 'is-mine': isMine(msg), 'is-mention': isMentionedMe(msg) }">
                  <!-- 引用回复气泡 -->
                  <div v-if="msg.reply_to" class="im-quote-box" :class="{ 'is-recalled': msg.reply_to.is_recalled }">
                    <span class="im-quote-author">{{ msg.reply_to.sender_name }}</span>
                    <span class="im-quote-preview">
                      {{ msg.reply_to.is_recalled ? '该消息已撤回' : msg.reply_to.preview }}
                    </span>
                  </div>

                  <!-- 1. 纯文本消息（严禁 v-html） -->
                  <div v-if="msg.msg_type === 'text'" class="im-text-body">{{ msg.content }}</div>

                  <!-- 2. 图片消息（鉴权 Blob + 灯箱） -->
                  <div v-else-if="msg.msg_type === 'image'" class="im-image-wrap">
                    <button
                      v-if="imStore.objectUrls[attachmentIdOf(msg)]"
                      type="button"
                      class="im-img-btn"
                      :aria-label="`查看大图 ${msg.payload?.filename || ''}`"
                      @click="openLightbox(msg)"
                    >
                      <img
                        class="im-img-thumb"
                        :src="imStore.objectUrls[attachmentIdOf(msg)]"
                        :alt="msg.payload?.filename || '聊天图片'"
                      />
                    </button>
                    <button
                      v-else-if="failedImageIds[attachmentIdOf(msg)]"
                      type="button"
                      class="im-img-placeholder im-img-retry"
                      @click="loadImageAttachment(attachmentIdOf(msg))"
                    >
                      <AppIcon name="alertCircle" :size="18" />
                      <span>图片加载失败，重试加载</span>
                    </button>
                    <div v-else-if="loadingImageIds[attachmentIdOf(msg)]" class="im-img-placeholder">
                      <AppIcon name="image" :size="20" />
                      <span>图片加载中…</span>
                    </div>
                    <button
                      v-else
                      type="button"
                      class="im-img-placeholder im-img-retry"
                      @click="loadImageAttachment(attachmentIdOf(msg))"
                    >
                      <AppIcon name="image" :size="20" />
                      <span>点击加载图片</span>
                    </button>
                    <p v-if="msg.content" class="im-caption">{{ msg.content }}</p>
                  </div>

                  <!-- 3. 文件消息（安全 Blob 下载） -->
                  <div v-else-if="msg.msg_type === 'file'" class="im-file-card">
                    <div class="im-file-icon">
                      <AppIcon name="fileText" :size="20" />
                    </div>
                    <div class="im-file-info">
                      <div class="im-file-name" :title="msg.payload?.filename">{{ msg.payload?.filename || '文件' }}</div>
                      <div class="im-file-size">{{ formatBytes(msg.payload?.size_bytes) }}</div>
                    </div>
                    <button
                      type="button"
                      class="btn btn-secondary btn-sm"
                      @click="handleDownloadFile(attachmentIdOf(msg), msg.payload?.filename)"
                    >
                      <AppIcon name="download" :size="13" />
                      <span>下载</span>
                    </button>
                  </div>

                  <!-- 4. 知识库分享卡片 -->
                  <div v-else-if="msg.msg_type === 'library_card'" class="im-card-wrap">
                    <button
                      type="button"
                      class="im-share-card"
                      @click="emit('open-library-card', msg.payload)"
                    >
                      <div class="im-scard-top">
                        <AppIcon name="bookOpen" :size="16" />
                        <span class="im-scard-type">知识库</span>
                        <span
                          class="tag tag-sm"
                          :class="msg.payload?.visibility === 'public' ? 'tag-success' : 'tag-warning'"
                        >
                          {{ msg.payload?.visibility === 'public' ? '公开' : '私有' }}
                        </span>
                      </div>
                      <div class="im-scard-title">{{ msg.payload?.name || '未命名知识库' }}</div>
                      <div v-if="libraryCardSubjects(msg.payload).all.length" class="im-scard-subjects">
                        <span
                          v-for="subj in libraryCardSubjects(msg.payload).visible"
                          :key="subj"
                          class="tag tag-primary tag-sm"
                        >
                          {{ subj }}
                        </span>
                        <span
                          v-if="libraryCardSubjects(msg.payload).overflowCount > 0"
                          class="tag tag-plain tag-sm"
                          :title="libraryCardSubjects(msg.payload).overflowTitle"
                        >
                          +{{ libraryCardSubjects(msg.payload).overflowCount }}
                        </span>
                      </div>
                      <p v-if="msg.payload?.description" class="im-scard-desc">{{ msg.payload.description }}</p>
                      <div class="im-scard-meta">
                        <span>@{{ msg.payload?.owner_username || '未知' }}</span>
                        <span>·</span>
                        <span>{{ msg.payload?.node_count ?? 0 }} 知识点</span>
                        <span>·</span>
                        <span>{{ msg.payload?.doc_count ?? 0 }} 资料</span>
                        <span>·</span>
                        <span>{{ msg.payload?.question_count ?? 0 }} 题</span>
                      </div>
                    </button>
                    <p v-if="msg.content" class="im-caption">{{ msg.content }}</p>
                  </div>

                  <!-- 5. 知识点分享卡片 -->
                  <div v-else-if="msg.msg_type === 'node_card'" class="im-card-wrap">
                    <button
                      type="button"
                      class="im-share-card"
                      @click="emit('open-node-card', msg.payload)"
                    >
                      <div class="im-scard-top">
                        <AppIcon name="graph" :size="16" />
                        <span class="im-scard-type">知识点</span>
                        <span v-if="msg.payload?.subject" class="tag tag-primary tag-sm">
                          {{ msg.payload.subject }}
                        </span>
                      </div>
                      <div class="im-scard-title">{{ msg.payload?.node_name || '未命名知识点' }}</div>
                      <p v-if="msg.payload?.summary" class="im-scard-desc">{{ msg.payload.summary }}</p>
                      <div class="im-scard-meta">
                        <span>所属库：{{ msg.payload?.library_name || '知识库' }}</span>
                        <template v-if="msg.payload?.section_count">
                          <span>·</span>
                          <span>{{ msg.payload.section_count }} 小节</span>
                        </template>
                      </div>
                    </button>
                    <p v-if="msg.content" class="im-caption">{{ msg.content }}</p>
                  </div>
                </div>

                <!-- 悬浮操作条：引用 / 撤回 -->
                <div v-if="!isArchived" class="im-msg-actions">
                  <button
                    type="button"
                    class="im-act-btn"
                    title="引用回复"
                    aria-label="引用回复"
                    @click="startReply(msg)"
                  >
                    <AppIcon name="reply" :size="13" />
                    <span>引用</span>
                  </button>
                  <button
                    v-if="canRecall(msg)"
                    type="button"
                    class="im-act-btn is-danger"
                    title="撤回消息"
                    aria-label="撤回消息"
                    @click="handleRecall(msg)"
                  >
                    <AppIcon name="rotateCcw" :size="13" />
                    <span>撤回</span>
                  </button>
                </div>
              </div>
            </div>
          </li>
        </ol>
      </div>

      <!-- 底部输入区 -->
      <footer class="im-composer" :class="{ disabled: isArchived }">
        <!-- 发送遇 403 [E-IM-003] 提示 -->
        <div v-if="sendBlocked.users.length" class="im-send-blocked" role="alert">
          <span>{{ sendBlocked.message }}</span>
          <div class="im-sb-btn-row">
            <button
              v-for="bu in sendBlocked.users"
              :key="bu.user_id"
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="Boolean(sendBlocked.sentIds[bu.user_id])"
              @click="handleSendBlockedFriendRequest(bu)"
            >
              <AppIcon name="userPlus" :size="13" />
              <span>{{ sendBlocked.sentIds[bu.user_id] ? '已发送申请' : `加 ${bu.username} 为好友` }}</span>
            </button>
          </div>
        </div>

        <!-- 引用条 -->
        <div v-if="replyingTo" class="im-reply-bar">
          <div class="im-reply-info">
            <AppIcon name="reply" :size="13" />
            <span class="im-reply-label">回复 {{ replyingTo.sender_name }}：</span>
            <span class="im-reply-text">{{ previewForReply(replyingTo) }}</span>
          </div>
          <button
            type="button"
            class="im-reply-close"
            aria-label="取消引用"
            @click="replyingTo = null"
          >
            <AppIcon name="x" :size="13" />
          </button>
        </div>

        <!-- 已选 @成员 Chips -->
        <div v-if="isGroupConv && (mentionAll || selectedMentions.length)" class="im-mention-chips">
          <span v-if="mentionAll" class="tag tag-primary tag-sm">
            <span>@所有人</span>
            <button type="button" class="im-chip-x" aria-label="移除 @所有人" @click="removeMentionChip('__all__')">
              <AppIcon name="x" :size="10" />
            </button>
          </span>
          <span v-for="m in selectedMentions" :key="m.user_id" class="tag tag-primary tag-sm">
            <span>@{{ m.username }}</span>
            <button
              type="button"
              class="im-chip-x"
              :aria-label="`移除 @${m.username}`"
              @click="removeMentionChip(m.user_id)"
            >
              <AppIcon name="x" :size="10" />
            </button>
          </span>
        </div>

        <!-- @ 成员浮层选择器 -->
        <div
          v-if="mentionOpen && isGroupConv && mentionCandidates.length"
          class="im-mention-popover"
          role="listbox"
          aria-label="选择要提醒的群成员"
        >
          <button
            v-for="(cand, idx) in mentionCandidates"
            :key="cand.key"
            type="button"
            role="option"
            class="im-mention-opt"
            :class="{ active: idx === mentionActiveIdx }"
            :aria-selected="idx === mentionActiveIdx"
            @mousedown.prevent
            @click="selectMentionCandidate(cand)"
          >
            <AppIcon :name="cand.isAll ? 'users' : 'user'" :size="13" />
            <span>{{ cand.isAll ? '@所有人' : cand.username }}</span>
          </button>
        </div>

        <!-- 工具栏 -->
        <div class="im-toolbar">
          <input
            ref="imageInputEl"
            type="file"
            class="im-hidden-file"
            :accept="IMAGE_ACCEPT"
            @change="(e) => handleFileSelected(e, 'image')"
          />
          <input
            ref="fileInputEl"
            type="file"
            class="im-hidden-file"
            :accept="FILE_ACCEPT"
            @change="(e) => handleFileSelected(e, 'file')"
          />

          <button
            type="button"
            class="btn btn-ghost btn-sm im-tb-btn"
            :disabled="isArchived || uploading"
            title="发送图片"
            @click="imageInputEl?.click()"
          >
            <AppIcon name="image" :size="15" />
            <span>图片</span>
          </button>
          <button
            type="button"
            class="btn btn-ghost btn-sm im-tb-btn"
            :disabled="isArchived || uploading"
            title="发送文件"
            @click="fileInputEl?.click()"
          >
            <AppIcon name="paperclip" :size="15" />
            <span>文件</span>
          </button>
          <button
            type="button"
            class="btn btn-ghost btn-sm im-tb-btn"
            :disabled="isArchived"
            title="分享知识库或知识点卡片"
            @click="emit('open-share-card')"
          >
            <AppIcon name="share" :size="15" />
            <span>分享卡片</span>
          </button>
          <button
            v-if="isGroupConv"
            type="button"
            class="btn btn-ghost btn-sm im-tb-btn"
            :disabled="isArchived"
            title="提及群成员"
            @click="openMentionPickerFromToolbar"
          >
            <AppIcon name="atSign" :size="15" />
            <span>@成员</span>
          </button>
          <span v-if="uploading" class="field-hint">正在上传附件…</span>
        </div>

        <!-- 输入框与发送按钮 -->
        <div class="im-input-row">
          <textarea
            ref="textareaEl"
            v-model="draftText"
            class="input-default im-textarea"
            rows="2"
            :disabled="isArchived || sending"
            :placeholder="
              isArchived
                ? '该会话已归档，无法发送消息'
                : (isGroupConv ? '输入消息，输入 @ 可提醒成员（Enter 发送，Shift+Enter 换行）' : '输入消息（Enter 发送，Shift+Enter 换行）')
            "
            aria-label="消息输入框"
            @input="handleTextInput"
            @keydown="handleKeydown"
          ></textarea>
          <button
            type="button"
            class="btn btn-primary im-send-btn"
            :disabled="isArchived || sending || !draftText.trim()"
            @click="handleSendText"
          >
            <AppIcon name="send" :size="15" />
            <span>{{ sending ? '发送中' : '发送' }}</span>
          </button>
        </div>
      </footer>
    </template>

    <!-- 原生 <dialog closedby="any"> 图片灯箱 -->
    <dialog
      ref="lightboxDialogRef"
      class="im-lb-dialog"
      closedby="any"
      :aria-labelledby="lightboxTitleId"
      @close="handleLightboxClose"
    >
      <div class="modal-header im-lb-header">
        <h1 :id="lightboxTitleId" class="modal-title">{{ lightboxItem?.filename || '图片预览' }}</h1>
        <div class="im-lb-actions">
          <button
            v-if="lightboxItem?.attachmentId"
            type="button"
            class="btn btn-secondary btn-sm"
            @click="handleDownloadFile(lightboxItem.attachmentId, lightboxItem.filename)"
          >
            <AppIcon name="download" :size="13" />
            <span>下载原图</span>
          </button>
          <button type="button" class="modal-close" aria-label="关闭灯箱" @click="lightboxVisible = false">
            <AppIcon name="x" :size="16" />
          </button>
        </div>
      </div>
      <div class="im-lb-body">
        <img
          v-if="lightboxItem?.url"
          class="im-lb-img"
          :src="lightboxItem.url"
          :alt="lightboxItem.filename || '图片预览'"
        />
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.im-chat-pane {
  flex: 1 1 auto;
  min-width: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--color-bg-page);
  position: relative;
}

.im-chat-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
}

.im-chat-header {
  height: 52px;
  flex-shrink: 0;
  padding: 0 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  background: var(--color-bg-card);
  border-bottom: 1px solid var(--color-border-default);
}

.im-ch-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.im-ch-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.im-ch-count {
  font-size: 12px;
  color: var(--color-text-placeholder);
  flex-shrink: 0;
}

.im-ch-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.im-archived-banner {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 18px;
  background: var(--color-warning-soft);
  border-bottom: 1px solid var(--color-border-default);
  color: var(--color-warning);
  font-size: 12px;
  font-weight: 500;
}

.im-messages-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.im-load-more {
  display: flex;
  justify-content: center;
}

.im-msg-state {
  margin: auto;
  font-size: 13px;
  color: var(--color-text-placeholder);
}

.im-msg-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.im-msg-item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
}

.im-msg-item.is-mine {
  align-items: flex-end;
}

.im-msg-item.is-recalled {
  align-items: center;
}

.im-recalled-pill {
  padding: 3px 12px;
  border-radius: var(--radius-full);
  background: var(--color-bg-hover);
  color: var(--color-text-placeholder);
  font-size: 12px;
}

.im-bubble-wrap {
  max-width: min(74%, 640px);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.im-msg-item.is-mine .im-bubble-wrap {
  align-items: flex-end;
}

.im-msg-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--color-text-placeholder);
}

.im-msg-sender {
  font-weight: 500;
  color: var(--color-text-secondary);
}

.im-bubble-row {
  display: flex;
  align-items: flex-end;
  gap: 8px;
}

.im-msg-item.is-mine .im-bubble-row {
  flex-direction: row-reverse;
}

.im-bubble {
  padding: 9px 12px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--color-border-default);
  background: var(--color-chat-bubble-ai);
  color: var(--color-chat-text);
  font-size: 14px;
  line-height: 1.55;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.im-bubble.is-mine {
  background: var(--color-chat-bubble-user);
  color: var(--color-chat-bubble-user-text);
  border-color: var(--color-primary-ring);
}

.im-bubble.is-mention {
  border-color: var(--color-danger);
}

.im-quote-box {
  padding: 5px 8px;
  border-left: 2px solid var(--color-primary);
  border-radius: var(--radius-xs);
  background: var(--color-bg-card);
  font-size: 12px;
  color: var(--color-text-secondary);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.im-quote-box.is-recalled {
  color: var(--color-text-placeholder);
  font-style: italic;
}

.im-quote-author {
  font-weight: 600;
  font-size: 11px;
}

.im-quote-preview {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 320px;
}

.im-text-body {
  white-space: pre-wrap;
  word-break: break-word;
}

.im-image-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.im-img-btn {
  padding: 0;
  border: none;
  background: transparent;
  cursor: pointer;
  border-radius: var(--radius-md);
  overflow: hidden;
  display: block;
}

.im-img-thumb {
  display: block;
  max-width: 260px;
  max-height: 220px;
  object-fit: cover;
  border-radius: var(--radius-md);
}

.im-img-placeholder {
  width: 180px;
  height: 110px;
  border-radius: var(--radius-md);
  background: var(--color-bg-card);
  border: 1px dashed var(--color-border-default);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  font-size: 12px;
  color: var(--color-text-placeholder);
}

.im-img-retry {
  cursor: pointer;
}

.im-img-retry:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.im-caption {
  font-size: 13px;
  white-space: pre-wrap;
  word-break: break-word;
}

.im-file-card {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 220px;
  padding: 6px 8px;
  border-radius: var(--radius-md);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
}

.im-file-icon {
  width: 34px;
  height: 34px;
  border-radius: var(--radius-sm);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.im-file-info {
  flex: 1 1 auto;
  min-width: 0;
}

.im-file-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.im-file-size {
  font-size: 11px;
  color: var(--color-text-placeholder);
}

.im-card-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.im-share-card {
  width: 280px;
  max-width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  text-align: left;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 6px;
  transition: border-color 0.15s, background 0.15s;
}

.im-share-card:hover {
  border-color: var(--color-primary);
  background: var(--color-bg-hover);
}

.im-scard-top {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--color-primary);
  font-size: 12px;
  flex-wrap: wrap;
}

.im-scard-type {
  font-weight: 600;
}

.im-scard-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.im-scard-subjects {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}

.im-scard-desc {
  font-size: 12px;
  line-height: 1.45;
  color: var(--color-text-secondary);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.im-scard-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  font-size: 11px;
  color: var(--color-text-placeholder);
}

.im-msg-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  opacity: 0;
  transition: opacity 0.12s;
  flex-shrink: 0;
}

.im-bubble-wrap:hover .im-msg-actions,
.im-bubble-wrap:focus-within .im-msg-actions {
  opacity: 1;
}

.im-act-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px 6px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-sm);
  background: var(--color-bg-card);
  color: var(--color-text-secondary);
  font-size: 11px;
  cursor: pointer;
}

.im-act-btn:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-primary);
}

.im-act-btn.is-danger:hover {
  color: var(--color-danger);
  border-color: var(--color-danger);
}

/* 底部输入区 */
.im-composer {
  flex-shrink: 0;
  padding: 10px 18px 14px;
  background: var(--color-bg-card);
  border-top: 1px solid var(--color-border-default);
  display: flex;
  flex-direction: column;
  gap: 8px;
  position: relative;
}

.im-composer.disabled {
  opacity: 0.72;
}

.im-send-blocked {
  padding: 8px 10px;
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-md);
  background: var(--color-warning-soft);
  font-size: 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.im-sb-btn-row {
  display: flex;
  gap: 6px;
}

.im-reply-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border-left: 2px solid var(--color-primary);
  border-radius: var(--radius-sm);
  background: var(--color-bg-page);
  font-size: 12px;
}

.im-reply-info {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--color-text-secondary);
}

.im-reply-label {
  font-weight: 600;
  flex-shrink: 0;
}

.im-reply-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.im-reply-close {
  border: none;
  background: transparent;
  color: var(--color-text-placeholder);
  cursor: pointer;
  display: inline-flex;
  padding: 2px;
}

.im-mention-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.im-chip-x {
  border: none;
  background: transparent;
  color: inherit;
  cursor: pointer;
  display: inline-flex;
  padding: 0;
}

.im-mention-popover {
  position: absolute;
  left: 18px;
  bottom: calc(100% + 6px);
  width: 240px;
  max-height: 210px;
  overflow-y: auto;
  padding: 6px;
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-popup);
  z-index: 40;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.im-mention-opt {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-primary);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.im-mention-opt:hover,
.im-mention-opt.active {
  background: var(--color-primary-soft);
  color: var(--color-primary);
}

.im-toolbar {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}

.im-hidden-file {
  display: none;
}

.im-tb-btn {
  padding: 4px 8px;
  font-size: 12px;
}

.im-input-row {
  display: flex;
  align-items: flex-end;
  gap: 10px;
}

.im-textarea {
  flex: 1 1 auto;
  resize: none;
  min-height: 54px;
  max-height: 140px;
}

.im-send-btn {
  flex-shrink: 0;
  height: 36px;
}

/* 图片灯箱 */
.im-lb-dialog {
  margin: auto;
  padding: 0;
  width: min(860px, 94vw);
  max-height: 90vh;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  box-shadow: var(--shadow-popup);
  overflow: hidden;
}

.im-lb-dialog[open] {
  display: flex;
  flex-direction: column;
}

.im-lb-dialog:modal {
  overscroll-behavior: contain;
}

.im-lb-dialog::backdrop {
  background: var(--color-bg-overlay);
  overflow: hidden;
  overscroll-behavior: contain;
}

.im-lb-header {
  padding: 12px 18px;
}

.im-lb-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.im-lb-body {
  padding: 16px;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: auto;
  background: var(--color-bg-page);
}

.im-lb-img {
  max-width: 100%;
  max-height: 72vh;
  object-fit: contain;
  border-radius: var(--radius-sm);
}
</style>
