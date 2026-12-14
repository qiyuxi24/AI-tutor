"""
事件总线（Event Hub）

职责：进程内异步事件的发布-订阅，支持 per-user 路由。

事件类型注册表：
  - text_delta    — AI 文本增量（兼容旧 "token"）
  - thinking      — AI 思考过程（MiniMax `reasoning_details` / DeepSeek `reasoning_content`）
  - tool_start    — 工具开始执行 {tool, args_head}
  - tool_result   — 工具执行完毕 {tool, ok, summary, duration_ms}
  - agent_start   — Agent 循环开始 {max_rounds}
  - agent_done    — Agent 循环结束 {rounds, total_llm_calls}
  - graph_updated — 知识图谱数据变更（向后兼容）
  - quiz_ready    — 对话内出题完成 {ok, questions, node_id, subject}（后台异步）
  - kb_updated    — 知识库变更完成 {node_id, filename}（后台异步）
  - import_progress — 视频课程导入进度 {task_id, stage, index?, total?}（**瞬态**，不落库）
  - node_lock_changed — 协作者节点编辑锁变更 {library_id, node_id, locked, ...}（**瞬态**，不落库）
  - im_message_created — IM 新消息推送（**瞬态**，persist=False）
  - im_message_recalled — IM 消息撤回推送（**瞬态**，persist=False）
  - im_conversation_updated — IM 会话变更/已读同步推送（**瞬态**，persist=False）
  - im_friend_event — IM 好友申请与好友变更推送（**瞬态**，persist=False）
  - error         — 后端错误 {code, message, module, detail}

路由模式（A2-1b 起：隐式语义拆成两个**显式**函数）：
  - broadcast(type, data=None)   → 显式全局：全局队列 + 每个已存在的订阅队列各一份
  - notify(user_id, type, data)  → 定向：只投该用户的每一条订阅队列（多端 fan-out）
  - subscribe(user_id=None)      → user_id 存在时只收自己的事件 + 全局事件
  - subscribe()                  → 全局队列（兼容旧 /knowledge/events 端点）

⚠️ 为什么取消 `publish(type, data, user_id=None)`（A2-1b）：同一个**可选参数**兼职了
  两种完全不同的路由 —— 不带 = 广播给所有人，带上 = 只给这一个人。调用点少写一个
  关键字，语义就从"发给一个人"静默变成"发给所有人"，且代码读起来完全一样。
  拆成 `broadcast` / `notify` 后路由意图写在函数名上，也不可能"忘传"。

不依赖任何外部中间件，同一进程内 asyncio.Queue 通信。
"""

import asyncio
import json
import logging
import threading
import time
from typing import AsyncGenerator, Optional

from app.core import notices

logger = logging.getLogger("ai-tutor")

# ── 事件类型常量 ──

TEXT_DELTA = "text_delta"
THINKING = "thinking"
TOOL_START = "tool_start"
TOOL_RESULT = "tool_result"
AGENT_START = "agent_start"
AGENT_DONE = "agent_done"
GRAPH_UPDATED = "graph_updated"
QUIZ_READY = "quiz_ready"   # 对话内出题完成（后台异步，约 40s 后到达，见 quiz/chat_quiz.py）
KB_UPDATED = "kb_updated"   # 知识库变更完成（后台异步：视频课程导入等分钟级任务）
IMPORT_PROGRESS = "import_progress"  # 视频课程导入进度（瞬态：值只对"正在看的人"有意义）
NODE_LOCK_CHANGED = "node_lock_changed"  # 协作者节点编辑锁变更（瞬态，persist=False）
IM_MESSAGE_CREATED = "im_message_created"            # IM 新消息（瞬态，persist=False）
IM_MESSAGE_RECALLED = "im_message_recalled"          # IM 消息撤回（瞬态，persist=False）
IM_CONVERSATION_UPDATED = "im_conversation_updated"  # IM 会话状态变更/已读同步（瞬态，persist=False）
IM_FRIEND_EVENT = "im_friend_event"                  # IM 好友申请/成友/删友（瞬态，persist=False）
ERROR = "error"

