"""
知识图谱 API 路由

所有图谱数据通过 knowledge_graph.py 的 KnowledgeGraph 类操作。
API 层只负责：参数校验、HTTP 状态控制、调用 KnowledgeGraph 方法。
每个请求通过 JWT 识别当前用户，创建隔离的 KnowledgeGraph 实例。

接口清单：
  GET    /knowledge/events                   - 统一实时事件流（SSE，Authorization: Bearer 优先 + ?token= 兼容）
  GET    /knowledge/graph                    - 获取图谱（可选 ?subject= / ?subject=&board= 切片）
  DELETE /knowledge/graph                    - 删除整个学科图谱（?subject=，不可撤销，不动知识库原文）
  PATCH  /knowledge/subject                  - 学科改名（{"old_name","new_name"}，只改课名）
  PATCH  /knowledge/board                    - 板块改名（{"subject","old_name","new_name"}，只改分组名）
  DELETE /knowledge/board                    - 解散板块（?subject=&board=，知识点保留）
  GET    /knowledge/boards                   - 获取某学科下的板块列表（?subject=）
  POST   /knowledge/graph/fill               - 断点续填（补齐待填充骨架节点的正文）
  GET    /knowledge/node/{node_id}           - 获取节点详情（含小节元数据，无正文）
  GET    /knowledge/node/{node_id}/section/{section_id}       - 读取单个小节正文
  POST   /knowledge/node/{node_id}/sections/generate          - 触发节点小节化生成管线（后台）
  POST   /knowledge/node/{node_id}/section/{section_id}/quiz  - 针对某小节出题（后台）
  PUT    /knowledge/node/{node_id}/section/{section_id}/learn - 标记小节学习状态（已懂/不懂/已读/通过）
  DELETE /knowledge/node/{node_id}/section/{section_id}       - 删除单个小节
  GET    /knowledge/node/{node_id}/quizzes                    - 获取节点试题链接（侧边栏，含小节路由与来源）
  GET    /knowledge/source/{doc_id}/nodes                     - 反查某资料影响了哪些节点（图谱高亮用）
  GET    /knowledge/node/{node_id}/video-sources              - 反查讲到该知识点的视频时间点（只读）
  POST   /knowledge/node                     - 创建节点（手动，ID 自动生成）
  PUT    /knowledge/node/{node_id}           - 更新节点（含 MD 内容）
  PUT    /knowledge/node/{node_id}/info      - 更新节点基本信息
  DELETE /knowledge/node/{node_id}           - 删除节点
  POST   /knowledge/edge                     - 创建边
  PUT    /knowledge/edge/{edge_id}           - 更新边
  DELETE /knowledge/edge/{edge_id}           - 删除边
  POST   /knowledge/decompose                - 问题拆解为知识点依赖树
  GET    /knowledge/learning-path            - 获取学习路径（拓扑排序）
  GET    /knowledge/main-path                - 获取切片内的一条主路径（先修最长链 + 起点）
  GET    /knowledge/path-board               - 获取切片内的分层学习看板（前置/解锁/向前追溯）
  GET    /knowledge/next-to-learn            - 获取下一步学习推荐
  GET    /knowledge/stats                    - 学习进度聚合统计（仪表盘数据源）
  GET    /knowledge/export                   - 导出为合并 Markdown（下载）
  POST   /knowledge/prerequisite/infer       - 推断学科内先修关系（候选边，可 apply）

前端调用者全部在 `frontend/src/stores/chatStore.js`（视图层不直连 apiClient）；
`decompose` / `export` / `prerequisite/infer` / `graph/fill`
无前端入口，是给运维脚本与人工调用的接口（见 docs/归档/知识图谱/知识图谱_模块结构与封装调研.md §6）。
"""

import asyncio
import inspect
import logging
import time
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Depends, Body, Header, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from app.core.kg_taxonomy import assign_taxonomy
from app.core.kg.skeleton import create_skeleton_from_plan
from app.core.knowledge_graph import (
    KnowledgeGraph, LEARN_MARK_BY_USER, LEARN_MARKS, MASTERY_ALL_SECTIONS_PASSED,
    VersionConflictError, new_learn_state, read_learn_state,
)
from app.core.prerequisite import (
    DEFAULT_MAX_PARENTS, DEFAULT_THRESHOLD, apply_candidates, infer_prerequisites,
)
from app.core import graph_middleware
from app.core.kb import graph_generator
from app.core.kb import timeline as kb_timeline
from app.core.kb.kb_manager import kb_manager
from app.core.error_codes import ErrorCode, log_error
from app.core.quiz.quiz_store import quiz_manager
from app.core import auth as auth_mod
from app.core.auth import get_current_user
from app.core.library_access import LibraryContext, require_library_access, unwrap_library_ctx
from app.core.library_collab import (
    DELETED_USER_NAME,
    InvalidCollabOperationError,
    LockReleaseDeniedError,
    NodeLockedError,
    acquire_or_renew_lock,
    assert_nodes_not_locked_by_other,
    assert_not_locked_by_other,
    get_node_lock,
    notify_library_members,
    release_node_lock,
)
from app.core.event_bus import (
    GRAPH_UPDATED,
    NODE_LOCK_CHANGED,
    SSE_HEARTBEAT_SECONDS,
    broadcast,
    subscribe,
)
from app.core import notices
from app.core.graph_analyzer import GraphAnalyzer
from app.models.schemas import (
    DecomposeRequest, UpdateEdgeRequest, UpdateNodeInfoRequest,
)

router = APIRouter()
logger = logging.getLogger("ai-tutor")

def _open_kg(ctx: LibraryContext) -> KnowledgeGraph:
    if ctx.library_id is not None:
        return KnowledgeGraph(user_id=ctx.owner_id, library_id=ctx.library_id)
    return KnowledgeGraph(user_id=ctx.owner_id)


def _normalize_optional_int(val) -> int | None:
    """兼容 FastAPI Query 默认哨兵对象（测试直调路由函数时忽略非整数哨兵）。"""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _effective_lib_id(ctx: LibraryContext, node: dict | None = None) -> str:
    if ctx.library_id:
        return ctx.library_id
    if node and node.get("library_id"):
        return str(node.get("library_id") or "")
    return ""


def _notify_graph_updated(ctx: LibraryContext, extra: dict | None = None) -> None:
    """带 library_id 时定向推送给该库成员与所有者（不污染跨库订阅者）；老无库路径保兼容广播。"""
    if ctx.library_id:
        payload = {"library_id": ctx.library_id, **(extra or {})}
        notify_library_members(ctx.library_id, GRAPH_UPDATED, payload, persist=False)
    else:
        broadcast(GRAPH_UPDATED)


def _lookup_usernames(kg: KnowledgeGraph, user_ids: list[int | None]) -> dict[int, str]:
    if not hasattr(kg, "_conn"):
        return {}
    valid = sorted({int(u) for u in user_ids if u is not None})
    if not valid:
        return {}
    marks = ",".join("?" * len(valid))
    rows = kg._conn.execute(
        f"SELECT id, username FROM users WHERE id IN ({marks})", valid
    ).fetchall()
    return {int(r["id"]): str(r["username"] or DELETED_USER_NAME) for r in rows}


def _display_username(uid: int | None, umap: dict[int, str]) -> str:
    if uid is None:
        return DELETED_USER_NAME
    return umap.get(int(uid), DELETED_USER_NAME)


def _node_attribution_fields(kg: KnowledgeGraph, node: dict) -> dict:
    cb = node.get("created_by")
    ub = node.get("updated_by")
    umap = _lookup_usernames(kg, [cb, ub])
    return {
        "version": int(node.get("version") or 1),
        "created_by": int(cb) if cb is not None else None,
        "created_by_name": _display_username(cb, umap),
        "updated_by": int(ub) if ub is not None else None,
        "updated_by_name": _display_username(ub, umap),
    }


def _raise_node_locked(e: NodeLockedError) -> None:
    # 严禁设置非 ASCII 响应头（防中文持锁名触发 Starlette Latin-1 500）
    log_error(
        ErrorCode.LIB_NODE_LOCKED,
        detail=str(e),
        context={"node_id": e.node_id, "holder_id": e.holder_id},
    )
    raise HTTPException(
        status_code=409,
        detail=f"[{ErrorCode.LIB_NODE_LOCKED[0]}] {e}",
    ) from e


def _raise_version_conflict(e: VersionConflictError) -> None:
    log_error(
        ErrorCode.LIB_VERSION_CONFLICT,
        detail=str(e),
        context={
            "node_id": e.node_id,
            "expected": e.expected_version,
            "current": e.current_version,
        },
    )
    raise HTTPException(
        status_code=409,
        detail=(
            f"[{ErrorCode.LIB_VERSION_CONFLICT[0]}] "
            f"知识点已被他人更新（当前版本 v{e.current_version}），请刷新获取最新版本后再保存"
        ),
    ) from e


def _sanitize_stat_entry(entry: dict) -> dict:
    """非所有者读取统计时剥离原作者掌握度指标，保留学科与节点规模计数。"""
    node_count = int(entry.get("node_count") or 0)
    return {
        **entry,
        "mastered_count": 0,
        "learning_count": 0,
        "weak_count": 0,
        "unstarted_count": node_count,
        "mastery_avg": 0.0,
        "completion_rate": 0.0,
    }


def _sanitize_stats_payload(data: dict) -> dict:
    """整包剥离 compute_stats 中的作者学习进度，并按中性维度重排 by_subject。"""
    sanitized_overall = _sanitize_stat_entry(data["overall"])
    by_subject = [_sanitize_stat_entry(s) for s in data.get("by_subject") or []]
    if len(by_subject) > 1:
        unclassified = [
            s for s in by_subject if s.get("subject") == graph_middleware.SUBJECT_UNCLASSIFIED
        ]
        normal = [
            s for s in by_subject if s.get("subject") != graph_middleware.SUBJECT_UNCLASSIFIED
        ]
        normal.sort(key=lambda s: (-int(s.get("node_count") or 0), s.get("subject") or ""))
        by_subject = normal + unclassified
    return {
        **data,
        "overall": sanitized_overall,
        "by_subject": by_subject,
    }



