<script setup>
/**
 * LibrarySwitcher.vue — 全局知识库下拉切换器（工作区 40px 顶部紧凑栏）
 *
 * 能力：
 *   - 展示当前活跃知识库名称、可见性/角色徽标
 *   - 下拉分组展示「我的知识库」与「协作知识库」，支持切换
 *   - 下拉底部提供「新建知识库」与「输入邀请码加入」入口
 *   - 右侧紧凑工具按钮：管理/发布（仅所有者）与 协作与血缘
 */
import { computed, ref } from 'vue'
import { useLibraryStore } from '../stores/libraryStore.js'
import { resolveLibrarySubjects, splitDisplaySubjects } from '../utils/librarySubjects.js'
import AppIcon from './AppIcon.vue'

const emit = defineEmits(['create', 'manage', 'collab', 'join'])

const libraryStore = useLibraryStore()
const menuOpen = ref(false)
const switching = ref(false)

const activeLib = computed(() => libraryStore.activeLibrary)

const activeIcon = computed(() => {
  if (!activeLib.value) return 'database'
  if (activeLib.value.my_role !== 'owner') return 'users'
  return activeLib.value.visibility === 'public' ? 'globe' : 'lock'
})

function roleLabel(role) {
  if (role === 'editor') return '编辑者'
  if (role === 'viewer') return '只读'
  if (role === 'public_viewer') return '公开浏览'
  return ''
}

function libSubjectsSummary(lib) {
  return splitDisplaySubjects(lib, 1)
}

function triggerTitleOf(lib) {
  if (!lib) return '切换知识库'
  const subs = resolveLibrarySubjects(lib)
  return subs.length ? `${lib.name} · ${subs.join('、')}` : lib.name
}

function closeMenu() {
  menuOpen.value = false
}

function toggleMenu() {
  menuOpen.value = !menuOpen.value
}

async function handleSelect(lib) {
  closeMenu()
  if (!lib?.id || lib.id === libraryStore.activeLibraryId || switching.value) return
  switching.value = true
  try {
    await libraryStore.switchLibrary(lib.id)
  } finally {
    switching.value = false
  }
}

function handleCreate() {
  closeMenu()
  emit('create')
}

function handleJoin() {
  closeMenu()
  emit('join')
}

function handleKeydown(e) {
  if (e.key === 'Escape' && menuOpen.value) {
    closeMenu()
  }
}
</script>