# 向后兼容：旧 "token" 事件 → text_delta
TOKEN = "token"

# ── 全局状态 ──

# 全局事件队列（兼容旧 subscribe() 无参数调用 + 广播事件）
_global_queue: "Optional[asyncio.Queue]" = None

# per-user 队列集合 {user_id → {Queue, ...}}（惰性创建）
# **每端一条**：同一账户可在多端登录，各端建立各自的 SSE 长连接；通知必须
# 各投一份（fan-out），否则事件被先醒的一端抢走、另一端永远收不到。
_user_queues: dict[int, set["asyncio.Queue"]] = {}

# 与 _user_queues 配对的注册顺序（用于超出每用户订阅上限时淘汰最旧队列，同时保持 _user_queues[uid] 为 set）
_user_queue_order: dict[int, list["asyncio.Queue"]] = {}

# 标记由 subscribe() 创建的长连接队列，淘汰时注入哨兵使其优雅断开并释放 _active_subs
_subscriber_queues: set["asyncio.Queue"] = set()
_EVICTED_SENTINEL = object()

# 队列与订阅者有界保护（im-core 加固：防止慢消费者 OOM 或连接泄露）
USER_QUEUE_MAXSIZE = 256
MAX_SUBSCRIBERS_PER_USER = 8

# 跨线程状态锁：同步线程池路由调 notify()/broadcast() 时与主 loop 并发增删订阅队列，
# 持锁仅做内存集合读写与快照，绝不在锁内调用 call_soon_threadsafe。
_state_lock = threading.Lock()

# 事件循环引用（保证同步上下文也能安全 enqueue）
_loop: asyncio.AbstractEventLoop | None = None

# 用户队列 TTL（秒）：空闲超时自动清理，避免内存泄漏
_USER_QUEUE_TTL = 300  # 5 分钟
_user_queue_last_access: dict[int, float] = {}

# 每个用户当前的活跃订阅者数量（长连接 /knowledge/events）。
# 有活跃订阅者的队列**不允许**被 TTL 清理 —— 见 _cleanup_stale_queues。
_active_subs: dict[int, int] = {}

# SSE 保活间隔（秒）：空闲连接每隔这么久发一行注释帧。
# **必须小于反代的读超时**（nginx.conf 的 proxy_read_timeout 300s），否则空闲连接
# 会被反代静默掐断；同时应显著小于 _USER_QUEUE_TTL，避免"连接还活着但队列被判空闲"。
SSE_HEARTBEAT_SECONDS = 15.0


def _put_drop_oldest(q: "asyncio.Queue", item: object) -> None:
    """向有界队列写入事件；若满则丢弃最旧帧再入队，避免慢消费者 OOM 或抛 QueueFull。"""
    while q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            break
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        pass


def _evict_in_loop(q: "asyncio.Queue") -> None:
    """清空被淘汰队列中的全部积压帧并写入哨兵，使慢消费者立即退出而非耗尽 256 帧旧数据。"""
    while True:
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            break
    try:
        q.put_nowait(_EVICTED_SENTINEL)
    except asyncio.QueueFull:
        pass


def _evict_queue(q: "asyncio.Queue") -> None:
    """通知被淘汰的 subscribe() 长连接立即退出。"""
    loop = _ensure_loop()
    if loop is not None:
        loop.call_soon_threadsafe(_evict_in_loop, q)
    else:
        _evict_in_loop(q)


def _get_global_queue() -> asyncio.Queue:
    """获取或创建全局事件队列（惰性初始化，有界防 OOM）。"""
    global _global_queue
    if _global_queue is None:
        _global_queue = asyncio.Queue(maxsize=USER_QUEUE_MAXSIZE)
    return _global_queue