# ══════════════════════════════════════════════════════════════════
#  请求体模型（改名类操作）
# ══════════════════════════════════════════════════════════════════

class RenameSubjectRequest(BaseModel):
    """学科改名请求（`PATCH /knowledge/subject`）"""
    old_name: str = Field(..., min_length=1, max_length=100, description="现学科名")
    new_name: str = Field(..., min_length=1, max_length=100, description="新学科名")


class RenameBoardRequest(BaseModel):
    """板块改名请求（`PATCH /knowledge/board`）"""
    subject: str = Field(..., min_length=1, max_length=100, description="所属学科名")
    old_name: str = Field(..., min_length=1, max_length=100, description="现板块名")
    new_name: str = Field(..., min_length=1, max_length=100, description="新板块名")


class GenerateSectionsRequest(BaseModel):
    """节点小节化生成请求（`POST /knowledge/node/{node_id}/sections/generate`）。

    整个请求体可选 —— 缺省 / 空体等价 `force=false`（不覆盖已存在的小节）。
    """
    force: bool = Field(default=False, description="true = 覆盖已生成的小节重新生成")


class SectionLearnRequest(BaseModel):
    """小节学习状态的局部更新（`PUT /knowledge/node/{node_id}/section/{sid}/learn`）。

    三个字段都可选，`None` = 不改该字段：
      · mark：`understood` 已懂 / `confused` 不懂 / `unknown` 取消标记；
      · read：用户是否已读完这一节（手动勾选）；
      · passed：出题验证是否通过（一般由判分自动写，此处留给人工纠错）。
    """
    mark: str | None = Field(default=None, description="unknown | understood | confused")
    read: bool | None = Field(default=None, description="用户是否已读完本节")
    passed: bool | None = Field(default=None, description="出题验证是否通过")


class SectionContentUpdate(BaseModel):
    """小节正文覆盖（`PUT /knowledge/node/{node_id}/section/{sid}`）。

    只一个必填字段：整节 Markdown 全文。**空串合法**（清空一节是合法操作），
    但超长直接 400 —— 静默截断等于数据丢失。
    可选 `expected_version` 校验所属节点乐观并发版本号。
    """
    content: str = Field(..., description="该小节的完整 Markdown 正文")
    expected_version: int | None = Field(default=None, description="可选：期望的节点版本号")


class NodeLockAcquireRequest(BaseModel):
    """节点编辑锁抢锁/续约请求体（全部字段可选）。"""
    section_id: str | None = Field(default=None, max_length=64)
    ttl_seconds: int | None = Field(default=None)
    lock_token: str | None = Field(default=None, max_length=128)


# 单节正文上限：与知识库文件的 `KB_EDIT_MAX_CHARS` 同量级。一节写 200 万字只可能是
# 误粘贴（整本书贴进一节），拦住比让它进检索索引更好。
SECTION_EDIT_MAX_CHARS = 2_000_000


# ══════════════════════════════════════════════════════════════════
#  SSE 事件推送（统一单通道：知识图谱 / 通知 / 协作锁 / IM 实时事件）
# ══════════════════════════════════════════════════════════════════

_SSE_RECHECK_HEARTBEATS = 4


def _get_sse_auth(
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> tuple[int, float]:
    """统一 SSE 鉴权依赖：优先读取 `Authorization: Bearer <jwt>`，其次兼容 `?token=<jwt>`。"""
    raw_token: str | None = None
    if authorization is not None and authorization.strip():
        scheme, _, creds = authorization.strip().partition(" ")
        if scheme.lower() != "bearer" or not creds.strip():
            detail = log_error(ErrorCode.AUTH_TOKEN_INVALID, detail="无效的 Authorization 头")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=detail,
                headers={"WWW-Authenticate": "Bearer"},
            )
        raw_token = creds.strip()
    elif token is not None and token.strip():
        raw_token = token.strip()

    if not raw_token:
        detail = log_error(ErrorCode.AUTH_TOKEN_INVALID, detail="缺少身份凭证")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=detail,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return auth_mod.decode_token_with_exp(raw_token)


async def _authenticated_event_stream(
    user_id: int,
    token_exp: float,
    *,
    heartbeat_seconds: float | None = None,
    recheck_every_heartbeats: int = _SSE_RECHECK_HEARTBEATS,
):
    """带周期鉴权复核（每 4 次保活心跳约 60s）与淘汰优雅收尾的 SSE 生成器。"""
    interval = SSE_HEARTBEAT_SECONDS if heartbeat_seconds is None else float(heartbeat_seconds)
    recheck_wall = max(interval * recheck_every_heartbeats, 0.0)
    heartbeat_count = 0
    last_check = time.monotonic()

    gen = subscribe(user_id=user_id, heartbeat_seconds=heartbeat_seconds)
    try:
        async for frame in gen:
            is_heartbeat = frame.startswith(":")
            if is_heartbeat:
                heartbeat_count += 1
            now_mono = time.monotonic()
            if heartbeat_count >= recheck_every_heartbeats or (
                recheck_wall > 0 and (now_mono - last_check) >= recheck_wall
            ):
                if not (time.time() < token_exp):
                    break
                try:
                    await asyncio.to_thread(auth_mod._ensure_user_active, user_id)
                except Exception:  # noqa: BLE001
                    break
                heartbeat_count = 0
                last_check = now_mono
            yield frame
    finally:
        await gen.aclose()


