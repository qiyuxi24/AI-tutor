"""
RAG 知识库 API 路由

提供：
- POST /api/v1/rag/index   — 重建当前用户的 RAG 索引（遍历全部知识图谱节点）
- GET  /api/v1/rag/search  — 语义检索知识图谱相关片段
- GET  /api/v1/rag/stats   — 索引统计

说明：
- 所有接口需要 JWT 认证，按用户隔离索引数据
- RAG 是知识图谱的语义增强，不修改任何图谱数据
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from app.core.auth import get_current_user
from app.core.library_store import library_store
from app.core.rag.manager import rag_manager
from app.core.rag_scope import normalize_library_id, resolve_rag_scope

router = APIRouter()


@router.post("/rag/index")
async def rebuild_index(user_id: int = Depends(get_current_user)):
    """
    重建当前用户的 RAG 索引。

    遍历该用户知识图谱的所有节点，读取 MD 内容分块并向量化写入索引。
    全量重建前会清空旧索引。

    返回: {"status": "ok", "indexed": 节点数, "chunks": 片段数}
    """
    try:
        result = await rag_manager.index_user_graph(user_id)
        return {"status": "ok", **result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"RAG 索引重建失败：{str(e)}")


@router.get("/rag/search")
async def search(
    q: str = Query(..., min_length=1, description="查询文本"),
    top_k: int = Query(5, ge=1, le=20, description="返回条数"),
    library_id: Optional[str] = Query(default=None, description="限定知识库 ID"),
    cross_library: bool = Query(default=False, description="是否跨当前用户全部自有库联合检索"),
    x_library_id: Optional[str] = Header(default=None, alias="X-Library-Id"),
    user_id: int = Depends(get_current_user),
):
    """
    语义检索知识图谱相关片段（支持单库聚焦与跨自有库联合检索）。

    返回: {"results": [{node_id, node_name, heading, content, score, library_id, library_name}, ...],
           "scope": {"active_library_id", "cross_library", "library_ids"}}
    """
    eff_lib = normalize_library_id(library_id, x_library_id)
    eff_cross = cross_library if isinstance(cross_library, bool) else False
    scope = resolve_rag_scope(
        actor_id=user_id,
        library_id=eff_lib,
        cross_library=eff_cross,
        store=library_store,
    )
    try:
        if scope.search_library_ids is not None:
            results = await rag_manager.search(
                scope.owner_id, q, top_k=top_k, library_ids=scope.search_library_ids
            )
            for item in results:
                lid = str(item.get("library_id") or "")
                item["library_id"] = lid
                item["library_name"] = scope.library_name_map.get(lid, "")
        else:
            results = await rag_manager.search(scope.owner_id, q, top_k=top_k)
        return {
            "results": results,
            "scope": {
                "active_library_id": scope.active_library_id,
                "cross_library": scope.cross_library,
                "library_ids": scope.search_library_ids,
            },
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"RAG 检索失败：{str(e)}")


@router.get("/rag/stats")
async def stats(
    library_id: Optional[str] = Query(default=None, description="可选：按知识库统计"),
    x_library_id: Optional[str] = Header(default=None, alias="X-Library-Id"),
    user_id: int = Depends(get_current_user),
):
    """
    返回当前用户（或指定知识库）的 RAG 索引统计。

    返回: {"chunks": int, "sparse_chunks": int, "library_id": str | null}
    """
    eff_lib = normalize_library_id(library_id, x_library_id)
    scope = resolve_rag_scope(
        actor_id=user_id,
        library_id=eff_lib,
        cross_library=False,
        store=library_store,
    )
    if scope.active_library_id is not None:
        return rag_manager.stats(scope.owner_id, library_id=scope.active_library_id)
    data = rag_manager.stats(scope.owner_id)
    if "library_id" not in data:
        data = {**data, "library_id": None}
    return data
