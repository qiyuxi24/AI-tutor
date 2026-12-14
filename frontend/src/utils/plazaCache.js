/**
 * plazaCache.js — 知识库广场模块级 SWR 缓存（按当前用户隔离）
 *
 * 目的：
 *   - 重新进入「广场」或切回已浏览筛选条件时立即绘制缓存内容，彻底消除骨架屏闪烁。
 *   - 切换账号 / 登出 / 发布 / 撤回 / 更新 / 删除 / Fork 时调用 clearPlazaCache() 立即失效。
 *   - 纯 JS 模块，无 Vue SFC 依赖，避免 authStore / libraryStore / 弹窗产生循环引用。
 */

const MAX_LIST_ENTRIES = 30

let cacheOwnerKey = ''
let subjectsCache = null
const listCache = new Map()

/**
 * 推导当前用户缓存隔离键（优先 authStore.user，回退 localStorage.ai_tutor_user）。
 *
 * @param {object | null | undefined} authUser
 * @returns {string}
 */
export function getPlazaCacheUserKey(authUser = null) {
  if (authUser) {
    const uid = authUser.id ?? authUser.user_id ?? ''
    if (uid !== '' || authUser.username) {
      return `${uid}:${authUser.username ?? ''}`
    }
  }
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem('ai_tutor_user') : null
    const parsed = raw ? JSON.parse(raw) : null
    if (parsed) {
      const uid = parsed.id ?? parsed.user_id ?? ''
      if (uid !== '' || parsed.username) {
        return `${uid}:${parsed.username ?? ''}`
      }
    }
  } catch {
    // 本地存储不可读或损坏时静默回退匿名键
  }
  return 'anonymous'
}

export function makePlazaQueryKey({
  q = '',
  subject = '',
  sort = 'popular',
  page = 1,
  page_size = 12,
} = {}) {
  return JSON.stringify([
    String(q ?? '').trim(),
    String(subject ?? ''),
    String(sort || 'popular'),
    Number(page) || 1,
    Number(page_size) || 12,
  ])
}

export function clearPlazaCache() {
  cacheOwnerKey = ''
  subjectsCache = null
  listCache.clear()
}

function ensureOwner(userKey) {
  const key = String(userKey || 'anonymous')
  if (cacheOwnerKey && cacheOwnerKey !== key) {
    clearPlazaCache()
  }
  cacheOwnerKey = key
}

export function readPlazaCache(userKey, queryKey) {
  const key = String(userKey || 'anonymous')
  if (cacheOwnerKey && cacheOwnerKey !== key) {
    clearPlazaCache()
    return { subjects: null, list: null }
  }
  if (!cacheOwnerKey) {
    return { subjects: null, list: null }
  }
  const listEntry = queryKey ? listCache.get(queryKey) || null : null
  return {
    subjects: subjectsCache ? subjectsCache.map((s) => ({ ...s })) : null,
    list: listEntry
      ? {
          items: listEntry.items.map((item) => ({ ...item })),
          pagination: { ...listEntry.pagination },
          ts: listEntry.ts,
        }
      : null,
  }
}

export function writePlazaSubjectsCache(userKey, subjects) {
  ensureOwner(userKey)
  subjectsCache = Array.isArray(subjects) ? subjects.map((s) => ({ ...s })) : []
}

export function writePlazaListCache(userKey, queryKey, { items, pagination }) {
  ensureOwner(userKey)
  if (!queryKey) return
  if (listCache.has(queryKey)) {
    listCache.delete(queryKey)
  } else if (listCache.size >= MAX_LIST_ENTRIES) {
    const oldestKey = listCache.keys().next().value
    if (oldestKey !== undefined) listCache.delete(oldestKey)
  }
  listCache.set(queryKey, {
    items: Array.isArray(items) ? items.map((item) => ({ ...item })) : [],
    pagination: pagination ? { ...pagination } : { page: 1, page_size: 12, total_items: 0, total_pages: 1 },
    ts: Date.now(),
  })
}
