"""
存量用户数据自动归库迁移（幂等、单用户粒度、零数据丢失）。

规则（见 spec/SPEC-library-core.md §Data Model #3）：
1. 快路径跳过：若用户已有库且三处存储均无 `library_id == ''` 的老行，立即返回默认库 ID。
2. 按图谱 `nodes.subject` 为老学科各建一个私密库，回填 `nodes.library_id` 与 `node_aliases.library_id`。
3. 若存在空学科节点、无关联游离 KB 资料、无关联题目或用户尚无任何库，创建/复用
   「默认知识库」（`is_default=1`）；确保每个已迁移用户有且仅有 1 个默认库。
4. 归库 `kb.db`：读取 `doc_node_marks` 账本，将资料按覆盖节点最多的目标库归属；
   保持目录树不变量（子节点的 `library_id` 必等于父文件夹 `library_id`）：
   纯同库文件夹整体迁移，混合文件夹内已命中文件提升至各自目标库根，文件夹与游离文件留默认库；
   同步更新 `documents.library_id`。
5. 归库 `quiz.db`：优先按 `knowledge_point -> nodes.library_id`，其次按 `subject`，最后兜底默认库。
"""
from collections import Counter, defaultdict
from contextlib import closing
from typing import Optional

from app.core.library_store import (
    MAX_SUBJECT_LEN,
    LibraryStore,
    library_store as default_library_store,
    user_library_lock,
)

DEFAULT_LIBRARY_NAME = "默认知识库"


def _has_unmigrated_kb(store: LibraryStore, user_id: int) -> bool:
    kb_db = store.kb_mgr.data_dir / str(user_id) / "kb.db"
    if user_id not in store.kb_mgr._stores and not kb_db.exists():
        return False
    kb_store = store.kb_mgr._get_store(user_id)
    row = kb_store._conn.execute(
        "SELECT 1 FROM nodes WHERE user_id = ? AND (library_id IS NULL OR library_id = '') LIMIT 1",
        (user_id,),
    ).fetchone()
    if row is not None:
        return True
    doc_row = kb_store._conn.execute(
        "SELECT 1 FROM documents WHERE library_id IS NULL OR library_id = '' LIMIT 1"
    ).fetchone()
    if doc_row is not None:
        return True
    task_row = kb_store._conn.execute(
        "SELECT 1 FROM import_tasks WHERE user_id = ? AND (library_id IS NULL OR library_id = '') LIMIT 1",
        (user_id,),
    ).fetchone()
    return task_row is not None


def _has_unmigrated_quiz(store: LibraryStore, user_id: int) -> bool:
    quiz_db = store.quiz_mgr.data_dir / str(user_id) / "quiz.db"
    if user_id not in store.quiz_mgr._stores and not quiz_db.exists():
        return False
    q_store = store.quiz_mgr._get_store(user_id)
    row = q_store._conn.execute(
        "SELECT 1 FROM questions WHERE library_id IS NULL OR library_id = '' LIMIT 1"
    ).fetchone()
    return row is not None


def ensure_user_libraries(user_id: int, store: Optional[LibraryStore] = None) -> str:
    """幂等地将某用户存量图谱/资料/题库归入知识库，返回该用户的默认库 ID。"""
    active_store = store if store is not None else default_library_store
    with user_library_lock(active_store.db_path, user_id):
        return _ensure_user_libraries_locked(user_id, active_store)


