"""plaza-fork TDD 测试：发布/撤回、广场筛选分页、脱敏只读预览及非所有者 /knowledge/* 脱敏。"""
import importlib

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
from app.main import app


@pytest.fixture
def plaza_env(tmp_path, monkeypatch):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"

    kg_init = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg_init._conn:
        for uid, uname in ((1, "alice"), (2, "bob"), (3, "carol")):
            kg_init._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (?, ?, 'h')",
                (uid, uname),
            )
    kg_init.close()

    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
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

    from app.core.kg import core as kg_core
    real_kg_init = kg_core._KGBase.__init__

    def _patched_kg_init(self, user_id, data_dir=None, library_id=None):
        real_kg_init(self, user_id, data_dir or kg_dir, library_id=library_id)

    monkeypatch.setattr(kg_core._KGBase, "__init__", _patched_kg_init)

    client = TestClient(app)
    tokens = {
        1: {"Authorization": f"Bearer {create_access_token(1)}"},
        2: {"Authorization": f"Bearer {create_access_token(2)}"},
        3: {"Authorization": f"Bearer {create_access_token(3)}"},
    }
    yield {
        "client": client,
        "tokens": tokens,
        "store": fresh_store,
        "kg_dir": kg_dir,
        "kb_mgr": kb_mgr,
        "quiz_mgr": quiz_mgr,
    }
    for s in list(kb_mgr._stores.values()):
        s.close()
    for s in list(quiz_mgr._stores.values()):
        s.close()


def test_publish_unpublish_permissions_and_idempotent_published_at(plaza_env):
    c = plaza_env["client"]
    alice, bob, carol = plaza_env["tokens"][1], plaza_env["tokens"][2], plaza_env["tokens"][3]
    store = plaza_env["store"]

    lib = store.create_library(1, name="高等数学上", subject="高等数学", description="初版")
    lid = lib["id"]
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1), (?, 3, 'viewer', 1)",
            (lid, lid),
        )

    # 非 owner 禁止 publish/unpublish
    for tok in (bob, carol):
        r = c.post(f"/api/v1/libraries/{lid}/publish", headers=tok)
        assert r.status_code == 403
        assert "E-LIB-003" in r.json()["detail"]

    # owner 发布，顺带更新 description/subject
    r_pub = c.post(
        f"/api/v1/libraries/{lid}/publish",
        json={"description": "完整期末复习版", "subject": "高等数学"},
        headers=alice,
    )
    assert r_pub.status_code == 200
    d1 = r_pub.json()
    assert d1["visibility"] == "public"
    assert d1["description"] == "完整期末复习版"
    assert d1["my_role"] == "owner"
    assert "question_count" in d1
    first_pub_at = d1["published_at"]
    assert first_pub_at and first_pub_at.endswith("Z")

    # 幂等再发布：更新简介但保留原 published_at（防刷 recent 榜）
    r_pub2 = c.post(
        f"/api/v1/libraries/{lid}/publish",
        json={"description": "微调简介"},
        headers=alice,
    )
    assert r_pub2.status_code == 200
    assert r_pub2.json()["published_at"] == first_pub_at
    assert r_pub2.json()["description"] == "微调简介"

    # 撤回为私有
    r_unpub = c.post(f"/api/v1/libraries/{lid}/unpublish", headers=alice)
    assert r_unpub.status_code == 200
    assert r_unpub.json()["visibility"] == "private"


