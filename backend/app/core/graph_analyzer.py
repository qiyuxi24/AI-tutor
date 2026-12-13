"""
图谱分析器：分析师生对话，自动发现新概念和新关系

职责：
- 接收一段用户消息和 AI 回复
- 结合当前知识图谱的节点和边信息
- 调用大模型判断是否有需要新增/修改的节点或关系
- 返回结构化的建议列表

文件关系：
- 依赖 core/llm 包的 call_llm()（不带工具的一次性文本模式）
- 依赖 core/knowledge_graph.py 的 KnowledgeGraph 获取当前图谱信息
"""

import logging
from typing import Optional
from app.core.config import settings
from app.core.llm import call_llm, extract_json
from app.core.error_codes import ErrorCode, log_error, log_info, publish_error_event

logger = logging.getLogger("ai-tutor")

# 图谱分析的输出预算（2026-11-16 关思考时一并定档）：默认 2000 对这条 prompt 偏小。
# 依据不是"思考多给了余量"，而是**正文本身**就不止 2000：SYSTEM_PROMPT 规则 7 要求
# 每个 add_node 附完整 Markdown 讲解（定义/要点/示例），一次给出 2~3 个新概念就顶穿。
# 实测（data/agent_runs/llm_usage，kind=graph_analyze，共 44 次）：
#   · 未撞顶的调用里，正文（completion - reasoning）最大值 1845、次高 1753
#     —— 距 2000 只剩不到 10% 余量；
#   · 2026-10-10 22:30 有一次 completion 直接撞满 2000（finish=length）→ 硬截断、
#     JSON 解析失败（E-GRAPH-002「分析结果格式异常」），整轮图谱建议被丢。
# 关思考**不改变**正文该写多长（只把被思考挤掉的预算还给正文），所以撞顶概率只升不降
# → 抬到 4000（≈ 最大成功正文的 2 倍余量，仍低于 call_llm 空回复重试的 8000 档）。
GRAPH_ANALYZE_MAX_TOKENS = 4000


# ── 图谱分析专用系统提示词 ──
# 要求模型以严格的 JSON 格式返回分析结果
ANALYZER_SYSTEM_PROMPT = """你是一个知识图谱分析专家。你的任务是分析一段师生对话，判断是否出现了当前知识图谱中不存在的新概念或新关系。

## 核心原则：宁可漏过，不可乱连

知识图谱的质量远比数量重要。一条错误的关系会误导学生的学习路径。
因此你必须严格遵循以下判断标准：

## 关系语义判断标准

在建议任何边（add_edge 或 recommended_edges）之前，你必须确认两个节点之间存在实质性的知识关联：

### 1. prerequisite（前置依赖）
- **定义**：必须先掌握 A，才能理解 B
- **判断标准**：如果学生不懂 A，就不可能学会 B → prerequisite
- **反例**：A 和 B 虽然属于同一学科但学习顺序可以互换 → 不是 prerequisite
- **关键问题**：A 的知识是否在 B 的定义/推导/应用中直接被使用？

### 2. related（相关）
- **定义**：A 和 B 共享核心概念、方法或应用场景
- **判断标准**：理解 A 有助于理解 B，但不是必需的
- **反例**：仅仅因为两个概念在同一节课中被提到 → 不是 related
- **关键问题**：A 和 B 是否有共享的底层原理或可类比的结构？

### 3. confusion（易混淆）
- **定义**：A 和 B 容易被学生混淆
- **判断标准**：学生在学习过程中常常分不清 A 和 B 的区别
- **反例**：两个概念名称相似但含义完全不同且不易混淆 → 不是 confusion
- **关键问题**：这两个概念在名称、定义或应用场景上是否存在容易导致误解的相似性？

### 4. extension（扩展）
- **定义**：B 是 A 的更深入/更广义/更特化的版本
- **判断标准**：B 是在 A 的基础上发展出来的更高级概念
- **反例**：B 只是和 A 不同而已，不是 A 的延伸 → 不是 extension
- **关键问题**：B 是否直接建立在 A 的理论框架之上，而不是仅仅和 A 并列？

## 高置信度要求

- confidence 表示你对这条建议有多确定
- 对于 add_edge，只有在你确信两个节点之间有明确的知识关系时，才给出 confidence >= 0.7
- 如果你只是在猜测可能有关系，confidence 必须 <= 0.5
- 如果两个节点之间的关系模糊、牵强、或仅基于表面相似性，confidence <= 0.4
- **宁可 confidence 低让系统过滤掉，也不要给出不确定的关系**

## 输出要求
你必须只输出一个严格的 JSON 对象，不要用 Markdown 代码块包裹，不要添加任何解释文字。
JSON 格式如下：

{
  "suggestions": [
    {
      "action": "add_node",
      "node": {
        "id": "英文下划线ID",
        "name": "中文名称",
        "tags": ["标签1", "标签2"],
        "file": "nodes/英文ID.md",
        "summary": "一句话概括这个知识点",
        "content": "这个知识点的Markdown详细内容，至少包含定义、要点、示例"
      },
      "recommended_edges": [
        { "from": "源节点ID", "to": "新节点ID", "relation": "prerequisite|related|confusion|extension", "label": "简短标签如'前置知识'、'相关概念'、'易混淆'、'扩展延伸'" }
      ],
      "confidence": 0.85,
      "reason": "为什么建议添加这个节点"
    },
    {
      "action": "add_edge",
      "edge": { "from": "源节点ID", "to": "目标节点ID", "relation": "prerequisite|related|confusion|extension", "label": "简短标签如'前置知识'、'相关概念'、'易混淆'、'扩展延伸'" },
      "confidence": 0.9,
      "reason": "为什么建议添加这条边"
    },
    {
      "action": "update_content",
      "node_id": "已有节点ID",
      "content_snippet": "建议补充的内容片段",
      "confidence": 0.8,
      "reason": "为什么建议更新这个节点的内容"
    },
    {
      "action": "none"
    }
  ]
}

## 规则
1. 如果对话没有引入任何不在图谱中的概念，返回 action="none" 的单条建议
2. confidence 取值 0.0~1.0，表示你对这条建议的信心
3. 新增节点时，必须同时给出 recommended_edges，但只关联真正有语义关系的已有节点（至少1条，但不要为了凑数而乱连）
4. 边的 relation 只能是：prerequisite（前置依赖）、related（相关）、confusion（易混淆）、extension（扩展）
5. 不要建议删除节点或边
6. 答案必须是有效的 JSON，不要包含换行符以外的控制字符
7. **重要**：新增节点的 content 字段必须根据对话内容填写完整的 Markdown 知识讲解，包含定义、要点、示例等，不要留空
8. **关键**：对于 recommended_edges 中的每条边，reason 字段必须解释为什么这两个节点之间确实存在该关系，不能只写"因为对话中提到了"
"""