def _new_user_queue(user_id: int, *, is_subscriber: bool = False) -> asyncio.Queue:
    """为一个**订阅者**创建有界独立队列并登记（fan-out：每端一份；超出上限淘汰最旧队列）。"""
    evicted_subscribers: list[asyncio.Queue] = []
    with _state_lock:
        qs = _user_queues.setdefault(user_id, set())
        order = _user_queue_order.setdefault(user_id, [])
        # 与 _user_queues 同步（兼容测试直接 `_user_queues.clear()`）
        order[:] = [existing for existing in order if existing in qs]
        while len(qs) >= MAX_SUBSCRIBERS_PER_USER:
            if order:
                oldest = order.pop(0)
                qs.discard(oldest)
            else:
                oldest = qs.pop()
            if oldest in _subscriber_queues:
                evicted_subscribers.append(oldest)

        q: asyncio.Queue = asyncio.Queue(maxsize=USER_QUEUE_MAXSIZE)
        qs.add(q)
        order.append(q)
        if is_subscriber:
            _subscriber_queues.add(q)
        _user_queue_last_access[user_id] = time.monotonic()
        _cleanup_stale_queues_locked()

    for evicted in evicted_subscribers:
        _evict_queue(evicted)
    return q


def _drop_user_queue(user_id: int, q: "asyncio.Queue") -> None:
    """订阅者断开：只摘掉自己的队列；该用户已无队列时删除条目。"""
    with _state_lock:
        qs = _user_queues.get(user_id)
        if qs is not None:
            qs.discard(q)
            if not qs:
                _user_queues.pop(user_id, None)
        order = _user_queue_order.get(user_id)
        if order is not None:
            try:
                order.remove(q)
            except ValueError:
                pass
            if not order or user_id not in _user_queues:
                _user_queue_order.pop(user_id, None)
        _subscriber_queues.discard(q)
        _user_queue_last_access[user_id] = time.monotonic()


def _cleanup_stale_queues_locked():
    """调用方需已持有 `_state_lock`。"""
    now = time.monotonic()
    stale = [uid for uid, t in _user_queue_last_access.items()
             if now - t > _USER_QUEUE_TTL and not _active_subs.get(uid)]
    for uid in stale:
        _user_queues.pop(uid, None)
        _user_queue_order.pop(uid, None)
        _user_queue_last_access.pop(uid, None)


def _cleanup_stale_queues():
    """
    清理超时未访问的用户队列，避免内存泄漏。

    ⚠️ 跳过仍有活跃订阅者的用户。长连接 /knowledge/events 只在**建立时**登记一次，
    之后不再刷新访问时间；若不跳过，连接空闲超过 TTL 后整组队列会被清掉，
    而订阅者仍在 await 那个已被移除的队列对象 —— 从此再也收不到 per-user 事件
    （notify 查不到队列就无处可投：留库待补拉，见 core/notices.py）。
    """
    with _state_lock:
        _cleanup_stale_queues_locked()


def _ensure_loop() -> "asyncio.AbstractEventLoop | None":
    """
    获取当前可用的循环引用，用于跨线程安全投递事件。

    策略：
    1. 已保存的 loop 且未关闭 → 直接返回（线程池场景复用主线程 loop）
    2. 当前线程有运行中 loop → 保存并返回（首次从 async 上下文调用）
    3. 都不可用 → 返回 None（投递方跳过推送，不创建幽灵 loop）

    旧实现的致命缺陷：线程池上下文中 get_running_loop() 抛 RuntimeError →
    new_event_loop() 创建一个无人运行的幽灵 loop → call_soon_threadsafe
    调度到幽灵 loop 上，消费者永远收不到事件。改为返回 None 让投递方
    放弃推送，杜绝幽灵 loop。
    """
    global _loop
    if _loop is not None and not _loop.is_closed():
        return _loop
    _loop = None
    try:
        _loop = asyncio.get_running_loop()
    except RuntimeError:
        pass
    return _loop


