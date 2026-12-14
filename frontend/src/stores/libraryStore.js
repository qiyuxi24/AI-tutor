/**
 * libraryStore.js — 课程知识库与协作全局状态（单一事实源）
 *
 * 职责：
 *   1. 管理用户的自有库与受邀协作库列表（`libraries`）及当前活跃库（`activeLibraryId`），
 *      按用户 ID 持久化到 `ai_tutor_active_lib_${userId}`，并同步给无循环依赖的 `libraryContext`。
 *   2. 严格 fail-closed 权限派生：`loaded === false` 时 `activeRole` 回落 `'viewer'`，
 *      绝不在列表未就绪前误授写/学权限；`canStudy` 严格仅对 `owner` 开放（对齐后端 E-LIB-004）。
 *   3. 管理跨库检索布尔开关 `crossLibrarySearch`（仅 `isOwner` 时生效，切入他人库自动关闭）。
 *   4. 作为全站唯一 `nodeLocks` 真源，按服务端 `ttl_seconds` 调度本地 `setTimeout` 自动清锁，
 *      不依赖客户端墙钟以防时钟偏移导致锁状态粘死。
 */
import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { listLibraries, forkLibrary, makeIdempotencyKey } from '../api/libraries.js'
import { setActiveLibraryId } from '../api/libraryContext.js'
import { clearPlazaCache } from '../utils/plazaCache.js'

function currentUserStorageKey() {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem('ai_tutor_user') : null
    const u = raw ? JSON.parse(raw) : null
    const uid = u?.id ?? 'guest'
    return `ai_tutor_active_lib_${uid}`
  } catch {
    return 'ai_tutor_active_lib_guest'
  }
}

function safeGetStorage(key) {
  try {
    return typeof localStorage !== 'undefined' ? localStorage.getItem(key) : null
  } catch {
    return null
  }
}

function safeSetStorage(key, val) {
  try {
    if (typeof localStorage === 'undefined') return
    if (val) localStorage.setItem(key, String(val))
    else localStorage.removeItem(key)
  } catch {
    // 隐私模式或配额不足时静默降级
  }
}

