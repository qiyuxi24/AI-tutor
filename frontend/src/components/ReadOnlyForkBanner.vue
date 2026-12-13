<script setup>
/**
 * ReadOnlyForkBanner.vue — 他人知识库统一顶部提示条
 *
 * 适用于：
 *   - HomeView 顶部 40px 工作区栏（compact=true）
 *   - QuizView / NodeDetail 内联提示（compact=false）
 * 语义对齐后端 E-LIB-004：非所有者（editor / viewer / public_viewer）不可记录学习进度或判分，
 * 引导用户一键 Fork 到自己名下并自动切入新库。
 */
import { computed, getCurrentInstance, ref } from 'vue'
import { useLibraryStore } from '../stores/libraryStore.js'
import { makeIdempotencyKey } from '../api/libraries.js'
import { formatError } from '../utils/errorCodes.js'
import { notifyError, notifySuccess } from '../utils/feedback.js'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  library: { type: Object, default: null },
  compact: { type: Boolean, default: false },
  message: { type: String, default: '' },
})

const emit = defineEmits(['forked'])

const pinia = getCurrentInstance()?.appContext?.app?.config?.globalProperties?.$pinia || null
const libraryStore = pinia ? useLibraryStore(pinia) : null
const forking = ref(false)

const targetLib = computed(() => props.library || libraryStore?.activeLibrary || null)
const roleVerb = computed(() => {
  const role = targetLib.value?.my_role || libraryStore?.activeRole || 'viewer'
  return role === 'editor' ? '协作编辑' : '浏览'
})

const bannerText = computed(() => {
  if (props.message) return props.message
  const name = targetLib.value?.name || '该知识库'
  const owner = targetLib.value?.owner_username ? `（@${targetLib.value.owner_username}）` : ''
  return `正在${roleVerb.value}「${name}」${owner}，刷题与掌握度记录需 Fork 到自己名下`
})

async function handleFork() {
  if (!targetLib.value?.id || !libraryStore || forking.value) return
  forking.value = true
  const idemKey = makeIdempotencyKey('fork')
  try {
    const res = await libraryStore.forkAndSwitch(targetLib.value.id, {}, idemKey)
    const newLib = res?.library
    notifySuccess(`已 Fork 为「${newLib?.name || targetLib.value.name}」并切换进入`)
    emit('forked', newLib)
  } catch (e) {
    notifyError(formatError(e, { action: 'Fork 知识库' }))
  } finally {
    forking.value = false
  }
}
</script>

<template>
  <div
    v-if="targetLib"
    class="fork-banner"
    :class="{ 'fork-banner--compact': compact }"
    role="status"
  >
    <AppIcon class="fork-banner-icon" name="info" :size="14" />
    <span class="fork-banner-text" :title="bannerText">{{ bannerText }}</span>
    <button
      type="button"
      class="fork-banner-btn"
      :disabled="forking"
      @click="handleFork"
    >
      <AppIcon name="gitFork" :size="13" />
      <span>{{ forking ? 'Fork 中…' : '一键 Fork 到我的库' }}</span>
    </button>
  </div>
</template>

<style scoped>
.fork-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border-radius: var(--radius-md);
  background: var(--color-info-soft);
  border: 1px solid var(--color-border-default);
  color: var(--color-text-primary);
  font-size: var(--font-size-xs);
  line-height: 1.4;
}

.fork-banner--compact {
  flex: 1 1 auto;
  min-width: 0;
  padding: 3px 8px;
  background: var(--color-info-soft);
  border-color: transparent;
}

.fork-banner-icon {
  flex-shrink: 0;
  color: var(--color-info);
}

.fork-banner-text {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--color-text-secondary);
}

.fork-banner-btn {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border: 1px solid var(--color-primary);
  border-radius: var(--radius-md);
  background: var(--color-primary);
  color: var(--color-text-inverse);
  font-size: var(--font-size-xs);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.15s, border-color 0.15s;
}

.fork-banner-btn:hover:not(:disabled) {
  background: var(--color-primary-dark);
  border-color: var(--color-primary-dark);
}

.fork-banner-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