def test_plaza_list_search_like_escape_subjects_and_already_forked(plaza_env):
    c = plaza_env["client"]
    alice, bob = plaza_env["tokens"][1], plaza_env["tokens"][2]
    store = plaza_env["store"]

    l_math = store.create_library(1, name="高数100%冲刺", subject="高等数学", description="含极限与导数")
    l_ds = store.create_library(1, name="数据结构精讲", subject="数据结构", description="二叉树与图")
    l_priv = store.create_library(1, name="私密草稿", subject="高等数学", description="不公开")

    c.post(f"/api/v1/libraries/{l_math['id']}/publish", headers=alice)
    c.post(f"/api/v1/libraries/{l_ds['id']}/publish", headers=alice)
    with store._connect() as conn:
        conn.execute("UPDATE libraries SET fork_count = 10 WHERE id = ?", (l_ds["id"],))
        conn.execute("UPDATE libraries SET fork_count = 3 WHERE id = ?", (l_math["id"],))

    # Bob 已有一个 forked_from = l_ds 的副本
    bob_fork = store.create_library(
        2, name="我的数据结构副本", subject="数据结构",
        forked_from=l_ds["id"], forked_from_name=l_ds["name"], forked_from_owner="alice",
    )

    # 1) 默认按 popular 排序，不包含私有库，带 question_count / my_role / already_forked_library_id
    r_list = c.get("/api/v1/plaza", headers=bob)
    assert r_list.status_code == 200
    body = r_list.json()
    assert body["pagination"]["total_items"] == 2
    ids = [it["id"] for it in body["items"]]
    assert ids == [l_ds["id"], l_math["id"]]
    assert l_priv["id"] not in ids
    assert body["items"][0]["already_forked_library_id"] == bob_fork["id"]
    assert body["items"][0]["my_role"] == "public_viewer"
    assert "question_count" in body["items"][0]
    assert body["items"][1]["already_forked_library_id"] is None

    # 2) SQL LIKE 通配符转义：`q=%` 只应匹配名字含字面 `%` 的 l_math，不应匹配全部库
    r_like = c.get("/api/v1/plaza", params={"q": "%"}, headers=bob)
    assert r_like.status_code == 200
    assert [it["id"] for it in r_like.json()["items"]] == [l_math["id"]]

    # 3) 按 subject 筛选
    r_subj = c.get("/api/v1/plaza", params={"subject": "高等数学"}, headers=bob)
    assert [it["id"] for it in r_subj.json()["items"]] == [l_math["id"]]

    # 4) /plaza/subjects
    r_subjs = c.get("/api/v1/plaza/subjects", headers=bob)
    assert r_subjs.status_code == 200
    assert r_subjs.json()["subjects"] == [
        {"subject": "数据结构", "count": 1},
        {"subject": "高等数学", "count": 1},
    ]


