"""
知识库广场只读发现与脱敏预览 API 路由（`/api/v1/plaza*`）。

接口清单：
  GET /plaza              - 分页浏览公开知识库（搜索含 LIKE 转义、学科筛选、热度/时间排序）
  GET /plaza/subjects     - 公开库学科标签聚合计数
  GET /plaza/{library_id} - 公开库脱敏只读预览（图谱掌握度归零 + 资料树 + 去答案题库样本）
"""
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.auth import get_current_user
from app.core.error_codes import ErrorCode, log_error
from app.core.kb.kb_manager import kb_manager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_store import library_store
from app.core.quiz.quiz_store import quiz_manager

router = APIRouter(prefix="/plaza", tags=["plaza"])


@router.get("")
def list_plaza_libraries(
    q: str = Query(default="", max_length=100, description="关键词搜索（名称/简介/学科/作者）"),
    subject: str = Query(default="", max_length=100, description="按学科标签精确筛选"),
    sort: Literal["popular", "recent"] = Query(default="popular", description="popular | recent"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=30),
    user_id: int = Depends(get_current_user),
):
    """分页浏览广场公开知识库（仅返回 visibility='public'）。"""
    return library_store.list_public_libraries(
        actor_id=user_id,
        q=q,
        subject=subject,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/subjects")
def list_plaza_subjects(
    user_id: int = Depends(get_current_user),  # noqa: ARG001 - 广场要求已登录
):
    """返回广场公开库的学科分布统计（按数量降序、学科名升序）。"""
    return {"subjects": library_store.list_public_subjects()}


@router.get("/{library_id}")
def get_plaza_library_detail(
    library_id: str,
    user_id: int = Depends(get_current_user),
):
    """获取公开知识库的脱敏只读预览（私有库或不存在统一返回 404 [E-LIB-001]）。"""
    raw = library_store.get_raw_library(library_id)
    if raw is None or raw.get("visibility") != "public":
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)

    owner_id = int(raw["user_id"])
    lib_summary = library_store.get_library(library_id, actor_id=user_id)
    if lib_summary is None:
        msg = log_error(ErrorCode.LIB_NOT_FOUND, context={"library_id": library_id})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
    lib_summary["already_forked_library_id"] = library_store.find_user_fork_of(
        user_id, library_id
    )

    # 1. 脱敏图谱（mastery 强制置 0，不返回 learning_sessions / mastery_events）
    kg = KnowledgeGraph(
        user_id=owner_id,
        data_dir=library_store.knowledge_dir,
        library_id=library_id,
    )
    try:
        nodes = [
            {
                "id": n["id"],
                "name": n.get("name") or "",
                "subject": kg.node_subject(n) or "",
                "summary": n.get("summary") or "",
                "tags": n.get("tags") or [],
                "mastery": 0,
                "has_sections": kg.has_sections(n["id"]),
            }
            for n in kg.nodes
        ]
        edges = [
            {
                "from_node": e["from_node"],
                "to_node": e["to_node"],
                "relation": e.get("relation") or "",
                "label": e.get("label") or "",
            }
            for e in kg.edges
        ]
    finally:
        kg.close()

    # 2. 资料目录树（不凭空创建不存在的 kb.db）
    kb_db = kb_manager.data_dir / str(owner_id) / "kb.db"
    if owner_id in kb_manager._stores or kb_db.exists():
        kb_tree = kb_manager.build_tree(owner_id, library_id=library_id)
    else:
        kb_tree = []

    # 3. 题库只读样本（按 id ASC 最多 20 道，严格剥离 answer / analysis / explanation / attempts）
    sample_quizzes: list[dict] = []
    quiz_db = quiz_manager.data_dir / str(owner_id) / "quiz.db"
    if owner_id in quiz_manager._stores or quiz_db.exists():
        q_store = quiz_manager._get_store(owner_id)
        rows = q_store._conn.execute(
            """
            SELECT id, type, question, options_json, knowledge_point, difficulty
            FROM questions
            WHERE library_id = ?
            ORDER BY id ASC
            LIMIT 20
            """,
            (library_id,),
        ).fetchall()
        for r in rows:
            try:
                options = json.loads(r["options_json"] or "[]")
            except (json.JSONDecodeError, TypeError):
                options = []
            sample_quizzes.append({
                "id": int(r["id"]),
                "type": r["type"],
                "question": r["question"],
                "options": options,
                "knowledge_point": r["knowledge_point"] or "",
                "difficulty": r["difficulty"] or "medium",
            })

    return {
        "library": lib_summary,
        "graph": {"nodes": nodes, "edges": edges},
        "kb_tree": kb_tree,
        "sample_quizzes": sample_quizzes,
    }
