import { apiClient } from './index.js'

// ═══ 知识库：用户上传文件的目录树管理 ═══

/** 获取目录树（嵌套结构） */
export const getKbTree = () => apiClient.get('/api/v1/kb/tree')

/** 新建文件夹 */
export const createKbFolder = (name, parentId = null) =>
  apiClient.post('/api/v1/kb/folder', { name, parent_id: parentId })

/** 上传文件到指定文件夹（自动解析 + 向量化） */
export const uploadKbFile = (file, parentId = null) => {
  const form = new FormData()
  form.append('file', file)
  const params = parentId ? { parent_id: parentId } : {}
  return apiClient.post('/api/v1/kb/upload', form, {
    params,
    headers: { 'Content-Type': 'multipart/form-data' },
    // 上传 = 解析 + 分块 + 嵌入，扫描版 PDF 会走逐页 OCR，分钟级很正常。
    // 120s 会把请求掐断（后端 CancelledError → 索引半途而废，目录里留下无索引的孤儿文件），
    // 所以给足 10 分钟；真正的进度反馈应由上传接口自己给，不能靠超时。
    timeout: 600000,
  })
}

/** 删除文件/文件夹（递归） */
export const deleteKbNode = (nodeId) =>
  apiClient.delete(`/api/v1/kb/node/${nodeId}`)

/** 将自有单个资料或文件夹子树移到另一自有知识库（不触碰/不合并图谱） */
export const moveKbNodeToLibrary = (nodeId, targetLibraryId, targetParentId = null) => {
  const body = { target_library_id: targetLibraryId }
  if (targetParentId != null) body.target_parent_id = targetParentId
  return apiClient.post(`/api/v1/kb/node/${nodeId}/move-library`, body)
}

/**
 * 读取文件节点已解析的正文（只读预览，不改库）
 * resp: { status, node_id, name, markdown, chars, total_chars, truncated, editable }
 * 默认截断到后端 KB_PREVIEW_MAX_CHARS：chars < total_chars 即"看到的不是全文"。
 * `full=true` 返回全文 —— **编辑器必须用它**，截断的正文一旦保存就是数据丢失。
 */
export const getKbNodeText = (nodeId, full = false) =>
  apiClient.get(`/api/v1/kb/node/${nodeId}/text`, { params: full ? { full: true } : {} })

/**
 * 覆盖文件节点的正文（知识库阅读器保存）
 * 后端只允许 .md/.markdown/.txt；同时写库（extract_text）与原件字节，索引在后台重建
 * resp: { status, node_id, name, chars, total_chars, bytes, truncated }
 */
export const saveKbNodeText = (nodeId, content) =>
  apiClient.put(`/api/v1/kb/node/${nodeId}/text`, { content })

/**
 * 读取文件节点上传时的**原件字节**（真预览：PDF / Word / Excel / 图片用它渲染）
 * resp: Blob（responseType 指定，字符串直链拿不到 Authorization 头）
 * 历史文件（2026-09-28 前上传）没存原件 → 404，调用方回退 getKbNodeText 的正文预览
 */
export const getKbNodeRaw = (nodeId) =>
  apiClient.get(`/api/v1/kb/node/${nodeId}/raw`, {
    responseType: 'blob',
    // 扫描版 PDF 几十 MB，默认 300s 够用；这里不额外放大
  })

/** 在目录范围内语义检索 */
export const searchKb = (q, nodeId = null, topK = 5) => {
  const params = { q, top_k: topK }
  if (nodeId) params.node_id = nodeId
  return apiClient.get('/api/v1/kb/search', { params })
}

/** 知识库索引统计 */
export const getKbStats = () => apiClient.get('/api/v1/kb/stats')

// ═══ 视频课程导入（链接 → 讲义 → 知识库）═══