<template>
  <div class="lib-switcher-bar" @keydown="handleKeydown">
    <div class="lib-dropdown-wrap" v-click-outside="closeMenu">
      <button
        type="button"
        class="lib-trigger"
        :class="{ open: menuOpen }"
        :aria-expanded="menuOpen"
        aria-haspopup="listbox"
        :disabled="switching"
        :title="triggerTitleOf(activeLib)"
        @click="toggleMenu"
      >
        <AppIcon class="lib-trigger-icon" :name="activeIcon" :size="14" />
        <span class="lib-trigger-name">{{ activeLib?.name || (libraryStore.loading ? '加载知识库…' : '默认知识库') }}</span>
        <span
          v-if="activeLib && activeLib.my_role !== 'owner'"
          class="lib-role-pill"
          :class="activeLib.my_role === 'editor' ? 'is-editor' : 'is-viewer'"
        >
          {{ roleLabel(activeLib.my_role) }}
        </span>
        <span
          v-else-if="activeLib?.visibility === 'public'"
          class="lib-role-pill is-public"
        >
          公开
        </span>
        <AppIcon class="lib-chevron" name="chevronDown" :size="13" />
      </button>

      <Transition name="ls-fade">
        <div v-if="menuOpen" class="lib-menu" role="listbox" aria-label="知识库列表">
          <div class="lib-menu-scroll">
            <div class="lib-group-label">我的知识库（{{ libraryStore.ownedLibraries.length }}）</div>
            <button
              v-for="lib in libraryStore.ownedLibraries"
              :key="lib.id"
              type="button"
              role="option"
              class="lib-option"
              :class="{ active: lib.id === libraryStore.activeLibraryId }"
              :aria-selected="lib.id === libraryStore.activeLibraryId"
              @click="handleSelect(lib)"
            >
              <AppIcon
                class="lib-opt-icon"
                :name="lib.visibility === 'public' ? 'globe' : 'lock'"
                :size="13"
              />
              <span class="lib-opt-main">
                <span class="lib-opt-name">{{ lib.name }}</span>
                <span class="lib-opt-meta">
                  <template v-if="libSubjectsSummary(lib).visible.length">
                    <span class="lib-opt-subject" :title="libSubjectsSummary(lib).allTitle">
                      {{ libSubjectsSummary(lib).visible[0] }}
                      <span
                        v-if="libSubjectsSummary(lib).overflowCount > 0"
                        class="lib-opt-subject-more"
                      >+{{ libSubjectsSummary(lib).overflowCount }}</span>
                    </span>
                    <span> · </span>
                  </template>
                  {{ lib.node_count ?? 0 }} 点 · {{ lib.doc_count ?? 0 }} 资料
                </span>
              </span>
              <AppIcon
                v-if="lib.id === libraryStore.activeLibraryId"
                class="lib-opt-check"
                name="check"
                :size="13"
              />
            </button>

            <template v-if="libraryStore.sharedLibraries.length">
              <div class="lib-menu-divider"></div>
              <div class="lib-group-label">协作知识库（{{ libraryStore.sharedLibraries.length }}）</div>
              <button
                v-for="lib in libraryStore.sharedLibraries"
                :key="lib.id"
                type="button"
                role="option"
                class="lib-option"
                :class="{ active: lib.id === libraryStore.activeLibraryId }"
                :aria-selected="lib.id === libraryStore.activeLibraryId"
                @click="handleSelect(lib)"
              >
                <AppIcon class="lib-opt-icon" name="users" :size="13" />
                <span class="lib-opt-main">
                  <span class="lib-opt-name">{{ lib.name }}</span>
                  <span class="lib-opt-meta">
                    @{{ lib.owner_username || '未知' }} · {{ roleLabel(lib.my_role) }}
                    <template v-if="libSubjectsSummary(lib).visible.length">
                      <span> · </span>
                      <span class="lib-opt-subject" :title="libSubjectsSummary(lib).allTitle">
                        {{ libSubjectsSummary(lib).visible[0] }}
                        <span
                          v-if="libSubjectsSummary(lib).overflowCount > 0"
                          class="lib-opt-subject-more"
                        >+{{ libSubjectsSummary(lib).overflowCount }}</span>
                      </span>
                    </template>
                  </span>
                </span>
                <AppIcon
                  v-if="lib.id === libraryStore.activeLibraryId"
                  class="lib-opt-check"
                  name="check"
                  :size="13"
                />
              </button>
            </template>
          </div>

          <div class="lib-menu-footer">
            <button type="button" class="lib-footer-action" @click="handleCreate">
              <AppIcon name="plus" :size="13" />
              <span>新建知识库</span>
            </button>
            <button type="button" class="lib-footer-action" @click="handleJoin">
              <AppIcon name="link" :size="13" />
              <span>输入邀请码加入</span>
            </button>
          </div>
        </div>
      </Transition>
    </div>

    <!-- 当前库快捷操作按钮 -->
    <div v-if="activeLib" class="lib-quick-actions">
      <button
        v-if="libraryStore.isOwner"
        type="button"
        class="lib-action-btn"
        title="知识库设置、发布到广场或删除"
        @click="emit('manage', activeLib)"
      >
        <AppIcon name="settings" :size="13" />
        <span>管理</span>
      </button>
      <button
        type="button"
        class="lib-action-btn"
        title="成员协作、邀请码与 Fork 血缘"
        @click="emit('collab', activeLib)"
      >
        <AppIcon name="users" :size="13" />
        <span>协作与血缘</span>
        <span v-if="(activeLib.member_count || 1) > 1" class="lib-action-badge">
          {{ activeLib.member_count }}
        </span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.lib-switcher-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-shrink: 0;
}

