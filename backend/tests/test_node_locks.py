"""collab-locks-lineage TDD 测试（F6）：节点编辑锁、跨库 IDOR、中文名 409、lock_token、6 个写端点锁守卫与乐观并发 CAS。"""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_mod
from app.core import event_bus
from app.core import library_access as access_mod
from app.core import library_migration as mig_mod
from app.core import library_store as store_mod
from app.core import notices as notices_mod
from app.core.auth import create_access_token
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_store import LibraryStore
from app.core.quiz.quiz_store import QuizManager
from app.main import app


@pytest.fixture
def lock_env(tmp_path, monkeypatch):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    records_dir = tmp_path / "records"

    kg_init = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg_init._conn:
        for uid, uname in (
            (1, "alice"),
            (2, "张三"),
            (3, "李四"),
            (4, "stranger"),
        ):
            kg_init._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (?, ?, 'h')",
                (uid, uname),
            )
    kg_init.close()

    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=quiz_mgr)

    monkeypatch.setattr(store_mod, "library_store", store)
    monkeypatch.setattr(access_mod, "default_library_store", store)
    monkeypatch.setattr(mig_mod, "default_library_store", store)

    from app.api.v1 import knowledge as kn_api
    from app.api.v1 import libraries as lib_api
    from app.core import library_collab as collab_mod

    monkeypatch.setattr(lib_api, "library_store", store)
    monkeypatch.setattr(collab_mod, "default_library_store", store)
    monkeypatch.setattr(auth_mod, "_users_db_path", lambda: kg_dir / "knowledge.db")

    def _patched_open_kg(ctx):
        if ctx.library_id is not None:
            return KnowledgeGraph(user_id=ctx.owner_id, data_dir=kg_dir, library_id=ctx.library_id)
        return KnowledgeGraph(user_id=ctx.owner_id, data_dir=kg_dir)

    monkeypatch.setattr(kn_api, "_open_kg", _patched_open_kg)

    # 避免测试中 flush RAG 触碰真实向量库
    from app.core.rag import node_indexer

    async def _noop_flush(*a, **kw):
        return 0

    monkeypatch.setattr(node_indexer, "flush", _noop_flush)

    return {"kg_dir": kg_dir, "records_dir": records_dir, "store": store}