def _ensure_user_libraries_locked(user_id: int, active_store: LibraryStore) -> str:

    with closing(active_store._connect()) as conn:
        existing_libs = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, subject, is_default FROM libraries WHERE user_id = ?"
                " ORDER BY is_default DESC, created_at ASC, rowid ASC",
                (user_id,),
            ).fetchall()
        ]
        unmigrated_nodes = conn.execute(
            "SELECT 1 FROM nodes WHERE user_id = ? AND (library_id IS NULL OR library_id = '')"
            " LIMIT 1",
            (user_id,),
        ).fetchone() is not None

    has_kb_todo = _has_unmigrated_kb(active_store, user_id)
    has_quiz_todo = _has_unmigrated_quiz(active_store, user_id)

    # 快路径：已有库且三处均无待归库行
    if existing_libs and not unmigrated_nodes and not has_kb_todo and not has_quiz_todo:
        return str(existing_libs[0]["id"])

    # 按 subject 映射已有库（同 subject 取最早建的那个）
    subject_to_lib: dict[str, str] = {}
    default_lib_id: Optional[str] = None
    for lib in existing_libs:
        if lib["is_default"] and default_lib_id is None:
            default_lib_id = str(lib["id"])
        subj = (lib.get("subject") or "").strip()
        if subj and subj not in subject_to_lib:
            subject_to_lib[subj] = str(lib["id"])

    # ── 1. 收集图谱未归库节点的学科列表并建学科库 ──
    with closing(active_store._connect()) as conn:
        node_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, subject, library_id FROM nodes WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        ]

    legacy_subjects: list[str] = []
    has_empty_subject_node = False
    for n in node_rows:
        if (n.get("library_id") or "").strip():
            continue
        subj = (n.get("subject") or "").strip()
        if subj:
            if subj not in legacy_subjects:
                legacy_subjects.append(subj)
        else:
            has_empty_subject_node = True

    for subj in legacy_subjects:
        if subj not in subject_to_lib:
            created = active_store.create_library(
                user_id=user_id,
                name=subj[:100].strip() or DEFAULT_LIBRARY_NAME,
                subject=subj[:MAX_SUBJECT_LEN].strip(),
                is_default=False,
            )
            subject_to_lib[subj] = created["id"]

    # 先判断 KB / Quiz 是否存在无主游离项，以决定是否需要独立「默认知识库」
    node_to_lib: dict[str, str] = {}
    for n in node_rows:
        lid = (n.get("library_id") or "").strip()
        if lid:
            node_to_lib[n["id"]] = lid
        else:
            subj = (n.get("subject") or "").strip()
            if subj and subj in subject_to_lib:
                node_to_lib[n["id"]] = subject_to_lib[subj]

    doc_to_lib = _resolve_doc_target_libraries(active_store, user_id, node_to_lib)
    has_unlinked_kb = _has_unlinked_kb_docs(active_store, user_id, doc_to_lib)
    has_unlinked_quiz = _has_unlinked_quiz_questions(
        active_store, user_id, node_to_lib, subject_to_lib
    )

    # ── 2. 确保有且仅有 1 个默认库 ──
    if default_lib_id is None:
        need_fallback_default = (
            (not existing_libs and not legacy_subjects)
            or has_empty_subject_node
            or has_unlinked_kb
            or has_unlinked_quiz
        )
        if need_fallback_default:
            created = active_store.create_library(
                user_id=user_id,
                name=DEFAULT_LIBRARY_NAME,
                subject="",
                is_default=True,
            )
            default_lib_id = created["id"]
        else:
            # 所有老数据都已归入明确学科库：首个学科库设为默认库
            first_id = (
                str(existing_libs[0]["id"])
                if existing_libs
                else subject_to_lib[legacy_subjects[0]]
            )
            with closing(active_store._connect()) as conn:
                with conn:
                    conn.execute(
                        "UPDATE libraries SET is_default = 1 WHERE id = ? AND user_id = ?",
                        (first_id, user_id),
                    )
            default_lib_id = first_id

    # ── 3. 回填图谱 nodes.library_id 与 node_aliases.library_id ──
    with closing(active_store._connect()) as conn:
        with conn:
            for n in node_rows:
                if (n.get("library_id") or "").strip():
                    continue
                subj = (n.get("subject") or "").strip()
                target = subject_to_lib.get(subj, default_lib_id)
                node_to_lib[n["id"]] = target
                conn.execute(
                    "UPDATE nodes SET library_id = ? WHERE id = ? AND user_id = ?",
                    (target, n["id"], user_id),
                )
            # 同步别名表 library_id（用先读后写避免同键碰撞）
            alias_rows = conn.execute(
                """
                SELECT a.alias_key, a.node_id, a.library_id AS old_lib,
                       COALESCE(n.library_id, ?) AS new_lib, a.source, a.created_at
                FROM node_aliases a
                JOIN nodes n ON n.id = a.node_id
                WHERE a.user_id = ? AND a.library_id != COALESCE(n.library_id, ?)
                """,
                (default_lib_id, user_id, default_lib_id),
            ).fetchall()
            for a in alias_rows:
                conn.execute(
                    "DELETE FROM node_aliases"
                    " WHERE alias_key = ? AND user_id = ? AND library_id = ?",
                    (a["alias_key"], user_id, a["old_lib"]),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO node_aliases"
                    " (alias_key, node_id, user_id, library_id, source, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        a["alias_key"],
                        a["node_id"],
                        user_id,
                        a["new_lib"],
                        a["source"],
                        a["created_at"],
                    ),
                )

    # ── 4. 归库 kb.db（保持父子同库不变量 + documents.library_id 同步）──
    if has_kb_todo:
        _migrate_kb_nodes(active_store, user_id, doc_to_lib, default_lib_id)

    # ── 5. 归库 quiz.db ──
    if has_quiz_todo:
        _migrate_quiz_questions(
            active_store, user_id, node_to_lib, subject_to_lib, default_lib_id
        )

    return default_lib_id


