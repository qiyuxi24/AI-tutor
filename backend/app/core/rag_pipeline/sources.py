"""
RAG 管道：检索数据源（RagSource）与内置数据源实现。

设计：
- RagSource 是协议（Protocol），定义统一检索接口。新增数据源 = 实现该协议 + 注册进 pipeline，不改上层。
- GraphRagSource：知识图谱 RAG 源（数据来自 knowledge_graph 节点 MD，经 rag_manager 语义检索）
- KbRagSource：上传文档知识库源（数据来自 kb_manager，支持目录范围 node_ids 过滤）
  —— 命中后累计来源引用次数（B3.3）：异步落库不阻塞，统计失败绝不影响检索。

鲁棒性：
- 每个源的检索异常由 pipeline 统一 try/except 隔离；源自身只负责"尽力返回"，失败时允许抛错。
- 检索是增强而非必需，任何失败都不应阻塞主对话。
"""

import asyncio
import logging
from typing import Optional, Protocol, runtime_checkable

logger = logging.getLogger("ai-tutor")

from app.core import runtime
from app.core.rag_pipeline.types import RagContext, RagHit


@runtime_checkable
class RagSource(Protocol):
    """RAG 数据源协议：实现类需提供 name、should_query、retrieve。

    可选属性 `required: bool = False`：为 True 表示"每次必须送达、不受节流与源选择影响"
    （这类源是"上下文"而非"按需检索"，见 RagPipeline.run）。
    """
    name: str

    def should_query(self, ctx: RagContext) -> bool:
        """
        判断是否需要对当前查询执行检索。
        数据源可据此做"按需"决策（例如无知识库范围时知识库源不检索）。
        """
        ...

    async def retrieve(self, ctx: RagContext) -> list[RagHit]:
        """执行检索，返回统一格式的命中列表（已按分数降序）。"""
        ...


class GraphRagSource:
    """
    知识图谱 RAG 源。

    检索知识图谱节点的语义相关片段（经 rag/manager.py 的向量语义检索）。
    通常无条件参与（图谱是核心教学内容），除非查询被 pipeline 判定为无需检索。
    """

    name = "graph"

    def should_query(self, ctx: RagContext) -> bool:
        return True

    async def retrieve(self, ctx: RagContext) -> list[RagHit]:
        from app.core.rag.manager import rag_manager
        # 图谱结构性扩跳（ctx.metadata 由调用方给出，缺省 0=纯语义检索）
        hops = int(ctx.metadata.get("graph_hops") or 0)
        if ctx.library_ids is not None:
            results = await rag_manager.search(
                ctx.user_id, ctx.query, top_k=ctx.top_k, hops=hops,
                library_ids=ctx.library_ids,
            )
        else:
            results = await rag_manager.search(
                ctx.user_id, ctx.query, top_k=ctx.top_k, hops=hops,
            )
        hits = []
        for r in results:
            lib_id = str(r.get("library_id") or "")
            lib_name = (ctx.library_name_map or {}).get(lib_id, "") if lib_id else ""
            meta = {
                "node_id": r.get("node_id"),
                "node_name": r.get("node_name"),
                "chunk_index": r.get("chunk_index"),
            }
            if lib_id:
                meta["library_id"] = lib_id
                meta["library_name"] = lib_name
            hits.append(RagHit(
                source=self.name,
                content=r.get("content", ""),
                score=r.get("score", 0.0),
                heading=r.get("heading", ""),
                path=r.get("node_name", ""),
                metadata=meta,
            ))
        return hits


