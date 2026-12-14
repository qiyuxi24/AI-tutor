"""im-messages-realtime TDD 测试套件（SPEC-im-messages-realtime.md V1.1）。

覆盖：
- 流式安全附件上传（64KB 分块超限 413、Pillow 25MP/伪图校验、禁 .js/.html/.svg/.exe、
  RFC 5987 + bidi 文件名消毒、未绑定上限 20 返 429、DM 隐私/禁用/归档拦截、限流 429）
- 鉴权附件下载（Bearer JWT、未绑定越权 404/上传者本人可看、撤回后 404、非成员 403、
  严格路径越界防护、nosniff + CSP sandbox + RFC 5987 Content-Disposition）
- 孤儿附件清理 `prune_orphan_attachments() -> int`（DB 24h + 磁盘 600s 双重对账 +
  空目录清理 + 注册进 `main.py::_JOBS`）
- 5 类消息（text / image / file / library_card / node_card）、BEGIN IMMEDIATE 单调 seq、
  client_msg_id 幂等、before_seq/after_seq 互斥分页 + recalled_ids + LEFT JOIN 动态引用脱敏、
  私有库卡片跨群 403 与 ctx.owner_id 脱敏节点快照、群内 @成员/@所有人 与 last_mention_seq、
  120s/群主撤回（DB 先提交后 Windows 安全删盘、重算 last_mention_seq、更新会话预览）、
  单调 POST /read + read_synced 推送、library_group 实时成员真值源
- 统一 SSE `/api/v1/knowledge/events`（Authorization Bearer 优先 + ?token= 兼容、
  Cache-Control/X-Accel-Buffering 响应头、4 类 im_* 实时推送、每 4 次心跳 JWT exp/禁用复核、
  _EVICTED_SENTINEL 优雅退出）
"""
from __future__ import annotations

import io
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core import auth as auth_mod
from app.core import event_bus
from app.core import library_access as access_mod
from app.core import library_collab as collab_mod
from app.core import library_store as lib_store_mod
from app.core import rate_limiter as rl_mod
from app.core.auth import create_access_token
from app.core.kb.kb_manager import KbManager
from app.core.knowledge_graph import KnowledgeGraph
from app.core.library_store import LibraryStore
from app.core.quiz.quiz_store import QuizManager

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_png_bytes(width: int = 32, height: int = 24, color=(120, 80, 200)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _hdr(uid: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uid)}"}


@pytest.fixture
def im_msg_env(tmp_path, monkeypatch):
    """隔离 knowledge.db / kb / quiz / im.db / 限流器 / event_bus 的端到端测试环境。"""
    from app.api.v1 import im as im_api
    from app.core.im import store as im_store_mod
    from app.core.im.store import ImStore
    from app.main import app

    kg_dir = tmp_path / "knowledge"
    kb_dir = tmp_path / "kb"
    quiz_dir = tmp_path / "quiz"
    im_dir = tmp_path / "im"

    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg._conn:
        for uid, uname in (
            (1, "alice"),
            (2, "bob"),
            (3, "carol"),
            (4, "dave"),
        ):
            kg._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash, status, role)"
                " VALUES (?, ?, 'h', 'active', 'user')",
                (uid, uname),
            )
        kg._conn.execute(
            "INSERT OR IGNORE INTO users (id, username, password_hash, status, role)"
            " VALUES (7, 'disabled_user', 'h', 'disabled', 'user')"
        )
    kg.close()

    kb_mgr = KbManager(data_dir=kb_dir)
    quiz_mgr = QuizManager(data_dir=quiz_dir)
    lib_store = LibraryStore(knowledge_dir=kg_dir, kb_manager=kb_mgr, quiz_manager=quiz_mgr)
    im_store = ImStore(im_dir=im_dir, knowledge_dir=kg_dir, library_store=lib_store)

    monkeypatch.setattr(lib_store_mod, "library_store", lib_store)
    monkeypatch.setattr(access_mod, "default_library_store", lib_store)
    monkeypatch.setattr(collab_mod, "default_library_store", lib_store)
    monkeypatch.setattr(im_store_mod, "im_store", im_store)
    monkeypatch.setattr(im_api, "im_store", im_store)
    monkeypatch.setattr(auth_mod, "_users_db_path", lambda: kg_dir / "knowledge.db")

    # 独立限流器，避免跨用例串账
    msg_rl = rl_mod.RateLimiter(max_requests=30, window_seconds=60)
    att_rl = rl_mod.RateLimiter(max_requests=30, window_seconds=60)
    search_rl = rl_mod.RateLimiter(max_requests=30, window_seconds=60)
    fr_rl = rl_mod.RateLimiter(max_requests=10, window_seconds=300)
    grp_rl = rl_mod.RateLimiter(max_requests=10, window_seconds=300)

    monkeypatch.setattr(im_api, "im_search_limiter", search_rl)
    monkeypatch.setattr(im_api, "im_friend_req_limiter", fr_rl)
    monkeypatch.setattr(im_api, "im_group_create_limiter", grp_rl)
    if hasattr(im_api, "im_message_limiter"):
        monkeypatch.setattr(im_api, "im_message_limiter", msg_rl)
    if hasattr(im_api, "im_attachment_limiter"):
        monkeypatch.setattr(im_api, "im_attachment_limiter", att_rl)

    captured_events: list[tuple[int, str, dict | None, bool]] = []
    real_notify = event_bus.notify

    def _spy_notify(
        user_id: int, event_type: str, data=None, *, db_dir=None, persist: bool = True
    ):
        captured_events.append((int(user_id), str(event_type), data, bool(persist)))

    monkeypatch.setattr(event_bus, "notify", _spy_notify)

    return {
        "app": app,
        "client": TestClient(app),
        "kg_dir": kg_dir,
        "kb_mgr": kb_mgr,
        "quiz_mgr": quiz_mgr,
        "im_dir": im_dir,
        "lib_store": lib_store,
        "im_store": im_store,
        "events": captured_events,
        "real_notify": real_notify,
        "limiters": {
            "message": msg_rl,
            "attachment": att_rl,
        },
    }


def _reset_event_bus() -> None:
    """清理 event_bus 全局状态（供 SSE 测试在 try/finally 中隔离使用）。"""
    event_bus._global_queue = None
    event_bus._user_queues.clear()
    event_bus._user_queue_order.clear()
    event_bus._subscriber_queues.clear()
    event_bus._active_subs.clear()
    event_bus._user_queue_last_access.clear()
    event_bus._loop = None


