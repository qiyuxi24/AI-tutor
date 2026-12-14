# Capability Map: `im-messaging` — V1.1 (EGM Reviewed)

> **Initiative**: 在「课程知识库协作与广场（`feat/library-plaza-collaboration`）」底座上，新增 Web + Android 双端「即时通讯（IM）」模块。  
> **Core Thesis**: **默认零摩擦直接开聊，同时提供完整好友体系与陌生人隐私防线；把共享知识库协作群、独立私聊、自建学习群与知识库/知识点分享卡片收进同一套实时消息底座。**  
> **Branch**: `feat/im-messaging`（基于 `feat/library-plaza-collaboration`）  
> **Status**: V1.1 — EGM Goldfish Reviewed & Auto-Accepted (2026-12-14)

---

## Architecture Invariants (Post-EGM)

1. **单向依赖、零循环钩子**：`library_collab.py` 与 `library_store.py` 保持 **100% IM 无感知**；`knowledge.db`（`libraries` + `library_members`）是 `library_group` 存在性、群名、归档状态与活跃成员的**唯一真值源**，`im_members` 对 `library_group` 仅存每用户已读/`@我` 游标。彻底杜绝跨库写裂脑与被踢成员权限残留。
2. **统一单一 SSE 通道**：不新增重复的 `/api/v1/im/events`。复用既有 `GET /api/v1/knowledge/events`（升级支持 `Authorization: Bearer <jwt>` 头或 `?token=<jwt>`，Android 严格仅用 Bearer 头；增加 `Cache-Control: no-cache`、`X-Accel-Buffering: no`、有界队列 `maxsize=256`、每用户最多 8 条活跃连接与每 60s 复核 JWT/用户活跃状态），与既有 nginx/Vite 代理规则天然兼容。所有 `im_*` 事件 `persist=False`，断线重连通过会话刷新 + 尾部窗口与 `recalled_ids` 补齐。
3. **独立 IM 存储域与安全附件**：`DATA_ROOT/im/im.db`（WAL + `foreign_keys=ON` + `busy_timeout=10000`）与 `DATA_ROOT/im/files/{conversation_id}/`（**同步写入 `.gitignore` 的 `/data/im/`**，并在 `backend/tests/conftest.py` 与 `backend-admin/tests/test_admin_api.py` 强制 `autouse` 隔离）。附件采用 64 KB 流式上传、Pillow 图像解码与 25MP 防炸弹校验、移除 `.js` 等可执行类型、RFC 5987 文件名消毒、CSP sandbox 头与成员+未撤回鉴权下载。
4. **默认开放 + 服务端隐私与限流门禁**：默认 `allow_stranger_dm = true`、`allow_stranger_group_invite = true`；关闭后非好友被服务端强拦截（`E-IM-003` / `E-IM-004`）；所有写与搜索端点接入 `core/rate_limiter.py`（`429 [E-IM-012]`）。
5. **Android 第 7 个底栏 Tab & 零新增离线依赖**：`TabDestination` 新增 `Messages("im", "消息", Icons.Outlined.Forum)`，复用 `MaterialTheme.typography.labelSmall`（9.5sp）与紧凑 20dp 图标保证 360dp~411dp 单行零截断；`PlazaDetailSheet` 提升至 `AppRoot.kt` 供「发现」与「消息」共用；流式上传/下载 + `BitmapFactory` 2-pass 降采样缓存，零新增 Gradle 依赖。

---

## Modules

| Module id | Responsibility | Depends on | Spec |
|---|---|---|---|
| `im-core` | `DATA_ROOT/im/im.db` 完整 7 表建表（`schema.py`）、`storage.im_dir/im_db/im_files_dir`、`.gitignore` `/data/im/`、`E-IM-001`~`012` 错误码、`event_bus` 4 个 `IM_*` 常量与有界队列/连接上限、`rate_limiter` IM 限流器；用户搜索（兼容 `status IS NULL`）、好友申请/双向自动成友/列表/删好友、陌生人双隐私开关；三类会话（`dm` / `group` / 以 `knowledge.db` 为真值源的 `library_group`）；`backend-admin` 多方 `purge_im_user` 删号清理与 `conftest.py` 隔离 | `library-core`, `collab-locks-lineage` | [SPEC-im-core.md](SPEC-im-core.md) |
| `im-messages-realtime` | 消息全生命周期（发送、5 类消息 `text`/`image`/`file`/`library_card`/`node_card`、`before_seq`/`after_seq` 互斥拉取、`client_msg_id` 幂等、`recalled_ids` 重连补偿、120s/群主撤回与 Windows 安全删文件、`LEFT JOIN` 动态引用脱敏、群内 `@成员`/`@所有人` 与撤回重算 `last_mention_seq`）；流式安全附件上传/下载与 DB+磁盘孤儿清理；分享卡片私有库范围拦截与 `ctx.owner_id` 脱敏快照；统一 `/api/v1/knowledge/events` Bearer+Query SSE 与 60s 鉴权保活 | `im-core`, `plaza-fork` | [SPEC-im-messages-realtime.md](SPEC-im-messages-realtime.md) |
| `im-web-ui` | Web 桌面端（`frontend/`）`ActivityBar` 新增「消息」Tab（独立双气泡 `messagesSquare` 图标 + 总未读角标）、`ImView.vue` + 侧栏/通讯录（内联隐私开关）/聊天区/原生 `<dialog>` 弹窗（文本纯 `{{}}` 防 XSS、鉴权 `blob` 60-LRU 图片预览与安全下载、卡片直达 `HomeView` 既有 `PlazaDetailModal`/切库聚焦节点、引用/撤回/`@成员` 弹窗）、`imStore` 复用 `chatStore` SSE 与 `authStore` 登出清态 | `im-core`, `im-messages-realtime`, `web-collab-ui` | [SPEC-im-web-ui.md](SPEC-im-web-ui.md) |
| `im-android-ui` | Android 原生 Compose（`Android/`）第 7 Tab `Messages`（紧凑底栏 + 未读角标）、提升 `PlazaDetailSheet` 至 `AppRoot`、`ImRealtimeClient`（OkHttp Bearer 连接 `/api/v1/knowledge/events` + 401/403 终止 + 同步 `call.cancel()`）、`ImRepository`（`currentUserId` + `sessionGeneration` + 2-pass `BitmapFactory` LRU + 流式上传与 `MediaStore.Downloads` 保存 + 统一 `AppContainer.onUnauthorized` 清理）、`ImScreen` + `ImChatRoomScreen` + `MeScreen`「进入协作群聊」入口 | `im-core`, `im-messages-realtime`, `android-discover` | [SPEC-im-android-ui.md](SPEC-im-android-ui.md) |

---

## Dependency Graph (Strictly Acyclic DAG)

```text
library-core + collab-locks-lineage (zero IM imports)
 └──→ im-core
       └──→ im-messages-realtime
             ├──→ im-web-ui
             └──→ im-android-ui
```

**Build Order**: `im-core` → `im-messages-realtime` → (`im-web-ui` ∥ `im-android-ui`)

---

## Global Out of Scope (Deferred to V2)

- `@AI` 进群答疑
- 语音/视频通话与语音消息录制
- 消息已读人数 / 已读成员明细列表
- 实时「对方正在输入…」提示与在线/离线绿点
- 自定义表情包商店
- 端到端加密（E2EE）与阅后即焚
- 手机厂商离线推送（FCM / 华为 / 小米 Push）
- Android 既有 3 个占位 Tab（`ProgressScreen` / `GraphScreen` / `QuizScreen`）的重写