# ── 图谱注入体量控制（2026-09-13）──
# 背景：主对话路径曾把全量节点（每节点 ≈260 字符 = 名称/掌握度/难度行 + 200 字摘要）
# 与全量边无上限注入 system prompt，约 200 节点即自身顶穿 32K token 预算，
# context_guard 对此只能"照发 + warning"（静默失效）。
# 现按三档降级取第一档能放下的；降级时**必须**显式标注展示范围，否则模型会误判
# 图谱只有这么大（参照系契约 I1-3 反面）。
#
# 降级顺序 = 节点内容摘要 → 节点数：摘要是可省项（改由 rag_search 现取），
# 节点框架不可省（它就是「教学的唯一边界」）。


def _render_graph_block(kg, nodes: list, edges: list, mode: str,
                        hide_mastery: bool = False) -> str:
    """把（已选定的）节点/边渲染为注入文本。

    mode: preview（含摘要）/ compact（省摘要）/ overview（仅名称+标签）；
    表头用图谱真实规模（不用展示数），便于配合展示范围说明。

    边同样走**邻接式**（前置挂节点行尾、只写名称）：早先每行打印
    `from → to (relation): label` 两个英文 id，线上 233 条边独占 17549 字，
    把 123 个节点挤掉 54 个（整科消失）—— 同一份信息换种排法就不必删节点。
    """
    name_of = {n["id"]: n["name"] for n in nodes}
    prereq = _prereq_map(edges, set(name_of), name_of) if nodes else {}

    node_lines = []
    for n in nodes:
        if mode == "overview":
            # 概览模式：仅 ID + 名称 + 标签（用于分析 LLM）
            node_lines.append(f"  [{n['id']}] {n['name']} (标签: {', '.join(n.get('tags', []))})")
            continue
        if hide_mastery:
            line = f"  [{n['id']}] {n['name']}"
        else:
            line = f"  [{n['id']}] {n['name']} (掌握度:{n.get('mastery', 0)})"
        pre = prereq.get(n["id"]) or []
        if pre:
            line += f" ← {'、'.join(pre)}"
        if mode == "preview":
            # 详细模式：附 MD 摘要（走 KnowledgeGraph 的内容缓存，减少文件 I/O）
            content = kg.get_node_content_preview(n["id"])
            line += f"\n    摘要: {content[:200].replace(chr(10), ' ')}"
        node_lines.append(line)
    node_list = "\n".join(node_lines) if node_lines else "  (暂无节点)"

    rel_lines = _relation_lines(edges, set(name_of), name_of) if nodes else []
    if rel_lines:
        edge_list = "\n".join(rel_lines)
    else:
        edge_list = "(前置关系已标在上方节点行尾)" if prereq else "  (暂无关系)"

    return f"""## 当前知识图谱

### 现有节点（共 {len(kg.nodes)} 个）
{node_list}

### 现有关系（共 {len(kg.edges)} 条）
{edge_list}"""


