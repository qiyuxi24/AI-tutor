"""library-core Task 4: 存量数据自动归库幂等迁移测试（TDD）。"""
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_migration import ensure_user_libraries
from app.core.library_store import LibraryStore
from app.core.quiz.quiz_store import QuizManager


def _init_env(tmp_path):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg._conn:
        kg._conn.execute(
            "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (1, 'alice', 'h')"
        )
    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=quiz_mgr)
    return store, kg, kb_mgr, quiz_mgr


def test_fresh_user_gets_single_default_library_idempotently(tmp_path):
    store, kg, kb_mgr, quiz_mgr = _init_env(tmp_path)
    kg.close()

    default_id = ensure_user_libraries(1, store=store)
    libs = store.list_libraries(1, scope="owned")["items"]
    assert len(libs) == 1
    assert libs[0]["id"] == default_id
    assert libs[0]["name"] == "默认知识库"
    assert libs[0]["is_default"] is True

    # 二次调用严格幂等
    default_id_2 = ensure_user_libraries(1, store=store)
    assert default_id_2 == default_id
    assert len(store.list_libraries(1, scope="owned")["items"]) == 1


def test_legacy_multi_subject_docs_marks_mixed_folder_and_quizzes_migrate_cleanly(tmp_path):
    store, kg, kb_mgr, quiz_mgr = _init_env(tmp_path)
    try:
        # 老图谱：两个学科（无 library_id）+ 别名
        n_math = kg.create_node_with_content(
            {"id": "n_deriv", "name": "导数", "subject": "高等数学"}, "导数正文"
        )
        n_ds = kg.create_node_with_content(
            {"id": "n_tree", "name": "二叉树", "subject": "数据结构"}, "树正文"
        )
        kg.register_alias("微商", n_math)

        # 老资料库：纯高数文件夹 + 混合文件夹 + 游离资料
        kb_store = kb_mgr._get_store(1)
        f_math = kb_store.create_folder(1, "高数教材", None)
        d_math_1 = kb_store.add_file(1, "ch1.md", f_math, ".md", "高数第一章")
        f_mix = kb_store.create_folder(1, "杂项", None)
        d_mix_math = kb_store.add_file(1, "高数习题.md", f_mix, ".md", "导数练习")
        d_mix_ds = kb_store.add_file(1, "树笔记.md", f_mix, ".md", "二叉树笔记")
        d_orphan = kb_store.add_file(1, "随笔.md", f_mix, ".md", "未建图笔记")

        # 用 doc_node_marks 建立资料 -> 节点账本
        kg.mark_doc_nodes(d_math_1, [n_math])
        kg.mark_doc_nodes(d_mix_math, [n_math])
        kg.mark_doc_nodes(d_mix_ds, [n_ds])

        # 老题库：按 node_id / 按 subject / 游离各一题
        q_store = quiz_mgr._get_store(1)
        q_by_node = q_store.save_questions(
            [{"id": "q1", "type": "single", "question": "导数定义?",
              "options": [{"label": "A", "value": "极限"}],
              "answer": ["A"], "knowledge_point": n_math}],
            subject="",
        )[0]
        q_by_subj = q_store.save_questions(
            [{"id": "q2", "type": "single", "question": "二叉树性质?",
              "options": [{"label": "A", "value": "2度"}],
              "answer": ["A"], "knowledge_point": "未知中文名"}],
            subject="数据结构",
        )[0]
        q_orphan = q_store.save_questions(
            [{"id": "q3", "type": "single", "question": "杂题?",
              "options": [{"label": "A", "value": "1"}],
              "answer": ["A"], "knowledge_point": ""}],
            subject="",
        )[0]
    finally:
        kg.close()

    default_id = ensure_user_libraries(1, store=store)
    libs = store.list_libraries(1, scope="owned")["items"]
    by_name = {item["name"]: item for item in libs}
    assert set(by_name.keys()) == {"高等数学", "数据结构", "默认知识库"}
    math_lib_id = by_name["高等数学"]["id"]
    ds_lib_id = by_name["数据结构"]["id"]
    assert by_name["默认知识库"]["id"] == default_id
    assert by_name["默认知识库"]["is_default"] is True

    # 1. 图谱节点与别名正确归库
    kg_check = KnowledgeGraph(user_id=1, data_dir=tmp_path / "knowledge")
    try:
        assert kg_check.get_node(n_math)["library_id"] == math_lib_id
        assert kg_check.get_node(n_ds)["library_id"] == ds_lib_id
        alias_lib = kg_check._conn.execute(
            "SELECT library_id FROM node_aliases WHERE alias_key = '微商' AND user_id = 1"
        ).fetchone()[0]
        assert alias_lib == math_lib_id
    finally:
        kg_check.close()

    # 2. KB 目录归库 + 严格父子同库不变量 + documents.library_id 同步
    kb_store = kb_mgr._get_store(1)
    assert kb_store.get_node(f_math)["library_id"] == math_lib_id
    assert kb_store.get_node(d_math_1)["library_id"] == math_lib_id
    assert kb_store.get_node(d_math_1)["parent_id"] == f_math

    # 混合文件夹拆解：已命中文件提升至目标库根，文件夹与游离文件留默认库
    assert kb_store.get_node(d_mix_math)["library_id"] == math_lib_id
    assert kb_store.get_node(d_mix_math)["parent_id"] is None
    assert kb_store.get_node(d_mix_ds)["library_id"] == ds_lib_id
    assert kb_store.get_node(d_mix_ds)["parent_id"] is None
    assert kb_store.get_node(f_mix)["library_id"] == default_id
    assert kb_store.get_node(d_orphan)["library_id"] == default_id
    assert kb_store.get_node(d_orphan)["parent_id"] == f_mix

    # 检验全树父子同库不变量 & documents 同步
    all_nodes = {
        r["id"]: dict(r)
        for r in kb_store._conn.execute("SELECT * FROM nodes WHERE user_id = 1").fetchall()
    }
    for n in all_nodes.values():
        assert n["library_id"] != ""
        if n["parent_id"] is not None:
            assert all_nodes[n["parent_id"]]["library_id"] == n["library_id"]
    for doc in kb_store._conn.execute("SELECT node_id, library_id FROM documents").fetchall():
        assert doc["library_id"] == all_nodes[doc["node_id"]]["library_id"]

    # 3. 题目归库准确
    q_store = quiz_mgr._get_store(1)
    assert q_store.get_question(q_by_node)["library_id"] == math_lib_id
    assert q_store.get_question(q_by_subj)["library_id"] == ds_lib_id
    assert q_store.get_question(q_orphan)["library_id"] == default_id

    # 4. 二次运行严格幂等
    assert ensure_user_libraries(1, store=store) == default_id
    assert len(store.list_libraries(1, scope="owned")["items"]) == 3
