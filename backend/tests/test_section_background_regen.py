"""后台小节重写任务的生命周期（2026-11-20，TODO §2 P0 收尾）。

为什么专门测：`POST /knowledge/node/{id}/sections/generate` 原先在请求内 `await`
生成管线（30~120s）。客户端一断连（刷新 / 关页 / 切网络）FastAPI 就取消 handler
协程 —— 与建图同一条教训（TODO §11.3 实测：任务真的停在半路，不是"显示丢了"）。

现在它与 Agent 工具 `update_node_sections` 共用 `start_background_regeneration`：
`runtime.spawn` 保强引用 + per-(user,node) 去重 + `finally` 里 `notify`。
本文件锁的是**后台任务本身**的三条不变量（端点契约在 `test_api_node_sections.py`）：

1. 成功 / 异常 / 取消**都**发 `graph_updated`（漏一条，前端就永远停在"生成中"）；
2. 无论哪条路径，`_INFLIGHT` 都释放（否则该节点此后永远 409，只能重启服务）；
3. `force` 透传到管线（端点的 `{"force": true}` 语义不能被后台化吃掉）。
"""
import asyncio

import pytest

from app.core.kb import section_generator as sg


@pytest.fixture(autouse=True)
def _clear_inflight():
    sg._INFLIGHT.clear()
    yield
    sg._INFLIGHT.clear()


@pytest.fixture
def sent(monkeypatch):
    """截获通知：`_run_regeneration` 内部是函数级 `from ... import notify`，故 patch 源头。"""
    calls = []

    def fake_notify(user_id, event_type, data=None, **kw):
        calls.append({"user_id": user_id, "type": event_type, "data": data or {}})

    monkeypatch.setattr("app.core.event_bus.notify", fake_notify)
    return calls


def _patch_generate(monkeypatch, fn):
    """替换 `SectionGenerator.generate`（后台任务体里按类名构造，patch 类方法即可）。"""
    monkeypatch.setattr(sg.SectionGenerator, "generate", fn)


def _patch_kg(monkeypatch):
    """把后台任务体自建的 KnowledgeGraph 换成鸭子类型（不碰真库）。"""
    class _FakeKG:
        closed = False

        def __init__(self, user_id=None, **kw):
            self.user_id = user_id

        def close(self):
            _FakeKG.closed = True

        # 后台任务体只调 flush(user_id, kg)，而 node_indexer 会自己读节点；
        # 这里给 flush 打桩（见 _patch_flush），KG 只需能构造/关闭。
    monkeypatch.setattr("app.core.knowledge_graph.KnowledgeGraph", _FakeKG)
    return _FakeKG


@pytest.fixture
def flushed(monkeypatch):
    calls = []

    async def fake_flush(user_id, kg=None):
        calls.append(user_id)
        return 0

    monkeypatch.setattr("app.core.rag.node_indexer.flush", fake_flush)
    return calls


def test_success_notifies_and_releases_lock(monkeypatch, sent, flushed):
    async def ok(self, kg, node_id, **kw):
        return {"status": "ok", "created": [{"id": "s01"}], "failed": [], "message": "done"}

    _patch_generate(monkeypatch, ok)
    _patch_kg(monkeypatch)

    asyncio.run(sg._run_regeneration(7, "bt", replace=False, append=False, instruction=""))

    assert len(sent) == 1, "结束后必须恰好发一条通知（多投会让前端重复刷新）"
    assert sent[0]["user_id"] == 7 and sent[0]["type"] == "graph_updated"
    assert sent[0]["data"]["node_id"] == "bt"
    assert flushed == [7], "小节正文变了 → 必须重索引（否则按需检索仍是旧内容）"
    assert (7, "bt") not in sg._INFLIGHT


def test_exception_notifies_and_releases_lock(monkeypatch, sent, flushed):
    """管线抛异常：通知照发、锁照放（否则该节点此后永远 409）。"""
    async def boom(self, kg, node_id, **kw):
        raise RuntimeError("LLM 挂了")

    _patch_generate(monkeypatch, boom)
    _patch_kg(monkeypatch)

    asyncio.run(sg._run_regeneration(7, "bt", replace=True, append=False, instruction=""))

    assert len(sent) == 1 and sent[0]["data"]["node_id"] == "bt"
    assert (7, "bt") not in sg._INFLIGHT


def test_cancel_notifies_and_releases_lock(monkeypatch, sent, flushed):
    """服务关停 / 取消：`CancelledError` 属 BaseException，`except Exception` 捕不到 ——
    只能靠 finally。前端若收不到这条，就会永远停在"生成中"。"""
    started = asyncio.Event()

    async def blocking(self, kg, node_id, **kw):
        started.set()
        await asyncio.sleep(3600)

    _patch_generate(monkeypatch, blocking)
    _patch_kg(monkeypatch)

    async def scenario():
        task = asyncio.create_task(
            sg._run_regeneration(9, "bt", replace=False, append=False, instruction=""))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert len(sent) == 1, "取消也要通知，否则前端停在生成中"
    assert (9, "bt") not in sg._INFLIGHT


def test_force_reaches_the_pipeline(monkeypatch, sent, flushed):
    """`force=True`（端点的"覆盖已生成小节再生成"）必须原样透传 ——
    后台化若把它吞了，语义就悄悄退化成"已有 manifest 则 skipped"。"""
    seen = {}

    async def spy(self, kg, node_id, **kw):
        seen.update(kw)
        return {"status": "skipped", "created": [], "failed": [], "message": ""}

    _patch_generate(monkeypatch, spy)
    _patch_kg(monkeypatch)

    asyncio.run(sg._run_regeneration(7, "bt", replace=False, append=False,
                                     instruction="", force=True))

    assert seen.get("force") is True


def test_start_is_deduped_per_node_and_user(monkeypatch, sent, flushed):
    """同一个 (user, node) 只允许一个任务在跑；不同用户/节点互不阻塞。"""
    async def blocking(self, kg, node_id, **kw):
        await asyncio.Event().wait()        # 永不返回，占住去重位

    _patch_generate(monkeypatch, blocking)
    _patch_kg(monkeypatch)

    async def scenario():
        # 直接调起任务体不入队会更简单：这里验的是 `_INFLIGHT` 的占位语义
        sg._INFLIGHT.add((7, "bt"))
        assert sg.start_background_regeneration(7, "bt") is False, "同节点必须拒绝重复触发"
        assert sg.start_background_regeneration(8, "bt") is True, "不同用户互不阻塞"
        assert sg.start_background_regeneration(7, "other") is True, "不同节点互不阻塞"
        for task in list(__import__("app.core.runtime", fromlist=["_bg_tasks"])._bg_tasks):
            task.cancel()

    asyncio.run(scenario())
    sg._INFLIGHT.clear()


def test_start_uses_runtime_spawn(monkeypatch, sent, flushed):
    """必须走 `runtime.spawn`（保强引用）：裸 create_task 的返回值没人持有 → 可能被 GC
    → finally 不执行 → `_INFLIGHT` 永不放、通知永不发。"""
    from app.core import runtime

    async def ok(self, kg, node_id, **kw):
        return {"status": "ok", "created": [], "failed": [], "message": ""}

    _patch_generate(monkeypatch, ok)
    _patch_kg(monkeypatch)

    async def scenario():
        before = runtime.pending_bg_tasks()
        assert sg.start_background_regeneration(11, "bt", force=True) is True
        assert runtime.pending_bg_tasks() == before + 1, "必须由 runtime.spawn 持强引用"
        while runtime.pending_bg_tasks() > before:
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert (11, "bt") not in sg._INFLIGHT
    assert len(sent) == 1
