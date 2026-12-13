import { apiClient } from './index.js'

const enc = (v) => encodeURIComponent(String(v ?? ''))

/** 生成稳定幂等键（用于 Fork 防双击重复扣次与建库） */
export function makeIdempotencyKey(prefix = 'fork') {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}_${crypto.randomUUID()}`
  }
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
}

// ═══ 知识库 CRUD 与发布 / Fork ═══

/** 列出当前用户的自有库与受邀协作库 */
export const listLibraries = (params = { page_size: 100 }) =>
  apiClient.get('/api/v1/libraries', { params })

/** 创建新的私密知识库 */
export const createLibrary = (payload) =>
  apiClient.post('/api/v1/libraries', payload)

/** 获取单个知识库详情 */
export const getLibrary = (libraryId) =>
  apiClient.get(`/api/v1/libraries/${enc(libraryId)}`)

/** 部分更新知识库元信息（name / subject / description） */
export const updateLibrary = (libraryId, payload) =>
  apiClient.patch(`/api/v1/libraries/${enc(libraryId)}`, payload)

/** 删除知识库并全介质清理（至少保留 1 个自有库） */
export const deleteLibrary = (libraryId) =>
  apiClient.delete(`/api/v1/libraries/${enc(libraryId)}`)

/** 发布到知识库广场 */
export const publishLibrary = (libraryId, payload = {}) =>
  apiClient.post(`/api/v1/libraries/${enc(libraryId)}/publish`, payload)

/** 从广场撤回为私有 */
export const unpublishLibrary = (libraryId) =>
  apiClient.post(`/api/v1/libraries/${enc(libraryId)}/unpublish`)

/** 一键 Fork 知识库为自己的私有库（带 Idempotency-Key 防重复） */
export const forkLibrary = (libraryId, payload = {}, idempotencyKey = makeIdempotencyKey('fork')) =>
  apiClient.post(`/api/v1/libraries/${enc(libraryId)}/fork`, payload, {
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {},
  })

// ═══ 知识库广场（只读发现与预览）═══

/** 分页浏览广场公开知识库 */
export const listPlazaLibraries = (params = {}) =>
  apiClient.get('/api/v1/plaza', { params })

/** 获取广场公开库学科聚合计数 */
export const listPlazaSubjects = () =>
  apiClient.get('/api/v1/plaza/subjects')

/** 获取公开库只读脱敏预览（图谱 + 资料树 + 样例题目） */
export const getPlazaDetail = (libraryId) =>
  apiClient.get(`/api/v1/plaza/${enc(libraryId)}`)

// ═══ 协作成员管理 ═══

/** 列出库所有者与协作成员 */
export const listLibraryMembers = (libraryId) =>
  apiClient.get(`/api/v1/libraries/${enc(libraryId)}/members`)

/** 按用户名邀请或更新协作者角色 */
export const addLibraryMember = (libraryId, payload) =>
  apiClient.post(`/api/v1/libraries/${enc(libraryId)}/members`, payload)

/** 修改协作者角色（editor ↔ viewer） */
export const updateLibraryMemberRole = (libraryId, memberUserId, role) =>
  apiClient.patch(`/api/v1/libraries/${enc(libraryId)}/members/${enc(memberUserId)}`, { role })

/** 移除协作者（仅 owner）或成员主动退出 */
export const removeLibraryMember = (libraryId, memberUserId) =>
  apiClient.delete(`/api/v1/libraries/${enc(libraryId)}/members/${enc(memberUserId)}`)

// ═══ 邀请码生命周期 ═══

/** 列出库下未撤销的邀请码 */
export const listLibraryInvites = (libraryId) =>
  apiClient.get(`/api/v1/libraries/${enc(libraryId)}/invites`)

/** 生成 128-bit 邀请码 */
export const createLibraryInvite = (libraryId, payload = {}) =>
  apiClient.post(`/api/v1/libraries/${enc(libraryId)}/invites`, payload)

/** 撤销邀请码 */
export const revokeLibraryInvite = (libraryId, code) =>
  apiClient.delete(`/api/v1/libraries/${enc(libraryId)}/invites/${enc(code)}`)

/** 输入邀请码加入知识库 */
export const acceptLibraryInvite = (code) =>
  apiClient.post(`/api/v1/libraries/invites/${enc(code)}/accept`)

// ═══ Fork 血缘与贡献者统计 ═══

/** 获取知识库祖先链、公开派生与贡献者节点统计 */
export const getLibraryLineage = (libraryId) =>
  apiClient.get(`/api/v1/libraries/${enc(libraryId)}/lineage`)

// ═══ 节点编辑锁（多人共写防冲突）═══

/** 查询节点当前编辑锁 */
export const getNodeLock = (nodeId) =>
  apiClient.get(`/api/v1/knowledge/node/${enc(nodeId)}/lock`)

/** 原子抢锁或续约（{ section_id?, ttl_seconds?, lock_token? }，支持显式指定 libraryId 防切库错路） */
export const acquireNodeLock = (nodeId, payload = {}, opts = {}) =>
  apiClient.post(`/api/v1/knowledge/node/${enc(nodeId)}/lock`, payload, {
    headers: opts?.libraryId ? { 'X-Library-Id': opts.libraryId } : {},
  })

/** 释放节点锁（持锁人携带 lock_token 释放，owner 可不带 token 强释；支持显式 libraryId） */
export const releaseNodeLock = (nodeId, lockToken = null, opts = {}) =>
  apiClient.delete(`/api/v1/knowledge/node/${enc(nodeId)}/lock`, {
    params: lockToken ? { lock_token: lockToken } : {},
    headers: opts?.libraryId ? { 'X-Library-Id': opts.libraryId } : {},
  })

/**
 * 页面卸载（pagehide / beforeunload）尽力释锁：
 * fetch(..., { method: 'DELETE', keepalive: true }) 允许在关闭标签页瞬间发出请求。
 */
export function releaseNodeLockKeepalive(nodeId, lockToken, libraryId = '') {
  if (!nodeId || typeof fetch !== 'function') return
  const token = typeof localStorage !== 'undefined' ? localStorage.getItem('ai_tutor_token') : ''
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`
  if (libraryId) headers['X-Library-Id'] = libraryId
  const qs = lockToken ? `?lock_token=${enc(lockToken)}` : ''
  try {
    fetch(`/api/v1/knowledge/node/${enc(nodeId)}/lock${qs}`, {
      method: 'DELETE',
      headers,
      keepalive: true,
    }).catch(() => {})
  } catch {
    // 卸载窗口静默兜底
  }
}