def _resolve_doc_target_libraries(
    store: LibraryStore, user_id: int, node_to_lib: dict[str, str]
) -> dict[int, str]:
    """依据 doc_node_marks 账本为每份老资料计算主归属库（多数票，平票取字典序最小）。"""
    votes: dict[int, Counter[str]] = defaultdict(Counter)
    with closing(store._connect()) as conn:
        rows = conn.execute(
            "SELECT doc_id, node_id FROM doc_node_marks WHERE user_id = ?",
            (user_id,),
        ).fetchall()
    for r in rows:
        lib_id = node_to_lib.get(r["node_id"])
        if lib_id:
            votes[int(r["doc_id"])][lib_id] += 1

    out: dict[int, str] = {}
    for doc_id, counter in votes.items():
        best = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        out[doc_id] = best
    return out


def _has_unlinked_kb_docs(
    store: LibraryStore, user_id: int, doc_to_lib: dict[int, str]
) -> bool:
    kb_db = store.kb_mgr.data_dir / str(user_id) / "kb.db"
    if user_id not in store.kb_mgr._stores and not kb_db.exists():
        return False
    kb_store = store.kb_mgr._get_store(user_id)
    rows = kb_store._conn.execute(
        "SELECT id, type FROM nodes WHERE user_id = ? AND (library_id IS NULL OR library_id = '')",
        (user_id,),
    ).fetchall()
    if not rows:
        return False
    for r in rows:
        if r["type"] == "file" and int(r["id"]) not in doc_to_lib:
            return True
    # 若只有空文件夹且没有映射文件，也落默认库
    has_files = any(r["type"] == "file" for r in rows)
    return not has_files


def _has_unlinked_quiz_questions(
    store: LibraryStore,
    user_id: int,
    node_to_lib: dict[str, str],
    subject_to_lib: dict[str, str],
) -> bool:
    quiz_db = store.quiz_mgr.data_dir / str(user_id) / "quiz.db"
    if user_id not in store.quiz_mgr._stores and not quiz_db.exists():
        return False
    q_store = store.quiz_mgr._get_store(user_id)
    rows = q_store._conn.execute(
        "SELECT knowledge_point, subject FROM questions"
        " WHERE library_id IS NULL OR library_id = ''"
    ).fetchall()
    for r in rows:
        kp = (r["knowledge_point"] or "").strip()
        subj = (r["subject"] or "").strip()
        if kp in node_to_lib or subj in subject_to_lib:
            continue
        return True
    return False