def get_user_queue(user_id: int) -> asyncio.Queue:
    """为调用方创建一个该用户的事件队列（**每次调用都是新队列**，已登记进 fan-out 集合）。

    用途：调用方想预先挂一个消费者，或测试里直接观察投递。
    ⚠️ 旧语义"同用户返回同一实例"已随多端 fan-out 废弃 —— 共享一条队列会让
    两端互相抢事件（见 `_new_user_queue`）。
    """
    return _new_user_queue(user_id)


# ── 公开 API ──

def _build_event(event_type: str, data: dict | None) -> dict:
    event: dict = {"type": event_type}
    if data:
        event.update(data)
    return event


def broadcast(event_type: str, data: dict | None = None) -> None:
    """
    显式**全局广播**：全局队列 + 每个已存在的订阅队列**各投一份**（不是"投一份进池子
    让人抢"，那样只有一个订阅者能收到）。未订阅的用户没有队列 → 收不到（惰性创建）。

    ⚠️ 请求内事件禁止走本函数（见 `notify` 的说明 C 段）。

    用法：
        broadcast(GRAPH_UPDATED, {"node_id": "recursion"})
    """
    event = _build_event(event_type, data)
    loop = _ensure_loop()
    if loop is None:
        logger.debug(f"broadcast({event_type}): 无可用事件循环，事件已丢弃")
        return
    loop.call_soon_threadsafe(_put_drop_oldest, _get_global_queue(), event)
    with _state_lock:
        targets = [q for qs in _user_queues.values() for q in qs]
    for q in targets:
        loop.call_soon_threadsafe(_put_drop_oldest, q, event)


def notify(user_id: int, event_type: str, data: dict | None = None, *,
           db_dir=None, persist: bool = True) -> None:
    """
    **定向通知**：只投该用户的每一条订阅队列（fan-out：多端各一份）。

    服务对象 = "与具体请求无关的通知类事件"：
      - GRAPH_UPDATED（图谱变更）      - QUIZ_READY（对话内出题完成，约 40s 后异步到达）
      - ERROR（后端错误）              - IMPORT_PROGRESS（导入进度，见 persist=False）

    A2-3：**先落库再推**（`core/notices.py`）。推送是尽力而为 —— 该用户一条订阅都没有
    就无处可投；落库才是"不丢"的保证，客户端重连后经
    `GET /knowledge/notices/pending` 补拉。投递成功的那条立刻标记已投递，
    使"实时推送"与"重连补拉"互斥（否则同一张题卡会渲染两遍）。

    ⚠️ 请求内事件禁止走本函数：AGENT_START / THINKING / TOOL_START / TOOL_RESULT /
      TEXT_DELTA / AGENT_DONE 属于"某次请求的流"，必须走 `AgentEventEmitter(queue=...)`
      的**本请求私有队列**（见 core/agent/events.py）。
      为什么：per-user 广播队列有**两个消费者** —— 对话流(chat_service) 与常驻长连接
      (/knowledge/events)。若请求内事件也丢进这条队列，常驻长连接会把 TEXT_DELTA 整段
      抢走并丢弃（它只认 graph_updated/quiz_ready）→ 对话侧拿到空流 → 前端 onDone('')
      → 用户侧"对话没有反应"（后端 agent_runs 里却是完整的）。回归测试见
      tests/test_event_bus.py::test_chat_stream_not_starved_by_long_lived_subscriber。

    参数:
        user_id:    收件人（必填 —— "发给谁"不再是可省略的默认值）
        event_type: 事件类型（见模块顶部常量）
        data:       可选附加数据
        db_dir:     覆盖落库目录（测试注入 tmp_path 用，与 `store.save_run` 同约定）
        persist:    False = **瞬态**，只推给当前在线的订阅者，不落库。
                    仅用于"晚到就没意义"的中间态（导入进度）：把它落库，
                    用户下次重连会补拉到一串过期步骤，反而显示成"卡在第 3 步"。
                    **终态**（kb_updated / error）必须 persist=True —— 那才是
                    "人不在也要知道结果"的数据。

    用法：
        notify(1, QUIZ_READY, {"ok": True, "questions": []})
        notify(1, IMPORT_PROGRESS, {"stage": "transcribe"}, persist=False)
    """
    event = _build_event(event_type, data)
    notice_id = notices.record(user_id, event_type, data, db_dir=db_dir) if persist else None

    with _state_lock:
        targets = list(_user_queues.get(user_id) or ())
    if not targets:
        # 没有订阅者 = 无处可投：留库待补拉（这正是本节存在的理由）
        logger.debug(f"notify({event_type}): user {user_id} 未订阅 → 留待补拉（id={notice_id}）")
        return
    loop = _ensure_loop()
    if loop is None:
        logger.debug(f"notify({event_type}): 无可用事件循环 → 留待补拉（id={notice_id}）")
        return

    for q in targets:
        loop.call_soon_threadsafe(_put_drop_oldest, q, event)
    notices.mark_delivered(notice_id, db_dir=db_dir)


