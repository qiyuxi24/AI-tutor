"""library-core Task 1–3 存储与 schema 回归测试（TDD）。"""
import sqlite3

from app.core.error_codes import ErrorCode
from app.core.kb.kb_manager import KbManager
from app.core.kb.kb_store import KbStore
from app.core.knowledge_graph import KnowledgeGraph
from app.core.quiz.quiz_store import QuizStore


def _seed_user(conn: sqlite3.Connection, user_id: int = 1, username: str = "alice") -> None:
    conn.execute(
        "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (?, ?, ?)",
        (user_id, username, "hash"),
    )


def test_library_error_codes_defined():
    expected = [
        ("LIB_NOT_FOUND", "E-LIB-001"),
        ("LIB_ACCESS_DENIED", "E-LIB-002"),
        ("LIB_WRITE_DENIED", "E-LIB-003"),
        ("LIB_STUDY_REQUIRES_FORK", "E-LIB-004"),
        ("LIB_DELETE_LAST_DENIED", "E-LIB-005"),
        ("LIB_INVALID_OPERATION", "E-LIB-006"),
    ]
    for attr, code in expected:
        pair = getattr(ErrorCode, attr)
        assert ErrorCode.code_only(pair) == code
        assert ErrorCode.user_message(pair).startswith(f"[{code}] ")


