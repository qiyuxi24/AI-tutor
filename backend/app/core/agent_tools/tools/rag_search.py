"""工具 `rag_search` —— 检索知识图谱 / 上传知识库，返回带来源标注的片段。

实现是「四层 RAG 体系」的对外收口：真正干活的是 `core/rag_pipeline/`（`RagSource` 协议
+ 纯规则 router + 多源 gather）；本模块负责参数夹取、来源过滤、结果格式化，
以及**同步↔异步跨层适配**。

⚠️ 同步/异步：`rag_search` 是同步函数（由 `dispatch` 放进 `asyncio.to_thread` 执行），
  但它内部要 await `pipeline.run` —— 所以必须用 `_run_async` 桥另起事件循环。
  见 `tools/README.md`「同步↔异步桥」。

已知缺口：**图谱 RAG 未接混合检索**（whoosh 的 `node_id` 是 NUMERIC，与图谱 TEXT id 冲突）。
"""

from typing import Optional

from ..registry import TIER_FREE, _spec


def _run_async(coro) -> object:
    """同步→异步桥：复用**主 loop** 跑协程（`core/runtime.py::run_sync`）。

    背景：同步 handler 被 `dispatch.execute_kg_tool_async` 放进 `asyncio.to_thread` 的工作线程，
    该线程**没有运行中的事件循环**。旧做法是在新线程里 `asyncio.run` 新建临时 loop ——
    但检索要嵌入（`llm/clients.py` 的 AsyncOpenAI 单例）、`node_indexer` 的按用户锁与
    whoosh writer 都绑定主 loop，跨 loop 复用会**静默降级**
    （"Event loop is closed" → `embed_texts` 返回 [] → 向量腿整条消失）。
    现统一把协程丢回主 loop（`run_coroutine_threadsafe`）；无主 loop（脚本/同步测试）
    才退回临时 loop。
    """
    from app.core import runtime
    return runtime.run_sync(coro)


def rag_search(query: str, source: str = "all",
               top_k: int = 3, user_id: Optional[int] = None,
               hops: int = 0,
               *,
               actor_id: Optional[int] = None,
               library_id: Optional[str] = None,
               library_ids: Optional[list[str]] = None,
               library_name_map: Optional[dict[str, str]] = None,
               read_only: bool = False) -> str:
    """
    RAG 检索工具（MCP 风格）：检索知识图谱 / 知识库，返回相关片段供 LLM 使用。

    参数:
        query:            要检索的内容（学生当前话题或子问题）
        source:           检索来源 'graph'（知识图谱）/'kb'（上传知识库）/'all'（全部）
        top_k:            返回条数（1~5）
        user_id:          存储归属用户 ID（owner_id；None 时无法检索）
        hops:             图谱扩跳深度（0~3，默认 0）
        actor_id:         实际提问者 ID（用于读取 usage_mode 与 HyDE 计费；缺省回落 user_id）
        library_id:       当前活动知识库 ID（可选）
        library_ids:      允许检索的知识库 ID 列表（None=老兼容不限）
        library_name_map: `library_id -> library_name` 映射（用于标注 `[库名]` 出处）
        read_only:        True 表示只读对话（跳过引用计数写入）

    返回:
        格式化的检索结果文本；检索失败或为空时返回友好提示（不抛异常，让 LLM 直接使用）。
    """
    if not user_id:
        return "检索失败：无法确定用户上下文，请基于已有知识回答。"

    try:
        top_k = max(1, min(int(top_k), 5))
    except (TypeError, ValueError):
        top_k = 3
    try:
        hops = max(0, min(int(hops), 3))
    except (TypeError, ValueError):
        hops = 0
    source = (source or "all").lower()

    from app.core.rag_pipeline import pipeline, RagContext

    # 商用模式过滤按实际提问者 actor_id 判定（不读原作者画像），读不到回退 personal
    from app.core.profile import get_usage_mode
    mode = get_usage_mode(actor_id or user_id)

    if source == "graph":
        sources = {"graph"}
    elif source == "kb":
        sources = {"kb"}
    else:
        sources = None

    ctx = RagContext(
        user_id=user_id,
        query=query,
        top_k=top_k,
        sources=sources,
        mode=mode,
        metadata={"graph_hops": hops},
        actor_id=actor_id,
        library_id=library_id,
        library_ids=library_ids,
        library_name_map=dict(library_name_map or {}),
        read_only=read_only,
    )
    hits = _run_async(pipeline.run(ctx))

    # 不再按 h.source 二次过滤：源选择已由 ctx.sources 在管道内完成（单一事实源）。
    if not hits:
        return "未检索到相关内容，请基于已有知识回答，或换个角度再试。"

    lines = []
    for i, h in enumerate(hits, 1):
        lib_name = (h.metadata or {}).get("library_name") or ""
        header = f"[{i}] 来源:{h.source}"
        if lib_name:
            header += f" | [{lib_name}]"
        if h.path:
            header += f" | 出处:{h.path}"
        lines.append(header)
        lines.append(h.content)
    return "\n\n".join(lines)


DESCRIPTION = ("检索知识库/知识图谱中与某话题最相关的内容片段。当学生的问题涉及某个具体知识点、"
               "需要从已有的学习资料或图谱节点中找依据时，可调用此工具获取相关片段。"
               "返回内容带来源标注，可据此更准确地回答或引用。")

PARAMETERS = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "要检索的内容，用学生当前话题或你想深挖的子问题表述"},
        "source": {"type": "string", "enum": ["graph", "kb", "all"],
                   "description": "检索来源：graph=知识图谱，kb=上传知识库，all=全部（默认）"},
        "top_k": {"type": "integer", "description": "返回条数 1~5（默认 3）"},
        "hops": {"type": "integer", "minimum": 0, "maximum": 3,
                 "description": "图谱扩跳深度（默认 0）。设为 1~2 时会沿前置关系额外补出与当前话题字面不相似、但学生必须先学过的基础知识点。当学生卡住、或想讲清『为什么是这样』需要牵扯到前置概念时使用；只做概念定位时保持 0。"},
    },
    "required": ["query"],
}

GUIDANCE = """
检索知识库/知识图谱中最相关的片段（返回内容带来源标注）。
- **何时用**：学生的问题涉及某个具体知识点、需要从已学图谱或上传资料中找依据、
  或你想确认某个概念的资料时。
- 拿到片段后据此准确回答并标注出处（如"据你之前学的《数据结构》第 2 章…"）；
  没检索到内容就基于已有知识回答即可，**不要编造**。
- `hops=1~2`：学生卡住、或要讲清"为什么是这样"需要牵扯前置概念时，
  沿前置关系补出字面不相似但必须先学过的基础知识点；只做概念定位时保持 0。
"""


def handler(args, kg) -> str:
    lib_id = getattr(kg, "library_id", None)
    lib_ids = getattr(kg, "rag_library_ids", None)
    if lib_ids is None and lib_id is not None:
        lib_ids = [lib_id]
    lib_names = getattr(kg, "rag_library_names", None) or {}
    actor_id = getattr(kg, "actor_id", None)
    read_only = bool(getattr(kg, "read_only", False))
    return rag_search(
        args.get("query", ""),
        source=args.get("source", "all"),
        top_k=int(args.get("top_k", 3)),
        user_id=kg.user_id,
        hops=int(args.get("hops", 0) or 0),
        actor_id=actor_id,
        library_id=lib_id,
        library_ids=lib_ids,
        library_name_map=lib_names,
        read_only=read_only,
    )


SPEC = _spec("rag_search", DESCRIPTION, PARAMETERS, handler, guidance=GUIDANCE,
             tier=TIER_FREE)