async def subscribe(
    user_id: Optional[int] = None,
    heartbeat_seconds: Optional[float] = None,
) -> AsyncGenerator[str, None]:
    """
    SSE 订阅生成器。

    参数:
        user_id: 传入时订阅该用户专属队列（只收自己的事件 + 全局事件）；
                 不传时订阅全局队列（兼容旧 /knowledge/events 端点）。
        heartbeat_seconds: 空闲多久发一次保活注释帧。默认取 `SSE_HEARTBEAT_SECONDS`。

    用法:
        # 旧端点兼容
        return StreamingResponse(subscribe(), media_type="text/event-stream")

        # 新端点：按用户路由
        return StreamingResponse(subscribe(user_id=current_user.id),
                                 media_type="text/event-stream")

    ⚠️ 为什么要保活（2026-11-04 修）：此前这里是裸 `await q.get()`，**空闲连接一句话
       都不发**。而 nginx.conf 是 `proxy_read_timeout 300s` —— 一个没有任何事件的长连接
       会在第 300 秒被反代直接掐断，前端 EventSource 表现为"莫名掉线"，国产 ROM 后台
       更容易触发。保活帧必须是 SSE **注释行**（以 `:` 开头），不带 `data:` 前缀，
       这样 EventSource 会自动忽略、不会触发 onmessage，也不会被当成业务事件。
       间隔取 15s：远小于 300s，也小于 `_USER_QUEUE_TTL`，同时不至于太吵。
    """
    interval = SSE_HEARTBEAT_SECONDS if heartbeat_seconds is None else heartbeat_seconds
    # 立即捕获当前运行的事件循环，避免同步线程池路由（如 IM 发消息）在首条连接建立后找不到 loop
    _ensure_loop()

    async def _next_frame(q: "asyncio.Queue") -> Optional[str]:
        """等一条事件；超时则返回保活帧；收到淘汰哨兵返回 None 结束流。"""
        try:
            event_data = await asyncio.wait_for(q.get(), timeout=interval)
        except asyncio.TimeoutError:
            # 注释帧：EventSource 静默忽略
            return ": keepalive\n\n"
        if event_data is _EVICTED_SENTINEL:
            return None
        return f"data: {json.dumps(event_data, ensure_ascii=False)}\n\n"

    if user_id is not None:
        # 用户专属模式：**本订阅者一条独立队列**（多端各收一份，互不抢事件）
        q = _new_user_queue(user_id, is_subscriber=True)
        with _state_lock:
            _active_subs[user_id] = _active_subs.get(user_id, 0) + 1
        try:
            while True:
                frame = await _next_frame(q)
                if frame is None:
                    break
                yield frame
        finally:
            # 断开时摘掉自己的队列并释放计数（该用户仍有别的订阅者则保留条目）
            _drop_user_queue(user_id, q)
            with _state_lock:
                left = _active_subs.get(user_id, 1) - 1
                if left > 0:
                    _active_subs[user_id] = left
                else:
                    _active_subs.pop(user_id, None)
    else:
        # 全局模式（兼容旧端点）
        q = _get_global_queue()
        while True:
            frame = await _next_frame(q)
            if frame is None:
                break
            yield frame
