"""cross-lib-rag TDD 测试：单库隔离、空库防放大、unscoped 阈值、跨库联合召回、他人库 7 条隐私/写防护与后台透传。"""
import importlib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_mod
from app.core import library_access as access_mod
from app.core import library_migration as mig_mod
from app.core import library_store as store_mod
from app.core.auth import create_access_token
from app.core.graph_analyzer import build_graph_context
from app.core.hybrid_search.whoosh_index import SparseIndex
from app.core.kb.doc_vector_store import DocVectorStore
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_store import LibraryStore
from app.core.profile import UserProfile
from app.core.quiz.quiz_store import QuizManager
from app.core.rag.manager import RagManager
from app.core.rag.vector_store import VectorStore
from app.core.rag_pipeline.sources import KbRagSource
from app.core.rag_pipeline.types import RagContext
from app.main import app


@pytest.fixture
def rag_env(tmp_path, monkeypatch):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    rag_dir = tmp_path / "rag"
    profile_dir = tmp_path / "profiles"

    kg_init = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg_init._conn:
        for uid, uname in ((1, "alice"), (2, "bob")):
            kg_init._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (?, ?, 'h')",
                (uid, uname),
            )
    kg_init.close()

    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    rag_mgr = RagManager(
        data_dir=rag_dir,
        kg_factory=lambda uid: KnowledgeGraph(user_id=uid, data_dir=kg_dir),
    )
    fresh_store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=quiz_mgr)

    monkeypatch.setattr(auth_mod, "_users_db_path", lambda: kg_dir / "knowledge.db")
    monkeypatch.setattr(store_mod, "library_store", fresh_store)
    monkeypatch.setattr(access_mod, "default_library_store", fresh_store)
    monkeypatch.setattr(mig_mod, "default_library_store", fresh_store)

    real_profile_init = UserProfile.__init__

    def _patched_profile_init(self, user_id, data_dir=None):
        real_profile_init(self, user_id, data_dir=data_dir or profile_dir)

    monkeypatch.setattr(UserProfile, "__init__", _patched_profile_init)

    # 离线确定性 4 维嵌入：避免外部网络依赖
    async def _fake_embed(texts):
        out = []
        for t in texts:
            s = str(t or "")
            v = [
                1.0 if ("极限" in s or "洛必达" in s) else 0.0,
                1.0 if ("二叉树" in s or "红黑树" in s) else 0.0,
                1.0 if ("死锁" in s or "进程" in s) else 0.0,
                0.2,
            ]
            out.append(v)
        return out

    monkeypatch.setattr(rag_mgr, "_embed", _fake_embed)
    monkeypatch.setattr(kb_mgr, "_embed", _fake_embed)

    for mod_name in (
        "app.core.rag_scope",
        "app.core.rag.manager",
        "app.core.kb.kb_manager",
        "app.api.v1.rag",
        "app.api.v1.kb",
        "app.api.v1.chat",
        "app.api.v1.libraries",
        "app.services.chat_service",
    ):
        try:
            m = importlib.import_module(mod_name)
        except ModuleNotFoundError:
            continue
        if hasattr(m, "library_store"):
            monkeypatch.setattr(m, "library_store", fresh_store)
        if hasattr(m, "default_library_store"):
            monkeypatch.setattr(m, "default_library_store", fresh_store)
        if hasattr(m, "kb_manager"):
            monkeypatch.setattr(m, "kb_manager", kb_mgr)
        if hasattr(m, "quiz_manager"):
            monkeypatch.setattr(m, "quiz_manager", quiz_mgr)
        if hasattr(m, "rag_manager"):
            monkeypatch.setattr(m, "rag_manager", rag_mgr)

    from app.core.kg import core as kg_core
    real_kg_init = kg_core._KGBase.__init__

    def _patched_kg_init(self, user_id, data_dir=None, library_id=None):
        real_kg_init(self, user_id, data_dir or kg_dir, library_id=library_id)

    monkeypatch.setattr(kg_core._KGBase, "__init__", _patched_kg_init)

    client = TestClient(app)
    tokens = {
        1: {"Authorization": f"Bearer {create_access_token(1)}"},
        2: {"Authorization": f"Bearer {create_access_token(2)}"},
    }
    yield {
        "client": client,
        "tokens": tokens,
        "store": fresh_store,
        "kg_dir": kg_dir,
        "kb_mgr": kb_mgr,
        "quiz_mgr": quiz_mgr,
        "rag_mgr": rag_mgr,
        "tmp_path": tmp_path,
    }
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


