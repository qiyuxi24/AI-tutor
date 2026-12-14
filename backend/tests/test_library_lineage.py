"""collab-locks-lineage TDD 测试（F7）：多代 Fork 血缘链、遇私有/已删祖先停步脱敏、公开子 Fork、贡献者统计自洽与删号署名兜底。"""
import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_mod
from app.core import library_access as access_mod
from app.core import library_fork as fork_mod
from app.core import library_migration as mig_mod
from app.core import library_store as store_mod
from app.core.auth import create_access_token
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_store import LibraryStore
from app.core.quiz.quiz_store import QuizManager
from app.core.rag.manager import RagManager
from app.main import app


@pytest.fixture
def lineage_env(tmp_path, monkeypatch):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    rag_dir = tmp_path / "rag"

    kg_init = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg_init._conn:
        for uid, uname in (
            (1, "alice"),
            (2, "bob"),
            (3, "carol"),
            (4, "dave"),
            (5, "eve"),
        ):
            kg_init._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (?, ?, 'h')",
                (uid, uname),
            )
    kg_init.close()

    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    rag_mgr = RagManager(data_dir=rag_dir)
    store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=quiz_mgr)

    monkeypatch.setattr(store_mod, "library_store", store)
    monkeypatch.setattr(access_mod, "default_library_store", store)
    monkeypatch.setattr(mig_mod, "default_library_store", store)
    monkeypatch.setattr(fork_mod, "library_store", store)
    monkeypatch.setattr(fork_mod, "kb_manager", kb_mgr)
    monkeypatch.setattr(fork_mod, "quiz_manager", quiz_mgr)
    monkeypatch.setattr(fork_mod, "rag_manager", rag_mgr)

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

    from app.core.rag import node_indexer

    async def _noop_flush(*a, **kw):
        return 0

    monkeypatch.setattr(node_indexer, "flush", _noop_flush)

    return {"kg_dir": kg_dir, "store": store, "kb_mgr": kb_mgr, "quiz_mgr": quiz_mgr, "rag_mgr": rag_mgr}


