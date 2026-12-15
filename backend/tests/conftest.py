"""
pytest 全局配置：路径设置与共享 fixtures。

设计：
- 让 `import app.*` 在 pytest 下可用（无论从哪个目录启动 pytest）
- 单元测试不依赖真实网络/LLM：所有涉及 embedding / LLM 的路径均在测试内 mock
- 测试不得污染开发库：用量记账 / 待投递通知默认落 `backend/app/data/agent_runs/`，
  见 _isolate_usage_db / _isolate_notices_db
- 测试不得**依赖**开发库：认证查 users 表也必须隔离（2026-11-18，见 _isolate_users_db）——
  否则在"没有 data/"的交付包里会整片变红
"""
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


@pytest.fixture(autouse=True)
def _isolate_usage_db(monkeypatch):
    """用量记账默认落开发库（backend/app/data/agent_runs/agent_runs.db）→ 测试里必须显式传 db_dir。

    假响应同样带 prompt_tokens，不隔离的话跑一次全量测试就往开发库塞几十行假数据。
    这里让"不传 db_dir"的记账直接抛错 —— `usage.record` 内部会吞掉只打 warning，
    所以被测逻辑不受影响；直连记账的测试（test_llm_usage.py）显式传 tmp_path，照常可写。
    """
    from app.core.llm import usage as usage_mod
    real_connect = usage_mod._connect

    def guarded(db_dir=None):
        if db_dir is None:
            raise RuntimeError("测试隔离：llm_usage 只接受显式 db_dir 写入")
        return real_connect(db_dir)

    monkeypatch.setattr(usage_mod, "_connect", guarded)


@pytest.fixture(autouse=True)
def _isolate_rag_index(tmp_path, monkeypatch):
    """图谱 RAG 索引（P0-1 起写路径会"建完即入索引"）在测试里必须隔离。

    `KnowledgeGraph` 的写出口现在会登记 dirty，端点/服务再调
    `rag_manager.index_node`（全局单例，data_dir 默认仓库 `data/rag`）——
    不隔离的话，跑一次测试就会往真实索引库写文档，并触发**真实嵌入网络调用**
    （与 `_isolate_usage_db` / `_isolate_notices_db` 同一动机）。

    注意只替换**全局实例**并把 `_embed` 挂成**实例属性**：
    直接 patch `RagManager._embed` 会打穿 `test_embed_texts` 对类方法的断言
    （那里要求在自建 manager 上验证 `_embed` 是薄委托）。
    """
    from app.core.rag import manager as rag_mod

    fresh = rag_mod.RagManager(data_dir=tmp_path / "rag")

    async def _no_embed(texts):        # 隔离网络：嵌入腿判失败，只验证索引是否被写
        return []

    fresh._embed = _no_embed           # 实例级（类级会打穿自建 manager 的用例）
    monkeypatch.setattr(rag_mod, "rag_manager", fresh)


@pytest.fixture(autouse=True)
def _isolate_conversations_db(tmp_path, monkeypatch):
    """对话库（P0-1 起由 `chat_service` 在回合结束时写）必须隔离。

    默认落 `DATA_ROOT/conversations/conversations.db` = 真实开发库；不隔离的话
    跑一次测试就往里写一堆假对话（与 `_isolate_usage_db` / `_isolate_notices_db`
    同一动机）。显式传 `data_dir=tmp_path` 的用例（test_conversation_store）不受影响。

    ⚠️ 替换的是 `ConversationStore` 的**默认 data_dir**，不是 `storage.conversations_dir()`
    本身 —— 后者被 `test_storage_paths.py` 用来断言"单根布局"，改它会误伤真值校验。
    """
    from app.core.conversation_store import ConversationStore

    real_init = ConversationStore.__init__

    def isolated_init(self, user_id, data_dir=None):
        real_init(self, user_id, data_dir or tmp_path / "conversations")

    monkeypatch.setattr(ConversationStore, "__init__", isolated_init)


@pytest.fixture(autouse=True)
def _isolate_im_store(tmp_path, monkeypatch):
    """IM 存储（DATA_ROOT/im/im.db + files/）在测试里必须隔离，绝不污染真实 data/im/。

    替换的是 `ImStore` 默认 im_dir 与模块单例 `im_store._im_dir`，不修改 `storage.im_dir()`
    本身 —— 后者被 `test_storage_paths.py` 用来断言单根布局。
    """
    from app.core.im import store as im_store_mod

    fresh_im_dir = tmp_path / "im"
    real_init = im_store_mod.ImStore.__init__

    def isolated_init(self, im_dir=None, knowledge_dir=None, library_store=None):
        real_init(
            self,
            im_dir=im_dir if im_dir is not None else fresh_im_dir,
            knowledge_dir=knowledge_dir,
            library_store=library_store,
        )

    monkeypatch.setattr(im_store_mod.ImStore, "__init__", isolated_init)
    monkeypatch.setattr(im_store_mod.im_store, "_im_dir", fresh_im_dir)