def _seed_two_libraries_for_alice(rag_env) -> dict:
    store = rag_env["store"]
    kg_dir = rag_env["kg_dir"]
    kb_mgr = rag_env["kb_mgr"]
    rag_mgr = rag_env["rag_mgr"]

    lib_math = store.create_library(1, name="高等数学库", subject="高等数学")["id"]
    lib_cs = store.create_library(1, name="数据结构库", subject="数据结构")["id"]
    lib_empty = store.create_library(1, name="空白测试库", subject="空白")["id"]

    # 图谱节点 + RAG 向量/BM25 索引
    kg_m = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lib_math)
    try:
        n_math = kg_m.create_node_with_content(
            {"id": "n_lhopital", "name": "洛必达法则", "subject": "高等数学", "mastery": 92},
            "# 洛必达法则\n洛必达法则用于计算零比零和无穷比无穷型极限未定式。",
            origin="manual",
        )
    finally:
        kg_m.close()

    kg_c = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lib_cs)
    try:
        n_cs = kg_c.create_node_with_content(
            {"id": "n_rbtree", "name": "红黑树与二叉树", "subject": "数据结构", "mastery": 80},
            "# 红黑树与二叉树\n红黑树是自平衡二叉搜索树，通过旋转保持平衡与极限高度约束。",
            origin="manual",
        )
    finally:
        kg_c.close()

    rag_mgr._get_store(1).upsert_chunk(
        1, n_math, "洛必达法则", "定义",
        "洛必达法则用于计算零比零和无穷比无穷型极限未定式。", 0, [1.0, 0.0, 0.0, 0.2],
    )
    rag_mgr._get_sparse(1).upsert_chunk(
        f"{n_math}#0", n_math, 0, 0, "定义",
        "洛必达法则用于计算零比零和无穷比无穷型极限未定式。", "洛必达法则",
    )
    rag_mgr._get_store(1).upsert_chunk(
        1, n_cs, "红黑树与二叉树", "性质",
        "红黑树是自平衡二叉搜索树，通过旋转保持平衡与极限高度约束。", 0, [0.8, 1.0, 0.0, 0.2],
    )
    rag_mgr._get_sparse(1).upsert_chunk(
        f"{n_cs}#0", n_cs, 0, 0, "性质",
        "红黑树是自平衡二叉搜索树，通过旋转保持平衡与极限高度约束。", "红黑树与二叉树",
    )

    # 文档 KB + 向量/BM25 索引
    kb_store = kb_mgr._get_store(1)
    doc_math = kb_store.add_file(
        1, "高数讲义.md", None, ".md",
        "洛必达法则求函数极限的经典例题与注意事项。", 120, library_id=lib_math,
    )
    doc_cs = kb_store.add_file(
        1, "树结构讲义.md", None, ".md",
        "红黑树与二叉树的旋转操作和极限高度证明。", 120, library_id=lib_cs,
    )
    c_m = kb_mgr._get_vec_store(1).upsert_chunk(
        1, doc_math, doc_math, 0, "洛必达法则求函数极限的经典例题与注意事项。", "高数", [1.0, 0.0, 0.0, 0.2]
    )
    c_c = kb_mgr._get_vec_store(1).upsert_chunk(
        1, doc_cs, doc_cs, 0, "红黑树与二叉树的旋转操作和极限高度证明。", "树结构", [0.8, 1.0, 0.0, 0.2]
    )
    kb_mgr._get_sparse(1).upsert_bulk([
        {"chunk_id": c_m, "node_id": doc_math, "doc_id": doc_math, "chunk_index": 0, "heading": "高数",
         "content": "洛必达法则求函数极限的经典例题与注意事项。"},
        {"chunk_id": c_c, "node_id": doc_cs, "doc_id": doc_cs, "chunk_index": 0, "heading": "树结构",
         "content": "红黑树与二叉树的旋转操作和极限高度证明。"},
    ])
    return {
        "lib_math": lib_math,
        "lib_cs": lib_cs,
        "lib_empty": lib_empty,
        "n_math": n_math,
        "n_cs": n_cs,
        "doc_math": doc_math,
        "doc_cs": doc_cs,
    }


