"""
知识库一键 Fork 深拷贝编排器（plaza-fork）。

核心不变量（「共享的是知识，不是你的理解」）：
- 11 处全量引用重映射：KB 目录树/文档/原件/截图 URL、图谱节点/sources/source_ref/边/别名/账本、
  视频讲义 lectures & lecture_segments、题库 questions（含 / cover_key、plan_json、node_id、batch_id）、
  节点磁盘 MD 与小节 manifest.json（经 core/kg/sections.clone_node_storage 统一收口）、
  图谱与文档 RAG 向量 & BM25。
- 零 LLM / 零 Embedding API 成本：向量与 BM25 分块直接从源存储克隆（含 BM25-only 节点零成本分块），
  绝不调用 `embed_texts`。
- 学习态彻底隔离：`mastery=0`、小节 `learn=new_learn_state()`，绝不拷贝 `mastery_events` /
  `learning_sessions` / `quiz.db::attempts` / `import_tasks`。
- 并发与失败安全：按 `sorted({src_uid, dst_uid})` 顺序获取 `user_library_lock` 防死锁；
  源库记录先全量快照到内存（保障自 Fork 安全）；任何步骤异常在 `except BaseException:` 中复用
  `LibraryStore._purge_library_media` 全量回滚，绝不留残库、绝不递增 `fork_count`。
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Callable, Optional

from app.core.kb.kb_manager import KbManager, kb_manager
from app.core.kg.sections import clone_node_storage
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_migration import ensure_user_libraries
from app.core.library_store import (
    MAX_LIBRARY_SUBJECTS,
    MAX_SUBJECT_LEN,
    LibraryStore,
    library_store,
    normalize_library_subjects,
    parse_library_subjects,
    user_library_lock,
)
from app.core.quiz.quiz_store import QuizManager, quiz_manager
from app.core.rag.chunker import chunk_markdown
from app.core.rag.manager import RagManager, rag_manager

logger = logging.getLogger("ai-tutor")

# ── Idempotency-Key 5 分钟去重缓存 ──
_IDEMPOTENCY_TTL_SEC = 300.0
_IDEMPOTENCY_LOCK = threading.Lock()
_IDEMPOTENCY_CACHE: dict[tuple[int, str, str], tuple[float, str, dict]] = {}

# Windows 保留文件名（大小写无关）
_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
_SOURCE_REF_RE = re.compile(r"^(\d+)\|(.*)$", re.DOTALL)
_ASSET_KEY_RE = re.compile(r"[0-9a-f]{32}")
_TEXT_RAW_EXTS = frozenset({".md", ".txt"})


def _sweep_idempotency_cache(now: float) -> None:
    expired = [k for k, (ts, _, _) in _IDEMPOTENCY_CACHE.items() if now - ts >= _IDEMPOTENCY_TTL_SEC]
    for k in expired:
        _IDEMPOTENCY_CACHE.pop(k, None)


def _make_slide_rewriter(asset_key_map: dict[str, str]) -> Callable[[str], str]:
    """预编译截图 URL 重写函数（单次 Fork 只编译一次正则，避免对每段正文重复编译）。"""
    valid_keys = [k for k in asset_key_map if k]
    if not valid_keys:
        return lambda text: text
    pattern = re.compile(
        r"/api/v1/kb/slides/(" + "|".join(re.escape(k) for k in valid_keys) + r")/"
    )

    def _rewrite(text: str) -> str:
        if not text:
            return text
        return pattern.sub(lambda m: f"/api/v1/kb/slides/{asset_key_map[m.group(1)]}/", text)

    return _rewrite


def _mint_forked_node_id(old_nid: str, new_lib_id: str, existing_ids: set[str]) -> str:
    """按规范生成全局唯一、跨平台安全、长度 ≤ 64 的新节点 ID。"""
    short_lib = new_lib_id.removeprefix("lib_")[:8] or secrets.token_hex(4)
    slug = _SAFE_SLUG_RE.sub("_", str(old_nid or "")).strip("._-")[:36]
    if slug.upper() in _WIN_RESERVED_NAMES:
        slug = f"n_{slug}"[:36]
    base = f"{slug}_{short_lib}" if slug else f"n_{short_lib}"
    cand = base[:64]
    while cand in existing_ids:
        suffix = secrets.token_hex(2)
        prefix = base[: 64 - 1 - len(suffix)]
        cand = f"{prefix}_{suffix}"
    existing_ids.add(cand)
    return cand


def _remap_sources_list(raw_sources, doc_id_map: dict[int, int]) -> list[dict]:
    """重映射 L0 sources 列表：按 doc_id_map 映射，缺失则丢弃，chunk_id 置 None。"""
    if isinstance(raw_sources, str):
        try:
            items = json.loads(raw_sources) if raw_sources else []
        except (json.JSONDecodeError, TypeError):
            items = []
    elif isinstance(raw_sources, list):
        items = raw_sources
    else:
        items = []

    out: list[dict] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        try:
            old_doc_id = int(entry["doc_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if old_doc_id not in doc_id_map:
            continue
        copied = dict(entry)
        copied["doc_id"] = doc_id_map[old_doc_id]
        copied["chunk_id"] = None
        out.append(copied)
    return out


def _remap_source_ref(raw_ref: str, doc_id_map: dict[int, int]) -> str:
    """重映射 `{digits}|{rest}` 形式的 source_ref；未命中清空，非数字前缀原样保留。"""
    ref = str(raw_ref or "")
    if not ref:
        return ""
    m = _SOURCE_REF_RE.match(ref)
    if not m:
        return ref
    old_doc_id = int(m.group(1))
    if old_doc_id in doc_id_map:
        return f"{doc_id_map[old_doc_id]}|{m.group(2)}"
    return ""


def _remap_cover_key(cover_key: str, node_id_map: dict[str, str]) -> str:
    """按 `/` 分割重映射考点键 `{old_nid}/{section_id}`。"""
    ck = str(cover_key or "")
    if not ck:
        return ""
    if "/" in ck:
        head, rest = ck.split("/", 1)
        if head in node_id_map:
            return f"{node_id_map[head]}/{rest}"
        return ck
    return node_id_map.get(ck, ck)


def _remap_plan_json(raw_plan: str, node_id_map: dict[str, str]) -> str:
    """重映射题目蓝图槽位 JSON 中的 cover_key（与可选 node_id）。"""
    text = str(raw_plan or "")
    if not text:
        return ""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text
    if not isinstance(data, dict):
        return text
    changed = False
    if "cover_key" in data and isinstance(data["cover_key"], str):
        new_ck = _remap_cover_key(data["cover_key"], node_id_map)
        if new_ck != data["cover_key"]:
            data["cover_key"] = new_ck
            changed = True
    if "node_id" in data and isinstance(data["node_id"], str) and data["node_id"] in node_id_map:
        data["node_id"] = node_id_map[data["node_id"]]
        changed = True
    return json.dumps(data, ensure_ascii=False) if changed else text


def _topo_sort_kb_nodes(kb_nodes: list[dict]) -> list[dict]:
    """按父先子后拓扑排序 KB 目录树节点；库外/环父节点归为根（parent_id=None）。"""
    by_id = {int(n["id"]): n for n in kb_nodes}
    children: dict[Optional[int], list[dict]] = {}
    for n in kb_nodes:
        pid = n.get("parent_id")
        pid_int = int(pid) if pid is not None and int(pid) in by_id else None
        children.setdefault(pid_int, []).append(n)

    ordered: list[dict] = []
    visited: set[int] = set()

    def _visit(parent_id: Optional[int]) -> None:
        for node in children.get(parent_id, []):
            nid = int(node["id"])
            if nid in visited:
                continue
            visited.add(nid)
            ordered.append(node)
            _visit(nid)

    _visit(None)
    for n in kb_nodes:
        nid = int(n["id"])
        if nid not in visited:
            visited.add(nid)
            ordered.append(n)
    return ordered


def _snapshot_source_library(
    *,
    src_uid: int,
    source_library_id: str,
    lib_store: LibraryStore,
    kbm: KbManager,
    qm: QuizManager,
    rm: RagManager,
) -> dict:
    """一次性将源库全部待拷贝记录快照到内存（保障自 Fork 安全且绝不凭空建缺失 DB）。"""
    kb_nodes: list[dict] = []
    kb_docs: dict[int, dict] = {}
    kb_lectures: dict[int, dict] = {}
    kb_segments: dict[int, list[dict]] = {}
    src_file_ids: list[int] = []

    src_kb_db = kbm.data_dir / str(src_uid) / "kb.db"
    if src_uid in kbm._stores or src_kb_db.exists():
        src_kb = kbm._get_store(src_uid)
        kb_nodes = [
            dict(r)
            for r in src_kb._conn.execute(
                "SELECT * FROM nodes WHERE user_id = ? AND library_id = ? ORDER BY id ASC",
                (src_uid, source_library_id),
            ).fetchall()
        ]
        src_file_ids = [int(r["id"]) for r in kb_nodes if r["type"] == "file"]
        for i in range(0, len(src_file_ids), 500):
            batch = src_file_ids[i:i + 500]
            marks = ",".join("?" * len(batch))
            for d in src_kb._conn.execute(
                f"SELECT * FROM documents WHERE node_id IN ({marks})", batch
            ).fetchall():
                kb_docs[int(d["node_id"])] = dict(d)
            for lec in src_kb._conn.execute(
                f"SELECT * FROM lectures WHERE doc_id IN ({marks})", batch
            ).fetchall():
                kb_lectures[int(lec["doc_id"])] = dict(lec)
            for seg in src_kb._conn.execute(
                f"SELECT * FROM lecture_segments WHERE doc_id IN ({marks})"
                f" ORDER BY doc_id ASC, seq ASC",
                batch,
            ).fetchall():
                kb_segments.setdefault(int(seg["doc_id"]), []).append(dict(seg))

    kg_nodes: list[dict] = []
    kg_edges: list[dict] = []
    kg_aliases: list[dict] = []
    kg_marks: list[dict] = []
    with closing(lib_store._connect()) as conn:
        kg_nodes = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM nodes WHERE user_id = ? AND library_id = ? ORDER BY rowid ASC",
                (src_uid, source_library_id),
            ).fetchall()
        ]
        src_kg_nids = [str(r["id"]) for r in kg_nodes]
        src_kg_nid_set = set(src_kg_nids)
        for i in range(0, len(src_kg_nids), 500):
            batch = src_kg_nids[i:i + 500]
            marks = ",".join("?" * len(batch))
            for e in conn.execute(
                f"SELECT * FROM edges WHERE user_id = ? AND from_node IN ({marks})"
                f" ORDER BY id ASC",
                (src_uid, *batch),
            ).fetchall():
                if str(e["to_node"]) in src_kg_nid_set:
                    kg_edges.append(dict(e))
            for m in conn.execute(
                f"SELECT * FROM doc_node_marks WHERE user_id = ? AND node_id IN ({marks})",
                (src_uid, *batch),
            ).fetchall():
                kg_marks.append(dict(m))
        kg_aliases = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM node_aliases WHERE user_id = ? AND library_id = ?"
                " ORDER BY alias_key ASC",
                (src_uid, source_library_id),
            ).fetchall()
        ]

    quiz_questions: list[dict] = []
    src_quiz_db = qm.data_dir / str(src_uid) / "quiz.db"
    if src_uid in qm._stores or src_quiz_db.exists():
        src_quiz = qm._get_store(src_uid)
        quiz_questions = [
            dict(r)
            for r in src_quiz._conn.execute(
                "SELECT * FROM questions WHERE library_id = ? ORDER BY id ASC",
                (source_library_id,),
            ).fetchall()
        ]

    src_graph_chunks: list[dict] = []
    src_rag_db = rm.data_dir / str(src_uid) / "rag.db"
    if src_kg_nids and (src_uid in rm._stores or src_rag_db.exists()):
        src_graph_chunks = rm._get_store(src_uid).export_nodes_chunks(src_uid, src_kg_nids)

    src_doc_chunks: list[dict] = []
    src_kb_rag_db = kbm.data_dir / str(src_uid) / "rag.db"
    if src_file_ids and (src_uid in kbm._vec_stores or src_kb_rag_db.exists()):
        src_doc_chunks = kbm._get_vec_store(src_uid).export_docs_chunks(src_uid, src_file_ids)

    return {
        "kb_nodes": kb_nodes,
        "kb_docs": kb_docs,
        "kb_lectures": kb_lectures,
        "kb_segments": kb_segments,
        "kg_nodes": kg_nodes,
        "kg_edges": kg_edges,
        "kg_aliases": kg_aliases,
        "kg_marks": kg_marks,
        "quiz_questions": quiz_questions,
        "graph_chunks": src_graph_chunks,
        "doc_chunks": src_doc_chunks,
    }


def _copy_kb_domain(
    *,
    src_uid: int,
    dst_uid: int,
    new_lib_id: str,
    snap: dict,
    asset_key_map: dict[str, str],
    rewrite_urls: Callable[[str], str],
    kbm: KbManager,
) -> tuple[dict[int, int], int]:
    """步骤 #1：按拓扑序深拷 KB 目录树、documents、原件与截图目录。"""
    doc_id_map: dict[int, int] = {}
    docs_copied = 0
    kb_nodes = snap["kb_nodes"]
    kb_docs = snap["kb_docs"]
    if not kb_nodes:
        return doc_id_map, 0

    dst_kb = kbm._get_store(dst_uid)
    ordered_kb = _topo_sort_kb_nodes(kb_nodes)
    with dst_kb._conn:
        for kb_node in ordered_kb:
            old_id = int(kb_node["id"])
            old_pid = kb_node.get("parent_id")
            new_pid = doc_id_map.get(int(old_pid)) if old_pid is not None else None
            cur = dst_kb._conn.execute(
                "INSERT INTO nodes (parent_id, name, type, user_id, library_id)"
                " VALUES (?, ?, ?, ?, ?)",
                (new_pid, kb_node["name"], kb_node["type"], dst_uid, new_lib_id),
            )
            new_id = int(cur.lastrowid)
            doc_id_map[old_id] = new_id

            if kb_node["type"] == "file":
                docs_copied += 1
                doc = kb_docs.get(old_id)
                if doc is not None:
                    old_key = str(doc.get("asset_key") or "").strip()
                    new_key = asset_key_map.get(old_key, "") if old_key else ""
                    orig_text = doc.get("extract_text") or ""
                    new_text = rewrite_urls(orig_text)
                    ext = str(doc.get("file_type") or "")
                    fsize = int(doc.get("file_size") or 0)
                    if new_text != orig_text and ext.lower() in _TEXT_RAW_EXTS:
                        fsize = len(new_text.encode("utf-8"))
                    dst_kb._conn.execute(
                        """
                        INSERT INTO documents (
                            node_id, file_type, extract_text, file_size,
                            status, asset_key, library_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id,
                            ext,
                            new_text,
                            fsize,
                            doc.get("status") or "parsed",
                            new_key,
                            new_lib_id,
                        ),
                    )

    # 拷贝原件与截图目录（放在事务外，避免长期占用 SQLite 写锁）
    for old_id, doc in kb_docs.items():
        new_id = doc_id_map.get(old_id)
        if new_id is None:
            continue
        ext = str(doc.get("file_type") or "")
        if ext:
            src_raw_path = kbm._raw_path(src_uid, old_id, ext)
            if src_raw_path.is_file():
                dst_raw_path = kbm._raw_path(dst_uid, new_id, ext)
                dst_raw_path.parent.mkdir(parents=True, exist_ok=True)
                if ext.lower() in _TEXT_RAW_EXTS and asset_key_map:
                    try:
                        raw_text = src_raw_path.read_text(encoding="utf-8")
                        dst_raw_path.write_text(rewrite_urls(raw_text), encoding="utf-8")
                    except UnicodeDecodeError:
                        shutil.copy2(src_raw_path, dst_raw_path)
                else:
                    shutil.copy2(src_raw_path, dst_raw_path)

    for old_key, new_key in asset_key_map.items():
        if not _ASSET_KEY_RE.fullmatch(old_key):
            continue
        src_slide_dir = kbm.slides_dir(src_uid, old_key)
        if src_slide_dir.is_dir():
            dst_slide_dir = kbm.slides_dir(dst_uid, new_key)
            shutil.copytree(src_slide_dir, dst_slide_dir, dirs_exist_ok=True)

    return doc_id_map, docs_copied


def _copy_kg_domain(
    *,
    dst_uid: int,
    new_lib_id: str,
    snap: dict,
    doc_id_map: dict[int, int],
    lib_store: LibraryStore,
) -> tuple[dict[str, str], dict[str, str], int]:
    """步骤 #2–#7：原子写入图谱节点（mastery=0）、sources、source_ref、边、别名、账本。"""
    node_id_map: dict[str, str] = {}
    node_name_by_old_id: dict[str, str] = {}
    edges_copied = 0

    kg_nodes = snap["kg_nodes"]
    kg_edges = snap["kg_edges"]
    kg_aliases = snap["kg_aliases"]
    kg_marks = snap["kg_marks"]
    if not (kg_nodes or kg_aliases or kg_marks):
        return node_id_map, node_name_by_old_id, 0

    with closing(lib_store._connect()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            node_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(nodes)").fetchall()
            }
            has_version = "version" in node_cols
            has_created_by = "created_by" in node_cols
            has_updated_by = "updated_by" in node_cols
            existing_ids = {str(r[0]) for r in conn.execute("SELECT id FROM nodes").fetchall()}

            base_cols = [
                "id", "name", "file_path", "tags", "subject", "board",
                "summary", "mastery", "added_by", "created_at", "updated_at",
                "confidence", "content_status", "source_ref", "sources",
                "user_id", "library_id",
            ]
            if has_version:
                base_cols.append("version")
            if has_created_by:
                base_cols.append("created_by")
            if has_updated_by:
                base_cols.append("updated_by")
            col_sql = ", ".join(base_cols)
            val_sql = ", ".join("?" * len(base_cols))
            insert_node_sql = f"INSERT INTO nodes ({col_sql}) VALUES ({val_sql})"

            for n in kg_nodes:
                old_nid = str(n["id"])
                node_name_by_old_id[old_nid] = str(n.get("name") or "")
                remapped_sources = json.dumps(
                    _remap_sources_list(n.get("sources"), doc_id_map),
                    ensure_ascii=False,
                )
                remapped_ref = _remap_source_ref(n.get("source_ref") or "", doc_id_map)

                for _ in range(8):
                    new_nid = _mint_forked_node_id(old_nid, new_lib_id, existing_ids)
                    row_vals = [
                        new_nid,
                        n["name"],
                        f"nodes/{new_nid}.md",
                        n.get("tags") or "[]",
                        n.get("subject") or "",
                        n.get("board") or "",
                        n.get("summary") or "",
                        0,  # mastery 强制清零
                        n.get("added_by") or "human",
                        n.get("created_at"),
                        n.get("updated_at"),
                        n.get("confidence"),
                        n.get("content_status") or "filled",
                        remapped_ref,
                        remapped_sources,
                        dst_uid,
                        new_lib_id,
                    ]
                    if has_version:
                        row_vals.append(1)
                    if has_created_by:
                        row_vals.append(dst_uid)
                    if has_updated_by:
                        row_vals.append(dst_uid)
                    try:
                        conn.execute(insert_node_sql, row_vals)
                        node_id_map[old_nid] = new_nid
                        break
                    except sqlite3.IntegrityError:
                        existing_ids.add(new_nid)
                else:
                    raise RuntimeError(f"无法为节点 {old_nid} 分配全局唯一 ID")

            for e in kg_edges:
                nf = node_id_map.get(str(e["from_node"]))
                nt = node_id_map.get(str(e["to_node"]))
                if not nf or not nt:
                    continue
                conn.execute(
                    """
                    INSERT INTO edges (
                        from_node, to_node, relation, label, added_by,
                        confidence, user_id, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        nf,
                        nt,
                        e["relation"],
                        e.get("label") or "",
                        e.get("added_by") or "human",
                        e.get("confidence"),
                        dst_uid,
                        e.get("created_at"),
                        e.get("updated_at"),
                    ),
                )
                edges_copied += 1

            for a in kg_aliases:
                new_nid = node_id_map.get(str(a["node_id"]))
                if not new_nid:
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO node_aliases
                        (alias_key, node_id, user_id, library_id, source, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        a["alias_key"],
                        new_nid,
                        dst_uid,
                        new_lib_id,
                        a.get("source") or "ai",
                        a.get("created_at"),
                    ),
                )

            for m in kg_marks:
                new_doc_id = doc_id_map.get(int(m["doc_id"]))
                new_nid = node_id_map.get(str(m["node_id"]))
                if new_doc_id is None or not new_nid:
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO doc_node_marks
                        (user_id, doc_id, node_id, status, evidence, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dst_uid,
                        new_doc_id,
                        new_nid,
                        m.get("status") or "pending",
                        m.get("evidence") or "",
                        m.get("created_at"),
                    ),
                )

            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    return node_id_map, node_name_by_old_id, edges_copied


def _copy_lectures_and_quizzes(
    *,
    dst_uid: int,
    new_lib_id: str,
    snap: dict,
    doc_id_map: dict[int, int],
    node_id_map: dict[str, str],
    rewrite_urls: Callable[[str], str],
    kbm: KbManager,
    qm: QuizManager,
) -> tuple[dict[int, int], int]:
    """步骤 #8 & #9：拷贝 lectures/lecture_segments 与 quiz.db::questions（绝不拷贝 attempts）。"""
    kb_lectures = snap["kb_lectures"]
    kb_segments = snap["kb_segments"]
    if kb_lectures or kb_segments:
        dst_kb = kbm._get_store(dst_uid)
        with dst_kb._conn:
            for old_doc_id, lec in kb_lectures.items():
                new_doc_id = doc_id_map.get(old_doc_id)
                if new_doc_id is None:
                    continue
                dst_kb._conn.execute(
                    """
                    INSERT INTO lectures (
                        doc_id, url, platform, video_id, page, title, uploader,
                        duration, source_kind, raw_timeline, prompt_key, structured_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_doc_id,
                        lec.get("url") or "",
                        lec.get("platform") or "",
                        lec.get("video_id") or "",
                        int(lec.get("page") or 1),
                        lec.get("title") or "",
                        lec.get("uploader") or "",
                        float(lec.get("duration") or 0.0),
                        lec.get("source_kind") or "",
                        lec.get("raw_timeline") or "",
                        lec.get("prompt_key") or "",
                        lec.get("structured_at"),
                    ),
                )
            for old_doc_id, segs in kb_segments.items():
                new_doc_id = doc_id_map.get(old_doc_id)
                if new_doc_id is None:
                    continue
                for seg in segs:
                    old_seg_nid = str(seg.get("node_id") or "")
                    new_seg_nid = node_id_map.get(old_seg_nid, "") if old_seg_nid else ""
                    dst_kb._conn.execute(
                        """
                        INSERT INTO lecture_segments (
                            doc_id, seq, title, kind, brief, content,
                            t_start, t_end, slide, node_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_doc_id,
                            int(seg["seq"]),
                            seg.get("title") or "",
                            seg.get("kind") or "custom",
                            seg.get("brief") or "",
                            rewrite_urls(seg.get("content") or ""),
                            float(seg.get("t_start") or 0.0),
                            float(seg.get("t_end") or 0.0),
                            seg.get("slide") or "",
                            new_seg_nid,
                        ),
                    )

    quiz_id_map: dict[int, int] = {}
    batch_id_map: dict[str, str] = {}
    quiz_questions = snap["quiz_questions"]
    if not quiz_questions:
        return quiz_id_map, 0

    dst_quiz = qm._get_store(dst_uid)
    with dst_quiz._conn:
        for q in quiz_questions:
            old_qid = int(q["id"])
            old_kb_nid = q.get("node_id")
            if old_kb_nid is not None and str(old_kb_nid).strip() != "":
                try:
                    new_kb_nid = doc_id_map.get(int(old_kb_nid))
                except (TypeError, ValueError):
                    new_kb_nid = None
            else:
                new_kb_nid = None

            old_batch = str(q.get("batch_id") or "")
            new_batch = (
                batch_id_map.setdefault(old_batch, uuid.uuid4().hex[:12])
                if old_batch
                else ""
            )
            old_kp = str(q.get("knowledge_point") or "")
            new_kp = node_id_map.get(old_kp, old_kp)
            new_ck = _remap_cover_key(q.get("cover_key") or "", node_id_map)
            new_plan = _remap_plan_json(q.get("plan_json") or "", node_id_map)

            try:
                raw_sdocs = json.loads(q.get("source_docs") or "[]")
            except (json.JSONDecodeError, TypeError):
                raw_sdocs = []
            new_sdocs = []
            if isinstance(raw_sdocs, list):
                for sd in raw_sdocs:
                    if not isinstance(sd, dict):
                        continue
                    try:
                        od = int(sd["doc_id"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if od in doc_id_map:
                        sd_copy = dict(sd)
                        sd_copy["doc_id"] = doc_id_map[od]
                        new_sdocs.append(sd_copy)

            cur = dst_quiz._conn.execute(
                """
                INSERT INTO questions (
                    node_id, subject, type, question, options_json, answer_json,
                    points, difficulty, analysis, comment_prompt, knowledge_point,
                    source, source_docs, section_id, batch_id,
                    cover_key, bloom_level, option_count, plan_json, library_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_kb_nid,
                    q.get("subject") or "",
                    q["type"],
                    q["question"],
                    q.get("options_json") or "[]",
                    q.get("answer_json") or "[]",
                    int(q.get("points") or 10),
                    q.get("difficulty") or "medium",
                    q.get("analysis") or "",
                    q.get("comment_prompt") or "",
                    new_kp,
                    q.get("source") or "",
                    json.dumps(new_sdocs, ensure_ascii=False),
                    q.get("section_id") or "",
                    new_batch,
                    new_ck,
                    q.get("bloom_level") or "",
                    int(q.get("option_count") or 0),
                    new_plan,
                    new_lib_id,
                ),
            )
            quiz_id_map[old_qid] = int(cur.lastrowid)

    return quiz_id_map, len(quiz_id_map)


def _copy_rag_indexes(
    *,
    src_uid: int,
    dst_uid: int,
    new_lib_id: str,
    node_id_map: dict[str, str],
    node_name_by_old_id: dict[str, str],
    doc_id_map: dict[int, int],
    rewrite_urls: Callable[[str], str],
    src_graph_chunks: list[dict],
    src_doc_chunks: list[dict],
    knowledge_dir: Path,
    rag_mgr: RagManager,
    kb_mgr: KbManager,
) -> tuple[int, int]:
    """步骤 #11：零嵌入成本拷贝图谱与文档两套向量 + BM25 索引（绝不调用 embed_texts）。

    BM25 写入直接用单次 `upsert_bulk(..., raise_on_error=True)`：
    本身在 `SparseIndex._lock` 下以单 writer + 单 commit 原子完成，不触碰共享的 `_pending`
    延迟提交句柄，避免与同用户其他库的并发 `node_indexer.flush()` 竞争。
    """
    graph_chunks_copied = 0
    doc_chunks_copied = 0

    # ── ① 图谱 RAG 通路 ──
    mapped_graph_vec_rows: list[dict] = []
    graph_sparse_docs: list[dict] = []
    vectorized_old_nids: set[str] = set()

    for ch in src_graph_chunks:
        old_nid = str(ch["node_id"])
        new_nid = node_id_map.get(old_nid)
        if not new_nid:
            continue
        vectorized_old_nids.add(old_nid)
        content = rewrite_urls(ch["content"])
        node_name = ch.get("node_name") or node_name_by_old_id.get(old_nid, "")
        heading = ch.get("heading") or ""
        chunk_index = int(ch.get("chunk_index") or 0)
        mapped_graph_vec_rows.append({
            "node_id": new_nid,
            "node_name": node_name,
            "heading": heading,
            "content": content,
            "chunk_index": chunk_index,
            "embedding": ch["embedding"],
        })
        graph_sparse_docs.append({
            "chunk_id": f"{new_nid}#{chunk_index}",
            "node_id": new_nid,
            "doc_id": 0,
            "chunk_index": chunk_index,
            "heading": heading,
            "content": content,
            "node_name": node_name,
        })

    if mapped_graph_vec_rows:
        rag_mgr._get_store(dst_uid).import_chunks(dst_uid, mapped_graph_vec_rows)

    # 对源 rag.db 中无向量行的 BM25-only 节点，零成本从新拷出的正文切块写 BM25
    bm25_only_old_nids = [old for old in node_id_map if old not in vectorized_old_nids]
    if bm25_only_old_nids:
        dst_kg = KnowledgeGraph(user_id=dst_uid, data_dir=knowledge_dir, library_id=new_lib_id)
        try:
            for old_nid in bm25_only_old_nids:
                new_nid = node_id_map[old_nid]
                node_name = node_name_by_old_id.get(old_nid, "")
                text = dst_kg.node_content_text(new_nid)
                if not text or not text.strip():
                    continue
                for ch in chunk_markdown(new_nid, node_name, text):
                    graph_sparse_docs.append({
                        "chunk_id": f"{new_nid}#{ch['chunk_index']}",
                        "node_id": new_nid,
                        "doc_id": 0,
                        "chunk_index": ch["chunk_index"],
                        "heading": ch["heading"],
                        "content": ch["content"],
                        "node_name": node_name,
                    })
        finally:
            dst_kg.close()

    if graph_sparse_docs:
        rag_mgr._get_sparse(dst_uid).upsert_bulk(graph_sparse_docs, raise_on_error=True)
        graph_chunks_copied = len(graph_sparse_docs)

    # ── ② 文档 KB RAG 通路 ──
    mapped_doc_rows: list[dict] = []
    for ch in src_doc_chunks:
        old_doc_id = int(ch["node_id"])
        new_doc_id = doc_id_map.get(old_doc_id)
        if new_doc_id is None:
            continue
        mapped_doc_rows.append({
            "node_id": new_doc_id,
            "doc_id": new_doc_id,
            "chunk_index": int(ch.get("chunk_index") or 0),
            "content": rewrite_urls(ch["content"]),
            "heading": ch.get("heading") or "",
            "embedding": ch["embedding"],
        })

    if mapped_doc_rows:
        new_chunk_ids = kb_mgr._get_vec_store(dst_uid).import_chunks(dst_uid, mapped_doc_rows)
        doc_sparse_docs = [
            {
                "chunk_id": cid,
                "node_id": row["node_id"],
                "doc_id": row["doc_id"],
                "chunk_index": row["chunk_index"],
                "heading": row["heading"],
                "content": row["content"],
            }
            for cid, row in zip(new_chunk_ids, mapped_doc_rows)
        ]
        kb_mgr._get_sparse(dst_uid).upsert_bulk(doc_sparse_docs, raise_on_error=True)
        doc_chunks_copied = len(new_chunk_ids)

    return graph_chunks_copied, doc_chunks_copied


def _clamp_inherited_subjects(raw_subjects: list[str]) -> list[str]:
    """Fork 继承老库学科时安全截断并保序去重（防存量 >24 字或 >5 项阻断 Fork）。"""
    out: list[str] = []
    seen: set[str] = set()
    for tag in raw_subjects:
        clamped = tag[:MAX_SUBJECT_LEN].strip()
        if clamped and clamped not in seen:
            seen.add(clamped)
            out.append(clamped)
            if len(out) >= MAX_LIBRARY_SUBJECTS:
                break
    return out


def fork_library(
    *,
    source_library_id: str,
    dst_uid: int,
    name: Optional[str] = None,
    description: Optional[str] = None,
    subjects: Optional[list[str]] = None,
    idempotency_key: Optional[str] = None,
    store: Optional[LibraryStore] = None,
    kb_mgr: Optional[KbManager] = None,
    quiz_mgr: Optional[QuizManager] = None,
    rag_mgr: Optional[RagManager] = None,
    _meta_out: Optional[dict[str, bool]] = None,
) -> dict:
    """将源知识库深拷贝为目标用户的全新私有库（同步阻塞，API 层经 asyncio.to_thread 调用）。"""
    override_subjects = (
        normalize_library_subjects(subjects=subjects) if subjects is not None else None
    )
    lib_store = store if store is not None else library_store
    # 优先沿用注入的 store 持有的 kb/quiz 管理器，确保拷贝、计数与回滚始终命中同一数据根
    if kb_mgr is not None:
        kbm = kb_mgr
    elif store is not None and store._kb_manager is not None:
        kbm = store.kb_mgr
    else:
        kbm = kb_manager

    if quiz_mgr is not None:
        qm = quiz_mgr
    elif store is not None and store._quiz_manager is not None:
        qm = store.quiz_mgr
    else:
        qm = quiz_manager

    rm = rag_mgr if rag_mgr is not None else rag_manager

    clean_idem = (idempotency_key or "").strip()
    if clean_idem:
        cache_key = (int(dst_uid), str(source_library_id), clean_idem)
        now = time.time()
        with _IDEMPOTENCY_LOCK:
            _sweep_idempotency_cache(now)
            hit = _IDEMPOTENCY_CACHE.get(cache_key)
        if hit is not None:
            _, cached_lib_id, cached_stats = hit
            existing_summary = lib_store.get_library(cached_lib_id, actor_id=dst_uid)
            if existing_summary is not None:
                if _meta_out is not None:
                    _meta_out["idempotent_hit"] = True
                return {"library": existing_summary, "stats": dict(cached_stats)}

    src_preview = lib_store.get_raw_library(source_library_id)
    if src_preview is None:
        raise KeyError(source_library_id)
    src_uid = int(src_preview["user_id"])

    # 按排序后的 user_id 逐个加锁，彻底规避双用户交叉 Fork 死锁
    lock_uids = sorted({src_uid, int(dst_uid)})
    with ExitStack() as stack:
        for uid in lock_uids:
            stack.enter_context(user_library_lock(lib_store.db_path, uid))

        # 锁内二次检查 Idempotency-Key（防并发双请求击穿）
        if clean_idem:
            cache_key = (int(dst_uid), str(source_library_id), clean_idem)
            now = time.time()
            with _IDEMPOTENCY_LOCK:
                _sweep_idempotency_cache(now)
                hit = _IDEMPOTENCY_CACHE.get(cache_key)
            if hit is not None:
                _, cached_lib_id, cached_stats = hit
                existing_summary = lib_store.get_library(cached_lib_id, actor_id=dst_uid)
                if existing_summary is not None:
                    if _meta_out is not None:
                        _meta_out["idempotent_hit"] = True
                    return {"library": existing_summary, "stats": dict(cached_stats)}

        ensure_user_libraries(dst_uid, store=lib_store)

        src_raw = lib_store.get_raw_library(source_library_id)
        if src_raw is None:
            raise KeyError(source_library_id)
        src_uid = int(src_raw["user_id"])

        already_forked_before = (src_uid != dst_uid) and lib_store.has_user_forked(
            dst_uid, source_library_id
        )

        snap = _snapshot_source_library(
            src_uid=src_uid,
            source_library_id=source_library_id,
            lib_store=lib_store,
            kbm=kbm,
            qm=qm,
            rm=rm,
        )

        req_name = (name or "").strip() if name is not None else ""
        base_name = req_name or src_raw["name"]
        final_name = lib_store.resolve_unique_name(dst_uid, base_name)
        final_desc = (
            description.strip()
            if description is not None
            else (src_raw.get("description") or "")
        )
        final_subjects = (
            override_subjects
            if override_subjects is not None
            else _clamp_inherited_subjects(
                parse_library_subjects(src_raw.get("subjects_json"), src_raw.get("subject"))
            )
        )
        dst_lib = lib_store.create_library(
            user_id=dst_uid,
            name=final_name,
            subjects=final_subjects,
            description=final_desc,
            visibility="private",
            is_default=False,
            forked_from=source_library_id,
            forked_from_name=src_raw["name"],
            forked_from_owner=src_raw.get("owner_username") or "",
        )
        new_lib_id = dst_lib["id"]

        try:
            asset_key_map: dict[str, str] = {}
            for doc in snap["kb_docs"].values():
                old_key = str(doc.get("asset_key") or "").strip()
                if old_key and old_key not in asset_key_map:
                    asset_key_map[old_key] = uuid.uuid4().hex
            rewrite_urls = _make_slide_rewriter(asset_key_map)

            # #1 KB 目录树 / documents / 原件 / 截图
            doc_id_map, docs_copied = _copy_kb_domain(
                src_uid=src_uid,
                dst_uid=dst_uid,
                new_lib_id=new_lib_id,
                snap=snap,
                asset_key_map=asset_key_map,
                rewrite_urls=rewrite_urls,
                kbm=kbm,
            )

            # #2–#7 图谱节点 / sources / source_ref / 边 / 别名 / 账本
            node_id_map, node_name_by_old_id, edges_copied = _copy_kg_domain(
                dst_uid=dst_uid,
                new_lib_id=new_lib_id,
                snap=snap,
                doc_id_map=doc_id_map,
                lib_store=lib_store,
            )

            # #8–#9 视频讲义 & 题库题目（绝不拷 attempts）
            quiz_id_map, questions_copied = _copy_lectures_and_quizzes(
                dst_uid=dst_uid,
                new_lib_id=new_lib_id,
                snap=snap,
                doc_id_map=doc_id_map,
                node_id_map=node_id_map,
                rewrite_urls=rewrite_urls,
                kbm=kbm,
                qm=qm,
            )

            # #10 节点单文件 MD 与小节目录（收口在 core/kg/sections.clone_node_storage）
            clone_node_storage(
                src_nodes_dir=lib_store.knowledge_dir / "nodes" / str(src_uid),
                dst_nodes_dir=lib_store.knowledge_dir / "nodes" / str(dst_uid),
                dst_uid=dst_uid,
                node_id_map=node_id_map,
                doc_id_map=doc_id_map,
                quiz_id_map=quiz_id_map,
                rewrite_text=rewrite_urls,
            )

            # #11 图谱与文档 RAG 零嵌入克隆
            graph_chunks_copied, doc_chunks_copied = _copy_rag_indexes(
                src_uid=src_uid,
                dst_uid=dst_uid,
                new_lib_id=new_lib_id,
                node_id_map=node_id_map,
                node_name_by_old_id=node_name_by_old_id,
                doc_id_map=doc_id_map,
                rewrite_urls=rewrite_urls,
                src_graph_chunks=snap["graph_chunks"],
                src_doc_chunks=snap["doc_chunks"],
                knowledge_dir=lib_store.knowledge_dir,
                rag_mgr=rm,
                kb_mgr=kbm,
            )

            stats = {
                "nodes_copied": len(node_id_map),
                "edges_copied": edges_copied,
                "docs_copied": docs_copied,
                "questions_copied": questions_copied,
                "graph_chunks_copied": graph_chunks_copied,
                "doc_chunks_copied": doc_chunks_copied,
            }
            summary = lib_store.get_library(new_lib_id, actor_id=dst_uid)
        except BaseException:
            lib_store._purge_library_media(
                new_lib_id,
                dst_uid,
                delete_library_row=True,
                best_effort=True,
                rag_manager=rm,
            )
            raise

        # 全部写盘与汇总读均已成功后才递增源库 fork_count（绝不在回滚路径上多加计数）
        if src_uid != dst_uid and not already_forked_before:
            lib_store.increment_fork_count(source_library_id)

        result = {"library": summary, "stats": stats}
        if clean_idem:
            with _IDEMPOTENCY_LOCK:
                _IDEMPOTENCY_CACHE[(int(dst_uid), str(source_library_id), clean_idem)] = (
                    time.time(),
                    new_lib_id,
                    dict(stats),
                )
        return result
