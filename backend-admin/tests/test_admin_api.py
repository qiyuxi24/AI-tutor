"""运维后台 API 测试：登录 / 用户管理 / 管理员账户 / 审计日志。

用临时 sqlite 文件冒充主系统库（users + 图谱 nodes/edges），并把各数据目录一并
指到 tmp_path，绝不触碰真实 data/ 与 backend/data/。

运行：
    cd backend-admin
    venv/Scripts/python.exe -m pytest tests -q
"""
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.admin_auth import hash_password, verify_password
from app.core.config import settings
from app.core.db import init_db, llm_usage_summary


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "knowledge.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            username      TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at    TEXT DEFAULT (datetime('now')),
            role          TEXT DEFAULT 'user',
            status        TEXT DEFAULT 'active',
            last_login_at TEXT
        );
        INSERT INTO users (username, password_hash, role, status)
            VALUES ('alice', 'placeholder', 'user', 'active'),
                   ('bob',   'placeholder', 'user', 'active');

        CREATE TABLE nodes (
            id        TEXT PRIMARY KEY,
            name      TEXT NOT NULL,
            file_path TEXT NOT NULL,
            mastery   INTEGER DEFAULT 0,
            user_id   INTEGER
        );
        CREATE TABLE edges (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            from_node TEXT,
            to_node   TEXT,
            user_id   INTEGER
        );
        INSERT INTO nodes (id, name, file_path, mastery, user_id) VALUES
            ('n1', '节点一', 'nodes/n1.md', 80, 1),
            ('n2', '节点二', 'nodes/n2.md', 10, 1),
            ('n3', '别人节点', 'nodes/n3.md', 0, 2);
        INSERT INTO edges (from_node, to_node, user_id) VALUES ('n1', 'n2', 1);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(settings, "db_path", str(db))
    monkeypatch.setattr(settings, "default_admin_password", "admin123")
    # lifespan 会校验密钥非仓库默认值 → 测试给一个自定义值（真实部署由 ADMIN_SECRET_KEY 提供）
    monkeypatch.setattr(settings, "secret_key", "test-admin-secret")
    # 数据目录也必须指到 tmp：删号用例会 rmtree 这些路径
    monkeypatch.setattr(settings, "backend_data_dir", str(tmp_path / "backend_data"))
    monkeypatch.setattr(settings, "records_dir", str(tmp_path / "records"))
    monkeypatch.setattr(settings, "conversations_db", str(tmp_path / "conversations.db"))
    # 头像目录同理：不指到 tmp 的话，"删号清头像"的断言会去删开发机上真实的头像文件
    monkeypatch.setattr(settings, "profiles_dir", str(tmp_path / "profiles"))
    # IM 存储目录同理：绝不触碰开发机真实 data/im/
    monkeypatch.setattr(settings, "im_dir", str(tmp_path / "im"))
    init_db()

    # 记录型库（agent_runs + llm_usage；主系统落 backend/app/data/agent_runs）
    runs_db = tmp_path / "records" / "agent_runs" / "agent_runs.db"
    runs_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(runs_db))
    conn.executescript(
        """
        CREATE TABLE agent_runs (run_id TEXT PRIMARY KEY, user_id INTEGER);
        INSERT INTO agent_runs VALUES ('r1', 1), ('r2', 1), ('r3', 2);

        -- 调用级 token 真值（主系统 core/llm/usage.py 落库）：命中/输入/输出三个维度
        CREATE TABLE llm_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL, kind TEXT, model TEXT, user_id INTEGER, run_id TEXT,
            prompt_tokens INTEGER, completion_tokens INTEGER,
            cached_tokens INTEGER, reasoning_tokens INTEGER, duration_ms INTEGER
        );
        INSERT INTO llm_usage
            (ts, kind, model, user_id, prompt_tokens, completion_tokens, cached_tokens)
            VALUES (strftime('%s','now') + 0, 'agent_loop',    'MiniMax-M3', 1, 1000, 100, 200),
                   (strftime('%s','now') + 0, 'agent_loop',    'MiniMax-M3', 2, 3000, 200, 100),
                   (strftime('%s','now') + 0, 'quiz_generate', 'MiniMax-M3', 1, 1000,   0, 900);

        -- 待投递通知（主系统 core/notices.py 落库，A2-3）：含题目正文等用户内容，
        -- 删号必须一并清 —— 它同样按 user_id 分区、同样不带 FK 级联
        CREATE TABLE pending_notices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL, kind TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL,
            delivered_at REAL
        );
        INSERT INTO pending_notices (user_id, kind, payload, created_at)
            VALUES (1, 'quiz_ready', '{"node_id":"n1"}', 0),
                   (2, 'quiz_ready', '{"node_id":"n2"}', 0);
        """
    )
    conn.commit()
    conn.close()

    from app.main import app

    with TestClient(app) as c:
        yield c