@router.get("/knowledge/events")
async def knowledge_events(auth: tuple[int, float] = Depends(_get_sse_auth)):
    """
    统一 SSE 实时事件流（图谱 / 出题 / 协作锁 / IM 实时消息）。
    认证优先读取 `Authorization: Bearer <jwt>`（Android 专用），兼容 `?token=<jwt>`（Web EventSource）。
    事件格式：`data: {"type": "<event_type>", ...}\\n\\n`（不发 `event:` 行）。
    每 4 次保活心跳（约 60s）复核 JWT `exp` 与账号活跃态，失效或被淘汰即优雅断开。
    """
    user_id, token_exp = auth
    return StreamingResponse(
        _authenticated_event_stream(user_id=user_id, token_exp=token_exp),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/knowledge/notices/pending")
async def pending_notices(since: float | None = Query(
        None, description="只取此时间戳（epoch 秒）之后产生的通知；不传 = 全部"),
        user_id: int = Depends(get_current_user)):
    """**补拉**离线期间产生的通知（A2-3）。取走即标记已投递。

    谁需要它：`quiz_ready` 是后台任务约 40s 后产生的 —— 用户在这段时间里关掉页面、
    切到别的端、或网络断了一下，实时推送就无处可投。后端 `notify()` 会把这类通知
    先落库；前端在 SSE 连接建立（含重连）后调本端点补做一次，把"AI 说稍等片刻"
    真正兑现成那几张题卡。

    返回 `{notices: [{"type": "quiz_ready", ...}, ...]}`（`type` 与实时事件同构，
    前端复用同一套分发分支）。
    """
    return {"notices": notices.take_pending(user_id, since=since)}


# ══════════════════════════════════════════════════════════════════
#  读取接口
# ══════════════════════════════════════════════════════════════════

@router.get("/knowledge/graph")
async def get_graph(subject: str | None = Query(None, description="可选：按学科过滤图谱，如'数据结构'"),
                    board: str | None = Query(None, description="可选：按知识板块过滤，需同时指定 subject"),
                    user_id: LibraryContext = Depends(require_library_access("read"))):
    """
    按需返回知识图谱数据（通过 graph_middleware 切片）。

    多级按需粒度：
        - 都不传        → 返回全量（兼容旧行为）
        - 只传 subject  → 返回该学科整图
        - 传 subject+board → 返回该学科下指定板块的局部子图

    推荐的前端按需流程：
        1. GET /knowledge/stats           拿学科列表（`by_subject`）+ 聚合统计
        2. GET /knowledge/boards?subject=X 拿某学科的板块列表
        3. GET /knowledge/graph?subject=X&board=Y 按板块拉取局部子图
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        result = graph_middleware.slice_graph(kg, subject=subject, board=board)
        if ctx.role != "owner":
            result = {
                **result,
                "nodes": [{**n, "mastery": 0} for n in result.get("nodes") or []],
            }
        return result
    finally:
        kg.close()


@router.delete("/knowledge/graph")
async def delete_graph(subject: str = Query(..., description="要删除的学科名，如'数据结构'"),
                       user_id: LibraryContext = Depends(require_library_access("write"))):
    """删除**整个学科**的知识图谱：该学科的全部节点、边、主题层级与节点正文 MD。

    不可撤销。`nodes` 行删除后，其别名 / 掌握度事件 / 资料账本 / 主题归属随 FK 级联
    清空（该学科的掌握度历史一并消失）。**不动知识库原文**：上传的教材与向量索引仍在，
    可以重新建图。

    「未分类」是后端合成的分组（无学科归属的节点），不是真实学科 —— 传它直接 400，
    避免"点一下把散落节点全删了"；空串同理。

    建图进行中（GQ-15 互斥，见 `graph_generator.is_graph_building`）拒绝：否则建图后段会把刚删掉的
    节点写回来，出现"删了一半又长出来"的状态。删除本身瞬时，不需要自己占锁。

    RAG 索引清理已收口在 `KnowledgeGraph.remove_subject`（所有删除路径统一覆盖，
    见 `test_kg_rag_purge.py`），此处不再重复调用。
    """
    ctx = unwrap_library_ctx(user_id)
    subj = (subject or "").strip()
    if not subj or subj == graph_middleware.SUBJECT_UNCLASSIFIED:
        raise HTTPException(
            status_code=400,
            detail="请指定要删除的学科名（「未分类」不是学科，不能整科删除）",
        )
    if graph_generator.is_graph_building(ctx.owner_id, library_id=ctx.library_id):
        raise HTTPException(status_code=409, detail="该学科正在建图，请等建图完成后再删除")

    kg = _open_kg(ctx)
    try:
        subj_node_ids = [n["id"] for n in kg.get_nodes_by_subject(subj)]
        try:
            assert_nodes_not_locked_by_other(
                subj_node_ids,
                library_id=ctx.library_id,
                actor_id=ctx.actor_id,
            )
        except NodeLockedError as e:
            _raise_node_locked(e)
        result = kg.remove_subject(subj)   # 含 RAG 索引清理（收口在 kg 层）
    finally:
        kg.close()

    _notify_graph_updated(ctx)
    return {"status": "ok", **result}


@router.patch("/knowledge/subject")
async def rename_subject(req: RenameSubjectRequest,
                         user_id: LibraryContext = Depends(require_library_access("write"))):
    """学科改名：该学科全部节点的课名（含 tags 里的旧名）一起换。

    **只改课名**：知识点正文、板块归属、边、掌握度一概不动。

    「未分类」是后端合成的散落节点分组，不是真实学科 —— 新旧名双向拒绝。

    请求体：`{"old_name": "数据结构", "new_name": "数据结构与算法"}`
    返回：  `{"status": "ok", "old_subject", "new_subject", "renamed_nodes"}`

    参数非法（空名 / 新旧同名 / 新名已被其他学科占用）统一 400，detail 说明原因
    —— 同一种失败对前端而言都是"这次改名没做成、换个名字再试"，不必分状态码。
    """
    ctx = unwrap_library_ctx(user_id)
    if graph_middleware.SUBJECT_UNCLASSIFIED in (req.old_name, req.new_name):
        raise HTTPException(status_code=400,
                            detail="「未分类」是系统合成的分组，不能作为学科名")

    # 建图中拒绝（与 DELETE /knowledge/graph 同源护栏，见 graph_generator.is_graph_building）：
    # 建图会把节点按**旧的** subject 重新写进来，改名会被覆盖成半成品。
    if graph_generator.is_graph_building(ctx.owner_id, library_id=ctx.library_id):
        raise HTTPException(status_code=409, detail="正在建图，请等建图完成后再改学科名")

    kg = _open_kg(ctx)
    try:
        result = kg.rename_subject(req.old_name, req.new_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        kg.close()

    _notify_graph_updated(ctx)
    return {"status": "ok", **result}


@router.patch("/knowledge/board")
async def rename_board(req: RenameBoardRequest,
                       user_id: LibraryContext = Depends(require_library_access("write"))):
    """板块改名：**只改分组名**，板块内的知识点、边、掌握度都不动。

    板块是 `nodes.board` 上的分组标签（无独立表），且**按学科隔离** —— 别的课下同名
    板块不受影响。改到一个已存在的板块名等于静默合并两个板块，直接 400 拒绝。

    请求体：`{"subject": "数据结构", "old_name": "线性表", "new_name": "线性结构"}`
    返回：  `{"status": "ok", "subject", "old_board", "new_board", "renamed_nodes"}`
    """
    ctx = unwrap_library_ctx(user_id)
    # 建图中拒绝（同 DELETE /knowledge/graph 的护栏）
    if graph_generator.is_graph_building(ctx.owner_id, library_id=ctx.library_id):
        raise HTTPException(status_code=409, detail="正在建图，请等建图完成后再改板块名")

    kg = _open_kg(ctx)
    try:
        result = kg.rename_board(req.subject, req.old_name, req.new_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        kg.close()

    _notify_graph_updated(ctx)
    return {"status": "ok", **result}


@router.delete("/knowledge/board")
async def delete_board(subject: str = Query(..., description="所属学科名"),
                       board: str = Query(..., description="要解散的板块名"),
                       user_id: LibraryContext = Depends(require_library_access("write"))):
    """解散知识板块：该板块下的节点回到「未分组」（`board = ''`）。

    **知识点一个都不删** —— 板块只是分组标签，摘掉标签不该带走正文、边与掌握度。
    要连知识点一起删，用 `DELETE /knowledge/graph`（整科）或 `DELETE /knowledge/node/{id}`
    （逐个）。

    返回：`{"status": "ok", "subject", "board", "moved_nodes"}`
    """
    ctx = unwrap_library_ctx(user_id)
    if graph_generator.is_graph_building(ctx.owner_id, library_id=ctx.library_id):
        raise HTTPException(status_code=409, detail="正在建图，请等建图完成后再解散板块")

    kg = _open_kg(ctx)
    try:
        result = kg.remove_board(subject, board)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        kg.close()

    _notify_graph_updated(ctx)
    return {"status": "ok", **result}


@router.get("/knowledge/boards")
async def get_boards(subject: str = Query(..., description="学科名，如'数据结构'"),
                     user_id: LibraryContext = Depends(require_library_access("read"))):
    """
    返回指定学科下的知识板块列表（含节点数/掌握度统计），供板块侧栏按需导航。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        boards = graph_middleware.list_boards(kg, subject)
        if ctx.role != "owner":
            boards = [
                {
                    **b,
                    "mastered_count": 0,
                    "mastery_avg": 0.0,
                }
                for b in boards
            ]
        return {
            "subject": subject,
            "boards": boards,
        }
    finally:
        kg.close()


@router.post("/knowledge/graph/fill")
async def fill_pending_graph(subject: str = Query(..., description="课名，如'数据结构'"),
                             user_id: LibraryContext = Depends(require_library_access("write"))):
    """断点续填：把该课**仍是骨架态**（`content_status='skeleton'`）的节点补上正文。

    场景：一次建图被中断（LLM 失败 / 进程重启 / 关页面），阶段 1 落下的骨架节点没填正文。
    按节点的 `source_ref` 来源定位重读原书、重跑切分、找回对应章节原文后填充；
    找不到原文的（如问题拆解骨架）**不自动填**，原样跳过并在 `skipped_no_source` 里列出。

    填充失败不抛 HTTP 异常，由返回体汇报。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        result = await graph_generator.GraphGenerator(user_id=ctx.owner_id).fill_pending_nodes(kg, subject)
        if result["status"] == "ok" and result["filled"]:
            # P0-1：补上的正文要立刻可检索（写路径已在出口登记，这里落索引）
            from app.core.rag.node_indexer import flush
            await flush(ctx.owner_id, kg)
            _notify_graph_updated(ctx)
        return result
    finally:
        kg.close()


@router.get("/knowledge/node/{node_id}")
async def get_node_detail(node_id: str,
                          user_id: LibraryContext = Depends(require_library_access("read"))):
    """返回单个节点的完整信息，包括 MD 文件内容、前置/关联节点，以及小节元数据。

    小节化（内容层，见 docs/知识图谱/知识图谱_节点小节化_设计与实现方案.md §3）：
    小节化节点的正文分散在多个平行 MD 里，走 `GET .../section/{section_id}` 按需读；
    本端点只回**元数据**列表（`id/title/kind/status/sources/updated_at`，**不含正文**），
    前端据此渲染左侧小节侧边栏与「来源」标注。

    **兼容铁律（D5）**：老节点（无 manifest）必须行为不变 —— `has_sections=false`、
    `sections=[]`、`content` 仍返回单文件全文。小节化节点没有概述主文件（D1），
    故其 `content` 为空串。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")

        # 读取 MD 文件内容
        file_path = kg.nodes_dir / f"{node_id}.md"
        content = ""
        if file_path.exists():
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()

        # 小节元数据（不含正文）；老节点无 manifest → has_sections=False、sections=[]
        # learn：小节级学习状态（已懂/不懂/已读/通过）—— 与上面的生成 status 是两回事
        has_sections = kg.has_sections(node_id)
        is_owner = ctx.role == "owner"
        sections = [
            {
                "id": s.get("id"),
                "title": s.get("title", ""),
                "kind": s.get("kind", ""),
                "status": s.get("status", ""),
                # 小节级溯源：本节的资料来源（`[{doc_id, doc_name, section, chunk_id}]`）
                "sources": s.get("sources") or [],
                "updated_at": s.get("updated_at", ""),
                "learn": read_learn_state(s) if is_owner else new_learn_state(),
            }
            for s in (kg.list_sections(node_id) if has_sections else [])
        ]

        # 前置依赖
        prerequisites = kg.get_prerequisites(node_id)

        # 关联节点（related / confusion 关系的邻居）
        related_ids = []
        for edge in kg.edges:
            if edge.get("relation") in ("related", "confusion"):
                if edge["from_node"] == node_id:
                    related_ids.append(edge["to_node"])
                elif edge["to_node"] == node_id:
                    related_ids.append(edge["from_node"])

        learn_progress = (
            kg.section_learn_progress(node_id)
            if is_owner
            else {
                "total": len(sections),
                "passed": 0,
                "read": 0,
                "mark_unknown": len(sections),
                "mark_understood": 0,
                "mark_confused": 0,
                "all_passed": False,
            }
        )

        attrib = _node_attribution_fields(kg, node)
        effective_lib = _effective_lib_id(ctx, node)
        lock_info = (
            None
            if ctx.role == "public_viewer"
            else get_node_lock(node_id, library_id=effective_lib, actor_id=ctx.actor_id)
        )

        return {
            "id": node["id"],
            "name": node["name"],
            # 所属学科：前端据此切到对应学科再聚焦（图谱一次只渲染一个学科）
            "subject": kg.node_subject(node) or graph_middleware.SUBJECT_UNCLASSIFIED,
            "content": content,
            "has_sections": has_sections,
            "sections": sections,
            "learn_progress": learn_progress,
            "tags": node.get("tags", []),
            "prerequisites": prerequisites,
            "related_nodes": related_ids,
            "mastery": node.get("mastery", 0) if is_owner else 0,
            "summary": node.get("summary", ""),
            "file_path": node.get("file_path", ""),
            **attrib,
            "lock": lock_info,
        }
    finally:
        kg.close()


# ══════════════════════════════════════════════════════════════════
#  F6: 节点编辑锁（防跨库 IDOR：先验节点归属再读写 node_locks）
# ══════════════════════════════════════════════════════════════════

@router.get("/knowledge/node/{node_id}/lock")
async def get_node_lock_endpoint(
    node_id: str,
    user_id: LibraryContext = Depends(require_library_access("read")),
):
    """查询节点当前编辑锁（仅库成员与 owner；public_viewer 返回 403 E-LIB-002）。"""
    ctx = unwrap_library_ctx(user_id)
    if ctx.role == "public_viewer":
        msg = log_error(
            ErrorCode.LIB_ACCESS_DENIED,
            detail="公开访客不可查询节点编辑锁",
            context={"library_id": ctx.library_id, "node_id": node_id, "actor_id": ctx.actor_id},
        )
        raise HTTPException(status_code=403, detail=msg)
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        return get_node_lock(
            node_id,
            library_id=_effective_lib_id(ctx, node),
            actor_id=ctx.actor_id,
        )
    finally:
        kg.close()


@router.post("/knowledge/node/{node_id}/lock")
async def acquire_node_lock_endpoint(
    node_id: str,
    req: NodeLockAcquireRequest | None = Body(default=None),
    user_id: LibraryContext = Depends(require_library_access("write")),
):
    """原子抢锁或续约（仅 owner/editor；他人持有有效锁返回 409 E-LIB-008）。"""
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        try:
            return acquire_or_renew_lock(
                node_id,
                library_id=_effective_lib_id(ctx, node),
                actor_id=ctx.actor_id,
                section_id=req.section_id if req else None,
                ttl_seconds=req.ttl_seconds if req else None,
                lock_token=req.lock_token if req else None,
            )
        except InvalidCollabOperationError as e:
            msg = log_error(ErrorCode.LIB_INVALID_OPERATION, detail=str(e))
            raise HTTPException(status_code=400, detail=msg) from e
        except NodeLockedError as e:
            _raise_node_locked(e)
    finally:
        kg.close()


@router.delete("/knowledge/node/{node_id}/lock")
async def release_node_lock_endpoint(
    node_id: str,
    lock_token: str | None = Query(default=None),
    user_id: LibraryContext = Depends(require_library_access("write")),
):
    """释放节点锁（持锁人校验 lock_token 释放，或 owner 强释他人锁并通知被踢人）。"""
    ctx = unwrap_library_ctx(user_id)
    effective_token = lock_token if isinstance(lock_token, str) else None
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        try:
            return release_node_lock(
                node_id,
                library_id=_effective_lib_id(ctx, node),
                actor_id=ctx.actor_id,
                actor_role=ctx.role,
                lock_token=effective_token,
            )
        except LockReleaseDeniedError as e:
            msg = log_error(
                ErrorCode.LIB_WRITE_DENIED,
                detail=str(e),
                context={"node_id": node_id, "actor_id": ctx.actor_id},
            )
            raise HTTPException(status_code=403, detail=msg) from e
    finally:
        kg.close()


@router.get("/knowledge/node/{node_id}/section/{section_id}")
async def get_node_section(node_id: str, section_id: str,
                           user_id: LibraryContext = Depends(require_library_access("read"))):
    """读取节点下**单个小节**的正文（小节化节点专用）。

    小节不进图谱结构，只是节点文件夹里的平行 MD + manifest 路由（见设计 §3）——
    点开哪节读哪节，正文永不全量加载。老节点（无 manifest）没有任何小节。

    返回：`{"id","title","kind","status","content","version","created_by",...,"lock"}`；节点或小节不存在 → 404。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        section = next((s for s in kg.list_sections(node_id)
                        if s.get("id") == section_id), None)
        if section is None:
            raise HTTPException(status_code=404, detail=f"小节不存在：{section_id}")
        attrib = _node_attribution_fields(kg, node)
        effective_lib = _effective_lib_id(ctx, node)
        lock_info = (
            None
            if ctx.role == "public_viewer"
            else get_node_lock(node_id, library_id=effective_lib, actor_id=ctx.actor_id)
        )
        return {
            "id": section.get("id"),
            "title": section.get("title", ""),
            "kind": section.get("kind", ""),
            "status": section.get("status", ""),
            "content": kg.read_section(node_id, section_id),
            **attrib,
            "lock": lock_info,
        }
    finally:
        kg.close()


@router.put("/knowledge/node/{node_id}/section/{section_id}")
async def update_node_section(node_id: str, section_id: str,
                              req: SectionContentUpdate,
                              user_id: LibraryContext = Depends(require_library_access("write"))):
    """覆盖**单个小节**的正文（节点详情阅读器的「保存」）。"""
    ctx = unwrap_library_ctx(user_id)
    if len(req.content) > SECTION_EDIT_MAX_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"小节正文过长（{len(req.content)} 字符，上限 {SECTION_EDIT_MAX_CHARS}）",
        )
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        try:
            assert_not_locked_by_other(
                node_id,
                library_id=_effective_lib_id(ctx, node),
                actor_id=ctx.actor_id,
            )
        except NodeLockedError as e:
            _raise_node_locked(e)
        try:
            if "expected_version" in inspect.signature(kg.write_section).parameters:
                new_ver = kg.write_section(
                    node_id,
                    section_id,
                    req.content,
                    actor_id=ctx.actor_id,
                    expected_version=req.expected_version,
                    bump_version=True,
                )
            else:
                kg.write_section(node_id, section_id, req.content)
                new_ver = int(node.get("version") or 1) + 1
        except VersionConflictError as e:
            _raise_version_conflict(e)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e

        # 正文变了 → 该节点的检索索引必须跟上（写路径只登记 dirty，flush 由调用方做）
        from app.core.rag.node_indexer import flush
        await flush(ctx.owner_id, kg)

        _notify_graph_updated(ctx, {"node_id": node_id})
        umap = _lookup_usernames(kg, [ctx.actor_id])
        total = len(req.content)
        return {
            "status": "ok",
            "node_id": node_id,
            "section_id": section_id,
            "chars": total,
            "total_chars": total,
            "version": new_ver,
            "updated_by": ctx.actor_id,
            "updated_by_name": _display_username(ctx.actor_id, umap),
        }
    finally:
        kg.close()


@router.post("/knowledge/node/{node_id}/sections/generate")
async def generate_node_sections(node_id: str,
                                 req: GenerateSectionsRequest | None = Body(default=None),
                                 user_id: LibraryContext = Depends(require_library_access("write"))):
    """触发节点**小节化生成管线**（阶段①规划 + 阶段②逐节成文，见设计 §6）。

    请求体可选：`{"force": true}` 覆盖已生成的小节重新生成；缺省 / 空体 = false。
    生成是节点建成后的**第二跳深化**，独立于建图管线（§6.3）；单节失败只标 `failed`，
    不拖垮整批。

    ⚠ **入队即返回，生成在后台跑**（2026-11-20 修，与建图同一条纪律）：一次生成 = 1 次规划
    + N 次成文调用（实测 30~120s），原先在请求内 `await` —— 客户端一断连（刷新 / 关页 /
    切网络）FastAPI 就取消 handler 协程，**生成真的停在半路**（TODO §2 P0 的最后一条）。
    现在改用 `section_generator.start_background_regeneration`（`runtime.spawn` 保强引用 +
    per-(user,node) 去重 + `finally` 里 `notify`），响应只表示"已入队"。

    返回：`{"status": "accepted", "node_id", "force"}`；节点不存在 → 404（不起后台任务）；
    该节点已在生成中 → 409（同一去重位，**不重复触发**）。

    结果一律看 `graph_updated` 通知（`finally` 里必发，成功/失败/中断都发）：
    在线端立刻刷新详情与图谱，离线端下次连上经 `/knowledge/notices/pending` 补拉。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        try:
            assert_not_locked_by_other(
                node_id,
                library_id=_effective_lib_id(ctx, node),
                actor_id=ctx.actor_id,
            )
        except NodeLockedError as e:
            _raise_node_locked(e)
    finally:
        kg.close()

    # 延迟导入：避免拖慢 API 启动（与原先同一考量）
    from app.core.kb.section_generator import start_background_regeneration
    force = bool(req.force) if req else False
    # 归属者 / 库作用域 / 署名都取自 ctx：后台任务要凭 library_id 重建同一个 KG 作用域，
    # 否则有库的用户会"入队成功、后台找不到节点"。actor 用于完成后写 updated_by。
    if not start_background_regeneration(
            ctx.owner_id, node_id, force=force,
            library_id=ctx.library_id, actor_id=ctx.actor_id):
        raise HTTPException(status_code=409, detail="该知识点的小节正在生成中，请稍后再试")
    return {"status": "accepted", "node_id": node_id, "force": force}


@router.get("/knowledge/source/{doc_id}/nodes")
async def get_nodes_by_source(doc_id: int,
                              user_id: LibraryContext = Depends(require_library_access("read"))):
    """反查「这份资料产出了/影响了哪些节点」（右键知识库文件 → 在图谱中显示的数据源）。

    数据来源 = `doc_node_marks`（GQ-19 的 doc→node 账本，带 `(user_id, doc_id)` 索引）——
    它是「资料 → 节点」的**唯一专门账本**，比去 `nodes.sources` 的 JSON 文本里做子串
    匹配可靠（后者 `doc_id=7` 会命中 `17`）。

    ⚠️ **只有建图路径写这个账本**：手动创建的节点、对话里 AI 现建的节点都没有资料来源，
    查不到属正常（不是故障），前端据此提示"这份资料还没有关联的知识点"。

    小节级/题目级的细化不需要本端点：节点详情已返回 `sections[].sources` 与
    `quizzes[].source_docs`，前端按 doc_id 本地过滤即可（零额外请求）。

    返回：`{"doc_id", "subjects": [...], "nodes": [{id, name, subject}]}`；
    `subjects` 按节点出现顺序去重 —— 一份资料可能横跨多学科，而图谱一次只渲染一个学科，
    调用方据此决定跳到哪个（前端取命中最多的那个）。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        nodes: list[dict] = []
        subjects: list[str] = []
        for mark in kg.list_doc_marks(doc_id):
            node = kg.get_node(mark["node_id"])
            if not node:
                continue          # marks 已被级联清理的孤儿（理论不该有）→ 跳过
            subject = kg.node_subject(node) or ""
            nodes.append({"id": node["id"], "name": node.get("name", ""),
                          "subject": subject})
            if subject and subject not in subjects:
                subjects.append(subject)
        return {"doc_id": doc_id, "subjects": subjects, "nodes": nodes}
    finally:
        kg.close()


@router.get("/knowledge/node/{node_id}/video-sources")
async def get_node_video_sources(node_id: str,
                                 user_id: LibraryContext = Depends(require_library_access("read"))):
    """反查「哪些视频讲到这个知识点」（节点详情 → 视频出处，只读、零副作用）。

    数据来源 = `lecture_segments WHERE node_id = ?`（每用户 kb.db）join `lectures`
    （拿视频 URL / 标题）与 `nodes`（拿文件名）。`t_url` 由后端拼好，
    前端直接放进 `<a href>` —— 时间戳 URL 的重写规则只该有一份实现。

    ⚠️ 这张表的 `node_id` 是**跨库软引用**（`kb.db` 与 `knowledge.db` 是两个库，
    SQLite 建不了 FK）；权威关系仍在 `doc_node_marks`。所以：
    **节点不存在 → 返回空 `sources`，不 404** ——「这个知识点没有视频出处」和
    「节点不存在」在 UI 上都是"没有可显示的出处"，为前者编一个错误码只会让前端多写分支。

    返回: `{"sources": [{doc_id, doc_name, locator, t_label, t_url, title}]}`，
    按（资料, 时间）升序；`t_url` 在视频没有 URL 时是空串。
    """
    ctx = unwrap_library_ctx(user_id)
    if ctx.library_id is not None:
        kg = _open_kg(ctx)
        try:
            if kg.get_node(node_id) is None:
                return {"sources": []}
        finally:
            kg.close()
    sources: list[dict] = []
    try:
        store = kb_manager.store(ctx.owner_id)
        for seg in store.find_segments_by_node(node_id):
            lecture = store.get_lecture(seg["doc_id"]) or {}
            doc_node = store.get_node(seg["doc_id"], library_id=ctx.library_id)
            if ctx.library_id is not None and doc_node is None:
                continue
            doc_node = doc_node or {}
            start = float(seg["t_start"] or 0)
            url = lecture.get("url") or ""
            sources.append({
                "doc_id": seg["doc_id"],
                "doc_name": doc_node.get("name") or "",
                "locator": f"t={int(start)}",
                "t_label": kb_timeline.fmt_ts(start),
                "t_url": kb_timeline.timestamp_url(url, start) if url else "",
                "title": seg.get("title") or "",
            })
    except Exception as e:                     # noqa: BLE001 —— 只读端点降级成空列表
        logger.warning("视频出处反查失败 node=%s user=%s: %s", node_id, ctx.owner_id, e)
        return {"sources": []}
    return {"sources": sources}


@router.post("/knowledge/node/{node_id}/section/{section_id}/quiz")
async def generate_section_quiz(node_id: str, section_id: str,
                                user_id: LibraryContext = Depends(require_library_access("study"))):
    """针对某个**小节**出一道题（后台生成，几秒后推 `quiz_ready`）。

    与对话内出题共用 `chat_quiz` 的同一去重位（`_INFLIGHT` 是 per-user 的），
    所以同用户已有出题任务在跑时返回 409 —— 前端据此提示"稍后再试"。

    与节点级出题的三点差别（见 `chat_quiz.generate_and_publish`）：
    1. 出题依据只喂**该节正文**（更聚焦）；2. 题目挂到该节（`manifest.quizzes` 路由，
    侧边栏显示「属 ⟨小节⟩」）；3. 题目 `source_docs` 记该节的来源文件。

    返回：`{"status","node_id","section_id"}`；节点/小节不存在 → 404，已在出题 → 409。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        if kg.get_node(node_id) is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        # has_sections 内部读 manifest；无 manifest → 空列表 → 判 404（老节点没有小节可点）
        if not any(s.get("id") == section_id for s in kg.list_sections(node_id)):
            raise HTTPException(status_code=404, detail=f"小节不存在：{section_id}")
    finally:
        kg.close()

    from app.core.quiz.chat_quiz import start_background_generation  # 延迟导入：避免拖慢启动
    started = (
        start_background_generation(
            ctx.owner_id, node_id=node_id, section_id=section_id, library_id=ctx.library_id
        )
        if ctx.library_id is not None
        else start_background_generation(ctx.owner_id, node_id=node_id, section_id=section_id)
    )
    if not started:
        raise HTTPException(status_code=409, detail="已有一道题在生成中，请稍后再试")
    return {"status": "ok", "node_id": node_id, "section_id": section_id}


@router.put("/knowledge/node/{node_id}/section/{section_id}/learn")
async def update_section_learn(node_id: str, section_id: str,
                               req: SectionLearnRequest,
                               user_id: LibraryContext = Depends(require_library_access("study"))):
    """标记某小节的**学习状态**（已懂 / 不懂 / 已读完 / 出题通过）。

    三层含义严格分开（见 `KnowledgeGraph` 里 LEARN_MARK_* 的注释）：
      · `mark=understood`（已懂）：**不直接算通过** —— 「去学习」时会先出题验证，答对方算 passed；
      · `mark=confused`（不懂）：「去学习」时按顺序从这类小节开始讲；
      · `read`：用户手动勾选"我已读完"；
      · `passed`：出题验证通过（一般由判分自动写）。

    本端点 = **用户**标记的入口，故写入的 `mark_by="user"`（区别于 AI 讲完自动记的 `"ai"`，
    见工具 `mark_section_understood`）—— 前端据此区分提示语“你标记了已懂” / “AI 讲完自动记”。

    **全部小节 passed → 节点掌握度置 100**（用户口径：全通过 = 这个知识点真掌握了）。
    该判定只在本请求把 `passed` 置为 true 时触发，且只在真正全通过时改掌握度。

    返回：`{"section_id", "learn", "mastery", "progress"}`；
    节点/小节不存在 → 404；`mark` 非法 → 400。
    """
    ctx = unwrap_library_ctx(user_id)
    if req.mark is not None and req.mark not in LEARN_MARKS:
        raise HTTPException(status_code=400, detail=f"非法的小节学习标记：{req.mark}")
    kg = _open_kg(ctx)
    try:
        if kg.get_node(node_id) is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        try:
            learn = kg.set_section_learn(
                node_id, section_id, mark=req.mark, read=req.read, passed=req.passed,
                mark_by=LEARN_MARK_BY_USER if req.mark is not None else None)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e

        progress = kg.section_learn_progress(node_id)
        mastery = int(kg.get_node(node_id).get("mastery") or 0)
        if req.passed and progress["all_passed"] and mastery < MASTERY_ALL_SECTIONS_PASSED:
            # caller="human"：这步是**用户行为**的结果（他答对了这一节的题），不是 AI 自作主张
            # —— 用 "ai" 会被 `_guard_human_content` 拦下（AI 无权改人类创建的节点），
            # 而且语义上也不对：用户当然有权更新自己节点的掌握度。
            kg.update_node_info(
                node_id, {"mastery": MASTERY_ALL_SECTIONS_PASSED}, caller="human",
                mastery_reason="section_all_passed",
                mastery_evidence=f"node:{node_id}",
            )
            mastery = MASTERY_ALL_SECTIONS_PASSED
            _notify_graph_updated(ctx, {"node_id": node_id})     # 图谱节点颜色 / 学习看板跟着变
        return {"section_id": section_id, "learn": learn,
                "mastery": mastery, "progress": progress}
    finally:
        kg.close()


@router.delete("/knowledge/node/{node_id}/section/{section_id}")
async def delete_node_section(node_id: str, section_id: str,
                              expected_version: int | None = Query(default=None),
                              user_id: LibraryContext = Depends(require_library_access("write"))):
    """删除节点下的**单个小节**（删该节 MD + manifest 条目，并递增节点版本）。"""
    ctx = unwrap_library_ctx(user_id)
    exp_ver = _normalize_optional_int(expected_version)
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        try:
            assert_not_locked_by_other(
                node_id,
                library_id=_effective_lib_id(ctx, node),
                actor_id=ctx.actor_id,
            )
        except NodeLockedError as e:
            _raise_node_locked(e)
        # delete_section 返回 bool：无 manifest / 无此节 → False（口径见 KnowledgeGraph）
        try:
            if "expected_version" in inspect.signature(kg.delete_section).parameters:
                deleted = kg.delete_section(
                    node_id,
                    section_id,
                    actor_id=ctx.actor_id,
                    expected_version=exp_ver,
                    bump_version=True,
                )
            else:
                deleted = kg.delete_section(node_id, section_id)
        except VersionConflictError as e:
            _raise_version_conflict(e)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"小节不存在：{section_id}")
        updated = kg.get_node(node_id)
        new_ver = (
            int(updated.get("version") or 1)
            if updated and updated.get("version") is not None
            else int(node.get("version") or 1) + 1
        )
        _notify_graph_updated(ctx, {"node_id": node_id})
        return {"deleted": True, "version": new_ver}
    finally:
        kg.close()


