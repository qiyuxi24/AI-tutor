"""
RAG 管理器：编排文档索引与语义检索

职责：
- 调用阿里云 text-embedding-v4 生成文本嵌入向量
- 将知识图谱节点的 Markdown 分块后写入向量存储 + whoosh BM25 索引（两条腿）
- 提供混合检索接口（向量 + BM25 → 加权融合），供对话系统注入相关上下文

依赖关系：
- core/rag/chunker.py        Markdown 分块
- core/rag/vector_store.py   SQLite 向量存储
- core/hybrid_search/        稀疏索引（whoosh）与融合算法（RRF）
- core/llm 包的 AsyncOpenAI client（复用同一客户端，保证 embedding 可用）
- core/knowledge_graph.py    读取节点内容

设计：
- 每个用户独立数据目录（rag.db + whoosh_index/），与知识图谱用户隔离一致
- **索引两条腿解耦**：BM25 写入不依赖嵌入 → 嵌入欠费时图谱仍可关键词召回
- 检索失败逐级降级，不阻塞主对话流程（RAG 是增强而非必需）
"""

import asyncio
import logging
import re
from pathlib import Path
from typing import Optional

from app.core import storage
from app.core.rag.chunker import chunk_markdown
from app.core.rag.vector_store import VectorStore
from app.core.hybrid_search.fusion import DEFAULT_ALPHA, fuse
from app.core.hybrid_search.whoosh_index import SparseIndex
from app.core.llm import embed_texts    # 嵌入唯一出口：llm/embed.py（与 kb_manager 同一实现）

logger = logging.getLogger("ai-tutor")

# 检索默认参数
DEFAULT_TOP_K = 5
# 融合后低于此分数的片段不注入（RRF 归一化分，尺度与余弦不同，勿按余弦直觉调）
MIN_SCORE = 0.25
# 两路宽召回条数（与 kb_manager.RECALL_TOP_K 对齐），融合后再截断到 top_k
RECALL_TOP_K = 30
# BM25 腿的**词面覆盖闸门**（P1-3，2026-10-11）：命中的片段至少要覆盖查询里的
# N 个词（中文 2-gram / 英文词）。原先 BM25 腿"有词面匹配就放行"—— 实际阈值是 0，
# 实测 S6 返回过 0.09~0.15 的无关片段，与"宁缺毋滥"的定位相反。
# N 取"最多 2、且不超过查询本身的词数"：查询只有一个词（"堆栈"）时不设卡，
# 只有 long query 下"只蹭到一个 bigram"的弱匹配才被挡（那正是噪音的来源）。
# ⚠ 不能卡死到 ≥2：BM25 存在的意义是嵌入欠费时的兜底（KG-D5），门槛过高会把兜底也砍掉。
BM25_MIN_TERM_MATCHES = 2


def _query_terms(query: str) -> set[str]:
    """查询词集：中文 2-gram（单字成词时保留单字）+ 英文/数字词（小写）。"""
    terms: set[str] = set()
    for run in re.findall(r"[\u4e00-\u9fff]+", query or ""):
        if len(run) == 1:
            terms.add(run)
        else:
            terms.update(run[i:i + 2] for i in range(len(run) - 1))
    terms.update(w.lower() for w in re.findall(r"[A-Za-z0-9_]+", query or ""))
    return terms


def _passes_bm25_gate(query: str, hit: dict) -> bool:
    """该 BM25 命中是否覆盖了足够的查询词（见 BM25_MIN_TERM_MATCHES）。"""
    terms = _query_terms(query)
    if not terms:
        return True
    text = "".join(str(hit.get(k) or "") for k in ("node_name", "heading", "content")).lower()
    need = min(BM25_MIN_TERM_MATCHES, len(terms))
    return sum(1 for t in terms if t in text) >= need

# 数据目录：data/rag（取径的唯一声明处 = core/storage.py）
_RAG_DIR = storage.rag_dir()


