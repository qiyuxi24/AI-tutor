"""TDD 复现与回归测试：覆盖 code-reviewer 对 library-core 发现的 5 Critical + 7 Important + Minor 缺陷。"""
from concurrent.futures import ThreadPoolExecutor
import importlib
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core import auth as auth_mod
from app.core import library_access as access_mod
from app.core import library_migration as mig_mod
from app.core import library_store as store_mod
from app.core.auth import create_access_token
from app.core.kb import graph_generator, import_queue
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_access import resolve_library_access
from app.core.library_migration import ensure_user_libraries
from app.core.library_store import DeleteLastLibraryError, LibraryStore
from app.core.quiz import chat_quiz
from app.core.quiz.quiz_store import QuizManager
from app.main import app


def _seed_user(kg_dir: Path, username: str) -> int:
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    try:
        with kg._conn:
            cur = kg._conn.execute(
                "INSERT INTO users (username, password_hash, status, role)"
                " VALUES (?, 'hash', 'active', 'user')",
                (username,),
            )
            return int(cur.lastrowid)
    finally:
        kg.close()


def _headers(uid: int, library_id: str | None = None) -> dict:
    tok = create_access_token(uid)
    h = {"Authorization": f"Bearer {tok}"}
    if library_id is not None:
        h["X-Library-Id"] = library_id
    return h


@pytest.fixture()
def env(tmp_path, monkeypatch):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    kg_dir.mkdir()
    kb_dir.mkdir()
    quiz_dir.mkdir()

    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    fresh_store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=quiz_mgr)

    monkeypatch.setattr(auth_mod, "_users_db_path", lambda: kg_dir / "knowledge.db")
    monkeypatch.setattr(store_mod, "library_store", fresh_store)
    monkeypatch.setattr(access_mod, "default_library_store", fresh_store)
    monkeypatch.setattr(mig_mod, "default_library_store", fresh_store)

    for mod_name in (
        "app.api.v1.libraries",
        "app.api.v1.knowledge",
        "app.api.v1.kb",
        "app.api.v1.quiz",
        "app.core.kb.graph_generator",
        "app.core.kb.import_queue",
        "app.core.quiz.generator",
        "app.core.quiz.chat_quiz",
    ):
        m = importlib.import_module(mod_name)
        if hasattr(m, "library_store"):
            monkeypatch.setattr(m, "library_store", fresh_store)
        if hasattr(m, "kb_manager"):
            monkeypatch.setattr(m, "kb_manager", kb_mgr)
        if hasattr(m, "quiz_manager"):
            monkeypatch.setattr(m, "quiz_manager", quiz_mgr)

    from app.core.kg import core as kg_core
    real_kg_init = kg_core._KGBase.__init__

    def _patched_kg_init(self, user_id, data_dir=None, library_id=None):
        real_kg_init(self, user_id, data_dir or kg_dir, library_id=library_id)

    monkeypatch.setattr(kg_core._KGBase, "__init__", _patched_kg_init)

    graph_generator._GRAPH_INFLIGHT.clear()
    chat_quiz._INFLIGHT.clear()

    alice_id = _seed_user(kg_dir, "alice_rev")
    bob_id = _seed_user(kg_dir, "bob_rev")
    lib_shared = fresh_store.create_library(alice_id, name="共享库L1", subject="高数", is_default=True)
    lib_private = fresh_store.create_library(alice_id, name="私密库L2", subject="机密学科")
    with fresh_store._connect() as conn:
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, ?, 'editor', ?)",
            (lib_shared["id"], bob_id, alice_id),
        )

    client = TestClient(app)
    yield {
        "tmp_path": tmp_path,
        "kg_dir": kg_dir,
        "kb_mgr": kb_mgr,
        "quiz_mgr": quiz_mgr,
        "store": fresh_store,
        "alice_id": alice_id,
        "bob_id": bob_id,
        "L1": lib_shared["id"],
        "L2": lib_private["id"],
        "client": client,
    }
    graph_generator._GRAPH_INFLIGHT.clear()
    chat_quiz._INFLIGHT.clear()
    for s in list(kb_mgr._stores.values()):
        s.close()
    for s in list(quiz_mgr._stores.values()):
        s.close()


