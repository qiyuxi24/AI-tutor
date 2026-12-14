"""plaza-fork TDD 测试：Fork 11 处全量重映射、零嵌入克隆、掌握度隔离、自 Fork、回滚与种子脚本。"""
import importlib
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_mod
from app.core import library_access as access_mod
from app.core import library_migration as mig_mod
from app.core import library_store as store_mod
from app.core.auth import create_access_token
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_store import LibraryStore
from app.core.quiz.quiz_store import QuizManager
from app.core.rag.manager import RagManager
from app.core.rate_limiter import RateLimiter
from app.main import app


@pytest.fixture
def fork_env(tmp_path, monkeypatch):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    rag_dir = tmp_path / "rag"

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

    for mod_name in (
        "app.api.v1.libraries",
        "app.api.v1.plaza",
        "app.api.v1.knowledge",
        "app.api.v1.kb",
        "app.api.v1.quiz",
        "app.core.library_fork",
        "app.core.rag.manager",
    ):
        try:
            m = importlib.import_module(mod_name)
        except ModuleNotFoundError:
            continue
        if hasattr(m, "library_store"):
            monkeypatch.setattr(m, "library_store", fresh_store)
        if hasattr(m, "kb_manager"):
            monkeypatch.setattr(m, "kb_manager", kb_mgr)
        if hasattr(m, "quiz_manager"):
            monkeypatch.setattr(m, "quiz_manager", quiz_mgr)
        if hasattr(m, "rag_manager"):
            monkeypatch.setattr(m, "rag_manager", rag_mgr)
        if hasattr(m, "fork_rate_limiter"):
            monkeypatch.setattr(m, "fork_rate_limiter", RateLimiter(max_requests=50, window_seconds=60))

    from app.core.kg import core as kg_core
    real_kg_init = kg_core._KGBase.__init__

    def _patched_kg_init(self, user_id, data_dir=None, library_id=None):
        real_kg_init(self, user_id, data_dir or kg_dir, library_id=library_id)

    monkeypatch.setattr(kg_core._KGBase, "__init__", _patched_kg_init)

    # 监控 embed_texts：Fork 绝不允许调用付费嵌入 API
    embed_calls = []

    async def _forbid_embed(texts):
        embed_calls.append(texts)
        raise AssertionError("Fork 禁止调用 embed_texts!")

    monkeypatch.setattr("app.core.llm.embed_texts", _forbid_embed)
    monkeypatch.setattr(rag_mgr, "_embed", _forbid_embed)
    monkeypatch.setattr(kb_mgr, "_embed", _forbid_embed)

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
        "embed_calls": embed_calls,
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