def test_empty_node_ids_never_expands_across_all_three_engines(tmp_path):
    """测试点 2：VectorStore / DocVectorStore / SparseIndex 收到 node_ids=[] 绝不放大为全扫描。"""
    vs = VectorStore(tmp_path / "rag")
    vs.upsert_chunk(1, "n1", "极限", "定义", "极限定义正文", 0, [1.0, 0.0])
    vs.upsert_chunk(1, "n2_excluded", "极限干扰", "定义", "库外节点不应命中", 0, [1.0, 0.0])
    assert vs.search(1, [1.0, 0.0], node_ids=[]) == []
    assert [r["node_id"] for r in vs.search(1, [1.0, 0.0], node_ids=["n1"])] == ["n1"]
    assert len(vs.search(1, [1.0, 0.0], node_ids=None)) == 2
    # >500 节点分批/集合过滤不爆 SQLite 变量上限，且确实排除库外节点 n2_excluded
    big_ids = [f"x_{i}" for i in range(600)] + ["n1"]
    assert [r["node_id"] for r in vs.search(1, [1.0, 0.0], node_ids=big_ids)] == ["n1"]
    vs.close()

    dvs = DocVectorStore(tmp_path / "kb")
    dvs.upsert_chunk(1, 10, 10, 0, "极限讲义正文", "定义", [1.0, 0.0])
    dvs.upsert_chunk(1, 20, 20, 0, "库外极限讲义", "定义", [1.0, 0.0])
    assert dvs.search(1, [1.0, 0.0], node_ids=[]) == []
    assert [r["node_id"] for r in dvs.search(1, [1.0, 0.0], node_ids=[10])] == [10]
    big_doc_ids = list(range(1000, 1600)) + [10]
    assert [r["node_id"] for r in dvs.search(1, [1.0, 0.0], node_ids=big_doc_ids)] == [10]
    dvs.close()

    sp_txt = SparseIndex(tmp_path / "sp_txt", text_ids=True)
    sp_txt.upsert_chunk("n1#0", "n1", 0, 0, "定义", "洛必达法则求极限", "洛必达法则")
    sp_txt.upsert_chunk("n2#0", "n2_excluded", 0, 0, "定义", "洛必达法则库外干扰", "洛必达法则")
    assert sp_txt.search("洛必达", node_ids=[]) == []
    assert [r["node_id"] for r in sp_txt.search("洛必达", node_ids=["n1"])] == ["n1"]
    assert [
        r["node_id"]
        for r in sp_txt.search("洛必达", node_ids=[f"pad_{i}" for i in range(250)] + ["n1"])
    ] == ["n1"]
    sp_txt.close()

    sp_num = SparseIndex(tmp_path / "sp_num", text_ids=False)
    sp_num.upsert_chunk(1, 10, 10, 0, "高数", "洛必达法则求极限")
    sp_num.upsert_chunk(2, 20, 20, 0, "高数", "洛必达法则库外文档")
    assert sp_num.search("洛必达", node_ids=[]) == []
    assert [r["node_id"] for r in sp_num.search("洛必达", node_ids=[10])] == [10]
    assert [
        r["node_id"]
        for r in sp_num.search("洛必达", node_ids=list(range(1000, 1250)) + [10])
    ] == [10]
    sp_num.close()