def _hdr(uid: int, lib_id: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {create_access_token(uid)}"}
    if lib_id:
        h["X-Library-Id"] = lib_id
    return h


def _seed_shared_library(lock_env):
    from app.core.library_collab import add_or_update_member

    store = lock_env["store"]
    lib_a = store.create_library(user_id=1, name="共写高数", subject="数学", visibility="public")
    lib_b = store.create_library(user_id=1, name="私密草稿", subject="物理", visibility="private")
    add_or_update_member(lib_a["id"], owner_id=1, username="张三", role="editor", store=store)
    add_or_update_member(lib_a["id"], owner_id=1, username="李四", role="editor", store=store)

    kg_a = KnowledgeGraph(user_id=1, data_dir=lock_env["kg_dir"], library_id=lib_a["id"])
    try:
        kg_a.create_node_with_content(
            {"id": "n_shared", "name": "洛必达法则", "subject": "数学", "summary": "求未定式极限的核心方法"},
            "# 洛必达法则\n\n初始正文",
            actor_id=1,
        )
        sid = kg_a.create_section(
            "n_shared", "适用条件", kind="definition", content="0/0 型", bump_version=False
        )
    finally:
        kg_a.close()

    kg_b = KnowledgeGraph(user_id=1, data_dir=lock_env["kg_dir"], library_id=lib_b["id"])
    try:
        kg_b.create_node_with_content(
            {"id": "n_private", "name": "热力学第二定律", "subject": "物理"},
            "# 热力学第二定律\n\n私密内容",
            actor_id=1,
        )
    finally:
        kg_b.close()

    return {"lib_a": lib_a["id"], "lib_b": lib_b["id"], "section_id": sid}


def test_lock_cross_library_idor_and_public_viewer_blocked(lock_env):
    s = _seed_shared_library(lock_env)
    client = TestClient(app)

    # 1. public_viewer 访问 /lock → 403 E-LIB-002；访问节点详情收到 lock: None
    r_pub_lock = client.get("/api/v1/knowledge/node/n_shared/lock", headers=_hdr(4, s["lib_a"]))
    assert r_pub_lock.status_code == 403
    assert "E-LIB-002" in r_pub_lock.json()["detail"]

    r_pub_detail = client.get("/api/v1/knowledge/node/n_shared", headers=_hdr(4, s["lib_a"]))
    assert r_pub_detail.status_code == 200
    assert r_pub_detail.json()["lock"] is None
    assert r_pub_detail.json()["version"] == 1

    # 2. 张三是 lib_a 的 editor，试图用 lib_a 的上下文操作 lib_b 的节点 n_private → 404（绝不泄漏锁状态）
    for method in ("get", "post", "delete"):
        fn = getattr(client, method)
        kwargs = {"json": {}} if method == "post" else {}
        r = fn("/api/v1/knowledge/node/n_private/lock", headers=_hdr(2, s["lib_a"]), **kwargs)
        assert r.status_code == 404, f"{method}: {r.status_code} {r.text}"

    # 试图直接传 lib_b → 403 E-LIB-002
    r_forbid = client.get("/api/v1/knowledge/node/n_private/lock", headers=_hdr(2, s["lib_b"]))
    assert r_forbid.status_code == 403
    assert "E-LIB-002" in r_forbid.json()["detail"]


def test_lock_acquire_renew_chinese_409_lock_token_expiry_force_release_and_concurrency(
    lock_env, monkeypatch
):
    from app.core.library_collab import NodeLockedError, acquire_or_renew_lock

    s = _seed_shared_library(lock_env)
    store = lock_env["store"]
    client = TestClient(app)

    notifies: list[tuple[int, str, dict | None, bool]] = []
    orig_notify = event_bus.notify

    def _spy_notify(uid, event_type, data=None, *, db_dir=None, persist=True):
        notifies.append((uid, event_type, data, persist))
        return orig_notify(uid, event_type, data, db_dir=lock_env["records_dir"], persist=persist)

    monkeypatch.setattr(event_bus, "notify", _spy_notify)

    # 1. 张三抢锁（ttl=999 被夹取到 300）
    r_acq = client.post(
        "/api/v1/knowledge/node/n_shared/lock",
        headers=_hdr(2, s["lib_a"]),
        json={"section_id": s["section_id"], "ttl_seconds": 999},
    )
    assert r_acq.status_code == 200, r_acq.text
    lock_data = r_acq.json()
    assert lock_data["locked"] is True
    assert lock_data["holder_id"] == 2
    assert lock_data["holder_name"] == "张三"
    assert lock_data["is_mine"] is True
    assert 290 <= lock_data["ttl_seconds"] <= 300
    tok1 = lock_data["lock_token"]
    assert tok1
    # 抢锁推瞬态 NODE_LOCK_CHANGED 给其他成员（alice=1, 李四=3），绝不落 pending_notices
    acq_events = [e for e in notifies if e[1] == event_bus.NODE_LOCK_CHANGED]
    assert {e[0] for e in acq_events} == {1, 3}
    assert all(e[3] is False for e in acq_events)
    assert notices_mod.take_pending(1, db_dir=lock_env["records_dir"]) == []
    assert notices_mod.take_pending(3, db_dir=lock_env["records_dir"]) == []

    # 2. 张三原地续约：复用 lock_token，不重复推 NODE_LOCK_CHANGED
    notifies.clear()
    r_renew = client.post(
        "/api/v1/knowledge/node/n_shared/lock",
        headers=_hdr(2, s["lib_a"]),
        json={"section_id": s["section_id"], "ttl_seconds": 10, "lock_token": tok1},
    )
    assert r_renew.status_code == 200
    assert r_renew.json()["lock_token"] == tok1
    assert 25 <= r_renew.json()["ttl_seconds"] <= 30  # 下限夹取 30s
    assert [e for e in notifies if e[1] == event_bus.NODE_LOCK_CHANGED] == []

    # 3. 李四撞锁（持锁人为中文名「张三」）→ 409 E-LIB-008，绝不抛 Latin-1 编码 500
    r_conflict = client.post(
        "/api/v1/knowledge/node/n_shared/lock",
        headers=_hdr(3, s["lib_a"]),
        json={},
    )
    assert r_conflict.status_code == 409
    assert "E-LIB-008" in r_conflict.json()["detail"]
    assert "张三" in r_conflict.json()["detail"]
    assert "x-lock-holder" not in {k.lower() for k in r_conflict.headers}

    # 4. 同用户多标签误释保护：错误 lock_token 被 403 拒绝，不误杀标签 1 的锁
    r_wrong_tok = client.delete(
        "/api/v1/knowledge/node/n_shared/lock?lock_token=other_tab_token",
        headers=_hdr(2, s["lib_a"]),
    )
    assert r_wrong_tok.status_code == 403
    assert "E-LIB-003" in r_wrong_tok.json()["detail"]
    assert client.get(
        "/api/v1/knowledge/node/n_shared/lock", headers=_hdr(1, s["lib_a"])
    ).json()["locked"] is True

    # 李四无权释锁
    assert client.delete(
        "/api/v1/knowledge/node/n_shared/lock", headers=_hdr(3, s["lib_a"])
    ).status_code == 403

    # 5. Owner Alice 强释锁 → 200 且必须通知被踢的张三（uid=2）与李四（uid=3）
    notifies.clear()
    r_force = client.delete("/api/v1/knowledge/node/n_shared/lock", headers=_hdr(1, s["lib_a"]))
    assert r_force.status_code == 200
    force_events = [e for e in notifies if e[1] == event_bus.NODE_LOCK_CHANGED]
    assert {e[0] for e in force_events} == {2, 3}
    assert all(e[2]["locked"] is False and e[2]["reason"] == "force_released" for e in force_events)
    assert all(e[3] is False for e in force_events)

    # 6. 过期自动接管（expires_at_ts <= now_ts）
    assert client.post(
        "/api/v1/knowledge/node/n_shared/lock", headers=_hdr(2, s["lib_a"]), json={}
    ).status_code == 200
    with store._connect() as conn:
        conn.execute("UPDATE node_locks SET expires_at_ts = 1.0 WHERE node_id = 'n_shared'")
    assert client.get(
        "/api/v1/knowledge/node/n_shared/lock", headers=_hdr(3, s["lib_a"])
    ).json()["locked"] is False
    r_takeover = client.post(
        "/api/v1/knowledge/node/n_shared/lock", headers=_hdr(3, s["lib_a"]), json={}
    )
    assert r_takeover.status_code == 200
    assert r_takeover.json()["holder_id"] == 3
    # 正确 lock_token 正常释放
    tok_lisi = r_takeover.json()["lock_token"]
    assert client.delete(
        f"/api/v1/knowledge/node/n_shared/lock?lock_token={tok_lisi}",
        headers=_hdr(3, s["lib_a"]),
    ).status_code == 200

    # 7. 两线程并发抢同一空闲节点锁 → 精确 1 胜 1 败
    def _contend(uid: int) -> str:
        try:
            acquire_or_renew_lock("n_shared", library_id=s["lib_a"], actor_id=uid, store=store)
            return f"won:{uid}"
        except NodeLockedError:
            return f"lost:{uid}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_contend, [2, 3]))
    assert sum(1 for r in results if r.startswith("won:")) == 1
    assert sum(1 for r in results if r.startswith("lost:")) == 1


def test_all_six_write_endpoints_and_delete_graph_guarded_by_lock_and_study_blocked(lock_env):
    s = _seed_shared_library(lock_env)
    client = TestClient(app)

    # 张三（editor）抢锁
    r_acq = client.post("/api/v1/knowledge/node/n_shared/lock", headers=_hdr(2, s["lib_a"]), json={})
    assert r_acq.status_code == 200

    # 业务规则 #1 & #5：持锁 editor 仍不可执行 study 操作（标记学习态、触发小节出题均 403 E-LIB-004）
    r_learn = client.put(
        f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}/learn",
        headers=_hdr(2, s["lib_a"]),
        json={"mark": "understood"},
    )
    assert r_learn.status_code == 403
    assert "E-LIB-004" in r_learn.json()["detail"]

    r_quiz = client.post(
        f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}/quiz",
        headers=_hdr(2, s["lib_a"]),
    )
    assert r_quiz.status_code == 403
    assert "E-LIB-004" in r_quiz.json()["detail"]

    # 全部 6 个真实写端点 + DELETE /knowledge/graph 均被他人有效锁拦截为 409 E-LIB-008
    checks = [
        client.put(
            "/api/v1/knowledge/node/n_shared",
            headers=_hdr(1, s["lib_a"]),
            json={"content": "被拦内容"},
        ),
        client.put(
            "/api/v1/knowledge/node/n_shared/info",
            headers=_hdr(1, s["lib_a"]),
            json={"name": "新名字"},
        ),
        client.delete("/api/v1/knowledge/node/n_shared", headers=_hdr(1, s["lib_a"])),
        client.put(
            f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}",
            headers=_hdr(1, s["lib_a"]),
            json={"content": "被拦小节"},
        ),
        client.delete(
            f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}",
            headers=_hdr(1, s["lib_a"]),
        ),
        client.post(
            "/api/v1/knowledge/node/n_shared/sections/generate",
            headers=_hdr(1, s["lib_a"]),
            json={"force": True},
        ),
        client.delete("/api/v1/knowledge/graph?subject=数学", headers=_hdr(1, s["lib_a"])),
    ]
    for idx, resp in enumerate(checks, start=1):
        assert resp.status_code == 409, f"endpoint #{idx}: {resp.status_code} {resp.text}"
        assert "E-LIB-008" in resp.json()["detail"]
        assert "张三" in resp.json()["detail"]