# ── Critical #1: POST /kb/graph/generate 跨库文档泄露防护 ─────────────────

def test_critical_1_generate_graph_rejects_cross_library_node_ids(env, monkeypatch):
    alice_id, bob_id, L1, L2 = env["alice_id"], env["bob_id"], env["L1"], env["L2"]
    store = env["kb_mgr"]._get_store(alice_id)
    doc_l2 = store.add_file(alice_id, "secret.md", None, ".md", "机密公式内容", 12, library_id=L2)

    spawned = []
    monkeypatch.setattr("app.api.v1.kb.runtime.spawn", lambda coro: (coro.close(), spawned.append(True)))

    resp = env["client"].post(
        "/api/v1/kb/graph/generate",
        json={"subject": "高数", "node_ids": [doc_l2]},
        headers=_headers(bob_id, L1),
    )
    assert resp.status_code in (400, 404)
    assert spawned == []

    # 底层 GraphGenerator._resolve_files / _load_book_texts 也要按 library_id 隔离
    gen = graph_generator.GraphGenerator(alice_id)
    files, _ = gen._resolve_files([doc_l2], library_id=L1)
    assert files == []
    assert gen._load_book_texts(alice_id, [doc_l2], library_id=L1) == []


# ── Critical #2: POST /quiz/plan/preview & POST /quiz/generate 跨库泄露防护 ─