@router.get("/knowledge/node/{node_id}/quizzes")
async def get_node_quizzes(node_id: str,
                           user_id: LibraryContext = Depends(require_library_access("read"))):
    """列出该节点关联的**试题链接**（节点小节化侧边栏数据源）。

    数据来源两处拼装（`questions.knowledge_point` 存的就是图谱**节点 id**，
    见 `core/quiz/chat_quiz.py`）：
    1. 题库：`QuizStore.list_by_knowledge_point(node_id)` 取该节点的题（按 id 倒序）；
    2. 路由：`manifest.quizzes` 把题挂到某个小节（`str(题目id) == str(ref.id)` 匹配，
       与 `add_quiz_ref` 写入的形态无关），命中 → 回填 `section_id`，未挂号 → `""`。

    返回：`{"node_id", "quizzes": [{...题目字段..., "section_id", "wrong"}]}`；节点不存在 → 404。
    `wrong=true` = 该题**最近一次作答为错**（错题本派生口径，订正答对后自动变 false）。

    **降级铁律**：题库不可用 / 查询异常一律返回 `quizzes: []` 并 `log_error` ——
    侧边栏只是节点详情页的一块附属信息，绝不能因为题库故障把详情页打挂。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        if kg.get_node(node_id) is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")

        # manifest 的 quizzes 路由：题 id(str) → section_id（无 manifest → 空路由）
        manifest = kg.read_manifest(node_id) or {}
        section_of = {
            str(ref.get("id")): (ref.get("section_id") or "")
            for ref in (manifest.get("quizzes") or [])
        }

        quizzes: list[dict] = []
        try:
            store = quiz_manager._get_store(ctx.owner_id)
            if ctx.role == "owner":
                try:
                    wrong_ids = store.wrong_question_ids()
                except Exception as we:
                    # 新增的附属查询失败不能打挂整块试题列表（降级铁律）
                    log_error(ErrorCode.QUIZ_LIST_FAILED, detail=str(we),
                              context={"user_id": ctx.owner_id, "node_id": node_id,
                                       "op": "wrong_ids"}, exception=we)
                    wrong_ids = set()
            else:
                wrong_ids = set()
            for q in store.list_by_knowledge_point(node_id, library_id=ctx.library_id):
                q["section_id"] = section_of.get(str(q.get("id")), "")
                q["wrong"] = int(q["id"]) in wrong_ids
                quizzes.append(q)
        except Exception as e:
            log_error(ErrorCode.QUIZ_LIST_FAILED, detail=str(e),
                      context={"user_id": ctx.owner_id, "node_id": node_id}, exception=e)

        return {"node_id": node_id, "quizzes": quizzes}
    finally:
        kg.close()


# ══════════════════════════════════════════════════════════════════
#  节点 CRUD
# ══════════════════════════════════════════════════════════════════

async def _create_node_via_pipeline(
    kg: KnowledgeGraph,
    data: dict,
    *,
    actor_id: int | None = None,
    ctx: LibraryContext | None = None,
) -> tuple[str, dict]:
    """
    「手动建一个节点」写流程：补 ID → 构造 node_data → 归属判定 → 收口写入
    → 回写真实落点 → 发图变更事件。
    """
    if not data.get("id"):  # 未给 ID → 自动生成
        data["id"] = kg.generate_node_id(data.get("name", ""))

    node_data = {
        "id": data["id"],
        "name": data["name"],
        "file": f"nodes/{data['id']}.md",
        "tags": data.get("tags", []),
        "subject": data.get("subject", ""),
        "board": data.get("board", ""),
        "summary": data.get("summary", ""),
        "mastery": data.get("mastery", 0),
        "added_by": data.get("added_by", "human"),
        "confidence": data.get("confidence"),
    }
    if actor_id is not None:
        node_data["created_by"] = actor_id
        node_data["updated_by"] = actor_id

    await assign_taxonomy(kg, node_data)

    # 建库 + 写 MD 一次完成（模板收口在 KnowledgeGraph；署名通过 node_data 透传以兼容历史测试桩）。
    real_id = kg.create_node_with_content(
        node_data,
        data.get("content") or "",
        origin="manual",
    )
    node_data["id"] = real_id
    node_data["file"] = f"nodes/{real_id}.md"

    # P0-1 创建即入索引：手动建的节点也要立刻能被图谱检索命中
    from app.core.rag.node_indexer import flush
    await flush(kg.user_id, kg)

    if ctx is not None:
        _notify_graph_updated(ctx, {"node_id": real_id})
    else:
        broadcast(GRAPH_UPDATED)
    return real_id, node_data


@router.post("/knowledge/node")
async def create_node(data: dict = Body(...),
                      user_id: LibraryContext = Depends(require_library_access("write"))):
    """创建新节点及 MD 文件。"""
    ctx = unwrap_library_ctx(user_id)
    if ctx.role != "owner" and data.get("mastery") not in (None, 0):
        detail = log_error(
            ErrorCode.LIB_STUDY_REQUIRES_FORK,
            context={"library_id": ctx.library_id, "actor_id": ctx.actor_id, "role": ctx.role},
        )
        raise HTTPException(status_code=403, detail=detail)
    kg = _open_kg(ctx)
    try:
        # 同名并轨可能追加正文到已有节点：若命中已有节点且被他人持锁，先拦截防越锁写
        raw_name = str(data.get("name") or "").strip()
        if raw_name and hasattr(kg, "find_node_by_name"):
            subj = kg.node_subject(data) if hasattr(kg, "node_subject") else str(data.get("subject") or "")
            existing = kg.find_node_by_name(raw_name, subj)
            if existing is not None:
                try:
                    assert_not_locked_by_other(
                        existing["id"],
                        library_id=_effective_lib_id(ctx, existing),
                        actor_id=ctx.actor_id,
                    )
                except NodeLockedError as e:
                    _raise_node_locked(e)
        # 未给 ID 时自动生成；缺 name 时走 KeyError → 400。
        _, node_data = await _create_node_via_pipeline(kg, data, actor_id=ctx.actor_id, ctx=ctx)
        return {"status": "ok", "node": node_data}

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except KeyError as e:
        raise HTTPException(status_code=400, detail=f"缺少必填字段：{e}")
    finally:
        kg.close()


@router.put("/knowledge/node/{node_id}")
async def update_node(node_id: str, data: dict = Body(...),
                      user_id: LibraryContext = Depends(require_library_access("write"))):
    """
    更新节点信息或 MD 文件内容（支持编辑锁守卫与乐观并发 `expected_version`，
    同时改 info + content 时只校验一次版本且只递增一次 `version += 1`）。
    """
    ctx = unwrap_library_ctx(user_id)
    if "mastery" in data and ctx.role != "owner":
        detail = log_error(
            ErrorCode.LIB_STUDY_REQUIRES_FORK,
            context={"library_id": ctx.library_id, "actor_id": ctx.actor_id, "role": ctx.role},
        )
        raise HTTPException(status_code=403, detail=detail)

    raw_exp = data.get("expected_version")
    expected_version: int | None = None
    if raw_exp is not None:
        if isinstance(raw_exp, bool):
            raise HTTPException(status_code=400, detail="expected_version 必须为整数")
        try:
            expected_version = int(raw_exp)
        except (TypeError, ValueError) as e:
            raise HTTPException(status_code=400, detail="expected_version 必须为整数") from e

    op = data.get("op", "replace")
    if "content" in data:
        if not isinstance(data["content"], str):
            raise HTTPException(status_code=400, detail="content 必须为字符串")
        if op not in ("replace", "append"):
            raise HTTPException(status_code=400, detail=f"不支持的写入模式：{op}，仅支持 replace 和 append")

    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")

        try:
            assert_not_locked_by_other(
                node_id,
                library_id=_effective_lib_id(ctx, node),
                actor_id=ctx.actor_id,
            )
        except NodeLockedError as e:
            _raise_node_locked(e)

        # 更新元数据字段
        update_data = {}
        updatable = ["name", "mastery", "summary", "tags"]
        for key in updatable:
            if key in data:
                update_data[key] = data[key]

        has_content = "content" in data
        try:
            if update_data and has_content:
                # 在单一 BEGIN IMMEDIATE 事务内原子完成元数据 + 正文 + 单次 CAS version += 1
                new_ver = kg.update_node_info_and_content(
                    node_id,
                    update_data,
                    data["content"],
                    mode=op,
                    caller="human",
                    actor_id=ctx.actor_id,
                    expected_version=expected_version,
                )
            elif update_data:
                new_ver = kg.update_node_info(
                    node_id,
                    update_data,
                    actor_id=ctx.actor_id,
                    expected_version=expected_version,
                    bump_version=True,
                )
            elif has_content:
                new_ver = kg.update_node_content(
                    node_id,
                    data["content"],
                    mode=op,
                    caller="human",
                    actor_id=ctx.actor_id,
                    expected_version=expected_version,
                    bump_version=True,
                )
            else:
                cur_ver = int(node.get("version") or 1)
                if expected_version is not None and cur_ver != expected_version:
                    raise VersionConflictError(node_id, expected_version, cur_ver)
                new_ver = cur_ver
        except VersionConflictError as e:
            _raise_version_conflict(e)

        if has_content:
            # P0-1 改正文即重索引：否则按需检索里一直是旧正文
            from app.core.rag.node_indexer import flush
            await flush(ctx.owner_id, kg)

        _notify_graph_updated(ctx, {"node_id": node_id})
        umap = _lookup_usernames(kg, [ctx.actor_id])
        return {
            "status": "ok",
            "version": new_ver,
            "updated_by": ctx.actor_id,
            "updated_by_name": _display_username(ctx.actor_id, umap),
        }
    finally:
        kg.close()


@router.put("/knowledge/node/{node_id}/info")
async def update_node_info(node_id: str, request: UpdateNodeInfoRequest,
                           user_id: LibraryContext = Depends(require_library_access("write"))):
    """
    更新节点的名称和标签（不改变 MD 内容；支持编辑锁与乐观并发 expected_version）。
    """
    ctx = unwrap_library_ctx(user_id)
    expected_version = request.expected_version
    data = request.model_dump(exclude_none=True, exclude={"expected_version"})
    if not data:
        raise HTTPException(status_code=400, detail="至少需要提供 name 或 tags")

    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        try:
            assert_not_locked_by_other(
                node_id,
                library_id=_effective_lib_id(ctx, node),
                actor_id=ctx.actor_id,
            )
        except NodeLockedError as e:
            _raise_node_locked(e)
        try:
            new_ver = kg.update_node_info(
                node_id,
                data,
                actor_id=ctx.actor_id,
                expected_version=expected_version,
                bump_version=True,
            )
        except VersionConflictError as e:
            _raise_version_conflict(e)
        _notify_graph_updated(ctx, {"node_id": node_id})
        umap = _lookup_usernames(kg, [ctx.actor_id])
        return {
            "status": "ok",
            "node_id": node_id,
            "updated": list(data.keys()),
            "version": new_ver,
            "updated_by": ctx.actor_id,
            "updated_by_name": _display_username(ctx.actor_id, umap),
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    finally:
        kg.close()


@router.delete("/knowledge/node/{node_id}")
async def delete_node(node_id: str,
                      expected_version: int | None = Query(default=None),
                      user_id: LibraryContext = Depends(require_library_access("write"))):
    """
    删除节点：移除节点、删除 MD 文件、移除所有关联边与级联编辑锁。
    """
    ctx = unwrap_library_ctx(user_id)
    exp_ver = _normalize_optional_int(expected_version)
    kg = _open_kg(ctx)
    try:
        node = kg.get_node(node_id)
        if node is None:
            raise HTTPException(status_code=404, detail=f"节点不存在：{node_id}")
        effective_lib = _effective_lib_id(ctx, node)
        lock_state = get_node_lock(node_id, library_id=effective_lib, actor_id=ctx.actor_id)
        if lock_state.get("locked") and not lock_state.get("is_mine"):
            _raise_node_locked(
                NodeLockedError(
                    node_id=node_id,
                    holder_id=int(lock_state["holder_id"]),
                    holder_name=str(lock_state.get("holder_name") or ""),
                    ttl_seconds=max(1, int(lock_state.get("ttl_seconds") or 1)),
                )
            )
        had_active_lock = bool(effective_lib and lock_state.get("locked"))
        try:
            removed_edges = kg.remove_node(node_id, expected_version=exp_ver)   # 含 RAG 索引与级联锁清理
        except VersionConflictError as e:
            _raise_version_conflict(e)

        if had_active_lock and effective_lib:
            notify_library_members(
                effective_lib,
                NODE_LOCK_CHANGED,
                {
                    "library_id": effective_lib,
                    "node_id": node_id,
                    "section_id": "",
                    "locked": False,
                    "holder_id": None,
                    "holder_name": "",
                    "expires_at": "",
                    "ttl_seconds": 0,
                    "reason": "node_deleted",
                },
                exclude_user_id=ctx.actor_id,
                persist=False,
            )
        _notify_graph_updated(ctx, {"node_id": node_id})
        return {"deleted": True, "node_id": node_id, "removed_edges": removed_edges}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    finally:
        kg.close()


# ════════════════════════
#  边 CRUD
# ════════════════════════

@router.post("/knowledge/edge")
async def create_edge(data: dict = Body(...),
                      user_id: LibraryContext = Depends(require_library_access("write"))):
    """
    创建关联边

    请求体: {"from": "节点A", "to": "节点B", "relation": "prerequisite", "label": "说明"}
    重复创建相同的 from+to+relation 边会返回 409。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        kg.add_edge(data)
        _notify_graph_updated(ctx)
        return {"status": "ok", "edge": data}
    except ValueError as e:
        # 判断是否是重复边错误
        msg = str(e)
        if "已存在" in msg:
            raise HTTPException(status_code=409, detail=msg)
        raise HTTPException(status_code=400, detail=msg)
    finally:
        kg.close()