@pytest.fixture(autouse=True)
def _isolate_notices_db(monkeypatch):
    """待投递通知（A2-3）与用量同库同根：不隔离就会往开发库塞测试通知。

    与 _isolate_usage_db 同一手法，但抛的是 `sqlite3.OperationalError` ——
    `notices.record` / `mark_delivered` / `take_pending` 都以 `except sqlite3.Error`
    兜底（推送主流程不受影响，只是没落库）；直连通知存储的测试显式传 tmp_path 照常可写。
    """
    import sqlite3

    from app.core import notices as notices_mod
    real_connect = notices_mod._connect

    def guarded(db_dir=None):
        if db_dir is None:
            raise sqlite3.OperationalError("测试隔离：pending_notices 只接受显式 db_dir 写入")
        return real_connect(db_dir)

    monkeypatch.setattr(notices_mod, "_connect", guarded)


@pytest.fixture(autouse=True)
def _isolate_users_db(tmp_path, monkeypatch):
    """认证层的 users 库必须隔离到 tmp（2026-11-18）。

    动机：`auth._users_db_path()` 指向 `DATA_ROOT/knowledge/knowledge.db`，而后者是**用户数据**，
    按设计不随代码包分发。于是"读开发者本机库"的用例在两处会给出完全不同的结论：

    * 开发机上：真库里有 uid=7 等用户 → 断言通过；
    * 交付包里（无 `data/`）：`sqlite3.connect(..., mode=ro)` 抛
      `unable to open database file` → 端点回 500，`test_change_password.py` 3 例与
      `test_tool_gateway.py` 1 例全红。

    这正是"包内可复现"（D13）要挡的隐式依赖：用例看似零网络，实则依赖本机状态。
    这里统一给一个**建好 schema、无任何行**的 tmp 库：需要特定 uid 的用例自己插一行
    （见 `test_auth.py` / `test_tool_gateway.py`），不需要的用例拿到的是干净的
    `[E-AUTH-003] 用户不存在`（401）而不是 500。
    """
    from app.core import auth

    db = tmp_path / "users_isolated" / "knowledge.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db))
    conn.executescript(_USERS_SCHEMA)
    conn.commit()
    conn.close()
    monkeypatch.setattr(auth, "_users_db_path", lambda: db)


_USERS_SCHEMA = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    status TEXT DEFAULT 'active',
    role TEXT DEFAULT 'user',
    last_login_at TEXT
)
"""


@pytest.fixture(autouse=True)
def _no_real_llm(request, monkeypatch):
    """默认禁止测试打真实 LLM（付费、每次几秒）。

    动机与 `_isolate_rag_index` 相同，但后果更重：`lecture_structurer.name_segments`
    这类"顺带调一下模型"的路径会在**无人察觉**的情况下变成每跑一次测试就付一次钱。
    实测 `test_kb_lecture_api.py` 接了起名钩子后，同 38 个用例从 16s 涨到 36s ——
    那 20s 全是真实网络往返。

    做法：把 `clients.client` / `clients.fallback_client` 换成"调用即抛错"的假客户端，
    并清掉 `LLM_CANDIDATES` 让默认候选链基于它们重建。**不替换 `default_candidates`
    函数本身** —— 那样会盖掉测试自己 `monkeypatch.setattr(llm_client, "LLM_CANDIDATES", …)`
    设的假候选链（`test_llm_fallback.py` / `test_user_model_routing.py` 就是这么测降级的），
    结果是那些用例全部假失败。

    被调用方自己写了兜底的路径（如起名失败保留机械标题）因此走**降级分支**——
    这正是生产里网络挂掉时的行为，测起来更真实。

    ⚠️ 标了 `@pytest.mark.llm_api` 的用例**必须放行**（2026-11-18 修）：本 fixture 是
    autouse，会一并盖住真实 API 专项，`-m llm_api` 跑出来 7 例全红，错误是
    "测试隔离：禁止真实 LLM 调用（请 monkeypatch 打桩）" —— 看上去像模型/网络故障，
    实际是隔离夹具把被测对象换掉了。原 docstring 写"`-m "not llm_api"` 本来就会筛掉"
    只对**全量跑**成立，对**专项跑**恰恰相反。
    """
    if request.node.get_closest_marker("llm_api"):
        return
    from app.core.llm import clients as clients_mod
    from app.core.llm import fallback as fallback_mod

    class _ExplodingCompletions:
        async def create(self, *args, **kwargs):
            raise RuntimeError("测试隔离：禁止真实 LLM 调用（请 monkeypatch 打桩）")

    class _ExplodingChat:
        completions = _ExplodingCompletions()

    class _ExplodingClient:
        chat = _ExplodingChat()

    monkeypatch.setattr(clients_mod, "client", _ExplodingClient())
    monkeypatch.setattr(clients_mod, "fallback_client", None)
    # 缓存清空 → 下次 default_candidates() 用上面这两个假客户端重建
    monkeypatch.setattr(fallback_mod, "LLM_CANDIDATES", None)
    monkeypatch.setattr(fallback_mod, "_CLIENT_CACHE", {})