def _visible_edges(nodes: list, edges: list) -> list:
    """只保留两端都在展示集内的边（限量展示时避免引用不存在的节点）。"""
    ids = {n["id"] for n in nodes}
    return [e for e in edges if e["from_node"] in ids and e["to_node"] in ids]


def _focus_order(nodes: list, edges: list, focus_node_id: str) -> list:
    """把当前教学节点及其直接邻居排到最前 —— 截断不能把正在讲的节点丢掉。"""
    ids = {n["id"] for n in nodes}
    if not focus_node_id or focus_node_id not in ids:
        return nodes
    near = {focus_node_id}
    for e in edges:
        if e["from_node"] == focus_node_id:
            near.add(e["to_node"])
        elif e["to_node"] == focus_node_id:
            near.add(e["from_node"])
    return [n for n in nodes if n["id"] in near] + [n for n in nodes if n["id"] not in near]


def _scope_note(preview_dropped: bool, shown_n: int, total_n: int,
                shown_e: int, total_e: int) -> str:
    """降级说明（未降级时返回空串）。"""
    parts = []
    if preview_dropped:
        parts.append("为控制上下文体量，上述节点已省略内容摘要（不等于该节点没有内容）；"
                     "需要某知识点的详细讲解时，调用 rag_search 检索。")
    if shown_n < total_n or shown_e < total_e:
        parts.append(f"当前展示范围：节点 {shown_n}/{total_n} 个、关系 {shown_e}/{total_e} 条"
                     f"（已按与当前教学节点的邻近程度优先保留），未列出的部分并非不存在，"
                     f"需要时可用 rag_search 检索。")
    if not parts:
        return ""
    return "\n\n> 说明：" + " ".join(parts)


def build_graph_context(kg, detailed: bool = False,
                        max_chars: int | None = None,
                        focus_node_id: str = "",
                        focus_ids: list[str] | None = None,
                        hide_mastery: bool = False) -> str:
    """
    构造当前图谱的注入文本（独立函数，无需创建 GraphAnalyzer 实例）。

    参数:
        kg:            KnowledgeGraph 实例
        detailed:      True=附节点 MD 摘要（对话注入）；False=仅名称+标签（分析 LLM）
        max_chars:     注入文本字符上限。None=settings.graph_inject_max_chars；0=不限制
        focus_node_id: 当前正在教学的节点 ID，限量展示时优先保留其邻域
        focus_ids:     **本次 query 的焦点节点**（P1-1，2026-10-11）：非空时切成
                       「全量骨架（定界，无摘要）+ 焦点邻域（带摘要）」两段。
                       为空 → 完全走旧路径（逐字符不变，保证"判不出焦点就退化为现状"）。
        hide_mastery:  True=隐藏掌握度（他人知识库只读对话防泄密）

    返回:
        格式化的图谱信息字符串（节点列表 + 关系列表，超限时附展示范围说明）

    体量控制（2026-09-13）：未超限时输出与旧实现逐字符一致；超限按三档降级取第一档
    能放下的 —— ① 全量含摘要 → ② 全量省摘要 → ③ 限量节点 + 相应边。

    P1-1 选片（contract §5 G1 第 1、2 步）：图谱是教学的**可行域**，每次调用必须定界
    （L1 不变量 I1-1）—— 所以骨架段**永不按 query 删节点**；按 query 变的只有"细节给哪一块"
    （S4-b 焦点邻域）。注意这是**选片**，不是"检索命中才注入"（契约 §8）。
    """
    cap = settings.graph_inject_max_chars if max_chars is None else max_chars
    nodes, edges = list(kg.nodes), list(kg.edges)
    mode = "preview" if detailed else "overview"

    if detailed and focus_ids:
        ids = {n["id"] for n in nodes}
        focus = [f for f in focus_ids if f in ids]
        if focus:
            return _render_focus_blocks(
                kg, nodes, edges, focus, cap, hide_mastery=hide_mastery
            )

    text = _render_graph_block(kg, nodes, edges, mode, hide_mastery=hide_mastery)
    if not nodes or cap <= 0 or len(text) <= cap:
        return text

    # 降级 ①：省节点内容摘要（保住框架完整性 —— 名称/掌握度/难度/边全在）
    preview_dropped = False
    if detailed:
        preview_dropped, mode = True, "compact"
        compact = _render_graph_block(
            kg, nodes, edges, mode, hide_mastery=hide_mastery
        ) + _scope_note(
            True, len(nodes), len(nodes), len(edges), len(edges))
        if len(compact) <= cap:
            logger.info(f"图谱注入降级: 省节点摘要（{len(nodes)} 节点、{len(compact)} 字符，上限 {cap}）")
            return compact

    # 降级 ②：限量节点（当前教学节点邻域优先），边只保留两端都在展示集内的。
    # 说明文字计入长度 —— 展示范围说明本身不能把注入推过上限。
    ordered = _focus_order(nodes, edges, focus_node_id)

    def render(k: int) -> str:
        shown = ordered[:k]
        visible = _visible_edges(shown, edges)
        return _render_graph_block(
            kg, shown, visible, mode, hide_mastery=hide_mastery
        ) + _scope_note(
            preview_dropped, k, len(nodes), len(visible), len(edges))

    # 二分求最大可展示节点数（文本长度随 k 单调不减），模式同 context_guard
    lo, hi, best = 1, len(ordered), 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if len(render(mid)) <= cap:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1

    text = render(best)
    logger.info(
        f"图谱注入降级: 节点 {best}/{len(nodes)}、"
        f"{len(text)} 字符（上限 {cap}，模式 {mode}）"
    )
    return text