def test_critical_2_quiz_plan_preview_and_generate_scoped_to_library(env, monkeypatch):
    alice_id, bob_id, L1, L2 = env["alice_id"], env["bob_id"], env["L1"], env["L2"]
    kg_l2 = KnowledgeGraph(alice_id, data_dir=env["kg_dir"], library_id=L2)
    try:
        nid_l2 = kg_l2.create_node_with_content(
            {"id": "secret_node_l2", "name": "机密定理", "subject": "机密学科"},
            "# 机密定理\n私密推导内容",
            origin="manual",
        )
        kg_l2.create_section(nid_l2, "机密证明", content="绝对不能泄露的机密小节正文" * 10)
    finally:
        kg_l2.close()

    # 1) preview_plan 绝不能返回 L2 的小节信息
    resp = env["client"].post(
        "/api/v1/quiz/plan/preview",
        json={"graph_node_id": nid_l2, "count_mode": "auto"},
        headers=_headers(bob_id, L1),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["section_count"] == 0
    assert body["sections"] == []

    # 2) generate_quiz 的 _search_materials 与 graph_node_id 均不得穿透到 L2
    store = env["kb_mgr"]._get_store(alice_id)
    doc_l2 = store.add_file(alice_id, "secret_l2.md", None, ".md", "只有L2才有的暗语XYZ999", 20, library_id=L2)

    captured_node_ids = []

    async def _fake_kb_search(uid, query, node_ids=None, top_k=5):
        captured_node_ids.append(node_ids)
        return []

    monkeypatch.setattr(env["kb_mgr"], "search", _fake_kb_search)

    async def _fake_generate_quiz(**kwargs):
        from app.core.quiz.generator import _search_materials
        await _search_materials(
            kwargs["user_id"],
            kwargs["subject"],
            kwargs.get("node_id"),
            library_id=kwargs.get("library_id"),
        )
        return {
            "questions": [{
                "id": "q1",
                "type": "single_choice",
                "question": "测试题",
                "options": [{"label": "A", "value": "1"}, {"label": "B", "value": "2"}],
                "answer": ["A"],
                "explanation": "解析",
                "knowledge_point": "默认知识点",
            }],
            "rejected": 0,
            "materials_used": 0,
            "requested": 1,
        }

    monkeypatch.setattr("app.api.v1.quiz.generate_quiz", _fake_generate_quiz)

    # 显式传入 L2 文件 ID 与 L2 图谱节点 ID
    resp_gen = env["client"].post(
        "/api/v1/quiz/generate",
        json={
            "subject": "高数",
            "node_id": doc_l2,
            "graph_node_id": nid_l2,
            "question_count": 1,
        },
        headers=_headers(bob_id, L1),
    )
    assert resp_gen.status_code == 200
    assert captured_node_ids == [[]]
    saved = env["quiz_mgr"]._get_store(alice_id).list_questions(library_id=L1)
    assert len(saved) == 1
    assert saved[0]["knowledge_point"] != nid_l2

    # 未传 node_id 时，也绝不能传 node_ids=None 扫描 owner 全库
    captured_node_ids.clear()
    resp_gen2 = env["client"].post(
        "/api/v1/quiz/generate",
        json={"subject": "高数", "question_count": 1},
        headers=_headers(bob_id, L1),
    )
    assert resp_gen2.status_code == 200
    assert captured_node_ids == [[]]


# ── Critical #3: GET /kb/slides/{asset_key}/{name} 跨库隔离 ──────────────

def test_critical_3_get_slide_scoped_to_library(env):
    alice_id, bob_id, L1, L2 = env["alice_id"], env["bob_id"], env["L1"], env["L2"]
    asset_key = "a" * 32
    store = env["kb_mgr"]._get_store(alice_id)
    store.add_file(alice_id, "讲义.md", None, ".md", "正文", 10, asset_key=asset_key, library_id=L2)
    slide_dir = env["kb_mgr"].slides_dir(alice_id, asset_key)
    slide_dir.mkdir(parents=True, exist_ok=True)
    (slide_dir / "0001.jpg").write_bytes(b"\xff\xd8\xff\xe0fakejpg")

    r_cross = env["client"].get(
        f"/api/v1/kb/slides/{asset_key}/0001.jpg",
        headers=_headers(bob_id, L1),
    )
    assert r_cross.status_code == 404

    r_own = env["client"].get(
        f"/api/v1/kb/slides/{asset_key}/0001.jpg",
        headers=_headers(alice_id, L2),
    )
    assert r_own.status_code == 200


# ── Critical #4: /kb/import/tasks 泄露 & /kb/import/lecture 跨库注入/丢 library_id ─

def test_critical_4_import_tasks_and_lecture_scoped_to_library(env, monkeypatch):
    alice_id, bob_id, L1, L2 = env["alice_id"], env["bob_id"], env["L1"], env["L2"]
    store = env["kb_mgr"]._get_store(alice_id)
    folder_l2 = store.create_folder(alice_id, "私密视频夹", None, library_id=L2)
    store.create_import_task(
        alice_id,
        [("https://www.bilibili.com/video/BV1secret", "机密课")],
        title="机密导入任务",
        library_id=L2,
    )

    r_tasks = env["client"].get(
        "/api/v1/kb/import/tasks",
        headers=_headers(bob_id, L1),
    )
    assert r_tasks.status_code == 200
    assert r_tasks.json()["tasks"] == []

    monkeypatch.setattr("app.api.v1.kb.video_import.require_available", lambda *a, **kw: None)
    monkeypatch.setattr("app.core.kb.import_queue.ensure_worker", lambda uid: None)
    r_inject = env["client"].post(
        "/api/v1/kb/import/lecture",
        json={"url": "https://www.bilibili.com/video/BV1xx411c7mD", "parent_id": folder_l2, "expand": False},
        headers=_headers(bob_id, L1),
    )
    assert r_inject.status_code in (400, 404)

    r_ok = env["client"].post(
        "/api/v1/kb/import/lecture",
        json={"url": "https://www.bilibili.com/video/BV1xx411c7mD", "expand": False},
        headers=_headers(bob_id, L1),
    )
    assert r_ok.status_code == 200
    tasks_l1 = env["client"].get(
        "/api/v1/kb/import/tasks",
        headers=_headers(bob_id, L1),
    ).json()["tasks"]
    assert len(tasks_l1) == 1
    assert tasks_l1[0]["library_id"] == L1

    folder_id = import_queue._item_folder(
        alice_id,
        {"parent_id": None, "library_id": L1},
        {"title": "第一讲", "collection": ""},
        {"title": "第一讲"},
    )
    assert folder_id is not None
    node = store.get_node(folder_id)
    assert node is not None and node["library_id"] == L1


# ── Critical #5: KnowledgeGraph.get_node_ids / POST /knowledge/edge / learning-path ─

def test_critical_5_kg_get_node_ids_edges_and_paths_scoped(env):
    alice_id, bob_id, L1, L2 = env["alice_id"], env["bob_id"], env["L1"], env["L2"]
    kg1 = KnowledgeGraph(alice_id, data_dir=env["kg_dir"], library_id=L1)
    kg2 = KnowledgeGraph(alice_id, data_dir=env["kg_dir"], library_id=L2)
    try:
        n1 = kg1.create_node_with_content({"id": "n_l1", "name": "极限", "subject": "高数"}, "# 极限", origin="manual")
        n2 = kg2.create_node_with_content({"id": "n_l2", "name": "机密", "subject": "机密"}, "# 机密", origin="manual")
        assert kg1.get_node_ids() == [n1]
        assert kg2.get_node_ids() == [n2]
    finally:
        kg1.close()
        kg2.close()

    r_edge = env["client"].post(
        "/api/v1/knowledge/edge",
        json={"from": "n_l1", "to": "n_l2", "relation": "prerequisite"},
        headers=_headers(bob_id, L1),
    )
    assert r_edge.status_code == 400

    r_path = env["client"].get(
        "/api/v1/knowledge/learning-path",
        headers=_headers(alice_id, L1),
    )
    assert r_path.status_code == 200
    data = r_path.json()
    assert "n_l1" in data["ordered_nodes"]
    assert "n_l2" not in data["ordered_nodes"]
    assert "n_l2" not in data["root_nodes"]


# ── Important #6: 并发竞态 ensure_user_libraries & delete_library ────────

def test_important_6_concurrency_ensure_and_delete_library(tmp_path):
    kg_dir = tmp_path / "kg"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    kg_dir.mkdir()
    kb_dir.mkdir()
    quiz_dir.mkdir()
    uid = _seed_user(kg_dir, "concurrent_user")

    store = LibraryStore(
        knowledge_dir=kg_dir,
        kb_manager=KbManager(data_dir=kb_dir),
        quiz_manager=QuizManager(data_dir=quiz_dir),
    )

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(ensure_user_libraries, uid, store=store) for _ in range(4)]
        for f in futs:
            f.result()
    libs = store.list_libraries(uid)["items"]
    assert len(libs) == 1

    lib2 = store.create_library(uid, name="第二库")
    lib1_id, lib2_id = libs[0]["id"], lib2["id"]

    def _try_del(lid: str):
        try:
            store.delete_library(lid, uid)
            return "deleted"
        except DeleteLastLibraryError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        res = list(pool.map(_try_del, [lib1_id, lib2_id]))
    assert sorted(res) == ["blocked", "deleted"]
    assert len(store.list_libraries(uid)["items"]) == 1