@pytest.mark.asyncio
async def test_single_lib_isolation_cross_lib_union_and_unscoped_gate(rag_env, monkeypatch):
    """测试点 1, 2, 3, 4, 8：单库严格隔离、空库归零、unscoped 阈值保持、跨库联合召回与 [库名] 标注。"""
    s = _seed_two_libraries_for_alice(rag_env)
    c = rag_env["client"]
    alice = rag_env["tokens"][1]
    rag_mgr = rag_env["rag_mgr"]
    kb_mgr = rag_env["kb_mgr"]

    # 1) 单库 API 检索与统计严格隔离
    r_math = c.get(f"/api/v1/rag/search?q=极限&library_id={s['lib_math']}", headers=alice)
    assert r_math.status_code == 200
    body_m = r_math.json()
    assert [h["node_id"] for h in body_m["results"]] == [s["n_math"]]
    assert body_m["results"][0]["library_id"] == s["lib_math"]
    assert body_m["results"][0]["library_name"] == "高等数学库"
    assert body_m["scope"]["cross_library"] is False

    r_stats = c.get(f"/api/v1/rag/stats?library_id={s['lib_math']}", headers=alice)
    assert r_stats.status_code == 200
    assert r_stats.json()["chunks"] == 1
    assert r_stats.json()["sparse_chunks"] == 1
    assert r_stats.json()["library_id"] == s["lib_math"]

    # 空库返回 [] 与 0 统计，绝不放大
    assert await rag_mgr.search(1, "极限", library_ids=[s["lib_empty"]]) == []
    r_empty = c.get(f"/api/v1/kb/search?q=极限&library_id={s['lib_empty']}", headers=alice)
    assert r_empty.status_code == 200
    assert r_empty.json()["results"] == []

    # 2) 跨库联合召回（同时命中两库 + 带 library_id/library_name + [库名] 标注）
    r_cross = c.get(
        f"/api/v1/rag/search?q=极限&library_id={s['lib_math']}&cross_library=true",
        headers=alice,
    )
    assert r_cross.status_code == 200
    cross_ids = {h["node_id"] for h in r_cross.json()["results"]}
    assert cross_ids == {s["n_math"], s["n_cs"]}
    assert {h["library_name"] for h in r_cross.json()["results"]} == {"高等数学库", "数据结构库"}

    r_kb_cross = c.get(
        f"/api/v1/kb/search?q=极限&library_id={s['lib_math']}&cross_library=true",
        headers=alice,
    )
    assert r_kb_cross.status_code == 200
    assert {h["node_id"] for h in r_kb_cross.json()["results"]} == {s["doc_math"], s["doc_cs"]}
    assert {h["library_name"] for h in r_kb_cross.json()["results"]} == {"高等数学库", "数据结构库"}

    # 3) _build_retrieval_context 在跨库时注入 [库名] 出处
    from app.services import chat_service
    retrieval_md = await chat_service._build_retrieval_context(
        "极限与红黑树",
        1,
        library_ids=[s["lib_math"], s["lib_cs"]],
        library_name_map={s["lib_math"]: "高等数学库", s["lib_cs"]: "数据结构库"},
    )
    assert "[高等数学库]" in retrieval_md
    assert "[数据结构库]" in retrieval_md

    # 4) unscoped 噪声闸门保持：未点选具体文件但传 library_ids 时，kb_manager.search 仍收 unscoped=True
    captured_unscoped = []
    real_kb_search = kb_mgr.search

    async def _spy_kb_search(user_id, query, node_ids=None, top_k=5, unscoped=None):
        captured_unscoped.append(unscoped)
        return await real_kb_search(user_id, query, node_ids=node_ids, top_k=top_k, unscoped=unscoped)

    monkeypatch.setattr(kb_mgr, "search", _spy_kb_search)
    kb_src = KbRagSource()
    await kb_src.retrieve(RagContext(
        user_id=1, query="极限", top_k=5, kb=None,
        library_ids=[s["lib_math"]],
        library_name_map={s["lib_math"]: "高等数学库"},
    ))
    assert captured_unscoped[-1] is True

    await kb_src.retrieve(RagContext(
        user_id=1, query="极限", top_k=5, kb={"node_ids": [s["doc_math"]], "name": "讲义"},
        library_ids=[s["lib_math"]],
        library_name_map={s["lib_math"]: "高等数学库"},
    ))
    assert captured_unscoped[-1] is False

    # 5) 向后兼容：不传 library_id 和 cross_library
    from app.core.rag_scope import resolve_rag_scope
    compat_scope = resolve_rag_scope(actor_id=1, library_id=None, cross_library=False, store=rag_env["store"])
    assert compat_scope.active_library_id is None
    assert compat_scope.search_library_ids is None
    assert compat_scope.read_only_chat is False