def test_optimistic_version_cas_single_bump_and_process_wide_manifest_lock(lock_env):
    s = _seed_shared_library(lock_env)
    client = TestClient(app)

    # 1. PUT /knowledge/node/{id} 同时改 info + content，只递增一次 version (1 -> 2)，并记录 updated_by=2
    r_upd = client.put(
        "/api/v1/knowledge/node/n_shared",
        headers=_hdr(2, s["lib_a"]),
        json={"name": "洛必达法则（修订）", "content": "# 洛必达法则\n\nV2正文", "expected_version": 1},
    )
    assert r_upd.status_code == 200, r_upd.text
    assert r_upd.json()["version"] == 2
    assert r_upd.json()["updated_by_name"] == "张三"

    detail = client.get("/api/v1/knowledge/node/n_shared", headers=_hdr(1, s["lib_a"])).json()
    assert detail["version"] == 2
    assert detail["created_by"] == 1
    assert detail["created_by_name"] == "alice"
    assert detail["updated_by"] == 2
    assert detail["updated_by_name"] == "张三"

    # 2. 陈旧 expected_version=1 被全部写端点拒绝 409 E-LIB-009，且不覆写磁盘正文
    r_stale_node = client.put(
        "/api/v1/knowledge/node/n_shared",
        headers=_hdr(1, s["lib_a"]),
        json={"content": "# 被拒绝的陈旧覆盖", "expected_version": 1},
    )
    assert r_stale_node.status_code == 409
    assert "E-LIB-009" in r_stale_node.json()["detail"]
    assert "V2正文" in client.get(
        "/api/v1/knowledge/node/n_shared", headers=_hdr(1, s["lib_a"])
    ).json()["content"]

    r_stale_info = client.put(
        "/api/v1/knowledge/node/n_shared/info",
        headers=_hdr(1, s["lib_a"]),
        json={"name": "陈旧改名", "expected_version": 1},
    )
    assert r_stale_info.status_code == 409
    assert "E-LIB-009" in r_stale_info.json()["detail"]

    r_stale_sec = client.put(
        f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}",
        headers=_hdr(1, s["lib_a"]),
        json={"content": "陈旧小节", "expected_version": 1},
    )
    assert r_stale_sec.status_code == 409
    assert "E-LIB-009" in r_stale_sec.json()["detail"]

    # 3. 正确 expected_version=2 写小节 → 200, version=3；GET section 带 version 与 updated_by_name
    r_sec_ok = client.put(
        f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}",
        headers=_hdr(3, s["lib_a"]),
        json={"content": "0/0 或 ∞/∞ 型", "expected_version": 2},
    )
    assert r_sec_ok.status_code == 200, r_sec_ok.text
    assert r_sec_ok.json()["version"] == 3

    sec_detail = client.get(
        f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}",
        headers=_hdr(1, s["lib_a"]),
    ).json()
    assert sec_detail["version"] == 3
    assert sec_detail["updated_by_name"] == "李四"

    # 4. 陈旧 expected_version=2 删小节 / 删节点均 409 E-LIB-009
    assert client.delete(
        f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}?expected_version=2",
        headers=_hdr(1, s["lib_a"]),
    ).status_code == 409
    assert client.delete(
        "/api/v1/knowledge/node/n_shared?expected_version=2",
        headers=_hdr(1, s["lib_a"]),
    ).status_code == 409

    # 5. 正确 expected_version=3 删小节 → 200, version=4
    r_del_sec = client.delete(
        f"/api/v1/knowledge/node/n_shared/section/{s['section_id']}?expected_version=3",
        headers=_hdr(1, s["lib_a"]),
    )
    assert r_del_sec.status_code == 200
    assert r_del_sec.json()["version"] == 4

    # 6. 进程级 manifest 锁：两个独立 KnowledgeGraph 实例共享同一把锁，多线程并发 create_section 不丢节
    kg1 = KnowledgeGraph(user_id=1, data_dir=lock_env["kg_dir"], library_id=s["lib_a"])
    kg2 = KnowledgeGraph(user_id=1, data_dir=lock_env["kg_dir"], library_id=s["lib_a"])
    try:
        assert kg1._manifest_lock_for("n_shared") is kg2._manifest_lock_for("n_shared")
    finally:
        kg1.close()
        kg2.close()

    def _add_sec(i: int) -> str:
        kg_t = KnowledgeGraph(user_id=1, data_dir=lock_env["kg_dir"], library_id=s["lib_a"])
        try:
            return kg_t.create_section("n_shared", f"并发节{i}", content=f"内容{i}")
        finally:
            kg_t.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        sids = list(pool.map(_add_sec, range(6)))
    assert len(set(sids)) == 6

    kg_check = KnowledgeGraph(user_id=1, data_dir=lock_env["kg_dir"], library_id=s["lib_a"])
    try:
        assert len(kg_check.list_sections("n_shared")) == 6
        cur_ver = int(kg_check.get_node("n_shared")["version"])
    finally:
        kg_check.close()

    # 7. 正确 expected_version 删节点（节点被自己持有锁时可删且级联清锁）
    assert client.post(
        "/api/v1/knowledge/node/n_shared/lock", headers=_hdr(1, s["lib_a"]), json={}
    ).status_code == 200
    r_del_node = client.delete(
        f"/api/v1/knowledge/node/n_shared?expected_version={cur_ver}",
        headers=_hdr(1, s["lib_a"]),
    )
    assert r_del_node.status_code == 200
    with lock_env["store"]._connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM node_locks WHERE node_id = 'n_shared'"
        ).fetchone()[0] == 0