def _open_dm(client: TestClient, actor: int, target: int) -> str:
    r = client.post(
        "/api/v1/im/conversations/dm",
        headers=_hdr(actor),
        json={"target_user_id": target},
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["conversation"]["id"]


def _create_group(
    client: TestClient, owner: int, name: str, member_ids: list[int]
) -> str:
    r = client.post(
        "/api/v1/im/conversations/group",
        headers=_hdr(owner),
        json={"name": name, "member_user_ids": member_ids},
    )
    assert r.status_code == 201, r.text
    return r.json()["conversation"]["id"]


# ══════════════════════════════════════════════════════════════════
#  Slice 1: 流式安全附件上传、鉴权下载与孤儿清理
# ══════════════════════════════════════════════════════════════════


def test_attachment_upload_image_and_file_auto_kind_and_download_headers(im_msg_env):
    """上传合法 PNG 与中文 PDF：自动分类 kind、提取宽高、文件名消毒与响应安全头完整。"""
    from app.core.im.attachments import sanitize_filename

    # 直接单元测试 sanitize_filename（路径穿越、控制字符、bidi 字符与 120 字符截断保扩展名）
    assert sanitize_filename("../../dir\\hello\u202e\x07\x00\u2066world\u2069.PNG") == "helloworld.PNG"
    long_clean = sanitize_filename("a" * 200 + ".pdf")
    assert len(long_clean) == 120 and long_clean.endswith(".pdf")

    c = im_msg_env["client"]
    cid = _open_dm(c, 1, 2)

    png_bytes = _make_png_bytes(48, 36)
    r_img = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid, "kind": "auto"},
        files={"file": ("../../dir\\hello\u202epic.PNG", png_bytes, "image/png")},
    )
    assert r_img.status_code == 201, r_img.text
    img_data = r_img.json()
    assert img_data["conversation_id"] == cid
    assert img_data["kind"] == "image"
    assert img_data["filename"] == "hellopic.PNG"
    assert img_data["mime_type"] == "image/png"
    assert img_data["size_bytes"] == len(png_bytes)
    assert img_data["width"] == 48
    assert img_data["height"] == 36
    att_id = img_data["attachment_id"]

    # 上传者本人可在未绑定前预览下载
    r_dl_self = c.get(f"/api/v1/im/attachments/{att_id}", headers=_hdr(1))
    assert r_dl_self.status_code == 200
    assert r_dl_self.content == png_bytes
    assert r_dl_self.headers["x-content-type-options"] == "nosniff"
    assert r_dl_self.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert r_dl_self.headers["cache-control"] == "private, max-age=3600"
    assert "content-disposition" not in {k.lower() for k in r_dl_self.headers}

    # download=1 时图片也带 RFC 5987 attachment 头
    r_dl_att = c.get(f"/api/v1/im/attachments/{att_id}?download=1", headers=_hdr(1))
    assert r_dl_att.status_code == 200
    assert r_dl_att.headers["content-disposition"].startswith('attachment; filename="')
    assert "filename*=UTF-8''" in r_dl_att.headers["content-disposition"]

    # 未绑定附件：即使对方是会话活跃成员，也返回 404 [E-IM-010]
    r_dl_other = c.get(f"/api/v1/im/attachments/{att_id}", headers=_hdr(2))
    assert r_dl_other.status_code == 404
    assert "E-IM-010" in r_dl_other.json()["detail"]

    # 非会话成员访问 → 403 [E-IM-002]
    r_dl_outsider = c.get(f"/api/v1/im/attachments/{att_id}", headers=_hdr(3))
    assert r_dl_outsider.status_code == 403
    assert "E-IM-002" in r_dl_outsider.json()["detail"]

    # 中文文件名小文件上传与下载（强制 Content-Disposition attachment + RFC 5987）
    pdf_bytes = b"%PDF-1.4\nhello world\n"
    r_file = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid, "kind": "auto"},
        files={"file": ("高等数学笔记.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_file.status_code == 201, r_file.text
    file_data = r_file.json()
    assert file_data["kind"] == "file"
    assert file_data["filename"] == "高等数学笔记.pdf"
    assert file_data["mime_type"] == "application/pdf"
    assert "width" not in file_data
    assert "height" not in file_data

    r_dl_file = c.get(f"/api/v1/im/attachments/{file_data['attachment_id']}", headers=_hdr(1))
    assert r_dl_file.status_code == 200
    assert r_dl_file.content == pdf_bytes
    cd = r_dl_file.headers["content-disposition"]
    assert cd.startswith('attachment; filename="')
    assert "filename*=UTF-8''%E9%AB%98%E7%AD%89%E6%95%B0%E5%AD%A6%E7%AC%94%E8%AE%B0.pdf" in cd


def test_attachment_security_rejects_disallowed_exts_fake_images_oversize_and_pixel_bombs(
    im_msg_env, monkeypatch
):
    """拒绝 .js/.html/.svg/.exe、伪造图片、超 25MP 像素炸弹与流式超限 413（且不留临时文件）。"""
    from app.core.im import attachments as att_mod

    c = im_msg_env["client"]
    cid = _open_dm(c, 1, 2)

    # 1. 禁止危险扩展名（含 .js / .html / .svg / .exe / bidi 伪装）
    for bad_name in ("evil.js", "xss.html", "vec.svg", "run.exe", "pic\u202egnp.exe"):
        r = c.post(
            "/api/v1/im/attachments",
            headers=_hdr(1),
            data={"conversation_id": cid, "kind": "auto"},
            files={"file": (bad_name, b"alert(1)", "application/octet-stream")},
        )
        assert r.status_code == 415, f"{bad_name} 应被拒绝 415，实际 {r.status_code}: {r.text}"
        assert "E-IM-009" in r.json()["detail"]

    # 2. 伪造图片（.png 扩展名但非真实图像）
    r_fake = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid, "kind": "auto"},
        files={"file": ("not_really.png", b"<html>not a png</html>", "image/png")},
    )
    assert r_fake.status_code == 400
    assert "E-IM-009" in r_fake.json()["detail"]

    # 3. 超过 25MP 像素上限（将 MAX_IMAGE_PIXELS 调低以便快速构造测试图像）
    monkeypatch.setattr(att_mod, "MAX_IMAGE_PIXELS", 100)
    big_dim_png = _make_png_bytes(20, 10)  # 200 pixels > 100
    r_bomb = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid, "kind": "auto"},
        files={"file": ("bomb.png", big_dim_png, "image/png")},
    )
    assert r_bomb.status_code == 400
    assert "E-IM-009" in r_bomb.json()["detail"]

    # 4. 流式超限 413（将 MAX_FILE_BYTES 调至 128KB，传 200KB 分块触发立即中止且无残留文件）
    monkeypatch.setattr(att_mod, "MAX_FILE_BYTES", 128 * 1024)
    r_big = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid, "kind": "file"},
        files={"file": ("huge.txt", b"x" * (200 * 1024), "text/plain")},
    )
    assert r_big.status_code == 413
    assert "E-IM-009" in r_big.json()["detail"]

    # 5. 0 字节空文件上传 → 400 [E-IM-009]（且不留临时文件）
    r_zero = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid, "kind": "file"},
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert r_zero.status_code == 400
    assert "E-IM-009" in r_zero.json()["detail"]

    # 确认上述所有失败上传均未在磁盘残留任何文件
    conv_files_dir = im_msg_env["im_dir"] / "files" / cid
    leftover = [p for p in conv_files_dir.rglob("*") if p.is_file()] if conv_files_dir.exists() else []
    assert leftover == []


def test_attachment_unbound_cap_20_dm_privacy_and_rate_limit(im_msg_env):
    """单用户未绑定孤儿附件上限 20（第 21 个 429 E-IM-012）；DM 隐私 403 E-IM-003；限流 429。"""
    c = im_msg_env["client"]
    cid = _open_dm(c, 1, 2)

    # 先测 DM 隐私阻断：bob 关闭陌生人私聊后，非好友 alice 上传附件被 403 E-IM-003 拦截
    c.patch("/api/v1/im/settings", headers=_hdr(2), json={"allow_stranger_dm": False})
    r_priv = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid},
        files={"file": ("note.txt", b"hello", "text/plain")},
    )
    assert r_priv.status_code == 403
    body = r_priv.json()
    assert "E-IM-003" in body["detail"]
    assert body["blocked_users"] == [{"user_id": 2, "username": "bob"}]

    # 恢复允许后连传 20 个未绑定附件成功，第 21 个返 429 E-IM-012
    c.patch("/api/v1/im/settings", headers=_hdr(2), json={"allow_stranger_dm": True})
    for i in range(20):
        r_ok = c.post(
            "/api/v1/im/attachments",
            headers=_hdr(1),
            data={"conversation_id": cid},
            files={"file": (f"f{i}.txt", b"ok", "text/plain")},
        )
        assert r_ok.status_code == 201, f"第 {i + 1} 个失败: {r_ok.text}"

    r_21 = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid},
        files={"file": ("f21.txt", b"overflow", "text/plain")},
    )
    assert r_21.status_code == 429
    assert "E-IM-012" in r_21.json()["detail"]

    # 限流器单独验证（把 attachment limiter 降为 1 次）
    im_msg_env["limiters"]["attachment"].max_requests = 1
    im_msg_env["limiters"]["attachment"].reset("u:2")
    r_lim1 = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(2),
        data={"conversation_id": cid},
        files={"file": ("b1.txt", b"1", "text/plain")},
    )
    assert r_lim1.status_code == 201
    r_lim2 = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(2),
        data={"conversation_id": cid},
        files={"file": ("b2.txt", b"2", "text/plain")},
    )
    assert r_lim2.status_code == 429
    assert "E-IM-012" in r_lim2.json()["detail"]
    assert int(r_lim2.headers["Retry-After"]) >= 1


def test_attachment_download_strict_path_containment(im_msg_env):
    """篡改 rel_path 指向 files_dir 外部或目录自身时必须拒绝下载（404 E-IM-010）。"""
    c = im_msg_env["client"]
    cid = _open_dm(c, 1, 2)
    r = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid},
        files={"file": ("safe.txt", b"safe", "text/plain")},
    )
    assert r.status_code == 201
    att_id = r.json()["attachment_id"]

    # 在 files_dir 之外写一个机密文件，并把 DB rel_path 改成越界相对路径
    secret_file = im_msg_env["im_dir"] / "secret.txt"
    secret_file.write_text("TOP_SECRET", encoding="utf-8")
    with im_msg_env["im_store"]._write_tx() as conn:
        conn.execute(
            "UPDATE im_attachments SET rel_path = '../secret.txt' WHERE id = ?",
            (att_id,),
        )
    r_escape = c.get(f"/api/v1/im/attachments/{att_id}", headers=_hdr(1))
    assert r_escape.status_code == 404
    assert "E-IM-010" in r_escape.json()["detail"]

    # rel_path 指向根目录 '.' 也必须拒绝
    with im_msg_env["im_store"]._write_tx() as conn:
        conn.execute("UPDATE im_attachments SET rel_path = '.' WHERE id = ?", (att_id,))
    r_root = c.get(f"/api/v1/im/attachments/{att_id}", headers=_hdr(1))
    assert r_root.status_code == 404
    assert "E-IM-010" in r_root.json()["detail"]