def _auth(client) -> dict:
    r = client.post(
        "/api/v1/admin/login", json={"username": "admin", "password": "admin123"}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _login(client, username: str, password: str) -> dict:
    r = client.post(
        "/api/v1/admin/login", json={"username": username, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ---------- 配置安全 ----------

def test_require_secret_key_rejects_repo_default():
    """未配置 ADMIN_SECRET_KEY → 拒绝启动（默认密钥公开在源码里，任何人可伪造后台 JWT）。"""
    from app.core.config import DEFAULT_ADMIN_SECRET, Settings

    s = Settings()
    assert s.secret_key == DEFAULT_ADMIN_SECRET
    with pytest.raises(RuntimeError, match="ADMIN_SECRET_KEY"):
        s.require_secret_key()


def test_require_secret_key_accepts_custom():
    from app.core.config import Settings

    Settings(secret_key="s3cret-value").require_secret_key()   # 不抛


# ---------- 基础 ----------

def test_health(client):
    assert client.get("/health").json()["service"] == "admin-api"


def test_login_success_returns_token_and_admin(client):
    body = client.post(
        "/api/v1/admin/login", json={"username": "admin", "password": "admin123"}
    ).json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["admin"]["role"] == "super_admin"


def test_login_wrong_password_401(client):
    r = client.post("/api/v1/admin/login", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401


def test_users_endpoint_requires_token(client):
    assert client.get("/api/v1/admin/users").status_code == 401


def test_me_returns_current_admin(client):
    body = client.get("/api/v1/admin/me", headers=_auth(client)).json()
    assert body["username"] == "admin"


# ---------- 用户列表 ----------

def test_list_users_pagination_and_search(client):
    headers = _auth(client)

    body = client.get("/api/v1/admin/users", headers=headers).json()
    assert body["total"] == 2
    assert [u["username"] for u in body["users"]] == ["bob", "alice"]  # id DESC

    body = client.get("/api/v1/admin/users?search=ali", headers=headers).json()
    assert [u["username"] for u in body["users"]] == ["alice"]

    body = client.get("/api/v1/admin/users?page_size=1&page=1", headers=headers).json()
    assert len(body["users"]) == 1 and body["total"] == 2


def test_get_user_404(client):
    assert client.get("/api/v1/admin/users/999", headers=_auth(client)).status_code == 404


# ---------- 禁用 / 启用 ----------

def test_disable_then_enable_user(client):
    headers = _auth(client)

    assert client.post("/api/v1/admin/users/1/disable", headers=headers).status_code == 200
    assert client.get("/api/v1/admin/users/1", headers=headers).json()["status"] == "disabled"

    assert client.post("/api/v1/admin/users/1/enable", headers=headers).status_code == 200
    assert client.get("/api/v1/admin/users/1", headers=headers).json()["status"] == "active"


def test_disable_missing_user_404(client):
    assert client.post("/api/v1/admin/users/999/disable", headers=_auth(client)).status_code == 404


# ---------- 重置密码（回归：必须写 password_hash 列） ----------

def test_reset_password_writes_password_hash_column(client):
    headers = _auth(client)
    r = client.post(
        "/api/v1/admin/users/1/reset-password",
        json={"new_password": "brand-new-pw"},
        headers=headers,
    )
    assert r.status_code == 200, r.text

    conn = sqlite3.connect(settings.db_path)
    try:
        hashed = conn.execute("SELECT password_hash FROM users WHERE id = 1").fetchone()[0]
    finally:
        conn.close()

    assert hashed != "placeholder"
    assert verify_password("brand-new-pw", hashed)


def test_reset_password_rejects_short_password(client):
    r = client.post(
        "/api/v1/admin/users/1/reset-password",
        json={"new_password": "123"},
        headers=_auth(client),
    )
    assert r.status_code == 422


# ---------- 角色 ----------

def test_update_role_accepts_valid_and_rejects_unknown(client):
    headers = _auth(client)

    r = client.post("/api/v1/admin/users/1/role", json={"role": "admin"}, headers=headers)
    assert r.status_code == 200
    assert client.get("/api/v1/admin/users/1", headers=headers).json()["role"] == "admin"

    r = client.post("/api/v1/admin/users/1/role", json={"role": "teacher"}, headers=headers)
    assert r.status_code == 422


# ---------- 审计日志 ----------

def test_audit_logs_record_operations_with_real_ip(client):
    headers = _auth(client)
    client.post("/api/v1/admin/users/2/disable", headers=headers)

    body = client.get("/api/v1/admin/audit-logs", headers=headers).json()
    actions = [log["action"] for log in body["logs"]]
    assert "login" in actions and "disable_user" in actions

    disabled = next(log for log in body["logs"] if log["action"] == "disable_user")
    assert disabled["admin_username"] == "admin"
    assert disabled["target_username"] == "bob"
    assert disabled["ip_address"] == "testclient"  # 不再是写死的 127.0.0.1

    filtered = client.get("/api/v1/admin/audit-logs?action=login", headers=headers).json()
    assert {log["action"] for log in filtered["logs"]} == {"login"}


# ---------- 新建用户 ----------

def test_create_user_writes_bcrypt_hash_and_is_listed(client):
    headers = _auth(client)
    r = client.post(
        "/api/v1/admin/users",
        json={"username": "carol", "password": "carol-pw-1"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    assert r.json()["username"] == "carol" and r.json()["status"] == "active"

    conn = sqlite3.connect(settings.db_path)
    try:
        hashed = conn.execute(
            "SELECT password_hash FROM users WHERE username = 'carol'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert hashed != "carol-pw-1" and verify_password("carol-pw-1", hashed)

    assert client.get("/api/v1/admin/users?search=carol", headers=headers).json()["total"] == 1


def test_create_user_rejects_duplicate_and_short_username(client):
    headers = _auth(client)

    dup = client.post(
        "/api/v1/admin/users", json={"username": "alice", "password": "whatever-1"}, headers=headers
    )
    assert dup.status_code == 409

    short = client.post(
        "/api/v1/admin/users", json={"username": "xy", "password": "whatever-1"}, headers=headers
    )
    assert short.status_code == 422


def test_create_user_can_grant_admin_role(client):
    headers = _auth(client)
    r = client.post(
        "/api/v1/admin/users",
        json={"username": "dave", "password": "dave-pw-1", "role": "admin"},
        headers=headers,
    )
    assert r.json()["role"] == "admin"


# ---------- 查看用户数据 ----------

def test_user_stats_counts_graph_rows(client):
    headers = _auth(client)
    body = client.get("/api/v1/admin/users/1/stats", headers=headers).json()

    assert body["user"]["username"] == "alice"
    assert body["data"]["nodes"] == 2
    assert body["data"]["mastered_nodes"] == 1  # n1 mastery=80 ≥ 70
    assert body["data"]["edges"] == 1
    assert body["data"]["agent_runs"] == 2
    # 对话库/知识库文件不存在时必须回落成 0，而不是 500
    assert body["data"]["conversations"] == 0
    assert body["data"]["kb_documents"] == 0
    assert body["data"]["kb_chunks"] == 0


def test_user_stats_404_for_missing_user(client):
    assert client.get("/api/v1/admin/users/999/stats", headers=_auth(client)).status_code == 404


# ---------- 删除用户 ----------

def test_delete_user_needs_no_extra_confirmation(client):
    """防误删只靠前端一次确认弹窗，接口不再要求重填用户名"""
    headers = _auth(client)
    r = client.delete("/api/v1/admin/users/1", headers=headers)
    assert r.status_code == 200, r.text
    assert client.get("/api/v1/admin/users/1", headers=headers).status_code == 404


def test_delete_user_removes_rows_and_files(client, tmp_path):
    headers = _auth(client)
    # 造出该用户遗留的磁盘数据，验证会被一并清掉
    for path in (
        Path(settings.db_path).parent / "nodes" / "1",
        Path(settings.backend_data_dir) / "kb" / "1",
        Path(settings.backend_data_dir) / "rag" / "1",
    ):
        path.mkdir(parents=True, exist_ok=True)
        (path / "leftover.txt").write_text("x", encoding="utf-8")
    # 头像：与上面几项不同，它是**单文件**（data/profiles/avatars/{uid}.png），
    # 只 rmtree 目录的清理逻辑会把它漏下 → 这条断言专门盯这个
    avatar = Path(settings.profiles_dir) / "avatars" / "1.png"
    avatar.parent.mkdir(parents=True, exist_ok=True)
    avatar.write_bytes(b"\x89PNG")

    r = client.delete("/api/v1/admin/users/1", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"]["nodes"] == 2
    assert r.json()["deleted"]["agent_runs"] == 2

    assert client.get("/api/v1/admin/users/1", headers=headers).status_code == 404
    conn = sqlite3.connect(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM nodes WHERE user_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE user_id = 1").fetchone()[0] == 0
        # 别人的数据不能跟着陪葬
        assert conn.execute("SELECT COUNT(*) FROM nodes WHERE user_id = 2").fetchone()[0] == 1
    finally:
        conn.close()

    runs_db = Path(settings.records_dir) / "agent_runs" / "agent_runs.db"
    conn = sqlite3.connect(str(runs_db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM agent_runs WHERE user_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM agent_runs WHERE user_id = 2").fetchone()[0] == 1
        # 待投递通知（A2-3）与 agent_runs 同库：漏一行就是"已删号仍能被补拉出题目"
        assert conn.execute(
            "SELECT COUNT(*) FROM pending_notices WHERE user_id = 1").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM pending_notices WHERE user_id = 2").fetchone()[0] == 1
    finally:
        conn.close()

    assert not (Path(settings.db_path).parent / "nodes" / "1").exists()
    assert not (Path(settings.backend_data_dir) / "kb" / "1").exists()
    assert not avatar.exists()
    assert (Path(settings.profiles_dir) / "avatars").exists()  # 只删文件，别把整个头像目录端了


def test_delete_user_auto_purges_libraries_and_library_members(client):
    """library-core 新增表（libraries / library_members）因含 user_id 列，须被删号自动清理。"""
    headers = _auth(client)
    conn = sqlite3.connect(settings.db_path)
    try:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS libraries (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    visibility TEXT NOT NULL DEFAULT 'private'
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS library_members (
                    library_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    PRIMARY KEY (library_id, user_id)
                )
            """)
            conn.execute(
                "INSERT INTO libraries (id, user_id, name) VALUES "
                "('lib_u1', 1, 'Alice库'), ('lib_u2', 2, 'Bob库')"
            )
            conn.execute(
                "INSERT INTO library_members (library_id, user_id, role) VALUES "
                "('lib_u2', 1, 'editor'), ('lib_u1', 2, 'viewer')"
            )
    finally:
        conn.close()

    r = client.delete("/api/v1/admin/users/1", headers=headers)
    assert r.status_code == 200, r.text

    conn = sqlite3.connect(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM libraries WHERE user_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM library_members WHERE user_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM libraries WHERE user_id = 2").fetchone()[0] == 1
    finally:
        conn.close()


def test_delete_owner_and_collaborator_cleans_collab_tables_and_nullifies_attribution(client):
    """collab-locks-lineage：删协作者清锁并置空署名；删 owner 同步清除该库下所有成员/邀请码/节点锁，不留孤儿。"""
    headers = _auth(client)
    conn = sqlite3.connect(settings.db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, role, status)"
                " VALUES (3, 'carol', 'placeholder', 'user', 'active')"
            )
            conn.execute("ALTER TABLE nodes ADD COLUMN created_by INTEGER")
            conn.execute("ALTER TABLE nodes ADD COLUMN updated_by INTEGER")
            conn.execute("UPDATE nodes SET created_by = 2, updated_by = 2 WHERE id = 'n1'")
            conn.execute("UPDATE nodes SET created_by = 1, updated_by = 1 WHERE id = 'n2'")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS libraries (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    visibility TEXT NOT NULL DEFAULT 'private'
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS library_members (
                    library_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    invited_by INTEGER,
                    PRIMARY KEY (library_id, user_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS library_invites (
                    code TEXT PRIMARY KEY,
                    library_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    role TEXT NOT NULL DEFAULT 'viewer',
                    max_uses INTEGER NOT NULL DEFAULT 1,
                    used_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS node_locks (
                    node_id TEXT PRIMARY KEY,
                    library_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    holder_name TEXT NOT NULL DEFAULT '',
                    acquired_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    expires_at_ts REAL NOT NULL
                )
            """)
            conn.execute(
                "INSERT INTO libraries (id, user_id, name) VALUES ('lib_u1', 1, 'Alice库'), ('lib_u3', 3, 'Carol库')"
            )
            conn.execute(
                "INSERT INTO library_members (library_id, user_id, role, invited_by) VALUES"
                " ('lib_u1', 2, 'editor', 1), ('lib_u1', 3, 'editor', 1), ('lib_u3', 1, 'viewer', 3)"
            )
            conn.execute(
                "INSERT INTO library_invites (code, library_id, user_id, role, created_at) VALUES"
                " ('inv_a1', 'lib_u1', 1, 'editor', '2026-12-14T00:00:00Z'),"
                " ('inv_c1', 'lib_u3', 3, 'viewer', '2026-12-14T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO node_locks (node_id, library_id, user_id, holder_name, acquired_at, expires_at, expires_at_ts)"
                " VALUES ('n1', 'lib_u1', 2, 'bob', '2026-12-14T00:00:00Z', '2099-01-01T00:00:00Z', 4070908800.0),"
                " ('n2', 'lib_u1', 3, 'carol', '2026-12-14T00:00:00Z', '2099-01-01T00:00:00Z', 4070908800.0)"
            )
    finally:
        conn.close()

    # 1. 删除协作者 bob (uid=2)：清 bob 的成员与锁，Alice 的 n1 保留且署名置空
    r_bob = client.delete("/api/v1/admin/users/2", headers=headers)
    assert r_bob.status_code == 200, r_bob.text
    conn = sqlite3.connect(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM library_members WHERE user_id = 2").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM node_locks WHERE user_id = 2").fetchone()[0] == 0
        n1_row = conn.execute("SELECT created_by, updated_by FROM nodes WHERE id = 'n1'").fetchone()
        assert n1_row == (None, None)
        # carol 在 lib_u1 上的成员与锁此时仍在
        assert conn.execute("SELECT COUNT(*) FROM node_locks WHERE node_id = 'n2'").fetchone()[0] == 1
    finally:
        conn.close()

    # 2. 删除库 owner Alice (uid=1)：同步清掉 lib_u1 下 carol 的孤儿成员/锁与邀请码，但保留 Carol 自己的库与邀请码
    r_alice = client.delete("/api/v1/admin/users/1", headers=headers)
    assert r_alice.status_code == 200, r_alice.text
    conn = sqlite3.connect(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM libraries WHERE id = 'lib_u1'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM library_members WHERE library_id = 'lib_u1'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM library_invites WHERE library_id = 'lib_u1'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM node_locks WHERE library_id = 'lib_u1'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM libraries WHERE id = 'lib_u3'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM library_invites WHERE code = 'inv_c1'").fetchone()[0] == 1
    finally:
        conn.close()


def test_delete_user_is_audited(client):
    headers = _auth(client)
    client.delete("/api/v1/admin/users/2", headers=headers)

    logs = client.get("/api/v1/admin/audit-logs?action=delete_user", headers=headers).json()
    assert logs["logs"][0]["target_username"] == "bob"
    assert "nodes=1" in logs["logs"][0]["details"]


# ---------- 批量删除用户 ----------

def _make_user_leftovers(user_id: int) -> tuple[Path, ...]:
    """造出某用户遗留在磁盘上的数据，用于验证批量删除会一并清掉"""
    roots = (
        Path(settings.db_path).parent / "nodes" / str(user_id),
        Path(settings.backend_data_dir) / "kb" / str(user_id),
        Path(settings.backend_data_dir) / "rag" / str(user_id),
    )
    for path in roots:
        path.mkdir(parents=True, exist_ok=True)
        (path / "leftover.txt").write_text("x", encoding="utf-8")
    # 头像：单文件而非目录，一并放进返回值 —— 调用方那句
    # `for path in roots: assert not path.exists()` 就顺带把文件也断言了
    avatar = Path(settings.profiles_dir) / "avatars" / f"{user_id}.png"
    avatar.parent.mkdir(parents=True, exist_ok=True)
    avatar.write_bytes(b"\x89PNG")
    return roots + (avatar,)


def test_batch_delete_rejects_oversized_selection(client):
    """单次上限 100：防误点全选把库和磁盘一起清空"""
    headers = _auth(client)
    r = client.post(
        "/api/v1/admin/users/batch-delete",
        json={"user_ids": list(range(1, 102))},
        headers=headers,
    )
    assert r.status_code == 422
    assert client.get("/api/v1/admin/users", headers=headers).json()["total"] == 2


def test_batch_delete_removes_only_selected_users_and_their_files(client):
    headers = _auth(client)
    roots = _make_user_leftovers(1)

    r = client.post(
        "/api/v1/admin/users/batch-delete",
        json={"user_ids": [1]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["message"] == "已删除 1 个用户"
    assert body["deleted"][0]["username"] == "alice"
    assert body["deleted"][0]["data"]["nodes"] == 2
    assert body["not_found"] == []

    assert client.get("/api/v1/admin/users/1", headers=headers).status_code == 404
    assert client.get("/api/v1/admin/users/2", headers=headers).status_code == 200
    for path in roots:
        assert not path.exists()

    conn = sqlite3.connect(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM nodes WHERE user_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE user_id = 1").fetchone()[0] == 0
        # 别人的图谱数据不能跟着陪葬
        assert conn.execute("SELECT COUNT(*) FROM nodes WHERE user_id = 2").fetchone()[0] == 1
    finally:
        conn.close()

    runs_db = Path(settings.records_dir) / "agent_runs" / "agent_runs.db"
    conn = sqlite3.connect(str(runs_db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM agent_runs WHERE user_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM agent_runs WHERE user_id = 2").fetchone()[0] == 1
    finally:
        conn.close()


def test_batch_delete_handles_multiple_users_and_dedupes_ids(client):
    headers = _auth(client)
    r = client.post(
        "/api/v1/admin/users/batch-delete",
        json={"user_ids": [1, 2, 1]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "已删除 2 个用户"
    assert client.get("/api/v1/admin/users", headers=headers).json()["total"] == 0


def test_batch_delete_reports_unknown_ids_as_not_found(client):
    headers = _auth(client)
    r = client.post(
        "/api/v1/admin/users/batch-delete",
        json={"user_ids": [1, 999]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["not_found"] == [999]
    assert client.get("/api/v1/admin/users/1", headers=headers).status_code == 404


def test_batch_delete_404_when_nothing_exists_and_rejects_empty_list(client):
    headers = _auth(client)
    missing = client.post(
        "/api/v1/admin/users/batch-delete",
        json={"user_ids": [999]},
        headers=headers,
    )
    assert missing.status_code == 404

    empty = client.post(
        "/api/v1/admin/users/batch-delete",
        json={"user_ids": []},
        headers=headers,
    )
    assert empty.status_code == 422


def test_batch_delete_audits_each_user(client):
    headers = _auth(client)
    client.post(
        "/api/v1/admin/users/batch-delete",
        json={"user_ids": [1, 2]},
        headers=headers,
    )

    logs = client.get("/api/v1/admin/audit-logs?action=delete_user", headers=headers).json()
    assert {log["target_username"] for log in logs["logs"]} == {"alice", "bob"}
    assert all("批量删除(共2人)" in log["details"] for log in logs["logs"])
    assert all(log["admin_username"] == "admin" for log in logs["logs"])


def test_batch_delete_requires_token(client):
    r = client.post("/api/v1/admin/users/batch-delete", json={"user_ids": [1]})
    assert r.status_code == 401


# ---------- 管理员账户 CRUD ----------

def test_create_admin_then_new_admin_can_login(client):
    headers = _auth(client)
    r = client.post(
        "/api/v1/admin/admins",
        json={"username": "ops1", "password": "ops1-pw-1", "role": "admin"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    assert r.json()["role"] == "admin" and r.json()["is_active"] is True

    _login(client, "ops1", "ops1-pw-1")  # 能登录即密码落库正确


def test_create_admin_rejects_duplicate(client):
    headers = _auth(client)
    r = client.post(
        "/api/v1/admin/admins",
        json={"username": "admin", "password": "whatever-1"},
        headers=headers,
    )
    assert r.status_code == 409


def test_normal_admin_cannot_manage_admins(client):
    """普通 admin 只能管用户，管不了同行"""
    super_headers = _auth(client)
    client.post(
        "/api/v1/admin/admins",
        json={"username": "ops2", "password": "ops2-pw-1", "role": "admin"},
        headers=super_headers,
    )
    ops_headers = _login(client, "ops2", "ops2-pw-1")

    assert client.get("/api/v1/admin/admins", headers=ops_headers).status_code == 403
    assert (
        client.post(
            "/api/v1/admin/admins",
            json={"username": "ops3", "password": "ops3-pw-1"},
            headers=ops_headers,
        ).status_code
        == 403
    )
    # 但用户管理仍然可用
    assert client.get("/api/v1/admin/users", headers=ops_headers).status_code == 200


def test_disable_and_enable_admin_blocks_login(client):
    headers = _auth(client)
    created = client.post(
        "/api/v1/admin/admins",
        json={"username": "ops4", "password": "ops4-pw-1"},
        headers=headers,
    ).json()

    assert client.post(f"/api/v1/admin/admins/{created['id']}/disable", headers=headers).status_code == 200
    blocked = client.post("/api/v1/admin/login", json={"username": "ops4", "password": "ops4-pw-1"})
    assert blocked.status_code == 403

    assert client.post(f"/api/v1/admin/admins/{created['id']}/enable", headers=headers).status_code == 200
    _login(client, "ops4", "ops4-pw-1")


def test_admin_cannot_disable_or_delete_self(client):
    headers = _auth(client)
    me = client.get("/api/v1/admin/me", headers=headers).json()

    assert client.post(f"/api/v1/admin/admins/{me['id']}/disable", headers=headers).status_code == 400
    assert client.delete(f"/api/v1/admin/admins/{me['id']}", headers=headers).status_code == 400
    assert (
        client.post(
            f"/api/v1/admin/admins/{me['id']}/role", json={"role": "admin"}, headers=headers
        ).status_code
        == 400
    )


def test_delete_admin_removes_account_and_audits(client):
    headers = _auth(client)
    created = client.post(
        "/api/v1/admin/admins",
        json={"username": "ops5", "password": "ops5-pw-1"},
        headers=headers,
    ).json()

    assert client.delete(f"/api/v1/admin/admins/{created['id']}", headers=headers).status_code == 200
    assert client.post(
        "/api/v1/admin/login", json={"username": "ops5", "password": "ops5-pw-1"}
    ).status_code == 401

    logs = client.get("/api/v1/admin/audit-logs?action=delete_admin", headers=headers).json()
    assert logs["logs"][0]["target_username"] == "ops5"


def test_update_admin_role_and_reset_password(client):
    headers = _auth(client)
    created = client.post(
        "/api/v1/admin/admins",
        json={"username": "ops6", "password": "ops6-pw-1", "role": "admin"},
        headers=headers,
    ).json()

    r = client.post(
        f"/api/v1/admin/admins/{created['id']}/role", json={"role": "super_admin"}, headers=headers
    )
    assert r.status_code == 200
    _login(client, "ops6", "ops6-pw-1")  # 升级后仍可登录

    r = client.post(
        f"/api/v1/admin/admins/{created['id']}/reset-password",
        json={"new_password": "reset-pw-1"},
        headers=headers,
    )
    assert r.status_code == 200
    assert client.post(
        "/api/v1/admin/login", json={"username": "ops6", "password": "ops6-pw-1"}
    ).status_code == 401
    _login(client, "ops6", "reset-pw-1")


def test_guard_refuses_to_remove_the_only_active_super_admin():
    """最后超管保护：单超管库上禁用/降级/删除都必须被拦（当前 API 因自我保护不可达，
    故直接对守卫函数做单元测试）"""
    from fastapi import HTTPException

    from app.api.v1.admin.admins import _guard_not_last_super

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE admin_users (
            id TEXT PRIMARY KEY, username TEXT, role TEXT, is_active INTEGER
        );
        INSERT INTO admin_users VALUES ('a', 'admin', 'super_admin', 1),
                                       ('b', 'idle',  'admin',       0);
        """
    )
    solo_super = conn.execute("SELECT * FROM admin_users WHERE id = 'a'").fetchone()
    with pytest.raises(HTTPException) as err:
        _guard_not_last_super(conn, solo_super)
    assert err.value.status_code == 400

    # 再来一个启用的超管就放行
    conn.execute("INSERT INTO admin_users VALUES ('c', 'ops', 'super_admin', 1)")
    _guard_not_last_super(conn, solo_super)


# ---------- 自助改密 ----------

def test_change_own_password_requires_old_password(client):
    headers = _auth(client)

    wrong = client.post(
        "/api/v1/admin/me/password",
        json={"old_password": "nope", "new_password": "new-pw-1"},
        headers=headers,
    )
    assert wrong.status_code == 400

    ok = client.post(
        "/api/v1/admin/me/password",
        json={"old_password": "admin123", "new_password": "new-pw-1"},
        headers=headers,
    )
    assert ok.status_code == 200, ok.text
    assert client.post(
        "/api/v1/admin/login", json={"username": "admin", "password": "admin123"}
    ).status_code == 401
    _login(client, "admin", "new-pw-1")


# ---------- 用量与缓存命中 ----------

def test_usage_requires_token(client):
    assert client.get("/api/v1/admin/usage").status_code == 401


def test_usage_aggregates_cache_hit_rate_and_cost(client):
    """全站聚合 + 命中率 + 金额换算（单价见 db._PRICE_*）。"""
    body = client.get("/api/v1/admin/usage?since_hours=24", headers=_auth(client)).json()
    total = body["total"]

    assert body["group_by"] == "kind"
    assert total["calls"] == 3
    assert total["prompt_tokens"] == 5000
    assert total["completion_tokens"] == 300
    assert total["cached_tokens"] == 1200
    assert total["cache_hit_rate"] == 0.24          # 1200 / 5000
    # 实付 = 未命中 3800×4.20 + 命中 1200×0.84 + 输出 300×16.80（元 / 百万 token）
    assert total["cost_total_yuan"] == round(
        (3800 * 4.20 + 1200 * 0.84 + 300 * 16.80) / 1e6, 4
    )
    assert total["cached_saving_yuan"] == round(1200 * (4.20 - 0.84) / 1e6, 4)

    # 按消耗降序：agent_loop(1000+100 & 3000+200) 排在 quiz_generate(1000) 前面
    assert [g["dim"] for g in body["groups"]] == ["agent_loop", "quiz_generate"]
    assert body["groups"][0]["cache_hit_rate"] == 0.075   # 300 / 4000
    assert body["groups"][1]["cache_hit_rate"] == 0.9     # 900 / 1000


def test_usage_group_by_whitelist_and_empty_defaults(client):
    """group_by 会拼进 SQL —— 白名单外必须退回 kind。"""
    headers = _auth(client)
    by_model = client.get("/api/v1/admin/usage?group_by=model", headers=headers).json()
    assert [g["dim"] for g in by_model["groups"]] == ["MiniMax-M3"]

    bogus = client.get(
        "/api/v1/admin/usage?group_by=kind;DROP TABLE llm_usage --", headers=headers
    ).json()
    assert bogus["group_by"] == "kind"
    # 表还在（没被注入语句干掉）
    assert client.get("/api/v1/admin/usage", headers=headers).json()["total"]["calls"] == 3


def test_usage_summary_tolerates_missing_db(tmp_path, monkeypatch):
    """记账库还没建（新部署）时返回空结构，不能把运维页面打挂。"""
    monkeypatch.setattr(settings, "records_dir", str(tmp_path / "nope"))
    out = llm_usage_summary()
    assert out["total"]["calls"] == 0
    assert out["total"]["cache_hit_rate"] == 0.0
    assert out["groups"] == []


# ---------- IM 删号多方清理（im-core） ----------

def test_delete_user_purges_im_data_transfers_group_and_archives_dm(client, tmp_path):
    """删号须清理 IM 设置/好友/申请、归档自有 library_group 与 DM、确定性转让群主、清理孤儿附件与 0 成员会话及磁盘文件。"""
    headers = _auth(client)
    # 补充 carol (uid=3) 与 dave (uid=4)
    conn = sqlite3.connect(settings.db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, role, status) VALUES "
                "(3, 'carol', 'placeholder', 'user', 'active'),"
                "(4, 'dave',  'placeholder', 'user', 'active')"
            )
    finally:
        conn.close()

    im_root = Path(settings.im_dir)
    im_files = im_root / "files"
    im_root.mkdir(parents=True, exist_ok=True)
    im_db = im_root / "im.db"

    conn = sqlite3.connect(str(im_db))
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;
        CREATE TABLE im_user_settings (
            user_id INTEGER PRIMARY KEY,
            allow_stranger_dm INTEGER NOT NULL DEFAULT 1,
            allow_stranger_group_invite INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE im_friendships (
            user_low_id INTEGER NOT NULL,
            user_high_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (user_low_id, user_high_id),
            CHECK (user_low_id < user_high_id)
        );
        CREATE TABLE im_friend_requests (
            id TEXT PRIMARY KEY,
            from_user_id INTEGER NOT NULL,
            to_user_id INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            handled_at TEXT
        );
        CREATE TABLE im_conversations (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            owner_id INTEGER,
            dm_pair_key TEXT UNIQUE,
            library_id TEXT UNIQUE,
            archived INTEGER NOT NULL DEFAULT 0,
            last_seq INTEGER NOT NULL DEFAULT 0,
            last_message_at TEXT,
            last_message_preview TEXT NOT NULL DEFAULT '',
            last_sender_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE im_members (
            conversation_id TEXT NOT NULL REFERENCES im_conversations(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            last_read_seq INTEGER NOT NULL DEFAULT 0,
            last_mention_seq INTEGER NOT NULL DEFAULT 0,
            joined_at TEXT NOT NULL,
            PRIMARY KEY (conversation_id, user_id)
        );
        CREATE TABLE im_messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES im_conversations(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            sender_id INTEGER NOT NULL,
            msg_type TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}',
            attachment_id TEXT,
            reply_to_id TEXT,
            mention_user_ids_json TEXT NOT NULL DEFAULT '[]',
            mention_all INTEGER NOT NULL DEFAULT 0,
            is_recalled INTEGER NOT NULL DEFAULT 0,
            recalled_at TEXT,
            recalled_by INTEGER,
            client_msg_id TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE im_attachments (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES im_conversations(id) ON DELETE CASCADE,
            uploader_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            filename TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            rel_path TEXT NOT NULL,
            message_id TEXT,
            created_at TEXT NOT NULL
        );

        -- 设置 / 好友 / 申请
        INSERT INTO im_user_settings VALUES
            (1, 0, 0, '2026-12-14T00:00:00Z'),
            (2, 1, 1, '2026-12-14T00:00:00Z');
        INSERT INTO im_friendships VALUES
            (1, 2, '2026-12-14T00:00:00Z'),
            (2, 3, '2026-12-14T00:00:00Z');
        INSERT INTO im_friend_requests VALUES
            ('fr1', 1, 3, 'hi', 'pending', '2026-12-14T00:00:00Z', NULL),
            ('fr2', 4, 1, 'yo', 'pending', '2026-12-14T00:00:00Z', NULL),
            ('fr3', 3, 4, 'keep', 'pending', '2026-12-14T00:00:00Z', NULL);

        -- 1) Alice 拥有的 library_group (Bob 也在其中) → 归档保留给 Bob
        INSERT INTO im_conversations (id, type, name, owner_id, library_id, archived, last_seq, created_at, updated_at)
            VALUES ('conv_lib1', 'library_group', 'Alice共享库', 1, 'lib_1', 0, 1, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z');
        INSERT INTO im_members VALUES
            ('conv_lib1', 1, 'owner', 1, 0, '2026-12-14T00:00:00Z'),
            ('conv_lib1', 2, 'member', 0, 0, '2026-12-14T00:01:00Z');

        -- 2) Alice 与 Bob 的 DM → 归档并保留 Bob 的历史消息与成员行
        INSERT INTO im_conversations (id, type, name, dm_pair_key, archived, last_seq, created_at, updated_at)
            VALUES ('conv_dm12', 'dm', '', '1:2', 0, 1, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z');
        INSERT INTO im_members VALUES
            ('conv_dm12', 1, 'member', 1, 0, '2026-12-14T00:00:00Z'),
            ('conv_dm12', 2, 'member', 0, 0, '2026-12-14T00:00:00Z');
        INSERT INTO im_messages (id, conversation_id, seq, sender_id, msg_type, content, created_at)
            VALUES ('msg_dm1', 'conv_dm12', 1, 1, 'text', 'hello bob', '2026-12-14T00:00:00Z');

        -- 3) Alice 为群主的自建群：Carol 与 Bob 同 joined_at，按 (joined_at ASC, user_id ASC) 应转让给 Bob(2)
        INSERT INTO im_conversations (id, type, name, owner_id, archived, last_seq, created_at, updated_at)
            VALUES ('conv_grp_keep', 'group', '学习群', 1, 0, 1, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z');
        INSERT INTO im_members VALUES
            ('conv_grp_keep', 1, 'owner', 1, 0, '2026-12-14T00:00:00Z'),
            ('conv_grp_keep', 3, 'member', 0, 0, '2026-12-14T00:05:00Z'),
            ('conv_grp_keep', 2, 'member', 0, 0, '2026-12-14T00:05:00Z'),
            ('conv_grp_keep', 4, 'member', 0, 0, '2026-12-14T00:06:00Z');
        INSERT INTO im_messages (id, conversation_id, seq, sender_id, msg_type, content, attachment_id, created_at)
            VALUES ('msg_keep1', 'conv_grp_keep', 1, 1, 'file', '', 'att_bound', '2026-12-14T00:00:00Z');
        INSERT INTO im_attachments VALUES
            ('att_bound', 'conv_grp_keep', 1, 'file', 'note.txt', 'text/plain', 3, 'conv_grp_keep/att_bound.txt', 'msg_keep1', '2026-12-14T00:00:00Z'),
            ('att_orphan', 'conv_grp_keep', 1, 'file', 'tmp.txt', 'text/plain', 3, 'conv_grp_keep/att_orphan.txt', NULL, '2026-12-14T00:00:00Z');

        -- 4) Alice 独居的自建群 → 删号后 0 成员，整群消息/附件与磁盘目录彻底清理
        INSERT INTO im_conversations (id, type, name, owner_id, archived, last_seq, created_at, updated_at)
            VALUES ('conv_grp_solo', 'group', '单人群', 1, 0, 1, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z');
        INSERT INTO im_members VALUES
            ('conv_grp_solo', 1, 'owner', 1, 0, '2026-12-14T00:00:00Z');
        INSERT INTO im_messages (id, conversation_id, seq, sender_id, msg_type, content, attachment_id, created_at)
            VALUES ('msg_solo1', 'conv_grp_solo', 1, 1, 'file', '', 'att_solo', '2026-12-14T00:00:00Z');
        INSERT INTO im_attachments VALUES
            ('att_solo', 'conv_grp_solo', 1, 'file', 'solo.txt', 'text/plain', 4, 'conv_grp_solo/att_solo.txt', 'msg_solo1', '2026-12-14T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    # 造磁盘附件文件
    (im_files / "conv_grp_keep").mkdir(parents=True, exist_ok=True)
    bound_file = im_files / "conv_grp_keep" / "att_bound.txt"
    orphan_file = im_files / "conv_grp_keep" / "att_orphan.txt"
    bound_file.write_text("bnd", encoding="utf-8")
    orphan_file.write_text("orp", encoding="utf-8")

    (im_files / "conv_grp_solo").mkdir(parents=True, exist_ok=True)
    solo_file = im_files / "conv_grp_solo" / "att_solo.txt"
    solo_file.write_text("solo", encoding="utf-8")

    # 删除 Alice (uid=1)
    r = client.delete("/api/v1/admin/users/1", headers=headers)
    assert r.status_code == 200, r.text

    conn = sqlite3.connect(str(im_db))
    conn.row_factory = sqlite3.Row
    try:
        # 1. 设置/好友/申请清理且不影响他人
        assert conn.execute("SELECT COUNT(*) FROM im_user_settings WHERE user_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM im_user_settings WHERE user_id = 2").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM im_friendships WHERE user_low_id = 1 OR user_high_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM im_friendships WHERE user_low_id = 2 AND user_high_id = 3").fetchone()[0] == 1
        assert [r[0] for r in conn.execute("SELECT id FROM im_friend_requests").fetchall()] == ["fr3"]

        # 2. library_group 已归档，Bob 保留
        lib_conv = conn.execute("SELECT archived FROM im_conversations WHERE id = 'conv_lib1'").fetchone()
        assert lib_conv["archived"] == 1
        assert [r[0] for r in conn.execute("SELECT user_id FROM im_members WHERE conversation_id = 'conv_lib1'")] == [2]

        # 3. DM 已归档且保留 Bob 成员行与历史消息
        dm_conv = conn.execute("SELECT archived FROM im_conversations WHERE id = 'conv_dm12'").fetchone()
        assert dm_conv["archived"] == 1
        assert [r[0] for r in conn.execute("SELECT user_id FROM im_members WHERE conversation_id = 'conv_dm12'")] == [2]
        assert conn.execute("SELECT COUNT(*) FROM im_messages WHERE conversation_id = 'conv_dm12'").fetchone()[0] == 1

        # 4. 自建群确定性转让给 Bob (uid=2)，Alice 移除，孤儿附件删除、已绑定附件保留
        grp = conn.execute("SELECT owner_id, archived FROM im_conversations WHERE id = 'conv_grp_keep'").fetchone()
        assert grp["owner_id"] == 2 and grp["archived"] == 0
        bob_role = conn.execute(
            "SELECT role FROM im_members WHERE conversation_id = 'conv_grp_keep' AND user_id = 2"
        ).fetchone()["role"]
        assert bob_role == "owner"
        assert conn.execute(
            "SELECT COUNT(*) FROM im_members WHERE conversation_id = 'conv_grp_keep' AND user_id = 1"
        ).fetchone()[0] == 0
        assert [r[0] for r in conn.execute("SELECT id FROM im_attachments WHERE conversation_id = 'conv_grp_keep'")] == ["att_bound"]

        # 5. 0 成员群彻底清理
        assert conn.execute("SELECT COUNT(*) FROM im_conversations WHERE id = 'conv_grp_solo'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM im_messages WHERE conversation_id = 'conv_grp_solo'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM im_attachments WHERE conversation_id = 'conv_grp_solo'").fetchone()[0] == 0
    finally:
        conn.close()

    # 6. 磁盘文件：孤儿文件与 0 成员群目录已清，已绑定文件保留
    assert not orphan_file.exists()
    assert bound_file.exists()
    assert not (im_files / "conv_grp_solo").exists()


def test_purge_im_user_missing_db_and_path_traversal_guard(tmp_path, monkeypatch):
    """im.db 缺失时安全跳过；恶意 conv_id（`.` / `../` / 含分隔符）与越界 rel_path 绝不能破坏 files 根或 im.db。"""
    from app.core.db import purge_im_user

    # 1. im.db 不存在时安全 no-op（不建文件不抛错）
    missing_im_dir = tmp_path / "missing_im"
    monkeypatch.setattr(settings, "im_dir", str(missing_im_dir))
    purge_im_user(1)
    assert not missing_im_dir.exists()

    # 2. 构造含恶意 conv_id 与越界 rel_path 的 im.db
    im_root = tmp_path / "guarded_im"
    im_files = im_root / "files"
    safe_keep_dir = im_files / "conv_safe"
    safe_keep_dir.mkdir(parents=True, exist_ok=True)
    safe_keep_file = safe_keep_dir / "keep.txt"
    safe_keep_file.write_text("must survive", encoding="utf-8")

    im_db = im_root / "im.db"
    conn = sqlite3.connect(str(im_db))
    conn.executescript(
        """
        CREATE TABLE im_conversations (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            owner_id INTEGER,
            dm_pair_key TEXT UNIQUE,
            library_id TEXT UNIQUE,
            archived INTEGER NOT NULL DEFAULT 0,
            last_seq INTEGER NOT NULL DEFAULT 0,
            last_message_at TEXT,
            last_message_preview TEXT NOT NULL DEFAULT '',
            last_sender_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE im_members (
            conversation_id TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            last_read_seq INTEGER NOT NULL DEFAULT 0,
            last_mention_seq INTEGER NOT NULL DEFAULT 0,
            joined_at TEXT NOT NULL,
            PRIMARY KEY (conversation_id, user_id)
        );
        CREATE TABLE im_messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL
        );
        CREATE TABLE im_attachments (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            uploader_id INTEGER NOT NULL,
            rel_path TEXT NOT NULL,
            message_id TEXT
        );
        -- 恶意 conv_id（0 成员后会进入 rmtree 候选）
        INSERT INTO im_conversations (id, type, name, owner_id, created_at, updated_at) VALUES
            ('.', 'group', 'dot', 1, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z'),
            ('..', 'group', 'dotdot', 1, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z'),
            ('../escaped', 'group', 'esc', 1, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z'),
            ('conv_safe', 'group', 'safe', 2, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z');
        INSERT INTO im_members VALUES
            ('.', 1, 'owner', 0, 0, '2026-12-14T00:00:00Z'),
            ('..', 1, 'owner', 0, 0, '2026-12-14T00:00:00Z'),
            ('../escaped', 1, 'owner', 0, 0, '2026-12-14T00:00:00Z'),
            ('conv_safe', 2, 'owner', 0, 0, '2026-12-14T00:00:00Z');
        -- 恶意孤儿附件 rel_path 试图删 im.db 或 files 根
        INSERT INTO im_attachments VALUES
            ('a1', 'conv_safe', 1, '../im.db', NULL),
            ('a2', 'conv_safe', 1, '.', NULL);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(settings, "im_dir", str(im_root))
    purge_im_user(1)

    # files 根目录、im.db 以及他人会话文件必须完好无损
    assert im_db.exists()
    assert im_files.exists()
    assert safe_keep_file.exists()