/**
 * 探测导入所需的外部依赖（yt-dlp / ffmpeg / 转写模型名 / B站登录态）
 * resp: { yt_dlp, ffmpeg, asr_model, cookie, cookie_source, cookie_browser }
 *   cookie_source ∈ env（手贴）/ file（BILI_COOKIE_FILE）/ saved（扫码落盘）/ browser / ''
 * 用于提前提示，避免用户白等一个注定失败的任务；**能否提交由后端判定**，这里只展示
 */
export const probeLectureImport = () => apiClient.get('/api/v1/kb/import/probe')

// ═══ B 站扫码登录（会员课 / AI 总结字幕需要登录态）═══

/**
 * 取登录二维码（凭证只留在服务端，这里只拿到图片与轮询键）
 * resp: { qrcode_key, image }   image = data:image/png;base64,…
 */
export const biliLoginQrcode = () => apiClient.get('/api/v1/kb/bili/login/qrcode')

/**
 * 轮询扫码状态
 * resp: { status: 'waiting'|'scanned'|'expired'|'success'|'error', message, saved }
 * success 时凭证已落盘（data/bili/cookies.txt）→ 重新 probe 即可看到「已登录（扫码）」
 */
export const biliLoginPoll = (qrcodeKey) =>
  apiClient.get('/api/v1/kb/bili/login/poll', { params: { qrcode_key: qrcodeKey } })

/**
 * 导入课程链接为讲义（**入队即返回**，队列串行处理）
 * payload: { url?, urls?: string[], parent_id?, transcript_source?, asr_model?,
 *            languages?, expand?, slides?, level? }
 *   level = 'lecture'（默认，字幕/转写完成后直接出结构化讲义）/ 'transcript'
 *   （只存转写稿，省模型额度）—— 对应后端 `import_tasks.lecture_level`。
 * resp: { status: 'queued', task_id, items, title, parent_id, message }
 *
 * 收纳（后端做，前端不用管）：合集 → `视频课程/{合集}/NN {集标题}/讲义.md`，
 * 单集 → `视频课程/{视频标题}/讲义.md`，复用知识库同一棵目录树。
 *
 * 三条 SSE 通知（都在 chatStore 里消费）：
 *   - `import_progress` { task_id, item_id, item_index, item_total, stage, sub_index?, sub_total? }
 *     —— **瞬态**（后端只把 stage 落库，段内进度不落）；stage 里的 `structure`
 *     是「生成讲义」（语义切片 + 逐点成文），`sub_*` 是这一集已写好几段
 *   - `kb_updated` { node_id, filename, title } —— 已落库，离线也能补拉
 *   - `error` { message } —— 已落库
 * 400 = 缺 yt-dlp 等前置条件 / 没有链接（detail 给原因）
 */
export const importLecture = (payload) =>
  apiClient.post('/api/v1/kb/import/lecture', payload, { timeout: 60000 })

/**
 * 导入前预检（**可选**，不建任务）：标题 / 集数 / 总时长 / 有没有字幕 / 缺哪些依赖。
 * payload: { url?, urls?, transcript_source?, asr_model?, expand?, slides? }
 * resp: { links: [{ url, title, episodes, duration_secs, subtitle, sampled, missing[], note }],
 *         deps: { yt_dlp, ffmpeg, asr_model, cookie, cookie_source } }
 * 会联网（每条链接一次 view 接口 + B站字幕抽查），所以只在用户点「先检查」时调。
 */
export const inspectLecture = (payload) =>
  apiClient.post('/api/v1/kb/import/inspect', payload, { timeout: 120000 })

/**
 * 导入队列快照：任务 + 分集 + 每任务耗时/剩余估计。
 * resp: { tasks: [{ id, title, status, total, done, failed, elapsed_secs,
 *                   eta_secs, running_secs, avg_item_secs,
 *                   items: [{ id, url, title, status, stage, duration_secs, error, ... }] }] }
 * **前端唯一真相**：SSE 只用于即时刷新，刷新/换设备后靠它还原现场。
 */