def test_prune_orphan_attachments_db_and_disk_and_registered_in_main(im_msg_env):
    """prune_orphan_attachments() 清理 >24h DB 孤儿与 >600s 磁盘孤儿、删空目录、返 int 且挂进 main._JOBS。"""
    c = im_msg_env["client"]
    store = im_msg_env["im_store"]
    cid = _open_dm(c, 1, 2)

    # 上传两个未绑定附件：一个改旧 >24h，一个保持新
    r_old = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid},
        files={"file": ("old.txt", b"old", "text/plain")},
    )
    r_new = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid},
        files={"file": ("new.txt", b"new", "text/plain")},
    )
    old_id = r_old.json()["attachment_id"]
    new_id = r_new.json()["attachment_id"]

    old_iso = (datetime.now(timezone.utc) - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with store._write_tx() as conn:
        conn.execute("UPDATE im_attachments SET created_at = ? WHERE id = ?", (old_iso, old_id))
        old_rel = conn.execute(
            "SELECT rel_path FROM im_attachments WHERE id = ?", (old_id,)
        ).fetchone()["rel_path"]
        new_rel = conn.execute(
            "SELECT rel_path FROM im_attachments WHERE id = ?", (new_id,)
        ).fetchone()["rel_path"]

    old_path = store.files_dir / old_rel
    new_path = store.files_dir / new_rel
    assert old_path.is_file() and new_path.is_file()

    # 再在磁盘制造两个未登记的孤儿文件（一个 mtime > 600s 在独立空目录，一个 mtime 刚创建）
    stray_dir = store.files_dir / "conv_stray_empty"
    stray_dir.mkdir(parents=True, exist_ok=True)
    stray_old = stray_dir / "leftover.txt"
    stray_old.write_bytes(b"stray")
    old_mtime = time.time() - 700
    os.utime(stray_old, (old_mtime, old_mtime))

    stray_fresh = store.files_dir / cid / "uploading.tmp"
    stray_fresh.write_bytes(b"fresh")

    cleaned = store.prune_orphan_attachments()
    assert isinstance(cleaned, int)
    assert cleaned == 2  # 1 个 DB 孤儿 + 1 个超 600s 磁盘孤儿

    # 验证清理结果：old DB 行与文件均已删，new 仍在；stray_old 与空目录已删，stray_fresh 仍在
    assert not old_path.exists()
    assert new_path.is_file()
    assert not stray_old.exists()
    assert not stray_dir.exists()
    assert stray_fresh.is_file()

    with sqlite3.connect(str(store.db_path)) as conn:
        ids = {r[0] for r in conn.execute("SELECT id FROM im_attachments").fetchall()}
    assert old_id not in ids
    assert new_id in ids

    # 断言 main.py::_JOBS 已注册 prune_orphan_attachments
    main_src = (_REPO_ROOT / "backend/app/main.py").read_text(encoding="utf-8")
    assert "prune_orphan_attachments" in main_src

    # 不存在的 im_dir 调 prune_orphan_attachments() 返回 0 且绝不凭空创建目录
    from app.core.im.store import ImStore

    absent_dir = im_msg_env["im_dir"].parent / "never_created_im"
    assert not absent_dir.exists()
    empty_store = ImStore(im_dir=absent_dir, knowledge_dir=im_msg_env["kg_dir"])
    assert empty_store.prune_orphan_attachments() == 0
    assert not absent_dir.exists()


# ══════════════════════════════════════════════════════════════════
#  Slice 2: 5 类消息、分页、卡片鉴权、@提及、撤回与已读多端同步
# ══════════════════════════════════════════════════════════════════


def test_send_five_message_types_idempotency_and_attachment_binding(im_msg_env):
    """覆盖 text/image/file/library_card/node_card、client_msg_id 幂等与附件原子绑定约束。"""
    c = im_msg_env["client"]
    lib_store = im_msg_env["lib_store"]
    kg_dir = im_msg_env["kg_dir"]
    events = im_msg_env["events"]

    cid = _open_dm(c, 1, 2)
    other_cid = _open_dm(c, 1, 3)

    # 1. text 消息 + client_msg_id 幂等
    events.clear()
    r1 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "  你好 Bob  ", "client_msg_id": "cid-1"},
    )
    assert r1.status_code == 201, r1.text
    m1 = r1.json()["message"]
    assert m1["seq"] == 1
    assert m1["sender_id"] == 1
    assert m1["sender_name"] == "alice"
    assert m1["msg_type"] == "text"
    assert m1["content"] == "你好 Bob"
    assert m1["payload"] == {}
    assert m1["client_msg_id"] == "cid-1"
    assert m1["reply_to"] is None
    assert m1["is_recalled"] is False
    # SSE 推给 DM 双方且 persist=False，携带完整 conversation_patch
    created_evs = [e for e in events if e[1] == event_bus.IM_MESSAGE_CREATED]
    assert {e[0] for e in created_evs} == {1, 2}
    assert all(e[3] is False for e in created_evs)
    patch = created_evs[0][2]["conversation_patch"]
    assert patch["last_seq"] == 1
    assert patch["last_message_preview"] == "你好 Bob"
    assert patch["last_sender_id"] == 1
    assert patch["last_sender_name"] == "alice"

    # 重复 client_msg_id → 200 返回原消息，不自增 seq，不重复推 SSE
    events.clear()
    r1_dup = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "不同内容也被幂等忽略", "client_msg_id": "cid-1"},
    )
    assert r1_dup.status_code == 200
    assert r1_dup.json()["message"]["id"] == m1["id"]
    assert r1_dup.json()["message"]["seq"] == 1
    assert events == []

    # 2. image 消息（含附件类型/会话/上传者/重复绑定校验 + 绑定后对方可下载）
    png_bytes = _make_png_bytes(64, 48)
    att_img = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid},
        files={"file": ("chart.png", png_bytes, "image/png")},
    ).json()
    att_img_id = att_img["attachment_id"]

    # 类型不匹配（image 附件发成 file）→ 400 E-IM-009
    r_bad_kind = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "file", "attachment_id": att_img_id},
    )
    assert r_bad_kind.status_code == 400
    assert "E-IM-009" in r_bad_kind.json()["detail"]

    # 跨会话绑定 → 400 E-IM-009
    r_bad_conv = c.post(
        f"/api/v1/im/conversations/{other_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "image", "attachment_id": att_img_id},
    )
    assert r_bad_conv.status_code == 400
    assert "E-IM-009" in r_bad_conv.json()["detail"]

    # 他人盗绑 → 400 E-IM-009
    r_bad_user = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(2),
        json={"msg_type": "image", "attachment_id": att_img_id},
    )
    assert r_bad_user.status_code == 400
    assert "E-IM-009" in r_bad_user.json()["detail"]

    # 正常发送 image 消息（携带 client_msg_id）
    r2 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={
            "msg_type": "image",
            "attachment_id": att_img_id,
            "content": "看图",
            "client_msg_id": "cid-img-1",
        },
    )
    assert r2.status_code == 201, r2.text
    m2 = r2.json()["message"]
    assert m2["seq"] == 2
    assert m2["attachment_id"] == att_img_id
    assert m2["payload"] == {
        "attachment_id": att_img_id,
        "filename": "chart.png",
        "mime_type": "image/png",
        "size_bytes": len(png_bytes),
        "width": 64,
        "height": 48,
    }
    # image 消息携带同一 client_msg_id 幂等重试：即便附件已绑定，仍返回 200 原消息
    r2_idem = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={
            "msg_type": "image",
            "attachment_id": att_img_id,
            "content": "看图",
            "client_msg_id": "cid-img-1",
        },
    )
    assert r2_idem.status_code == 200, r2_idem.text
    assert r2_idem.json()["message"]["id"] == m2["id"]
    assert r2_idem.json()["message"]["seq"] == 2
    # 绑定后对方 Bob 可正常下载
    r_bob_dl = c.get(f"/api/v1/im/attachments/{att_img_id}", headers=_hdr(2))
    assert r_bob_dl.status_code == 200 and r_bob_dl.content == png_bytes

    # 重复绑定同一附件 → 400 E-IM-009
    r_rebind = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "image", "attachment_id": att_img_id},
    )
    assert r_rebind.status_code == 400
    assert "E-IM-009" in r_rebind.json()["detail"]

    # 3. file 消息
    att_file = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(1),
        data={"conversation_id": cid},
        files={"file": ("syllabus.pdf", b"%PDF-1.4\ncontent", "application/pdf")},
    ).json()
    r3 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "file", "attachment_id": att_file["attachment_id"]},
    )
    assert r3.status_code == 201, r3.text
    m3 = r3.json()["message"]
    assert m3["seq"] == 3
    assert m3["payload"] == {
        "attachment_id": att_file["attachment_id"],
        "filename": "syllabus.pdf",
        "mime_type": "application/pdf",
        "size_bytes": len(b"%PDF-1.4\ncontent"),
    }

    # 4. 公开库 library_card 与 node_card（含 summary 200 字截断与 section_count）
    pub_lib = lib_store.create_library(
        1,
        "数据结构公开课",
        subject="计算机",
        description="D" * 260,
        visibility="public",
    )
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=pub_lib["id"])
    try:
        nid = kg.create_node_with_content(
            {
                "id": "node_btree",
                "name": "B+ 树索引",
                "subject": "计算机",
                "summary": "S" * 250,
                "mastery": 95,
            },
            content="详细内容",
            origin="manual",
        )
        kg.create_section(nid, "定义", content="一节")
        kg.create_section(nid, "性质", content="二节")
    finally:
        kg.close()

    r4 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(2),  # Bob 以 public_viewer 也能分享公开库
        json={"msg_type": "library_card", "library_id": pub_lib["id"]},
    )
    assert r4.status_code == 201, r4.text
    m4 = r4.json()["message"]
    assert m4["seq"] == 4
    assert m4["payload"] == {
        "library_id": pub_lib["id"],
        "name": "数据结构公开课",
        "subject": "计算机",
        "subjects": ["计算机"],
        "description": "D" * 200,
        "visibility": "public",
        "owner_username": "alice",
        "node_count": 1,
        "doc_count": 0,
        "question_count": 0,
        "fork_count": 0,
    }

    r5 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(2),  # Bob 非 owner，服务端必须按 ctx.owner_id=1 查节点与小节数
        json={"msg_type": "node_card", "library_id": pub_lib["id"], "node_id": "node_btree"},
    )
    assert r5.status_code == 201, r5.text
    m5 = r5.json()["message"]
    assert m5["seq"] == 5
    assert m5["payload"] == {
        "library_id": pub_lib["id"],
        "library_name": "数据结构公开课",
        "visibility": "public",
        "node_id": "node_btree",
        "node_name": "B+ 树索引",
        "subject": "计算机",
        "summary": "S" * 200,
        "section_count": 2,
    }
    assert "mastery" not in m5["payload"]

    # 校验会话摘要与输入校验边界（空 text / 超 4000 / 附言超 500 / client_msg_id 超 64）
    conv_detail = c.get(f"/api/v1/im/conversations/{cid}", headers=_hdr(1)).json()["conversation"]
    assert conv_detail["last_message_preview"] == "[知识点] B+ 树索引"

    assert c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "   "},
    ).status_code == 400
    assert c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "a" * 4001},
    ).status_code == 400
    assert c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "library_card", "library_id": pub_lib["id"], "content": "x" * 501},
    ).status_code == 400
    assert c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "hi", "client_msg_id": "k" * 65},
    ).status_code == 400