.lib-dropdown-wrap {
  position: relative;
}

.lib-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  max-width: 240px;
  padding: 0 9px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  background: var(--color-bg-card);
  color: var(--color-text-primary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.lib-trigger:hover,
.lib-trigger.open {
  border-color: var(--color-primary-light);
  background: var(--color-bg-hover);
}

.lib-trigger-icon {
  flex-shrink: 0;
  color: var(--color-primary);
}

.lib-trigger-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lib-role-pill {
  flex-shrink: 0;
  padding: 0 5px;
  border-radius: var(--radius-xs);
  font-size: 11px;
  font-weight: 600;
  line-height: 16px;
}

.lib-role-pill.is-public {
  background: var(--color-success-soft);
  color: var(--color-success);
}

.lib-role-pill.is-editor {
  background: var(--color-primary-soft);
  color: var(--color-primary);
}

.lib-role-pill.is-viewer {
  background: var(--color-bg-disabled);
  color: var(--color-text-secondary);
}

.lib-chevron {
  flex-shrink: 0;
  color: var(--color-text-placeholder);
}

.lib-menu {
  position: absolute;
  top: calc(100% + 5px);
  left: 0;
  width: 280px;
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-popup);
  z-index: 200;
  overflow: hidden;
}

.lib-menu-scroll {
  max-height: 320px;
  overflow-y: auto;
  padding: 6px;
}

.lib-group-label {
  padding: 4px 8px 3px;
  font-size: 11px;
  font-weight: 600;
  color: var(--color-text-placeholder);
}

.lib-option {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 8px;
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-primary);
  text-align: left;
  cursor: pointer;
  transition: background 0.12s;
}

.lib-option:hover {
  background: var(--color-bg-hover);
}

.lib-option.active {
  background: var(--color-primary-soft);
}

.lib-opt-icon {
  flex-shrink: 0;
  color: var(--color-text-secondary);
}

.lib-option.active .lib-opt-icon {
  color: var(--color-primary);
}

.lib-opt-main {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.lib-opt-name {
  font-size: 13px;
  font-weight: 500;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lib-opt-meta {
  font-size: 11px;
  color: var(--color-text-placeholder);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lib-opt-subject {
  color: var(--color-text-secondary);
}

.lib-opt-subject-more {
  display: inline-block;
  margin-left: 2px;
  padding: 0 4px;
  border-radius: var(--radius-xs);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-size: 10px;
  font-weight: 600;
}

.lib-opt-check {
  flex-shrink: 0;
  color: var(--color-primary);
}

.lib-menu-divider {
  height: 1px;
  background: var(--color-border-soft);
  margin: 5px 4px;
}

.lib-menu-footer {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px;
  border-top: 1px solid var(--color-border-soft);
  background: var(--color-bg-page);
}

.lib-footer-action {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  padding: 6px 8px;
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.12s, color 0.12s;
}

.lib-footer-action:hover {
  background: var(--color-bg-hover);
  color: var(--color-primary);
}

.lib-quick-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.lib-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.12s, color 0.12s, border-color 0.12s;
}

.lib-action-btn:hover {
  background: var(--color-bg-hover);
  border-color: var(--color-border-default);
  color: var(--color-text-primary);
}

.lib-action-badge {
  min-width: 16px;
  padding: 0 4px;
  border-radius: var(--radius-full);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-size: 11px;
  font-weight: 600;
  text-align: center;
  line-height: 16px;
}

.ls-fade-enter-active,
.ls-fade-leave-active {
  transition: opacity 0.12s ease, transform 0.12s ease;
}

.ls-fade-enter-from,
.ls-fade-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}
</style>