def test_agent_rag_search_and_read_only_dispatch_guard(rag_env, monkeypatch):
    """测试点 5 & 6（部分）：Agent rag_search 同源遵守库作用域与 actor usage_mode + dispatch fail-closed。"""
    s = _seed_two_libraries_for_alice(rag_env)
    from app.core.agent.plan import READ_ONLY_CHAT_TOOLS, plan_for_read_only_chat, tools_for_plan
    from app.core.agent_tools.dispatch import execute_kg_tool
    from app.core.agent_tools.tools import rag_search as rag_tool

    # plan_for_read_only_chat 仅含正白名单
    ro_plan = plan_for_read_only_chat()
    assert ro_plan.allowed_tools == READ_ONLY_CHAT_TOOLS
    tool_names = {t["function"]["name"] for t in tools_for_plan(ro_plan)}
    assert tool_names <= set(READ_ONLY_CHAT_TOOLS)
    assert "rag_search" in tool_names
    assert "add_knowledge_node" not in tool_names
    assert "update_mastery" not in tool_names

    # 校验 usage_mode 读的是 actor_id (2) 而非 owner_id (1)
    seen_mode_uid = []
    monkeypatch.setattr("app.core.profile.get_usage_mode", lambda uid: (seen_mode_uid.append(uid), "personal")[1])

    kg = KnowledgeGraph(user_id=1, data_dir=rag_env["kg_dir"], library_id=s["lib_math"])
    try:
        kg.rag_library_ids = [s["lib_math"]]
        kg.rag_library_names = {s["lib_math"]: "高等数学库"}
        kg.actor_id = 2
        kg.read_only = True

        out = rag_tool.handler({"query": "洛必达法则求极限", "source": "all", "top_k": 5}, kg)
        assert "洛必达法则" in out
        assert "红黑树" not in out
        assert "[高等数学库]" in out
        assert seen_mode_uid and seen_mode_uid[-1] == 2

        # dispatch fail-closed 拦截写工具
        fake_write_call = SimpleNamespace(
            function=SimpleNamespace(name="delete_node", arguments='{"node_id": "n_lhopital"}')
        )
        blocked = execute_kg_tool(fake_write_call, kg)
        assert "权限不足" in blocked
        assert kg.get_node(s["n_math"]) is not None
    finally:
        kg.close()