def _populate_full_source_library(fork_env) -> dict:
    """构造覆盖全部 11 处重映射项的完整源库。"""
    store = fork_env["store"]
    kg_dir = fork_env["kg_dir"]
    kb_mgr = fork_env["kb_mgr"]
    quiz_mgr = fork_env["quiz_mgr"]
    rag_mgr = fork_env["rag_mgr"]

    src_lib = store.create_library(1, name="高数核心课", subject="高等数学", description="含全部11类元素")
    src_lid = src_lib["id"]
    store.publish_library(src_lid, 1)

    # #1 & #8: KB 目录树 + 原件 + 截图 + lectures / lecture_segments
    kb_store = kb_mgr._get_store(1)
    folder_id = kb_store.create_folder(1, "第一章 极限", None, library_id=src_lid)
    old_asset_key = uuid.uuid4().hex
    doc_md = f"# 洛必达讲义\n见图 ![slide](/api/v1/kb/slides/{old_asset_key}/0001.jpg)\n洛必达法则适用零比零型。"
    doc_id = kb_store.add_file(
        1, "洛必达.md", folder_id, ".md", doc_md, len(doc_md.encode("utf-8")),
        asset_key=old_asset_key, library_id=src_lid,
    )
    kb_mgr._save_raw(1, doc_id, ".md", doc_md.encode("utf-8"))
    slide_dir = kb_mgr.slides_dir(1, old_asset_key)
    slide_dir.mkdir(parents=True, exist_ok=True)
    (slide_dir / "0001.jpg").write_bytes(b"\xff\xd8\xff\xe0slidebytes")

    # #2-#7 & #10: 图谱单 MD 节点 + 小节化节点 + 边 + 别名 + doc_node_marks + sources/source_ref
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=src_lid)
    try:
        n_legacy = kg.create_node_with_content(
            {
                "id": "n_limit_src",
                "name": "极限",
                "subject": "高等数学",
                "mastery": 95,
                "source_ref": f"{doc_id}|第一章",
            },
            f"# 极限\n基础概念 ![s](/api/v1/kb/slides/{old_asset_key}/0001.jpg)",
            origin="manual",
        )
        n_sec = kg.create_node_with_content(
            {
                "id": "n_lhopital_src",
                "name": "洛必达法则",
                "subject": "高等数学",
                "mastery": 85,
                "source_ref": f"{doc_id}|洛必达",
            },
            "",
            origin="manual",
        )
        sec_id = kg.create_section(
            n_sec,
            "使用条件",
            content=f"满足0/0或∞/∞型，参考 ![s](/api/v1/kb/slides/{old_asset_key}/0001.jpg)",
            sources=[{"doc_id": doc_id, "doc_name": "洛必达.md", "section": "条件", "chunk_id": 99}],
        )
        kg.set_section_learn(n_sec, sec_id, mark="understood", mark_by="user", read=True, passed=True, bump_attempts=True)
        kg.add_sources(n_sec, [{"doc_id": doc_id, "doc_name": "洛必达.md", "section": "洛必达", "chunk_id": 99}])
        kg.add_edge({"from": n_legacy, "to": n_sec, "relation": "prerequisite", "label": "前置"}, caller="human")
        kg.register_alias("LHopital", n_sec)
        kg.mark_doc_nodes(doc_id, [n_legacy, n_sec], evidence={"kind": "new"})
        kg.set_mark_status(doc_id, n_legacy, "filled")
        kg.set_mark_status(doc_id, n_sec, "filled")
        kg.upsert_learning_session(n_sec, section_id=sec_id, intended_action="quiz", consent="yes")
        # 写一条 mastery_events
        kg.add_mastery(n_legacy, 5, caller="human", reason="manual")

        # #8: lectures & lecture_segments 软引用 n_sec
        with kb_store._conn:
            kb_store._conn.execute(
                "INSERT INTO lectures (doc_id, url, title, source_kind) VALUES (?, ?, ?, ?)",
                (doc_id, "https://b23.tv/demo", "洛必达视频课", "bilibili-track"),
            )
            kb_store._conn.execute(
                "INSERT INTO lecture_segments (doc_id, seq, title, content, t_start, t_end, slide, node_id)"
                " VALUES (?, 1, '洛必达推导', ?, 0.0, 60.0, '0001.jpg', ?)",
                (doc_id, f"看图 /api/v1/kb/slides/{old_asset_key}/0001.jpg", n_sec),
            )

        # #9: quiz.db::questions (含 / cover_key, plan_json, node_id, batch_id, source_docs) + attempts
        q_store = quiz_mgr._get_store(1)
        old_qid = q_store.save_questions(
            [{
                "id": "q_orig",
                "type": "single",
                "question": "洛必达法则适用于哪种未定式？",
                "options": [{"label": "A", "value": "0/0型"}, {"label": "B", "value": "1+1"}],
                "answer": ["A"],
                "analysis": "基础定义",
                "knowledge_point": n_sec,
                "cover_key": f"{n_sec}/{sec_id}",
                "plan_json": json.dumps({"cover_key": f"{n_sec}/{sec_id}", "type": "single"}, ensure_ascii=False),
            }],
            subject="高等数学",
            node_id=doc_id,
            batch_id="batch_src_001",
            source_docs=[{"doc_id": doc_id, "doc_name": "洛必达.md"}],
            section_id=sec_id,
            library_id=src_lid,
        )[0]
        q_store.record_attempt(old_qid, "A", 10, 10, True, "很好")
        kg.add_quiz_ref(n_sec, str(old_qid), section_id=sec_id)
    finally:
        kg.close()

    # #11: 图谱 RAG（n_sec 带向量+BM25；n_legacy 仅 BM25-only 测试零漏网）+ 文档 KB RAG（含向量与 NULL）
    rag_store = rag_mgr._get_store(1)
    rag_sparse = rag_mgr._get_sparse(1)
    rag_store.upsert_chunk(1, n_sec, "洛必达法则", "使用条件", "满足0/0或∞/∞型求导", 0, [1.0, 0.0, 0.0, 0.0])
    rag_sparse.upsert_chunk(f"{n_sec}#0", n_sec, 0, 0, "使用条件", "满足0/0或∞/∞型求导", "洛必达法则")
    rag_sparse.upsert_chunk(f"{n_legacy}#0", n_legacy, 0, 0, "极限", "极限基础定义", "极限")

    kb_vec = kb_mgr._get_vec_store(1)
    kb_sparse = kb_mgr._get_sparse(1)
    c1 = kb_vec.upsert_chunk(1, doc_id, doc_id, 0, "洛必达法则适用零比零型", "洛必达", [0.0, 1.0, 0.0, 0.0])
    c2 = kb_vec.upsert_chunk(1, doc_id, doc_id, 1, "BM25专用段落无穷大", "补充", None)
    kb_sparse.upsert_bulk([
        {"chunk_id": c1, "node_id": doc_id, "doc_id": doc_id, "chunk_index": 0, "heading": "洛必达", "content": "洛必达法则适用零比零型"},
        {"chunk_id": c2, "node_id": doc_id, "doc_id": doc_id, "chunk_index": 1, "heading": "补充", "content": "BM25专用段落无穷大"},
    ])

    return {
        "src_lid": src_lid,
        "doc_id": doc_id,
        "folder_id": folder_id,
        "old_asset_key": old_asset_key,
        "n_legacy": n_legacy,
        "n_sec": n_sec,
        "sec_id": sec_id,
        "old_qid": old_qid,
    }


