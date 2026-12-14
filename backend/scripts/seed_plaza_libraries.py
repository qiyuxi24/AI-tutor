"""
广场示范知识库离线幂等预置脚本（plaza-fork）。

用法：
  # 预览计划（默认 dry-run，不写任何文件/数据库）
  backend/venv/Scripts/python.exe backend/scripts/seed_plaza_libraries.py

  # 实际落库 3 个学科示范库（默认离线 BM25-only，零外部 API Key 依赖）
  backend/venv/Scripts/python.exe backend/scripts/seed_plaza_libraries.py --apply

  # 可选：为示范库额外写入真实向量嵌入（需配置 DASHSCOPE_API_KEY）
  backend/venv/Scripts/python.exe backend/scripts/seed_plaza_libraries.py --apply --with-embeddings

安全不变量：
- 系统种子账号 `plaza_official` 设置 `password_hash='!LOCKED!'` 与 `status='disabled'`，绝不可被登录；
- 重复执行 `--apply` 幂等跳过已存在同名示范库。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Optional

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core import storage  # noqa: E402
from app.core.kb.kb_manager import KbManager, chunk_text  # noqa: E402
from app.core.knowledge_graph import KnowledgeGraph  # noqa: E402
from app.core.library_store import LibraryStore  # noqa: E402
from app.core.quiz.quiz_store import QuizManager  # noqa: E402
from app.core.rag.chunker import chunk_markdown  # noqa: E402
from app.core.rag.manager import RagManager  # noqa: E402

SEED_USERNAME = "plaza_official"
SEED_PASSWORD_HASH = "!LOCKED!"

SEED_LIBRARIES: list[dict] = [
    {
        "name": "高等数学·极限与微积分精讲",
        "subject": "高等数学",
        "description": "覆盖函数极限、洛必达法则、导数与定积分核心知识图谱、讲义与自测题，开箱即学。",
        "folder": "微积分讲义",
        "docs": [
            {
                "filename": "01_极限与洛必达法则.md",
                "content": (
                    "# 极限与洛必达法则\n\n"
                    "## 函数极限的定义\n"
                    "设函数 f(x) 在点 x0 的某一去心邻域内有定义。若对任意 ε > 0，存在 δ > 0，"
                    "当 0 < |x - x0| < δ 时恒有 |f(x) - A| < ε，则称 A 为 f(x) 当 x 趋于 x0 时的极限。\n\n"
                    "## 两个重要极限\n"
                    "第一重要极限：lim(x->0) sin(x)/x = 1。\n"
                    "第二重要极限：lim(x->∞) (1 + 1/x)^x = e。\n\n"
                    "## 洛必达法则\n"
                    "对 0/0 型或 ∞/∞ 型未定式，若分子分母在去心邻域内可导、分母导数不为零且导数之比极限存在，"
                    "则原极限等于导数之比的极限。\n"
                ),
            },
            {
                "filename": "02_导数与牛顿莱布尼茨公式.md",
                "content": (
                    "# 导数与定积分\n\n"
                    "## 导数的几何意义\n"
                    "函数在某点的导数即该点切线的斜率，可导必连续，但连续未必可导（如 |x| 在 0 点）。\n\n"
                    "## 牛顿-莱布尼茨公式\n"
                    "若 F(x) 是连续函数 f(x) 在 [a, b] 上的一个原函数，则定积分 ∫_a^b f(x)dx = F(b) - F(a)。\n"
                ),
            },
        ],
        "nodes": [
            {
                "id": "seed_math_limit",
                "name": "函数极限",
                "board": "极限理论",
                "summary": "刻画函数在某点或无穷远处变化趋势的 ε-δ 严格定义与运算法则。",
                "sections": [
                    ("ε-δ 严格定义", "definition", "当 0 < |x - x0| < δ 时 |f(x) - A| < ε，局部有界性与唯一性。"),
                    ("两个重要极限", "formula", "lim(x->0) sin(x)/x = 1 与 lim(x->∞) (1+1/x)^x = e 的变形技巧。"),
                ],
                "aliases": ["极限", "epsilon-delta"],
                "doc_index": 0,
            },
            {
                "id": "seed_math_derivative",
                "name": "导数与微分",
                "board": "一元微分学",
                "summary": "差商的极限，描述瞬时变化率与切线斜率，是微分中值定理与洛必达的基础。",
                "sections": [
                    ("导数定义与可导性", "definition", "f'(x0) = lim(Δx->0) [f(x0+Δx)-f(x0)]/Δx；可导必连续。"),
                ],
                "aliases": ["导数", "微分"],
                "doc_index": 1,
            },
            {
                "id": "seed_math_lhopital",
                "name": "洛必达法则",
                "board": "一元微分学",
                "summary": "利用导数之比求解 0/0 与 ∞/∞ 未定式极限的强力工具。",
                "sections": [
                    ("适用条件与常见陷阱", "method", "仅限 0/0 或 ∞/∞ 型；若导数比极限不存在不能反推原极限不存在。"),
                ],
                "aliases": ["L'Hopital", "洛必达"],
                "doc_index": 0,
            },
            {
                "id": "seed_math_integral",
                "name": "牛顿-莱布尼茨公式",
                "board": "一元积分学",
                "summary": "将定积分计算转化为原函数端点差值，建立微分与积分的核心桥梁。",
                "sections": [
                    ("公式与应用条件", "formula", "要求被积函数在闭区间 [a, b] 上连续，∫_a^b f(x)dx = F(b) - F(a)。"),
                ],
                "aliases": ["微积分基本定理"],
                "doc_index": 1,
            },
        ],
        "edges": [
            ("seed_math_limit", "seed_math_derivative", "prerequisite", "前置"),
            ("seed_math_derivative", "seed_math_lhopital", "prerequisite", "前置"),
            ("seed_math_derivative", "seed_math_integral", "prerequisite", "前置"),
        ],
        "quizzes": [
            {
                "type": "single",
                "question": "使用洛必达法则求极限时，下列哪项是必须满足的前提？",
                "options": [
                    {"value": "A", "label": "待求极限属于 0/0 或 ∞/∞ 型未定式"},
                    {"value": "B", "label": "函数在整个实数轴上处处连续"},
                    {"value": "C", "label": "分子分母均为多项式函数"},
                    {"value": "D", "label": "分母在极限点处的函数值非零"},
                ],
                "answer": ["A"],
                "analysis": "洛必达法则仅适用于 0/0 或 ∞/∞ 未定式，且要求去心邻域内可导、分母导数非零。",
                "node_id_key": "seed_math_lhopital",
                "difficulty": "easy",
            },
            {
                "type": "judge",
                "question": "若函数 f(x) 在点 x0 处连续，则 f(x) 在点 x0 处一定可导。",
                "options": [
                    {"label": "正确", "value": "正确"},
                    {"label": "错误", "value": "错误"},
                ],
                "answer": ["错误"],
                "analysis": "可导必连续，但连续未必可导，典型反例为 f(x)=|x| 在 x=0 处。",
                "node_id_key": "seed_math_derivative",
                "difficulty": "easy",
            },
            {
                "type": "single",
                "question": "重要极限 lim(x->0) sin(x)/x 的值等于？",
                "options": [
                    {"value": "A", "label": "0"},
                    {"value": "B", "label": "1"},
                    {"value": "C", "label": "e"},
                    {"value": "D", "label": "不存在"},
                ],
                "answer": ["B"],
                "analysis": "由夹逼准则可证第一重要极限为 1。",
                "node_id_key": "seed_math_limit",
                "difficulty": "easy",
            },
        ],
    },
    {
        "name": "数据结构与算法·核心脉络",
        "subject": "数据结构",
        "description": "精选线性表、二叉树、图论最短路与动态规划核心概念、讲义笔记与高频自测题。",
        "folder": "数据结构讲义",
        "docs": [
            {
                "filename": "01_线性结构与树.md",
                "content": (
                    "# 线性结构与二叉树\n\n"
                    "## 栈与队列\n"
                    "栈遵循后进先出（LIFO），常用于函数调用栈、括号匹配与表达式求值；"
                    "队列遵循先进先出（FIFO），常用于广度优先搜索（BFS）与任务调度。\n\n"
                    "## 二叉树遍历\n"
                    "前序（根左右）、中序（左根右）、后序（左右根）均可通过递归或显式栈实现，"
                    "二叉搜索树的中序遍历结果为严格递增序列。\n"
                ),
            },
            {
                "filename": "02_图与动态规划.md",
                "content": (
                    "# 最短路径与动态规划\n\n"
                    "## Dijkstra 算法\n"
                    "用于非负权图的单源最短路，结合最小堆时间复杂度为 O((V+E) log V)。"
                    "若存在负权边则可能失效，需改用 Bellman-Ford 或 SPFA。\n\n"
                    "## 动态规划要素\n"
                    "动态规划要求问题同时具备最优子结构与重叠子问题，通过状态定义与状态转移方程消除重复计算。\n"
                ),
            },
        ],
        "nodes": [
            {
                "id": "seed_ds_stack_queue",
                "name": "栈与队列",
                "board": "线性结构",
                "summary": "受限线性表：栈（LIFO）支撑递归与 DFS，队列（FIFO）支撑层序遍历与 BFS。",
                "sections": [
                    ("核心性质与典型场景", "definition", "栈支持 O(1) push/pop；循环队列避免假溢出。"),
                ],
                "aliases": ["LIFO", "FIFO"],
                "doc_index": 0,
            },
            {
                "id": "seed_ds_btree",
                "name": "二叉树与遍历",
                "board": "树形结构",
                "summary": "每个节点至多两个子节点的分层结构，前中后序与层序遍历是树形算法基础。",
                "sections": [
                    ("四种遍历与 BST 性质", "method", "DFS 用递归/栈，层序用队列；BST 中序遍历有序。"),
                ],
                "aliases": ["Binary Tree", "二叉树"],
                "doc_index": 0,
            },
            {
                "id": "seed_ds_dijkstra",
                "name": "Dijkstra 最短路径",
                "board": "图论算法",
                "summary": "基于贪心与优先队列的非负权图单源最短路算法。",
                "sections": [
                    ("松弛与堆优化", "method", "每次弹出当前距离最小节点并松弛邻边，要求边权非负。"),
                ],
                "aliases": ["迪杰斯特拉"],
                "doc_index": 1,
            },
            {
                "id": "seed_ds_dp",
                "name": "动态规划",
                "board": "算法范式",
                "summary": "通过缓存重叠子问题状态并递推求解具有最优子结构的优化问题。",
                "sections": [
                    ("状态设计与转移方程", "method", "明确状态含义、边界条件、转移顺序与空间压缩技巧。"),
                ],
                "aliases": ["DP", "Dynamic Programming"],
                "doc_index": 1,
            },
        ],
        "edges": [
            ("seed_ds_stack_queue", "seed_ds_btree", "prerequisite", "前置"),
            ("seed_ds_btree", "seed_ds_dijkstra", "related", "优先队列依赖堆"),
            ("seed_ds_stack_queue", "seed_ds_dp", "related", "递归转递推"),
        ],
        "quizzes": [
            {
                "type": "single",
                "question": "使用最小堆优化的 Dijkstra 算法适用于哪种图？",
                "options": [
                    {"value": "A", "label": "所有边权均非负的图"},
                    {"value": "B", "label": "含负权边但无负环的图"},
                    {"value": "C", "label": "仅限无向无权图"},
                    {"value": "D", "label": "仅限有向无环图（DAG）"},
                ],
                "answer": ["A"],
                "analysis": "Dijkstra 的贪心选择前提是边权非负，否则已确定最短路的节点可能被后续负权路径刷新。",
                "node_id_key": "seed_ds_dijkstra",
                "difficulty": "medium",
            },
            {
                "type": "single",
                "question": "对一棵合法的二叉搜索树（BST）进行哪种遍历可以得到有序序列？",
                "options": [
                    {"value": "A", "label": "前序遍历"},
                    {"value": "B", "label": "中序遍历"},
                    {"value": "C", "label": "后序遍历"},
                    {"value": "D", "label": "层序遍历"},
                ],
                "answer": ["B"],
                "analysis": "BST 满足左子树 < 根 < 右子树，中序遍历（左根右）必然输出递增序列。",
                "node_id_key": "seed_ds_btree",
                "difficulty": "easy",
            },
        ],
    },
    {
        "name": "操作系统原理·核心概念库",
        "subject": "操作系统",
        "description": "围绕进程线程、死锁四条件、虚拟内存分页与页面置换构建的知识图谱与自测题库。",
        "folder": "操作系统笔记",
        "docs": [
            {
                "filename": "01_进程并发与死锁.md",
                "content": (
                    "# 进程、线程与死锁\n\n"
                    "## 进程与线程的区别\n"
                    "进程是资源分配的基本单位，拥有独立地址空间；线程是 CPU 调度的基本单位，"
                    "同进程内线程共享代码段、堆与打开文件表，各自保留独立栈与寄存器上下文。\n\n"
                    "## 死锁的四个必要条件\n"
                    "互斥条件、占有且等待、不可剥夺、循环等待。破坏任意一个条件即可预防死锁。\n"
                ),
            },
            {
                "filename": "02_虚拟内存与页面置换.md",
                "content": (
                    "# 虚拟内存管理\n\n"
                    "## 分页与 TLB\n"
                    "逻辑地址拆分为页号与页内偏移，通过页表映射到物理页框；"
                    "快表（TLB）利用局部性原理缓存近期页表项，大幅降低地址翻译访存次数。\n\n"
                    "## 页面置换算法\n"
                    "LRU 淘汰最久未使用的页面，符合时间局部性且无 Belady 异常；FIFO 则可能出现 Belady 异常。\n"
                ),
            },
        ],
        "nodes": [
            {
                "id": "seed_os_proc_thread",
                "name": "进程与线程",
                "board": "并发管理",
                "summary": "进程负责资源隔离，线程负责轻量级并发调度与执行上下文切换。",
                "sections": [
                    ("资源共享与上下文切换开销", "definition", "线程切换无需切换页表/地址空间，开销远低于进程。"),
                ],
                "aliases": ["Process", "Thread"],
                "doc_index": 0,
            },
            {
                "id": "seed_os_deadlock",
                "name": "死锁与银行家算法",
                "board": "并发管理",
                "summary": "多任务因循环等待资源而永久阻塞的现象及其预防、避免与检测策略。",
                "sections": [
                    ("四个必要条件与应对策略", "method", "互斥、占有等待、非剥夺、循环等待；银行家算法做安全序列检查。"),
                ],
                "aliases": ["Deadlock", "死锁"],
                "doc_index": 0,
            },
            {
                "id": "seed_os_paging",
                "name": "虚拟内存与分页机制",
                "board": "内存管理",
                "summary": "通过页表与快表 TLB 实现逻辑地址到物理页框的按需映射与保护。",
                "sections": [
                    ("地址翻译与缺页中断", "definition", "先查 TLB 再查多级页表；不在内存触发缺页异常并调页。"),
                ],
                "aliases": ["Paging", "TLB"],
                "doc_index": 1,
            },
            {
                "id": "seed_os_page_replace",
                "name": "页面置换算法",
                "board": "内存管理",
                "summary": "物理页框耗尽时选择牺牲页的策略，涵盖 OPT、LRU、Clock 与 FIFO。",
                "sections": [
                    ("LRU 与 Belady 异常", "method", "LRU 属于栈算法无 Belady 异常；Clock 算法以近似开销逼近 LRU。"),
                ],
                "aliases": ["LRU", "Belady"],
                "doc_index": 1,
            },
        ],
        "edges": [
            ("seed_os_proc_thread", "seed_os_deadlock", "prerequisite", "前置"),
            ("seed_os_paging", "seed_os_page_replace", "prerequisite", "前置"),
        ],
        "quizzes": [
            {
                "type": "single",
                "question": "以下哪一项不属于产生死锁的四个必要条件？",
                "options": [
                    {"value": "A", "label": "互斥条件"},
                    {"value": "B", "label": "不可剥夺条件"},
                    {"value": "C", "label": "循环等待条件"},
                    {"value": "D", "label": "时间片轮转条件"},
                ],
                "answer": ["D"],
                "analysis": "死锁四条件为互斥、占有且等待、不可剥夺、循环等待；时间片轮转属于 CPU 调度策略。",
                "node_id_key": "seed_os_deadlock",
                "difficulty": "easy",
            },
            {
                "type": "judge",
                "question": "LRU 页面置换算法在增加分配的物理页框数后，缺页率可能反而上升（即存在 Belady 异常）。",
                "options": [
                    {"label": "正确", "value": "正确"},
                    {"label": "错误", "value": "错误"},
                ],
                "answer": ["错误"],
                "analysis": "LRU 是栈式算法，满足包含性质，绝不会发生 Belady 异常；FIFO 才可能出现 Belady 异常。",
                "node_id_key": "seed_os_page_replace",
                "difficulty": "medium",
            },
        ],
    },
]


def _ensure_seed_user(kg_dir: Path) -> int:
    """幂等创建不可登录的 `plaza_official` 系统种子账号，返回其 user_id。"""
    kg_init = KnowledgeGraph(user_id=0, data_dir=kg_dir)
    try:
        with kg_init._conn:
            row = kg_init._conn.execute(
                "SELECT id FROM users WHERE username = ?", (SEED_USERNAME,)
            ).fetchone()
            if row is not None:
                uid = int(row["id"])
                kg_init._conn.execute(
                    "UPDATE users SET password_hash = ?, status = 'disabled' WHERE id = ?",
                    (SEED_PASSWORD_HASH, uid),
                )
                return uid
            cur = kg_init._conn.execute(
                "INSERT INTO users (username, password_hash, status, role)"
                " VALUES (?, ?, 'disabled', 'system')",
                (SEED_USERNAME, SEED_PASSWORD_HASH),
            )
            return int(cur.lastrowid)
    finally:
        kg_init.close()


def _index_seed_kb_doc(
    kb_mgr: KbManager, uid: int, doc_id: int, content: str, *, with_embeddings: bool
) -> None:
    chunks = chunk_text(content)
    if not chunks:
        return
    embeddings: list[list[float]] = []
    if with_embeddings:
        try:
            embeddings = asyncio.run(kb_mgr._embed([c["content"] for c in chunks]))
            if len(embeddings) != len(chunks):
                embeddings = []
        except Exception:
            embeddings = []

    vec_store = kb_mgr._get_vec_store(uid)
    sparse = kb_mgr._get_sparse(uid)
    sparse_docs = []
    for i, ch in enumerate(chunks):
        emb = embeddings[i] if embeddings else None
        cid = vec_store.upsert_chunk(
            user_id=uid,
            node_id=doc_id,
            doc_id=doc_id,
            chunk_index=ch["chunk_index"],
            content=ch["content"],
            heading=ch["heading"],
            embedding=emb,
        )
        sparse_docs.append({
            "chunk_id": cid,
            "node_id": doc_id,
            "doc_id": doc_id,
            "chunk_index": ch["chunk_index"],
            "heading": ch["heading"],
            "content": ch["content"],
        })
    if sparse_docs:
        sparse.upsert_bulk(sparse_docs, raise_on_error=True)


def _index_seed_kg_node(
    rag_mgr: RagManager,
    uid: int,
    node_id: str,
    node_name: str,
    text: str,
    *,
    with_embeddings: bool,
) -> None:
    chunks = chunk_markdown(node_id, node_name, text)
    if not chunks:
        return
    sparse = rag_mgr._get_sparse(uid)
    sparse.upsert_bulk(
        [
            {
                "chunk_id": f"{node_id}#{ch['chunk_index']}",
                "node_id": node_id,
                "doc_id": 0,
                "chunk_index": ch["chunk_index"],
                "heading": ch["heading"],
                "content": ch["content"],
                "node_name": node_name,
            }
            for ch in chunks
        ],
        raise_on_error=True,
    )
    if with_embeddings:
        try:
            embs = asyncio.run(rag_mgr._embed([c["content"] for c in chunks]))
            if len(embs) == len(chunks):
                vec = rag_mgr._get_store(uid)
                for ch, emb in zip(chunks, embs):
                    vec.upsert_chunk(
                        uid, node_id, node_name, ch["heading"], ch["content"], ch["chunk_index"], emb
                    )
        except Exception:
            pass


def seed_plaza(
    *,
    data_root: Optional[Path] = None,
    apply: bool = False,
    with_embeddings: bool = False,
) -> dict:
    """预置 3 个广场公开示范库；`apply=False` 为纯预览 dry-run，不写磁盘。"""
    if data_root is not None:
        root = Path(data_root)
        kg_dir = root / "knowledge"
        kb_dir = root / "kb"
        quiz_dir = root / "quiz"
        rag_dir = root / "rag"
    else:
        root = storage.DATA_ROOT
        kg_dir = storage.knowledge_dir()
        kb_dir = storage.kb_dir()
        quiz_dir = storage.quiz_dir()
        rag_dir = storage.rag_dir()
    planned = [
        {
            "name": spec["name"],
            "subject": spec["subject"],
            "docs": len(spec["docs"]),
            "nodes": len(spec["nodes"]),
            "quizzes": len(spec["quizzes"]),
        }
        for spec in SEED_LIBRARIES
    ]
    if not apply:
        return {
            "applied": False,
            "data_root": str(root),
            "planned": planned,
            "created": [],
            "skipped": [],
        }

    seed_uid = _ensure_seed_user(kg_dir)
    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    rag_mgr = RagManager(
        data_dir=rag_dir,
        kg_factory=lambda uid: KnowledgeGraph(user_id=uid, data_dir=kg_dir),
    )
    lib_store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=quiz_mgr)

    created: list[dict] = []
    skipped: list[str] = []
    try:
        existing_by_name = {
            item["name"]: item["id"]
            for item in lib_store.list_libraries(seed_uid, scope="owned", page_size=100)["items"]
        }

        for spec in SEED_LIBRARIES:
            lib_name = spec["name"]
            if lib_name in existing_by_name:
                skipped.append(lib_name)
                continue

            lib = lib_store.create_library(
                user_id=seed_uid,
                name=lib_name,
                subject=spec["subject"],
                description=spec["description"],
                visibility="private",
                is_default=False,
            )
            lid = lib["id"]

            # 1. 文档 + 原件 + BM25（可选向量）索引
            kb_store = kb_mgr._get_store(seed_uid)
            folder_id = kb_store.create_folder(seed_uid, spec["folder"], None, library_id=lid)
            doc_ids: list[int] = []
            for doc in spec["docs"]:
                raw_bytes = doc["content"].encode("utf-8")
                did = kb_store.add_file(
                    seed_uid,
                    doc["filename"],
                    folder_id,
                    ".md",
                    doc["content"],
                    len(raw_bytes),
                    library_id=lid,
                )
                kb_mgr._save_raw(seed_uid, did, ".md", raw_bytes)
                _index_seed_kb_doc(
                    kb_mgr, seed_uid, did, doc["content"], with_embeddings=with_embeddings
                )
                doc_ids.append(did)

            # 2. 图谱节点 + 小节 + 别名 + 边 + doc_node_marks + RAG BM25 索引
            kg = KnowledgeGraph(user_id=seed_uid, data_dir=kg_dir, library_id=lid)
            node_id_by_key: dict[str, str] = {}
            first_sec_by_key: dict[str, str] = {}
            try:
                for nspec in spec["nodes"]:
                    doc_idx = nspec.get("doc_index", 0)
                    ref_doc_id = doc_ids[doc_idx] if doc_idx < len(doc_ids) else None
                    doc_name = spec["docs"][doc_idx]["filename"] if doc_idx < len(spec["docs"]) else ""
                    nid = kg.create_node_with_content(
                        {
                            "id": nspec["id"],
                            "name": nspec["name"],
                            "subject": spec["subject"],
                            "board": nspec.get("board", ""),
                            "summary": nspec.get("summary", ""),
                            "mastery": 0,
                            "source_ref": f"{ref_doc_id}|{nspec['name']}" if ref_doc_id else "",
                        },
                        f"# {nspec['name']}\n\n{nspec.get('summary', '')}",
                        origin="book",
                    )
                    node_id_by_key[nspec["id"]] = nid
                    if ref_doc_id is not None:
                        kg.add_sources(
                            nid,
                            [{"doc_id": ref_doc_id, "doc_name": doc_name, "section": nspec["name"]}],
                        )
                        kg.mark_doc_nodes(ref_doc_id, [nid], evidence={"kind": "new"})
                        kg.set_mark_status(ref_doc_id, nid, "filled")
                    for sec_title, sec_kind, sec_content in nspec.get("sections", []):
                        sid = kg.create_section(
                            nid,
                            sec_title,
                            kind=sec_kind,
                            content=sec_content,
                            sources=(
                                [{"doc_id": ref_doc_id, "doc_name": doc_name, "section": sec_title}]
                                if ref_doc_id is not None
                                else None
                            ),
                        )
                        first_sec_by_key.setdefault(nspec["id"], sid)
                    for alias in nspec.get("aliases", []):
                        kg.register_alias(alias, nid)

                    full_text = kg.node_content_text(nid)
                    _index_seed_kg_node(
                        rag_mgr,
                        seed_uid,
                        nid,
                        nspec["name"],
                        full_text,
                        with_embeddings=with_embeddings,
                    )

                for src_k, dst_k, rel, label in spec.get("edges", []):
                    if src_k in node_id_by_key and dst_k in node_id_by_key:
                        kg.add_edge(
                            {
                                "from": node_id_by_key[src_k],
                                "to": node_id_by_key[dst_k],
                                "relation": rel,
                                "label": label,
                            },
                            caller="human",
                        )

                # 3. 题库题目 + manifest["quizzes"] 关联
                q_store = quiz_mgr._get_store(seed_uid)
                node_doc_index = {
                    nspec["id"]: int(nspec.get("doc_index", 0))
                    for nspec in spec["nodes"]
                }
                for qspec in spec.get("quizzes", []):
                    kp_key = qspec["node_id_key"]
                    kp_nid = node_id_by_key[kp_key]
                    sid = first_sec_by_key.get(kp_key, "")
                    ck = f"{kp_nid}/{sid}" if sid else kp_nid
                    d_idx = node_doc_index.get(kp_key, 0)
                    q_doc_id = doc_ids[d_idx] if d_idx < len(doc_ids) else (doc_ids[0] if doc_ids else None)
                    q_doc_name = (
                        spec["docs"][d_idx]["filename"]
                        if d_idx < len(spec["docs"])
                        else (spec["docs"][0]["filename"] if spec["docs"] else "")
                    )
                    qid = q_store.save_questions(
                        [{
                            "id": f"seed_q_{kp_key}",
                            "type": qspec["type"],
                            "question": qspec["question"],
                            "options": qspec["options"],
                            "answer": qspec["answer"],
                            "analysis": qspec["analysis"],
                            "knowledge_point": kp_nid,
                            "cover_key": ck,
                            "plan_json": json.dumps(
                                {"cover_key": ck, "type": qspec["type"]}, ensure_ascii=False
                            ),
                        }],
                        subject=spec["subject"],
                        node_id=q_doc_id,
                        difficulty=qspec.get("difficulty", "medium"),
                        source="seed",
                        source_docs=(
                            [{"doc_id": q_doc_id, "doc_name": q_doc_name}]
                            if q_doc_id is not None
                            else []
                        ),
                        section_id=sid,
                        library_id=lid,
                    )[0]
                    kg.add_quiz_ref(kp_nid, str(qid), section_id=sid)
            finally:
                kg.close()

            # 4. 发布到公开广场
            pub = lib_store.publish_library(lid, seed_uid)
            created.append({"id": lid, "name": lib_name, "subject": spec["subject"], "library": pub})

        return {
            "applied": True,
            "data_root": str(root),
            "seed_user_id": seed_uid,
            "planned": planned,
            "created": created,
            "skipped": skipped,
        }
    finally:
        for s in list(kb_mgr._stores.values()):
            s.close()
        for s in list(kb_mgr._vec_stores.values()):
            s.close()
        for s in list(kb_mgr._sparse.values()):
            s.close()
        for s in list(quiz_mgr._stores.values()):
            s.close()
        for s in list(rag_mgr._stores.values()):
            s.close()
        for s in list(rag_mgr._sparse.values()):
            s.close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="预置 3 个广场公开示范知识库（默认 dry-run）")
    parser.add_argument("--apply", action="store_true", help="实际写入数据库（默认仅预览）")
    parser.add_argument(
        "--with-embeddings",
        action="store_true",
        help="尝试额外写入向量嵌入（需要已配置嵌入 API Key，默认离线 BM25-only）",
    )
    parser.add_argument("--data-root", type=str, default=None, help="覆盖数据根目录（默认项目 data/）")
    args = parser.parse_args(argv)

    result = seed_plaza(
        data_root=Path(args.data_root) if args.data_root else None,
        apply=args.apply,
        with_embeddings=args.with_embeddings,
    )
    print(json.dumps(
        {k: v for k, v in result.items() if k != "created"}
        | {"created": [c["name"] for c in result["created"]]},
        ensure_ascii=False,
        indent=2,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
