"""library-core Task 4: 统一权限判定与 LibraryStore CRUD/级联删库测试（TDD）。"""
import sqlite3

import pytest
from fastapi import HTTPException

from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_access import LibraryContext, resolve_library_access
from app.core.library_store import (
    DeleteLastLibraryError,
    LibraryStore,
)
from app.core.quiz.quiz_store import QuizManager


def _setup_users_and_store(tmp_path):
    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg._conn:
        for uid, uname in ((1, "alice"), (2, "bob"), (3, "carol"), (4, "dave")):
            kg._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash) VALUES (?, ?, 'h')",
                (uid, uname),
            )
    kg.close()
    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    store = LibraryStore(
        knowledge_dir=kg_dir,
        kb_manager=kb_mgr,
        quiz_manager=quiz_mgr,
    )
    return store, kg_dir, kb_mgr, quiz_mgr


@pytest.mark.parametrize(
    "actor_id,action,expected_ok,expected_status,expected_code",
    [
        # owner (uid=1) -> all 4 allowed
        (1, "read", True, 200, ""),
        (1, "write", True, 200, ""),
        (1, "study", True, 200, ""),
        (1, "admin", True, 200, ""),
        # editor (uid=2) -> read/write allowed; study -> 403 E-LIB-004; admin -> 403 E-LIB-003
        (2, "read", True, 200, ""),
        (2, "write", True, 200, ""),
        (2, "study", False, 403, "E-LIB-004"),
        (2, "admin", False, 403, "E-LIB-003"),
        # viewer (uid=3) -> read allowed; write/admin -> E-LIB-003; study -> E-LIB-004
        (3, "read", True, 200, ""),
        (3, "write", False, 403, "E-LIB-003"),
        (3, "study", False, 403, "E-LIB-004"),
        (3, "admin", False, 403, "E-LIB-003"),
        # public_viewer (uid=4 on public lib) -> read allowed; write/admin -> E-LIB-003; study -> E-LIB-004
        (4, "read", True, 200, ""),
        (4, "write", False, 403, "E-LIB-003"),
        (4, "study", False, 403, "E-LIB-004"),
        (4, "admin", False, 403, "E-LIB-003"),
    ],
)
def test_permission_matrix_4_roles_by_4_actions(
    tmp_path, actor_id, action, expected_ok, expected_status, expected_code
):
    store, kg_dir, _, _ = _setup_users_and_store(tmp_path)
    lib = store.create_library(user_id=1, name="高数上", subject="高等数学")
    with store._connect() as conn:
        conn.execute("UPDATE libraries SET visibility = 'public' WHERE id = ?", (lib["id"],))
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1)",
            (lib["id"],),
        )
        conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 3, 'viewer', 1)",
            (lib["id"],),
        )

    role_by_uid = {1: "owner", 2: "editor", 3: "viewer", 4: "public_viewer"}
    if expected_ok:
        ctx = resolve_library_access(
            actor_id=actor_id, library_id=lib["id"], action=action, store=store
        )
        assert isinstance(ctx, LibraryContext)
        assert ctx.owner_id == 1
        assert ctx.actor_id == actor_id
        assert ctx.library_id == lib["id"]
        assert ctx.role == role_by_uid[actor_id]
    else:
        with pytest.raises(HTTPException) as exc:
            resolve_library_access(
                actor_id=actor_id, library_id=lib["id"], action=action, store=store
            )
        assert exc.value.status_code == expected_status
        assert expected_code in str(exc.value.detail)


def test_private_library_denies_stranger_and_orphan_member_returns_404(tmp_path):
    store, kg_dir, _, _ = _setup_users_and_store(tmp_path)
    lib = store.create_library(user_id=1, name="私密库", subject="线代")

    for action in ("read", "write", "study", "admin"):
        with pytest.raises(HTTPException) as exc:
            resolve_library_access(
                actor_id=4, library_id=lib["id"], action=action, store=store
            )
        assert exc.value.status_code == 403
        assert "E-LIB-002" in str(exc.value.detail)

    # 模拟运维后台未开 FK 直接删 libraries 后残留的孤儿 library_members 行
    raw_conn = sqlite3.connect(str(kg_dir / "knowledge.db"))
    with raw_conn:
        raw_conn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1)",
            (lib["id"],),
        )
        raw_conn.execute("DELETE FROM libraries WHERE id = ?", (lib["id"],))
    raw_conn.close()

    with pytest.raises(HTTPException) as exc:
        resolve_library_access(actor_id=2, library_id=lib["id"], action="read", store=store)
    assert exc.value.status_code == 404
    assert "E-LIB-001" in str(exc.value.detail)


def test_omitted_library_id_is_backward_compatible_passthrough(tmp_path):
    store, _, _, _ = _setup_users_and_store(tmp_path)
    for action in ("read", "write", "study", "admin"):
        ctx = resolve_library_access(
            actor_id=1, library_id=None, action=action, store=store
        )
        assert ctx == LibraryContext(
            library_id=None, owner_id=1, actor_id=1, role="owner", library=None
        )


def test_library_store_crud_and_safe_cascade_delete(tmp_path):
    store, kg_dir, kb_mgr, quiz_mgr = _setup_users_and_store(tmp_path)
    lib1 = store.create_library(user_id=1, name="默认知识库", is_default=True)
    lib2 = store.create_library(user_id=1, name="数据结构", subject="数据结构")

    # 拒绝删最后一个库（先把 lib2 删了再试删 lib1）
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=lib2["id"])
    try:
        nid = kg.create_node_with_content(
            {"id": "n_stack", "name": "栈", "subject": "数据结构"}, "栈正文"
        )
    finally:
        kg.close()
    doc_id = kb_mgr._get_store(1).add_file(
        1, "stack.md", None, ".md", "栈讲义", library_id=lib2["id"]
    )
    kb_mgr._save_raw(1, doc_id, ".md", b"raw-stack")
    quiz_mgr._get_store(1).save_questions(
        [{"id": "qs1", "type": "single", "question": "栈是?",
          "options": [{"label": "A", "value": "LIFO"}],
          "answer": ["A"], "knowledge_point": nid}],
        subject="数据结构",
        library_id=lib2["id"],
    )

    detail = store.get_library(lib2["id"], actor_id=1)
    assert detail["node_count"] == 1
    assert detail["doc_count"] == 1
    assert detail["question_count"] == 1
    assert detail["owner_id"] == 1
    assert detail["owner_username"] == "alice"
    assert detail["my_role"] == "owner"

    # 删默认库 lib1 → lib2 自动递补为默认库
    res1 = store.delete_library(lib1["id"], owner_id=1)
    assert res1["deleted"] is True
    assert res1["new_default_library_id"] == lib2["id"]
    assert store.get_library(lib2["id"], actor_id=1)["is_default"] is True

    # 只剩 lib2：拒绝删除最后一个库
    with pytest.raises(DeleteLastLibraryError):
        store.delete_library(lib2["id"], owner_id=1)

    # 再建一个库后删 lib2 → 全介质清零
    lib3 = store.create_library(user_id=1, name="新库")
    res2 = store.delete_library(lib2["id"], owner_id=1)
    assert res2["deleted"] is True
    assert res2["new_default_library_id"] == lib3["id"]
    assert not (kg_dir / "nodes" / "1" / f"{nid}.md").exists()
    assert not kb_mgr._raw_path(1, doc_id, ".md").exists()
    assert quiz_mgr._get_store(1).list_questions(library_id=lib2["id"]) == []