# ── Important #7: _migrate_kb_nodes 混合父目录 + 悬空/环 + import_tasks 回填 ─

def test_important_7_migration_mixed_existing_child_cycle_and_import_tasks(tmp_path):
    kg_dir = tmp_path / "kg"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    kg_dir.mkdir()
    kb_dir.mkdir()
    quiz_dir.mkdir()
    uid = _seed_user(kg_dir, "mig_edge_user")
    kb_mgr = KbManager(data_dir=kb_dir)
    store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=QuizManager(data_dir=quiz_dir))

    lib_math = store.create_library(uid, name="高数", subject="高数")
    lib_def = store.create_library(uid, name="默认知识库", is_default=True)

    kb_store = kb_mgr._get_store(uid)
    mixed_folder = kb_store.create_folder(uid, "混合旧目录", None, library_id="")
    with kb_store._conn:
        cur = kb_store._conn.execute(
            "INSERT INTO nodes (parent_id, name, type, user_id, library_id)"
            " VALUES (?, '已归库文件.md', 'file', ?, ?)",
            (mixed_folder, uid, lib_math["id"]),
        )
        existing_child = int(cur.lastrowid)
        kb_store._conn.execute(
            "INSERT INTO nodes (parent_id, name, type, user_id, library_id)"
            " VALUES (?, '游离文件.md', 'file', ?, '')",
            (mixed_folder, uid),
        )
        cur_d = kb_store._conn.execute(
            "INSERT INTO nodes (parent_id, name, type, user_id, library_id)"
            " VALUES (999999, '悬空文件.md', 'file', ?, '')",
            (uid,),
        )
        dangling_id = int(cur_d.lastrowid)
        cur_c1 = kb_store._conn.execute(
            "INSERT INTO nodes (parent_id, name, type, user_id, library_id)"
            " VALUES (NULL, '环A', 'folder', ?, '')",
            (uid,),
        )
        c1 = int(cur_c1.lastrowid)
        cur_c2 = kb_store._conn.execute(
            "INSERT INTO nodes (parent_id, name, type, user_id, library_id)"
            " VALUES (?, '环B', 'folder', ?, '')",
            (c1, uid),
        )
        c2 = int(cur_c2.lastrowid)
        kb_store._conn.execute("UPDATE nodes SET parent_id = ? WHERE id = ?", (c2, c1))

    task_id = kb_store.create_import_task(uid, [("https://b23.tv/x", "老任务")], title="老任务", library_id="")

    ensure_user_libraries(uid, store=store)

    ex_row = kb_store.get_node(existing_child)
    assert ex_row["library_id"] == lib_math["id"]
    assert ex_row["parent_id"] is None

    d_row = kb_store.get_node(dangling_id)
    assert d_row["parent_id"] is None
    assert d_row["library_id"] == lib_def["id"]

    assert kb_store.get_node(c1)["library_id"] == lib_def["id"]
    assert kb_store.get_node(c2)["library_id"] == lib_def["id"]
    # 孤立环入口节点必须已被提升到根，彻底断开环路
    assert kb_store.get_node(c1)["parent_id"] is None or kb_store.get_node(c2)["parent_id"] is None

    t_row = kb_store._conn.execute(
        "SELECT library_id FROM import_tasks WHERE id = ?", (task_id,)
    ).fetchone()
    assert t_row["library_id"] == lib_def["id"]


