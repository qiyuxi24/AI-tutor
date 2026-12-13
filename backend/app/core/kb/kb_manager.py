"""
知识库管理器：编排用户上传文档的解析、分块、向量化与检索

职责：
- 接收上传文件 → 解析为纯文本 → 分块 → 向量化（阿里云 embedding）→ 入库
- 支持按目录范围（文件夹/文件）检索文档片段
- 与知识图谱 RAG（rag_manager）完全分离

数据流：
    上传文件
      → KbStore.add_file（存元数据+解析文本）
      → 分块（通用分块器）
      → 向量化（text-embedding-v4）
      → DocVectorStore.upsert_chunk（写向量）

    对话检索
      → 用户勾选目录 → KbStore.collect_descendant_files 得到文件节点ID列表
      → search(user_id, query, node_ids=范围) 只检索范围内片段
      → 注入系统提示词
"""

import asyncio
import logging
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Optional

from app.core import storage
from app.core.llm import embed_texts    # 嵌入唯一出口：llm/embed.py（模型名/截断/失败兜底集中一处）
from app.core.kb.kb_store import KbStore
from app.core.kb.doc_vector_store import DocVectorStore
from app.core.kb.parsers.base import PAGE_MARKER_RE   # 页标记契约唯一来源（parsers/base.py）
from app.core.hybrid_search.whoosh_index import SparseIndex
from app.core.hybrid_search.fusion import DEFAULT_ALPHA, fuse

logger = logging.getLogger("ai-tutor")

MIN_SCORE = 0.25
# 不限范围（没选任何资料）时的**加严**阈值：全局检索最容易"动不动就把整个知识库翻一遍"，
# 一次沾边的词面命中就能把一堆无关片段塞进提示词（噪声代价高，Chroma 实测 1 个干扰项即有害）。
# 用户**显式选了范围**时不加严 —— 那是他自己圈定的资料，宁多勿漏。
UNSCOPED_MIN_SCORE = 0.40        # 向量腿余弦下限（范围化时用 MIN_SCORE=0.25）
# BM25 腿不能套绝对下限：`min(1, s/(s+1))` 把 s≫1 全压到 0.9+（实测同一查询的三条命中
# 是 0.8783/0.8755/0.8750），绝对阈值分不开"真相关"和"只共享一个 bigram"（实测
# "排序算法复杂度" 会带出 0.8032 的死锁文档）。故用**相对阈值**：只留 ≥ 最优分 × 该比例。
UNSCOPED_BM25_REL_RATIO = 0.90   # 范围化时 = 1.0（有词面匹配即算，不做相对裁剪）
# B2.3 入库文本质量下限：解析文本低于该长度视为「图片型/扫描件/不可解析」，拒绝入库
MIN_PARSE_TEXT_LEN = 200
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tiff", ".gif")
# 宽召回候选池大小：向量/BM25 各取多少进融合（业界标准 30~50，取 30 较保守）
RECALL_TOP_K = 30
# 通用分块参数
CHUNK_SIZE = 500        # 目标分块字符数
CHUNK_OVERLAP = 50      # 相邻分块重叠，保证语义连续性

# 父级扩展（Parent-Child）参数
PARENT_EXPAND_CHARS = 1500   # 每个命中子块最多回溯到的父文本字符数（固定预算，父级扩展是预算决策非固定动作）
PARENT_MAX_BLOCKS = 8        # 最多拼接的相邻块数（防止极端长文件拼接过多）

# 数据目录：data/kb（取径的唯一声明处 = core/storage.py）
_KB_DIR = storage.kb_dir()


# 标题行识别：Markdown ATX 标题、电子书章节行（book.py 产物「【第 N 章：标题】」）
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(\S.*)$")
_BOOK_CHAPTER_RE = re.compile(r"^【第\s*\d+\s*章[:：].*】$")


def _match_heading(line: str) -> Optional[tuple[int, str]]:
    """识别标题行 → (层级, 标题文本)；非标题返回 None"""
    s = line.strip()
    m = _MD_HEADING_RE.match(s)
    if m:
        return len(m.group(1)), m.group(2).strip()
    if _BOOK_CHAPTER_RE.match(s):
        return 1, s
    return None


def _top_relative_ids(results: list[dict], ratio: float) -> set:
    """
    取「分数 ≥ 最优分 × ratio」的 chunk_id 集合（相对阈值）。

    为什么不用绝对阈值：BM25 的 `min(1, s/(s+1))` 把 s≫1 全压到 0.9+，实测同一查询的
    三条命中也只差 0.003（0.8783/0.8755/0.8750），而"只共享一个 bigram"的噪声能到
    0.80 —— 绝对下限卡在两者之间既不可靠也不可维护（语料一变位置就漂）。
    相对阈值只表达一件事：**和这次查询的最佳命中差太远的，别进上下文**。
    """
    if not results:
        return set()
    best = max((r.get("score", 0.0) or 0.0) for r in results)
    if best <= 0:
        return set()
    floor = best * ratio
    return {r.get("chunk_id") for r in results if (r.get("score", 0.0) or 0.0) >= floor}


def _iter_paragraphs(text: str) -> list[tuple[str, Optional[int], tuple[str, ...], bool]]:
    """
    按「连续非空行」切段，同时跟踪页标记与标题层级。

    产出: [(段落文本, 页码 or None, 标题层级路径, 是否标题行), ...]
    页标记行（`<<<PAGE n>>>`）不产出段落，只更新当前页码 —— 标记不进检索正文。
    """
    page: Optional[int] = None
    path: tuple[str, ...] = ()
    stack: list[tuple[int, str]] = []   # 标题栈 (层级, 标题)，用于生成层级路径
    buf: list[str] = []
    out: list[tuple[str, Optional[int], tuple[str, ...], bool]] = []

    def flush() -> None:
        nonlocal buf
        para = "\n".join(buf).strip()
        buf = []
        if para:
            out.append((para, page, path, False))

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            flush()
            continue
        marker = PAGE_MARKER_RE.match(line.strip())
        if marker:
            flush()
            page = int(marker.group(1))
            continue
        heading = _match_heading(line)
        if heading:
            flush()
            level, title = heading
            while stack and stack[-1][0] >= level:   # 同级或更深的标题出栈
                stack.pop()
            stack.append((level, title))
            path = tuple(t for _, t in stack)
            out.append((line.strip(), page, path, True))
            continue
        buf.append(line)
    flush()
    return out


