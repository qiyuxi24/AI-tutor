"""library-core Task 5–6: /api/v1/libraries CRUD 与统一权限接入端到端 API 测试（TDD）。"""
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
def isolated_lib_env(tmp_path, monkeypatch):
    """隔离 knowledge.db / kb / quiz / auth._users_db_path，零污染开发库。"""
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
    # 若路由模块已导入，同步替换路由层引用
    import importlib
    for mod_name in ("app.api.v1.libraries", "app.api.v1.knowledge", "app.api.v1.kb", "app.api.v1.quiz"):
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

    # 同时隔离默认 KnowledgeGraph data_dir（不带 data_dir 构造时落到 tmp_path/knowledge）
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
    return {
        "client": client,
        "tokens": tokens,
        "store": fresh_store,
        "kg_dir": kg_dir,
        "kb_mgr": kb_mgr,
        "quiz_mgr": quiz_mgr,
    }


def test_libraries_crud_pagination_and_permissions(isolated_lib_env):
    c = isolated_lib_env["client"]
    alice = isolated_lib_env["tokens"][1]
    bob = isolated_lib_env["tokens"][2]
    carol = isolated_lib_env["tokens"][3]
    store = isolated_lib_env["store"]

    # 1. 首次列表自动触发迁移并创建默认知识库
    r = c.get("/api/v1/libraries", headers=alice)
    assert r.status_code == 200
    body = r.json()
    assert len(body["items"]) == 1
    default_id = body["default_library_id"]
    assert body["items"][0]["id"] == default_id
    assert body["items"][0]["name"] == "默认知识库"
    assert body["pagination"] == {"page": 1, "page_size": 20, "total_items": 1, "total_pages": 1}

    # 2. 新建两个同 subject 库（subject 只是分类标签，不冲突）
    r1 = c.post(
        "/api/v1/libraries",
        json={"name": "高数上·我的笔记", "subject": "高等数学", "description": "自用"},
        headers=alice,
    )
    assert r1.status_code == 201
    lib1 = r1.json()
    assert lib1["visibility"] == "private"
    assert lib1["owner_id"] == 1
    assert lib1["owner_username"] == "alice"
    assert lib1["my_role"] == "owner"

    r2 = c.post(
        "/api/v1/libraries",
        json={"name": "高数上·刷题集", "subject": "高等数学"},
        headers=alice,
    )
    assert r2.status_code == 201
    lib2 = r2.json()

    # 3. 筛选 + 分页
    r_filt = c.get("/api/v1/libraries?subject=高等数学&page=1&page_size=1", headers=alice)
    assert r_filt.status_code == 200
    assert len(r_filt.json()["items"]) == 1
    assert r_filt.json()["pagination"]["total_items"] == 2
    assert r_filt.json()["pagination"]["total_pages"] == 2

    # 4. 权限校验：私密库陌生人读被拒 403 [E-LIB-002]
    r_denied = c.get(f"/api/v1/libraries/{lib1['id']}", headers=carol)
    assert r_denied.status_code == 403
    assert "E-LIB-002" in r_denied.json()["detail"]

    # 将 bob 设为 lib1 的 editor，bob 可在 scope=shared 中看到并 GET，但不可 PATCH / DELETE
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1)",
            (lib1["id"],),
        )
    r_shared = c.get("/api/v1/libraries?scope=shared", headers=bob)
    assert r_shared.status_code == 200
    assert [it["id"] for it in r_shared.json()["items"]] == [lib1["id"]]
    assert r_shared.json()["items"][0]["my_role"] == "editor"

    r_bob_patch = c.patch(
        f"/api/v1/libraries/{lib1['id']}", json={"name": "篡改名"}, headers=bob
    )
    assert r_bob_patch.status_code == 403
    assert "E-LIB-003" in r_bob_patch.json()["detail"]

    r_bob_del = c.delete(f"/api/v1/libraries/{lib1['id']}", headers=bob)
    assert r_bob_del.status_code == 403
    assert "E-LIB-003" in r_bob_del.json()["detail"]

    # 5. 所有者部分更新 & 空更新 422
    assert c.patch(f"/api/v1/libraries/{lib1['id']}", json={}, headers=alice).status_code == 422
    r_upd = c.patch(
        f"/api/v1/libraries/{lib1['id']}",
        json={"description": "已更新描述"},
        headers=alice,
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["name"] == "高数上·我的笔记"
    assert r_upd.json()["description"] == "已更新描述"

    # 6. 删除非最后库成功，尝试删最后一个库返回 400 [E-LIB-005]
    assert c.delete(f"/api/v1/libraries/{lib1['id']}", headers=alice).status_code == 200
    assert c.delete(f"/api/v1/libraries/{lib2['id']}", headers=alice).status_code == 200
    r_last = c.delete(f"/api/v1/libraries/{default_id}", headers=alice)
    assert r_last.status_code == 400
    assert "E-LIB-005" in r_last.json()["detail"]


def test_knowledge_routes_unified_library_access_and_cross_lib_isolation(isolated_lib_env):
    c = isolated_lib_env["client"]
    alice = isolated_lib_env["tokens"][1]
    bob = isolated_lib_env["tokens"][2]
    carol = isolated_lib_env["tokens"][3]
    store = isolated_lib_env["store"]

    lib_shared = store.create_library(user_id=1, name="高数共写库", subject="高等数学")["id"]
    lib_priv = store.create_library(user_id=1, name="私有库", subject="线代")["id"]
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1), (?, 3, 'viewer', 1)",
            (lib_shared, lib_shared),
        )

    # Alice 在两个库各自建节点
    r_a1 = c.post(
        f"/api/v1/knowledge/node?library_id={lib_shared}",
        json={"name": "极限", "subject": "高等数学", "content": "极限定义"},
        headers=alice,
    )
    assert r_a1.status_code == 200
    n_pub = r_a1.json()["node"]["id"]

    r_a2 = c.post(
        f"/api/v1/knowledge/node?library_id={lib_priv}",
        json={"name": "矩阵", "subject": "线代", "content": "矩阵定义"},
        headers=alice,
    )
    assert r_a2.status_code == 200
    n_priv = r_a2.json()["node"]["id"]

    # Bob(editor) 读共享库：只见 n_pub，不见 n_priv；用 X-Library-Id 头同样生效
    r_bg = c.get(
        "/api/v1/knowledge/graph",
        headers={**bob, "X-Library-Id": lib_shared},
    )
    assert r_bg.status_code == 200
    assert {n["id"] for n in r_bg.json()["nodes"]} == {n_pub}

    # Bob(editor) 可在共享库建节点，落入 Alice 存储与 lib_shared
    r_bn = c.post(
        f"/api/v1/knowledge/node?library_id={lib_shared}",
        json={"name": "连续", "subject": "高等数学", "content": "连续定义"},
        headers=bob,
    )
    assert r_bn.status_code == 200
    n_bob = r_bn.json()["node"]["id"]
    assert {
        n["id"]
        for n in c.get(f"/api/v1/knowledge/graph?library_id={lib_shared}", headers=alice).json()["nodes"]
    } == {n_pub, n_bob}

    # 防越库穿透：Bob 带 lib_shared 查 Alice 私有库节点 n_priv 必须 404
    assert c.get(f"/api/v1/knowledge/node/{n_priv}?library_id={lib_shared}", headers=bob).status_code == 404

    # Carol(viewer) 可读但不可写
    assert c.get(f"/api/v1/knowledge/graph?library_id={lib_shared}", headers=carol).status_code == 200
    r_cw = c.post(
        f"/api/v1/knowledge/node?library_id={lib_shared}",
        json={"name": "非法写入", "subject": "高等数学"},
        headers=carol,
    )
    assert r_cw.status_code == 403
    assert "E-LIB-003" in r_cw.json()["detail"]

    # Bob(editor) 不可调 study 动作（小节学习标记 / learning-path）→ 403 [E-LIB-004]
    r_learn = c.put(
        f"/api/v1/knowledge/node/{n_pub}/section/sec1/learn?library_id={lib_shared}",
        json={"read": True},
        headers=bob,
    )
    assert r_learn.status_code == 403
    assert "E-LIB-004" in r_learn.json()["detail"]

    r_lp = c.get(f"/api/v1/knowledge/learning-path?library_id={lib_shared}", headers=bob)
    assert r_lp.status_code == 403
    assert "E-LIB-004" in r_lp.json()["detail"]

    # GET /knowledge/stats 放宽为 read（供图谱学科侧栏渲染），但非所有者掌握度指标归零
    r_stats = c.get(f"/api/v1/knowledge/stats?library_id={lib_shared}", headers=bob)
    assert r_stats.status_code == 200
    assert r_stats.json()["overall"]["mastery_avg"] == 0.0
    assert r_stats.json()["overall"]["mastered_count"] == 0