def test_fork_11_point_remapping_zero_embedding_and_60s_isolation_loop(fork_env):
    src = _populate_full_source_library(fork_env)
    c = fork_env["client"]
    alice, bob = fork_env["tokens"][1], fork_env["tokens"][2]
    kg_dir = fork_env["kg_dir"]
    kb_mgr = fork_env["kb_mgr"]
    quiz_mgr = fork_env["quiz_mgr"]
    rag_mgr = fork_env["rag_mgr"]

    # Bob 一键 Fork Alice 的公开库
    r = c.post(
        f"/api/v1/libraries/{src['src_lid']}/fork",
        json={"name": "Bob的高数复习"},
        headers={**bob, "Idempotency-Key": "idem-fork-001"},
    )
    assert r.status_code == 201, r.text
    payload = r.json()
    new_lib = payload["library"]
    new_lid = new_lib["id"]
    stats = payload["stats"]

    # 零嵌入调用！
    assert fork_env["embed_calls"] == []
    assert new_lib["owner_id"] == 2
    assert new_lib["visibility"] == "private"
    assert new_lib["is_default"] is False
    assert new_lib["forked_from"] == src["src_lid"]
    assert new_lib["forked_from_name"] == "高数核心课"
    assert new_lib["forked_from_owner"] == "alice"
    assert stats["nodes_copied"] == 2
    assert stats["edges_copied"] == 1
    assert stats["docs_copied"] == 1
    assert stats["questions_copied"] == 1
    assert stats["graph_chunks_copied"] >= 1
    assert stats["doc_chunks_copied"] == 2

    # Idempotency-Key 重复提交返回同一个新库，不再建第二份
    r_dup = c.post(
        f"/api/v1/libraries/{src['src_lid']}/fork",
        json={"name": "Bob的高数复习"},
        headers={**bob, "Idempotency-Key": "idem-fork-001"},
    )
    assert r_dup.status_code == 201
    assert r_dup.json()["library"]["id"] == new_lid

    # 源库 fork_count == 1
    assert fork_env["store"].get_raw_library(src["src_lid"])["fork_count"] == 1

    # 校验 #2-#7, #10 图谱与小节重映射及清零
    kg_bob = KnowledgeGraph(user_id=2, data_dir=kg_dir, library_id=new_lid)
    try:
        bob_nodes = {n["name"]: n for n in kg_bob.nodes}
        assert set(bob_nodes.keys()) == {"极限", "洛必达法则"}
        new_n_leg = bob_nodes["极限"]["id"]
        new_n_sec = bob_nodes["洛必达法则"]["id"]
        assert new_n_leg != src["n_legacy"]
        assert new_n_sec != src["n_sec"]
        assert bob_nodes["极限"]["mastery"] == 0
        assert bob_nodes["洛必达法则"]["mastery"] == 0
        assert bob_nodes["极限"]["file_path"] == f"nodes/{new_n_leg}.md"

        # 无 mastery_events / 无 learning_sessions
        assert kg_bob.get_mastery_events(new_n_leg) == []
        assert kg_bob.get_learning_session(new_n_sec) is None

        # 边重映射
        assert len(kg_bob.edges) == 1
        assert kg_bob.edges[0]["from_node"] == new_n_leg
        assert kg_bob.edges[0]["to_node"] == new_n_sec

        # 别名重映射
        alias_row = kg_bob._conn.execute(
            "SELECT node_id FROM node_aliases WHERE user_id = 2 AND library_id = ? AND alias_key = 'lhopital'",
            (new_lid,),
        ).fetchone()
        assert alias_row is not None and alias_row["node_id"] == new_n_sec

        # #1 & #8 KB 文档、原件、截图 URL、lectures & lecture_segments 重映射
        bob_kb = kb_mgr._get_store(2)
        bob_files = bob_kb.list_library_file_ids(2, new_lid)
        assert len(bob_files) == 1
        new_doc_id = bob_files[0]
        bob_doc = bob_kb.get_document(new_doc_id)
        new_asset_key = bob_doc["asset_key"]
        assert new_asset_key and new_asset_key != src["old_asset_key"]
        assert src["old_asset_key"] not in bob_doc["extract_text"]
        assert new_asset_key in bob_doc["extract_text"]
        raw_path = kb_mgr.get_raw_path(2, new_doc_id)
        assert raw_path is not None and new_asset_key in raw_path.read_text(encoding="utf-8")
        assert kb_mgr.get_slide_path(2, new_asset_key, "0001.jpg", library_id=new_lid) is not None

        seg = bob_kb._conn.execute(
            "SELECT node_id, content FROM lecture_segments WHERE doc_id = ?", (new_doc_id,)
        ).fetchone()
        assert seg is not None
        assert seg["node_id"] == new_n_sec
        assert new_asset_key in seg["content"]

        # #3 & #4 sources & source_ref 重映射
        srcs = kg_bob.get_sources(new_n_sec)
        assert len(srcs) == 1 and srcs[0]["doc_id"] == new_doc_id and srcs[0].get("chunk_id") is None
        assert bob_nodes["洛必达法则"]["source_ref"] == f"{new_doc_id}|洛必达"

        # #7 doc_node_marks 重映射
        marks = kg_bob._conn.execute(
            "SELECT doc_id, node_id FROM doc_node_marks WHERE user_id = 2"
        ).fetchall()
        assert {(m["doc_id"], m["node_id"]) for m in marks} == {(new_doc_id, new_n_leg), (new_doc_id, new_n_sec)}

        # #9 quiz.db::questions 全字段重映射 + attempts 绝不拷贝
        bob_quiz = quiz_mgr._get_store(2)
        bob_qs = bob_quiz.list_questions(library_id=new_lid)
        assert len(bob_qs) == 1
        bq = bob_qs[0]
        new_qid = bq["id"]
        assert bq["knowledge_point"] == new_n_sec
        assert bq["cover_key"] == f"{new_n_sec}/{src['sec_id']}"
        assert json.loads(bq["plan_json"])["cover_key"] == f"{new_n_sec}/{src['sec_id']}"
        assert bq["node_id"] == new_doc_id
        assert bq["batch_id"] != "batch_src_001"
        assert bq["source_docs"][0]["doc_id"] == new_doc_id
        assert bob_quiz._conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0

        # #10 小节 manifest["quizzes"] 重映射 + learn 强制清零 + 截图 URL 替换
        manifest = kg_bob.read_manifest(new_n_sec)
        assert manifest["node_id"] == new_n_sec
        assert manifest["quizzes"][0]["id"] == str(new_qid)
        sec_entry = manifest["sections"][0]
        assert sec_entry["learn"]["mark"] == "unknown"
        assert sec_entry["learn"]["passed"] is False
        assert sec_entry["learn"]["read"] is False
        assert sec_entry["learn"]["attempts"] == 0
        assert sec_entry["sources"][0]["doc_id"] == new_doc_id
        assert new_asset_key in kg_bob.read_section(new_n_sec, src["sec_id"])
        assert new_asset_key in (kg_bob.nodes_dir / f"{new_n_leg}.md").read_text(encoding="utf-8")

        # #11 图谱与文档 RAG 向量 & BM25（含 BM25-only 节点）立刻可检索
        assert rag_mgr._get_store(2).count(2) == 1
        bm25_sec = rag_mgr._get_sparse(2).search("洛必达", top_k=5)
        bm25_leg = rag_mgr._get_sparse(2).search("极限基础", top_k=5)
        assert any(h["node_id"] == new_n_sec for h in bm25_sec)
        assert any(h["node_id"] == new_n_leg for h in bm25_leg)
        assert kb_mgr._get_vec_store(2).count(2) == 2
        kb_bm25 = kb_mgr._get_sparse(2).search("BM25专用段落", top_k=5)
        assert any(h["node_id"] == new_doc_id for h in kb_bm25)
    finally:
        kg_bob.close()

    # ── 60 秒核心主张闭环：Bob 在副本判分涨掌握度 → Alice 源库完全不受影响 ──
    r_grade = c.post(
        f"/api/v1/quiz/{new_qid}/grade?library_id={new_lid}&user_answer=A",
        headers=bob,
    )
    assert r_grade.status_code == 200
    assert r_grade.json()["correct"] is True

    kg_bob2 = KnowledgeGraph(user_id=2, data_dir=kg_dir, library_id=new_lid)
    kg_alice = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=src["src_lid"])
    try:
        assert kg_bob2.get_node(new_n_sec)["mastery"] > 0
        assert kg_alice.get_node(src["n_sec"])["mastery"] == 85  # Alice 掌握度原封不动
    finally:
        kg_bob2.close()
        kg_alice.close()


