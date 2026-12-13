/**
 * libraryContext.js — 零依赖的活跃知识库 ID 共享容器
 *
 * 为什么独立成模块：
 *   api/index.js 的请求拦截器需要同步读取当前活跃库 ID 以注入 `X-Library-Id`，
 *   而 libraryStore / authStore 需要写入它；独立模块彻底打断 api ↔ store 的循环依赖，
 *   同时也避免存量单测 mock `../api/index.js` 时丢失导出。
 */
let _activeLibraryId = ''

export function getActiveLibraryId() {
  return _activeLibraryId
}

export function setActiveLibraryId(id) {
  _activeLibraryId = id ? String(id).trim() : ''
}