def test_read_only_chat_full_7_point_privacy_and_write_isolation(rag_env, monkeypatch):
    """测试点 6：Bob 在 Alice 公开库对话，验证全部 7 条隐私与写隔离红线及 /chat/stream 403/404。"""
    s = _seed_two_libraries_for_alice(rag_env)
    store = rag_env["store"]
    c = rag_env["client"]
    bob = rag_env["tokens"][2]
    store.publish_library(s["lib_math"], 1)

    # Alice 的私密画像 vs Bob 的画像
    p_alice = UserProfile(user_id=1)
    p_alice.update_data({"basic": {"name": "AliceSecretName"}, "goals": ["Alice的秘密学习目标"]})
    p_bob = UserProfile(user_id=2)
    p_bob.update_data({"basic": {"name": "BobLearner"}, "goals": ["Bob的考研计划"]})

    # Alice 的私有库 doc_cs 作为 IDOR 探测目标
    # /chat/stream 访问 Alice 私有库必须在开流前同步返回 403 [E-LIB-002]，不存在返回 404 [E-LIB-001]
    r_priv = c.post(
        "/api/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hi"}], "library_id": s["lib_cs"]},
        headers=bob,
    )
    assert r_priv.status_code == 403
    assert "E-LIB-002" in r_priv.json()["detail"]

    r_404 = c.post(
        "/api/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "hi"}], "library_id": "lib_not_exist"},
        headers=bob,
    )
    assert r_404.status_code == 404
    assert "E-LIB-001" in r_404.json()["detail"]

    # 捕获 run_agent_loop 调用参数与所有不应被触发的写钩子
    captured_loop = {}
    side_effects_called = []

    from app.services import chat_service
    from app.core.rag_pipeline import sources as rag_sources

    async def _spy_loop(system_prompt, messages, kg=None, user_id=None, plan=None, **kwargs):
        captured_loop["system_prompt"] = system_prompt
        captured_loop["user_id"] = user_id
        captured_loop["plan"] = plan
        captured_loop["kg_read_only"] = getattr(kg, "read_only", False)
        captured_loop["kg_actor_id"] = getattr(kg, "actor_id", None)
        return SimpleNamespace(text="这是只读回答", rounds=[])

    async def _forbid_auto_grade(*a, **kw):
        side_effects_called.append("auto_grade_pending")
        return ""

    async def _forbid_analyze(*a, **kw):
        side_effects_called.append("_analyze_and_apply")
        return {}

    monkeypatch.setattr(chat_service, "run_agent_loop", _spy_loop)
    monkeypatch.setattr(chat_service, "auto_grade_pending", _forbid_auto_grade)
    monkeypatch.setattr(chat_service, "_analyze_and_apply", _forbid_analyze)
    monkeypatch.setattr(chat_service, "_stash_learn_target", lambda *a, **kw: side_effects_called.append("stash_learn"))
    monkeypatch.setattr(chat_service, "_stash_quiz_consent", lambda *a, **kw: side_effects_called.append("stash_consent"))
    monkeypatch.setattr(
        chat_service, "ensure_section_quiz_scheduled",
        lambda *a, **kw: (side_effects_called.append("ensure_quiz"), False)[1],
    )
    monkeypatch.setattr(rag_sources, "_bump_reference_stats", lambda *a, **kw: side_effects_called.append("bump_ref"))

    # Bob 在 Alice 的公开库 lib_math 对话，刻意传 cross_library=True + 试图 IDOR 点名 Alice 私有文件 doc_cs
    r_chat = c.post(
        "/api/v1/chat",
        json={
            "messages": [{"role": "user", "content": "请解释洛必达法则"}],
            "library_id": s["lib_math"],
            "cross_library": True,
            "kb_node_ids": [s["doc_cs"]],
        },
        headers=bob,
    )
    assert r_chat.status_code == 200, r_chat.text
    prompt = captured_loop["system_prompt"]

    # 1) 主体分离：用 Bob 的画像和计费 user_id=2，绝不包含 Alice 画像与私有文件
    assert captured_loop["user_id"] == 2
    assert captured_loop["kg_actor_id"] == 2
    assert captured_loop["kg_read_only"] is True
    assert "Bob的考研计划" in prompt
    assert "Alice的秘密学习目标" not in prompt
    assert "AliceSecretName" not in prompt
    assert "红黑树与二叉树的旋转操作" not in prompt  # IDOR 拦截成功！

    # 2) S4 隐藏原作者掌握度
    assert "掌握度:92" not in prompt
    assert "洛必达法则" in prompt

    # 3) 只读白名单工具计划
    from app.core.agent.plan import READ_ONLY_CHAT_TOOLS
    assert captured_loop["plan"] is not None
    assert captured_loop["plan"].allowed_tools == READ_ONLY_CHAT_TOOLS

    # 4) 零写副作用
    assert side_effects_called == []

    # 顺带直接单测 build_graph_context(hide_mastery=True) 在普通和 focus 两路均不漏掌握度
    kg_a = KnowledgeGraph(user_id=1, data_dir=rag_env["kg_dir"], library_id=s["lib_math"])
    try:
        ctx_full = build_graph_context(kg_a, detailed=True, hide_mastery=True)
        ctx_focus = build_graph_context(kg_a, detailed=True, focus_ids=[s["n_math"]], hide_mastery=True)
        assert "掌握度" not in ctx_full
        assert "掌握度" not in ctx_focus
    finally:
        kg_a.close()