@router.put("/knowledge/edge/{edge_id}")
async def update_edge(edge_id: int, request: UpdateEdgeRequest,
                      user_id: LibraryContext = Depends(require_library_access("write"))):
    """
    更新边的 relation 和/或 label

    参数:
        edge_id: 边的数据库主键 ID（非索引！）

    请求体: {"relation": "related", "label": "新的关系说明"}
    """
    ctx = unwrap_library_ctx(user_id)
    data = request.model_dump(exclude_none=True)
    if not data:
        raise HTTPException(status_code=400, detail="至少需要提供 relation 或 label")

    kg = _open_kg(ctx)
    try:
        kg.update_edge_by_id(edge_id, data)
        # 查询更新后的边以返回完整信息
        updated_edge = None
        for e in kg.edges:
            if e["id"] == edge_id:
                updated_edge = e
                break
        _notify_graph_updated(ctx)
        return {"status": "ok", "edge_id": edge_id, "edge": updated_edge}
    except ValueError as e:
        msg = str(e)
        # 改成的关系与既有边重复（KG-D6 唯一索引）→ 409，与 create_edge 口径一致
        if "已存在" in msg:
            raise HTTPException(status_code=409, detail=msg)
        raise HTTPException(status_code=404, detail=msg)
    finally:
        kg.close()