def test_private_card_strictly_restricted_to_own_library_group(im_msg_env):
    """私有知识库/知识点卡片仅允许在其自身 library_group 内分享，跨群/DM 一律 403 [E-IM-011]。"""
    c = im_msg_env["client"]
    lib_store = im_msg_env["lib_store"]
    kg_dir = im_msg_env["kg_dir"]

    priv_lib = lib_store.create_library(1, "私有线性代数", subject="数学", visibility="private")
    other_lib = lib_store.create_library(1, "另一私库", subject="物理", visibility="private")
    # 将 Bob 加为 priv_lib 协作成员
    with sqlite3.connect(str(kg_dir / "knowledge.db")) as kconn:
        kconn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1)",
            (priv_lib["id"],),
        )
        kconn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1)",
            (other_lib["id"],),
        )
        kconn.commit()

    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir, library_id=priv_lib["id"])
    try:
        kg.create_node_with_content(
            {"id": "node_eigen", "name": "特征值", "subject": "数学", "summary": "矩阵特征值"},
            content="内容",
            origin="manual",
        )
    finally:
        kg.close()

    dm_cid = _open_dm(c, 1, 2)
    grp_cid = _create_group(c, 1, "学习群", [2])
    own_lg_cid = c.post(
        f"/api/v1/im/conversations/library/{priv_lib['id']}", headers=_hdr(1)
    ).json()["conversation"]["id"]
    other_lg_cid = c.post(
        f"/api/v1/im/conversations/library/{other_lib['id']}", headers=_hdr(1)
    ).json()["conversation"]["id"]

    # 1. DM / 自建群 / 其他 library_group 分享私有库或节点卡片 → 全部 403 E-IM-011
    for forbidden_cid in (dm_cid, grp_cid, other_lg_cid):
        for body in (
            {"msg_type": "library_card", "library_id": priv_lib["id"]},
            {"msg_type": "node_card", "library_id": priv_lib["id"], "node_id": "node_eigen"},
        ):
            r = c.post(
                f"/api/v1/im/conversations/{forbidden_cid}/messages",
                headers=_hdr(1),
                json=body,
            )
            assert r.status_code == 403, f"应在 {forbidden_cid} 拦截，实际 {r.status_code}: {r.text}"
            assert "E-IM-011" in r.json()["detail"]

    # 2. 在自身 library_group 中分享私有库与节点（由协作者 Bob 发起，查 ctx.owner_id=1 的节点）→ 201 成功
    r_ok_lib = c.post(
        f"/api/v1/im/conversations/{own_lg_cid}/messages",
        headers=_hdr(2),
        json={"msg_type": "library_card", "library_id": priv_lib["id"]},
    )
    assert r_ok_lib.status_code == 201
    assert r_ok_lib.json()["message"]["payload"]["visibility"] == "private"

    r_ok_node = c.post(
        f"/api/v1/im/conversations/{own_lg_cid}/messages",
        headers=_hdr(2),
        json={"msg_type": "node_card", "library_id": priv_lib["id"], "node_id": "node_eigen"},
    )
    assert r_ok_node.status_code == 201
    assert r_ok_node.json()["message"]["payload"]["node_name"] == "特征值"

    # 3. 节点不属于目标库（防跨库拼装）→ 404 E-IM-011
    r_cross = c.post(
        f"/api/v1/im/conversations/{other_lg_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "node_card", "library_id": other_lib["id"], "node_id": "node_eigen"},
    )
    assert r_cross.status_code == 404
    assert "E-IM-011" in r_cross.json()["detail"]

    # 4. 非库成员 Carol 尝试分享私有库 → 403 E-IM-011
    grp_carol = _create_group(c, 3, "Carol群", [1])
    r_carol = c.post(
        f"/api/v1/im/conversations/{grp_carol}/messages",
        headers=_hdr(3),
        json={"msg_type": "library_card", "library_id": priv_lib["id"]},
    )
    assert r_carol.status_code == 403
    assert "E-IM-011" in r_carol.json()["detail"]