export const useLibraryStore = defineStore('library', () => {
  // ─── 核心状态 ───
  const libraries = ref([])
  const activeLibraryId = ref('')
  const defaultLibraryId = ref('')
  const loaded = ref(false)
  const loading = ref(false)
  const crossLibrarySearch = ref(false)
  const libraryEpoch = ref(0)
  /** 唯一真源：{ [nodeId]: { locked, holder_id, holder_name, section_id, expires_at, ttl_seconds, is_mine, library_id, reason } } */
  const nodeLocks = ref({})

  // 节点锁本地 TTL 自动过期定时器表（按 nodeId 索引，reset/切库时成组清理）
  const lockTimers = new Map()
  // 切库前未保存编辑态守卫集合（如 NodeDetail 编辑中注册）
  const beforeSwitchGuards = new Set()
  // 切库后联动回调表（由 chatStore 等按 key 注册，避免 libraryStore 反向依赖 chatStore/element-plus）
  const afterSwitchHandlers = new Map()

  // ─── 派生能力（fail-closed）───
  const activeLibrary = computed(
    () => libraries.value.find((l) => l.id === activeLibraryId.value) || null
  )
  const activeRole = computed(
    () => activeLibrary.value?.my_role || (loaded.value ? 'owner' : 'viewer')
  )
  const isOwner = computed(() => activeRole.value === 'owner')
  const canWrite = computed(() => activeRole.value === 'owner' || activeRole.value === 'editor')
  const canStudy = computed(() => activeRole.value === 'owner')
  const effectiveCrossLibrary = computed(() => isOwner.value && crossLibrarySearch.value)
  const ownedLibraries = computed(() => libraries.value.filter((l) => l.my_role === 'owner'))
  const sharedLibraries = computed(() => libraries.value.filter((l) => l.my_role !== 'owner'))

  // ─── 内部辅助 ───
  function _clearLockTimer(nodeId) {
    const t = lockTimers.get(nodeId)
    if (t != null) {
      clearTimeout(t)
      lockTimers.delete(nodeId)
    }
  }

  function clearLockTimers() {
    for (const t of lockTimers.values()) clearTimeout(t)
    lockTimers.clear()
  }

  function _applyActiveId(id) {
    const clean = id ? String(id) : ''
    activeLibraryId.value = clean
    setActiveLibraryId(clean)
    safeSetStorage(currentUserStorageKey(), clean)
  }

  // ─── 公共方法 ───

  function registerBeforeSwitchGuard(fn) {
    if (typeof fn === 'function') beforeSwitchGuards.add(fn)
    return () => { beforeSwitchGuards.delete(fn) }
  }

  function registerAfterSwitchHandler(key, fn) {
    if (key && typeof fn === 'function') afterSwitchHandlers.set(key, fn)
    return () => { afterSwitchHandlers.delete(key) }
  }

  async function fetchLibraries() {
    loading.value = true
    let fallbackId = ''
    try {
      const { data } = await listLibraries({ page_size: 100 })
      const items = Array.isArray(data?.items) ? data.items : []
      libraries.value = items
      defaultLibraryId.value = data?.default_library_id || items[0]?.id || ''
      // 若当前活跃库已不在列表中（被删或被移出协作），记录回退目标，随后经 switchLibrary 完整联动
      if (activeLibraryId.value && items.length && !items.some((l) => l.id === activeLibraryId.value)) {
        fallbackId = items.some((l) => l.id === defaultLibraryId.value)
          ? defaultLibraryId.value
          : items[0].id
      }
      return items
    } finally {
      loading.value = false
      if (fallbackId) {
        await switchLibrary(fallbackId, { force: true, skipGuard: true })
      }
    }
  }

  async function init() {
    try {
      const items = await fetchLibraries()
      const stored = safeGetStorage(currentUserStorageKey())
      let nextId = ''
      if (stored && items.some((l) => l.id === stored)) {
        nextId = stored
      } else if (defaultLibraryId.value && items.some((l) => l.id === defaultLibraryId.value)) {
        nextId = defaultLibraryId.value
      } else if (items.length > 0) {
        nextId = items[0].id
      }
      _applyActiveId(nextId)
      loaded.value = true
      if (!isOwner.value) {
        crossLibrarySearch.value = false
      }
    } catch {
      // 拉取库列表失败不打挂首屏初始化（保持 fail-closed）
      loaded.value = false
    }
  }

  async function switchLibrary(targetId, opts = {}) {
    const clean = targetId ? String(targetId) : ''
    if (!clean) return false
    if (!opts.force && clean === activeLibraryId.value) return false

    if (!opts.skipGuard) {
      for (const guard of beforeSwitchGuards) {
        const ok = await guard(clean)
        if (ok === false) return false
      }
    }

    _applyActiveId(clean)
    clearLockTimers()
    nodeLocks.value = {}

    if (!isOwner.value) {
      crossLibrarySearch.value = false
    }

    libraryEpoch.value += 1

    if (opts.syncChat !== false) {
      for (const handler of afterSwitchHandlers.values()) {
        try {
          await handler(clean)
        } catch {
          // 单个订阅方失败不阻断切库主流程
        }
      }
    }
    return true
  }

  function setCrossLibrarySearch(enabled) {
    crossLibrarySearch.value = isOwner.value ? !!enabled : false
  }

  function applyLockEvent(payload) {
    if (!payload || !payload.node_id) return
    const nodeId = String(payload.node_id)
    // 忽略非当前活跃库的锁事件噪音
    if (payload.library_id && activeLibraryId.value && payload.library_id !== activeLibraryId.value) {
      return
    }

    _clearLockTimer(nodeId)

    if (!payload.locked) {
      if (nodeId in nodeLocks.value) {
        const next = { ...nodeLocks.value }
        delete next[nodeId]
        nodeLocks.value = next
      }
      return
    }

    const ttlSec = Math.max(0, Number(payload.ttl_seconds) || 0)
    nodeLocks.value = {
      ...nodeLocks.value,
      [nodeId]: {
        locked: true,
        node_id: nodeId,
        library_id: payload.library_id || activeLibraryId.value,
        holder_id: payload.holder_id ?? null,
        holder_name: payload.holder_name || '',
        section_id: payload.section_id || '',
        expires_at: payload.expires_at || '',
        ttl_seconds: ttlSec,
        is_mine: !!payload.is_mine,
        reason: payload.reason || '',
      },
    }

    // 严格按服务端 ttl_seconds 调度本地超时清理（不依赖客户端本地墙钟，防时钟偏移粘死）
    if (ttlSec > 0) {
      const timer = setTimeout(() => {
        lockTimers.delete(nodeId)
        if (nodeId in nodeLocks.value) {
          const next = { ...nodeLocks.value }
          delete next[nodeId]
          nodeLocks.value = next
        }
      }, ttlSec * 1000)
      lockTimers.set(nodeId, timer)
    }
  }

  /** 一键 Fork 源库 → 刷新库列表 → 自动切入新库（带稳定 Idempotency-Key） */
  async function forkAndSwitch(sourceLibraryId, payload = {}, idempotencyKey = makeIdempotencyKey('fork')) {
    const { data } = await forkLibrary(sourceLibraryId, payload, idempotencyKey)
    clearPlazaCache()
    await fetchLibraries()
    const newLib = data?.library
    if (newLib?.id) {
      await switchLibrary(newLib.id, { force: true })
    }
    return data
  }

  function reset() {
    clearLockTimers()
    clearPlazaCache()
    libraries.value = []
    activeLibraryId.value = ''
    defaultLibraryId.value = ''
    loaded.value = false
    loading.value = false
    crossLibrarySearch.value = false
    nodeLocks.value = {}
    setActiveLibraryId('')
  }

  return {
    // state
    libraries,
    activeLibraryId,
    defaultLibraryId,
    loaded,
    loading,
    crossLibrarySearch,
    libraryEpoch,
    nodeLocks,
    // getters
    activeLibrary,
    activeRole,
    isOwner,
    canWrite,
    canStudy,
    effectiveCrossLibrary,
    ownedLibraries,
    sharedLibraries,
    // actions
    init,
    fetchLibraries,
    switchLibrary,
    setCrossLibrarySearch,
    applyLockEvent,
    clearLockTimers,
    registerBeforeSwitchGuard,
    registerAfterSwitchHandler,
    forkAndSwitch,
    reset,
  }
})