# ── P1-1：按 query 选片（全量骨架常驻 + 焦点邻域给细节）──────────────
# 契约 G1 第 1、2 步；`focus_ids` 为空时完全走上面的旧路径。
GRAPH_FOCUS_HOPS = 2            # 焦点邻域半径（±N 跳）
GRAPH_FOCUS_MAX_NODES = 12      # 焦点邻域最多给多少个节点的摘要（体量闸门）

# 焦点邻域降级阶梯（P1-2）：先砍摘要 → 再砍邻域规模 → 骨架段最后才缩（缩时显式标注）
_DROP_SUMMARY_NOTE = ("为控制体量，本次只给了**焦点邻域**的节点摘要（不等于其他节点没有内容）；"
                      "需要其他知识点的详细讲解时调用 rag_search 检索。")

_RELATION_CN = {"prerequisite": "前置", "related": "相关",
                "confusion": "易混淆", "extension": "延伸"}
# label 退化成 relation 中文直译 → 不输出（线上 124/233 条边如此，等于把关系写两遍）
_REDUNDANT_LABELS = {"前置知识", "前置依赖", "相关概念", "相关主题", "相关应用",
                     "易混淆", "扩展延伸", "前置", "相关", "延伸"}


def _neighborhood_ids(edges: list, seeds: list[str], radius: int) -> set[str]:
    """从 seeds 出发沿任意关系的边**双向**扩跳 radius 跳，返回节点 id 集合（含 seeds）。"""
    near = {s for s in seeds if s}
    frontier = set(near)
    for _ in range(max(0, radius)):
        nxt: set[str] = set()
        for e in edges:
            f, t = e.get("from_node"), e.get("to_node")
            if f in frontier and t:
                nxt.add(t)
            if t in frontier and f:
                nxt.add(f)
        nxt -= near
        if not nxt:
            break
        near |= nxt
        frontier = nxt
    return near


def _render_skeleton(kg, nodes: list,
                     prereq_of: dict[str, list[str]] | None = None,
                     compact: bool = False,
                     hide_mastery: bool = False) -> str:
    """可行域骨架：学科 → 板块 → `[id] 名称 (掌握度)` ← 前置名称。

    前置关系走**邻接式**（挂在节点行尾、只写名称），不再单列 `from → to (label)` 表：
    同一份信息省掉每行两个 id 与重复 label —— 实测同一张真图谱 17492 字 → 千字级，
    这才腾得出空间给焦点邻域（选片的唯一收益）。

    compact=True 只去掉前置标注（`← 名称`），**不删节点、不删掌握度** ——
    掌握度是参照系 L2「现在在哪」的唯一真值，比前置标注更不能丢。
    """
    prereq_of = {} if compact else (prereq_of or {})
    groups: dict[tuple[str, str], list] = {}
    for n in nodes:
        try:
            subject = (kg.node_subject(n) or "").strip()
        except Exception:                       # noqa: BLE001 —— 鸭子类型假对象兜底
            subject = str(n.get("subject") or "")
        board = str(n.get("board") or "").strip()
        groups.setdefault((subject, board), []).append(n)

    lines: list[str] = []
    for (subject, board), group in groups.items():
        label = subject or "未分类"
        if board:
            label = f"{label} / {board}"
        lines.append(f"【{label}】")
        for n in group:
            pre = prereq_of.get(n["id"]) or []
            if hide_mastery:
                base = f"  [{n['id']}] {n['name']}"
            else:
                base = f"  [{n['id']}] {n['name']} (掌握度:{n.get('mastery', 0)})"
            lines.append(base + (f" ← {'、'.join(pre)}" if pre else ""))
    return "\n".join(lines) if lines else "  (暂无节点)"