def _hdr(uid: int, lib_id: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {create_access_token(uid)}"}
    if lib_id:
        h["X-Library-Id"] = lib_id
    return h


def test_three_gen_fork_lineage_private_deleted_stop_and_public_forks(lineage_env):
    store = lineage_env["store"]
    client = TestClient(app)

    # Gen 1: Alice 公开源库
    lib_g1 = store.create_library(user_id=1, name="高等数学源库", subject="数学", visibility="public")
    kg1 = KnowledgeGraph(user_id=1, data_dir=lineage_env["kg_dir"], library_id=lib_g1["id"])
    try:
        kg1.create_node_with_content({"id": "n_g1", "name": "数列极限", "subject": "数学"}, "正文", actor_id=1)
    finally:
        kg1.close()

    # Gen 2: Bob Fork 公开子库 + Bob 另外 Fork 一个私有子库（供测试 public_forks 过滤）
    g2_res = fork_mod.fork_library(
        source_library_id=lib_g1["id"],
        dst_uid=2,
        name="高数·Bob精讲版",
        store=store,
        kb_mgr=lineage_env["kb_mgr"],
        quiz_mgr=lineage_env["quiz_mgr"],
        rag_mgr=lineage_env["rag_mgr"],
    )
    lib_g2 = store.publish_library(g2_res["library"]["id"], 2)
    g2_priv = fork_mod.fork_library(
        source_library_id=lib_g1["id"],
        dst_uid=2,
        name="高数·Bob私密笔记",
        store=store,
        kb_mgr=lineage_env["kb_mgr"],
        quiz_mgr=lineage_env["quiz_mgr"],
        rag_mgr=lineage_env["rag_mgr"],
    )["library"]

    # Gen 3: Carol 从 Gen 2 Fork 并公开
    g3_res = fork_mod.fork_library(
        source_library_id=lib_g2["id"],
        dst_uid=3,
        name="高数·Carol冲刺版",
        store=store,
        kb_mgr=lineage_env["kb_mgr"],
        quiz_mgr=lineage_env["quiz_mgr"],
        rag_mgr=lineage_env["rag_mgr"],
    )
    lib_g3 = store.publish_library(g3_res["library"]["id"], 3)

    # 1. 3 代全部公开时，Dave 看到完整 2 层祖先链
    r_lin3 = client.get(f"/api/v1/libraries/{lib_g3['id']}/lineage", headers=_hdr(4))
    assert r_lin3.status_code == 200, r_lin3.text
    d3 = r_lin3.json()
    assert len(d3["ancestors"]) == 2
    assert d3["ancestors"][0] == {
        "depth": 1,
        "library_id": lib_g2["id"],
        "name": "高数·Bob精讲版",
        "owner_username": "bob",
        "accessible": True,
    }
    assert d3["ancestors"][1] == {
        "depth": 2,
        "library_id": lib_g1["id"],
        "name": "高等数学源库",
        "owner_username": "alice",
        "accessible": True,
    }

    # 2. public_forks 仅含公开子 Fork（不含 g2_priv）
    r_lin1 = client.get(f"/api/v1/libraries/{lib_g1['id']}/lineage", headers=_hdr(4))
    assert r_lin1.status_code == 200
    pub_ids = [f["library_id"] for f in r_lin1.json()["public_forks"]]
    assert lib_g2["id"] in pub_ids
    assert g2_priv["id"] not in pub_ids

    # 3. Bob 将 Gen 2 撤回为私有 → Dave 查 Gen 3 血缘在 depth=1 立即停步且 accessible=False，绝不泄露 Gen 1
    store.unpublish_library(lib_g2["id"], 2)
    r_priv_stop = client.get(f"/api/v1/libraries/{lib_g3['id']}/lineage", headers=_hdr(4))
    assert r_priv_stop.status_code == 200
    anc_priv = r_priv_stop.json()["ancestors"]
    assert len(anc_priv) == 1
    assert anc_priv[0] == {
        "depth": 1,
        "library_id": lib_g2["id"],
        "name": "高数·Bob精讲版",
        "owner_username": "bob",
        "accessible": False,
    }

    # 4. Bob 删除 Gen 2（保留 g2_priv 避免触碰最后一个库限制）→ 响应与私有完全同构，不暴露 deleted vs private
    store.delete_library(lib_g2["id"], owner_id=2)
    r_del_stop = client.get(f"/api/v1/libraries/{lib_g3['id']}/lineage", headers=_hdr(4))
    assert r_del_stop.status_code == 200
    anc_del = r_del_stop.json()["ancestors"]
    assert anc_del == anc_priv


def test_contributors_attribution_public_viewer_hiding_and_deleted_user_fallback(lineage_env):
    from app.core.library_collab import add_or_update_member

    store = lineage_env["store"]
    lib = store.create_library(user_id=1, name="协作署名库", subject="数学", visibility="public")
    lib_id = lib["id"]
    add_or_update_member(lib_id, owner_id=1, username="bob", role="editor", store=store)
    add_or_update_member(lib_id, owner_id=1, username="eve", role="viewer", store=store)

    client = TestClient(app)

    # Alice 创建 2 个节点，Bob 创建 1 个节点并修改 Alice 的 n_a2
    r1 = client.post(
        "/api/v1/knowledge/node",
        headers=_hdr(1, lib_id),
        json={"id": "n_a1", "name": "导数定义", "subject": "数学", "content": "正文1"},
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/v1/knowledge/node",
        headers=_hdr(1, lib_id),
        json={"id": "n_a2", "name": "微分中值定理", "subject": "数学", "content": "正文2"},
    )
    assert r2.status_code == 200
    r3 = client.post(
        "/api/v1/knowledge/node",
        headers=_hdr(2, lib_id),
        json={"id": "n_b1", "name": "泰勒公式", "subject": "数学", "content": "正文3"},
    )
    assert r3.status_code == 200
    r_edit = client.put(
        "/api/v1/knowledge/node/n_a2",
        headers=_hdr(2, lib_id),
        json={"content": "# 微分中值定理\n\nBob修订版"},
    )
    assert r_edit.status_code == 200

    # 1. Owner Alice 看到的贡献者统计：owner 置顶、总数严格等于节点数 3、含 0 贡献 viewer Eve
    r_own = client.get(f"/api/v1/libraries/{lib_id}/lineage", headers=_hdr(1))
    assert r_own.status_code == 200
    contribs_own = r_own.json()["contributors"]
    assert contribs_own[0]["username"] == "alice"
    assert contribs_own[0]["role"] == "owner"
    by_user = {c["username"]: c for c in contribs_own}
    assert by_user["alice"]["created_nodes"] == 2
    assert by_user["alice"]["last_updated_nodes"] == 1
    assert by_user["bob"]["created_nodes"] == 1
    assert by_user["bob"]["last_updated_nodes"] == 2
    assert by_user["eve"]["role"] == "viewer"
    assert sum(c["created_nodes"] for c in contribs_own) == 3
    assert sum(c["last_updated_nodes"] for c in contribs_own) == 3

    # 2. 陌生人 Dave (public_viewer) 看不到无贡献私密 viewer Eve
    r_pub = client.get(f"/api/v1/libraries/{lib_id}/lineage", headers=_hdr(4))
    assert r_pub.status_code == 200
    contribs_pub = r_pub.json()["contributors"]
    assert "eve" not in {c["username"] for c in contribs_pub}
    assert sum(c["created_nodes"] for c in contribs_pub) == 3
    assert sum(c["last_updated_nodes"] for c in contribs_pub) == 3

    # 3. 协作者 Bob 账号被注销（模拟 ON DELETE SET NULL）：不阻断删号 + 署名显示「已注销用户」+ 总数仍自洽
    with store._connect() as conn:
        with conn:
            conn.execute("DELETE FROM library_members WHERE user_id = 2")
            conn.execute("DELETE FROM users WHERE id = 2")

    n_b1_detail = client.get("/api/v1/knowledge/node/n_b1", headers=_hdr(1, lib_id)).json()
    assert n_b1_detail["created_by"] is None
    assert n_b1_detail["created_by_name"] == "已注销用户"
    assert n_b1_detail["updated_by"] is None
    assert n_b1_detail["updated_by_name"] == "已注销用户"

    r_after = client.get(f"/api/v1/libraries/{lib_id}/lineage", headers=_hdr(1))
    assert r_after.status_code == 200
    contribs_after = r_after.json()["contributors"]
    assert any(c["username"] == "已注销用户" and c["created_nodes"] == 1 for c in contribs_after)
    assert sum(c["created_nodes"] for c in contribs_after) == 3
    assert sum(c["last_updated_nodes"] for c in contribs_after) == 3


def test_lineage_max_depth_10_and_cycle_guard(lineage_env):
    """血缘链深度上限 10 层截断 + 环路保护（A -> B -> A 不死循环）。"""
    store = lineage_env["store"]
    client = TestClient(app)

    # 1. 构造 12 代公开血缘链：链末节点查 lineage 最多返回 10 层祖先
    prev = store.create_library(user_id=1, name="Gen0", subject="数学", visibility="public")
    chain_ids = [prev["id"]]
    for i in range(1, 13):
        nxt = store.create_library(
            user_id=1,
            name=f"Gen{i}",
            subject="数学",
            visibility="public",
            forked_from=prev["id"],
            forked_from_name=prev["name"],
            forked_from_owner="alice",
        )
        chain_ids.append(nxt["id"])
        prev = nxt

    r_deep = client.get(f"/api/v1/libraries/{chain_ids[-1]}/lineage", headers=_hdr(1))
    assert r_deep.status_code == 200
    anc = r_deep.json()["ancestors"]
    assert len(anc) == 10
    assert [a["depth"] for a in anc] == list(range(1, 11))

    # 2. 环路保护：A <-> B 互相指向，安全终止不死循环
    lib_a = store.create_library(user_id=1, name="CycleA", subject="数学", visibility="public")
    lib_b = store.create_library(
        user_id=1,
        name="CycleB",
        subject="数学",
        visibility="public",
        forked_from=lib_a["id"],
        forked_from_name="CycleA",
        forked_from_owner="alice",
    )
    with store._connect() as conn:
        with conn:
            conn.execute(
                "UPDATE libraries SET forked_from = ?, forked_from_name = 'CycleB' WHERE id = ?",
                (lib_b["id"], lib_a["id"]),
            )
    r_cyc = client.get(f"/api/v1/libraries/{lib_a['id']}/lineage", headers=_hdr(1))
    assert r_cyc.status_code == 200
    assert [a["library_id"] for a in r_cyc.json()["ancestors"]] == [lib_b["id"]]
