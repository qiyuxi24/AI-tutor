/**
 * librarySubjects.js — 知识库多学科标签纯辅助函数（单一事实源）
 *
 * 与后端多学科契约对齐：
 *   - 每库最多 5 个学科标签（MAX_LIBRARY_SUBJECTS = 5）
 *   - 单标签最多 24 字符（MAX_SUBJECT_LEN = 24）
 *   - 向后兼容旧字段 `subject`：优先消费 `subjects`，为空时回退 `[subject]`
 */

export const MAX_LIBRARY_SUBJECTS = 5
export const MAX_SUBJECT_LEN = 24

function truncateTag(raw) {
  const trimmed = String(raw ?? '').trim()
  if (!trimmed) return ''
  const chars = Array.from(trimmed)
  if (chars.length <= MAX_SUBJECT_LEN) return trimmed
  return chars.slice(0, MAX_SUBJECT_LEN).join('').trim()
}

/**
 * 规范化学科标签输入：去空白、按 24 字符截断、保序去重并限制总数。
 * 支持数组或以中英文逗号分隔的字符串。
 *
 * @param {string[] | string | null | undefined} list
 * @param {{ maxCount?: number }} [opts]
 * @returns {string[]}
 */
export function normalizeSubjectsInput(list, opts = {}) {
  const maxCount = opts.maxCount ?? MAX_LIBRARY_SUBJECTS
  let rawItems = []
  if (Array.isArray(list)) {
    rawItems = list
  } else if (typeof list === 'string') {
    rawItems = list.split(/[,，\n]/)
  } else {
    return []
  }

  const seen = new Set()
  const out = []
  for (const item of rawItems) {
    const clean = truncateTag(item)
    if (!clean || seen.has(clean)) continue
    seen.add(clean)
    out.push(clean)
    if (out.length >= maxCount) break
  }
  return out
}

/**
 * 从知识库摘要/分享卡片对象解析多学科标签数组（兼容 legacy `subject` 单字段）。
 *
 * @param {object | null | undefined} lib
 * @returns {string[]}
 */
export function resolveLibrarySubjects(lib) {
  if (!lib || typeof lib !== 'object') return []
  if (Array.isArray(lib.subjects)) {
    const normalized = normalizeSubjectsInput(lib.subjects)
    if (normalized.length > 0) return normalized
  }
  if (typeof lib.subject === 'string' && lib.subject.trim()) {
    return normalizeSubjectsInput([lib.subject])
  }
  return []
}

/**
 * 将多学科列表切分为可见标签 + `+N` 溢出徽标数据（供卡片、下拉列表、IM 卡片复用）。
 *
 * @param {object | string[] | null | undefined} libOrList
 * @param {number} [maxVisible=3]
 */
export function splitDisplaySubjects(libOrList, maxVisible = 3) {
  const all = Array.isArray(libOrList)
    ? normalizeSubjectsInput(libOrList)
    : resolveLibrarySubjects(libOrList)
  const cap = Math.max(1, Number(maxVisible) || 3)
  const visible = all.slice(0, cap)
  const hidden = all.slice(cap)
  return {
    all,
    visible,
    overflowCount: hidden.length,
    overflowTitle: hidden.join('、'),
    allTitle: all.join('、'),
  }
}