@pytest.mark.asyncio
async def test_owned_library_background_jobs_propagate_library_id(rag_env, monkeypatch):
    """测试点 7：自有库对话中 _analyze_and_apply 与 ensure_section_quiz_scheduled 正确透传 library_id。"""
    s = _seed_two_libraries_for_alice(rag_env)
    from app.services import chat_service

    # 1) _analyze_and_apply 创建的节点落入 lib_math
    async def _fake_analyze(self, user_msg, ai_reply):
        return {
            "suggestions": [{
                "action": "add_node",
                "node": {
                    "id": "n_taylor_auto",
                    "name": "泰勒展开",
                    "tags": ["高等数学"],
                    "summary": "多项式逼近",
                    "content": "# 泰勒展开\n用多项式逼近光滑函数。",
                },
                "recommended_edges": [],
                "confidence": 0.95,
                "reason": "对话引入新概念",
            }]
        }

    from app.core import graph_analyzer as ga_mod
    monkeypatch.setattr(ga_mod.GraphAnalyzer, "analyze_conversation", _fake_analyze)
    monkeypatch.setattr(chat_service, "broadcast", lambda *a, **kw: None)
    monkeypatch.setattr(chat_service, "_index_applied_nodes", lambda *a, **kw: _noop_coro())

    res = await chat_service._analyze_and_apply(
        "讲讲泰勒展开", "泰勒展开是用多项式逼近函数", user_id=1, library_id=s["lib_math"]
    )
    assert len(res["applied"]) == 1
    kg_m = KnowledgeGraph(user_id=1, data_dir=rag_env["kg_dir"], library_id=s["lib_math"])
    try:
        assert kg_m.get_node("n_taylor_auto") is not None
    finally:
        kg_m.close()

    # 2) ensure_section_quiz_scheduled 透传 kg.library_id 给 start_background_generation
    called_quiz_kwargs = {}
    from app.core.quiz import chat_quiz as cq_mod
    from app.core.quiz.consent import CONSENT_QUIZ_YES

    def _spy_start(uid, *, node_id="", section_id="", library_id=None):
        called_quiz_kwargs.update(uid=uid, node_id=node_id, section_id=section_id, library_id=library_id)
        return True

    monkeypatch.setattr(cq_mod, "start_background_generation", _spy_start)
    monkeypatch.setattr(chat_service, "_has_pending_quiz", lambda *a, **kw: False)

    kg_q = KnowledgeGraph(user_id=1, data_dir=rag_env["kg_dir"], library_id=s["lib_math"])
    try:
        sid = kg_q.create_section(s["n_math"], "适用条件", content="0/0型")
        kg_q.set_section_learn(s["n_math"], sid, mark="understood", mark_by="user")
        chat_service._stash_learn_target(kg_q, kg_q.get_node(s["n_math"]))
        from app.core.learning import session as learning_mod
        learning_mod.bind_consent(kg_q, consent=CONSENT_QUIZ_YES, student_input="考考我吧")
        ok = chat_service.ensure_section_quiz_scheduled(kg_q, SimpleNamespace(rounds=[]))
        assert ok is True
        assert called_quiz_kwargs["library_id"] == s["lib_math"]
    finally:
        kg_q.close()


async def _noop_coro():
    return None