def _prereq_map(edges: list, ids: set[str], name_of: dict[str, str]) -> dict[str, list[str]]:
    """to_node → 前置节点**名称**（只收两端都在展示集内的 prerequisite 边）。"""
    out: dict[str, list[str]] = {}
    for e in edges:
        if e.get("relation") != "prerequisite":
            continue
        f, t = e.get("from_node"), e.get("to_node")
        if f in ids and t in ids:
            out.setdefault(t, []).append(name_of.get(f, f))
    return out


def _relation_lines(edges: list, scope: set[str], name_of: dict[str, str]) -> list[str]:
    """`scope` 内节点的**非前置**关系（前置已挂在骨架行尾，不重复）。

    label 只在它没有退化成 relation 的中文直译时才输出 —— 线上 53% 的边
    label 就是 `前置知识/相关概念/扩展延伸` 这类，等于把关系写了两遍。
    """
    lines: list[str] = []
    for e in edges:
        rel = e.get("relation")
        if rel == "prerequisite":
            continue
        f, t = e.get("from_node"), e.get("to_node")
        if f not in scope and t not in scope:
            continue
        label = str(e.get("label") or "").strip()
        desc = label if label and label not in _REDUNDANT_LABELS else _RELATION_CN.get(rel, rel)
        lines.append(f"    {name_of.get(f, f)} —{desc}→ {name_of.get(t, t)}")
    return lines


def _focus_lines(kg, focus_nodes: list, summary_chars: int,
                 hide_mastery: bool = False) -> list[str]:
    """焦点邻域渲染：`[id] 名称 (掌握度:x)` + `summary_chars` 字摘要（0=省摘要）。"""
    lines: list[str] = []
    for n in focus_nodes:
        if hide_mastery:
            lines.append(f"  [{n['id']}] {n['name']}")
        else:
            lines.append(f"  [{n['id']}] {n['name']} (掌握度:{n.get('mastery', 0)})")
        if summary_chars:
            content = kg.get_node_content_preview(n["id"])
            lines.append(f"    摘要: {content[:summary_chars].replace(chr(10), ' ')}")
    return lines