# ── Important #8: delete_library_docs 清理空库下的 import_tasks / import_items ─

def test_important_8_delete_library_cleans_import_tasks_even_without_nodes(env):
    alice_id, L2 = env["alice_id"], env["L2"]
    store = env["kb_mgr"]._get_store(alice_id)
    task_id = store.create_import_task(
        alice_id, [("https://b23.tv/abc", "待导入")], title="待删任务", library_id=L2
    )
    env["store"].delete_library(L2, alice_id)

    t_count = store._conn.execute(
        "SELECT COUNT(*) FROM import_tasks WHERE id = ?", (task_id,)
    ).fetchone()[0]
    i_count = store._conn.execute(
        "SELECT COUNT(*) FROM import_items WHERE task_id = ?", (task_id,)
    ).fetchone()[0]
    assert t_count == 0
    assert i_count == 0


# ── Important #9: 小节出题透传 library_id ────────────────────────────────

@pytest.mark.asyncio
async def test_important_9_section_quiz_preserves_library_id(env, monkeypatch):
    alice_id, bob_id, L1 = env["alice_id"], env["bob_id"], env["L1"]
    kg = KnowledgeGraph(alice_id, data_dir=env["kg_dir"], library_id=L1)
    try:
        nid = kg.create_node_with_content({"id": "sec_node", "name": "导数", "subject": "高数"}, "# 导数", origin="manual")
        sid = kg.create_section(nid, "定义", content="导数的定义是差商的极限。" * 5)
    finally:
        kg.close()

    captured = {}

    def _fake_start(uid, *, node_id, section_id="", count=1, library_id=None):
        captured["uid"] = uid
        captured["node_id"] = node_id
        captured["section_id"] = section_id
        captured["library_id"] = library_id
        return True

    monkeypatch.setattr("app.core.quiz.chat_quiz.start_background_generation", _fake_start)
    # collab-locks-lineage 业务规则 #5：非 owner（含 editor）不可触发后台小节出题，防污染 owner 学习态与计费
    r_editor = env["client"].post(
        f"/api/v1/knowledge/node/{nid}/section/{sid}/quiz",
        headers=_headers(bob_id, L1),
    )
    assert r_editor.status_code == 403
    assert "E-LIB-004" in r_editor.json()["detail"]

    r = env["client"].post(
        f"/api/v1/knowledge/node/{nid}/section/{sid}/quiz",
        headers=_headers(alice_id, L1),
    )
    assert r.status_code == 200
    assert captured["library_id"] == L1

    async def _fake_gen(**kwargs):
        return {
            "questions": [{
                "id": "q1",
                "type": "single_choice",
                "question": "导数定义是什么？",
                "options": [{"label": "A", "value": "极限"}, {"label": "B", "value": "求和"}],
                "answer": ["A"],
                "explanation": "略",
            }],
            "materials_used": 1,
        }

    monkeypatch.setattr("app.core.quiz.generator.generate_quiz", _fake_gen)
    await chat_quiz.generate_and_publish(alice_id, node_id=nid, section_id=sid, library_id=L1)

    r_list = env["client"].get(
        f"/api/v1/knowledge/node/{nid}/quizzes",
        headers=_headers(bob_id, L1),
    )
    assert r_list.status_code == 200
    assert len(r_list.json()["quizzes"]) == 1