@pytest.mark.asyncio
async def test_read_only_archive_guards_stream_collaborator_hyde_and_fallback_isolation(
    rag_env, monkeypatch
):
    """补充覆盖：fetch_webpage/web_archive/mcp_host 只读禁存档、/chat/stream 跳过 broadcast、
    editor/viewer 只读强降、HyDE 用 actor_id、空 library_id 回落 X-Library-Id、降级检索/扩跳单库隔离。"""
    s = _seed_two_libraries_for_alice(rag_env)
    store = rag_env["store"]
    c = rag_env["client"]
    alice, bob = rag_env["tokens"][1], rag_env["tokens"][2]
    rag_mgr = rag_env["rag_mgr"]

    # 1) 空 library_id="" 必须回落到 X-Library-Id 头，不退化为全库
    r_hdr = c.get(
        "/api/v1/rag/search?q=极限&library_id=",
        headers={**alice, "X-Library-Id": s["lib_math"]},
    )
    assert r_hdr.status_code == 200
    assert [h["node_id"] for h in r_hdr.json()["results"]] == [s["n_math"]]

    # 2) editor / viewer 协作者进入他人库同样强制 read_only_chat=True & cross_library=False
    from app.core.rag_scope import resolve_rag_scope
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1)",
            (s["lib_cs"],),
        )
    sc_editor = resolve_rag_scope(actor_id=2, library_id=s["lib_cs"], cross_library=True, store=store)
    assert sc_editor.read_only_chat is True
    assert sc_editor.cross_library is False
    assert sc_editor.owner_id == 1
    assert sc_editor.search_library_ids == [s["lib_cs"]]

    # 3) fetch_webpage / web_archive / mcp_host 在 kg.read_only=True 时绝不写入任何节点到 owner 图谱
    from app.core.agent_tools import mcp_host, web_archive
    from app.core.agent_tools.tools import fetch_webpage as fw_mod

    kg_ro = KnowledgeGraph(user_id=1, data_dir=rag_env["kg_dir"], library_id=s["lib_math"])
    try:
        kg_ro.read_only = True
        before_count = len(kg_ro.nodes)
        archive_called = []
        monkeypatch.setattr(web_archive, "schedule_archive_from_search", lambda *a, **kw: archive_called.append("mcp"))
        fw_mod._archive_webpage(kg_ro, "https://en.wikipedia.org/wiki/Test", "<html><body>hello</body></html>")
        assert web_archive.archive_html(kg_ro, "https://en.wikipedia.org/wiki/Test", "<html><body>hello</body></html>") is None
        mcp_host._schedule_search_archive("https://en.wikipedia.org/wiki/Test", kg_ro)
        assert archive_called == []
        assert len(kg_ro.nodes) == before_count
    finally:
        kg_ro.close()

    # 4) /api/v1/chat/stream 只读对话主路径：SSE 正常收尾且跳过 broadcast(GRAPH_UPDATED)
    from app.services import chat_service
    broadcasts = []

    async def _spy_stream_loop(system_prompt, messages, kg=None, user_id=None, event_queue=None, **kwargs):
        assert user_id == 2
        assert getattr(kg, "read_only", False) is True
        return SimpleNamespace(text="流式只读回复", rounds=[])

    monkeypatch.setattr(chat_service, "run_agent_loop", _spy_stream_loop)
    monkeypatch.setattr(chat_service, "broadcast", lambda *a, **kw: broadcasts.append(a))
    r_stream = c.post(
        "/api/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "介绍红黑树"}], "library_id": s["lib_cs"]},
        headers=bob,
    )
    assert r_stream.status_code == 200
    assert "data: [DONE]" in r_stream.text
    assert broadcasts == []

    # 5) HyDE 使用 ctx.actor_id 而非 owner_id
    pipe_mod = importlib.import_module("app.core.rag_pipeline.pipeline")
    hyde_uids = []

    async def _spy_hyde(query, uid):
        hyde_uids.append(uid)
        return "假设回答"

    monkeypatch.setattr(pipe_mod.settings, "rag_hyde_enabled", True)
    monkeypatch.setattr(pipe_mod, "hyde_query", _spy_hyde)
    await pipe_mod.pipeline.run(
        RagContext(user_id=1, actor_id=2, query="洛必达法则求极限", sources={"graph"}, library_ids=[s["lib_math"]])
    )
    assert hyde_uids == [2]

    # 6) _keyword_search 兜底与 _expand_prerequisites(hops=1) 严格遵守 library_ids
    kg_m = KnowledgeGraph(user_id=1, data_dir=rag_env["kg_dir"], library_id=s["lib_math"])
    try:
        n_pre = kg_m.create_node_with_content(
            {"id": "n_limit_pre", "name": "函数极限基础", "subject": "高等数学"},
            "# 函数极限基础\n前置概念",
            origin="manual",
        )
        kg_m.add_edge({"from": n_pre, "to": s["n_math"], "relation": "prerequisite", "label": "前置"}, caller="human")
    finally:
        kg_m.close()

    with monkeypatch.context() as mp:
        async def _empty_embed(texts):
            return []

        mp.setattr(rag_mgr, "_embed", _empty_embed)
        mp.setattr(rag_mgr._get_sparse(1), "search", lambda *a, **kw: [])
        fb_hits = await rag_mgr.search(1, "红黑树", library_ids=[s["lib_math"]])
        assert fb_hits == []  # 兜底子串检索也绝不越库命中 lib_cs 的红黑树
        fb_ok = await rag_mgr.search(1, "洛必达", library_ids=[s["lib_math"]], hops=1)
        assert {h["node_id"] for h in fb_ok} == {s["n_math"], "n_limit_pre"}