def test_review_fixes_multi_tab_tokens_owner_tabs_empty_lib_sections_generate_and_legacy_migration(
    lock_env, tmp_path, monkeypatch
):
    """回归覆盖 code-reviewer 提出的 5 项重要修复：
    1) 同用户两标签真实 POST /lock 生成独立 token，旧标签 DELETE 与 ?lock_token= 空串均被 403 拒绝，旧 token 心跳返 409；
    2) owner 自己两标签的错 token 同样返 403（不误触发强释）；
    3) 无 library_id 的遗留节点抢锁返 400 E-LIB-006 而非 500 IntegrityError；
    4) PUT /node/{id} 非法非字符串 content 返 400 且不递增 version；
    5) POST /sections/generate 成功后 version 精确 +1 且 updated_by == actor_id；
    6) 老库（无 library_invites/node_locks/version/created_by 且含孤儿 user_id=999）经 KnowledgeGraph 与 LibraryStore 迁移零 FK 报错。
    """
    import sqlite3

    s = _seed_shared_library(lock_env)
    client = TestClient(app)

    # 1. 同用户（张三=2）两个标签分别 POST /lock {} → 令牌互异；旧令牌 DELETE 403、空串 ?lock_token= 403、旧令牌心跳 409
    r_tab1 = client.post("/api/v1/knowledge/node/n_shared/lock", headers=_hdr(2, s["lib_a"]), json={})
    assert r_tab1.status_code == 200
    tok_tab1 = r_tab1.json()["lock_token"]

    r_tab2 = client.post("/api/v1/knowledge/node/n_shared/lock", headers=_hdr(2, s["lib_a"]), json={})
    assert r_tab2.status_code == 200
    tok_tab2 = r_tab2.json()["lock_token"]
    assert tok_tab1 != tok_tab2

    assert client.delete(
        f"/api/v1/knowledge/node/n_shared/lock?lock_token={tok_tab1}",
        headers=_hdr(2, s["lib_a"]),
    ).status_code == 403
    assert client.delete(
        "/api/v1/knowledge/node/n_shared/lock?lock_token=",
        headers=_hdr(2, s["lib_a"]),
    ).status_code == 403
    assert client.post(
        "/api/v1/knowledge/node/n_shared/lock",
        headers=_hdr(2, s["lib_a"]),
        json={"lock_token": tok_tab1},
    ).status_code == 409
    # 用有效 tok_tab2 正常释放
    assert client.delete(
        f"/api/v1/knowledge/node/n_shared/lock?lock_token={tok_tab2}",
        headers=_hdr(2, s["lib_a"]),
    ).status_code == 200

    # 2. Owner（alice=1）自己的两标签：错 token 被 403 拦下，不误强释自己锁
    r_own1 = client.post("/api/v1/knowledge/node/n_shared/lock", headers=_hdr(1, s["lib_a"]), json={})
    assert r_own1.status_code == 200
    own_tok1 = r_own1.json()["lock_token"]
    r_own2 = client.post("/api/v1/knowledge/node/n_shared/lock", headers=_hdr(1, s["lib_a"]), json={})
    assert r_own2.status_code == 200
    own_tok2 = r_own2.json()["lock_token"]
    assert own_tok1 != own_tok2
    assert client.delete(
        f"/api/v1/knowledge/node/n_shared/lock?lock_token={own_tok1}",
        headers=_hdr(1, s["lib_a"]),
    ).status_code == 403
    assert client.delete(
        f"/api/v1/knowledge/node/n_shared/lock?lock_token={own_tok2}",
        headers=_hdr(1, s["lib_a"]),
    ).status_code == 200

    # 3. 遗留无 library_id 节点抢锁 → 400 E-LIB-006（非 500 IntegrityError）
    kg_legacy = KnowledgeGraph(user_id=1, data_dir=lock_env["kg_dir"])
    try:
        kg_legacy.create_node_with_content({"id": "n_unassigned", "name": "旧节点"}, "旧正文")
    finally:
        kg_legacy.close()
    r_no_lib = client.post("/api/v1/knowledge/node/n_unassigned/lock", headers=_hdr(1), json={})
    assert r_no_lib.status_code == 400
    assert "E-LIB-006" in r_no_lib.json()["detail"]

    # 4. PUT /node/{id} 非法 content=None → 400 且元数据与 version 保持原状（单事务原子性）
    v_before = client.get("/api/v1/knowledge/node/n_shared", headers=_hdr(1, s["lib_a"])).json()["version"]
    r_bad_content = client.put(
        "/api/v1/knowledge/node/n_shared",
        headers=_hdr(1, s["lib_a"]),
        json={"name": "不应生效的名字", "content": None, "expected_version": v_before},
    )
    assert r_bad_content.status_code == 400
    after_bad = client.get("/api/v1/knowledge/node/n_shared", headers=_hdr(1, s["lib_a"])).json()
    assert after_bad["version"] == v_before
    assert after_bad["name"] == "洛必达法则"

    # 5. POST /sections/generate 后台化后（2026-11-20）：端点只入队，version +1 /
    #    updated_by 由**后台任务**在 finally 前完成 —— 所以这里直接驱动端点协程 + 等后台任务。
    #    为什么不用 TestClient 打这个端点：`runtime.spawn` 起在请求所在的事件循环上，
    #    TestClient 每请求一个 portal，响应返回后 loop 就拆了 → 后台任务会被取消，
    #    测到的就不是"生成成功"这条路径（该端点的 HTTP 契约由 test_api_node_sections 覆盖）。
    import asyncio

    from app.api.v1.knowledge import GenerateSectionsRequest, generate_node_sections
    from app.core import runtime
    from app.core.kb import section_generator as sg_mod
    from app.core.knowledge_graph import KnowledgeGraph as _RealKG
    from app.core.library_access import LibraryContext

    async def _fake_plan(self, *args, **kwargs):
        return {
            "summary": "生成的新摘要",
            "sections": [
                {"title": "定义", "kind": "definition", "brief": "定义说明", "source_refs": []},
                {"title": "例题", "kind": "example", "brief": "典型例题", "source_refs": []},
            ],
        }

    async def _fake_write(self, *args, **kwargs):
        return "# 正文\n\n" + ("这是一段足够长的详细推导正文内容。" * 20)

    monkeypatch.setattr(sg_mod.SectionGenerator, "_plan_sections", _fake_plan)
    monkeypatch.setattr(sg_mod.SectionGenerator, "_write_section", _fake_write)

    # 后台任务体自建 KnowledgeGraph：必须落到本用例的临时库目录（默认 data_dir 是真库）。
    monkeypatch.setattr(
        "app.core.knowledge_graph.KnowledgeGraph",
        lambda user_id=None, **kw: _RealKG(
            user_id=user_id, data_dir=lock_env["kg_dir"],
            **{k: v for k, v in kw.items() if k == "library_id"}),
    )

    ctx_zhangsan = LibraryContext(
        library_id=s["lib_a"], owner_id=1, actor_id=2, role="editor", library=None)

    async def _generate_and_drain():
        out = await generate_node_sections(
            "n_shared", GenerateSectionsRequest(force=True), ctx_zhangsan)
        assert out == {"status": "accepted", "node_id": "n_shared", "force": True}, out
        while runtime.pending_bg_tasks():
            await asyncio.sleep(0.01)

    asyncio.run(_generate_and_drain())
    assert (1, "n_shared") not in sg_mod._INFLIGHT, "后台任务结束后必须释放去重位"

    after_gen = client.get("/api/v1/knowledge/node/n_shared", headers=_hdr(1, s["lib_a"])).json()
    assert after_gen["version"] == v_before + 1
    assert after_gen["updated_by"] == 2
    assert after_gen["updated_by_name"] == "张三"

    # 6. Pre-collab 老库（无 library_invites/node_locks/version/created_by，含孤儿 user_id=999）安全迁移
    pre_dir = tmp_path / "pre_collab_kg"
    pre_dir.mkdir(parents=True, exist_ok=True)
    db_file = pre_dir / "knowledge.db"
    raw = sqlite3.connect(str(db_file))
    raw.executescript(
        """
        CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL);
        INSERT INTO users (id, username, password_hash) VALUES (1, 'alice', 'h');
        CREATE TABLE libraries (
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT '', visibility TEXT NOT NULL DEFAULT 'private',
            forked_from TEXT, published_at TEXT
        );
        CREATE TABLE nodes (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, file_path TEXT NOT NULL,
            tags TEXT DEFAULT '[]', created_at TEXT, user_id INTEGER, library_id TEXT NOT NULL DEFAULT ''
        );
        INSERT INTO nodes (id, name, file_path, user_id) VALUES
            ('n_ok', '正常节点', 'nodes/n_ok.md', 1),
            ('n_orphan', '孤儿用户节点', 'nodes/n_orphan.md', 999);
        """
    )
    raw.commit()
    raw.close()

    migrated_store = LibraryStore(knowledge_dir=pre_dir)
    with migrated_store._connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"library_invites", "node_locks"} <= tables
        ok_row = conn.execute(
            "SELECT version, created_by, updated_by FROM nodes WHERE id = 'n_ok'"
        ).fetchone()
        orphan_row = conn.execute(
            "SELECT version, created_by, updated_by FROM nodes WHERE id = 'n_orphan'"
        ).fetchone()
        assert tuple(ok_row) == (1, 1, 1)
        assert tuple(orphan_row) == (1, None, None)