# ── Important #10: _GRAPH_INFLIGHT 跨库状态与锁隔离 ──────────────────────

def test_important_10_graph_status_and_lock_scoped_per_library(env):
    alice_id, bob_id, L1, L2 = env["alice_id"], env["bob_id"], env["L1"], env["L2"]
    assert graph_generator.try_begin_graph_build(alice_id, "机密课题", library_id=L2)

    r_l1 = env["client"].get("/api/v1/kb/graph/status", headers=_headers(bob_id, L1))
    assert r_l1.status_code == 200
    assert r_l1.json()["building"] is False
    assert r_l1.json()["subject"] == ""

    # L2 建图不得阻塞 L1 的学科改名（不会返回 409）
    kg1 = KnowledgeGraph(alice_id, data_dir=env["kg_dir"], library_id=L1)
    try:
        kg1.create_node_with_content({"id": "n_r1", "name": "泰勒公式", "subject": "高数"}, "# 泰勒", origin="manual")
    finally:
        kg1.close()
    r_rename = env["client"].patch(
        "/api/v1/knowledge/subject",
        json={"old_name": "高数", "new_name": "高等数学"},
        headers=_headers(bob_id, L1),
    )
    assert r_rename.status_code == 200

    assert graph_generator.try_begin_graph_build(alice_id, "高数", library_id=L1)
    assert not graph_generator.try_begin_graph_build(alice_id, "高数", library_id=L1)

    graph_generator.end_graph_build(alice_id, library_id=L1)
    graph_generator.end_graph_build(alice_id, library_id=L2)


# ── Important #11: inspect_graph_quality.py 不跨库判重 ───────────────────