def test_pagination_before_after_mutually_exclusive_recalled_ids_and_dynamic_reply(im_msg_env):
    """before_seq/after_seq 互斥 400、双向分页有序、recalled_ids 同步与 LEFT JOIN 动态引用脱敏。"""
    c = im_msg_env["client"]
    cid = _open_dm(c, 1, 2)
    other_cid = _open_dm(c, 1, 3)

    sent_ids: list[str] = []
    for i in range(1, 6):
        r = c.post(
            f"/api/v1/im/conversations/{cid}/messages",
            headers=_hdr(1),
            json={"msg_type": "text", "content": f"消息-{i}"},
        )
        assert r.status_code == 201
        sent_ids.append(r.json()["message"]["id"])

    # 引用消息 2 发送消息 6
    r6 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(2),
        json={"msg_type": "text", "content": "回复第2条", "reply_to_id": sent_ids[1]},
    )
    assert r6.status_code == 201
    m6 = r6.json()["message"]
    assert m6["reply_to"] == {
        "id": sent_ids[1],
        "seq": 2,
        "sender_id": 1,
        "sender_name": "alice",
        "msg_type": "text",
        "preview": "消息-2",
        "is_recalled": False,
    }

    # 跨会话 reply_to_id → 400 E-IM-006
    r_cross_reply = c.post(
        f"/api/v1/im/conversations/{other_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "跨会话引用", "reply_to_id": sent_ids[1]},
    )
    assert r_cross_reply.status_code == 400
    assert "E-IM-006" in r_cross_reply.json()["detail"]

    # before_seq 与 after_seq 同时传 → 400 E-IM-006
    r_both = c.get(
        f"/api/v1/im/conversations/{cid}/messages?before_seq=5&after_seq=1",
        headers=_hdr(1),
    )
    assert r_both.status_code == 400
    assert "E-IM-006" in r_both.json()["detail"]

    # 尾部默认分页 limit=3 → 返回 seq [4, 5, 6], has_more=True
    r_tail = c.get(f"/api/v1/im/conversations/{cid}/messages?limit=3", headers=_hdr(1))
    assert r_tail.status_code == 200
    d_tail = r_tail.json()
    assert [m["seq"] for m in d_tail["items"]] == [4, 5, 6]
    assert d_tail["has_more"] is True
    assert d_tail["recalled_ids"] == []

    # before_seq=4, limit=3 → 返回 seq [1, 2, 3], has_more=False
    r_old = c.get(
        f"/api/v1/im/conversations/{cid}/messages?before_seq=4&limit=3", headers=_hdr(1)
    )
    assert [m["seq"] for m in r_old.json()["items"]] == [1, 2, 3]
    assert r_old.json()["has_more"] is False

    # 撤回消息 2 后：after_seq=4 虽不含消息 2，但 recalled_ids 仍包含它，且消息 6 的 reply_to 动态脱敏
    r_rec = c.post(f"/api/v1/im/messages/{sent_ids[1]}/recall", headers=_hdr(1))
    assert r_rec.status_code == 200

    r_after = c.get(
        f"/api/v1/im/conversations/{cid}/messages?after_seq=4&limit=10", headers=_hdr(2)
    )
    assert r_after.status_code == 200
    d_after = r_after.json()
    assert [m["seq"] for m in d_after["items"]] == [5, 6]
    assert d_after["has_more"] is False
    assert sent_ids[1] in d_after["recalled_ids"]
    replied = d_after["items"][1]["reply_to"]
    assert replied["id"] == sent_ids[1]
    assert replied["is_recalled"] is True
    assert replied["preview"] == "该消息已撤回"


def test_recall_permissions_120s_owner_win_lock_mention_recompute_and_preview(
    im_msg_env, monkeypatch
):
    """撤回：鉴权先于幂等、120s 时限、群主不限时、Windows 删盘容错、重算 last_mention_seq、预览更新。"""
    c = im_msg_env["client"]
    store = im_msg_env["im_store"]
    events = im_msg_env["events"]

    grp_cid = _create_group(c, 1, "研讨组", [2, 3])

    # 1. Bob 发 seq=1 提及 Carol；再发 seq=2 提及 Carol；再发 seq=3 @所有人
    m1 = c.post(
        f"/api/v1/im/conversations/{grp_cid}/messages",
        headers=_hdr(2),
        json={"msg_type": "text", "content": "@carol 第一条", "mention_user_ids": [3, 2, 999]},
    ).json()["message"]
    # 过滤掉自己(2)与非成员(999)，只保留活跃成员 3
    assert m1["mention_user_ids"] == [3]
    assert m1["mention_all"] is False

    m2 = c.post(
        f"/api/v1/im/conversations/{grp_cid}/messages",
        headers=_hdr(2),
        json={"msg_type": "text", "content": "@carol 第二条", "mention_user_ids": [3]},
    ).json()["message"]

    # 此时 Carol 的 last_mention_seq 应为 2
    carol_conv = c.get(f"/api/v1/im/conversations/{grp_cid}", headers=_hdr(3)).json()["conversation"]
    assert carol_conv["last_mention_seq"] == 2
    assert carol_conv["has_unread_mention"] is True

    # 2. Bob 撤回 seq=2（当前最新消息）→ Carol last_mention_seq 退回 1，会话预览变更为撤回文案
    events.clear()
    r_rec2 = c.post(f"/api/v1/im/messages/{m2['id']}/recall", headers=_hdr(2))
    assert r_rec2.status_code == 200
    rec2_msg = r_rec2.json()["message"]
    assert rec2_msg["is_recalled"] is True
    assert rec2_msg["content"] == ""
    assert rec2_msg["payload"] == {}
    assert rec2_msg["mention_user_ids"] == []
    assert rec2_msg["recalled_by"] == 2
    assert rec2_msg["recalled_by_name"] == "bob"

    carol_conv2 = c.get(f"/api/v1/im/conversations/{grp_cid}", headers=_hdr(3)).json()["conversation"]
    assert carol_conv2["last_mention_seq"] == 1
    assert carol_conv2["last_message_preview"] == "bob 撤回了一条消息"
    assert carol_conv2["last_sender_id"] == 2

    rec_evs = [e for e in events if e[1] == event_bus.IM_MESSAGE_RECALLED]
    assert {e[0] for e in rec_evs} == {1, 2, 3}
    assert rec_evs[0][2]["last_message_preview"] == "bob 撤回了一条消息"
    assert rec_evs[0][2]["recalled_by_name"] == "bob"

    # 3. 鉴权先于已撤回幂等：普通成员 Carol(3) 撤回已撤回的 m2 必须返回 403 [E-IM-002]（而非 200）
    r_unauth_recalled = c.post(f"/api/v1/im/messages/{m2['id']}/recall", headers=_hdr(3))
    assert r_unauth_recalled.status_code == 403
    assert "E-IM-002" in r_unauth_recalled.json()["detail"]

    # 发送者本人重复撤回已撤回消息 → 幂等 200
    assert c.post(f"/api/v1/im/messages/{m2['id']}/recall", headers=_hdr(2)).status_code == 200

    # 4. 超过 120s：发送者 Bob 撤回 m1 → 400 [E-IM-008]；群主 Alice 仍可撤回 → 200 且 Carol last_mention_seq 归 0
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=130)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with store._write_tx() as conn:
        conn.execute("UPDATE im_messages SET created_at = ? WHERE id = ?", (old_ts, m1["id"]))

    r_exp = c.post(f"/api/v1/im/messages/{m1['id']}/recall", headers=_hdr(2))
    assert r_exp.status_code == 400
    assert "E-IM-008" in r_exp.json()["detail"]

    events.clear()
    r_owner_rec = c.post(f"/api/v1/im/messages/{m1['id']}/recall", headers=_hdr(1))
    assert r_owner_rec.status_code == 200
    assert r_owner_rec.json()["message"]["recalled_by"] == 1
    assert r_owner_rec.json()["message"]["recalled_by_name"] == "alice"
    # m1 非最新消息（seq=1 < last_seq=2），不覆盖会话 preview 且 SSE 不带 last_message_preview
    carol_conv3 = c.get(f"/api/v1/im/conversations/{grp_cid}", headers=_hdr(3)).json()["conversation"]
    assert carol_conv3["last_mention_seq"] == 0
    assert carol_conv3["has_unread_mention"] is False
    assert carol_conv3["last_message_preview"] == "bob 撤回了一条消息"
    rec1_ev = next(e for e in events if e[1] == event_bus.IM_MESSAGE_RECALLED)
    assert "last_message_preview" not in rec1_ev[2]

    # 5. 撤回带附件消息时，模拟 Windows WinError 32 文件锁：DB 先提交成功、下载 404、接口不崩溃
    att = c.post(
        "/api/v1/im/attachments",
        headers=_hdr(2),
        data={"conversation_id": grp_cid},
        files={"file": ("locked.txt", b"locked data", "text/plain")},
    ).json()
    m_att = c.post(
        f"/api/v1/im/conversations/{grp_cid}/messages",
        headers=_hdr(2),
        json={"msg_type": "file", "attachment_id": att["attachment_id"]},
    ).json()["message"]

    real_unlink = Path.unlink

    def _win_locked_unlink(self_path, *args, **kwargs):
        if self_path.name.startswith(att["attachment_id"]):
            raise PermissionError(13, "WinError 32: file in use")
        return real_unlink(self_path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _win_locked_unlink)
    r_rec_att = c.post(f"/api/v1/im/messages/{m_att['id']}/recall", headers=_hdr(2))
    assert r_rec_att.status_code == 200
    assert r_rec_att.json()["message"]["attachment_id"] is None
    # 撤回后下载必须返回 404 E-IM-010
    r_dl_recalled = c.get(f"/api/v1/im/attachments/{att['attachment_id']}", headers=_hdr(1))
    assert r_dl_recalled.status_code == 404
    assert "E-IM-010" in r_dl_recalled.json()["detail"]