@router.delete("/knowledge/edge/{edge_id}")
async def delete_edge(edge_id: int,
                      user_id: LibraryContext = Depends(require_library_access("write"))):
    """
    删除指定 ID 的边

    返回: {"deleted": true, "edge_id": 123}
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        kg.remove_edge_by_id(edge_id)
        _notify_graph_updated(ctx)
        return {"deleted": True, "edge_id": edge_id}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    finally:
        kg.close()


# ══════════════════════════════════════════════════════════════════
#  学习路径推荐
# ══════════════════════════════════════════════════════════════════

@router.post("/knowledge/decompose")
async def decompose_question(request: DecomposeRequest,
                             user_id: LibraryContext = Depends(require_library_access("write"))):
    """
    将用户问题拆解为知识点依赖树，并在图谱中创建骨架节点（无内容）。

    流程：
    1. LLM 分析问题 → 输出依赖树 JSON（节点 + prerequisite 边）
    2. 检查哪些节点已存在（同名跳过），创建不存在的节点
    3. 创建 prerequisite 边
    4. 返回完整依赖树结构

    返回: DecomposeResponse（含 target, nodes, edges, created_nodes, created_edges）
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        analyzer = GraphAnalyzer(kg)
        result = await analyzer.decompose_question(request.question)

        if result["target"] is None:
            raise HTTPException(status_code=422, detail="无法解析问题，请尝试更具体地描述")

        # 骨架落库（节点 + prerequisite 边）：与 Agent 工具 `plan_knowledge_nodes`
        # 共用同一份实现（`core/kg/skeleton.py`），不在这里再写一遍。
        skeleton = await create_skeleton_from_plan(kg, result, taxonomy_fn=assign_taxonomy)
        created_nodes = skeleton["created_nodes"]
        created_edges = skeleton["created_edges"]

        if created_nodes or created_edges:
            # P0-1 创建即入索引：骨架节点也登记（摘要行 + 节点名可被检索）
            from app.core.rag.node_indexer import flush
            await flush(kg.user_id, kg)
            _notify_graph_updated(ctx)

        return {
            "target": result["target"],
            "nodes": result["nodes"],
            "edges": result["edges"],
            "created_nodes": created_nodes,
            "created_edges": created_edges,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"问题拆解失败：{str(e)}")
    finally:
        kg.close()