def test_plaza_detail_and_direct_knowledge_endpoints_sanitize_author_mastery(plaza_env):
    c = plaza_env["client"]
    alice, bob = plaza_env["tokens"][1], plaza_env["tokens"][2]
    store = plaza_env["store"]
    kg_dir = plaza_env["kg_dir"]
    kb_mgr = plaza_env["kb_mgr"]
    quiz_mgr = plaza_env["quiz_mgr"]

    lib_pub = store.create_library(1, name="公开高数库", subject="高等数学")
    lib_priv = store.create_library(1, name="私有库", subject="高等数学")
    lid = lib_pub["id"]
    c.post(f"/api/v1/libraries/{lid}/publish", headers=alice)

    # Alice 建高掌握度小节化节点 + 边 + 文档 + 带作答的题目
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lid)
    try:
        n1 = kg.create_node_with_content(
            {"id": "n_lim", "name": "极限", "subject": "高等数学", "mastery": 90}, "# 极限"
        )
        n2 = kg.create_node_with_content(
            {"id": "n_der", "name": "导数", "subject": "高等数学", "mastery": 80}, "# 导数"
        )
        sid = kg.create_section(n1, "定义", content="极限的严格定义正文")
        kg.set_section_learn(n1, sid, mark="understood", mark_by="user", read=True, passed=True)
        kg.add_edge({"from": n1, "to": n2, "relation": "prerequisite", "label": "前置"}, caller="human")
    finally:
        kg.close()

    kb_store = kb_mgr._get_store(1)
    folder = kb_store.create_folder(1, "第1章", None, library_id=lid)
    kb_store.add_file(1, "极限讲义.md", folder, ".md", "极限讲义内容", library_id=lid)

    q_store = quiz_mgr._get_store(1)
    qid = q_store.save_questions(
        [{
            "id": "q1",
            "type": "single",
            "question": "lim(sin x / x) 当 x->0 等于?",
            "options": [{"label": "A", "value": "1"}, {"label": "B", "value": "0"}],
            "answer": ["A"],
            "analysis": "重要极限解析",
            "knowledge_point": n1,
        }],
        subject="高等数学",
        difficulty="medium",
        library_id=lid,
    )[0]
    q_store.record_attempt(qid, "A", 10, 10, True, "答对了")

    # 1) 私有库预览返回 404 [E-LIB-001]
    r_priv = c.get(f"/api/v1/plaza/{lib_priv['id']}", headers=bob)
    assert r_priv.status_code == 404
    assert "E-LIB-001" in r_priv.json()["detail"]

    # 2) 公开库广场预览：严格脱敏且字段对齐真实 schema
    r_det = c.get(f"/api/v1/plaza/{lid}", headers=bob)
    assert r_det.status_code == 200
    det = r_det.json()
    assert det["library"]["question_count"] == 1
    assert det["library"]["my_role"] == "public_viewer"
    assert all(n["mastery"] == 0 for n in det["graph"]["nodes"])
    assert det["graph"]["edges"][0]["from_node"] == n1
    assert det["graph"]["edges"][0]["to_node"] == n2
    assert len(det["kb_tree"]) == 1
    assert len(det["sample_quizzes"]) == 1
    sq = det["sample_quizzes"][0]
    assert isinstance(sq["id"], int)
    assert sq["type"] == "single"
    assert sq["question"] == "lim(sin x / x) 当 x->0 等于?"
    assert sq["difficulty"] == "medium"
    assert "answer" not in sq
    assert "analysis" not in sq
    assert "attempts" not in sq

    # 3) 非所有者直调 /knowledge/graph, /knowledge/node/{id}, /knowledge/stats 也必须脱敏
    r_g = c.get(f"/api/v1/knowledge/graph?library_id={lid}", headers=bob)
    assert r_g.status_code == 200
    assert all(n["mastery"] == 0 for n in r_g.json()["nodes"])

    r_n = c.get(f"/api/v1/knowledge/node/{n1}?library_id={lid}", headers=bob)
    assert r_n.status_code == 200
    nd = r_n.json()
    assert nd["mastery"] == 0
    assert nd["sections"][0]["learn"]["passed"] is False
    assert nd["sections"][0]["learn"]["mark"] == "unknown"
    assert nd["learn_progress"]["passed"] == 0

    r_st = c.get(f"/api/v1/knowledge/stats?library_id={lid}", headers=bob)
    assert r_st.status_code == 200
    st = r_st.json()
    assert st["total_nodes"] == 2
    assert st["overall"]["mastery_avg"] == 0.0
    assert st["overall"]["mastered_count"] == 0
    assert st["by_subject"][0]["subject"] == "高等数学"
    assert st["by_subject"][0]["node_count"] == 2
    assert st["by_subject"][0]["mastery_avg"] == 0.0

    # Alice 自己仍看到真实掌握度
    r_st_own = c.get(f"/api/v1/knowledge/stats?library_id={lid}", headers=alice)
    assert r_st_own.status_code == 200
    assert r_st_own.json()["overall"]["mastered_count"] == 2

    # 4) 补全所有只读端点脱敏覆盖：/knowledge/export, /knowledge/boards, /knowledge/nodes, /knowledge/node/{id}/quizzes
    r_exp_bob = c.get(f"/api/v1/knowledge/export?library_id={lid}", headers=bob)
    assert r_exp_bob.status_code == 200
    exp_text = r_exp_bob.text
    assert "掌握度: 90/" not in exp_text
    assert "掌握度: 80/" not in exp_text
    assert "掌握度: 0/未学" in exp_text

    r_boards = c.get(f"/api/v1/knowledge/boards?subject=高等数学&library_id={lid}", headers=bob)
    assert r_boards.status_code == 200
    assert all(b.get("mastered_count", 0) == 0 and b.get("mastery_avg", 0) == 0 for b in r_boards.json()["boards"])

    r_nodes_q = c.get(f"/api/v1/knowledge/nodes?library_id={lid}", headers=bob)
    assert r_nodes_q.status_code == 200
    assert all(n["mastery"] == 0 for n in r_nodes_q.json()["nodes"])

    r_nq = c.get(f"/api/v1/knowledge/node/{n1}/quizzes?library_id={lid}", headers=bob)
    assert r_nq.status_code == 200
    assert all(q["wrong"] is False for q in r_nq.json()["quizzes"])
