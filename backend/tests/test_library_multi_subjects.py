"""Multi-Subject Knowledge Libraries TDD 测试套件。

覆盖：
1. Schema 与旧库自动迁移（libraries.subjects_json 补列、幂等、保留 legacy subject、兜底解析）
2. 学科归一化与边界校验（去空、保序去重、最多 5 个、单标签 ≤ 24 字符、空格不拆词）
3. CRUD / 发布 / 清空 / API 状态码映射（POST/PATCH/publish/fork 的 subjects 支持与 400/422 校验）
4. `_batch_counts_for` 单次批量提取 `node_subjects`（去重、trim、排序、跨库隔离、零 N+1）
5. 广场多学科聚合计数 `/plaza/subjects`、多标签精确筛选 + 精确分页 + `q` 命中第二/三标签
6. Fork 保留与覆盖 `subjects`（含空列表清空与旧库继承）
7. IM `library_card` 载荷携带 `subjects`（并保留 `subject` 向后兼容）
"""
from __future__ import annotations

import importlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.core import auth as auth_mod
from app.core import event_bus
from app.core import library_access as access_mod
from app.core import library_collab as collab_mod
from app.core import library_migration as mig_mod
from app.core import library_store as store_mod
from app.core import rate_limiter as rl_mod
from app.core.auth import create_access_token
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_migration import ensure_user_libraries
from app.core.library_store import (
    MAX_LIBRARY_SUBJECTS,
    MAX_SUBJECT_LEN,
    LibraryStore,
    normalize_library_subjects,
    parse_library_subjects,
)
from app.core.quiz.quiz_store import QuizManager
from app.core.rag.manager import RagManager
from app.main import app


def _hdr(uid: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uid)}"}