export const listLectureTasks = (limit = 20) =>
  apiClient.get('/api/v1/kb/import/tasks', { params: { limit } })

/** 队列操作：pause / resume / cancel / retry（整批重试失败分集） */
export const lectureTaskAction = (taskId, action) =>
  apiClient.post(`/api/v1/kb/import/tasks/${taskId}/${action}`)

/** 分集操作：retry（只认失败的）/ cancel（只认还没开跑的） */
export const lectureItemAction = (taskId, itemId, action) =>
  apiClient.post(`/api/v1/kb/import/tasks/${taskId}/items/${itemId}/${action}`)

/** 调整待办分集顺序（delta: -1 上移 / +1 下移） */
export const reorderLectureItem = (taskId, itemId, delta) =>
  apiClient.post(`/api/v1/kb/import/tasks/${taskId}/reorder`,
    { item_id: itemId, delta })

// ═══ 节点小节化：小节正文按需读取 / 生成 / 删除 ═══

/** 读取单个知识点详情（老单 MD 刷新最新正文/版本号与署名用） */
export const fetchNodeDetail = (nodeId) =>
  apiClient.get(`/api/v1/knowledge/node/${encodeURIComponent(nodeId)}`)

/**
 * 读取单个小节正文（懒加载：点开哪节读哪节，不一次拉全部）
 * resp: { id, title, kind, status, content }
 */
export const fetchNodeSection = (nodeId, sectionId) =>
  apiClient.get(`/api/v1/knowledge/node/${nodeId}/section/${sectionId}`)

/** 删除单个小节 resp: { deleted: bool } */
export const deleteNodeSection = (nodeId, sectionId) =>
  apiClient.delete(`/api/v1/knowledge/node/${nodeId}/section/${sectionId}`)

/**
 * 覆盖单个小节的正文（节点详情阅读器保存）
 *
 * 为什么不能用 `PUT /knowledge/node/{id}`：那条写的是 `nodes/{id}.md`，对有小节的节点
 * 来说是**没人会读的孤儿文件**（小节化后正文在多个平行 MD 里，没有主文件）。
 * 后端 `write_section` 同时把该节标 filled、刷新 updated_at，并触发节点重索引。
 * resp: { status, node_id, section_id, chars, total_chars }；节点/小节不存在 → 404，超长 → 400
 */
export const saveNodeSection = (nodeId, sectionId, content, expectedVersion = null) => {
  const body = { content }
  if (expectedVersion != null) body.expected_version = expectedVersion
  return apiClient.put(`/api/v1/knowledge/node/${nodeId}/section/${sectionId}`, body)
}

/**
 * 列出节点下的试题（懒加载：打开节点详情时才请求，不随图谱列表批量拉）
 * resp: { node_id, quizzes: [{ id, type, question, difficulty, knowledge_point,
 *         section_id, source_docs, wrong, created_at }] }
 * `source_docs` = 题目来源文件 `[{doc_id, doc_name}]`；`section_id` 非空即挂在该小节下。
 * `wrong=true` = 该题**最近一次作答为错**（错题本派生口径：不建表不加列，订正答对后
 * 自动变 false，前端据此在侧边栏显示「答错过」角标）。
 * 节点不存在 → 404；题库读取异常 → quizzes: []
 */
export const fetchNodeQuizzes = (nodeId) =>
  apiClient.get(`/api/v1/knowledge/node/${nodeId}/quizzes`)

/**
 * 针对某个小节出一道题（后台生成，约 40s 后推 quiz_ready；题目自动挂到该节）
 * resp: { status, node_id, section_id }；节点/小节不存在 → 404；已在出题 → 409
 */
export const generateSectionQuiz = (nodeId, sectionId) =>
  apiClient.post(`/api/v1/knowledge/node/${nodeId}/section/${sectionId}/quiz`)

