"""
对话接口路由模块

与 services/chat_service.py 配合，处理前端发来的对话请求。
所有接口需要 JWT 认证，按用户隔离对话数据。

统一 SSE 流架构（方案 B，2026-09-07）：
  /chat        — 传统一次性回复（兼容旧版）
  /chat/stream — 统一 SSE 流，agent_loop 为主答案生成器；循环内事件经
                 run_agent_loop 的请求私有队列投递，由 chat_service 消费转发 SSE，
                 **不经 event_bus**（见 services/chat_service.py 模块 docstring）
"""
import json
import asyncio
from typing import Optional
from fastapi import APIRouter, Header, Request, Depends
from fastapi.responses import StreamingResponse, JSONResponse
from app.models.schemas import ChatRequest, ChatResponse
from app.core.auth import get_current_user
from app.core.keyed_lock import keyed_lock
from app.core.library_store import library_store
from app.core.rag_scope import normalize_library_id, resolve_rag_scope
from app.core.rate_limiter import chat_rate_limiter
from app.services.chat_service import process_message, process_message_stream

router = APIRouter()


def _build_kb_context(request: ChatRequest) -> dict | None:
    """
    构造本次对话的知识库**检索范围**（RagContext.kb）——只表达范围，不表达开关。

    - 前端选定了范围 → 只在该批文件里检索（node_ids 由 KbRagSource 展开目录）
    - 未选定 → 返回 None = 不限范围，检索该用户全部上传资料

    本函数返回什么**都不会**影响"知识库源是否参与"：那是源自证的事
    （`KbRagSource.should_query` 查"有没有已索引资料"）。曾经这里返回 None 就等于
    静默关掉整个知识库源 —— 一个漏传的业务参数不该有这种权力。

    注意同一个 `kb_node_ids` 在 `chat_service` 里被**消费两次**（有意的）：一次收窄
    检索范围，一次整篇注入（用户点名了就别再挑片段）。
    """
    if not request.kb_node_ids:
        return None
    return {
        "node_ids": request.kb_node_ids,
        "name": request.kb_node_name or "我的知识库",
    }


def _check_chat_rate_limit(request: Request, user_id: int | None) -> JSONResponse | None:
    """检查聊天接口频率限制，超限返回 429。

    限流维度是**用户**不是 IP：校园网 / 公司 NAT 下多个用户共用同一个出口 IP，
    按 IP 计数会让 A 的多话把 B 顶成 429（真实部署必然踩到）。`user_id` 由
    `Depends(get_current_user)` 在进入函数体前解析好，这里直接用；拿不到时
    （正常不会）退回 IP，保证不因参数缺失而放行或崩溃。
    """
    key = f"u:{user_id}" if user_id is not None else (
        request.client.host if request.client else "unknown"
    )
    if not chat_rate_limiter.is_allowed(key):
        retry_after = chat_rate_limiter.get_retry_after(key)
        return JSONResponse(
            status_code=429,
            content={"detail": f"请求过于频繁，请 {retry_after} 秒后重试"},
            headers={"Retry-After": str(retry_after)},
        )
    return None


def _conv_lock_key(user_id: int, conv_id: str | None) -> str:
    """同一用户同一对话的串行键（多端同时追问同一对话 → 排队）。

    无 conv_id（老前端 / 非对话场景）→ 空串 = **不加锁**，保持原有并发行为。
    """
    return f"{user_id}:{conv_id}" if conv_id else ""


@router.post("/chat", response_model=ChatResponse)
async def handle_chat(
    request: ChatRequest,
    raw_request: Request,
    x_library_id: Optional[str] = Header(default=None, alias="X-Library-Id"),
    user_id: int = Depends(get_current_user),
):
    """
    处理对话请求（一次性回复，兼容旧版前端）

    多端串行：同一用户同一对话的回合排队执行（见 `core/keyed_lock`）。
    """
    rate_limit_resp = _check_chat_rate_limit(raw_request, user_id)
    if rate_limit_resp:
        return rate_limit_resp

    effective_lib = normalize_library_id(request.library_id, x_library_id)
    scope = (
        resolve_rag_scope(
            actor_id=user_id,
            library_id=effective_lib,
            cross_library=request.cross_library,
            store=library_store,
        )
        if (effective_lib is not None or request.cross_library)
        else None
    )

    kb = _build_kb_context(request)
    async with keyed_lock(_conv_lock_key(user_id, request.conv_id)):
        extra = {"scope": scope} if scope is not None else {}
        reply, graph_analysis = await process_message(
            user_id=user_id,
            messages=request.messages,
            current_node=request.current_node,
            kb=kb,
            context_node_ids=request.context_node_ids,
            conv_id=request.conv_id,
            **extra,
        )
    return ChatResponse(reply=reply, graph_analysis=graph_analysis)


@router.post("/chat/stream")
async def handle_chat_stream(
    request: ChatRequest,
    raw_request: Request,
    x_library_id: Optional[str] = Header(default=None, alias="X-Library-Id"),
    user_id: int = Depends(get_current_user),
):
    """
    统一流式对话端点（方案 B）

    多端串行：锁包住**整个回合**的产出（含全部 SSE 事件），所以第二端要等第一端
    跑完才开始推流 —— 等待期间前端没有任何输出，这是"按对象串行"的既定代价。
    """
    rate_limit_resp = _check_chat_rate_limit(raw_request, user_id)
    if rate_limit_resp:
        return rate_limit_resp

    # 必须在返回 StreamingResponse 之前同步校验库权限（确保 403/404 作为正常 HTTP 状态返回）
    effective_lib = normalize_library_id(request.library_id, x_library_id)
    scope = (
        resolve_rag_scope(
            actor_id=user_id,
            library_id=effective_lib,
            cross_library=request.cross_library,
            store=library_store,
        )
        if (effective_lib is not None or request.cross_library)
        else None
    )

    async def event_stream():
        kb = _build_kb_context(request)
        extra = {"scope": scope} if scope is not None else {}

        async with keyed_lock(_conv_lock_key(user_id, request.conv_id)):
            async for sse_chunk in process_message_stream(
                messages=request.messages,
                user_id=user_id,
                current_node=request.current_node,
                kb=kb,
                context_node_ids=request.context_node_ids,
                conv_id=request.conv_id,
                **extra,
            ):
                yield sse_chunk

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )
