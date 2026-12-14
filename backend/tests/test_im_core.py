"""im-core TDD 测试套件（SPEC-im-core.md V1.1）。

覆盖：
- Schema 7 表一次建齐 + WAL / foreign_keys=ON / busy_timeout=10000 / timeout=10.0 + .gitignore `/data/im/`
- 错误码 E-IM-001..012 与 5 个 IM 限流器配置
- 用户搜索（含 status IS NULL 历史用户、过滤禁用/系统/plaza_official、LIKE 转义）与隐私设置
- 好友系统（申请、双向原子自动成友、拒绝 60s 冷却 429、同意/拒绝鉴权、列表、双向删好友保留 DM）
- 私聊 DM（陌生人隐私拦截 403 E-IM-003 含 blocked_users、并发幂等、已存在 DM 解除好友后仍可打开、已注销用户回落）
- 自建群（建群/隐私整次原子拦截 E-IM-004 含 blocked_users、改名、拉人、踢人、群主退群确定性继承、最后一人退群/群主解散清盘）
- 知识库协作群 library_group（以 knowledge.db 为唯一真值源：拒绝 public_viewer、读期自动对齐共享库、实时库名、移除成员立即 403、删库自动归档）
- 限流 429 [E-IM-012] + Retry-After 与零循环耦合守卫
"""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_mod
from app.core import event_bus
from app.core import library_access as access_mod
from app.core import library_collab as collab_mod
from app.core import library_store as lib_store_mod
from app.core import rate_limiter as rl_mod
from app.core.auth import create_access_token
from app.core.error_codes import ErrorCode
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_store import LibraryStore
from app.core.quiz.quiz_store import QuizManager

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def im_env(tmp_path, monkeypatch):
    """隔离 knowledge.db / kb / quiz / im.db / rate_limiters 的端到端测试环境。"""
    from app.api.v1 import im as im_api
    from app.core.im import store as im_store_mod
    from app.core.im.store import ImStore
    from app.main import app

    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    im_dir = tmp_path / "im"

    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg._conn:
        # 活跃普通用户
        for uid, uname in (
            (1, "alice"),
            (2, "bob"),
            (3, "carol"),
            (4, "dave"),
            (5, "eve_percent%name"),
        ):
            kg._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash, status, role)"
                " VALUES (?, ?, 'h', 'active', 'user')",
                (uid, uname),
            )
        # 历史遗留用户：status IS NULL, role IS NULL（必须可搜索且视为活跃普通用户）
        kg._conn.execute(
            "INSERT INTO users (id, username, password_hash, status, role)"
            " VALUES (6, 'legacy_user', 'h', NULL, NULL)"
        )
        # 禁用用户
        kg._conn.execute(
            "INSERT INTO users (id, username, password_hash, status, role)"
            " VALUES (7, 'disabled_bob', 'h', 'disabled', 'user')"
        )
        # 系统用户
        kg._conn.execute(
            "INSERT INTO users (id, username, password_hash, status, role)"
            " VALUES (8, 'sys_bot', 'h', 'active', 'system')"
        )
        # 官方广场账号
        kg._conn.execute(
            "INSERT INTO users (id, username, password_hash, status, role)"
            " VALUES (9, 'plaza_official', 'h', 'active', 'user')"
        )
    kg.close()

    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    lib_store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=quiz_mgr)
    im_store = ImStore(im_dir=im_dir, knowledge_dir=kg_dir, library_store=lib_store)

    monkeypatch.setattr(lib_store_mod, "library_store", lib_store)
    monkeypatch.setattr(access_mod, "default_library_store", lib_store)
    monkeypatch.setattr(collab_mod, "default_library_store", lib_store)
    monkeypatch.setattr(im_store_mod, "im_store", im_store)
    monkeypatch.setattr(im_api, "im_store", im_store)
    monkeypatch.setattr(auth_mod, "_users_db_path", lambda: kg_dir / "knowledge.db")

    # 独立限流器，避免跨用例串账
    search_rl = rl_mod.RateLimiter(max_requests=30, window_seconds=60)
    fr_rl = rl_mod.RateLimiter(max_requests=10, window_seconds=300)
    grp_rl = rl_mod.RateLimiter(max_requests=5, window_seconds=300)
    monkeypatch.setattr(im_api, "im_search_limiter", search_rl)
    monkeypatch.setattr(im_api, "im_friend_req_limiter", fr_rl)
    monkeypatch.setattr(im_api, "im_group_create_limiter", grp_rl)

    # 捕获 event_bus.notify 调用（不落库、记录全部参数）
    captured_events: list[tuple[int, str, dict | None, bool]] = []

    def _spy_notify(user_id: int, event_type: str, data=None, *, db_dir=None, persist: bool = True):
        captured_events.append((int(user_id), str(event_type), data, bool(persist)))

    monkeypatch.setattr(event_bus, "notify", _spy_notify)

    return {
        "app": app,
        "client": TestClient(app),
        "kg_dir": kg_dir,
        "im_dir": im_dir,
        "lib_store": lib_store,
        "im_store": im_store,
        "events": captured_events,
        "limiters": {
            "search": search_rl,
            "friend_req": fr_rl,
            "group_create": grp_rl,
        },
    }


def _hdr(uid: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uid)}"}


# ══════════════════════════════════════════════════════════════════
#  1. 底座契约：Schema / PRAGMA / ErrorCode / RateLimiter / .gitignore / 零耦合
# ══════════════════════════════════════════════════════════════════


def test_foundation_schema_pragmas_error_codes_limiters_and_gitignore(tmp_path, monkeypatch):
    """一次性校验 7 张表、WAL/FK/busy_timeout/timeout=10.0、错误码、限流器、.gitignore 与零循环依赖。"""
    from app.core.im.store import ImStore

    # .gitignore 必须忽略 /data/im/
    gitignore_lines = (_REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/data/im/" in [line.strip() for line in gitignore_lines]

    # 错误码 E-IM-001 .. E-IM-012 完整存在
    expected_codes = {
        "IM_CONVERSATION_NOT_FOUND": "E-IM-001",
        "IM_ACCESS_DENIED": "E-IM-002",
        "IM_STRANGER_DM_BLOCKED": "E-IM-003",
        "IM_STRANGER_GROUP_BLOCKED": "E-IM-004",
        "IM_FRIEND_REQUEST_INVALID": "E-IM-005",
        "IM_INVALID_OPERATION": "E-IM-006",
        "IM_MESSAGE_NOT_FOUND": "E-IM-007",
        "IM_RECALL_EXPIRED": "E-IM-008",
        "IM_ATTACHMENT_INVALID": "E-IM-009",
        "IM_ATTACHMENT_NOT_FOUND": "E-IM-010",
        "IM_CARD_ACCESS_DENIED": "E-IM-011",
        "IM_RATE_LIMITED": "E-IM-012",
    }
    for attr, code in expected_codes.items():
        assert getattr(ErrorCode, attr)[0] == code

    # 5 个 IM 限流器参数
    assert (rl_mod.im_search_limiter.max_requests, rl_mod.im_search_limiter.window_seconds) == (30, 60)
    assert (rl_mod.im_friend_req_limiter.max_requests, rl_mod.im_friend_req_limiter.window_seconds) == (10, 300)
    assert (rl_mod.im_group_create_limiter.max_requests, rl_mod.im_group_create_limiter.window_seconds) == (5, 300)
    assert (rl_mod.im_message_limiter.max_requests, rl_mod.im_message_limiter.window_seconds) == (30, 60)
    assert (rl_mod.im_attachment_limiter.max_requests, rl_mod.im_attachment_limiter.window_seconds) == (10, 60)

    # SQLite 连接参数与 7 表一次建齐
    seen_connect_kwargs: dict = {}
    real_connect = sqlite3.connect

    def _spy_connect(*args, **kwargs):
        seen_connect_kwargs.update(kwargs)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _spy_connect)
    store = ImStore(im_dir=tmp_path / "im_check", knowledge_dir=tmp_path / "kg_check")
    conn = store._connect()
    try:
        assert seen_connect_kwargs.get("timeout") == 10.0
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 10000
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        assert {
            "im_user_settings",
            "im_friendships",
            "im_friend_requests",
            "im_conversations",
            "im_members",
            "im_messages",
            "im_attachments",
        } <= tables
    finally:
        conn.close()

    # 单向零耦合守卫：library_collab.py 与 library_store.py 严禁 import im
    for rel in ("backend/app/core/library_collab.py", "backend/app/core/library_store.py"):
        src = (_REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "core.im" not in src and "core/im" not in src


# ══════════════════════════════════════════════════════════════════
#  2. 用户搜索与陌生人隐私设置
# ══════════════════════════════════════════════════════════════════


def test_user_search_filters_active_non_system_and_supports_legacy_null_status(im_env):
    """搜索排除自己/禁用/系统/plaza_official，包含 status IS NULL 历史账号，并转义 LIKE 通配符。"""
    c = im_env["client"]

    # 空串/全空白返回空列表
    r_empty = c.get("/api/v1/im/users/search?q=%20%20", headers=_hdr(1))
    assert r_empty.status_code == 200
    assert r_empty.json() == {"items": []}

    # 超长关键字返 400 E-IM-006
    r_long = c.get(f"/api/v1/im/users/search?q={'a' * 51}", headers=_hdr(1))
    assert r_long.status_code == 400
    assert "E-IM-006" in r_long.json()["detail"]

    # 搜索 "bob"：命中活跃 bob(2)，排除 disabled_bob(7)
    r_bob = c.get("/api/v1/im/users/search?q=bob", headers=_hdr(1))
    assert r_bob.status_code == 200
    items = r_bob.json()["items"]
    assert [u["user_id"] for u in items] == [2]
    assert items[0]["username"] == "bob"
    assert items[0]["is_friend"] is False
    assert items[0]["pending_request_direction"] is None
    assert items[0]["pending_request_id"] is None
    assert items[0]["allow_stranger_dm"] is True
    assert items[0]["allow_stranger_group_invite"] is True

    # 排除自己
    assert c.get("/api/v1/im/users/search?q=alice", headers=_hdr(1)).json()["items"] == []
    # 排除 system 与 plaza_official
    assert c.get("/api/v1/im/users/search?q=sys_bot", headers=_hdr(1)).json()["items"] == []
    assert c.get("/api/v1/im/users/search?q=plaza_official", headers=_hdr(1)).json()["items"] == []

    # 包含遗留 status IS NULL 用户
    r_leg = c.get("/api/v1/im/users/search?q=legacy", headers=_hdr(1))
    assert [u["user_id"] for u in r_leg.json()["items"]] == [6]

    # LIKE 通配符 `%` 转义：只命中字面含 `%` 的 eve_percent%name(5)，不会匹配全表
    r_pct = c.get("/api/v1/im/users/search?q=%25", headers=_hdr(1))
    assert [u["user_id"] for u in r_pct.json()["items"]] == [5]


def test_privacy_settings_defaults_and_partial_patch(im_env):
    """默认允许陌生人私聊与拉群，PATCH 支持单字段更新且不覆盖另一字段。"""
    c = im_env["client"]

    r_get = c.get("/api/v1/im/settings", headers=_hdr(2))
    assert r_get.status_code == 200
    assert r_get.json() == {
        "user_id": 2,
        "allow_stranger_dm": True,
        "allow_stranger_group_invite": True,
    }

    r_p1 = c.patch("/api/v1/im/settings", headers=_hdr(2), json={"allow_stranger_dm": False})
    assert r_p1.status_code == 200
    assert r_p1.json() == {
        "user_id": 2,
        "allow_stranger_dm": False,
        "allow_stranger_group_invite": True,
    }

    r_p2 = c.patch("/api/v1/im/settings", headers=_hdr(2), json={"allow_stranger_group_invite": False})
    assert r_p2.status_code == 200
    assert r_p2.json() == {
        "user_id": 2,
        "allow_stranger_dm": False,
        "allow_stranger_group_invite": False,
    }

    # 搜索结果实时反映更新后的隐私设置
    bob_item = c.get("/api/v1/im/users/search?q=bob", headers=_hdr(1)).json()["items"][0]
    assert bob_item["allow_stranger_dm"] is False
    assert bob_item["allow_stranger_group_invite"] is False


# ══════════════════════════════════════════════════════════════════
#  3. 好友体系（申请、双向自动成友、60s 冷却、接受/拒绝、删好友）
# ══════════════════════════════════════════════════════════════════


def test_friend_request_validation_and_bilateral_auto_accept(im_env):
    """验证自加/目标冲突/不存在/禁用/系统拦截，以及双向申请在 BEGIN IMMEDIATE 内自动成友。"""
    c = im_env["client"]
    events = im_env["events"]

    # 禁加自己 / 缺参 / 冲突 / 超长 note
    assert c.post("/api/v1/im/friend-requests", headers=_hdr(1), json={"target_user_id": 1}).status_code == 400
    assert c.post("/api/v1/im/friend-requests", headers=_hdr(1), json={}).status_code == 400
    r_conflict = c.post(
        "/api/v1/im/friend-requests",
        headers=_hdr(1),
        json={"target_user_id": 2, "target_username": "carol"},
    )
    assert r_conflict.status_code == 400
    assert "E-IM-006" in r_conflict.json()["detail"]
    r_note = c.post(
        "/api/v1/im/friend-requests",
        headers=_hdr(1),
        json={"target_user_id": 2, "note": "x" * 101},
    )
    assert r_note.status_code == 400
    assert "E-IM-006" in r_note.json()["detail"]

    # 不存在 / 禁用 / 系统号 / plaza_official 均 404 E-AUTH-003
    for bad_uid in (999, 7, 8, 9):
        r_bad = c.post("/api/v1/im/friend-requests", headers=_hdr(1), json={"target_user_id": bad_uid})
        assert r_bad.status_code == 404
        assert "E-AUTH-003" in r_bad.json()["detail"]

    # 4 次无效参数 + 4 次无效用户已消耗 8 次配额，重置后继续测试成友全流程（限流由专门用例覆盖）
    im_env["limiters"]["friend_req"].reset("u:1")

    # Alice -> Bob 发出申请（201）
    r1 = c.post(
        "/api/v1/im/friend-requests",
        headers=_hdr(1),
        json={"target_username": "bob", "note": "一起学高数"},
    )
    assert r1.status_code == 201, r1.text
    b1 = r1.json()
    assert b1["auto_accepted"] is False
    assert b1["friend"] is None
    assert b1["request"]["status"] == "pending"
    assert b1["request"]["from_username"] == "alice"
    assert b1["request"]["to_username"] == "bob"
    req_id = b1["request"]["id"]
    assert any(
        uid == 2 and et == event_bus.IM_FRIEND_EVENT and data["action"] == "request_received" and not persist
        for uid, et, data, persist in events
    )

    # 重复发起幂等返回 200（同一 request id）
    r_dup = c.post("/api/v1/im/friend-requests", headers=_hdr(1), json={"target_user_id": 2})
    assert r_dup.status_code == 200
    assert r_dup.json()["request"]["id"] == req_id

    # 搜索状态：Alice 看 outgoing，Bob 看 incoming
    s_alice = c.get("/api/v1/im/users/search?q=bob", headers=_hdr(1)).json()["items"][0]
    assert s_alice["pending_request_direction"] == "outgoing"
    assert s_alice["pending_request_id"] == req_id
    s_bob = c.get("/api/v1/im/users/search?q=alice", headers=_hdr(2)).json()["items"][0]
    assert s_bob["pending_request_direction"] == "incoming"
    assert s_bob["pending_request_id"] == req_id

    # GET /friend-requests 视角
    fr_bob = c.get("/api/v1/im/friend-requests", headers=_hdr(2)).json()
    assert fr_bob["pending_incoming_count"] == 1
    assert fr_bob["incoming"][0]["id"] == req_id

    # 反向申请 Bob -> Alice：原子自动成友（200 auto_accepted=true）
    events.clear()
    r2 = c.post("/api/v1/im/friend-requests", headers=_hdr(2), json={"target_user_id": 1})
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["auto_accepted"] is True
    assert b2["request"]["id"] == req_id
    assert b2["request"]["status"] == "accepted"
    assert b2["friend"]["user_id"] == 1
    assert b2["friend"]["username"] == "alice"
    notified_accept = {
        uid for uid, et, data, persist in events
        if et == event_bus.IM_FRIEND_EVENT and data["action"] == "request_accepted" and not persist
    }
    assert notified_accept == {1, 2}

    # 已是好友再申返 400 E-IM-006
    r_again = c.post("/api/v1/im/friend-requests", headers=_hdr(1), json={"target_user_id": 2})
    assert r_again.status_code == 400
    assert "E-IM-006" in r_again.json()["detail"]


def test_friend_accept_reject_cooldown_and_delete_preserves_dm(im_env):
    """覆盖接受/拒绝鉴权、拒绝后 60s 冷却 429、好友列表排序与删好友保留历史 DM。"""
    c = im_env["client"]
    events = im_env["events"]
    store = im_env["im_store"]

    # Carol(3) -> Alice(1)
    r_req = c.post("/api/v1/im/friend-requests", headers=_hdr(3), json={"target_user_id": 1})
    assert r_req.status_code == 201
    req_id = r_req.json()["request"]["id"]

    # 非接收方(Bob=2 / 申请方本人 Carol=3) 无权 accept/reject -> 403 E-IM-002
    assert c.post(f"/api/v1/im/friend-requests/{req_id}/accept", headers=_hdr(2)).status_code == 403
    assert c.post(f"/api/v1/im/friend-requests/{req_id}/reject", headers=_hdr(3)).status_code == 403

    # Alice 拒绝 Carol
    events.clear()
    r_rej = c.post(f"/api/v1/im/friend-requests/{req_id}/reject", headers=_hdr(1))
    assert r_rej.status_code == 200
    assert r_rej.json()["request"]["status"] == "rejected"
    assert any(
        uid == 3 and et == event_bus.IM_FRIEND_EVENT and data["action"] == "request_rejected" and not persist
        for uid, et, data, persist in events
    )

    # 非 pending 再次 accept/reject -> 400 E-IM-005
    r_reaccept = c.post(f"/api/v1/im/friend-requests/{req_id}/accept", headers=_hdr(1))
    assert r_reaccept.status_code == 400
    assert "E-IM-005" in r_reaccept.json()["detail"]

    # 60s 内 Carol 再次申请 Alice -> 429 E-IM-012 + Retry-After
    r_cool = c.post("/api/v1/im/friend-requests", headers=_hdr(3), json={"target_user_id": 1})
    assert r_cool.status_code == 429
    assert "E-IM-012" in r_cool.json()["detail"]
    assert int(r_cool.headers.get("Retry-After", "0")) >= 1

    # 将 handled_at 拨回 61 秒前 → 允许重新申请
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=61)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    conn = store._connect()
    try:
        with conn:
            conn.execute("UPDATE im_friend_requests SET handled_at = ? WHERE id = ?", (old_ts, req_id))
    finally:
        conn.close()

    r_req2 = c.post("/api/v1/im/friend-requests", headers=_hdr(3), json={"target_user_id": 1})
    assert r_req2.status_code == 201
    req_id2 = r_req2.json()["request"]["id"]

    # Alice 同意 Carol
    r_acc = c.post(f"/api/v1/im/friend-requests/{req_id2}/accept", headers=_hdr(1))
    assert r_acc.status_code == 200
    assert r_acc.json()["friend"]["user_id"] == 3
    assert r_acc.json()["request"]["status"] == "accepted"

    # 再加 Dave(4) 并建立与 Carol 的 DM，验证好友列表按 username ASC 且带 dm_conversation_id
    r_d = c.post("/api/v1/im/friend-requests", headers=_hdr(4), json={"target_user_id": 1})
    c.post(f"/api/v1/im/friend-requests/{r_d.json()['request']['id']}/accept", headers=_hdr(1))

    r_dm = c.post("/api/v1/im/conversations/dm", headers=_hdr(1), json={"target_user_id": 3})
    assert r_dm.status_code == 201
    dm_id = r_dm.json()["conversation"]["id"]

    friends = c.get("/api/v1/im/friends", headers=_hdr(1)).json()["items"]
    assert [f["username"] for f in friends] == ["carol", "dave"]
    assert friends[0]["dm_conversation_id"] == dm_id
    assert friends[1]["dm_conversation_id"] is None

    # 删好友：双向删除 + 推送 friend_removed + 幂等 + 不删历史 DM
    events.clear()
    r_del = c.delete("/api/v1/im/friends/3", headers=_hdr(1))
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True, "friend_user_id": 3}
    assert any(
        uid == 3 and et == event_bus.IM_FRIEND_EVENT and data["action"] == "friend_removed" and not persist
        for uid, et, data, persist in events
    )
    # 幂等再删
    r_del2 = c.delete("/api/v1/im/friends/3", headers=_hdr(1))
    assert r_del2.status_code == 200
    assert r_del2.json() == {"deleted": False, "friend_user_id": 3}
    # 历史 DM 仍在
    assert c.get(f"/api/v1/im/conversations/{dm_id}", headers=_hdr(1)).status_code == 200


def test_accept_friend_request_rejects_disabled_requester(im_env):
    """申请方发出申请后被禁用 → 接收方点击同意应返 400 E-IM-005。"""
    c = im_env["client"]
    r_req = c.post("/api/v1/im/friend-requests", headers=_hdr(4), json={"target_user_id": 1})
    req_id = r_req.json()["request"]["id"]

    # 禁用 Dave(4)
    conn = sqlite3.connect(str(im_env["kg_dir"] / "knowledge.db"))
    try:
        with conn:
            conn.execute("UPDATE users SET status = 'disabled' WHERE id = 4")
    finally:
        conn.close()

    r_acc = c.post(f"/api/v1/im/friend-requests/{req_id}/accept", headers=_hdr(1))
    assert r_acc.status_code == 400
    assert "E-IM-005" in r_acc.json()["detail"]


# ══════════════════════════════════════════════════════════════════
#  4. DM 私聊（隐私强拦截、幂等并发、已注销用户回落）
# ══════════════════════════════════════════════════════════════════


def test_dm_stranger_privacy_block_idempotency_and_concurrency(im_env):
    """测试陌生人私聊拦截 403 E-IM-003 含 blocked_users、成友放行、解友后既有 DM 仍 200、并发唯一。"""
    c = im_env["client"]

    # 禁自聊 / 禁禁用号
    assert c.post("/api/v1/im/conversations/dm", headers=_hdr(1), json={"target_user_id": 1}).status_code == 400
    assert c.post("/api/v1/im/conversations/dm", headers=_hdr(1), json={"target_user_id": 7}).status_code == 404

    # Bob 关闭陌生人私聊
    c.patch("/api/v1/im/settings", headers=_hdr(2), json={"allow_stranger_dm": False})

    # Alice(陌生人) 发起新 DM → 403 E-IM-003 + blocked_users
    r_blk = c.post("/api/v1/im/conversations/dm", headers=_hdr(1), json={"target_user_id": 2})
    assert r_blk.status_code == 403
    body = r_blk.json()
    assert "E-IM-003" in body["detail"]
    assert body["blocked_users"] == [{"user_id": 2, "username": "bob"}]

    # 双方成为好友后可建 DM（201）
    fr = c.post("/api/v1/im/friend-requests", headers=_hdr(1), json={"target_user_id": 2}).json()["request"]
    c.post(f"/api/v1/im/friend-requests/{fr['id']}/accept", headers=_hdr(2))

    r_ok = c.post("/api/v1/im/conversations/dm", headers=_hdr(1), json={"target_user_id": 2})
    assert r_ok.status_code == 201
    dm_id = r_ok.json()["conversation"]["id"]
    assert r_ok.json()["conversation"]["display_name"] == "bob"

    # 删除好友后（Bob 仍关陌生人私聊），既有 DM 幂等返回 200（允许打开看历史）
    c.delete("/api/v1/im/friends/2", headers=_hdr(1))
    r_exist = c.post("/api/v1/im/conversations/dm", headers=_hdr(1), json={"target_user_id": 2})
    assert r_exist.status_code == 200
    assert r_exist.json()["conversation"]["id"] == dm_id

    # 并发双方同时对 Carol(3) 与 Dave(4) 建 DM：严格只产生一条会话
    store = im_env["im_store"]

    def _open_dm(pair: tuple[int, int]):
        a, b = pair
        conv, _created = store.open_dm(a, target_user_id=b)
        return conv["id"]

    with ThreadPoolExecutor(max_workers=4) as ex:
        ids = list(ex.map(_open_dm, [(3, 4), (4, 3), (3, 4), (4, 3)]))
    assert len(set(ids)) == 1


def test_dm_deleted_peer_falls_back_to_deleted_user_name(im_env):
    """对方删号（users 缺失且 im_members 已删对方行）时，DM 仍按 dm_pair_key 展示「已注销用户」。"""
    c = im_env["client"]
    r_dm = c.post("/api/v1/im/conversations/dm", headers=_hdr(1), json={"target_user_id": 4})
    dm_id = r_dm.json()["conversation"]["id"]

    # 模拟后台删号效果：删 users(4)、删 im_members(4)、归档 DM
    kconn = sqlite3.connect(str(im_env["kg_dir"] / "knowledge.db"))
    try:
        with kconn:
            kconn.execute("DELETE FROM users WHERE id = 4")
    finally:
        kconn.close()

    iconn = im_env["im_store"]._connect()
    try:
        with iconn:
            iconn.execute("UPDATE im_conversations SET archived = 1 WHERE id = ?", (dm_id,))
            iconn.execute("DELETE FROM im_members WHERE conversation_id = ? AND user_id = 4", (dm_id,))
    finally:
        iconn.close()

    convs = c.get("/api/v1/im/conversations?type=dm", headers=_hdr(1)).json()["items"]
    dm = next(x for x in convs if x["id"] == dm_id)
    assert dm["archived"] is True
    assert dm["display_name"] == "已注销用户"


# ══════════════════════════════════════════════════════════════════
#  5. 自建群（隐私整次原子拦截、改名、拉人、踢人、确定性继承与解散）
# ══════════════════════════════════════════════════════════════════


def test_group_create_privacy_block_and_full_lifecycle(im_env):
    """完整测试自建群：隐私原子拦截、单人/多人建群、改名、拉人、踢人、群主退群确定性继承、最后一人退群清盘、群主解散清盘。"""
    c = im_env["client"]
    events = im_env["events"]
    im_dir = im_env["im_dir"]

    # Carol 关闭陌生人拉群
    c.patch("/api/v1/im/settings", headers=_hdr(3), json={"allow_stranger_group_invite": False})

    # 名称为空或超 40 字 -> 400 E-IM-006
    assert c.post("/api/v1/im/conversations/group", headers=_hdr(1), json={"name": "   "}).status_code == 400
    assert c.post("/api/v1/im/conversations/group", headers=_hdr(1), json={"name": "群" * 41}).status_code == 400

    # Alice 拉 Bob(允许) + Carol(禁止) 建群 → 整次原子拒绝 403 E-IM-004 附 blocked_users
    r_blk = c.post(
        "/api/v1/im/conversations/group",
        headers=_hdr(1),
        json={"name": "算法讨论群", "member_user_ids": [2, 3]},
    )
    assert r_blk.status_code == 403
    assert "E-IM-004" in r_blk.json()["detail"]
    assert r_blk.json()["blocked_users"] == [{"user_id": 3, "username": "carol"}]
    # 数据库中未建出残群
    assert c.get("/api/v1/im/conversations?type=group", headers=_hdr(1)).json()["items"] == []

    # Alice 拉 Bob + 重复自己建群（创建者去重保留 owner）→ 201
    events.clear()
    r_grp = c.post(
        "/api/v1/im/conversations/group",
        headers=_hdr(1),
        json={"name": "  高数学习群  ", "member_user_ids": [1, 2], "member_usernames": ["dave"]},
    )
    assert r_grp.status_code == 201, r_grp.text
    grp_id = r_grp.json()["conversation"]["id"]
    assert r_grp.json()["conversation"]["display_name"] == "高数学习群"
    assert r_grp.json()["conversation"]["owner_id"] == 1
    assert {m["user_id"]: m["role"] for m in r_grp.json()["members"]} == {
        1: "owner",
        2: "member",
        4: "member",
    }
    notified_created = {
        uid for uid, et, data, persist in events
        if et == event_bus.IM_CONVERSATION_UPDATED and data["action"] == "created" and not persist
    }
    assert notified_created == {1, 2, 4}

    # 非群主改名 -> 403；群主改名 -> 200
    assert c.patch(f"/api/v1/im/conversations/{grp_id}", headers=_hdr(2), json={"name": "改名"}).status_code == 403
    r_ren = c.patch(f"/api/v1/im/conversations/{grp_id}", headers=_hdr(1), json={"name": "高数冲刺群"})
    assert r_ren.status_code == 200
    assert r_ren.json()["conversation"]["display_name"] == "高数冲刺群"

    # 拉人隐私拦截：Bob 拉 Carol(非好友且关闭陌生人拉群) -> 403 E-IM-004
    r_add_blk = c.post(
        f"/api/v1/im/conversations/{grp_id}/members",
        headers=_hdr(2),
        json={"user_ids": [3]},
    )
    assert r_add_blk.status_code == 403
    assert "E-IM-004" in r_add_blk.json()["detail"]
    assert r_add_blk.json()["blocked_users"] == [{"user_id": 3, "username": "carol"}]

    # 拉入新成员 legacy_user(6)，同时传已在群的 Bob(2) 应自动过滤；新成员 last_read_seq 初始化为 conv.last_seq
    iconn = im_env["im_store"]._connect()
    try:
        with iconn:
            iconn.execute("UPDATE im_conversations SET last_seq = 5 WHERE id = ?", (grp_id,))
    finally:
        iconn.close()

    r_add = c.post(
        f"/api/v1/im/conversations/{grp_id}/members",
        headers=_hdr(2),
        json={"user_ids": [2, 6]},
    )
    assert r_add.status_code == 200
    assert r_add.json()["added_user_ids"] == [6]
    # 校验新成员游标已设为 last_seq=5（即未读=0）
    conv6 = c.get(f"/api/v1/im/conversations/{grp_id}", headers=_hdr(6)).json()["conversation"]
    assert conv6["last_read_seq"] == 5 and conv6["unread_count"] == 0

    # 非群主踢人 -> 403；群主踢不在群者 -> 404 E-IM-006；群主踢 legacy_user(6) -> 200
    assert c.delete(f"/api/v1/im/conversations/{grp_id}/members/4", headers=_hdr(2)).status_code == 403
    r_kick_miss = c.delete(f"/api/v1/im/conversations/{grp_id}/members/3", headers=_hdr(1))
    assert r_kick_miss.status_code == 404
    assert "E-IM-006" in r_kick_miss.json()["detail"]

    events.clear()
    r_kick = c.delete(f"/api/v1/im/conversations/{grp_id}/members/6", headers=_hdr(1))
    assert r_kick.status_code == 200
    assert r_kick.json() == {"removed_user_id": 6, "dissolved": False, "new_owner_id": None}
    # 原成员 + 被踢者 6 均收到通知
    notified_kick = {
        uid for uid, et, data, _ in events
        if et == event_bus.IM_CONVERSATION_UPDATED and data["action"] == "member_removed"
    }
    assert 6 in notified_kick and {1, 2, 4} <= notified_kick

    # 群主(Alice=1) 主动退群：Bob(2) 与 Dave(4) 同 joined_at，按 (joined_at ASC, user_id ASC) 确定性转让给 Bob(2)
    r_leave_owner = c.delete(f"/api/v1/im/conversations/{grp_id}/members/1", headers=_hdr(1))
    assert r_leave_owner.status_code == 200
    assert r_leave_owner.json() == {"removed_user_id": 1, "dissolved": False, "new_owner_id": 2}

    detail_after = c.get(f"/api/v1/im/conversations/{grp_id}", headers=_hdr(2)).json()
    assert detail_after["conversation"]["owner_id"] == 2
    assert {m["user_id"]: m["role"] for m in detail_after["members"]} == {2: "owner", 4: "member"}

    # Dave(4) 退群，剩下 Bob(2) 一人；挂一个测试附件目录后 Bob 退群 → 原子解散并清盘
    assert c.delete(f"/api/v1/im/conversations/{grp_id}/members/4", headers=_hdr(4)).json()["dissolved"] is False
    att_dir = im_dir / "files" / grp_id
    att_dir.mkdir(parents=True, exist_ok=True)
    (att_dir / "a.txt").write_text("hi", encoding="utf-8")

    r_last = c.delete(f"/api/v1/im/conversations/{grp_id}/members/2", headers=_hdr(2))
    assert r_last.status_code == 200
    assert r_last.json() == {"removed_user_id": 2, "dissolved": True, "new_owner_id": None}
    assert not att_dir.exists()
    assert c.get(f"/api/v1/im/conversations/{grp_id}", headers=_hdr(2)).status_code == 404

    # 重置建群限流器（前面已测过 4 次建群端点）后继续测单人建空群、确定性顺位继承与解散
    im_env["limiters"]["group_create"].reset("u:1")

    # 单人建空群 + 群主主动解散（非群主 403，群主 200 并清盘）
    r_empty_grp = c.post("/api/v1/im/conversations/group", headers=_hdr(1), json={"name": "单人备忘群"})
    assert r_empty_grp.status_code == 201
    assert len(r_empty_grp.json()["members"]) == 1
    assert r_empty_grp.json()["members"][0]["role"] == "owner"

    # 群主退群确定性继承：早加入的 Dave(4) 优先级高于晚加入但 ID 更小的 Bob(2)
    r_order = c.post("/api/v1/im/conversations/group", headers=_hdr(1), json={"name": "顺位群", "member_user_ids": [4]})
    order_id = r_order.json()["conversation"]["id"]
    # 稍后再拉 Bob(2)
    c.post(f"/api/v1/im/conversations/{order_id}/members", headers=_hdr(1), json={"user_ids": [2]})
    r_tr = c.delete(f"/api/v1/im/conversations/{order_id}/members/1", headers=_hdr(1))
    assert r_tr.status_code == 200
    assert r_tr.json()["new_owner_id"] == 4

    r_solo = c.post("/api/v1/im/conversations/group", headers=_hdr(1), json={"name": "自习室", "member_user_ids": [2]})
    solo_id = r_solo.json()["conversation"]["id"]
    solo_dir = im_dir / "files" / solo_id
    solo_dir.mkdir(parents=True, exist_ok=True)
    (solo_dir / "f.bin").write_bytes(b"123")

    assert c.delete(f"/api/v1/im/conversations/{solo_id}", headers=_hdr(2)).status_code == 403
    r_dis = c.delete(f"/api/v1/im/conversations/{solo_id}", headers=_hdr(1))
    assert r_dis.status_code == 200
    assert r_dis.json() == {"deleted": True, "conversation_id": solo_id}
    assert not solo_dir.exists()
    assert c.get(f"/api/v1/im/conversations/{solo_id}", headers=_hdr(1)).status_code == 404


# ══════════════════════════════════════════════════════════════════
#  6. 知识库协作群 library_group（以 knowledge.db 为唯一真值源）
# ══════════════════════════════════════════════════════════════════


def test_library_group_backed_by_knowledge_db_live_truth(im_env):
    """验证 library_group：拒绝 public_viewer、读期自动对齐共享库、实时库名、移除成员立即 403、删库自动归档。"""
    c = im_env["client"]
    lib_store = im_env["lib_store"]

    # Alice 创建两个库（留一个保底，另一个可测删库）
    lib_keep = lib_store.create_library(user_id=1, name="保底库", visibility="private", is_default=True)
    lib_pub = lib_store.create_library(user_id=1, name="线性代数协作库", subject="数学", visibility="public")
    lib_id = lib_pub["id"]

    # 1. 公开访客 Carol(3) 调 POST /conversations/library/{id} -> 403 E-IM-002
    r_pv = c.post(f"/api/v1/im/conversations/library/{lib_id}", headers=_hdr(3))
    assert r_pv.status_code == 403
    assert "E-IM-002" in r_pv.json()["detail"]

    # 2. 不存在的库 -> 404 E-IM-002；私有库非成员 -> 403 E-IM-002
    r_nf = c.post("/api/v1/im/conversations/library/lib_nope", headers=_hdr(1))
    assert r_nf.status_code == 404
    assert "E-IM-002" in r_nf.json()["detail"]
    r_priv = c.post(f"/api/v1/im/conversations/library/{lib_keep['id']}", headers=_hdr(2))
    assert r_priv.status_code == 403
    assert "E-IM-002" in r_priv.json()["detail"]

    # 3. 尚未邀请他人（总人数=1）：GET /conversations 不自动建 library_group
    r_list0 = c.get("/api/v1/im/conversations", headers=_hdr(1))
    assert r_list0.status_code == 200
    assert r_list0.json()["current_user_id"] == 1
    assert r_list0.json()["items"] == []

    # 单人所有者可主动提前开启保底库的协作群（200），开启后出现在列表
    r_solo_lib = c.post(f"/api/v1/im/conversations/library/{lib_keep['id']}", headers=_hdr(1))
    assert r_solo_lib.status_code == 200
    assert r_solo_lib.json()["conversation"]["library_id"] == lib_keep["id"]
    assert len(r_solo_lib.json()["members"]) == 1

    # 4. 邀请 Bob(2) 加入 lib_pub（总人数=2）→ 无需任何 IM 回调，GET /conversations 读期自动对齐建群
    collab_mod.add_or_update_member(lib_id, owner_id=1, username="bob", role="editor", store=lib_store)

    r_list_bob = c.get("/api/v1/im/conversations?type=library_group", headers=_hdr(2))
    assert r_list_bob.status_code == 200
    items_bob = r_list_bob.json()["items"]
    assert len(items_bob) == 1
    lg = items_bob[0]
    lg_id = lg["id"]
    assert lg["type"] == "library_group"
    assert lg["library_id"] == lib_id
    assert lg["display_name"] == "线性代数协作库"
    assert lg["archived"] is False

    # POST /conversations/library/{id} 幂等返回同一会话与实时成员列表
    r_open = c.post(f"/api/v1/im/conversations/library/{lib_id}", headers=_hdr(1))
    assert r_open.status_code == 200
    assert r_open.json()["conversation"]["id"] == lg_id
    assert {m["user_id"]: m["role"] for m in r_open.json()["members"]} == {1: "owner", 2: "member"}

    # library_group 禁止手动改名/拉人/踢人/解散 -> 400 E-IM-006
    assert c.patch(f"/api/v1/im/conversations/{lg_id}", headers=_hdr(1), json={"name": "新名"}).status_code == 400
    assert c.post(f"/api/v1/im/conversations/{lg_id}/members", headers=_hdr(1), json={"user_ids": [3]}).status_code == 400
    assert c.delete(f"/api/v1/im/conversations/{lg_id}/members/2", headers=_hdr(1)).status_code == 400
    assert c.delete(f"/api/v1/im/conversations/{lg_id}", headers=_hdr(1)).status_code == 400

    # 5. 库改名实时反映在 display_name
    lib_store.update_library(lib_id, name="线性代数 2026 精华版", actor_id=1)
    assert c.get(f"/api/v1/im/conversations/{lg_id}", headers=_hdr(2)).json()["conversation"]["display_name"] == "线性代数 2026 精华版"
    alice_lgs = c.get("/api/v1/im/conversations?type=library_group", headers=_hdr(1)).json()["items"]
    assert next(x for x in alice_lgs if x["id"] == lg_id)["display_name"] == "线性代数 2026 精华版"

    # 6. 移除 Bob(2) 协作者资格 → 立即生效：Bob 拉列表跳过、查详情 403 E-IM-002
    collab_mod.remove_member(lib_id, owner_id=1, member_user_id=2, store=lib_store)
    assert c.get("/api/v1/im/conversations?type=library_group", headers=_hdr(2)).json()["items"] == []
    r_denied = c.get(f"/api/v1/im/conversations/{lg_id}", headers=_hdr(2))
    assert r_denied.status_code == 403
    assert "E-IM-002" in r_denied.json()["detail"]

    # 7. 删除知识库 → 对原有参与者 Alice 自动归档（archived=True，display_name 回落 conv.name）
    lib_store.delete_library(lib_id, owner_id=1)
    r_arch = c.get("/api/v1/im/conversations?type=library_group", headers=_hdr(1))
    assert r_arch.status_code == 200
    arch_item = next(x for x in r_arch.json()["items"] if x["id"] == lg_id)
    assert arch_item["archived"] is True
    assert arch_item["display_name"] == "线性代数 2026 精华版"

    # 无效 type 过滤返回 400 E-IM-006
    r_bad_type = c.get("/api/v1/im/conversations?type=invalid", headers=_hdr(1))
    assert r_bad_type.status_code == 400
    assert "E-IM-006" in r_bad_type.json()["detail"]


# ══════════════════════════════════════════════════════════════════
#  7. 限流 429 [E-IM-012] + Retry-After
# ══════════════════════════════════════════════════════════════════


def test_im_rate_limiters_return_429_with_retry_after(im_env, monkeypatch):
    """搜索 / 好友申请 / 建群超限时返回 429 [E-IM-012] + Retry-After。"""
    from app.api.v1 import im as im_api

    c = im_env["client"]

    # 搜索限流（设为 2 次）
    monkeypatch.setattr(im_api, "im_search_limiter", rl_mod.RateLimiter(max_requests=2, window_seconds=60))
    assert c.get("/api/v1/im/users/search?q=bob", headers=_hdr(1)).status_code == 200
    assert c.get("/api/v1/im/users/search?q=bob", headers=_hdr(1)).status_code == 200
    r_s = c.get("/api/v1/im/users/search?q=bob", headers=_hdr(1))
    assert r_s.status_code == 429
    assert "E-IM-012" in r_s.json()["detail"]
    assert int(r_s.headers.get("Retry-After", "0")) >= 1

    # 好友申请限流（设为 1 次）
    monkeypatch.setattr(im_api, "im_friend_req_limiter", rl_mod.RateLimiter(max_requests=1, window_seconds=300))
    assert c.post("/api/v1/im/friend-requests", headers=_hdr(1), json={"target_user_id": 2}).status_code == 201
    r_f = c.post("/api/v1/im/friend-requests", headers=_hdr(1), json={"target_user_id": 3})
    assert r_f.status_code == 429
    assert "E-IM-012" in r_f.json()["detail"]
    assert int(r_f.headers.get("Retry-After", "0")) >= 1

    # 建群限流（设为 1 次）
    monkeypatch.setattr(im_api, "im_group_create_limiter", rl_mod.RateLimiter(max_requests=1, window_seconds=300))
    assert c.post("/api/v1/im/conversations/group", headers=_hdr(1), json={"name": "群1"}).status_code == 201
    r_g = c.post("/api/v1/im/conversations/group", headers=_hdr(1), json={"name": "群2"})
    assert r_g.status_code == 429
    assert "E-IM-012" in r_g.json()["detail"]
    assert int(r_g.headers.get("Retry-After", "0")) >= 1


# ══════════════════════════════════════════════════════════════════
#  8. Review 回归：knowledge.db 瞬态故障 fail-closed、移除成员惰性清理、并发成友与容量边界
# ══════════════════════════════════════════════════════════════════


def test_transient_knowledge_db_error_never_archives_library_group_and_fails_closed(im_env, monkeypatch):
    """knowledge.db 瞬态读取失败时：绝不将活跃 library_group 误标 archived=1，详情 503 且成员列表返空。"""
    c = im_env["client"]
    lib_store = im_env["lib_store"]
    im_store = im_env["im_store"]

    lib = lib_store.create_library(user_id=1, name="核心架构库", visibility="private", is_default=True)
    collab_mod.add_or_update_member(lib["id"], owner_id=1, username="bob", role="editor", store=lib_store)

    r_open = c.post(f"/api/v1/im/conversations/library/{lib['id']}", headers=_hdr(1))
    assert r_open.status_code == 200
    lg_id = r_open.json()["conversation"]["id"]
    # Bob 也打开一次，写入 im_members 游标
    assert c.post(f"/api/v1/im/conversations/library/{lib['id']}", headers=_hdr(2)).status_code == 200

    # 模拟 knowledge.db 瞬态连接故障（锁超时 / I/O 失败）
    monkeypatch.setattr(im_store, "_connect_knowledge_ro", lambda: None)

    # 1. list_conversations 绝不误归档，且对未验证的 library_group fail-closed
    r_list = c.get("/api/v1/im/conversations?type=library_group", headers=_hdr(1))
    assert r_list.status_code == 200
    assert r_list.json()["items"] == []

    # 2. get_conversation_detail fail-closed 返回 503，绝不误归档
    r_detail = c.get(f"/api/v1/im/conversations/{lg_id}", headers=_hdr(1))
    assert r_detail.status_code == 503

    # 3. list_active_member_ids fail-closed 返回空列表
    assert im_store.list_active_member_ids(lg_id) == []

    # 4. 数据库中该会话仍为 archived = 0
    conn = im_store._connect()
    try:
        archived_val = conn.execute(
            "SELECT archived FROM im_conversations WHERE id = ?", (lg_id,)
        ).fetchone()["archived"]
        assert archived_val == 0
    finally:
        conn.close()


def test_removed_library_collaborator_lazily_pruned_and_denied_after_library_delete(im_env):
    """移除协作者后经 IM 访问惰性清理 im_members；随后删库归档时被移除者仍无法重新获得只读访问权。"""
    c = im_env["client"]
    lib_store = im_env["lib_store"]

    lib_store.create_library(user_id=1, name="保底库", visibility="private", is_default=True)
    lib = lib_store.create_library(user_id=1, name="临时共享库", visibility="private")
    lib_id = lib["id"]
    collab_mod.add_or_update_member(lib_id, owner_id=1, username="bob", role="editor", store=lib_store)
    collab_mod.add_or_update_member(lib_id, owner_id=1, username="carol", role="viewer", store=lib_store)

    # 三人全部进入协作群（均产生 im_members 游标）
    lg_id = c.post(f"/api/v1/im/conversations/library/{lib_id}", headers=_hdr(1)).json()["conversation"]["id"]
    assert c.post(f"/api/v1/im/conversations/library/{lib_id}", headers=_hdr(2)).status_code == 200
    assert c.post(f"/api/v1/im/conversations/library/{lib_id}", headers=_hdr(3)).status_code == 200

    # 移除 Bob(2) 与 Carol(3)
    collab_mod.remove_member(lib_id, owner_id=1, member_user_id=2, store=lib_store)
    collab_mod.remove_member(lib_id, owner_id=1, member_user_id=3, store=lib_store)

    # Bob 调 GET /conversations 触发自身游标惰性清理；Alice 调 GET /conversations/{id} 触发全群失效游标清理（清掉 Carol）
    assert c.get("/api/v1/im/conversations?type=library_group", headers=_hdr(2)).json()["items"] == []
    assert c.get(f"/api/v1/im/conversations/{lg_id}", headers=_hdr(1)).status_code == 200

    # 随后 Alice 删除知识库
    lib_store.delete_library(lib_id, owner_id=1)

    # Alice 仍可看到已归档会话；被提前移除的 Bob 与 Carol 均不可见且详情 403
    alice_items = c.get("/api/v1/im/conversations?type=library_group", headers=_hdr(1)).json()["items"]
    assert any(x["id"] == lg_id and x["archived"] is True for x in alice_items)

    for removed_uid in (2, 3):
        assert c.get("/api/v1/im/conversations?type=library_group", headers=_hdr(removed_uid)).json()["items"] == []
        r_den = c.get(f"/api/v1/im/conversations/{lg_id}", headers=_hdr(removed_uid))
        assert r_den.status_code == 403
        assert "E-IM-002" in r_den.json()["detail"]


def test_concurrent_bilateral_friend_requests_atomic_and_note_null_accepted(im_env):
    """多线程并发双向加好友严格原子成友（唯一好友行、无残留 pending），且 note=null 可正常受理。"""
    c = im_env["client"]
    store = im_env["im_store"]

    # note=None 不应 422
    r_null = c.post(
        "/api/v1/im/friend-requests",
        headers=_hdr(1),
        json={"target_user_id": 2, "note": None},
    )
    assert r_null.status_code == 201, r_null.text
    assert r_null.json()["request"]["note"] == ""

    # 并发双向申请 Carol(3) <-> Dave(4)
    def _send(pair: tuple[int, int]):
        a, b = pair
        try:
            body, code = store.send_friend_request(a, target_user_id=b, note="hi")
            return ("ok", code, body["auto_accepted"])
        except Exception as exc:  # noqa: BLE001
            # 另一线程已完成成友后，迟到的同向重试允许命中「已是好友」业务异常
            return ("err", type(exc).__name__, str(exc))

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(_send, [(3, 4), (4, 3), (3, 4), (4, 3)]))

    assert any(r[0] == "ok" and r[2] is True for r in results), f"未触发双向自动成友: {results}"

    conn = store._connect()
    try:
        f_cnt = conn.execute(
            "SELECT COUNT(*) FROM im_friendships WHERE user_low_id = 3 AND user_high_id = 4"
        ).fetchone()[0]
        p_cnt = conn.execute(
            "SELECT COUNT(*) FROM im_friend_requests"
            " WHERE status = 'pending' AND ((from_user_id=3 AND to_user_id=4) OR (from_user_id=4 AND to_user_id=3))"
        ).fetchone()[0]
        assert f_cnt == 1
        assert p_cnt == 0
    finally:
        conn.close()


def test_group_invite_batch_cap_50_and_total_member_cap_200(im_env):
    """单次受邀超过 50 人与群总人数超过 200 人均返回 400 [E-IM-006]。"""
    c = im_env["client"]
    kg_db = im_env["kg_dir"] / "knowledge.db"

    # 批量造 205 个活跃用户（id=101..305）
    kconn = sqlite3.connect(str(kg_db))
    try:
        with kconn:
            kconn.executemany(
                "INSERT INTO users (id, username, password_hash, status, role)"
                " VALUES (?, ?, 'h', 'active', 'user')",
                [(uid, f"bulk_u_{uid}") for uid in range(101, 306)],
            )
    finally:
        kconn.close()

    # 1. 建群单次受邀 51 人 -> 400 E-IM-006
    r_51 = c.post(
        "/api/v1/im/conversations/group",
        headers=_hdr(1),
        json={"name": "超大群", "member_user_ids": list(range(101, 152))},
    )
    assert r_51.status_code == 400
    assert "E-IM-006" in r_51.json()["detail"]

    # 2. 建空群后通过 4 批拉满 200 人（含群主共 200），第 201 人被拒 400 E-IM-006
    im_env["limiters"]["group_create"].reset("u:1")
    grp_id = c.post(
        "/api/v1/im/conversations/group",
        headers=_hdr(1),
        json={"name": "满员测试群"},
    ).json()["conversation"]["id"]

    # 单次拉 51 人 -> 400 E-IM-006
    r_add51 = c.post(
        f"/api/v1/im/conversations/{grp_id}/members",
        headers=_hdr(1),
        json={"user_ids": list(range(101, 152))},
    )
    assert r_add51.status_code == 400
    assert "E-IM-006" in r_add51.json()["detail"]

    # 分 4 批拉入 50 + 50 + 50 + 49 = 199 人（加上群主正好 200）
    for start, end in ((101, 151), (151, 201), (201, 251), (251, 300)):
        r_ok = c.post(
            f"/api/v1/im/conversations/{grp_id}/members",
            headers=_hdr(1),
            json={"user_ids": list(range(start, end))},
        )
        assert r_ok.status_code == 200, r_ok.text

    # 再拉 1 人（总计 201）-> 400 E-IM-006
    r_over200 = c.post(
        f"/api/v1/im/conversations/{grp_id}/members",
        headers=_hdr(1),
        json={"user_ids": [300]},
    )
    assert r_over200.status_code == 400
    assert "E-IM-006" in r_over200.json()["detail"]