def test_important_11_inspect_graph_quality_groups_by_library():
    import sys
    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import inspect_graph_quality as igq

    nodes = [
        {"id": "a1", "user_id": 1, "subject": "高数", "library_id": "lib_1", "name": "极限"},
        {"id": "a2", "user_id": 1, "subject": "高数", "library_id": "lib_2", "name": "极限"},
        {"id": "b1", "user_id": 1, "subject": "高数", "library_id": "lib_1", "name": "微积分基本定理"},
        {"id": "b2", "user_id": 1, "subject": "高数", "library_id": "lib_2", "name": "微积分基本定理应用"},
    ]
    assert igq.dupe_groups(nodes) == []
    assert igq.fuzzy_pairs(nodes) == []


# ── Important #12: POST /knowledge/node 禁止非 owner 写入非零 mastery ────

def test_important_12_create_node_blocks_non_owner_mastery(env):
    bob_id, L1 = env["bob_id"], env["L1"]
    resp = env["client"].post(
        "/api/v1/knowledge/node",
        json={"name": "篡改掌握度", "mastery": 90, "tags": ["高数"]},
        headers=_headers(bob_id, L1),
    )
    assert resp.status_code == 403
    assert "E-LIB-004" in resp.json()["detail"]


# ── Minor 安全项: 父目录存在性 oracle 消除 + required=True 拒空白 library_id ─

def test_minor_parent_oracle_and_required_whitespace_library_id(env):
    alice_id, bob_id, L1, L2 = env["alice_id"], env["bob_id"], env["L1"], env["L2"]
    store = env["kb_mgr"]._get_store(alice_id)
    folder_l2 = store.create_folder(alice_id, "私有夹", None, library_id=L2)

    r_l2 = env["client"].post(
        "/api/v1/kb/folder",
        json={"name": "探测", "parent_id": folder_l2},
        headers=_headers(bob_id, L1),
    )
    r_missing = env["client"].post(
        "/api/v1/kb/folder",
        json={"name": "探测", "parent_id": 999999},
        headers=_headers(bob_id, L1),
    )
    assert r_l2.status_code == 400
    assert r_l2.json()["detail"] == r_missing.json()["detail"]

    with pytest.raises(HTTPException) as exc:
        resolve_library_access(
            actor_id=alice_id,
            library_id="   ",
            action="read",
            required=True,
            store=env["store"],
        )
    assert exc.value.status_code == 404


def test_merge_ai_suggestion_edge_in_scope_and_cross_library(env):
    alice_id, L1, L2 = env["alice_id"], env["L1"], env["L2"]
    kg1 = KnowledgeGraph(alice_id, data_dir=env["kg_dir"], library_id=L1)
    kg2 = KnowledgeGraph(alice_id, data_dir=env["kg_dir"], library_id=L2)
    try:
        kg1.create_node_with_content({"id": "e1a", "name": "A1", "subject": "高数"}, "# A1", origin="manual")
        kg1.create_node_with_content({"id": "e1b", "name": "B1", "subject": "高数"}, "# B1", origin="manual")
        kg1.add_edge({"from": "e1a", "to": "e1b", "relation": "related", "added_by": "ai"}, caller="ai")

        kg2.create_node_with_content({"id": "e2a", "name": "A2", "subject": "线代"}, "# A2", origin="manual")
        kg2.create_node_with_content({"id": "e2b", "name": "B2", "subject": "线代"}, "# B2", origin="manual")
        kg2.add_edge({"from": "e2a", "to": "e2b", "relation": "related", "added_by": "ai"}, caller="ai")

        # L1 采纳 L2 的 AI 边建议必须失败
        with pytest.raises(ValueError):
            kg1.merge_ai_suggestion("edge", "e2a_e2b", approved=True)

        # L1 采纳本库 AI 边建议正常成功（无 TypeError）
        kg1.merge_ai_suggestion("edge", "e1a_e1b", approved=True)
        approved_edge = next(e for e in kg1.edges if e["from_node"] == "e1a" and e["to_node"] == "e1b")
        assert approved_edge["added_by"] == "human"
    finally:
        kg1.close()
        kg2.close()