def _make_chunk(content: str, page: Optional[int],
                path: tuple[str, ...]) -> dict:
    """构造分块字典：heading 优先取真实标题（层级路径），否则回退首句摘要"""
    return {
        "content": content,
        "heading": " / ".join(path) if path else _extract_heading(content),
        "path": list(path),   # 真实标题层级（空 = 无标题结构）；供"按章节重组"的调用方使用
        "chunk_index": 0,
        "page": page,
    }


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE,
               overlap: int = CHUNK_OVERLAP) -> list[dict]:
    """
    通用文本分块（按段落优先，超长按字符滑窗）。

    结构信息（2026-09-13 增强，零额外依赖）：
    - 页标记 `<<<PAGE n>>>` 被剥离，块**起始页**记入 chunk["page"]（不再污染检索正文）；
      （页不是分块边界，故跨页块记的是起页）
    - Markdown 标题 / 电子书章节行作为**分块边界**，chunk["heading"] 取真实标题
      （层级路径），不再取「首行前 30 字」；
    - 纯文本（无标记、无标题）行为与旧实现一致。

    返回:
        [{content, heading, chunk_index, page}, ...]
    """
    text = text.strip()
    if not text:
        return []

    chunks: list[dict] = []
    current = ""
    cur_page: Optional[int] = None
    cur_path: tuple[str, ...] = ()

    def flush() -> None:
        nonlocal current
        body = current.strip()
        current = ""
        if not body:
            return
        for piece in _split_paragraph_by_chars(body, chunk_size, overlap):
            piece = piece.strip()
            if piece:
                chunks.append(_make_chunk(piece, cur_page, cur_path))

    for para, page, path, is_heading in _iter_paragraphs(text):
        # 标题是结构边界（新的小节另起一块）；超长则按字符滑窗另起
        if current and (is_heading or len(current) + len(para) > chunk_size):
            flush()
        if not current:
            cur_page, cur_path = page, path
        current += ("\n\n" + para if current else para)

    flush()
    for i, c in enumerate(chunks):
        c["chunk_index"] = i
    return chunks


def _split_paragraph_by_chars(text: str, chunk_size: int, overlap: int) -> list[str]:
    """超长段落按字符滑窗切分"""
    if len(text) <= chunk_size:
        return [text]
    result = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        result.append(text[start:end])
        if end >= len(text):
            break
        start = max(start + chunk_size - overlap, start + 1)
    return result


def _extract_heading(text: str, max_len: int = 30) -> str:
    """从片段首句提取标题摘要"""
    first = text.split("\n")[0].strip()
    return first[:max_len]