def test_kb_routes_unified_library_access_and_move_library(isolated_lib_env):
    c = isolated_lib_env["client"]
    alice = isolated_lib_env["tokens"][1]
    bob = isolated_lib_env["tokens"][2]
    carol = isolated_lib_env["tokens"][3]
    store = isolated_lib_env["store"]
    kb_mgr = isolated_lib_env["kb_mgr"]

    lib_a = store.create_library(user_id=1, name="资料库A")["id"]
    lib_b = store.create_library(user_id=1, name="资料库B")["id"]
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1), (?, 3, 'viewer', 1)",
            (lib_a, lib_a),
        )

    # Bob(editor) 建文件夹落入 Alice 的 lib_a
    r_f = c.post(
        f"/api/v1/kb/folder?library_id={lib_a}",
        json={"name": "第一章"},
        headers=bob,
    )
    assert r_f.status_code == 200
    folder_id = r_f.json()["folder_id"]

    # Alice 在 lib_a / lib_b 各加一份文件
    f_a = kb_mgr._get_store(1).add_file(1, "a.md", folder_id, ".md", "A库正文", library_id=lib_a)
    f_b = kb_mgr._get_store(1).add_file(1, "b.md", None, ".md", "B库正文", library_id=lib_b)

    # Bob 看 lib_a 目录树，只见 lib_a；用 lib_a 读 lib_b 的 f_b 必须 404
    r_tree = c.get(f"/api/v1/kb/tree?library_id={lib_a}", headers=bob)
    assert r_tree.status_code == 200
    assert [n["id"] for n in r_tree.json()["tree"]] == [folder_id]
    assert c.get(f"/api/v1/kb/node/{f_b}/text?library_id={lib_a}", headers=bob).status_code == 404
    assert c.get(f"/api/v1/kb/node/{f_a}/text?library_id={lib_a}", headers=bob).status_code == 200

    # Carol(viewer) 建目录 403 [E-LIB-003]
    r_cv = c.post(f"/api/v1/kb/folder?library_id={lib_a}", json={"name": "越权"}, headers=carol)
    assert r_cv.status_code == 403
    assert "E-LIB-003" in r_cv.json()["detail"]

    # Alice 移动自有文件子树 folder_id 到 lib_b
    r_mv = c.post(
        f"/api/v1/kb/node/{folder_id}/move-library",
        json={"target_library_id": lib_b},
        headers=alice,
    )
    assert r_mv.status_code == 200
    assert set(r_mv.json()["moved_ids"]) == {folder_id, f_a}
    assert c.get(f"/api/v1/kb/tree?library_id={lib_a}", headers=alice).json()["tree"] == []
    assert folder_id in [
        n["id"] for n in c.get(f"/api/v1/kb/tree?library_id={lib_b}", headers=alice).json()["tree"]
    ]

    # Bob 不能把 Alice 的文件移到其他库
    r_bob_mv = c.post(
        f"/api/v1/kb/node/{f_b}/move-library",
        json={"target_library_id": lib_a},
        headers=bob,
    )
    assert r_bob_mv.status_code in (403, 404)