/**
 * 标记小节的**学习状态**（已懂 / 不懂 / 已读完 / 出题通过）—— **用户**手动标记的唯一入口
 * payload: { mark?: 'unknown'|'understood'|'confused', read?: bool, passed?: bool }
 *   · understood（已懂）**不直接算通过**：“去学习”进对话时会先出题验证，答对才算 passed；
 *   · confused（不懂）：“去学习”按顺序从这类小节开始讲；
 *   · read：用户手动勾选“我已读完”（不做自动推断，只看用户的勾）。
 * 后端会把本次标记的来源写成 `learn.mark_by='user'`（AI 讲完自动记的是 'ai'，走工具
 * `mark_section_understood`，不经过本接口）—— 前端据此区分提示语。
 * resp: { section_id, learn, mastery, progress }；节点/小节不存在 → 404，mark 非法 → 400
 * 注意：全部小节 passed 时后端会把节点掌握度**直接置 100**，前端要刷图谱。
 */
export const updateSectionLearn = (nodeId, sectionId, payload) =>
  apiClient.put(`/api/v1/knowledge/node/${nodeId}/section/${sectionId}/learn`, payload)

/**
 * 反查「这份资料影响了哪些图谱节点」（右键文件 → 在图谱中显示）
 * docId = KB 的 file 节点 id（与来源条目里的 doc_id 同一个命名空间）
 * resp: { doc_id, subjects: [...], nodes: [{id, name, subject}] }
 * 没建过图的文件 → nodes: []（正常，不是错误）
 */
export const fetchSourceNodes = (docId) =>
  apiClient.get(`/api/v1/knowledge/source/${docId}/nodes`)

// ═══ 视频课时页（一课 = 一串知识点，每点带时间锚点 + 幻灯片截图）═══
//
// 契约要点（前端据此写死，改动需与后端同步）：
//   · `t_label`（`12:34` / `1:02:05`）与 `t_url`（B站 `?p=N&t=S` / YouTube `?t=S` 的差异）
//     **都由后端算好**，前端直接用，不自己拼时间参数；
//   · `slide_url` 是需要鉴权的接口，`<img src>` 带不上 JWT → 必须走 objectURL
//     （写法见 components/KbTextPreviewDialog.vue 的 hydrateImages）；
//   · `structured=false` 时 `segments` 为空数组但 `watch_url` 仍可能有值 ——
//     页面要给「结构化这集」入口，而不是白屏。

/**
 * 课时详情（主接口）
 * resp: { doc_id, title, url, platform, uploader, duration, structured, watch_url,
 *         segments: [{ seq, title, kind, brief, t_start, t_end, t_label, t_url,
 *                      slide_url, node_id, node_ok, content? }] }
 */
export const getLectureDetail = (docId) => apiClient.get(`/api/v1/kb/lecture/${docId}`)

/**
 * 原始时间线（调试 / 转录对照用）
 * resp: { cues: [{ start, end, text, raw }], frames: [{ t, image }] }
 * `raw` 是 ASR 原文、`text` 是校对后文本（两者可能不同，对照视图的看点就在差异）
 */
export const getLectureTimeline = (docId) => apiClient.get(`/api/v1/kb/lecture/${docId}/timeline`)

/**
 * 重跑结构化（后台任务）
 * resp: { status: 'accepted' } —— **长任务，结果不从响应返回**：
 * 调用方必须轮询 `getLectureDetail` 直到 `structured` 变 true（或超时退出）。
 */
export const restructureLecture = (docId) =>
  apiClient.post(`/api/v1/kb/lecture/${docId}/restructure`)

/**
 * 反查「这个知识节点出现在哪些视频的哪一分钟」
 * resp: { sources: [{ doc_id, doc_name, locator, t_label, t_url, title }] }
 * `t_url` 可能是空串（该资料没有视频链接，如普通 PDF）→ 只显示文字，不给链接
 */
export const getNodeVideoSources = (nodeId) =>
  apiClient.get(`/api/v1/knowledge/node/${encodeURIComponent(nodeId)}/video-sources`)