def _render_focus_blocks(kg, nodes: list, edges: list, focus_ids: list[str],
                         cap: int, hide_mastery: bool = False) -> str:
    """两段式渲染（P1-1）：S4-a 全量骨架 + S4-b 焦点邻域（带摘要）。

    降级顺序（P1-2）：砍摘要 → 砍邻域规模 → 骨架段最后缩（缩时显式标注展示范围）。
    骨架段是「教学的唯一边界」（契约 I1-1），能不动就不动。
    """
    total = len(nodes)
    name_of = {n["id"]: n["name"] for n in nodes}
    all_ids = set(name_of)
    prereq = _prereq_map(edges, all_ids, name_of)
    skeleton = _render_skeleton(kg, nodes, prereq, hide_mastery=hide_mastery)

    near = _neighborhood_ids(edges, focus_ids, GRAPH_FOCUS_HOPS)
    focus_set = set(focus_ids)
    # 焦点本体在前，其余邻域按图谱顺序
    ordered_focus = ([n for n in nodes if n["id"] in focus_set]
                     + [n for n in nodes if n["id"] in near and n["id"] not in focus_set])
    ordered_focus = ordered_focus[:GRAPH_FOCUS_MAX_NODES]

    head = (f"## 当前知识图谱\n\n"
            f"### 知识可行域（本次参照系：全部知识点骨架，共 {total} 个）")

    def compose(skel_text: str, focus_nodes: list, summary_chars: int,
                notes: list[str]) -> str:
        parts = [head, skel_text]
        if focus_nodes:
            parts.append("### 本次焦点邻域（与当前问题最相关，含摘要）")
            parts.extend(_focus_lines(kg, focus_nodes, summary_chars, hide_mastery=hide_mastery))
            rel = _relation_lines(edges, {n["id"] for n in focus_nodes}, name_of)
            if rel:
                parts.extend(["### 邻域内的其他关系"] + rel)
        if notes:
            parts.append("> 说明：" + " ".join(notes))
        return "\n\n".join(parts)

    def notes_for(shown: int, total_focus: int, summary_chars: int) -> list[str]:
        notes: list[str] = []
        if shown and not summary_chars:
            notes.append(_DROP_SUMMARY_NOTE)
        if not shown:
            notes.append("本次未给出焦点邻域的细节（体量受限）；需要某个知识点的详细讲解时"
                         "调用 rag_search 检索。")
        elif shown < total_focus:
            notes.append(f"焦点邻域仅展示最相关的 {shown}/{total_focus} 个，"
                         "未列出的部分并非不存在，需要时可用 rag_search 检索。")
        return notes

    # 阶梯：先缩短摘要 → 再省摘要 → 再缩邻域 → 只留焦点本体 → 骨架不给细节
    # ⚠ 边/关系块随阶梯一起收缩：早先它在每一档都是全量（线上 17492 字），
    # ①②③④ 因此档档超限、永远落到骨架截断，焦点邻域从未真正进过提示词。
    near_n = max(1, len(focus_ids))
    ladder: list[tuple[list, int]] = [
        (ordered_focus, 200),
        (ordered_focus, 60),            # 只差一点时缩短摘要，不整段丢弃
        (ordered_focus, 0),
        (ordered_focus[:near_n], 0),
        (ordered_focus[:1], 0),
    ]
    for focus_nodes, summary_chars in ladder:
        text = compose(skeleton, focus_nodes, summary_chars,
                       notes_for(len(focus_nodes), len(ordered_focus), summary_chars))
        if cap <= 0 or len(text) <= cap:
            return text

    # 阶梯 ⑥ 先放弃细节、保住的仍是**全部节点**（I1-1：骨架是教学的唯一边界）
    no_detail = notes_for(0, len(ordered_focus), 0)
    text = compose(skeleton, [], 0, no_detail)
    if cap <= 0 or len(text) <= cap:
        return text

    # 阶梯 ⑦ 骨架只压缩冗余标注（前置名称），节点与掌握度仍一个不丢
    bare = _render_skeleton(kg, nodes, prereq, compact=True, hide_mastery=hide_mastery)
    text = compose(bare, [], 0, no_detail)
    if cap <= 0 or len(text) <= cap:
        return text

    # 阶梯 ⑧ 最后才裁节点（必须显式标注展示范围，否则模型会误判图谱只有这么大）
    scope = ("当前展示范围：知识点 {k}/{total} 个（已按学科分组优先保留），"
             "未列出的部分并非不存在，需要时可用 rag_search 检索；"
             "本次未给出焦点邻域细节。")

    def shrink_trial(k: int) -> str:
        shown = nodes[:k]
        return compose(
            _render_skeleton(kg, shown, prereq, compact=True, hide_mastery=hide_mastery),
            [], 0, [scope.format(k=k, total=total)],
        )

    lo, hi, best = 1, total, 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if cap <= 0 or len(shrink_trial(mid)) <= cap:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    text = shrink_trial(best)
    logger.info(
        f"图谱注入降级（选片）: 骨架 {best}/{total} 节点、{len(text)} 字符（上限 {cap}）")
    return text