def test_read_cursor_monotonic_read_synced_and_library_group_live_truth(im_msg_env):
    """POST /read 单调钳位 + read_synced 推送；library_group 实时成员/踢出立即 403/删库归档；DM 隐私与限流。"""
    c = im_msg_env["client"]
    lib_store = im_msg_env["lib_store"]
    kg_dir = im_msg_env["kg_dir"]
    events = im_msg_env["events"]

    # 1. 创建共享知识库（alice 为 owner，bob 为 member）
    lib = lib_store.create_library(1, "协作高数", subject="数学", visibility="private")
    with sqlite3.connect(str(kg_dir / "knowledge.db")) as kconn:
        kconn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 2, 'editor', 1)",
            (lib["id"],),
        )
        kconn.commit()

    lg_cid = c.post(
        f"/api/v1/im/conversations/library/{lib['id']}", headers=_hdr(1)
    ).json()["conversation"]["id"]

    # 尚未调过 list_conversations 的 Bob，Alice 发 @all 消息时应为 Bob 惰性建游标并推送 SSE
    events.clear()
    r_m1 = c.post(
        f"/api/v1/im/conversations/{lg_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "大家好", "mention_all": True},
    )
    assert r_m1.status_code == 201
    r_m2 = c.post(
        f"/api/v1/im/conversations/{lg_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "第二条"},
    )
    assert r_m2.status_code == 201
    assert {e[0] for e in events if e[1] == event_bus.IM_MESSAGE_CREATED} == {1, 2}

    # POST /read 负数 → 400 E-IM-006
    assert c.post(
        f"/api/v1/im/conversations/{lg_cid}/read",
        headers=_hdr(2),
        json={"last_read_seq": -1},
    ).status_code == 400

    # Bob 先读到 seq=1 → unread=1, has_unread_mention=False（1 不小于 mention_seq=1）
    events.clear()
    r_read1 = c.post(
        f"/api/v1/im/conversations/{lg_cid}/read",
        headers=_hdr(2),
        json={"last_read_seq": 1},
    )
    assert r_read1.status_code == 200
    d_r1 = r_read1.json()
    assert d_r1 == {
        "conversation_id": lg_cid,
        "last_read_seq": 1,
        "unread_count": 1,
        "has_unread_mention": False,
        "total_unread_count": 1,
    }
    sync_evs = [e for e in events if e[1] == event_bus.IM_CONVERSATION_UPDATED]
    assert len(sync_evs) == 1
    assert sync_evs[0][0] == 2
    assert sync_evs[0][3] is False
    assert sync_evs[0][2]["action"] == "read_synced"
    assert sync_evs[0][2]["last_read_seq"] == 1
    assert sync_evs[0][2]["unread_count"] == 1

    # 单调性：传更小的 0 不会回退，保持 1；传超大的 999 钳位至 last_seq=2
    assert c.post(
        f"/api/v1/im/conversations/{lg_cid}/read",
        headers=_hdr(2),
        json={"last_read_seq": 0},
    ).json()["last_read_seq"] == 1

    r_read_max = c.post(
        f"/api/v1/im/conversations/{lg_cid}/read",
        headers=_hdr(2),
        json={"last_read_seq": 999},
    )
    assert r_read_max.json()["last_read_seq"] == 2
    assert r_read_max.json()["unread_count"] == 0
    assert r_read_max.json()["total_unread_count"] == 0

    # 2. 从 knowledge.db 移除 Bob → 立刻失去一切消息权限，且不再收到 SSE 推送
    with sqlite3.connect(str(kg_dir / "knowledge.db")) as kconn:
        kconn.execute(
            "DELETE FROM library_members WHERE library_id = ? AND user_id = 2",
            (lib["id"],),
        )
        kconn.commit()

    assert c.get(f"/api/v1/im/conversations/{lg_cid}/messages", headers=_hdr(2)).status_code == 403
    assert c.post(
        f"/api/v1/im/conversations/{lg_cid}/messages",
        headers=_hdr(2),
        json={"msg_type": "text", "content": "越权"},
    ).status_code == 403
    assert c.post(f"/api/v1/im/conversations/{lg_cid}/read", headers=_hdr(2), json={}).status_code == 403

    events.clear()
    r_m3 = c.post(
        f"/api/v1/im/conversations/{lg_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "移除后发送"},
    )
    assert r_m3.status_code == 201
    assert {e[0] for e in events if e[1] == event_bus.IM_MESSAGE_CREATED} == {1}

    # 3. DM 实时检查（非好友关隐私 403 E-IM-003、对方禁用 400 E-IM-006）+ 消息限流 429 E-IM-012
    dm_cid = _open_dm(c, 1, 2)
    # DM 自动忽略 mention_all 与 mention_user_ids
    r_dm_m = c.post(
        f"/api/v1/im/conversations/{dm_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "私聊测试", "mention_all": True, "mention_user_ids": [2]},
    )
    assert r_dm_m.status_code == 201
    assert r_dm_m.json()["message"]["mention_all"] is False
    assert r_dm_m.json()["message"]["mention_user_ids"] == []

    # Bob 关闭陌生人私聊 → Alice 发消息被 403 E-IM-003 拦截
    c.patch("/api/v1/im/settings", headers=_hdr(2), json={"allow_stranger_dm": False})
    r_dm_block = c.post(
        f"/api/v1/im/conversations/{dm_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "被拦截"},
    )
    assert r_dm_block.status_code == 403
    assert "E-IM-003" in r_dm_block.json()["detail"]
    assert r_dm_block.json()["blocked_users"] == [{"user_id": 2, "username": "bob"}]

    # 禁用 Bob 账号 → Alice 发消息返回 400 E-IM-006
    with sqlite3.connect(str(kg_dir / "knowledge.db")) as kconn:
        kconn.execute("UPDATE users SET status = 'disabled' WHERE id = 2")
        kconn.commit()
    r_dm_disabled = c.post(
        f"/api/v1/im/conversations/{dm_cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "给禁用用户"},
    )
    assert r_dm_disabled.status_code == 400
    assert "E-IM-006" in r_dm_disabled.json()["detail"]

    # 消息限流 429 E-IM-012
    im_msg_env["limiters"]["message"].max_requests = 1
    im_msg_env["limiters"]["message"].reset("u:3")
    dm_3_4 = _open_dm(c, 3, 4)
    assert c.post(
        f"/api/v1/im/conversations/{dm_3_4}/messages",
        headers=_hdr(3),
        json={"msg_type": "text", "content": "第1条"},
    ).status_code == 201
    r_rl = c.post(
        f"/api/v1/im/conversations/{dm_3_4}/messages",
        headers=_hdr(3),
        json={"msg_type": "text", "content": "第2条触发限流"},
    )
    assert r_rl.status_code == 429
    assert "E-IM-012" in r_rl.json()["detail"]
    assert int(r_rl.headers["Retry-After"]) >= 1


# ══════════════════════════════════════════════════════════════════
#  Slice 2 补充：并发单调 seq、协作群主不限时撤回、删库归档与已注销用户回落
# ══════════════════════════════════════════════════════════════════