def test_quiz_routes_unified_library_access_and_study_blocked_for_editor(isolated_lib_env):
    c = isolated_lib_env["client"]
    alice = isolated_lib_env["tokens"][1]
    bob = isolated_lib_env["tokens"][2]
    carol = isolated_lib_env["tokens"][3]
    store = isolated_lib_env["store"]
    quiz_mgr = isolated_lib_env["quiz_mgr"]
    kg_dir = isolated_lib_env["kg_dir"]

    lib_a = store.create_library(user_id=1, name="题库A", subject="高等数学")["id"]
    lib_b = store.create_library(user_id=1, name="题库B", subject="线代")["id"]
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1), (?, 3, 'viewer', 1)",
            (lib_a, lib_a),
        )

    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lib_a)
    try:
        nid = kg.create_node_with_content(
            {"id": "n_quiz_a", "name": "罗尔定理", "subject": "高等数学"}, "罗尔定理正文"
        )
    finally:
        kg.close()

    q_store = quiz_mgr._get_store(1)
    q_a = q_store.save_questions(
        [{"id": "qa_1", "type": "single", "question": "罗尔定理要求?",
          "options": [{"label": "A", "value": "闭区间连续"}],
          "answer": ["A"], "knowledge_point": nid}],
        subject="高等数学",
        library_id=lib_a,
    )[0]
    q_b = q_store.save_questions(
        [{"id": "qb_1", "type": "single", "question": "私有题?",
          "options": [{"label": "A", "value": "X"}],
          "answer": ["A"], "knowledge_point": "other"}],
        subject="线代",
        library_id=lib_b,
    )[0]

    # Bob / Carol 只能看到 lib_a 题目，跨库读 q_b 必须 404
    for hdr in (bob, carol):
        r_list = c.get(f"/api/v1/quiz/questions?library_id={lib_a}", headers=hdr)
        assert r_list.status_code == 200
        assert [q["id"] for q in r_list.json()["questions"]] == [q_a]
        assert c.get(f"/api/v1/quiz/questions/{q_b}?library_id={lib_a}", headers=hdr).status_code == 404

    # Bob(editor) 判分被拒 403 [E-LIB-004]，且 Alice 掌握度与 attempts 零变化
    r_bob_grade = c.post(
        f"/api/v1/quiz/{q_a}/grade?library_id={lib_a}&user_answer=A",
        headers=bob,
    )
    assert r_bob_grade.status_code == 403
    assert "E-LIB-004" in r_bob_grade.json()["detail"]
    kg_chk = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lib_a)
    try:
        assert kg_chk.get_node(nid)["mastery"] == 0
    finally:
        kg_chk.close()
    assert q_store._conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0

    # Alice(owner) 正常判分，掌握度 +20
    r_alice_grade = c.post(
        f"/api/v1/quiz/{q_a}/grade?library_id={lib_a}&user_answer=A",
        headers=alice,
    )
    assert r_alice_grade.status_code == 200
    assert r_alice_grade.json()["correct"] is True
    kg_chk2 = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lib_a)
    try:
        assert kg_chk2.get_node(nid)["mastery"] == 20
    finally:
        kg_chk2.close()