@router.get("/knowledge/learning-path")
async def get_learning_path(
    target_node_id: str = Query(None, description="可选：指定目标节点，只返回到该节点的路径"),
    user_id: LibraryContext = Depends(require_library_access("study")),
):
    """
    获取学习路径：对所有 prerequisite 边做拓扑排序，返回推荐学习顺序。

    可选参数:
        target_node_id: 如果指定，只返回从根节点到该目标节点的路径

    返回: LearningPathResponse
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        result = kg.get_learning_path(target_node_id)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取学习路径失败：{str(e)}")
    finally:
        kg.close()


@router.get("/knowledge/main-path")
async def get_main_path(subject: str | None = Query(None, description="可选：按学科切片，与 /knowledge/graph 同一口径"),
                        board: str | None = Query(None, description="可选：按知识板块切片，需同时指定 subject"),
                        user_id: LibraryContext = Depends(require_library_access("study"))):
    """
    获取当前切片内的**一条主路径**（先修关系上的最长链），供图谱「学习路径」开关高亮。

    与 `/knowledge/learning-path` 的区别：
        - learning-path  = 全部知识点的**拓扑顺序**（仪表盘"下一步学什么"、进度统计用）；
          拿它当高亮数据 = 整张图都在路上，看不出该从哪起步；
        - main-path      = 一条链（骨架路径）+ 明确起点（`start_node_id`），
          让图上能"亮出一条该走的路"。

    切片口径与 `/knowledge/graph` 完全一致（同走 `graph_middleware.slice_graph`），
    否则高亮会指到画布上不存在的节点。

    没有先修关系或先修成环时返回空 `path` + 可读 `reason`（不报错）：前端据此给提示，
    而不是"按了开关什么都没发生"。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        return graph_middleware.main_path(kg, subject=subject, board=board)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取主路径失败：{str(e)}")
    finally:
        kg.close()


@router.get("/knowledge/path-board")
async def get_path_board(subject: str | None = Query(None, description="可选：按学科切片，与 /knowledge/graph 同一口径"),
                         board: str | None = Query(None, description="可选：按知识板块切片，需同时指定 subject"),
                         user_id: LibraryContext = Depends(require_library_access("study"))):
    """
    获取当前切片内的**分层学习看板**（前端「学习任务栏」的数据源）。

    与 `/knowledge/main-path` 的分工：
        - main-path  = 一条最长链（图上一眼看清该走哪条）；
        - path-board = 全部知识点 + 每个的前置 / 解锁 / **向前追溯**，
          供任务栏表达"哪些并排在最上面（无前置）、哪些还没解锁、卡住的根源在哪"。

    「向前追溯」的语义：某个知识点没掌握时，沿前置关系反向追到**最根源的未掌握
    知识点** —— 不能只看直接前置，因为"直接前置已掌握、但它自己的前置没掌握"
    很常见，只盯直接前置会把人继续按在卡住的那一步上。

    状态口径 = `graph_middleware.mastery_bucket` 四档（unstarted/weak/learning/mastered）
    —— 与图谱节点配色同源，不在前端另算一套。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        return graph_middleware.path_board(kg, subject=subject, board=board)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取学习任务栏失败：{str(e)}")
    finally:
        kg.close()


@router.get("/knowledge/next-to-learn")
async def get_next_to_learn(user_id: LibraryContext = Depends(require_library_access("study"))):
    """
    获取"下一步该学什么"的推荐。

    返回拓扑排序中第一个「还没学会」的节点（阈值口径唯一实现 =
    `core/graph_order.MASTERY_NEXT_THRESHOLD`）。
    如果全部已掌握，返回 node_id=None。

    返回: NextToLearnResponse
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        result = kg.get_next_to_learn()
        if result is None:
            return {"node_id": None, "name": "", "mastery": 100, "reason": "所有知识点已掌握！"}
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取学习推荐失败：{str(e)}")
    finally:
        kg.close()