def test_fork_self_fork_empty_library_and_rollback_on_failure(fork_env, monkeypatch):
    c = fork_env["client"]
    alice, bob = fork_env["tokens"][1], fork_env["tokens"][2]
    store = fork_env["store"]

    # 1) 空库 Fork：不报错、不凭空建源 kb.db / quiz.db / rag.db
    empty_lib = store.create_library(1, name="空库", subject="测试")
    store.publish_library(empty_lib["id"], 1)
    r_empty = c.post(f"/api/v1/libraries/{empty_lib['id']}/fork", headers=bob)
    assert r_empty.status_code == 201
    assert not (fork_env["kb_mgr"].data_dir / "1" / "kb.db").exists()
    assert not (fork_env["quiz_mgr"].data_dir / "1" / "quiz.db").exists()

    # 2) 自 Fork（src_uid == dst_uid）：成功且不增加 fork_count
    src = _populate_full_source_library(fork_env)
    r_self = c.post(f"/api/v1/libraries/{src['src_lid']}/fork", headers=alice)
    assert r_self.status_code == 201
    assert store.get_raw_library(src["src_lid"])["fork_count"] == 0

    # 3) 中途异常触发全回滚，不留半截残库，不递增 fork_count
    from app.core import library_fork as fork_mod
    before_bob_libs = len(store.list_libraries(2, scope="owned")["items"])

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated disk error mid-fork")

    monkeypatch.setattr(fork_mod, "_copy_rag_indexes", _boom)
    r_fail = c.post(f"/api/v1/libraries/{src['src_lid']}/fork", headers=bob)
    assert r_fail.status_code == 500
    assert "E-LIB-007" in r_fail.json()["detail"]
    assert len(store.list_libraries(2, scope="owned")["items"]) == before_bob_libs
    assert store.get_raw_library(src["src_lid"])["fork_count"] == 0