class GraphAnalyzer:
    """
    图谱分析器
    
    分析一段师生对话，结合当前知识图谱，判断是否需要新增/修改节点或关系。
    
    使用方式：
        kg = KnowledgeGraph()
        analyzer = GraphAnalyzer(kg)
        result = analyzer.analyze_conversation(user_msg, ai_reply)
        # result = { "suggestions": [...] }
    """

    def __init__(self, knowledge_graph):
        """
        参数:
            knowledge_graph: KnowledgeGraph 实例，提供当前图谱的节点/边信息
        """
        self.kg = knowledge_graph

    def _build_graph_context(self, detailed: bool = False) -> str:
        """实例方法：委托给独立函数 build_graph_context（保留向后兼容）"""
        return build_graph_context(self.kg, detailed=detailed)

    async def analyze_conversation(self, user_message: str, ai_reply: str) -> dict:
        """
        分析一段对话，生成图谱更新建议
        
        参数:
            user_message: 学生在对话中说的内容
            ai_reply: AI 导师的回复内容
            
        返回:
            {
                "suggestions": [
                    {
                        "action": "add_node" | "add_edge" | "update_content" | "none",
                        "node": {...},        # 仅在 add_node 时存在
                        "recommended_edges": [...],  # 仅在 add_node 时存在
                        "edge": {...},        # 仅在 add_edge 时存在
                        "node_id": "...",     # 仅在 update_content 时存在
                        "content_snippet": "...",  # 仅在 update_content 时存在
                        "confidence": 0.85,
                        "reason": "为什么建议这个修改"
                    },
                    ...
                ]
            }
            
        异常处理:
            如果 LLM 返回无法解析的 JSON，返回空列表 suggestions=[]
        """
        # 1. 构造完整系统提示词（通用指令 + 当前图谱上下文）
        graph_context = self._build_graph_context()
        full_system_prompt = ANALYZER_SYSTEM_PROMPT + "\n\n" + graph_context

        # 2. 构造用户消息（描述要分析的对话内容）
        analysis_prompt = f"""请分析以下师生对话：

学生：{user_message}

AI导师：{ai_reply}

请判断对话中是否出现了需要更新知识图谱的新概念或新关系。"""

        # 3. 调用 LLM（不带 tools，纯文本 JSON 模式）
        #    注意：call_llm 期望 messages 是列表，这里构造一个单轮对话
        analysis_messages = [{"role": "user", "content": analysis_prompt}]

        try:
            raw_response = await call_llm(
                full_system_prompt,
                analysis_messages,
                kind="graph_analyze",
                # 只输出 {"suggestions":[...]} 这类短结构化 JSON：思考与正文**共享**
                # max_tokens 预算（见 llm/thinking.py），开思考会把预算先烧在推理上，
                # 正文只剩空串或被硬截断 → JSON 解析必失败。
                thinking=False,
                # 正文本身（含每节点完整 Markdown）就接近 2000，见常量处实测依据
                max_tokens=GRAPH_ANALYZE_MAX_TOKENS,
            )
        except Exception as e:
            # LLM 调用失败时，记录错误并发布事件，返回空建议
            user_msg = log_error(
                ErrorCode.GRAPH_ANALYZE_FAILED,
                detail=str(e),
                exception=e,
                context={"phase": "llm_call"}
            )
            publish_error_event(ErrorCode.GRAPH_ANALYZE_FAILED, user_msg, "graph_analyzer", str(e)[:200])
            return {"suggestions": []}

        # 4. 解析 JSON 响应
        suggestions = self._parse_response(raw_response)
        return {"suggestions": suggestions}

    def _parse_json_response(self, raw: str) -> dict | None:
        """
        从 LLM 原始响应中提取 JSON 对象（三策略）。

        实现统一在 `core.llm.json_extract.extract_json`（全库唯一，供
        graph_generator / quiz.generator 共用）；本方法保留为薄委托，
        供本模块 3 处调用点使用。
        """
        return extract_json(raw, "object")

    def _parse_response(self, raw: str) -> list[dict]:
        """
        从 LLM 原始响应中提取 JSON 并解析为建议列表。

        解析策略（按优先级，委托给 _parse_json_response）：
        1. 直接解析整个响应为 JSON
        2. 尝试提取 ```json ... ``` 代码块
        3. 尝试提取第一个 { ... } JSON 对象
        """
        data = self._parse_json_response(raw)
        if data is None:
            log_info(
                ErrorCode.GRAPH_JSON_PARSE_ERROR,
                detail=f"无法解析LLM返回的JSON，原始响应前200字: {raw[:200]}"
            )
            return []
        return self._validate_and_filter(data)

    # ════════════════════════════════════════════
    #  问题拆解（学习路径推荐模块）
    # ════════════════════════════════════════════

    DECOMPOSE_SYSTEM_PROMPT = """你是一个理工科知识图谱构建专家。你的任务是将用户的提问拆解为"知识点依赖树"。

## 任务要求
1. 提取用户问题中的核心目标知识点（target）。
2. 逆向递归思考：学习 target 必须掌握哪些直接前置知识？
3. 针对每个前置知识，继续思考它的前置知识（深度至少 2 层）。
4. 每个知识点只给出 id（英文下划线命名）和 name（中文名称），不需要 content。

## 输出格式
请仅输出严格的 JSON，不要包含任何其他文字：
{
  "target": {"id": "english_id", "name": "最终目标知识点名称"},
  "nodes": [
    {"id": "node_id_1", "name": "知识点名称1", "tags": ["标签"]},
    {"id": "node_id_2", "name": "知识点名称2", "tags": ["标签"]}
  ],
  "edges": [
    {"from": "前置节点id", "to": "后置节点id", "relation": "prerequisite"}
  ]
}

注意：
- nodes 包含所有涉及的知识点（含 target），每个节点必须有 id 和 name
- edges 描述 prerequisite 关系：from 是前置知识，to 是后置知识（from 必须先学才能学 to）
- 如果目标知识点无需前置，则 nodes 只含 target，edges 为空数组
- 所有 id 必须使用英文下划线命名，如 "binary_tree_traversal"
- tags 用于分类，如 ["数据结构", "算法", "数学基础"]"""

    async def decompose_question(self, user_question: str) -> dict:
        """
        将用户问题拆解为知识点依赖树（骨架图谱，不含内容）。

        参数:
            user_question: 用户原始问题

        返回:
            {
                "target": {"id": "...", "name": "..."},
                "nodes": [{id, name, tags}, ...],
                "edges": [{from, to, relation}, ...]
            }
            失败时返回 {"target": None, "nodes": [], "edges": []}
        """
        decompose_prompt = f"请将以下用户问题拆解为知识点依赖树：\n\n{user_question}"

        try:
            raw_response = await call_llm(
                self.DECOMPOSE_SYSTEM_PROMPT,
                [{"role": "user", "content": decompose_prompt}],
                kind="graph_decompose",
                # 只输出 {target,nodes,edges} 的骨架 JSON（节点只有 id/name/tags）：
                # 思考与正文共享 max_tokens 预算，开思考就会挤掉正文 → 空正文/硬截断。
                thinking=False,
            )
        except Exception as e:
            logger.warning(f"问题拆解 LLM 调用失败: {e}")
            return {"target": None, "nodes": [], "edges": []}

        # 解析 JSON（复用 _parse_json_response 三策略解析）
        data = self._parse_json_response(raw_response)
        if data is None:
            return {"target": None, "nodes": [], "edges": []}

        # 验证并规范化
        target = data.get("target")
        if not isinstance(target, dict) or "id" not in target or "name" not in target:
            return {"target": None, "nodes": [], "edges": []}

        nodes = data.get("nodes", [])
        if not isinstance(nodes, list):
            nodes = []
        # 确保 target 在 nodes 中
        target_ids = {n.get("id") for n in nodes if isinstance(n, dict)}
        if target["id"] not in target_ids:
            nodes.append(target)

        edges = data.get("edges", [])
        if not isinstance(edges, list):
            edges = []

        # 过滤无效边
        valid_edges = []
        node_ids = {n.get("id") for n in nodes if isinstance(n, dict)}
        for e in edges:
            if not isinstance(e, dict):
                continue
            frm = e.get("from")
            to = e.get("to")
            if frm in node_ids and to in node_ids and frm != to:
                valid_edges.append({
                    "from": frm,
                    "to": to,
                    "relation": "prerequisite",
                })

        return {
            "target": target,
            "nodes": [n for n in nodes if isinstance(n, dict) and "id" in n and "name" in n],
            "edges": valid_edges,
        }

    def _validate_and_filter(self, data: dict) -> list[dict]:
        """
        验证并过滤 LLM 返回的建议数据
        
        参数:
            data: 解析后的 JSON 字典，期望格式为 {"suggestions": [...]}
            
        返回:
            过滤后的有效建议列表（移除 action="none"、低置信度、和无效条目）
        """
        if not isinstance(data, dict):
            return []

        raw_suggestions = data.get("suggestions", [])
        if not isinstance(raw_suggestions, list):
            return []

        valid = []
        for s in raw_suggestions:
            if not isinstance(s, dict):
                continue

            action = s.get("action", "none")

            # 跳过 "none" 动作
            if action == "none":
                continue

            # 校验 confidence 范围
            confidence = s.get("confidence", 0.5)
            if not isinstance(confidence, (int, float)) or confidence < 0.0 or confidence > 1.0:
                confidence = 0.5

            s["confidence"] = confidence

            # ── 按 action 类型校验必要字段 ──
            if action == "add_node":
                node = s.get("node")
                if not isinstance(node, dict) or "id" not in node or "name" not in node:
                    continue  # 缺少必要字段，跳过
                # 确保 file 字段存在
                if "file" not in node:
                    node["file"] = f"nodes/{node['id']}.md"
                # 确保 recommended_edges 存在
                if "recommended_edges" not in s:
                    s["recommended_edges"] = []

                # ★ 过滤低置信度的 recommended_edges
                filtered_edges = []
                for e in s["recommended_edges"]:
                    edge_conf = e.get("confidence", confidence)
                    if edge_conf >= 0.5:  # 边至少 0.5 才保留
                        e["confidence"] = edge_conf
                        filtered_edges.append(e)
                    else:
                        logger.info(
                            f"丢弃低置信度推荐边: {e.get('from')} → {e.get('to')} "
                            f"(confidence={edge_conf}, 阈值=0.5)"
                        )
                s["recommended_edges"] = filtered_edges

            elif action == "add_edge":
                edge = s.get("edge")
                if not isinstance(edge, dict):
                    continue
                if "from" not in edge or "to" not in edge or "relation" not in edge:
                    continue

                # ★ 过滤低置信度边：add_edge 的 confidence 必须 >= 0.7
                if confidence < 0.7:
                    logger.info(
                        f"丢弃低置信度边建议: {edge.get('from')} → {edge.get('to')} "
                        f"(confidence={confidence}, 阈值=0.7)"
                    )
                    continue

                # ★ 过滤自己连自己
                if edge["from"] == edge["to"]:
                    logger.info(f"丢弃自环边: {edge['from']} → {edge['to']}")
                    continue

                # ★ 验证 relation 类型
                valid_relations = {"prerequisite", "related", "confusion", "extension"}
                if edge.get("relation") not in valid_relations:
                    logger.info(f"丢弃无效关系类型: {edge.get('relation')}")
                    continue

            elif action == "update_content":
                if "node_id" not in s:
                    continue

            else:
                # 未知 action，跳过
                continue

            valid.append(s)

        return valid