def _chunk_key(node_id: str, chunk_index: int) -> str:
    """
    图谱 RAG 的融合主键：向量路与 BM25 路必须用同一口径。

    用 "{node_id}#{chunk_index}" 而非 vector_store 的自增主键，因为 BM25 索引要在
    嵌入**之前**写入（嵌入欠费时图谱仍需可检索），那一刻拿不到自增 id。
    """
    return f"{node_id}#{chunk_index}"


def _extract_node_content(kg, node) -> str:
    """读取节点正文：走 `KnowledgeGraph.node_content_text`（**小节优先**的唯一出口）。

    小节化节点的主 MD 只剩骨架占位（甚至没有主 MD，见小节化方案 D1），直读单 MD
    会让整个节点在 RAG 里"没内容"。缺该能力的老假对象 → 回落直读单 MD。
    """
    node_id = node["id"]
    read_text = getattr(kg, "node_content_text", None)
    if callable(read_text):
        try:
            return read_text(node_id)
        except Exception as e:                       # noqa: BLE001 —— 降级语义：回落单 MD
            logger.debug(f"读取节点 {node_id} 正文失败，回落单 MD：{e}")

    md_path = kg.nodes_dir / f"{node_id}.md"
    if not md_path.exists():
        return ""
    with open(md_path, "r", encoding="utf-8") as f:
        return f.read()