def test_concurrent_send_monotonic_seq_deleted_user_and_library_group_owner_recall(im_msg_env):
    """并发发消息 seq 严格 1..N、删库自动归档只读、协作群主超时撤回、注销用户回落。"""
    from concurrent.futures import ThreadPoolExecutor

    c = im_msg_env["client"]
    store = im_msg_env["im_store"]
    lib_store = im_msg_env["lib_store"]
    kg_dir = im_msg_env["kg_dir"]

    # 1. 并发 8 线程向同一会话发送消息 → 必须严格产出 1..8 无重复无锁死
    dm_cid = _open_dm(c, 1, 2)

    def _send_one(idx: int) -> int:
        dto, created = store.send_message(1, dm_cid, msg_type="text", content=f"并发-{idx}")
        assert created is True
        return dto["seq"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        seqs = list(pool.map(_send_one, range(8)))
    assert sorted(seqs) == list(range(1, 9))

    # 2. 删除用户 2 的 users 行后拉取消息：sender_name / reply_to.sender_name 回落「已注销用户」
    m_bob = store.send_message(2, dm_cid, msg_type="text", content="bob 遗言")[0]
    m_reply = store.send_message(
        1, dm_cid, msg_type="text", content="回复 bob", reply_to_id=m_bob["id"]
    )[0]
    with sqlite3.connect(str(kg_dir / "knowledge.db")) as kconn:
        kconn.execute("DELETE FROM users WHERE id = 2")
        kconn.commit()
    msgs = c.get(f"/api/v1/im/conversations/{dm_cid}/messages", headers=_hdr(1)).json()["items"]
    by_id = {m["id"]: m for m in msgs}
    assert by_id[m_bob["id"]]["sender_name"] == "已注销用户"
    assert by_id[m_reply["id"]]["reply_to"]["sender_name"] == "已注销用户"

    # 3. library_group：协作者 Carol 发消息超时 >120s，库所有者 Alice 仍可撤回；随后删库自动归档只读
    lib = lib_store.create_library(1, "协作群撤回测试", subject="CS", visibility="private")
    # 建第二库以便后续可删此库（防 DeleteLastLibraryError）
    lib_store.create_library(1, "保留默认库", subject="CS", visibility="private")
    with sqlite3.connect(str(kg_dir / "knowledge.db")) as kconn:
        kconn.execute(
            "INSERT INTO library_members (library_id, user_id, role, invited_by)"
            " VALUES (?, 3, 'editor', 1)",
            (lib["id"],),
        )
        kconn.commit()
    lg_cid = c.post(
        f"/api/v1/im/conversations/library/{lib['id']}", headers=_hdr(3)
    ).json()["conversation"]["id"]

    m_carol = c.post(
        f"/api/v1/im/conversations/{lg_cid}/messages",
        headers=_hdr(3),
        json={"msg_type": "text", "content": "carol 发言", "mention_all": True},
    ).json()["message"]
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=180)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with store._write_tx() as conn:
        conn.execute("UPDATE im_messages SET created_at = ? WHERE id = ?", (old_ts, m_carol["id"]))
    # Carol 自己超时撤回失败 400 E-IM-008
    assert c.post(f"/api/v1/im/messages/{m_carol['id']}/recall", headers=_hdr(3)).status_code == 400
    # 库所有者 Alice 随时撤回成功 200
    r_own = c.post(f"/api/v1/im/messages/{m_carol['id']}/recall", headers=_hdr(1))
    assert r_own.status_code == 200
    assert r_own.json()["message"]["recalled_by"] == 1

    # 删除知识库后，协作群自动归档：仍可拉历史消息，但发消息/传附件返回 400 E-IM-006
    lib_store.delete_library(lib["id"], owner_id=1)
    r_hist = c.get(f"/api/v1/im/conversations/{lg_cid}/messages", headers=_hdr(3))
    assert r_hist.status_code == 200
    assert c.post(
        f"/api/v1/im/conversations/{lg_cid}/messages",
        headers=_hdr(3),
        json={"msg_type": "text", "content": "归档禁发"},
    ).status_code == 400


# ══════════════════════════════════════════════════════════════════
#  Slice 3: 统一 SSE 通道 /api/v1/knowledge/events 鉴权、实时推送与保活淘汰
# ══════════════════════════════════════════════════════════════════


def test_sse_knowledge_events_auth_bearer_query_headers_and_realtime_im_events(
    tmp_path, monkeypatch
):
    """验证 /api/v1/knowledge/events 支持 Bearer 优先 + ?token= 兼容、必带防缓存头、接收 4 类 im_* 事件。"""
    import asyncio
    import json
    from jose import jwt

    from app.api.v1 import knowledge as kn_api
    from app.core.im.store import ImStore
    from app.main import app

    kg_dir = tmp_path / "knowledge"
    kg = KnowledgeGraph(user_id=1, data_dir=kg_dir)
    with kg._conn:
        for uid, uname in ((1, "alice"), (2, "bob")):
            kg._conn.execute(
                "INSERT OR IGNORE INTO users (id, username, password_hash, status, role)"
                " VALUES (?, ?, 'h', 'active', 'user')",
                (uid, uname),
            )
        kg._conn.execute(
            "INSERT OR IGNORE INTO users (id, username, password_hash, status, role)"
            " VALUES (7, 'disabled_u', 'h', 'disabled', 'user')"
        )
    kg.close()

    monkeypatch.setattr(auth_mod, "_users_db_path", lambda: kg_dir / "knowledge.db")

    # 1. HTTP 级鉴权失败与优先级校验（无 token / 非法 Bearer / 非法 query / 禁用用户）
    client = TestClient(app)
    r_no_auth = client.get("/api/v1/knowledge/events")
    assert r_no_auth.status_code == 401
    assert "E-AUTH-005" in r_no_auth.json()["detail"]

    r_bad_bearer = client.get(
        "/api/v1/knowledge/events", headers={"Authorization": "Bearer not-a-jwt"}
    )
    assert r_bad_bearer.status_code == 401
    assert "E-AUTH-005" in r_bad_bearer.json()["detail"]

    r_bad_query = client.get("/api/v1/knowledge/events?token=not-a-jwt")
    assert r_bad_query.status_code == 401
    assert "E-AUTH-005" in r_bad_query.json()["detail"]

    # 禁用账号返回 403
    r_disabled = client.get(
        "/api/v1/knowledge/events",
        headers={"Authorization": f"Bearer {create_access_token(7)}"},
    )
    assert r_disabled.status_code == 403

    # 2. Bearer 优先与 ?token= 兼容的 StreamingResponse 响应头 + 4 类 im_* 实时推送与 wire 格式
    async def _verify_stream():
        _reset_event_bus()

        tok1 = create_access_token(1)
        # 2a. Bearer 头优先（即使 ?token= 是垃圾，也优先取 Bearer 并鉴权成功）
        uid_b, exp_b = kn_api._get_sse_auth(
            authorization=f"Bearer {tok1}", token="ignored-garbage"
        )
        assert uid_b == 1 and exp_b > time.time()

        # 2b. 仅 ?token= 兼容 Web EventSource
        uid_q, exp_q = kn_api._get_sse_auth(authorization=None, token=tok1)
        assert uid_q == 1 and exp_q > time.time()

        # 2c. 调用路由函数检查响应头与 4 类 im_* 事件真实流式输出
        resp = await kn_api.knowledge_events(auth=(uid_b, exp_b))
        assert resp.media_type == "text/event-stream"
        assert resp.headers.get("cache-control") == "no-cache"
        assert resp.headers.get("x-accel-buffering") == "no"

        received: list[str] = []

        async def _reader():
            async for chunk in resp.body_iterator:
                text = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
                if text.startswith(":"):
                    continue
                received.append(text)
                if len(received) >= 4:
                    break

        task = asyncio.create_task(_reader())
        await asyncio.sleep(0.05)

        # 推送 4 类 IM 瞬态事件（persist=False）
        event_bus.notify(
            1,
            event_bus.IM_MESSAGE_CREATED,
            {"conversation_id": "conv_1", "message": {"id": "m1"}},
            persist=False,
        )
        event_bus.notify(
            1,
            event_bus.IM_MESSAGE_RECALLED,
            {"conversation_id": "conv_1", "message_id": "m1", "seq": 1},
            persist=False,
        )
        event_bus.notify(
            1,
            event_bus.IM_CONVERSATION_UPDATED,
            {"action": "read_synced", "conversation_id": "conv_1", "last_read_seq": 1},
            persist=False,
        )
        event_bus.notify(
            1,
            event_bus.IM_FRIEND_EVENT,
            {"action": "request_received", "user_id": 2, "username": "bob"},
            persist=False,
        )
        await asyncio.wait_for(task, timeout=2.0)
        await resp.body_iterator.aclose()
        assert 1 not in event_bus._active_subs

        # 校验 wire 格式：每帧均为 `data: {"type": ...}\n\n`，绝不发送 `event:` 行
        parsed = []
        for frame in received:
            assert frame.startswith("data: ") and frame.endswith("\n\n")
            assert "\nevent:" not in frame and not frame.startswith("event:")
            parsed.append(json.loads(frame[len("data: ") :].strip()))

        assert [p["type"] for p in parsed] == [
            "im_message_created",
            "im_message_recalled",
            "im_conversation_updated",
            "im_friend_event",
        ]

        # 3. 每 4 次保活心跳复核 JWT exp：过期后立即断开并清理 _active_subs
        short_exp = time.time() + 0.03
        gen_exp = kn_api._authenticated_event_stream(
            user_id=1, token_exp=short_exp, heartbeat_seconds=0.015
        )
        frames_exp = []
        async for f in gen_exp:
            frames_exp.append(f)
        # 4 次心跳内退出且无泄露
        assert len(frames_exp) <= 4
        assert 1 not in event_bus._active_subs

        # 4. 每 4 次保活心跳复核 _ensure_user_active：账号在连接期间被禁用立即断开
        far_exp = jwt.decode(
            tok1, auth_mod.SECRET_KEY, algorithms=[auth_mod.ALGORITHM]
        )["exp"]
        gen_dis = kn_api._authenticated_event_stream(
            user_id=2, token_exp=float(far_exp), heartbeat_seconds=0.015
        )
        frames_dis = []
        first_hb = await asyncio.wait_for(gen_dis.__anext__(), timeout=1.0)
        assert first_hb.startswith(":")
        frames_dis.append(first_hb)
        # 在连接存活期间禁用用户 2
        with sqlite3.connect(str(kg_dir / "knowledge.db")) as kconn:
            kconn.execute("UPDATE users SET status = 'disabled' WHERE id = 2")
            kconn.commit()
        async for f in gen_dis:
            frames_dis.append(f)
        assert len(frames_dis) <= 4
        assert 2 not in event_bus._active_subs

        # 5. _EVICTED_SENTINEL 淘汰优雅关闭，零残留订阅计数
        gen_evict = kn_api._authenticated_event_stream(
            user_id=1, token_exp=float(far_exp), heartbeat_seconds=5.0
        )
        evict_done = asyncio.create_task(gen_evict.__anext__())
        await asyncio.sleep(0.03)
        assert event_bus._active_subs.get(1) == 1
        q_target = next(iter(event_bus._user_queues[1]))
        event_bus._evict_queue(q_target)
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(evict_done, timeout=1.0)
        assert 1 not in event_bus._active_subs
        assert 1 not in event_bus._user_queues

    try:
        asyncio.run(asyncio.wait_for(_verify_stream(), timeout=5.0))
    finally:
        _reset_event_bus()
    # 确保未触碰真实 data/im（ImStore 仅用于引用验证）
    assert ImStore is not None