def test_fresh_knowledge_db_creates_library_tables_and_columns(tmp_path):
    kg = KnowledgeGraph(user_id=1, data_dir=tmp_path)
    try:
        tables = {
            r[0]
            for r in kg._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "libraries" in tables
        assert "library_members" in tables

        lib_cols = {r[1] for r in kg._conn.execute("PRAGMA table_info(libraries)")}
        assert {
            "id", "user_id", "name", "subject", "description", "visibility",
            "is_default", "forked_from", "forked_from_name", "forked_from_owner",
            "fork_count", "published_at", "created_at", "updated_at",
        }.issubset(lib_cols)

        member_cols = {r[1] for r in kg._conn.execute("PRAGMA table_info(library_members)")}
        assert {"library_id", "user_id", "role", "invited_by", "created_at"}.issubset(member_cols)

        node_cols = {r[1] for r in kg._conn.execute("PRAGMA table_info(nodes)")}
        assert "library_id" in node_cols

        alias_info = kg._conn.execute("PRAGMA table_info(node_aliases)").fetchall()
        alias_cols = {r[1] for r in alias_info}
        assert "library_id" in alias_cols
        pk_cols = [r[1] for r in sorted(alias_info, key=lambda r: r[5]) if r[5] > 0]
        assert pk_cols == ["alias_key", "user_id", "library_id"]

        indexes = {
            r[0]
            for r in kg._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert "idx_libraries_user" in indexes
        assert "idx_libraries_public" in indexes
        assert "idx_libraries_forked_from" in indexes
        assert "idx_library_members_user" in indexes
        assert "idx_nodes_user_library" in indexes
    finally:
        kg.close()


def test_legacy_knowledge_db_migrates_nodes_and_node_aliases_pk_idempotently(tmp_path):
    db_path = tmp_path / "knowledge.db"
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        _seed_user(conn, 1, "alice")
        conn.execute("""
            CREATE TABLE nodes (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                file_path TEXT NOT NULL,
                tags TEXT DEFAULT '[]',
                subject TEXT DEFAULT '',
                board TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                mastery INTEGER DEFAULT 0,
                added_by TEXT DEFAULT 'human',
                created_at TEXT,
                updated_at TEXT,
                confidence REAL,
                content_status TEXT DEFAULT 'filled',
                source_ref TEXT DEFAULT '',
                sources TEXT DEFAULT '[]',
                user_id INTEGER REFERENCES users(id)
            )
        """)
        conn.execute("""
            CREATE TABLE node_aliases (
                alias_key TEXT NOT NULL,
                node_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                source TEXT DEFAULT 'ai',
                created_at TEXT,
                PRIMARY KEY (alias_key, user_id),
                FOREIGN KEY (node_id) REFERENCES nodes(id) ON DELETE CASCADE
            )
        """)
        conn.execute(
            "INSERT INTO nodes (id, name, file_path, subject, user_id) VALUES (?, ?, ?, ?, ?)",
            ("n_deriv", "导数", "nodes/n_deriv.md", "高等数学", 1),
        )
        conn.execute(
            "INSERT INTO node_aliases (alias_key, node_id, user_id, source, created_at)"
            " VALUES (?, ?, ?, 'ai', '2026-10-01')",
            ("导数", "n_deriv", 1),
        )
    conn.close()

    # 首次打开：自动迁移
    kg1 = KnowledgeGraph(user_id=1, data_dir=tmp_path)
    try:
        alias_info = kg1._conn.execute("PRAGMA table_info(node_aliases)").fetchall()
        pk_cols = [r[1] for r in sorted(alias_info, key=lambda r: r[5]) if r[5] > 0]
        assert pk_cols == ["alias_key", "user_id", "library_id"]

        rows = kg1._conn.execute(
            "SELECT alias_key, node_id, user_id, library_id, source FROM node_aliases"
        ).fetchall()
        assert len(rows) == 1
        assert dict(rows[0]) == {
            "alias_key": "导数",
            "node_id": "n_deriv",
            "user_id": 1,
            "library_id": "",
            "source": "ai",
        }

        # 迁移后同一用户可在两个不同 library_id 下插入相同 alias_key 而不撞主键
        with kg1._conn:
            kg1._conn.execute(
                "INSERT INTO nodes (id, name, file_path, subject, user_id, library_id)"
                " VALUES ('n_deriv_b', '导数', 'nodes/n_deriv_b.md', '高等数学', 1, 'lib_b')"
            )
            kg1._conn.execute(
                "INSERT INTO node_aliases (alias_key, node_id, user_id, library_id, source)"
                " VALUES ('导数', 'n_deriv_b', 1, 'lib_b', 'ai')"
            )
    finally:
        kg1.close()

    # 二次打开：迁移幂等，不丢数据
    kg2 = KnowledgeGraph(user_id=1, data_dir=tmp_path)
    try:
        cnt = kg2._conn.execute("SELECT COUNT(*) FROM node_aliases").fetchone()[0]
        assert cnt == 2
    finally:
        kg2.close()


def test_knowledge_graph_library_isolation_and_alias_non_collision(tmp_path):
    kg_init = KnowledgeGraph(user_id=1, data_dir=tmp_path)
    with kg_init._conn:
        _seed_user(kg_init._conn, 1, "alice")
    kg_init.close()

    kg_a = KnowledgeGraph(user_id=1, data_dir=tmp_path, library_id="lib_a")
    kg_b = KnowledgeGraph(user_id=1, data_dir=tmp_path, library_id="lib_b")
    try:
        id_a1 = kg_a.create_node_with_content(
            {"id": "n_a1", "name": "导数", "subject": "高等数学"}, "库 A 导数正文"
        )
        id_a2 = kg_a.create_node_with_content(
            {"id": "n_a2", "name": "微分", "subject": "高等数学"}, "库 A 微分正文"
        )
        kg_a.add_edge({"from": id_a1, "to": id_a2, "relation": "prerequisite"})

        id_b1 = kg_b.create_node_with_content(
            {"id": "n_b1", "name": "导数", "subject": "高等数学"}, "库 B 导数正文"
        )
        assert id_a1 == "n_a1"
        assert id_b1 == "n_b1"  # 不触发跨库同名并轨

        assert kg_a.register_alias("微商", id_a1, source="human") is True
        assert kg_b.register_alias("微商", id_b1, source="human") is True

        assert kg_a.find_node_by_name("微商", "高等数学")["id"] == id_a1
        assert kg_b.find_node_by_name("微商", "高等数学")["id"] == id_b1
        assert kg_a.get_node(id_b1) is None
        assert kg_b.get_node(id_a1) is None

        assert {n["id"] for n in kg_a.nodes} == {"n_a1", "n_a2"}
        assert {n["id"] for n in kg_b.nodes} == {"n_b1"}
        assert len(kg_a.edges) == 1
        assert len(kg_b.edges) == 0

        # 跨库改/删边拦截：lib_b 实例不能删 lib_a 的边
        edge_a_id = kg_a.edges[0]["id"]
        try:
            kg_b.remove_edge_by_id(edge_a_id)
            raise AssertionError("应拒绝跨库删除边")
        except ValueError:
            pass

        # 不传 library_id 保持 100% 向后兼容，可看全用户节点和边
        kg_all = KnowledgeGraph(user_id=1, data_dir=tmp_path)
        try:
            assert {n["id"] for n in kg_all.nodes} == {"n_a1", "n_a2", "n_b1"}
            assert len(kg_all.edges) == 1
        finally:
            kg_all.close()
    finally:
        kg_a.close()
        kg_b.close()


def test_knowledge_graph_remove_library_nodes_cleans_only_target_library(tmp_path):
    kg_init = KnowledgeGraph(user_id=1, data_dir=tmp_path)
    with kg_init._conn:
        _seed_user(kg_init._conn, 1, "alice")
    kg_init.close()

    kg_a = KnowledgeGraph(user_id=1, data_dir=tmp_path, library_id="lib_a")
    kg_b = KnowledgeGraph(user_id=1, data_dir=tmp_path, library_id="lib_b")
    try:
        id_a1 = kg_a.create_node_with_content(
            {"id": "n_del1", "name": "极限", "subject": "高等数学"}, "极限正文"
        )
        id_a2 = kg_a.create_node_with_content(
            {"id": "n_del2", "name": "连续", "subject": "高等数学"}, "连续正文"
        )
        kg_a.add_edge({"from": id_a1, "to": id_a2, "relation": "prerequisite"})
        # 模拟小节文件夹
        sec_dir = kg_a.nodes_dir / id_a1
        sec_dir.mkdir(parents=True, exist_ok=True)
        (sec_dir / "manifest.json").write_text("{}", encoding="utf-8")

        id_b1 = kg_b.create_node_with_content(
            {"id": "n_keep1", "name": "极限", "subject": "高等数学"}, "保留正文"
        )

        res = kg_a.remove_library_nodes("lib_a")
        assert res["deleted_nodes"] == 2
        assert res["deleted_edges"] == 1
        assert not (kg_a.nodes_dir / f"{id_a1}.md").exists()
        assert not sec_dir.exists()
        assert kg_a.nodes == []

        # lib_b 完全不受影响
        kg_b._invalidate_cache()
        assert [n["id"] for n in kg_b.nodes] == [id_b1]
        assert (kg_b.nodes_dir / f"{id_b1}.md").exists()
    finally:
        kg_a.close()
        kg_b.close()


def test_kb_store_and_manager_library_scoping_move_and_delete(tmp_path):
    # 1. 老库（缺 library_id 列）自动补列
    user_dir = tmp_path / "kb" / "1"
    user_dir.mkdir(parents=True)
    legacy_conn = sqlite3.connect(str(user_dir / "kb.db"))
    with legacy_conn:
        legacy_conn.execute("""
            CREATE TABLE nodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                parent_id INTEGER,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        legacy_conn.execute("""
            CREATE TABLE documents (
                node_id INTEGER PRIMARY KEY,
                file_type TEXT NOT NULL,
                extract_text TEXT NOT NULL,
                file_size INTEGER DEFAULT 0,
                status TEXT DEFAULT 'parsed',
                asset_key TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        legacy_conn.execute(
            "INSERT INTO nodes (id, parent_id, name, type, user_id)"
            " VALUES (1, NULL, 'legacy.md', 'file', 1)"
        )
        legacy_conn.execute(
            "INSERT INTO documents (node_id, file_type, extract_text)"
            " VALUES (1, '.md', 'legacy text')"
        )
    legacy_conn.close()

    store = KbStore(user_dir)
    try:
        for table in ("nodes", "documents", "import_tasks"):
            cols = {r["name"] for r in store._conn.execute(f"PRAGMA table_info({table})")}
            assert "library_id" in cols

        # 2. 按 library_id 隔离建目录与文件
        f_a = store.create_folder(1, "第1章", None, library_id="lib_a")
        doc_a = store.add_file(
            1, "a.md", f_a, ".md", "a正文内容", file_size=12,
            asset_key="a" * 32, library_id="lib_a",
        )
        doc_b = store.add_file(
            1, "b.md", None, ".md", "b正文内容", file_size=12, library_id="lib_b",
        )

        # 父目录跨库拒绝
        try:
            store.add_file(1, "bad.md", f_a, ".md", "bad", library_id="lib_b")
            raise AssertionError("应拒绝跨库挂父目录")
        except ValueError:
            pass

        tree_a = store.build_tree(1, library_id="lib_a")
        tree_b = store.build_tree(1, library_id="lib_b")
        assert len(tree_a) == 1 and tree_a[0]["id"] == f_a
        assert [n["id"] for n in tree_b] == [doc_b]
        assert store.collect_descendant_files(1, doc_b, library_id="lib_a") == []
        assert store.collect_descendant_files(1, f_a, library_id="lib_a") == [doc_a]

        # 3. 子树移动到另一库
        moved = store.move_subtree_to_library(1, f_a, target_library_id="lib_b")
        assert set(moved) == {f_a, doc_a}
        assert store.get_node(f_a)["library_id"] == "lib_b"
        assert store.get_node(doc_a)["library_id"] == "lib_b"
        assert store.get_document(doc_a)["library_id"] == "lib_b"
        assert store.build_tree(1, library_id="lib_a") == []
    finally:
        store.close()

    # 4. KbManager.delete_library_docs 同步清原件、截图、索引，不碰其他库
    mgr = KbManager(data_dir=tmp_path / "kb")
    doc_del = mgr._get_store(1).add_file(
        1, "del.md", None, ".md", "待删文本", asset_key="b" * 32, library_id="lib_del"
    )
    mgr._save_raw(1, doc_del, ".md", b"raw-del")
    slide_dir = mgr.slides_dir(1, "b" * 32)
    slide_dir.mkdir(parents=True, exist_ok=True)
    (slide_dir / "0001.jpg").write_bytes(b"jpg")

    mgr._save_raw(1, doc_b, ".md", b"raw-keep")
    res = mgr.delete_library_docs(1, "lib_del")
    assert doc_del in res["deleted_nodes"]
    assert not mgr._raw_path(1, doc_del, ".md").exists()
    assert not slide_dir.exists()
    # lib_b 保留
    assert mgr.get_node(1, doc_b) is not None
    assert mgr._raw_path(1, doc_b, ".md").exists()


def test_quiz_store_library_scoping_and_delete(tmp_path):
    store = QuizStore(tmp_path / "quiz" / "1")
    try:
        cols = {r["name"] for r in store._conn.execute("PRAGMA table_info(questions)")}
        assert "library_id" in cols

        q_a = store.save_questions(
            [{"id": "qa1", "type": "single", "question": "A题?",
              "options": [{"label": "A", "value": "1"}],
              "answer": ["A"], "knowledge_point": "n_a"}],
            subject="高等数学",
            library_id="lib_a",
        )[0]
        q_b = store.save_questions(
            [{"id": "qb1", "type": "single", "question": "B题?",
              "options": [{"label": "A", "value": "2"}],
              "answer": ["A"], "knowledge_point": "n_b"}],
            subject="高等数学",
            library_id="lib_b",
        )[0]
        store.record_attempt(q_a, "A", 10, 10, True, "ok")
        store.record_attempt(q_b, "A", 10, 10, True, "ok")

        assert [q["id"] for q in store.list_questions(library_id="lib_a")] == [q_a]
        assert [q["id"] for q in store.list_questions(library_id="lib_b")] == [q_b]
        assert len(store.list_questions()) == 2  # 缺省向后兼容
        assert store.get_question(q_b, library_id="lib_a") is None
        assert store.get_question(q_a, library_id="lib_a")["library_id"] == "lib_a"
        assert store.stats(library_id="lib_a")["total_questions"] == 1
        assert store.count_batches(library_id="lib_a") == 1
        assert len(store.list_batches(library_id="lib_a")) == 1

        deleted = store.delete_library_questions("lib_a")
        assert deleted == 1
        assert store.list_questions(library_id="lib_a") == []
        assert store._conn.execute(
            "SELECT COUNT(*) FROM attempts WHERE question_id = ?", (q_a,)
        ).fetchone()[0] == 0
        # lib_b 与其作答均不受影响
        assert [q["id"] for q in store.list_questions(library_id="lib_b")] == [q_b]
        assert store._conn.execute(
            "SELECT COUNT(*) FROM attempts WHERE question_id = ?", (q_b,)
        ).fetchone()[0] == 1
    finally:
        store.close()