class RagManager:
    """RAG 管理器：按用户隔离，索引知识图谱节点并支持语义检索"""

    def __init__(self, data_dir: Optional[Path] = None, kg_factory=None):
        self.data_dir = Path(data_dir) if data_dir else _RAG_DIR
        self._stores: dict[int, VectorStore] = {}
        self._sparse: dict[int, SparseIndex] = {}
        # 兜底检索要读图谱节点本体（nodes 表，与 rag 目录不同根）。
        # 默认按 user_id 新建 KnowledgeGraph（生产口径）；注入 factory 让
        # 测试/评测可以用临时库真正覆盖这条兜底（原先写死 data_dir → 测不到）。
        self._kg_factory = kg_factory

    def _open_kg(self, user_id: int):
        """打开该用户的 KnowledgeGraph（调用方负责 close）—— 兜底检索/扩跳的唯一出口。"""
        if self._kg_factory is not None:
            return self._kg_factory(user_id)
        from app.core.knowledge_graph import KnowledgeGraph
        return KnowledgeGraph(user_id=user_id)

    def begin_deferred(self, user_id: int) -> None:
        """批量索引前进入 BM25 延迟提交模式（攒到 `end_deferred` 一次 commit）。

        用于"一次索引很多节点"（建图 / 重建）：逐个 commit 会反复触发 whoosh 段合并。
        """
        self._get_sparse(user_id).begin_deferred()

    def end_deferred(self, user_id: int) -> None:
        """批量索引后退回即时提交模式；**必须调用**，否则刚才写的文档不可见。"""
        self._get_sparse(user_id).flush()

    def _get_store(self, user_id: int) -> VectorStore:
        """按用户获取（并缓存）向量存储实例"""
        if user_id not in self._stores:
            self._stores[user_id] = VectorStore(self.data_dir / str(user_id))
        return self._stores[user_id]

    def _get_sparse(self, user_id: int) -> SparseIndex:
        """
        按用户获取（并缓存）BM25 稀疏索引。

        text_ids=True：图谱 node_id 是 TEXT，whoosh 的 NUMERIC 字段装不下；
        索引落在 data/rag/{user_id}/whoosh_index/，与 kb 通路（data/kb/...）互不干扰。
        """
        if user_id not in self._sparse:
            self._sparse[user_id] = SparseIndex(self.data_dir / str(user_id), text_ids=True)
        return self._sparse[user_id]

    # ────────────────────────────────────────────
    #  嵌入
    # ────────────────────────────────────────────

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        """
        统一走 `llm.embed.embed_texts`（与 kb_manager 同一实现）。

        保留本方法只为不破坏既有"类级 patch `_embed`"的遮罩缝
        （tests/*、scripts/eval_rag.py 以它替换嵌入实现）。
        """
        return await embed_texts(texts)

    # ────────────────────────────────────────────
    #  索引
    # ────────────────────────────────────────────

    async def index_node(self, user_id: int, node: dict, kg=None) -> int:
        """
        索引单个节点：读取 MD → 分块 → 删除旧索引 → 写 BM25 → 写向量

        两条索引腿**解耦**：BM25 先写（不依赖嵌入），嵌入失败只影响向量腿。
        所以嵌入欠费时节点仍能被关键词召回，而不是像以前那样整个节点缺席。

        参数:
            user_id: 用户 ID
            node:    节点字典（含 id, name）
            kg:      KnowledgeGraph 实例（用于读取 MD 文件）

        返回:
            可检索的片段数（BM25 写入成功即计入；正文/分块为空时返回 0）
        """
        if kg is None:
            from app.core.knowledge_graph import KnowledgeGraph
            kg = KnowledgeGraph(user_id=user_id)

        content = _extract_node_content(kg, node)
        if not content.strip():
            # 以下三个 return 0 原先**完全没有日志**：节点"没进索引"只能靠猜（2026-09-20 补）
            logger.info(f"RAG 索引跳过节点 {node['id']}（{node.get('name', '')}）：正文为空")
            return 0

        chunks = chunk_markdown(node["id"], node.get("name", ""), content)
        if not chunks:
            logger.info(
                f"RAG 索引跳过节点 {node['id']}（{node.get('name', '')}）："
                f"分块为空（正文 {len(content)} 字符）"
            )
            return 0

        # 先删除旧索引（向量 + BM25 两条腿一起清，避免残留旧分块）
        store = self._get_store(user_id)
        sparse = self._get_sparse(user_id)
        store.delete_node_chunks(user_id, node["id"])
        sparse.delete_node_chunks(node["id"])

        # BM25 先写：不依赖嵌入 —— 嵌入欠费/断网时图谱检索仍有真实全文检索可用
        sparse.upsert_bulk([
            {
                "chunk_id": _chunk_key(c["node_id"], c["chunk_index"]),
                "node_id": c["node_id"],
                "doc_id": 0,
                "chunk_index": c["chunk_index"],
                "heading": c["heading"],
                "content": c["content"],
                "node_name": c.get("node_name", ""),
            }
            for c in chunks
        ])

        texts = [c["content"] for c in chunks]
        embeddings = await self._embed(texts)
        if not embeddings:
            logger.warning(
                f"RAG 索引节点 {node['id']}（{node.get('name', '')}）嵌入失败："
                f"{len(chunks)} 段只进了 BM25 索引，向量腿为空"
                "——检查嵌入 API 额度 / DASHSCOPE_API_KEY；BM25 检索不受影响"
            )
            return len(chunks)

        for chunk, emb in zip(chunks, embeddings):
            store.upsert_chunk(
                user_id=user_id,
                node_id=chunk["node_id"],
                node_name=chunk["node_name"],
                heading=chunk["heading"],
                content=chunk["content"],
                chunk_index=chunk["chunk_index"],
                embedding=emb,
            )
        return len(chunks)

    async def index_user_graph(self, user_id: int) -> dict:
        """
        重建某用户的全部图谱索引（遍历所有节点）
        返回 {"indexed": 节点数, "chunks": 片段数}
        """
        from app.core.knowledge_graph import KnowledgeGraph
        kg = KnowledgeGraph(user_id=user_id)
        try:
            store = self._get_store(user_id)
            sparse = self._get_sparse(user_id)
            store.clear_user(user_id)
            sparse.clear_user()
            sparse.begin_deferred()   # 全量重建：BM25 攒到最后一次 commit

            indexed = 0
            total_chunks = 0
            skipped = 0
            nodes = kg.nodes
            try:
                # 分批处理，避免一次性塞太多到 embedding API
                for i in range(0, len(nodes), 5):
                    batch = nodes[i:i + 5]
                    # 并行索引一批
                    results = await asyncio.gather(
                        *[self.index_node(user_id, n, kg) for n in batch]
                    )
                    for n, r in zip(batch, results):
                        if r > 0:
                            indexed += 1
                            total_chunks += r
                        else:
                            skipped += 1
            finally:
                sparse.flush()
            # 汇总一行：逐节点原因见 index_node，这里给"整体掉了多少"（原先看不到）
            if skipped:
                logger.warning(
                    f"RAG 全量索引 user={user_id}：{indexed}/{len(nodes)} 个节点成功，"
                    f"{skipped} 个被跳过（原因见上文各条）"
                )
            else:
                logger.info(
                    f"RAG 全量索引 user={user_id} 完成：{indexed} 节点 / {total_chunks} 片段"
                )
            return {"indexed": indexed, "chunks": total_chunks}
        finally:
            kg.close()

    def delete_node_index(self, user_id: int, node_id: str) -> None:
        """删除某节点的索引（节点删除时调用；向量 + BM25 两条腿）"""
        self._get_store(user_id).delete_node_chunks(user_id, node_id)
        self._get_sparse(user_id).delete_node_chunks(node_id)

    # ────────────────────────────────────────────
    #  检索
    # ────────────────────────────────────────────

    def _resolve_library_node_map(
        self, user_id: int, library_ids: list[str]
    ) -> tuple[list[str], dict[str, str]]:
        """查指定知识库集合内的图谱节点 ID 及 `node_id -> library_id` 映射（500 条分批）。"""
        libs = list(dict.fromkeys(str(lid).strip() for lid in (library_ids or []) if str(lid).strip()))
        if not libs:
            return [], {}
        kg = self._open_kg(user_id)
        try:
            node_ids: list[str] = []
            lib_map: dict[str, str] = {}
            for i in range(0, len(libs), 500):
                batch = libs[i:i + 500]
                marks = ",".join("?" * len(batch))
                rows = kg._conn.execute(
                    f"SELECT id, library_id FROM nodes WHERE user_id = ? AND library_id IN ({marks})",
                    (user_id, *batch),
                ).fetchall()
                for r in rows:
                    nid = str(r["id"])
                    node_ids.append(nid)
                    lib_map[nid] = str(r["library_id"] or "")
            return node_ids, lib_map
        finally:
            kg.close()

    async def search(self, user_id: int, query: str,
                     top_k: int = DEFAULT_TOP_K, hops: int = 0,
                     library_ids: Optional[list[str]] = None) -> list[dict]:
        """
        混合检索知识图谱相关片段（向量 + BM25 → 加权融合）

        参数:
            user_id:     用户 ID
            query:       查询文本（通常是学生最新消息）
            top_k:       返回条数（两路各先宽召回 RECALL_TOP_K 条，融合后再截到这里）
            hops:        沿 prerequisite 边**回溯补充前置知识**的跳数（0=关闭，默认）。
            library_ids: 可选限定知识库列表（None=老兼容不限；[]=空范围直接返回空）。

        返回:
            [{node_id, node_name, heading, content, score[, library_id]}, ...]
        """
        if not query.strip():
            return []

        allowed_node_ids: Optional[list[str]] = None
        allowed_set: Optional[set[str]] = None
        node_lib_map: dict[str, str] = {}
        if library_ids is not None:
            if not library_ids:
                return []
            allowed_node_ids, node_lib_map = self._resolve_library_node_map(user_id, library_ids)
            if not allowed_node_ids:
                return []
            allowed_set = set(allowed_node_ids)

        # ── 向量腿（宽召回）──
        embeddings = await self._embed([query])
        if embeddings:
            vec_store = self._get_store(user_id)
            if allowed_node_ids is not None:
                vec_results = vec_store.search(
                    user_id, embeddings[0], top_k=RECALL_TOP_K, node_ids=allowed_node_ids
                )
            else:
                vec_results = vec_store.search(
                    user_id, embeddings[0], top_k=RECALL_TOP_K
                )
            for r in vec_results:  # 与 BM25 路统一融合主键
                r["chunk_id"] = _chunk_key(r["node_id"], r.get("chunk_index", 0))
        else:
            logger.warning(
                f"RAG 检索降级：query 嵌入失败（user={user_id}），本条查询只用 BM25 腿"
                "——检查嵌入 API 额度 / DASHSCOPE_API_KEY"
            )
            vec_results = []

        # ── BM25 腿（宽召回）──
        sparse = self._get_sparse(user_id)
        if allowed_node_ids is not None:
            bm25_results = sparse.search(query, node_ids=allowed_node_ids, top_k=RECALL_TOP_K)
        else:
            bm25_results = sparse.search(query, top_k=RECALL_TOP_K)
        # 词面覆盖闸门（P1-3）：挡住"只蹭到一个 bigram"的弱匹配噪音
        if bm25_results:
            kept = [r for r in bm25_results if _passes_bm25_gate(query, r)]
            if len(kept) != len(bm25_results):
                logger.debug(
                    f"BM25 词面覆盖闸门：{len(bm25_results)}→{len(kept)} 条"
                    f"（query={query[:40]!r}）")
            bm25_results = kept

        # ── 融合 ──
        if vec_results or bm25_results:
            # 质量闸门按**各路自己的尺度**判定，而不是卡融合分（理由见 docstring
            # 第 1 条）：单腿命中时融合分只占 alpha 或 (1-alpha) 的份额。
            bm25_ids = {r["chunk_id"] for r in bm25_results}
            vec_ok = {r["chunk_id"] for r in vec_results if r["score"] >= MIN_SCORE}
            fused = fuse(vec_results, bm25_results, alpha=DEFAULT_ALPHA)
            results = [r for r in fused
                       if r["chunk_id"] in bm25_ids or r["chunk_id"] in vec_ok][:top_k]
        else:
            results = self._keyword_search(user_id, query, top_k, allowed_node_ids=allowed_set)

        if hops > 0 and results:
            results = results + self._expand_prerequisites(
                user_id, results, top_k, hops, allowed_node_ids=allowed_set
            )
        if library_ids is not None:
            for r in results:
                r["library_id"] = node_lib_map.get(str(r.get("node_id") or ""), "")
        return results

    def _keyword_search(self, user_id: int, query: str, top_k: int,
                        allowed_node_ids: Optional[set[str]] = None) -> list[dict]:
        """
        嵌入不可用时的**兜底通道**：按图谱节点的 name / summary 做子串匹配。

        为什么查图谱节点本体、而不是 chunks 表：
            走到这里的前提是"两条索引腿都查不出东西"（索引从未建过 / 节点在 BM25
            落地前被删）—— 此时 chunks 表大概率是空的，查它必然一无所获，
            节点本体（nodes）才是权威来源。
            （注意：嵌入欠费**不再**落到这一层 —— 那时 BM25 腿还有结果，见 search 的降级阶梯。）

        匹配规则：
            - name 命中优先（子串包含，大小写不敏感、去首尾空白）→ heading "名称匹配"
            - 其次 summary 命中 → heading "摘要匹配"；两者都不命中则忽略该节点
            - 排序：名称命中在前、摘要命中在后，同档保持节点创建顺序

        分数（不参与向量余弦混排）：
            - 名称命中 0.35 / 摘要命中 0.30，均 ≥ MIN_SCORE，避免下游过滤后为空。
            这就是个**兜底通道**，与向量路径的分数尺度不同、不混排；
            # ponytail: 兜底通道不做 RRF 融合；真要融合见文档 §5.5

        参数:
            user_id: 用户 ID
            query:   查询文本（已保证非空，见 search 早退）
            top_k:   返回条数

        返回:
            [{node_id, node_name, heading, content, score}, ...]（与向量路径结构一致）
        """
        q = query.strip().lower()
        kg = self._open_kg(user_id)
        try:
            name_hits: list[tuple[dict, str, float]] = []
            summary_hits: list[tuple[dict, str, float]] = []
            for node in kg.nodes:
                if allowed_node_ids is not None and node.get("id") not in allowed_node_ids:
                    continue
                name = str(node.get("name") or "")
                summary = str(node.get("summary") or "")
                if q in name.strip().lower():
                    name_hits.append((node, "名称匹配", 0.35))
                elif q in summary.strip().lower():
                    summary_hits.append((node, "摘要匹配", 0.30))

            results: list[dict] = []
            for node, heading, score in (name_hits + summary_hits)[:top_k]:
                content = kg.get_node_content_preview(
                    node["id"], max_lines=20, max_chars=800
                )
                if not content.strip():
                    content = str(node.get("summary") or "")  # 无正文退回摘要
                results.append({
                    "node_id": node["id"],
                    "node_name": node.get("name", ""),
                    "heading": heading,
                    "content": content,
                    "score": score,
                })
            return results
        finally:
            kg.close()

    def _expand_prerequisites(self, user_id: int, hits: list[dict],
                              top_k: int, hops: int,
                              decay: float = 0.6,
                              allowed_node_ids: Optional[set[str]] = None) -> list[dict]:
        """
        沿 prerequisite 边反向回溯 hops 跳，补出语义初检召回不到的前置知识片段。

        只回溯"前置"方向：学生卡住时最需要补的是基础，而不是超纲的后续内容。
        命中分数按 decay^depth 衰减，保证排序仍排在语义初检之后。
        （ponytail: 补充条数上限 = top_k，注入体量最多翻倍；要收紧就改这里。）
        """
        kg = self._open_kg(user_id)
        try:
            # 反向邻接 to(后继) → [from(前置)]，边语义见 knowledge_graph.get_prerequisites
            parents: dict[str, list[str]] = {}
            for e in kg.edges:
                if e.get("relation") == "prerequisite" and e.get("from_node") and e.get("to_node"):
                    if allowed_node_ids is not None and (
                        e["from_node"] not in allowed_node_ids
                        or e["to_node"] not in allowed_node_ids
                    ):
                        continue
                    parents.setdefault(e["to_node"], []).append(e["from_node"])

            base_score = max((h.get("score", 0.0) for h in hits), default=0.0)
            seen = {h.get("node_id") for h in hits}
            frontier = [h["node_id"] for h in hits if h.get("node_id")]
            extra: list[dict] = []

            for depth in range(1, hops + 1):
                nxt: list[str] = []
                for nid in frontier:
                    for pid in parents.get(nid, []):
                        if pid in seen:
                            continue
                        if allowed_node_ids is not None and pid not in allowed_node_ids:
                            continue
                        seen.add(pid)
                        node = kg.get_node(pid)
                        content = kg.get_node_content_preview(pid, max_lines=20, max_chars=800)
                        if not node or not content.strip():
                            continue
                        extra.append({
                            "node_id": pid,
                            "node_name": node.get("name", ""),
                            "heading": "前置知识",
                            "content": content,
                            "score": round(base_score * (decay ** depth), 4),
                        })
                        nxt.append(pid)
                frontier = nxt
                if not frontier:
                    break

            extra.sort(key=lambda h: h["score"], reverse=True)
            return extra[:max(1, top_k)]
        finally:
            kg.close()

    # ────────────────────────────────────────────
    #  信息
    # ────────────────────────────────────────────

    def stats(self, user_id: int, library_id: Optional[str] = None) -> dict:
        """返回某用户的索引统计（chunks=向量腿，sparse_chunks=BM25 腿；支持按 library_id 过滤）"""
        if library_id is not None:
            allowed_node_ids, _ = self._resolve_library_node_map(user_id, [library_id])
            if not allowed_node_ids:
                return {"chunks": 0, "sparse_chunks": 0, "library_id": library_id}
            rag_db = self.data_dir / str(user_id) / "rag.db"
            chunks = (
                self._get_store(user_id).count_for_nodes(user_id, allowed_node_ids)
                if (user_id in self._stores or rag_db.exists())
                else 0
            )
            whoosh_dir = self.data_dir / str(user_id) / "whoosh_index"
            sparse_chunks = (
                self._get_sparse(user_id).count_for_nodes(allowed_node_ids)
                if (user_id in self._sparse or whoosh_dir.exists())
                else 0
            )
            return {
                "chunks": chunks,
                "sparse_chunks": sparse_chunks,
                "library_id": library_id,
            }
        return {
            "chunks": self._get_store(user_id).count(user_id),
            "sparse_chunks": self._get_sparse(user_id).count(),
            "library_id": None,
        }


# 全局 RAG 管理器单例
rag_manager = RagManager()