def test_seed_plaza_libraries_script_dry_run_and_idempotent_apply(tmp_path):
    import sys
    from pathlib import Path
    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import seed_plaza_libraries as seeder

    # dry-run 不创建库
    dry = seeder.seed_plaza(data_root=tmp_path, apply=False)
    assert dry["applied"] is False
    assert len(dry["planned"]) == 3
    assert not (tmp_path / "knowledge" / "knowledge.db").exists()

    # 首次 apply 创建 3 个完整公开示范库，账号不可登录
    res1 = seeder.seed_plaza(data_root=tmp_path, apply=True)
    assert res1["applied"] is True
    assert len(res1["created"]) == 3
    assert len(res1["skipped"]) == 0

    # 验证账号 status='disabled' 且密码哈希锁定，且 verify_password / 登录绝不抛 500
    from app.core.auth import verify_password
    assert verify_password("123456", "!LOCKED!") is False
    kg = KnowledgeGraph(user_id=res1["seed_user_id"], data_dir=tmp_path / "knowledge")
    try:
        u = kg._conn.execute(
            "SELECT username, password_hash, status FROM users WHERE id = ?",
            (res1["seed_user_id"],),
        ).fetchone()
        assert u["username"] == "plaza_official"
        assert u["password_hash"] == "!LOCKED!"
        assert u["status"] == "disabled"
    finally:
        kg.close()

    # 校验示范题选项严格遵循 QuestionOption 规范（value=A/B/C/D，label=正文，answer 命中 value）
    for lib_spec in seeder.SEED_LIBRARIES:
        for qspec in lib_spec["quizzes"]:
            opt_values = [o["value"] for o in qspec["options"]]
            assert qspec["answer"][0] in opt_values
            if qspec["type"] == "single":
                assert opt_values == ["A", "B", "C", "D"]
                assert all(o["label"] != o["value"] for o in qspec["options"])

    # 再次 apply 幂等跳过
    res2 = seeder.seed_plaza(data_root=tmp_path, apply=True)
    assert len(res2["created"]) == 0
    assert len(res2["skipped"]) == 3