def _bump_reference_stats(user_id: int, node_ids: list) -> None:
    """
    RAG 命中后累计来源引用次数（B3.3）：**有运行中的事件循环 → 后台任务；否则同步写一行**。

    为什么分两路：检索既可能跑在长期存活的请求循环（chat_service → pipeline.run），
    也可能跑在同步桥（tools/rag_search._run_async）。同步桥自 2026-10-11 起优先复用
    **主 loop**（core/runtime.py），仅无主 loop（脚本/同步测试）时用临时 loop ——
    临时 loop 关闭会取消尚未执行的 pending 任务，实测（2026-09-20）：后台协程
    **写库前有 await 就必丢**，直接写（无 await）能落地 —— 所以
    `_write_reference_stats_async` 里**不得在写库前 await**（对所有 loop 都安全）。
    无 loop 时（脚本/测试直调）同步写一行 UPDATE，本地 sqlite 微秒级，不构成阻塞。

    统计是增强而非必需：任何异常都在 _write_reference_stats 内吞掉，绝不影响检索结果。
    """
    ids = sorted({int(n) for n in node_ids if n is not None})
    if not ids:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _write_reference_stats(user_id, ids)
    else:
        runtime.spawn(_write_reference_stats_async(user_id, ids))


def _write_reference_stats(user_id: int, node_ids: list[int]) -> None:
    """落库（同步）：按入库 kb 节点 ID 批量 +1；异常吞掉并记日志（统计不影响检索）。"""
    try:
        from app.core.collector.manager import collector_manager
        collector_manager.store_mgr._get_store(user_id).increment_times_referenced(node_ids)
    except Exception as e:
        logger.warning(f"引用次数累计失败（已忽略，不影响检索）: {e}")


async def _write_reference_stats_async(user_id: int, node_ids: list[int]) -> None:
    """后台任务外壳。⚠️ 写库前**不得有 await**（临时 loop 关闭会取消未执行的任务）。"""
    _write_reference_stats(user_id, node_ids)


class KbRagSource:
    """
    上传文档知识库源。

    参与与否由**自己**决定（见 should_query）：用户有已索引资料就参与。
    `ctx.kb` 只是**检索范围**，不是开关：
    - ctx.kb.node_ids 非空 → 只在指定目录范围内检索（目录展开为文件列表后混合检索）
    - ctx.kb 为 None / node_ids 为空 → 不限范围，检索该用户全部上传文档

    命中后累计来源引用次数（B3.3，见 _bump_reference_stats）：按命中片段的 node_id
    累加 resources.times_referenced（同一文档多片段命中只计 1 次引用）。
    """

    name = "kb"

    def should_query(self, ctx: RagContext) -> bool:
        """
        源自证可用性：只看"该用户（或目标库集合）有没有已索引资料"，不看调用方传了什么。
        """
        from app.core.kb.kb_manager import kb_manager
        if ctx.library_ids is not None:
            return kb_manager.has_indexed_content(ctx.user_id, library_ids=ctx.library_ids)
        return kb_manager.has_indexed_content(ctx.user_id)

    async def retrieve(self, ctx: RagContext) -> list[RagHit]:
        from app.core.kb.kb_manager import kb_manager

        scope = ctx.kb or {}                    # 范围可缺省：None = 不限范围
        node_ids = scope.get("node_ids") or []
        kb_name = scope.get("name") or "我的知识库"

        # 目录节点 → 递归展开为文件节点 ID 列表（空选区绝不放大为全库）。
        file_node_ids: list[int] = []
        for nid in node_ids:
            collected = kb_manager.collect_files(ctx.user_id, nid)
            file_node_ids.extend(collected)
        file_node_ids = list(set(file_node_ids))
        user_scoped = bool(node_ids)            # 用户是否显式点选了具体文件/目录

        # 三路交集 ①：按库作用域收口
        lib_scoped = ctx.library_ids is not None
        if lib_scoped:
            lib_files = kb_manager.list_libraries_file_ids(ctx.user_id, ctx.library_ids or [])
            if not lib_files:
                return []
            if user_scoped:
                lib_set = set(lib_files)
                file_node_ids = [f for f in file_node_ids if f in lib_set]
            else:
                file_node_ids = list(lib_files)
            if not file_node_ids:
                return []

        # 三路交集 ②：商用模式白名单（决策 #23）
        allowed = kb_manager.allowed_node_ids(ctx.user_id, ctx.mode)
        if allowed is not None:
            if user_scoped or lib_scoped:
                allowed_set = set(allowed)
                file_node_ids = [f for f in file_node_ids if f in allowed_set]
            else:
                file_node_ids = list(allowed)
            if not file_node_ids:
                return []
            search_scope = file_node_ids
        else:
            search_scope = file_node_ids if (user_scoped or lib_scoped) else None

        # 解耦噪声闸门与库过滤：未手动点选文件时仍保持严格 unscoped 阈值！
        if lib_scoped:
            results = await kb_manager.search(
                ctx.user_id, ctx.query,
                node_ids=search_scope,
                top_k=ctx.top_k,
                unscoped=(not user_scoped),
            )
        else:
            results = await kb_manager.search(
                ctx.user_id, ctx.query,
                node_ids=search_scope,
                top_k=ctx.top_k,
            )

        file_lib_map: dict[int, str] = {}
        if lib_scoped and results:
            hit_file_ids = [int(r["node_id"]) for r in results if r.get("node_id") is not None]
            file_lib_map = kb_manager.file_library_map(ctx.user_id, hit_file_ids)

        hits = []
        for r in results:
            nid = r.get("node_id")
            meta = {
                "node_id": nid,
                "chunk_id": r.get("chunk_id"),
                "kb_name": kb_name,
            }
            if lib_scoped and nid is not None:
                lid = file_lib_map.get(int(nid), "")
                if lid:
                    meta["library_id"] = lid
                    meta["library_name"] = (ctx.library_name_map or {}).get(lid, "")
            hits.append(RagHit(
                source=self.name,
                content=r.get("content", ""),
                score=r.get("score", 0.0),
                heading=r.get("heading", ""),
                path=self._path_label(r),
                metadata=meta,
            ))
        # B3.3：他人库只读对话绝不修改原作者引用计数
        if not ctx.read_only:
            _bump_reference_stats(ctx.user_id, [h.metadata.get("node_id") for h in hits])
        return hits

    @staticmethod
    def _path_label(r: dict) -> str:
        """尽可能给出文档来源路径标签（暂无则退回片段标题）。"""
        path = r.get("path") or ""
        if path:
            return path
        heading = r.get("heading") or ""
        return heading