@pytest.fixture
def msub_env(tmp_path, monkeypatch):
    """隔离 knowledge.db / kb / quiz / rag / im.db 与限流器的端到端环境。"""
    from app.api.v1 import im as im_api
    from app.core.im import store as im_store_mod
    from app.core.im.store import ImStore

    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    rag_dir = tmp_path / "rag"
    im_dir = tmp_path / "im"

    kg_init = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg_init._conn:
        for uid, uname in ((1, "alice"), (2, "bob"), (3, "carol")):
            kg_init._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash, status, role)"
                " VALUES (?, ?, 'h', 'active', 'user')",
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
    im_store = ImStore(im_dir=im_dir, knowledge_dir=kg_dir, library_store=fresh_store)

    monkeypatch.setattr(auth_mod, "_users_db_path", lambda: kg_dir / "knowledge.db")
    monkeypatch.setattr(store_mod, "library_store", fresh_store)
    monkeypatch.setattr(access_mod, "default_library_store", fresh_store)
    monkeypatch.setattr(mig_mod, "default_library_store", fresh_store)
    monkeypatch.setattr(collab_mod, "default_library_store", fresh_store)
    monkeypatch.setattr(im_store_mod, "im_store", im_store)
    monkeypatch.setattr(im_api, "im_store", im_store)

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
            monkeypatch.setattr(
                m, "fork_rate_limiter", rl_mod.RateLimiter(max_requests=50, window_seconds=60)
            )
        if hasattr(m, "notify"):
            monkeypatch.setattr(m, "notify", lambda *a, **kw: None)

    monkeypatch.setattr(
        im_api, "im_message_limiter", rl_mod.RateLimiter(max_requests=50, window_seconds=60)
    )
    monkeypatch.setattr(event_bus, "notify", lambda *a, **kw: None)

    from app.core.kg import core as kg_core

    real_kg_init = kg_core._KGBase.__init__

    def _patched_kg_init(self, user_id, data_dir=None, library_id=None):
        real_kg_init(self, user_id, data_dir or kg_dir, library_id=library_id)

    monkeypatch.setattr(kg_core._KGBase, "__init__", _patched_kg_init)

    client = TestClient(app)
    yield {
        "client": client,
        "store": fresh_store,
        "im_store": im_store,
        "kg_dir": kg_dir,
        "kb_mgr": kb_mgr,
        "quiz_mgr": quiz_mgr,
        "rag_mgr": rag_mgr,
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


# ══════════════════════════════════════════════════════════════════
#  1. Schema & Legacy DB Auto-Migration
# ══════════════════════════════════════════════════════════════════

def test_fresh_schema_has_subjects_json_and_keeps_legacy_subject(tmp_path):
    kg = KnowledgeGraph(user_id=1, data_dir=tmp_path)
    try:
        cols = {r[1] for r in kg._conn.execute("PRAGMA table_info(libraries)").fetchall()}
        assert "subject" in cols
        assert "subjects_json" in cols
    finally:
        kg.close()


def test_legacy_db_auto_migrates_subjects_json_and_falls_back_to_legacy_subject(tmp_path):
    """已有 libraries（无 subjects_json 列）的老库被 LibraryStore 打开时无损自动补列并回落读 legacy subject。"""
    kg_dir = tmp_path / "knowledge"
    kg_dir.mkdir(parents=True)
    db_path = kg_dir / "knowledge.db"

    # 先按新结构建齐其他表，再将 libraries 还原成旧结构（缺 subjects_json 列）模拟真实升级场景
    kg_init = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg_init._conn:
        kg_init._conn.execute(
            "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (1, 'alice', 'h')"
        )
    kg_init.close()

    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DROP TABLE libraries")
        conn.execute("""
            CREATE TABLE libraries (
                id                TEXT PRIMARY KEY,
                user_id           INTEGER NOT NULL REFERENCES users(id),
                name              TEXT NOT NULL,
                subject           TEXT NOT NULL DEFAULT '',
                description       TEXT NOT NULL DEFAULT '',
                visibility        TEXT NOT NULL DEFAULT 'private',
                is_default        INTEGER NOT NULL DEFAULT 0,
                forked_from       TEXT,
                forked_from_name  TEXT NOT NULL DEFAULT '',
                forked_from_owner TEXT NOT NULL DEFAULT '',
                fork_count        INTEGER NOT NULL DEFAULT 0,
                published_at      TEXT,
                created_at        TEXT DEFAULT (datetime('now')),
                updated_at        TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute(
            """
            INSERT INTO libraries (id, user_id, name, subject, description, visibility, is_default)
            VALUES ('lib_legacy', 1, '老版本高数库', '高等数学', '存量数据', 'public', 1)
            """
        )
    conn.close()

    # 直接通过 LibraryStore 打开（不提前手工调 KnowledgeGraph），必须触发自动迁移
    store = LibraryStore(
        knowledge_dir=kg_dir,
        kb_manager=KbManager(data_dir=tmp_path / "kb"),
        quiz_manager=QuizManager(data_dir=tmp_path / "quiz"),
    )
    lib = store.get_library("lib_legacy", actor_id=1)
    assert lib is not None
    assert lib["name"] == "老版本高数库"
    assert lib["subject"] == "高等数学"
    assert lib["subjects"] == ["高等数学"]
    assert lib["node_subjects"] == []

    # 确认列已落盘，且二次打开幂等
    check_conn = sqlite3.connect(str(db_path))
    try:
        cols = {r[1] for r in check_conn.execute("PRAGMA table_info(libraries)").fetchall()}
        assert "subjects_json" in cols
        raw_val = check_conn.execute(
            "SELECT subjects_json FROM libraries WHERE id = 'lib_legacy'"
        ).fetchone()[0]
        assert raw_val == "[]"
    finally:
        check_conn.close()

    # 广场筛选与聚合对存量库依然完全兼容
    assert store.list_public_subjects() == [{"subject": "高等数学", "count": 1}]
    plaza = store.list_public_libraries(subject="高等数学")
    assert [it["id"] for it in plaza["items"]] == ["lib_legacy"]
    assert plaza["items"][0]["subjects"] == ["高等数学"]

    # KnowledgeGraph 二次打开幂等无损
    kg_again = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    kg_again.close()
    assert store.get_library("lib_legacy", actor_id=1)["subjects"] == ["高等数学"]


# ══════════════════════════════════════════════════════════════════
#  2. Normalization & Parsing Helpers
# ══════════════════════════════════════════════════════════════════

def test_normalize_library_subjects_dedup_order_whitespace_and_precedence():
    assert MAX_LIBRARY_SUBJECTS == 5
    assert MAX_SUBJECT_LEN == 24

    assert normalize_library_subjects(
        subjects=[" 线性代数 ", "", "   ", "高等数学", "线性代数", "概率论"]
    ) == ["线性代数", "高等数学", "概率论"]

    # 单学科不按空格拆词
    assert normalize_library_subjects(subject="  Linear Algebra  ") == ["Linear Algebra"]
    assert normalize_library_subjects(subject="   ") == []
    assert normalize_library_subjects() == []

    # subjects 优先于 subject（含显式空列表清空）
    assert normalize_library_subjects(subjects=[], subject="高等数学") == []
    assert normalize_library_subjects(subjects=["物理"], subject="高等数学") == ["物理"]

    # 恰好 5 个（含重复项去重后为 5 个）允许通过
    assert normalize_library_subjects(
        subjects=["A", "B", "C", "D", "E", "A", " "]
    ) == ["A", "B", "C", "D", "E"]

    # 恰好 24 字符允许通过
    exact_24 = "a" * 24
    assert normalize_library_subjects(subjects=[exact_24]) == [exact_24]
    assert normalize_library_subjects(subject=exact_24) == [exact_24]


def test_normalize_library_subjects_rejects_over_limit_and_over_length():
    with pytest.raises(ValueError, match="单个知识库最多设置 5 个学科标签"):
        normalize_library_subjects(subjects=["S1", "S2", "S3", "S4", "S5", "S6"])

    over_24 = "学" * 25
    with pytest.raises(ValueError, match="单个学科标签长度不能超过 24 个字符"):
        normalize_library_subjects(subjects=["高等数学", over_24])

    with pytest.raises(ValueError, match="单个学科标签长度不能超过 24 个字符"):
        normalize_library_subjects(subject=over_24)


def test_normalize_library_subjects_rejects_wrong_types_and_none_items():
    for bad in ("高等数学", b"math", {"a": 1}, 123, {"高数"}):
        with pytest.raises(ValueError, match="学科标签列表必须为字符串数组"):
            normalize_library_subjects(subjects=bad)  # type: ignore[arg-type]

    for bad_list in (["高等数学", None], ["高等数学", 123], [True]):
        with pytest.raises(ValueError, match="学科标签必须为字符串"):
            normalize_library_subjects(subjects=bad_list)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="学科标签必须为字符串"):
        normalize_library_subjects(subject=123)  # type: ignore[arg-type]

    # fail-fast: 第 6 个不同合法标签一出现即抛出，即使后面还有更多元素
    with pytest.raises(ValueError, match="单个知识库最多设置 5 个学科标签"):
        normalize_library_subjects(subjects=["S1", "S2", "S3", "S4", "S5", "S6", "S7"])


def test_parse_library_subjects_handles_json_fallback_and_corrupt_values():
    assert parse_library_subjects('["高等数学", "线性代数"]', "高等数学") == ["高等数学", "线性代数"]
    assert parse_library_subjects("[]", "高等数学") == ["高等数学"]
    assert parse_library_subjects("", "  高等数学  ") == ["高等数学"]
    assert parse_library_subjects(None, "高等数学") == ["高等数学"]
    assert parse_library_subjects("not-valid-json", "高等数学") == ["高等数学"]
    assert parse_library_subjects('{"a": 1}', "高等数学") == ["高等数学"]
    assert parse_library_subjects('["  ", ""]', "高等数学") == ["高等数学"]
    assert parse_library_subjects("[]", "") == []
    assert parse_library_subjects(None, None) == []
    assert parse_library_subjects('[" 高数 ", "高数", "线代"]', "旧学科") == ["高数", "线代"]


# ══════════════════════════════════════════════════════════════════
#  3. CRUD, Publish, Clear & Validation via API
# ══════════════════════════════════════════════════════════════════

def test_crud_publish_clear_and_validation_via_api(msub_env):
    c = msub_env["client"]
    alice = _hdr(1)

    # 1) 创建多学科库
    r_create = c.post(
        "/api/v1/libraries",
        json={
            "name": "考研数学全科",
            "subjects": [" 高等数学 ", "线性代数", "概率论", "高等数学", ""],
            "description": "三科合集",
        },
        headers=alice,
    )
    assert r_create.status_code == 201, r_create.text
    lib = r_create.json()
    lid = lib["id"]
    assert lib["subjects"] == ["高等数学", "线性代数", "概率论"]
    assert lib["subject"] == "高等数学"
    assert lib["node_subjects"] == []

    # 2) 创建兼容旧版单 subject 字段
    r_legacy = c.post(
        "/api/v1/libraries",
        json={"name": "旧客户端库", "subject": "数据结构"},
        headers=alice,
    )
    assert r_legacy.status_code == 201
    assert r_legacy.json()["subjects"] == ["数据结构"]
    assert r_legacy.json()["subject"] == "数据结构"

    # 3) 个人库按第二标签筛选
    r_filter = c.get("/api/v1/libraries", params={"subject": "线性代数"}, headers=alice)
    assert r_filter.status_code == 200
    assert [it["id"] for it in r_filter.json()["items"]] == [lid]

    # 4) PATCH 更新多学科标签
    r_upd = c.patch(
        f"/api/v1/libraries/{lid}",
        json={"subjects": ["线性代数", "离散数学"]},
        headers=alice,
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["subjects"] == ["线性代数", "离散数学"]
    assert r_upd.json()["subject"] == "线性代数"

    # 5) PATCH 传 subjects=[] 彻底清空（不返回 422 空更新）
    r_clear = c.patch(
        f"/api/v1/libraries/{lid}",
        json={"subjects": []},
        headers=alice,
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["subjects"] == []
    assert r_clear.json()["subject"] == ""

    # 6) Publish 时同步写入多学科；Unpublish 后保留
    r_pub = c.post(
        f"/api/v1/libraries/{lid}/publish",
        json={"subjects": ["高等数学", "线性代数"], "description": "公开三科"},
        headers=alice,
    )
    assert r_pub.status_code == 200
    assert r_pub.json()["subjects"] == ["高等数学", "线性代数"]
    assert r_pub.json()["subject"] == "高等数学"

    r_unpub = c.post(f"/api/v1/libraries/{lid}/unpublish", headers=alice)
    assert r_unpub.status_code == 200
    assert r_unpub.json()["subjects"] == ["高等数学", "线性代数"]
    assert r_unpub.json()["subject"] == "高等数学"

    # 7) 校验越界（>5 或 >24 字符）在 create / patch / publish / fork 均映射为 400 或 422（绝不 500）
    too_many = ["A1", "A2", "A3", "A4", "A5", "A6"]
    too_long = ["超" * 25]

    for payload in ({"name": "坏库", "subjects": too_many}, {"name": "坏库", "subjects": too_long}):
        r = c.post("/api/v1/libraries", json=payload, headers=alice)
        assert r.status_code in (400, 422)

    for payload in ({"subjects": too_many}, {"subjects": too_long}, {"subject": "超" * 25}):
        r = c.patch(f"/api/v1/libraries/{lid}", json=payload, headers=alice)
        assert r.status_code in (400, 422)

    for payload in ({"subjects": too_many}, {"subjects": too_long}):
        r = c.post(f"/api/v1/libraries/{lid}/publish", json=payload, headers=alice)
        assert r.status_code in (400, 422)

    # 先发布再测 fork 参数校验
    assert c.post(f"/api/v1/libraries/{lid}/publish", headers=alice).status_code == 200
    for payload in ({"subjects": too_many}, {"subjects": too_long}):
        r = c.post(f"/api/v1/libraries/{lid}/fork", json=payload, headers=_hdr(2))
        assert r.status_code in (400, 422)

    # 8) 防御性 max_length=50 及错误类型（非数组/含非字符串）在所有端点返回 422
    over_50 = ["A"] * 51
    assert c.post("/api/v1/libraries", json={"name": "超长数组", "subjects": over_50}, headers=alice).status_code == 422
    assert c.patch(f"/api/v1/libraries/{lid}", json={"subjects": over_50}, headers=alice).status_code == 422
    assert c.post(f"/api/v1/libraries/{lid}/publish", json={"subjects": over_50}, headers=alice).status_code == 422
    assert c.post(f"/api/v1/libraries/{lid}/fork", json={"subjects": over_50}, headers=_hdr(2)).status_code == 422
    assert c.post("/api/v1/libraries", json={"name": "字符串误传", "subjects": "高等数学"}, headers=alice).status_code == 422
    assert c.post("/api/v1/libraries", json={"name": "含空项", "subjects": ["高等数学", None]}, headers=alice).status_code == 422


# ══════════════════════════════════════════════════════════════════
#  4. Batched node_subjects Extraction (Zero N+1)
# ══════════════════════════════════════════════════════════════════

def test_batch_node_subjects_sorted_distinct_trimmed_and_zero_n_plus_1(msub_env):
    store = msub_env["store"]
    kg_dir = msub_env["kg_dir"]
    c = msub_env["client"]

    lib_a = store.create_library(1, name="综合库A", subjects=["高等数学"])
    lib_b = store.create_library(1, name="空库B", subjects=["物理"])
    lib_c = store.create_library(1, name="单科库C", subjects=["化学"])
    store.publish_library(lib_a["id"], 1)

    kg_a = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lib_a["id"])
    kg_c = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lib_c["id"])
    try:
        kg_a.create_node_with_content({"id": "na1", "name": "矩阵", "subject": " 线性代数 "}, "正文")
        kg_a.create_node_with_content({"id": "na2", "name": "特征值", "subject": "线性代数"}, "正文")
        kg_a.create_node_with_content({"id": "na3", "name": "极限", "subject": "高等数学"}, "正文")
        kg_a.create_node_with_content({"id": "na4", "name": "随笔", "subject": "   "}, "正文")
        kg_a.create_node_with_content({"id": "na5", "name": "贝叶斯", "subject": "概率论"}, "正文")
        kg_c.create_node_with_content({"id": "nc1", "name": "化学键", "subject": "无机化学"}, "正文")
    finally:
        kg_a.close()
        kg_c.close()

    expected_a = sorted(["线性代数", "高等数学", "概率论"])

    # get_library / list_libraries / list_public_libraries / GET /plaza/{id} 全部携带 node_subjects
    assert store.get_library(lib_a["id"], actor_id=1)["node_subjects"] == expected_a
    assert store.get_library(lib_b["id"], actor_id=1)["node_subjects"] == []

    listed = {it["id"]: it for it in store.list_libraries(1)["items"]}
    assert listed[lib_a["id"]]["node_subjects"] == expected_a
    assert listed[lib_b["id"]]["node_subjects"] == []
    assert listed[lib_c["id"]]["node_subjects"] == ["无机化学"]

    plaza_detail = c.get(f"/api/v1/plaza/{lib_a['id']}", headers=_hdr(2)).json()
    assert plaza_detail["library"]["node_subjects"] == expected_a

    # 验证 _batch_counts_for 对 3 个库只执行 1 次 nodes 学科分组/去重 SQL（零 N+1）
    executed_sql: list[str] = []
    with store._connect() as conn:
        conn.set_trace_callback(executed_sql.append)
        counts = store._batch_counts_for(
            conn,
            [
                {"id": lib_a["id"], "user_id": 1},
                {"id": lib_b["id"], "user_id": 1},
                {"id": lib_c["id"], "user_id": 1},
            ],
        )
        conn.set_trace_callback(None)
    assert counts[lib_a["id"]]["node_count"] == 5
    assert counts[lib_a["id"]]["node_subjects"] == expected_a
    assert counts[lib_b["id"]]["node_count"] == 0
    assert counts[lib_b["id"]]["node_subjects"] == []
    assert counts[lib_c["id"]]["node_count"] == 1
    assert counts[lib_c["id"]]["node_subjects"] == ["无机化学"]
    nodes_queries = [s for s in executed_sql if "FROM nodes" in s]
    assert len(nodes_queries) == 1


# ══════════════════════════════════════════════════════════════════
#  5. Plaza Multi-Subject Aggregation, Exact Tag Filter, Pagination & Search
# ══════════════════════════════════════════════════════════════════

def test_plaza_multi_subject_counts_filter_pagination_and_search(msub_env):
    c = msub_env["client"]
    store = msub_env["store"]
    bob = _hdr(2)

    l1 = store.create_library(1, name="数分与线代", subjects=["高等数学", "线性代数"])
    l2 = store.create_library(1, name="AI 数学基础", subjects=["概率论", "线性代数", "最优化"])
    l3 = store.create_library(1, name="线代专题", subjects=["线性代数"])
    l4 = store.create_library(1, name="私密线代", subjects=["线性代数", "概率论"])
    # 模拟存量仅填 legacy subject 的公开库（subjects_json='[]'）
    l5 = store.create_library(1, name="经典物理", subject="")
    with store._connect() as conn:
        with conn:
            conn.execute(
                "UPDATE libraries SET subject = '物理', subjects_json = '[]' WHERE id = ?",
                (l5["id"],),
            )

    for lid, forks in ((l1["id"], 30), (l2["id"], 20), (l3["id"], 10), (l5["id"], 5)):
        store.publish_library(lid, 1)
        with store._connect() as conn:
            with conn:
                conn.execute("UPDATE libraries SET fork_count = ? WHERE id = ?", (forks, lid))
    # l4 保持 private，不应计入

    # 1) GET /plaza/subjects：多标签库在每个标签各计 +1，按 (-count, subject) 排序
    r_subjs = c.get("/api/v1/plaza/subjects", headers=bob)
    assert r_subjs.status_code == 200
    expected_counts = [
        {"subject": "线性代数", "count": 3},
        *[
            {"subject": s, "count": 1}
            for s in sorted(["高等数学", "概率论", "最优化", "物理"])
        ],
    ]
    assert r_subjs.json()["subjects"] == expected_counts

    # 2) GET /plaza?subject=线性代数 命中 1/2 标签且 SQL 分页 100% 精确
    r_p1 = c.get(
        "/api/v1/plaza",
        params={"subject": "线性代数", "sort": "popular", "page": 1, "page_size": 2},
        headers=bob,
    )
    assert r_p1.status_code == 200
    b1 = r_p1.json()
    assert b1["pagination"] == {"page": 1, "page_size": 2, "total_items": 3, "total_pages": 2}
    assert [it["id"] for it in b1["items"]] == [l1["id"], l2["id"]]
    assert b1["items"][0]["subjects"] == ["高等数学", "线性代数"]
    assert b1["items"][0]["subject"] == "高等数学"

    r_p2 = c.get(
        "/api/v1/plaza",
        params={"subject": "线性代数", "sort": "popular", "page": 2, "page_size": 2},
        headers=bob,
    )
    assert r_p2.status_code == 200
    b2 = r_p2.json()
    assert b2["pagination"] == {"page": 2, "page_size": 2, "total_items": 3, "total_pages": 2}
    assert [it["id"] for it in b2["items"]] == [l3["id"]]

    # 3) 精确匹配第 3 个标签与 legacy 兜底标签
    r_opt = c.get("/api/v1/plaza", params={"subject": "最优化"}, headers=bob)
    assert [it["id"] for it in r_opt.json()["items"]] == [l2["id"]]

    r_phy = c.get("/api/v1/plaza", params={"subject": "物理"}, headers=bob)
    assert [it["id"] for it in r_phy.json()["items"]] == [l5["id"]]
    assert r_phy.json()["items"][0]["subjects"] == ["物理"]

    # 4) q 模糊搜索命中第 3 个标签（name/description/主 subject 均不含"最优化"）
    r_q = c.get("/api/v1/plaza", params={"q": "最优化"}, headers=bob)
    assert r_q.status_code == 200
    assert [it["id"] for it in r_q.json()["items"]] == [l2["id"]]

    # 5) q 搜索 JSON 标点（[, ], ", ,）绝不误命中无关库；真实含 " 的标签可正常命中
    for punct in ("[", "]", '"', ","):
        r_punct = c.get("/api/v1/plaza", params={"q": punct}, headers=bob)
        assert r_punct.status_code == 200
        assert r_punct.json()["items"] == [], f"q={punct!r} 不应误命中 JSON 语法字符"

    l_quote = store.create_library(1, name="引文专项", subjects=['"A"课程'])
    store.publish_library(l_quote["id"], 1)
    r_quote = c.get("/api/v1/plaza", params={"q": '"'}, headers=bob)
    assert r_quote.status_code == 200
    assert [it["id"] for it in r_quote.json()["items"]] == [l_quote["id"]]

    # 6) q 搜索对 legacy 仅填 subject 的库依然生效
    r_legacy_q = c.get("/api/v1/plaza", params={"q": "物理"}, headers=bob)
    assert r_legacy_q.status_code == 200
    assert [it["id"] for it in r_legacy_q.json()["items"]] == [l5["id"]]


# ══════════════════════════════════════════════════════════════════
#  6. Fork Preserves & Overrides Subjects
# ══════════════════════════════════════════════════════════════════

def test_fork_preserves_and_overrides_subjects(msub_env):
    c = msub_env["client"]
    store = msub_env["store"]
    bob = _hdr(2)

    src = store.create_library(
        1, name="多科公开库", subjects=["高等数学", "线性代数", "概率论"], description="源库"
    )
    store.publish_library(src["id"], 1)

    # 1) 默认 Fork 完整保留 subjects 与主 subject
    r_fork1 = c.post(f"/api/v1/libraries/{src['id']}/fork", headers=bob)
    assert r_fork1.status_code == 201, r_fork1.text
    forked1 = r_fork1.json()["library"]
    assert forked1["subjects"] == ["高等数学", "线性代数", "概率论"]
    assert forked1["subject"] == "高等数学"

    # 2) Fork 传入 subjects 覆盖（不改变源库）
    r_fork2 = c.post(
        f"/api/v1/libraries/{src['id']}/fork",
        json={"name": "定制副本", "subjects": ["微积分", "线代"]},
        headers=bob,
    )
    assert r_fork2.status_code == 201, r_fork2.text
    forked2 = r_fork2.json()["library"]
    assert forked2["subjects"] == ["微积分", "线代"]
    assert forked2["subject"] == "微积分"
    assert store.get_library(src["id"], actor_id=1)["subjects"] == ["高等数学", "线性代数", "概率论"]

    # 3) Fork 传入 subjects=[] 显式清空
    r_fork3 = c.post(
        f"/api/v1/libraries/{src['id']}/fork",
        json={"name": "无标签副本", "subjects": []},
        headers=bob,
    )
    assert r_fork3.status_code == 201, r_fork3.text
    forked3 = r_fork3.json()["library"]
    assert forked3["subjects"] == []
    assert forked3["subject"] == ""

    # 4) Fork 仅存 legacy subject（subjects_json='[]'）的老公开库仍完整继承学科
    legacy_src = store.create_library(1, name="老公开库", subject="")
    with store._connect() as conn:
        with conn:
            conn.execute(
                "UPDATE libraries SET subject = '离散数学', subjects_json = '[]' WHERE id = ?",
                (legacy_src["id"],),
            )
    store.publish_library(legacy_src["id"], 1)
    r_fork4 = c.post(f"/api/v1/libraries/{legacy_src['id']}/fork", headers=bob)
    assert r_fork4.status_code == 201, r_fork4.text
    forked4 = r_fork4.json()["library"]
    assert forked4["subjects"] == ["离散数学"]
    assert forked4["subject"] == "离散数学"


def test_fork_clamps_legacy_overlong_subject_and_migration_handles_overlong_node_subject(
    msub_env,
):
    c = msub_env["client"]
    store = msub_env["store"]
    kg_dir = msub_env["kg_dir"]
    quiz_mgr = msub_env["quiz_mgr"]
    bob = _hdr(2)

    long_subj = "超长历史学科名称超过二十四个字符的存量课程一二三四五"  # len > 24
    assert len(long_subj) > MAX_SUBJECT_LEN
    expected_clamped = long_subj[:MAX_SUBJECT_LEN].strip()

    # 1) Fork 继承存量 >24 字旧学科（不显式覆盖）应自动安全截断而非失败
    legacy_long = store.create_library(1, name="存量长学科库", subject="")
    with store._connect() as conn:
        with conn:
            conn.execute(
                "UPDATE libraries SET subject = ?, subjects_json = '[]' WHERE id = ?",
                (long_subj, legacy_long["id"]),
            )
    store.publish_library(legacy_long["id"], 1)

    r_fork = c.post(f"/api/v1/libraries/{legacy_long['id']}/fork", headers=bob)
    assert r_fork.status_code == 201, r_fork.text
    forked = r_fork.json()["library"]
    assert forked["subjects"] == [expected_clamped]
    assert forked["subject"] == expected_clamped

    # 显式传入 >24 字 override 依然严格拒绝（400）
    r_bad = c.post(
        f"/api/v1/libraries/{legacy_long['id']}/fork",
        json={"subjects": [long_subj]},
        headers=bob,
    )
    assert r_bad.status_code == 400

    # 2) ensure_user_libraries 迁移未归库的 >24 字 nodes.subject 与对应题目，不报错且完整映射
    kg_carol = KnowledgeGraph(user_id=3, data_dir=kg_dir)
    try:
        nid = kg_carol.create_node_with_content(
            {"id": "n_long_mig", "name": "长学科节点", "subject": long_subj},
            "# 正文",
        )
    finally:
        kg_carol.close()

    q_store = quiz_mgr._get_store(3)
    qid = q_store.save_questions(
        [{
            "id": "q_long_1",
            "type": "single",
            "question": "测试长学科题目?",
            "options": [{"label": "A", "value": "1"}],
            "answer": ["A"],
            "knowledge_point": "未匹配名",
        }],
        subject=long_subj,
    )[0]

    ensure_user_libraries(3, store=store)
    carol_libs = store.list_libraries(3, scope="owned")["items"]
    assert len(carol_libs) == 1
    mig_lib = carol_libs[0]
    assert mig_lib["name"] == long_subj
    assert mig_lib["subject"] == expected_clamped
    assert mig_lib["subjects"] == [expected_clamped]

    kg_chk = KnowledgeGraph(user_id=3, data_dir=kg_dir)
    try:
        assert kg_chk.get_node(nid)["library_id"] == mig_lib["id"]
    finally:
        kg_chk.close()
    assert q_store.get_question(qid)["library_id"] == mig_lib["id"]
    # 二次运行幂等
    ensure_user_libraries(3, store=store)
    assert len(store.list_libraries(3, scope="owned")["items"]) == 1


def test_fork_validation_does_not_burn_rate_limit_and_internal_value_error_stays_500(
    msub_env, monkeypatch
):
    from app.api.v1 import libraries as lib_api

    c = msub_env["client"]
    store = msub_env["store"]
    bob = _hdr(2)

    src = store.create_library(1, name="限流测试源库", subjects=["高等数学"])
    store.publish_library(src["id"], 1)

    # 1) 设严格限流 max_requests=1：非法 subjects 应提前返回 400 且不消耗限流配额
    monkeypatch.setattr(
        lib_api,
        "fork_rate_limiter",
        rl_mod.RateLimiter(max_requests=1, window_seconds=60),
    )
    r_invalid = c.post(
        f"/api/v1/libraries/{src['id']}/fork",
        json={"subjects": ["A1", "A2", "A3", "A4", "A5", "A6"]},
        headers=bob,
    )
    assert r_invalid.status_code == 400

    r_ok = c.post(f"/api/v1/libraries/{src['id']}/fork", headers=bob)
    assert r_ok.status_code == 201, r_ok.text

    # 2) fork_library 内部抛出的 ValueError 必须走 500 LIB_FORK_FAILED，不能被吞成 400
    monkeypatch.setattr(
        lib_api,
        "fork_rate_limiter",
        rl_mod.RateLimiter(max_requests=10, window_seconds=60),
    )

    def _boom(**kwargs):
        raise ValueError("internal storage invariant broken")

    monkeypatch.setattr(lib_api, "fork_library", _boom)
    r_err = c.post(f"/api/v1/libraries/{src['id']}/fork", headers=bob)
    assert r_err.status_code == 500


# ══════════════════════════════════════════════════════════════════
#  7. IM library_card Payload Carries subjects
# ══════════════════════════════════════════════════════════════════

def test_im_library_card_payload_includes_subjects_and_keeps_subject(msub_env):
    c = msub_env["client"]
    store = msub_env["store"]
    alice = _hdr(1)

    pub_multi = store.create_library(
        1, name="高数线代合集", subjects=["高等数学", "线性代数"], description="分享测试"
    )
    store.publish_library(pub_multi["id"], 1)

    pub_empty = store.create_library(1, name="无标签公开库", subjects=[])
    store.publish_library(pub_empty["id"], 1)

    r_dm = c.post(
        "/api/v1/im/conversations/dm",
        headers=alice,
        json={"target_user_id": 2},
    )
    assert r_dm.status_code in (200, 201), r_dm.text
    conv_id = r_dm.json()["conversation"]["id"]

    r_msg1 = c.post(
        f"/api/v1/im/conversations/{conv_id}/messages",
        headers=alice,
        json={"msg_type": "library_card", "library_id": pub_multi["id"]},
    )
    assert r_msg1.status_code == 201, r_msg1.text
    payload1 = r_msg1.json()["message"]["payload"]
    assert payload1["subject"] == "高等数学"
    assert payload1["subjects"] == ["高等数学", "线性代数"]

    r_msg2 = c.post(
        f"/api/v1/im/conversations/{conv_id}/messages",
        headers=alice,
        json={"msg_type": "library_card", "library_id": pub_empty["id"]},
    )
    assert r_msg2.status_code == 201, r_msg2.text
    payload2 = r_msg2.json()["message"]["payload"]
    assert payload2["subject"] == ""
    assert payload2["subjects"] == []
