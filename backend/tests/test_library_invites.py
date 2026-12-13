"""collab-locks-lineage TDD 测试（F5）：用户名邀请、128-bit 邀请码生命周期、并发防超发、成员改权/退库清锁与限流。"""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_mod
from app.core import event_bus
from app.core import library_access as access_mod
from app.core import library_migration as mig_mod
from app.core import library_store as store_mod
from app.core import notices as notices_mod
from app.core import rate_limiter as rl_mod
from app.core.auth import create_access_token
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_store import LibraryStore
from app.core.quiz.quiz_store import QuizManager
from app.main import app


@pytest.fixture
def collab_env(tmp_path, monkeypatch):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    records_dir = tmp_path / "records"

    kg_init = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg_init._conn:
        for uid, uname in (
            (1, "alice"),
            (2, "bob"),
            (3, "carol"),
            (4, "dave"),
            (5, "eve"),
            (6, "frank"),
            (7, "grace"),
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

    orig_open_kg = kn_api._open_kg

    def _patched_open_kg(ctx):
        if ctx.library_id is not None:
            return KnowledgeGraph(user_id=ctx.owner_id, data_dir=kg_dir, library_id=ctx.library_id)
        return KnowledgeGraph(user_id=ctx.owner_id, data_dir=kg_dir)

    monkeypatch.setattr(kn_api, "_open_kg", _patched_open_kg)
    monkeypatch.setattr(
        rl_mod,
        "invite_accept_rate_limiter",
        rl_mod.RateLimiter(max_requests=10, window_seconds=300),
    )
    monkeypatch.setattr(
        rl_mod,
        "member_invite_rate_limiter",
        rl_mod.RateLimiter(max_requests=20, window_seconds=60),
    )
    monkeypatch.setattr(lib_api, "invite_accept_rate_limiter", rl_mod.invite_accept_rate_limiter)
    monkeypatch.setattr(lib_api, "member_invite_rate_limiter", rl_mod.member_invite_rate_limiter)

    return {
        "kg_dir": kg_dir,
        "records_dir": records_dir,
        "store": store,
        "orig_open_kg": orig_open_kg,
    }


def _hdr(uid: int, lib_id: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {create_access_token(uid)}"}
    if lib_id:
        h["X-Library-Id"] = lib_id
    return h


def test_members_crud_username_invite_downgrade_clears_locks_and_public_viewer_denied(
    collab_env, monkeypatch
):
    store = collab_env["store"]
    lib = store.create_library(user_id=1, name="共写高数库", subject="数学", visibility="public")
    lib_id = lib["id"]

    kg = KnowledgeGraph(user_id=1, data_dir=collab_env["kg_dir"], library_id=lib_id)
    try:
        kg.create_node_with_content({"id": "n_inv_1", "name": "极限", "subject": "数学"}, "正文")
    finally:
        kg.close()

    captured_notifies: list[tuple[int, str, dict | None, bool]] = []
    orig_notify = event_bus.notify

    def _spy_notify(uid, event_type, data=None, *, db_dir=None, persist=True):
        captured_notifies.append((uid, event_type, data, persist))
        return orig_notify(uid, event_type, data, db_dir=collab_env["records_dir"], persist=persist)

    monkeypatch.setattr(event_bus, "notify", _spy_notify)

    client = TestClient(app)

    # 1. public_viewer 被拒绝查成员列表（403 E-LIB-002）
    r_pub = client.get(f"/api/v1/libraries/{lib_id}/members", headers=_hdr(3))
    assert r_pub.status_code == 403
    assert "E-LIB-002" in r_pub.json()["detail"]

    # 2. 不存在用户 → 404 E-AUTH-003；邀请自己 → 400 E-LIB-006；非 owner → 403 E-LIB-003
    r_missing = client.post(
        f"/api/v1/libraries/{lib_id}/members",
        headers=_hdr(1),
        json={"username": "no_such_user", "role": "editor"},
    )
    assert r_missing.status_code == 404
    assert "E-AUTH-003" in r_missing.json()["detail"]

    r_self = client.post(
        f"/api/v1/libraries/{lib_id}/members",
        headers=_hdr(1),
        json={"username": "alice", "role": "editor"},
    )
    assert r_self.status_code == 400
    assert "E-LIB-006" in r_self.json()["detail"]

    r_non_owner = client.post(
        f"/api/v1/libraries/{lib_id}/members",
        headers=_hdr(2),
        json={"username": "carol", "role": "viewer"},
    )
    assert r_non_owner.status_code == 403
    assert "E-LIB-003" in r_non_owner.json()["detail"]

    # 3. 用户名邀请 bob 为 editor（201）+ 定向通知 library_invited
    r_add = client.post(
        f"/api/v1/libraries/{lib_id}/members",
        headers=_hdr(1),
        json={"username": "bob", "role": "editor"},
    )
    assert r_add.status_code == 201, r_add.text
    body = r_add.json()
    assert body["user_id"] == 2
    assert body["username"] == "bob"
    assert body["role"] == "editor"
    assert body["invited_by"] == 1
    assert any(
        uid == 2 and et == event_bus.GRAPH_UPDATED and (d or {}).get("action") == "library_invited"
        for uid, et, d, _ in captured_notifies
    )

    # 重复邀请更新角色 → 200
    r_upsert = client.post(
        f"/api/v1/libraries/{lib_id}/members",
        headers=_hdr(1),
        json={"username": "bob", "role": "editor"},
    )
    assert r_upsert.status_code == 200

    # 协作者可查成员列表
    r_list = client.get(f"/api/v1/libraries/{lib_id}/members", headers=_hdr(2))
    assert r_list.status_code == 200
    assert r_list.json()["owner"]["username"] == "alice"
    assert [m["username"] for m in r_list.json()["members"]] == ["bob"]

    # 4. bob 抢锁后被降级为 viewer → 自动清锁 + 推瞬态 NODE_LOCK_CHANGED（不落 pending_notices）
    r_lock = client.post("/api/v1/knowledge/node/n_inv_1/lock", headers=_hdr(2, lib_id), json={})
    assert r_lock.status_code == 200
    assert r_lock.json()["locked"] is True

    captured_notifies.clear()
    r_down = client.patch(
        f"/api/v1/libraries/{lib_id}/members/2",
        headers=_hdr(1),
        json={"role": "viewer"},
    )
    assert r_down.status_code == 200
    assert r_down.json()["role"] == "viewer"

    r_lock_after = client.get("/api/v1/knowledge/node/n_inv_1/lock", headers=_hdr(1, lib_id))
    assert r_lock_after.status_code == 200
    assert r_lock_after.json()["locked"] is False
    lock_events = [e for e in captured_notifies if e[1] == event_bus.NODE_LOCK_CHANGED]
    assert lock_events and all(persist is False for _, _, _, persist in lock_events)
    assert notices_mod.take_pending(1, db_dir=collab_env["records_dir"]) == []

    # 改 owner / 非成员错误码
    assert client.patch(
        f"/api/v1/libraries/{lib_id}/members/1", headers=_hdr(1), json={"role": "viewer"}
    ).status_code == 400
    r_nf = client.patch(
        f"/api/v1/libraries/{lib_id}/members/3", headers=_hdr(1), json={"role": "editor"}
    )
    assert r_nf.status_code == 404
    assert "E-LIB-011" in r_nf.json()["detail"]

    # 5. 升级回 editor，bob 重新抢锁后主动退出 → 200 + 清锁
    assert client.patch(
        f"/api/v1/libraries/{lib_id}/members/2", headers=_hdr(1), json={"role": "editor"}
    ).status_code == 200
    assert client.post(
        "/api/v1/knowledge/node/n_inv_1/lock", headers=_hdr(2, lib_id), json={}
    ).status_code == 200

    # carol 不能移除 bob
    assert client.delete(f"/api/v1/libraries/{lib_id}/members/2", headers=_hdr(3)).status_code == 403
    # bob 主动退出
    r_leave = client.delete(f"/api/v1/libraries/{lib_id}/members/2", headers=_hdr(2))
    assert r_leave.status_code == 200
    assert r_leave.json()["removed"] is True
    assert client.get(
        "/api/v1/knowledge/node/n_inv_1/lock", headers=_hdr(1, lib_id)
    ).json()["locked"] is False


def test_invite_code_lifecycle_upgrade_no_downgrade_expiry_revoke_and_rate_limit(collab_env):
    store = collab_env["store"]
    lib_a = store.create_library(user_id=1, name="线性代数库", subject="数学")
    lib_b = store.create_library(user_id=1, name="概率论库", subject="数学")
    client = TestClient(app)

    # 1. 创建 viewer 邀请码（无限次 max_uses=0）与 editor 邀请码（max_uses=2）
    r_inv_v = client.post(
        f"/api/v1/libraries/{lib_a['id']}/invites",
        headers=_hdr(1),
        json={"role": "viewer", "max_uses": 0, "expires_hours": 24},
    )
    assert r_inv_v.status_code == 201, r_inv_v.text
    inv_v = r_inv_v.json()
    assert inv_v["code"].startswith("inv_")
    assert len(inv_v["code"]) >= 24  # inv_ + 22 chars of 128-bit urlsafe token
    assert inv_v["remaining_uses"] is None
    assert inv_v["is_expired"] is False

    r_inv_e = client.post(
        f"/api/v1/libraries/{lib_a['id']}/invites",
        headers=_hdr(1),
        json={"role": "editor", "max_uses": 2, "expires_hours": 48},
    )
    assert r_inv_e.status_code == 201
    inv_e = r_inv_e.json()
    assert inv_e["remaining_uses"] == 2

    # 列表包含两个未撤销邀请码
    r_list = client.get(f"/api/v1/libraries/{lib_a['id']}/invites", headers=_hdr(1))
    assert r_list.status_code == 200
    assert {i["code"] for i in r_list.json()["invites"]} == {inv_v["code"], inv_e["code"]}

    # 2. owner 领取自己邀请码 → 幂等 joined=False，不消耗 used_count
    r_own = client.post(f"/api/v1/libraries/invites/{inv_e['code']}/accept", headers=_hdr(1))
    assert r_own.status_code == 200, r_own.text
    assert r_own.json()["joined"] is False
    assert r_own.json()["my_role"] == "owner"

    # 3. bob 先领 viewer → 加入；重复领 viewer → 幂等不消耗；再领 editor → 升级；再领 viewer → 不降级不消耗
    r_b1 = client.post(f"/api/v1/libraries/invites/{inv_v['code']}/accept", headers=_hdr(2))
    assert r_b1.status_code == 200
    assert r_b1.json()["joined"] is True
    assert r_b1.json()["my_role"] == "viewer"

    r_b2 = client.post(f"/api/v1/libraries/invites/{inv_v['code']}/accept", headers=_hdr(2))
    assert r_b2.status_code == 200
    assert r_b2.json()["joined"] is False

    r_b3 = client.post(f"/api/v1/libraries/invites/{inv_e['code']}/accept", headers=_hdr(2))
    assert r_b3.status_code == 200
    assert r_b3.json()["joined"] is True
    assert r_b3.json()["my_role"] == "editor"

    r_b4 = client.post(f"/api/v1/libraries/invites/{inv_v['code']}/accept", headers=_hdr(2))
    assert r_b4.status_code == 200
    assert r_b4.json()["joined"] is False
    assert r_b4.json()["my_role"] == "editor"

    # 验证 inv_e used_count == 1（owner 没消耗，bob 升级消耗 1 次）
    invs_now = {
        i["code"]: i
        for i in client.get(f"/api/v1/libraries/{lib_a['id']}/invites", headers=_hdr(1)).json()["invites"]
    }
    assert invs_now[inv_e["code"]]["used_count"] == 1
    assert invs_now[inv_e["code"]]["remaining_uses"] == 1

    # 4. 跨库撤销必须被拒绝 404 E-LIB-010
    r_cross_rev = client.delete(
        f"/api/v1/libraries/{lib_b['id']}/invites/{inv_e['code']}", headers=_hdr(1)
    )
    assert r_cross_rev.status_code == 404
    assert "E-LIB-010" in r_cross_rev.json()["detail"]

    # 本库撤销（幂等）后无法再领取
    assert client.delete(
        f"/api/v1/libraries/{lib_a['id']}/invites/{inv_e['code']}", headers=_hdr(1)
    ).status_code == 200
    assert client.delete(
        f"/api/v1/libraries/{lib_a['id']}/invites/{inv_e['code']}", headers=_hdr(1)
    ).status_code == 200

    r_revoked = client.post(f"/api/v1/libraries/invites/{inv_e['code']}/accept", headers=_hdr(3))
    assert r_revoked.status_code == 400
    assert "E-LIB-010" in r_revoked.json()["detail"]

    # 5. 过期邀请码（expires_at_ts <= now）拒领 + is_expired=True
    with store._connect() as conn:
        conn.execute(
            "UPDATE library_invites SET expires_at_ts = 1.0 WHERE code = ?",
            (inv_v["code"],),
        )
    r_exp_list = client.get(f"/api/v1/libraries/{lib_a['id']}/invites", headers=_hdr(1))
    assert r_exp_list.json()["invites"][0]["is_expired"] is True
    r_exp = client.post(f"/api/v1/libraries/invites/{inv_v['code']}/accept", headers=_hdr(3))
    assert r_exp.status_code == 400
    assert "E-LIB-010" in r_exp.json()["detail"]

    # 6. 限流：invite_accept 10次/300s（dave 已调 0 次，连发 10 次 400 后第 11 次 429）
    for _ in range(10):
        r_try = client.post("/api/v1/libraries/invites/inv_bad_code/accept", headers=_hdr(4))
        assert r_try.status_code == 400
    r_429 = client.post("/api/v1/libraries/invites/inv_bad_code/accept", headers=_hdr(4))
    assert r_429.status_code == 429

    # member_invite 20次/60s
    for _ in range(20):
        r_m = client.post(
            f"/api/v1/libraries/{lib_b['id']}/members",
            headers=_hdr(1),
            json={"username": "bob", "role": "viewer"},
        )
        assert r_m.status_code in (200, 201)
    r_m429 = client.post(
        f"/api/v1/libraries/{lib_b['id']}/members",
        headers=_hdr(1),
        json={"username": "bob", "role": "viewer"},
    )
    assert r_m429.status_code == 429


def test_invite_accept_concurrent_max_uses_one_no_oversubscription(collab_env):
    from app.core.library_collab import InviteInvalidError, accept_invite, create_invite

    store = collab_env["store"]
    lib = store.create_library(user_id=1, name="并发抢码测试库", subject="计算机")
    inv = create_invite(lib["id"], owner_id=1, role="editor", max_uses=1, expires_hours=24, store=store)

    def _try_accept(uid: int) -> str:
        try:
            res = accept_invite(inv["code"], actor_id=uid, store=store)
            return f"ok:{uid}:{res['joined']}"
        except InviteInvalidError:
            return f"rejected:{uid}"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(_try_accept, [2, 3, 4, 5, 6, 7]))

    ok_results = [o for o in outcomes if o.startswith("ok:")]
    rejected_results = [o for o in outcomes if o.startswith("rejected:")]
    assert len(ok_results) == 1, outcomes
    assert len(rejected_results) == 5, outcomes

    with store._connect() as conn:
        used = conn.execute(
            "SELECT used_count FROM library_invites WHERE code = ?", (inv["code"],)
        ).fetchone()[0]
        members = conn.execute(
            "SELECT COUNT(*) FROM library_members WHERE library_id = ?", (lib["id"],)
        ).fetchone()[0]
    assert used == 1
    assert members == 1