@router.get("/knowledge/nodes")
async def search_nodes(q: str = Query("", description="按名称/摘要模糊匹配，空串 = 按学科列全部"),
                       subject: str | None = Query(None, description="可选：只在某学科内找"),
                       limit: int = Query(20, ge=1, le=100),
                       user_id: LibraryContext = Depends(require_library_access("read"))):
    """
    知识点选择器（对话输入框的 @ 面板）用的**轻量**检索。

    为什么不在前端过滤：前端只持有**当前学科**的切片（`store.knowledgeNodes`），
    而选知识点不该被"你现在在看哪个学科"限制 —— 用户可能在 A 学科对话里引用 B 学科
    的知识点。所以给一个后端端点，按 user_id 全量找。

    与 `GET /knowledge/graph` 的分工：那个返回节点+边+切片元信息（画布要用），
    这个只返回"够填一个候选列表"的字段（id/name/subject/board/summary/mastery）。

    排序：名称完全匹配 > 前缀匹配 > 包含匹配 > 摘要命中，再做掌握度升序
    （先推他没掌握的，参考系契约 I2：「当前应学的」优先）。纯内存匹配当且仅当
    用户的知识点规模在千级以内 —— 超过就该上索引，目前最大的图也就百余节点。
    """
    ctx = unwrap_library_ctx(user_id)
    kw = (q or "").strip().lower()
    kg = _open_kg(ctx)
    try:
        items = []
        for node in (kg.get_nodes_by_subject(subject) if subject else kg.nodes):
            name = (node.get("name") or "")
            summary = (node.get("summary") or "")
            name_l = name.lower()
            if kw:
                if kw == name_l:
                    rank = 0
                elif name_l.startswith(kw):
                    rank = 1
                elif kw in name_l:
                    rank = 2
                elif kw in summary.lower():
                    rank = 3
                else:
                    continue
            else:
                rank = 0
            items.append((rank, node))
        is_owner = ctx.role == "owner"
        # 同 rank 内：所有者按掌握度低在前，非所有者按名称中性排序（不泄漏作者掌握度）
        items.sort(
            key=lambda p: (
                p[0],
                (p[1].get("mastery") or 0) if is_owner else 0,
                p[1].get("name") or "",
            )
        )
        return {
            "nodes": [{
                "id": n.get("id"),
                "name": n.get("name") or "",
                "subject": n.get("subject") or "",
                "board": n.get("board") or "",
                "summary": (n.get("summary") or "")[:120],
                "mastery": (n.get("mastery") or 0) if is_owner else 0,
                "kind": "knowledge",
            } for _, n in items[:limit]],
            "total": len(items),
        }
    finally:
        kg.close()


@router.get("/knowledge/stats")
async def get_stats(subject: str | None = Query(None, description="可选：只统计指定学科，如'数据结构'"),
                    user_id: LibraryContext = Depends(require_library_access("read"))):
    """学科分量聚合（学科侧栏 / 跨学科汇总行数据源，单一数据源 = 图谱 mastery）。

    不建独立进度表：
        - overall:     全局（或指定学科）聚合，含四档计数 + mastery_avg / completion_rate
        - by_subject:  按学科分组（subject=None 时返回；含「未分类」合成项）
    非所有者访问时（协作者 / 广场只读）保留学科列表与节点规模，但强制清零掌握度统计。
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        data = graph_middleware.compute_stats(kg, subject=subject or None)
        if ctx.role != "owner":
            return _sanitize_stats_payload(data)
        return data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取学习进度统计失败：{str(e)}")
    finally:
        kg.close()


# ══════════════════════════════════════════════════════════════════
#  知识图谱导出（合并 Markdown 下载）
# ══════════════════════════════════════════════════════════════════

@router.get("/knowledge/export")
async def export_knowledge(subject: str | None = Query(None, description="可选：只导出指定学科"),
                           user_id: LibraryContext = Depends(require_library_access("read"))):
    """
    导出知识图谱为合并的 Markdown 文件（供前端下载）。

    格式：
      # {学科名} 知识图谱
      > 导出时间 / 节点数 / 边数
      ## 节点列表（按难度排序）
      ### 节点名 (ID, 掌握度, 难度)
      节点 MD 正文…
      ## 依赖关系
      A → B (前置)
    """
    ctx = unwrap_library_ctx(user_id)
    kg = _open_kg(ctx)
    try:
        nodes = kg.nodes
        edges = kg.edges

        if subject:
            # 学科归属只能由 node_subject 从 tags 推导：nodes 表没有 subject 列，
            # 节点 dict 里也不存在 "subject" 键（旧实现用 n.get("subject") 过滤，恒空）
            nodes = [n for n in nodes if kg.node_subject(n) == subject]
            node_ids = {n["id"] for n in nodes}
            edges = [e for e in edges
                     if e["from_node"] in node_ids or e["to_node"] in node_ids]

        is_owner = ctx.role == "owner"
        if is_owner:
            nodes.sort(key=lambda n: (n.get("difficulty", 3), n.get("mastery", 0)))
        else:
            nodes.sort(key=lambda n: (n.get("difficulty", 3), n.get("name") or ""))

        lines: list[str] = []
        title = f"{subject} 知识图谱" if subject else "知识图谱导出"
        lines.append(f"# {title}")
        lines.append(f"> 导出时间：{__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}")
        lines.append(f"> 节点数：{len(nodes)} | 依赖关系：{len(edges)}")
        lines.append("")

        lines.append("## 节点列表")
        for n in nodes:
            mastery_val = (n.get("mastery", 0) or 0) if is_owner else 0
            mastery_label = {0: "未学", 1: "入门", 26: "熟悉", 51: "熟练", 76: "精通"}
            ml = next((v for k, v in sorted(mastery_label.items(), reverse=True)
                       if mastery_val >= k), "未学")
            lines.append(f"### {n['name']} (ID: {n['id']}, 掌握度: {mastery_val}/{ml}, "
                         f"难度: {n.get('difficulty', 3)})")
            if n.get("summary"):
                lines.append(f"> {n['summary']}")
            lines.append("")

            md_content = kg.node_content_text(n["id"]).strip()
            if md_content:
                if md_content.startswith("#"):
                    md_content = "\n".join(md_content.split("\n")[1:]).strip()
                lines.append(md_content)
            else:
                lines.append("（无内容）")
            lines.append("")

        prereq_edges = [e for e in edges if e.get("relation") == "prerequisite"]
        if prereq_edges:
            lines.append("## 依赖关系")
            for e in prereq_edges:
                from_name = next((n["name"] for n in nodes if n["id"] == e["from_node"]), e["from_node"])
                to_name = next((n["name"] for n in nodes if n["id"] == e["to_node"]), e["to_node"])
                lines.append(f"- {from_name} → {to_name} (前置)")
            lines.append("")

        content = "\n".join(lines)
        filename = f"{subject or 'knowledge'}-export.md"

        return StreamingResponse(
            iter([content.encode("utf-8")]),
            media_type="text/markdown; charset=utf-8",
            # 学科名是中文 → HTTP 头只能 latin-1，必须用 RFC 5987 的 filename* 百分号编码，
            # 否则 StreamingResponse 构造时就抛 UnicodeEncodeError（带学科导出 500）
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
        )
    finally:
        kg.close()


# ══════════════════════════════════════════════════════════════════
#  先修关系推断（P0-3：多准则无监督投票）
# ══════════════════════════════════════════════════════════════════

@router.post("/knowledge/prerequisite/infer")
async def infer_prerequisites_api(payload: dict = Body(...),
                                  user_id: LibraryContext = Depends(require_library_access("write"))):
    """
    推断学科内的先修关系（算法与准则说明见 core/prerequisite.py）。

    与「LLM 直接给 prerequisite 边」的区别：本接口的每条候选边都带**逐准则证据**，
    结果可复现、可解释、可量化（配套评测脚本 backend/scripts/eval_prerequisite.py）。

    请求体:
        subject:     必填，学科名（如"数据结构"）
        threshold:   可选，认定阈值，默认 0.30（越大越保守，直接控制召回/精度）
        max_parents: 可选，单节点最大入边数，默认 5
        apply:       可选，默认 false。true = 把候选写库（AI 权限护栏仍生效：
                     两端都是人类创建的节点之间的先修边会被跳过并记录原因）

    返回:
        {subject, node_count, candidate_count, candidates: [{from, to, from_name,
         to_name, score, votes}], applied?}
    """
    ctx = unwrap_library_ctx(user_id)
    subject = (payload.get("subject") or "").strip()
    if not subject:
        raise HTTPException(status_code=400, detail="缺少 subject 参数")

    kg = _open_kg(ctx)
    try:
        nodes = kg.get_nodes_by_subject(subject)
        if len(nodes) < 2:
            return {"subject": subject, "node_count": len(nodes),
                    "candidate_count": 0, "candidates": [],
                    "message": "该学科节点不足 2 个，无法推断先修关系"}

        edges = kg.get_edges_by_subject(subject)
        # C1 正文引用准则需要节点正文；走 KG 的带缓存读取，不要绕过它直读 MD
        content = {n["id"]: kg.get_node_content_preview(n["id"], max_lines=200, max_chars=4000)
                   for n in nodes}

        from app.core.kb.embedder import get_embedder  # 延迟导入：避免拖慢 API 启动
        embedder = get_embedder()

        candidates = infer_prerequisites(
            nodes, edges, content=content, embedder=embedder,
            threshold=float(payload.get("threshold", DEFAULT_THRESHOLD)),
            max_parents_per_node=int(payload.get("max_parents", DEFAULT_MAX_PARENTS)),
        )

        names = {n["id"]: n.get("name", "") for n in nodes}
        result = {
            "subject": subject,
            "node_count": len(nodes),
            "candidate_count": len(candidates),
            "candidates": [c.to_dict(names) for c in candidates],
        }
        if payload.get("apply"):
            result["applied"] = apply_candidates(kg, candidates)
        return result
    finally:
        kg.close()