class GraphStructureSource:
    """
    图谱**结构**注入源：把 `graph_analyzer.build_graph_context` 的产物作为一条命中返回。

    与 GraphRagSource 职责不同：
    - 本源给"结构"（有哪些知识点 / 掌握度 / 关系）—— 教学的唯一边界，必须每次送达
    - GraphRagSource 给"内容"（与当前话题相关的节点正文片段）—— 按需检索

    required=True：不受 query 节流与调用方 `ctx.sources` 影响（见 RagPipeline.run）。
    kg 实例由调用方经 `ctx.metadata["kg"]` 传入；未传则返回空 —— **不得**自行打开
    KnowledgeGraph（会让没有 kg 的调用方/测试去碰真实数据库）。
    """

    name = "graph_structure"
    required = True

    def should_query(self, ctx: RagContext) -> bool:
        return True

    async def retrieve(self, ctx: RagContext) -> list[RagHit]:
        from app.core.graph_analyzer import build_graph_context

        kg = ctx.metadata.get("kg")
        if kg is None:
            return []
        hide_mastery = bool(ctx.read_only or ctx.metadata.get("hide_mastery"))
        kwargs = {
            "detailed": bool(ctx.metadata.get("graph_detailed", True)),
            "focus_node_id": ctx.metadata.get("focus_node_id") or "",
            "max_chars": ctx.metadata.get("graph_max_chars"),
            # P1-1 选片：本次 query 的焦点节点（None/空 → 退化为全量固定注入）
            "focus_ids": ctx.metadata.get("focus_ids"),
        }
        if hide_mastery:
            kwargs["hide_mastery"] = True
        text = build_graph_context(kg, **kwargs)
        if not text or not text.strip():
            return []
        return [RagHit(source=self.name, content=text, score=1.0)]