class KbManager:
    """知识库管理器：管理目录树 + 文档向量化与检索"""

    def __init__(self, data_dir: Optional[Path] = None):
        self.data_dir = Path(data_dir) if data_dir else _KB_DIR
        self._stores: dict[int, KbStore] = {}
        self._vec_stores: dict[int, DocVectorStore] = {}
        self._sparse: dict[int, SparseIndex] = {}

    def _get_store(self, user_id: int) -> KbStore:
        if user_id not in self._stores:
            self._stores[user_id] = KbStore(self.data_dir / str(user_id))
        return self._stores[user_id]

    def store(self, user_id: int) -> KbStore:
        """公开的存储句柄（导入队列等编排层用；读写仍走 KbStore）。"""
        return self._get_store(user_id)

    def _get_vec_store(self, user_id: int) -> DocVectorStore:
        if user_id not in self._vec_stores:
            self._vec_stores[user_id] = DocVectorStore(self.data_dir / str(user_id))
        return self._vec_stores[user_id]

    def _get_sparse(self, user_id: int) -> SparseIndex:
        """获取（并缓存）某用户的 whoosh 稀疏索引"""
        if user_id not in self._sparse:
            self._sparse[user_id] = SparseIndex(self.data_dir / str(user_id))
        return self._sparse[user_id]

    # ────────────────────────────────────────────
    #  嵌入
    # ────────────────────────────────────────────

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        """
        统一走 `llm.embed.embed_texts`（与 rag_manager 同一实现）。

        保留本方法只为不破坏既有"类级 patch `_embed`"的遮罩缝：
        tests/test_pipeline_ingest.py、test_bm25_only_index.py 等与
        scripts/eval_rag.py、scripts/seed_collector.py 均以它替换嵌入实现。
        """
        return await embed_texts(texts)

    # ────────────────────────────────────────────
    #  上传 + 索引
    # ────────────────────────────────────────────

    async def upload_and_index(self, user_id: int, filename: str, content: bytes,
                                parent_id: Optional[int],
                                vectorize: bool = True, asset_key: str = "",
                                library_id: Optional[str] = None) -> int:
        """
        上传文件并完成解析 + 向量化索引。

        参数:
            user_id:   用户 ID
            filename:  原始文件名
            content:   文件二进制内容
            parent_id: 上传到哪个文件夹（None=根目录）
            vectorize: 是否向量化。False=短文/题目只写 whoosh（BM25-only，省 embedding）

        返回:
            文件节点 ID（在 KbStore 中的 nodes.id）
            失败时抛 ValueError（格式不支持/解析失败）
        """
        from app.core.kb.parsers import is_supported, parse_document, supported_label
        from pathlib import Path as P
        ext = P(filename).suffix.lower()
        if not is_supported(filename):
            raise ValueError(
                f"不支持的文件格式: {ext}，当前支持 {supported_label()}"
            )

        # verbose=True 取回完整 ParseResult：meta 记录解析方式/页数/OCR 页数/乱码率
        # （解析契约见 parsers/base.py 与 docs/RAG/RAG_文档解析（含视觉与PDF）_调研与实施方案.md §4.6）
        #
        # 必须在工作线程里解析：这是**同步重活**（扫描版 PDF 逐页 OCR、电子书
        # ebook-convert 是 subprocess，实测可达分钟级）。若直接在事件循环里调用，
        # 单 worker 部署下期间**所有用户的对话与 SSE 一起停摆** —— 症状是
        # "别人的请求超时"，而不是"上传慢"，极难归因。
        # 只搬解析这一段：它内部无 await、不碰共享可变状态，是纯函数，搬出去安全。
        # （分块/写库那一段耗时是秒级，且中间夹着 `await _embed`，不在本次范围。）
        parsed = await asyncio.to_thread(parse_document, filename, content, verbose=True)
        text = parsed.text
        if parsed.meta:
            logger.info(f"解析 {filename} 完成: {parsed.meta}")

        # 解析器明确报错且无文本（如损坏文件/DRM 电子书）→ 回传真实原因而非「文本过短」
        if not parsed.ok and not text.strip():
            raise ValueError(f"文档解析失败: {parsed.error}")

        # B2.3 入库文本质量下限：解析文本过短（< 200 字符）视为「图片型/不可解析」，不入库
        if len(text.strip()) < MIN_PARSE_TEXT_LEN:
            logger.warning(
                f"文档 {filename} 解析文本仅 {len(text.strip())} 字符"
                f"（< {MIN_PARSE_TEXT_LEN}），疑似图片型/扫描件/不可解析，拒绝入库"
            )
            if ext in IMAGE_EXTS:
                raise ValueError("图片中未识别到足够文字（纯图片/图表/清晰度不足），无法入库")
            raise ValueError(
                f"文档可提取文本过短（< {MIN_PARSE_TEXT_LEN} 字符），"
                "疑似图片型/扫描件/不可解析，未入库"
            )

        store = self._get_store(user_id)
        node_id = store.add_file(
            user_id=user_id,
            name=filename,
            parent_id=parent_id,
            file_type=ext,
            extract_text=text,
            file_size=len(content),
            asset_key=asset_key,
            library_id=library_id,
        )

        # 分块 + 向量化 + 入库
        # 原子性：add_file 已提交，此处失败必须回滚，否则目录树里留下"有正文、无任何
        # 索引"的孤儿文件 —— 用户看到文件在，但检索永远命中不到（实测 admin 的
        # 【人教版】必修第一册.pdf 就是这样：documents 有 92196 字符，doc_chunks 为 0，
        # 成因是前端上传超时（120s）掐断请求，CancelledError 绕过 except Exception）。
        # 用 BaseException 才能连 CancelledError（客户端断连）一起兜住；回滚是同步 sqlite
        # 写、无 await，取消场景下也能执行完，随后原样重抛。
        # 原件落盘同批纳入回滚：只删 DB 不留孤儿字节。
        try:
            self._save_raw(user_id, node_id, ext, content)
            await self._index_document(user_id, node_id, text, vectorize=vectorize)
        except BaseException:
            try:
                self.delete_node(user_id, node_id)
            except Exception as rollback_err:  # 回滚失败只记日志，不能盖住原始异常
                logger.error(f"上传回滚失败（node_id={node_id}）: {rollback_err}")
            raise
        return node_id

    async def _index_document(self, user_id: int, node_id: int, text: str,
                              vectorize: bool = True) -> int:
        """
        将解析好的文档分块并入库（向量库 + whoosh 稀疏索引）。返回分块数。

        vectorize=True（默认）：块带向量入库；embedding 调用失败时自动退化为
        BM25-only（embedding 写 NULL），不阻塞入库，保证关键词仍可检索。
        vectorize=False：短文/题目只写 whoosh，不调用 embedding。
        """
        chunks = chunk_text(text)
        if not chunks:
            return 0

        vec_store = self._get_vec_store(user_id)
        vec_store.delete_node_chunks(user_id, node_id)
        # 同步清理 whoosh 稀疏索引
        self._get_sparse(user_id).delete_node_chunks(node_id)

        embeddings: list[list[float]] = []
        if vectorize:
            embeddings = await self._embed([c["content"] for c in chunks])
            if len(embeddings) != len(chunks):
                # 嵌入结果与文本无法一一对齐（部分/全部失败）：整批退化 BM25-only，避免错位
                embeddings = []

        doc_id = node_id  # 用节点 ID 作为 doc_id（一个文件一个 doc）
        sparse = self._get_sparse(user_id)
        # 先全部写入向量库（拿 chunk_id），再批量写 whoosh（一次 commit，避免逐条段合并开销）
        sparse_docs = []
        for i, chunk in enumerate(chunks):
            emb = embeddings[i] if embeddings else None
            chunk_id = vec_store.upsert_chunk(
                user_id=user_id,
                node_id=node_id,
                doc_id=doc_id,
                chunk_index=chunk["chunk_index"],
                content=chunk["content"],
                heading=chunk["heading"],
                embedding=emb,
            )
            # 同步写入 whoosh 稀疏索引（统一以 chunk_id 为主键）
            sparse_docs.append({
                "chunk_id": chunk_id,
                "node_id": node_id,
                "doc_id": doc_id,
                "chunk_index": chunk["chunk_index"],
                "heading": chunk["heading"],
                "content": chunk["content"],
            })
        if sparse_docs:
            sparse.upsert_bulk(sparse_docs)
        return len(chunks)

    async def reindex_file(self, user_id: int, node_id: int,
                           vectorize: bool = True) -> int:
        """
        为**已入库**的文件节点重建检索索引（不重新解析、不改正文）。

        用途：修复历史遗留的"有正文、无分块"孤儿文件（索引阶段被中断/失败后留下的），
        正文已在 `documents.extract_text` 里，重建即可恢复可检索；也供批量体检脚本调用。

        参数:
            user_id:   用户 ID
            node_id:   文件节点 ID（须属于该用户且已有解析正文）
            vectorize: 是否调用嵌入（False = 只建 BM25 索引）

        返回:
            重建的分块数；无正文或节点不存在返回 0。
        """
        text = self.get_document_text(user_id, node_id)
        if not text or not text.strip():
            return 0
        return await self._index_document(user_id, node_id, text, vectorize=vectorize)

    def write_document_text(self, user_id: int, node_id: int, text: str) -> int:
        """
        覆盖某文件节点的正文（不动索引），返回写入的字节数。

        正文有**两份真相**，必须一起写（2026-11-15，编辑器保存路径）：
          1. `documents.extract_text` —— 检索/预览/AI 读取的唯一来源；
          2. 原件 `data/kb/{uid}/files/{id}{ext}` —— 「在浏览器中打开」与真预览读它。
        只写一份就会分叉：改了正文但原件还是旧的（下载下来是旧内容），或反过来。
        历史文件没有原件时这里会**补建**一份（`_save_raw` 自己建目录）。

        索引**不在这里重建**：调用方随后 `await reindex_file(...)`（可放后台任务，
        分钟级大文件不该卡住保存响应）。分开是为了让"正文已落库"这件事先确定下来。

        参数:
            user_id: 用户 ID
            node_id: 文件节点 ID（调用方须已校验归属与可编辑格式）
            text:    新正文（调用方负责长度上限）

        返回:
            写入的 UTF-8 字节数；节点无文档记录时抛 ValueError。
        """
        store = self._get_store(user_id)
        doc = store.get_document(node_id)
        if doc is None:
            raise ValueError("该节点没有文档记录，无法保存正文")

        payload = text.encode("utf-8")
        store.update_document_text(node_id, text, len(payload))
        # 原件与正文同步：历史文件没原件的，这里补建（get_raw_path 之后就有值了）
        self._save_raw(user_id, node_id, doc.get("file_type") or ".md", payload)
        return len(payload)

    # ────────────────────────────────────────────
    #  原件（预览 / 下载用）
    # ────────────────────────────────────────────

    def _raw_path(self, user_id: int, node_id: int, ext: str) -> Path:
        """原件落点：`data/kb/{uid}/files/{node_id}{ext}`。

        路径由 (uid, node_id, ext) 完全推导，所以**不加表也不加列** —— ext 就是
        `documents.file_type`（解析时取的是 `Path(filename).suffix.lower()`，天然无路径穿越）。
        删号由 `backend-admin::purge_user_storage` 整删 `data/kb/{uid}` 覆盖，不用额外接。
        """
        return self.data_dir / str(user_id) / "files" / f"{node_id}{ext}"

    def _save_raw(self, user_id: int, node_id: int, ext: str, content: bytes) -> None:
        path = self._raw_path(user_id, node_id, ext)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def get_raw_path(self, user_id: int, node_id: int) -> Optional[Path]:
        """
        取某文件节点的原件路径（供预览端点）；无原件返回 None。

        无原件是正常情形而非错误：本次改动（2026-09-28）之前上传的历史文件只有解析文本。
        调用方据此回退到文本预览。
        """
        doc = self._get_store(user_id).get_document(node_id)
        ext = (doc or {}).get("file_type") or ""
        if not ext:
            return None
        path = self._raw_path(user_id, node_id, ext)
        return path if path.is_file() else None

    # ────────────────────────────────────────────
    #  删除
    # ────────────────────────────────────────────

    def slides_dir(self, user_id: int, asset_key: str) -> Path:
        """讲义截图目录：`data/kb/{uid}/slides/{asset_key}/`。

        asset_key 由导入方生成（uuid），与节点 ID 解耦 —— 因为 Markdown 正文要在
        `add_file` **之前**写定图片 URL，那时还没有 node_id。
        """
        return self.data_dir / str(user_id) / "slides" / asset_key

    def get_slide_path(self, user_id: int, asset_key: str, name: str,
                       library_id: Optional[str] = None) -> Optional[Path]:
        """取讲义里的一张截图；非法键/越界/不属于目标库/不存在返回 None。

        asset_key 与 name 都来自 URL，必须**白名单校验**后再拼路径：
        只接受 32 位十六进制的 key 与 `NNNN.jpg` 的文件名，杜绝 `../` 穿越。
        当传入 `library_id` 时，校验该 `asset_key` 属于目标知识库，防跨库越权读取。
        """
        import re as _re

        if not _re.fullmatch(r"[0-9a-f]{32}", asset_key or ""):
            return None
        if not _re.fullmatch(r"\d{4}\.jpg", name or ""):
            return None
        if library_id is not None:
            store = self._get_store(user_id)
            owned = store._conn.execute(
                "SELECT 1 FROM documents WHERE asset_key = ? AND library_id = ? LIMIT 1",
                (asset_key, library_id),
            ).fetchone()
            if owned is None:
                return None
        path = self.slides_dir(user_id, asset_key) / name
        return path if path.is_file() else None

    def delete_node(self, user_id: int, node_id: int) -> dict:
        """
        删除节点（文件夹递归删子节点）。同时清理向量、稀疏索引与原件（含讲义截图）。

        返回: {"deleted_nodes": [...], "deleted_chunks": n}
        """
        store = self._get_store(user_id)
        # 删除前先收集该节点下所有文件节点 ID（删除后节点记录已不存在，无法再查类型），
        # 原件路径同样必须在删库前推导（ext / asset_key 来自 documents）
        file_node_ids = store.collect_descendant_files(user_id, node_id)
        docs = [(store.get_document(nid) or {}) for nid in file_node_ids]
        raw_files = [(nid, (doc.get("file_type") or ""))
                     for nid, doc in zip(file_node_ids, docs)]
        asset_keys = [doc.get("asset_key") or "" for doc in docs]

        deleted_nodes = store.delete_node_recursive(user_id, node_id)

        # 清理这些文件节点的向量与稀疏索引
        vec_store = self._get_vec_store(user_id)
        deleted_chunks = vec_store.delete_docs_chunks(user_id, file_node_ids)
        self._get_sparse(user_id).delete_chunks(file_node_ids)
        for nid, ext in raw_files:
            if ext:
                self._raw_path(user_id, nid, ext).unlink(missing_ok=True)
        for key in asset_keys:
            if key:
                shutil.rmtree(self.slides_dir(user_id, key), ignore_errors=True)
        return {"deleted_nodes": deleted_nodes, "deleted_chunks": deleted_chunks}

    def delete_library_docs(self, user_id: int, library_id: str) -> dict:
        """删除某知识库名下的全部目录/文件节点、原件、截图及检索索引。

        若该用户的 kb.db 尚不存在则直接返回空统计，不凭空建目录。
        """
        lib = (library_id or "").strip()
        if not lib:
            raise ValueError("library_id 不能为空")
        db_path = self.data_dir / str(user_id) / "kb.db"
        if user_id not in self._stores and not db_path.exists():
            return {"deleted_nodes": [], "deleted_chunks": 0}

        store = self._get_store(user_id)
        # 无论库内是否已有目录/文件节点，都必须同步清理归属该库的导入任务及分集
        with store._conn:
            task_rows = store._conn.execute(
                "SELECT id FROM import_tasks WHERE user_id = ? AND library_id = ?",
                (user_id, lib),
            ).fetchall()
            for tr in task_rows:
                store._conn.execute("DELETE FROM import_items WHERE task_id = ?", (tr["id"],))
            store._conn.execute(
                "DELETE FROM import_tasks WHERE user_id = ? AND library_id = ?",
                (user_id, lib),
            )

        rows = store._conn.execute(
            "SELECT id, type FROM nodes WHERE user_id = ? AND library_id = ? ORDER BY id",
            (user_id, lib),
        ).fetchall()
        all_ids = [int(r["id"]) for r in rows]
        file_ids = [int(r["id"]) for r in rows if r["type"] == "file"]
        if not all_ids:
            return {"deleted_nodes": [], "deleted_chunks": 0}

        docs = [(store.get_document(nid) or {}) for nid in file_ids]
        raw_files = [(nid, (doc.get("file_type") or "")) for nid, doc in zip(file_ids, docs)]
        asset_keys = [doc.get("asset_key") or "" for doc in docs]

        with store._conn:
            for nid in all_ids:
                store._conn.execute("DELETE FROM lecture_segments WHERE doc_id = ?", (nid,))
                store._conn.execute("DELETE FROM lectures WHERE doc_id = ?", (nid,))
                store._conn.execute("DELETE FROM documents WHERE node_id = ?", (nid,))
                store._conn.execute("DELETE FROM nodes WHERE id = ? AND user_id = ?", (nid, user_id))

        deleted_chunks = 0
        if file_ids:
            vec_db = self.data_dir / str(user_id) / "rag.db"
            if user_id in self._vec_stores or vec_db.exists():
                deleted_chunks = self._get_vec_store(user_id).delete_docs_chunks(user_id, file_ids)
            whoosh_dir = self.data_dir / str(user_id) / "whoosh_index"
            if user_id in self._sparse or whoosh_dir.exists():
                self._get_sparse(user_id).delete_chunks(file_ids, raise_on_error=True)
        for nid, ext in raw_files:
            if ext:
                self._raw_path(user_id, nid, ext).unlink(missing_ok=True)
        for key in asset_keys:
            if key:
                shutil.rmtree(self.slides_dir(user_id, key), ignore_errors=True)
        return {"deleted_nodes": all_ids, "deleted_chunks": deleted_chunks}

    # ────────────────────────────────────────────
    #  检索
    # ────────────────────────────────────────────

    async def search(self, user_id: int, query: str,
                     node_ids: list[int] | None = None,
                     top_k: int = 5,
                     unscoped: Optional[bool] = None) -> list[dict]:
        """
        在指定目录范围（文件节点列表）内混合检索（向量 + whoosh BM25，宽召回 + 加权融合）。

        `node_ids` 有**三种**输入，别再压成两种（2026-11-08）：
        - `None`（默认，= 不限范围）→ 检索该用户全部上传文档
        - 非空列表 → 只在给定的这些文件里检索
        - **空列表** → 给了范围但范围内没有文件 → **返回空**

        空列表曾是第三个缺陷源：旧实现用 `if node_ids:` 判断，`[]` 与 `None` 走同一条
        全库分支，于是"用户选了范围、范围内恰好没文件"被放大成"检索整个知识库"。
        三条触发路径都不需要用户做错任何事：`KbRagSource` 的 `file_node_ids or None`、
        `GET /kb/search?node_id=<空文件夹>`、出题依据收集。回归
        `tests/test_kb_empty_scope.py`。

        流程（对齐 RAG 召回优化标准）：
            宽召回：向量、BM25 各取 RECALL_TOP_K（默认 30）条候选
              → 加权融合：alpha * 向量分 + (1-alpha) * BM25 分（alpha 见 DEFAULT_ALPHA）
              → 精排取前 top_k（默认 5）条进 LLM

        融合策略定夺（2026-09-23，真实嵌入实测）：CMRC2018 / 1000 query 下加权融合
        R@1 0.9790 / MRR 0.9878 优于 RRF 的 0.9710 / 0.9828，故生产默认由 RRF 切为加权；
        RRF 保留在 `fusion.py`（多查询/多路融合时"只看排名、对分数尺度不敏感"仍有用）。

        阈值松紧**跟着有没有范围走**（2026-11-15）：`node_ids is None`（没选资料）时加严
        —— 向量腿守 `UNSCOPED_MIN_SCORE`、BM25 腿守 `UNSCOPED_BM25_REL_RATIO` 相对阈值，
        免得"动不动把整个知识库翻一遍"；选了范围则退回原来的宽口径（那是用户圈定的资料，
        宁多勿漏）。
        证据：`backend/eval_data/report_api.json`（详见 docs/RAG 下的评测报告）。

        参数:
            user_id:   用户 ID
            query:     查询文本
            node_ids:  限定范围的文件节点 ID 列表；**None（默认）= 检索全部上传文档**，
                       空列表 = 范围为空（返回空，不要当成"不限范围"）
            top_k:     最终返回条数（精排后进 LLM 的数量）

        返回:
            [{chunk_id, node_id, content, heading, score, path}, ...]
            按融合分数降序；通过质量闸门（范围化 = 原口径，不限范围 = 加严口径，
            见常量 `MIN_SCORE` / `UNSCOPED_MIN_SCORE` / `UNSCOPED_BM25_REL_RATIO`）。
            每个命中项的 content 已做"父级扩展"：命中子 chunk 时回溯拼接相邻块
            形成更完整的上下文（受 PARENT_EXPAND_CHARS 预算约束）。
        """
        if not query.strip():
            return []
        # 空范围先于嵌入退出：既保证语义正确，也省掉一次无意义的嵌入调用
        if node_ids is not None and not node_ids:
            return []

        # 路 1：稠密向量语义检索（宽召回）
        # node_ids 在这里一定非空或为 None（空列表已在上方提前返回），
        # 所以两条检索腿都可以按"有没有范围"直接判 truthy。
        embeddings = await self._embed([query])
        vec_results: list[dict] = []
        if embeddings:
            vec_store = self._get_vec_store(user_id)
            vec_results = vec_store.search(
                user_id, embeddings[0], node_ids=node_ids, top_k=RECALL_TOP_K
            )

        # 路 2：稀疏 BM25 关键词检索（宽召回）
        sparse = self._get_sparse(user_id)
        sparse_results = sparse.search(query, node_ids=node_ids, top_k=RECALL_TOP_K)

        # 加权融合两路候选（alpha 默认 0.6 向量 / 0.4 BM25；切换依据见 docstring）
        fused = fuse(vec_results, sparse_results, alpha=DEFAULT_ALPHA)

        # 质量闸门按**各路自己的尺度**判定，而不是卡融合分：单腿命中时融合分只占
        # alpha 或 (1-alpha) 的份额（"只有 BM25 命中"最高才 0.4），卡融合分会把整条
        # 腿误杀 —— 这正是从 RRF 切到加权融合后回归测出的坑。BM25 侧有词面匹配即算
        # 有效（分尺度与余弦不可比，不套余弦阈值），向量侧仍守 MIN_SCORE。
        #
        # 不限范围时**加严**（2026-11-15）：没选任何资料时最怕"动不动把整个知识库翻一遍"，
        # 一个常见 bigram 的词面命中就能带出一堆无关片段塞进提示词。用户显式选了范围则
        # 不加严 —— 那是他自己圈定的资料，宁多勿漏（范围内本来就没几条）。
        is_unscoped = (node_ids is None) if unscoped is None else bool(unscoped)
        if is_unscoped:
            # BM25 用相对阈值（见 UNSCOPED_BM25_REL_RATIO 注释：绝对阈值分不开噪声）
            bm25_ok = _top_relative_ids(sparse_results, UNSCOPED_BM25_REL_RATIO)
            vec_min = UNSCOPED_MIN_SCORE
        else:
            bm25_ok = {r.get("chunk_id") for r in sparse_results}
            vec_min = MIN_SCORE
        vec_ok = {r.get("chunk_id") for r in vec_results if r.get("score", 0) >= vec_min}
        results = [r for r in fused if r.get("chunk_id") in bm25_ok or r.get("chunk_id") in vec_ok]
        results = results[:top_k]

        # 附加来源路径（溯源）：为每个命中片段计算其在目录树中的完整路径
        self._attach_paths(user_id, results)

        # 父级扩展（Parent-Child）：命中子 chunk 回溯拼接相邻块，提供更完整上下文
        self._expand_parents(user_id, results)
        return results

    def _attach_paths(self, user_id: int, results: list[dict]) -> None:
        """
        为检索结果附加来源目录路径（如 '/数据结构/第2章/栈.md'）。

        原地修改 results，为每项设置 'path' 字段（默认空字符串）。
        用一个共享缓存按 node_id 去重查询，避免同批命中相同文件的重复向上遍历。
        """
        if not results:
            return
        store = self._get_store(user_id)
        cache: dict[int, str] = {}
        for item in results:
            nid = item.get("node_id")
            if nid is None:
                item["path"] = ""
                continue
            if nid not in cache:
                cache[nid] = store.get_node_path(user_id, nid)
            item["path"] = cache[nid]

    def _expand_parents(self, user_id: int, results: list[dict]) -> None:
        """
        父级扩展（Parent-Child）：命中子 chunk 时，回溯拼接其相邻块，提供更完整上下文。

        设计（对齐调研结论）：
        - 检索用小 chunk（已命中，语义聚焦）；返回用大块（父文本，上下文完整）
        - 父级扩展是"预算决策，非固定动作"：受 PARENT_EXPAND_CHARS（固定预算）
          与 PARENT_MAX_BLOCKS（最多相邻块数）双重约束，超出即截断
        - 原地修改 results，将每项 content 替换为拼接后的父文本（含命中块前后相邻块）

        边界：
        - 命中块即文件首/尾块、文件只有一块时安全（前后无块则只拼现有）
        - 同一文件多次命中：用缓存按 node_id 取 chunks，避免重复查询
        """
        if not results:
            return
        vec_store = self._get_vec_store(user_id)
        chunks_cache: dict[int, list[dict]] = {}

        for item in results:
            nid = item.get("node_id")
            chunk_index = item.get("chunk_index")
            if nid is None or chunk_index is None:
                continue

            if nid not in chunks_cache:
                chunks_cache[nid] = vec_store.get_node_chunks(user_id, nid)
            blocks = chunks_cache[nid]
            if not blocks:
                continue

            expanded = self._expand_one(blocks, chunk_index, item.get("content", ""))
            if expanded:
                item["content"] = expanded

    def _expand_one(self, blocks: list[dict], hit_index: int,
                    original: str) -> str:
        """
        对单个命中块做相邻拼接扩展。

        策略（对齐 Parent-Child 调研）：
        - 命中块居中，左右交替扩展相邻块（保证上下文在命中前后均衡分布）
        - 预算：命中块原文 + PARENT_EXPAND_CHARS 追加预算；受 PARENT_MAX_BLOCKS 块数上限
        - 预算不足即停止（父级扩展是预算决策，非固定动作）

        参数:
            blocks:     该文件全部块（按 chunk_index 升序）
            hit_index:  命中块的 chunk_index
            original:   命中块原文

        返回:
            拼接后的父文本；无相邻块可拼或扩展后不比原文更长时返回空串。
        """
        # 找到命中块在列表中的位置（chunk_index 用值匹配，可能不连续）
        pos = None
        for i, b in enumerate(blocks):
            if b["chunk_index"] == hit_index:
                pos = i
                break
        if pos is None:
            return ""

        # 命中块起步，向左、右交替扩展
        selected: list[int] = [pos]
        budget = len(original) + PARENT_EXPAND_CHARS
        left, right = pos - 1, pos + 1
        left_turn = True

        while len(selected) < PARENT_MAX_BLOCKS:
            # 交替取左右方向；某方向到头则只看另一方向
            idx = None
            if left_turn:
                if left >= 0:
                    idx = left
                elif right < len(blocks):
                    idx = right
            else:
                if right < len(blocks):
                    idx = right
                elif left >= 0:
                    idx = left
            if idx is None:
                break  # 两侧都到头

            # 预算检查：加入该块后是否超预算
            new_total = sum(len(blocks[i]["content"] or "") for i in selected) \
                + len(blocks[idx]["content"] or "")
            if new_total > budget:
                break  # 预算不足，停止扩展（至少保留命中块）

            selected.append(idx)
            if left_turn:
                left -= 1
            else:
                right += 1
            left_turn = not left_turn

        selected.sort()
        parts = [blocks[i]["content"] for i in selected]
        joined = "\n\n".join(p for p in parts if p)

        # 预算兜底截断
        if len(joined) > budget:
            joined = joined[:budget]

        # 仅当扩展后有增益才返回
        if joined != original and len(joined) > len(original):
            return joined
        return ""

    # ────────────────────────────────────────────
    #  目录 & 信息
    # ────────────────────────────────────────────

    def build_tree(self, user_id: int, library_id: Optional[str] = None) -> list[dict]:
        """返回目录树（嵌套结构；传 library_id 时按库过滤）"""
        return self._get_store(user_id).build_tree(user_id, library_id=library_id)

    def create_folder(self, user_id: int, name: str, parent_id: Optional[int],
                      library_id: Optional[str] = None) -> int:
        return self._get_store(user_id).create_folder(
            user_id, name, parent_id, library_id=library_id
        )

    def ensure_child(self, user_id: int, parent_id: Optional[int], name: str,
                     library_id: Optional[str] = None) -> int:
        """在 `parent_id` 下定位/创建**同名子文件夹**，已存在就复用（返回其 ID）。

        为什么要有这一层（而不只用 `ensure_folder` 从根拼路径）：视频导入的收纳是
        「视频课程/{合集}/{集}」，合集目录由第一批链接建、后续每条都要**在它下面**
        建子目录 —— 从根重拼 path 也能对，但只要有人把合集改名/移动就会错建到根。
        按 parent 定位才是真正的"就位"。
        """
        store = self._get_store(user_id)
        for child in store.get_children(user_id, parent_id, library_id=library_id):
            if child["type"] == "folder" and child["name"] == name:
                return child["id"]
        return store.create_folder(user_id, name, parent_id, library_id=library_id)

    def ensure_folder(self, user_id: int, parts: list[str],
                      library_id: Optional[str] = None) -> int:
        """
        从根目录按 parts 逐级定位文件夹，不存在则创建，返回末级节点 ID。

        供采集模块入库使用（目录树表达「自动采集/L{level}/{subject}」，零迁移）。
        """
        parent: Optional[int] = None
        for name in parts:
            parent = self.ensure_child(user_id, parent, name, library_id=library_id)
        return parent

    def collect_files(self, user_id: int, node_id: int,
                      max_depth: Optional[int] = None,
                      library_id: Optional[str] = None) -> list[int]:
        """收集目录范围下的所有文件节点 ID（递归，可选深度与库限制）"""
        return self._get_store(user_id).collect_descendant_files(
            user_id, node_id, max_depth, library_id=library_id
        )

    def list_library_file_ids(self, user_id: int, library_id: str) -> list[int]:
        """列出某知识库名下的全部文件节点 ID（kb.db 不存在时返回 [] 不建空文件）。"""
        db_path = self.data_dir / str(user_id) / "kb.db"
        if user_id not in self._stores and not db_path.exists():
            return []
        return self._get_store(user_id).list_library_file_ids(user_id, library_id)

    def list_libraries_file_ids(self, user_id: int, library_ids: list[str]) -> list[int]:
        """列出多个知识库下的全部文件节点 ID（kb.db 不存在或 library_ids 为空返回 []）。"""
        if not library_ids:
            return []
        db_path = self.data_dir / str(user_id) / "kb.db"
        if user_id not in self._stores and not db_path.exists():
            return []
        return self._get_store(user_id).list_libraries_file_ids(user_id, library_ids)

    def file_library_map(self, user_id: int, file_ids: list[int]) -> dict[int, str]:
        """批量反查文件所属 library_id（kb.db 不存在或 file_ids 为空返回 {}）。"""
        if not file_ids:
            return {}
        db_path = self.data_dir / str(user_id) / "kb.db"
        if user_id not in self._stores and not db_path.exists():
            return {}
        return self._get_store(user_id).file_library_map(user_id, file_ids)

    def move_subtree_to_library(
        self,
        user_id: int,
        node_id: int,
        target_library_id: str,
        target_parent_id: Optional[int] = None,
    ) -> list[int]:
        """将自有资料/文件夹子树移动到同一用户的目标知识库。"""
        return self._get_store(user_id).move_subtree_to_library(
            user_id, node_id, target_library_id, target_parent_id=target_parent_id
        )

    def allowed_node_ids(self, user_id: int, mode: str = "personal") -> Optional[list[int]]:
        """
        商用模式检索白名单（文件节点 ID 列表）；None = 不限制（保持现有全库语义）。

        零迁移目录前缀过滤（决策 #23）：采集内容统一落 自动采集/L{level}/... 目录，
        商用模式（仅 L0 开放授权可商用）把「自动采集/L2」（合理使用级，禁止商用）
        整棵子树从检索范围排除；手动上传内容（目录树其余部分）不受影响。
        该用户无任何 L2 内容时返回 None，检索方保持原路径零开销。
        """
        if mode != "commercial":
            return None
        excluded = self._license_excluded_files(user_id)
        if not excluded:
            return None
        return [f for f in self._all_files(user_id) if f not in excluded]

    def _license_excluded_files(self, user_id: int,
                                root_name: str = "自动采集",
                                level_names: tuple[str, ...] = ("L2",)) -> list[int]:
        """收集 自动采集/{level_names} 目录链下的全部文件节点 ID（商用模式排除集）。"""
        store = self._get_store(user_id)
        excluded: set[int] = set()
        for root in store.get_children(user_id, None):
            if root["type"] != "folder" or root["name"] != root_name:
                continue
            for child in store.get_children(user_id, root["id"]):
                if child["type"] == "folder" and child["name"] in level_names:
                    excluded.update(store.collect_descendant_files(user_id, child["id"]))
        return sorted(excluded)

    def _all_files(self, user_id: int) -> list[int]:
        """列出该用户 KB 全部文件节点 ID（含根目录直挂文件）。"""
        store = self._get_store(user_id)
        files: set[int] = set()
        for node in store.get_children(user_id, None):
            if node["type"] == "file":
                files.add(node["id"])
            else:
                files.update(store.collect_descendant_files(user_id, node["id"]))
        return sorted(files)

    def has_indexed_content(
        self, user_id: int, library_ids: Optional[list[str]] = None
    ) -> bool:
        """
        该用户（可选限定在 `library_ids` 内）是否有**可检索的已索引分块**
        （只读探测，不建目录、不建表、不写任何东西）。
        """
        rag_db = self.data_dir / str(user_id) / "rag.db"
        if not rag_db.exists():
            return False
        if library_ids is not None:
            libs = list(dict.fromkeys(str(lid).strip() for lid in library_ids if str(lid).strip()))
            if not libs:
                return False
            kb_db = self.data_dir / str(user_id) / "kb.db"
            if not kb_db.exists():
                return False
            try:
                file_ids: list[int] = []
                kb_conn = sqlite3.connect(f"{kb_db.as_uri()}?mode=ro", uri=True)
                try:
                    for i in range(0, len(libs), 500):
                        batch = libs[i:i + 500]
                        marks = ",".join("?" * len(batch))
                        rows = kb_conn.execute(
                            f"SELECT id FROM nodes WHERE user_id = ? AND type = 'file'"
                            f" AND library_id IN ({marks})",
                            (user_id, *batch),
                        ).fetchall()
                        file_ids.extend(int(r[0]) for r in rows)
                finally:
                    kb_conn.close()
                if not file_ids:
                    return False
                rag_conn = sqlite3.connect(f"{rag_db.as_uri()}?mode=ro", uri=True)
                try:
                    for i in range(0, len(file_ids), 500):
                        batch = file_ids[i:i + 500]
                        marks = ",".join("?" * len(batch))
                        hit = rag_conn.execute(
                            f"SELECT 1 FROM doc_chunks WHERE user_id = ?"
                            f" AND node_id IN ({marks}) LIMIT 1",
                            (user_id, *batch),
                        ).fetchone()
                        if hit is not None:
                            return True
                    return False
                finally:
                    rag_conn.close()
            except sqlite3.Error:
                return False

        try:
            # 只读 URI：库不存在/表不存在/被占用都退化为"没有内容"，绝不抛错影响主对话
            conn = sqlite3.connect(f"{rag_db.as_uri()}?mode=ro", uri=True)
            try:
                return conn.execute(
                    "SELECT 1 FROM doc_chunks LIMIT 1"
                ).fetchone() is not None
            finally:
                conn.close()
        except sqlite3.Error:
            return False

    def get_node(self, user_id: int, node_id: int,
                 library_id: Optional[str] = None) -> Optional[dict]:
        return self._get_store(user_id).get_node(node_id, library_id=library_id)

    def get_document_text(self, user_id: int, node_id: int) -> str:
        """
        读取某文件节点已解析的正文（**读正文的唯一出口**，供预览端点等只读用途）。

        薄委托：用户隔离由 per-user 库保证（`_get_store(user_id)` 就是该用户自己的 kb.db，
        node_id 也来自该库的目录树），因此不需要在 KbStore 之上再校验一遍归属。

        返回:
            正文文本；节点不存在 / 无文档记录时返回 ""
        """
        return self._get_store(user_id).get_document_text(node_id)

    def iter_files(self, user_id: int, file_node_ids: list[int]):
        """
        **惰性**逐篇产出整篇正文（"用户点名选中、直接全部注入"这一路专用）。

        与 `search()` 的分工：`search` 是"不确定要看哪段，按 query 捞相关片段"；
        本方法是"用户已经点名了这几份，别再挑片段了" —— 所以不过检索、不卡阈值、
        不做父级扩展，直接给全文，由调用方按预算截断（`chat_service` 侧负责）。

        为什么是生成器而不是 list：调用方有 token 预算，塞满就 break。若先读成 list，
        用户选中一个含 50 份 PDF 的文件夹时，会把几十兆正文全读进内存再丢掉 45 份。

        ⚠ 只接受**文件节点 ID**（调用方先用 `collect_files` 把文件夹展开）。目录 ID
        在这里会读到空串，静默返回一坨空片段比报错更难查，故显式跳过。

        产出: {node_id, name, path, content, chars} —— 按传入顺序，读不到正文的跳过。
        """
        store = self._get_store(user_id)
        for nid in file_node_ids:
            node = store.get_node(nid)
            if not node or node.get("type") != "file":
                continue
            text = store.get_document_text(nid)
            if not text or not text.strip():
                continue
            yield {
                "node_id": nid,
                "name": node.get("name") or "",
                "path": store.get_node_path(user_id, nid) or node.get("name") or "",
                "content": text,
                "chars": len(text),
            }

    def stats(self, user_id: int, library_id: Optional[str] = None) -> dict:
        store = self._get_store(user_id)
        vec_store = self._get_vec_store(user_id)
        tree = store.build_tree(user_id, library_id=library_id)
        # 统计文件数
        file_count = _count_files(tree)
        if library_id is not None:
            file_ids = store.list_library_file_ids(user_id, library_id)
            if file_ids:
                marks = ",".join("?" * len(file_ids))
                chunks = vec_store._conn.execute(
                    f"SELECT COUNT(*) FROM doc_chunks WHERE user_id = ? AND node_id IN ({marks})",
                    (user_id, *file_ids),
                ).fetchone()[0]
            else:
                chunks = 0
            return {
                "files": file_count,
                "chunks": chunks,
                "sparse_chunks": chunks,
            }
        return {
            "files": file_count,
            "chunks": vec_store.count(user_id),
            "sparse_chunks": self._get_sparse(user_id).count(),
        }


def _count_files(tree: list[dict]) -> int:
    """递归统计目录树中的文件数"""
    count = 0
    for node in tree:
        if node["type"] == "file":
            count += 1
        elif node.get("children"):
            count += _count_files(node["children"])
    return count


# 全局知识库管理器单例
kb_manager = KbManager()