def test_seed_plaza_default_data_root_uses_storage_data_root(tmp_path, monkeypatch):
    """回归：不传 --data-root 时使用 storage.DATA_ROOT 与 storage.*_dir()，不再误调 storage.data_root()"""
    import sys
    from pathlib import Path
    from app.core import storage

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import seed_plaza_libraries as seeder

    monkeypatch.setattr(storage, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(storage, "LEGACY_BACKEND_DATA_ROOT", tmp_path / "_no_legacy")
    res = seeder.seed_plaza(apply=False)
    assert res["applied"] is False
    assert Path(res["data_root"]) == tmp_path
    assert len(res["planned"]) == 3

    applied = seeder.seed_plaza(apply=True)
    assert applied["applied"] is True
    assert len(applied["created"]) == 3
    assert (tmp_path / "knowledge" / "knowledge.db").exists()


def test_plaza_official_login_never_returns_500(fork_env, monkeypatch):
    import sqlite3
    from app.api.v1 import auth as auth_api_mod

    c = fork_env["client"]
    kg_dir = fork_env["kg_dir"]
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    try:
        with kg._conn:
            kg._conn.execute(
                "INSERT INTO users (username, password_hash, status, role)"
                " VALUES ('plaza_official', '!LOCKED!', 'disabled', 'system')"
            )
    finally:
        kg.close()

    def _test_db():
        conn = sqlite3.connect(str(kg_dir / "knowledge.db"))
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(auth_api_mod, "_get_db", _test_db)
    monkeypatch.setattr(auth_api_mod, "_decrypt_req_password", lambda p: p)

    r = c.post(
        "/api/v1/auth/login",
        json={"username": "plaza_official", "password": "any-password"},
    )
    assert r.status_code == 401
    assert "E-AUTH-001" in r.json()["detail"]


def test_fork_rate_limit_duplicate_names_and_rollback_preserves_other_libs(fork_env, monkeypatch):
    c = fork_env["client"]
    alice, bob = fork_env["tokens"][1], fork_env["tokens"][2]
    store = fork_env["store"]
    kg_dir = fork_env["kg_dir"]
    kb_mgr = fork_env["kb_mgr"]
    rag_mgr = fork_env["rag_mgr"]

    src = _populate_full_source_library(fork_env)
    src_lid = src["src_lid"]

    # 给 Bob 先建一个已有自有库（带图谱节点 + RAG 索引），验证后续 Fork 回滚绝不误伤它
    bob_own = store.create_library(2, name="Bob原有库", subject="线代")
    kg_bob_own = KnowledgeGraph(user_id=2, data_dir=kg_dir, library_id=bob_own["id"])
    try:
        own_nid = kg_bob_own.create_node_with_content(
            {"id": "bob_own_matrix", "name": "特征值", "subject": "线代", "mastery": 77},
            "# 特征值\n原有笔记不可被回滚误删",
            origin="manual",
        )
    finally:
        kg_bob_own.close()
    rag_mgr._get_store(2).upsert_chunk(2, own_nid, "特征值", "定义", "原有笔记", 0, [0.5, 0.5, 0.0, 0.0])
    rag_mgr._get_sparse(2).upsert_chunk(f"{own_nid}#0", own_nid, 0, 0, "定义", "原有笔记不可被误删", "特征值")

    # 1) Bob 第一次 Fork（未指定名称 → 沿用源名），第二次再 Fork 同源库 → 自动加 (副本) 且 fork_count 仍为 1
    r1 = c.post(f"/api/v1/libraries/{src_lid}/fork", headers=bob)
    assert r1.status_code == 201
    assert r1.json()["library"]["name"] == "高数核心课"
    assert store.get_raw_library(src_lid)["fork_count"] == 1

    r2 = c.post(f"/api/v1/libraries/{src_lid}/fork", headers=bob)
    assert r2.status_code == 201
    assert r2.json()["library"]["name"] == "高数核心课 (副本)"
    assert store.get_raw_library(src_lid)["fork_count"] == 1  # 同用户二次 Fork 不刷榜

    r3 = c.post(f"/api/v1/libraries/{src_lid}/fork", headers=bob)
    assert r3.status_code == 201
    assert r3.json()["library"]["name"] == "高数核心课 (副本 2)"

    # 2) Alice 撤回发布后保留 fork_count 且不影响 Bob 已 Fork 的副本
    r_unpub = c.post(f"/api/v1/libraries/{src_lid}/unpublish", headers=alice)
    assert r_unpub.status_code == 200
    assert r_unpub.json()["fork_count"] == 1
    assert c.get(f"/api/v1/libraries/{r1.json()['library']['id']}", headers=bob).status_code == 200
    # 重新发布以继续测回滚和限流
    c.post(f"/api/v1/libraries/{src_lid}/publish", headers=alice)

    # 3) 中途失败回滚绝不伤害 Bob 原有库的图谱与索引
    from app.core import library_fork as fork_mod
    with monkeypatch.context() as mp:
        mp.setattr(
            fork_mod,
            "_copy_rag_indexes",
            lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        r_fail = c.post(f"/api/v1/libraries/{src_lid}/fork", headers=bob)
        assert r_fail.status_code == 500
        assert "E-LIB-007" in r_fail.json()["detail"]

    kg_check = KnowledgeGraph(user_id=2, data_dir=kg_dir, library_id=bob_own["id"])
    try:
        assert kg_check.get_node(own_nid)["mastery"] == 77
    finally:
        kg_check.close()
    assert any(h["node_id"] == own_nid for h in rag_mgr._get_sparse(2).search("原有笔记", top_k=5))
    assert kb_mgr.data_dir.exists()

    # 4) 限流触发 429 + Retry-After
    from app.api.v1 import libraries as lib_api_mod
    monkeypatch.setattr(
        lib_api_mod, "fork_rate_limiter", RateLimiter(max_requests=1, window_seconds=60)
    )
    r_ok = c.post(f"/api/v1/libraries/{src_lid}/fork", headers=bob)
    assert r_ok.status_code == 201
    r_429 = c.post(f"/api/v1/libraries/{src_lid}/fork", headers=bob)
    assert r_429.status_code == 429
    assert int(r_429.headers.get("Retry-After", "0")) >= 1