def test_sse_knowledge_events_e2e_http_bearer_and_query_with_live_message(
    im_msg_env, monkeypatch
):
    """端到端 ASGI SSE：Bearer 头与 ?token= 均可建立 200 事件流并实时收到线程池 POST /messages 推送。"""
    import asyncio
    import json
    import threading

    from app.api.v1 import knowledge as kn_api

    app = im_msg_env["app"]
    # 仅恢复 event_bus.notify 为真实实现，完整保留 conftest 与限流器等全部测试隔离
    monkeypatch.setattr(event_bus, "notify", im_msg_env["real_notify"])

    sync_client = TestClient(app)
    cid = _open_dm(sync_client, 1, 2)

    async def _run_sse_round(
        *, headers: list[tuple[bytes, bytes]], query_string: bytes, expected_text: str
    ):
        _reset_event_bus()

        started = asyncio.Event()
        got_event_ev = asyncio.Event()
        disconnect_ev = asyncio.Event()
        resp_status: dict = {}
        resp_headers: dict[str, str] = {}
        received_events: list[dict] = []

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/knowledge/events",
            "raw_path": b"/api/v1/knowledge/events",
            "query_string": query_string,
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }

        async def _receive():
            await disconnect_ev.wait()
            return {"type": "http.disconnect"}

        async def _send(message: dict):
            if message["type"] == "http.response.start":
                resp_status["code"] = message["status"]
                for k, v in message.get("headers") or ():
                    resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
                started.set()
            elif message["type"] == "http.response.body":
                body = message.get("body") or b""
                text = body.decode("utf-8")
                for line in text.splitlines():
                    if line.startswith("data: "):
                        received_events.append(json.loads(line[len("data: ") :]))
                        got_event_ev.set()

        asgi_task = asyncio.create_task(app(scope, _receive, _send))
        await asyncio.wait_for(started.wait(), timeout=2.0)
        # 给 subscribe() 一帧时间完成队列登记
        await asyncio.sleep(0.05)

        # 在同步工作线程中调用 POST /messages（真实模拟 FastAPI sync 路由线程池 → 主事件循环推送）
        send_errors: list[Exception] = []

        def _post_in_thread():
            try:
                r = sync_client.post(
                    f"/api/v1/im/conversations/{cid}/messages",
                    headers=_hdr(1),
                    json={"msg_type": "text", "content": expected_text},
                )
                assert r.status_code == 201, r.text
            except Exception as exc:  # noqa: BLE001
                send_errors.append(exc)

        t = threading.Thread(target=_post_in_thread)
        t.start()
        t.join(timeout=3.0)
        assert not send_errors, send_errors

        await asyncio.wait_for(got_event_ev.wait(), timeout=2.0)
        disconnect_ev.set()
        await asyncio.wait_for(asgi_task, timeout=2.0)

        assert resp_status["code"] == 200
        assert "text/event-stream" in resp_headers["content-type"]
        assert resp_headers["cache-control"] == "no-cache"
        assert resp_headers["x-accel-buffering"] == "no"
        assert len(received_events) == 1
        ev = received_events[0]
        assert ev["type"] == "im_message_created"
        assert ev["conversation_id"] == cid
        assert ev["message"]["content"] == expected_text
        assert 2 not in event_bus._active_subs

    async def _run_all():
        tok_bob = create_access_token(2)
        # 1) Authorization: Bearer 头连接（Android 专用）
        await _run_sse_round(
            headers=[(b"authorization", f"Bearer {tok_bob}".encode("ascii"))],
            query_string=b"",
            expected_text="Bearer 实时推送",
        )
        # 2) ?token= 查询参数连接（Web EventSource 兼容）
        await _run_sse_round(
            headers=[],
            query_string=f"token={tok_bob}".encode("ascii"),
            expected_text="Query 实时推送",
        )
        assert kn_api._SSE_RECHECK_HEARTBEATS == 4

    try:
        asyncio.run(asyncio.wait_for(_run_all(), timeout=5.0))
    finally:
        _reset_event_bus()


def test_card_transient_sqlite_error_returns_503_and_unparseable_recall_fails_closed(
    im_msg_env, monkeypatch
):
    """knowledge.db 瞬态 sqlite3.OperationalError 时 library_card/node_card 均返回 503；损坏 created_at 撤回 fail-closed。"""
    from app.core.im import messages as msg_mod

    c = im_msg_env["client"]
    lib_store = im_msg_env["lib_store"]
    store = im_msg_env["im_store"]
    cid = _open_dm(c, 1, 2)
    pub_lib = lib_store.create_library(1, "公开算法库", subject="CS", visibility="public")

    def _boom_resolve(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    # 1. resolve_library_access 抛出 sqlite3.OperationalError → library_card 与 node_card 均返回 503
    monkeypatch.setattr(msg_mod, "resolve_library_access", _boom_resolve)
    r_lib_503 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "library_card", "library_id": pub_lib["id"]},
    )
    assert r_lib_503.status_code == 503
    assert "E-COMM-004" in r_lib_503.json()["detail"]

    r_node_503 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "node_card", "library_id": pub_lib["id"], "node_id": "n1"},
    )
    assert r_node_503.status_code == 503
    assert "E-COMM-004" in r_node_503.json()["detail"]

    # 2. lib_store.get_library 抛出 sqlite3.OperationalError → library_card 返回 503
    monkeypatch.setattr(msg_mod, "resolve_library_access", access_mod.resolve_library_access)

    def _boom_get_library(*args, **kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(lib_store, "get_library", _boom_get_library)
    r_get_503 = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "library_card", "library_id": pub_lib["id"]},
    )
    assert r_get_503.status_code == 503
    assert "E-COMM-004" in r_get_503.json()["detail"]

    # 3. 非群主撤回 created_at 损坏/无法解析的消息 → fail-closed 返 400 [E-IM-008]
    sent = c.post(
        f"/api/v1/im/conversations/{cid}/messages",
        headers=_hdr(1),
        json={"msg_type": "text", "content": "时间损坏测试"},
    ).json()["message"]
    with store._write_tx() as conn:
        conn.execute(
            "UPDATE im_messages SET created_at = 'not-a-timestamp' WHERE id = ?",
            (sent["id"],),
        )
    r_bad_ts = c.post(f"/api/v1/im/messages/{sent['id']}/recall", headers=_hdr(1))
    assert r_bad_ts.status_code == 400
    assert "E-IM-008" in r_bad_ts.json()["detail"]