def _migrate_kb_nodes(
    store: LibraryStore,
    user_id: int,
    doc_to_lib: dict[int, str],
    default_lib_id: str,
) -> None:
    """将 kb.db 中未归库的节点归库，严格守住 `parent.library_id == child.library_id`。"""
    kb_store = store.kb_mgr._get_store(user_id)
    rows = [
        dict(r)
        for r in kb_store._conn.execute(
            "SELECT id, parent_id, type, library_id FROM nodes WHERE user_id = ?",
            (user_id,),
        ).fetchall()
    ]
    if not rows:
        return

    by_id = {int(r["id"]): r for r in rows}
    children_map: dict[Optional[int], list[int]] = defaultdict(list)
    for r in rows:
        children_map[r["parent_id"]].append(int(r["id"]))

    # 递归计算每个未归库节点的目标库集合（带 visiting 环路保护）
    assigned_lib: dict[int, str] = {}
    hoist_to_root: set[int] = set()

    def _collect_targets(nid: int, visiting: set[int]) -> set[str]:
        if nid in visiting:
            return {default_lib_id}
        visiting.add(nid)
        try:
            node = by_id[nid]
            existing = (node.get("library_id") or "").strip()
            if existing:
                return {existing}
            if node["type"] == "file":
                return {doc_to_lib.get(nid, default_lib_id)}
            targets: set[str] = set()
            for cid in children_map.get(nid, []):
                targets |= _collect_targets(cid, visiting)
            return targets or {default_lib_id}
        finally:
            visiting.discard(nid)

    def _assign_subtree(nid: int, parent_lib: Optional[str], visiting: set[int]) -> None:
        if nid in assigned_lib or nid in visiting:
            return
        visiting.add(nid)
        try:
            node = by_id[nid]
            existing = (node.get("library_id") or "").strip()
            if existing:
                assigned_lib[nid] = existing
                if parent_lib is not None and parent_lib != existing:
                    hoist_to_root.add(nid)
                for cid in children_map.get(nid, []):
                    _assign_subtree(cid, existing, visiting)
                return

            if node["type"] == "file":
                target = doc_to_lib.get(nid, default_lib_id)
                assigned_lib[nid] = target
                if parent_lib is not None and parent_lib != target:
                    hoist_to_root.add(nid)
                return

            # folder：所有后代目标唯一时，整棵子树归该库；混合时文件夹归默认库，异库子节点提升到其库根
            targets = _collect_targets(nid, set())
            folder_lib = next(iter(targets)) if len(targets) == 1 else default_lib_id
            assigned_lib[nid] = folder_lib
            if parent_lib is not None and parent_lib != folder_lib:
                hoist_to_root.add(nid)
            for cid in children_map.get(nid, []):
                _assign_subtree(cid, folder_lib, visiting)
        finally:
            visiting.discard(nid)

    for root_id in children_map.get(None, []):
        _assign_subtree(root_id, None, set())
    # 兜底悬空父节点（parent_id 指向不存在的行）与孤立环：断链提升至根，彻底消除库内环路
    for nid in by_id:
        if nid not in assigned_lib:
            hoist_to_root.add(nid)
            _assign_subtree(nid, None, set())

    with kb_store._conn:
        for nid, lib_id in assigned_lib.items():
            if nid in hoist_to_root:
                kb_store._conn.execute(
                    "UPDATE nodes SET library_id = ?, parent_id = NULL WHERE id = ? AND user_id = ?",
                    (lib_id, nid, user_id),
                )
            elif (by_id[nid].get("library_id") or "").strip() != lib_id:
                kb_store._conn.execute(
                    "UPDATE nodes SET library_id = ? WHERE id = ? AND user_id = ?",
                    (lib_id, nid, user_id),
                )
        # 逐文件同步 documents.library_id
        kb_store._conn.execute(
            """
            UPDATE documents
            SET library_id = COALESCE(
                (SELECT n.library_id FROM nodes n WHERE n.id = documents.node_id),
                ?
            )
            WHERE library_id IS NULL OR library_id = ''
               OR library_id != COALESCE(
                   (SELECT n.library_id FROM nodes n WHERE n.id = documents.node_id), ''
               )
            """,
            (default_lib_id,),
        )
        # 回填历史未归库的视频导入任务
        kb_store._conn.execute(
            "UPDATE import_tasks SET library_id = ?"
            " WHERE user_id = ? AND (library_id IS NULL OR library_id = '')",
            (default_lib_id, user_id),
        )


def _migrate_quiz_questions(
    store: LibraryStore,
    user_id: int,
    node_to_lib: dict[str, str],
    subject_to_lib: dict[str, str],
    default_lib_id: str,
) -> None:
    q_store = store.quiz_mgr._get_store(user_id)
    rows = q_store._conn.execute(
        "SELECT id, knowledge_point, subject FROM questions"
        " WHERE library_id IS NULL OR library_id = ''"
    ).fetchall()
    if not rows:
        return
    with q_store._conn:
        for r in rows:
            kp = (r["knowledge_point"] or "").strip()
            subj = (r["subject"] or "").strip()
            target = node_to_lib.get(kp) or subject_to_lib.get(subj) or default_lib_id
            q_store._conn.execute(
                "UPDATE questions SET library_id = ? WHERE id = ?",
                (target, int(r["id"])),
            )
