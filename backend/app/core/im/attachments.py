r"""IM 安全流式附件上传、鉴权下载与孤儿清理 Mixin（`im-messages-realtime`）。

核心安全不变量（见 `spec/SPEC-im-messages-realtime.md` §5）：
- 64 KB 流式写入临时文件，读取字节超限（图片 10 MB / 文件 20 MB）立即中止删临时文件并返 `413 [E-IM-009]`；
- 图片必须通过 Pillow `Image.open` + 格式白名单 + `width * height <= 25_000_000` + `verify()`；
- 扩展名严格白名单（禁止 `.js`/`.html`/`.htm`/`.svg`/`.exe`/`.bat`/`.cmd`/`.ps1`/`.sh`/`.msi`）；
- 文件名按 `/` 和 `\` 截 basename、剥离控制字符与 bidi 字符（`\u202a-\u202e` / `\u2066-\u2069` 等）、限 120 字符；
- 单用户未绑定孤儿附件上限 20 个（超出返 `429 [E-IM-012]`）；
- 下载强制校验活跃成员、`message_id IS NOT NULL`（除非 `uploader_id == actor`）、关联消息 `is_recalled == 0`、
  严格路径边界 `!= resolved_root`，并输出 `nosniff`、`CSP default-src 'none'; sandbox` 与 RFC 5987 头；
- `prune_orphan_attachments() -> int`：DB 24h 孤儿行清理 + 磁盘 600s 残留文件对账与空目录清理。
"""
from __future__ import annotations

import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from PIL import Image, UnidentifiedImageError

from app.core.error_codes import ErrorCode
from app.core.im._common import (
    ImError,
    ImRateLimitedError,
    _assert_dm_sendable,
    _is_safe_path_segment,
    _parse_iso_ts,
    _peer_from_pair_key,
    _resolve_contained_path,
    _resolve_conv_access,
    _safe_unlink_rel_path,
    _utc_iso_now,
    logger,
)

STREAM_CHUNK_SIZE = 64 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_FILENAME_LEN = 120
MAX_UNBOUND_ATTACHMENTS_PER_USER = 20

ORPHAN_DB_MAX_AGE_SECONDS = 24 * 3600.0
ORPHAN_DISK_MIN_AGE_SECONDS = 600.0

IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".txt",
        ".md",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".csv",
        ".json",
        ".zip",
        ".py",
        ".ts",
        ".java",
        ".kt",
        ".c",
        ".cpp",
        ".h",
    }
)

_ALLOWED_PIL_FORMATS: dict[str, str] = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}

_FILE_MIME_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".csv": "text/csv",
    ".json": "application/json",
    ".zip": "application/zip",
    ".py": "text/plain",
    ".ts": "text/plain",
    ".java": "text/plain",
    ".kt": "text/plain",
    ".c": "text/plain",
    ".cpp": "text/plain",
    ".h": "text/plain",
}

# 剥离 ASCII/C1 控制字符与 Unicode 双向控制字符（防 RLO 伪装扩展名）
_STRIP_FILENAME_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_ASCII_SAFE_RE = re.compile(r"[^A-Za-z0-9._ -]")


def sanitize_filename(raw_name: Optional[str]) -> str:
    """按 `/` 与 `\\` 截 basename，剥离控制与 bidi 字符，并将总长截断至 ≤ 120 字符（保扩展名）。"""
    text = str(raw_name or "")
    # 先剥离控制与 bidi 字符，再按任意路径分隔符取 basename
    parts = re.split(r"[/\\]", text)
    base = parts[-1] if parts else ""
    base = _STRIP_FILENAME_RE.sub("", base).strip()
    # 拒绝纯点名（`.` / `..`）
    if base in ("", ".", ".."):
        return ""
    if len(base) <= MAX_FILENAME_LEN:
        return base
    p = Path(base)
    ext = p.suffix
    if ext and len(ext) < MAX_FILENAME_LEN:
        stem = base[: -len(ext)]
        keep = MAX_FILENAME_LEN - len(ext)
        trimmed = stem[:keep].rstrip(" .")
        return f"{trimmed or 'file'}{ext}"
    return base[:MAX_FILENAME_LEN]


def build_content_disposition(filename: str) -> str:
    """构造严格合规的 RFC 5987 `Content-Disposition: attachment` 纯 ASCII 头。"""
    clean = sanitize_filename(filename) or "download"
    p = Path(clean)
    ext = _ASCII_SAFE_RE.sub("", p.suffix)
    stem = _ASCII_SAFE_RE.sub("_", p.stem).strip(" .")
    ascii_name = f"{stem or 'download'}{ext}"
    ascii_name = ascii_name.replace('"', "_").replace("\\", "_").replace(";", "_")
    encoded = quote(clean, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'


def resolve_attachment_kind(filename: str, requested_kind: str = "auto") -> tuple[str, str]:
    """按安全扩展名白名单解析 `(resolved_kind, ext)`；不合法抛 400/415 [E-IM-009]。"""
    req = (requested_kind or "auto").strip().lower()
    if req not in ("auto", "image", "file"):
        raise ImError(
            ErrorCode.IM_ATTACHMENT_INVALID,
            f"无效的附件类型：{requested_kind}",
            status_code=400,
        )
    ext = Path(filename).suffix.lower()
    if req == "auto":
        if ext in IMAGE_EXTENSIONS:
            return "image", ext
        if ext in FILE_EXTENSIONS:
            return "file", ext
        raise ImError(
            ErrorCode.IM_ATTACHMENT_INVALID,
            f"不支持的文件类型：{ext or '无扩展名'}",
            status_code=415,
        )
    if req == "image":
        if ext not in IMAGE_EXTENSIONS:
            raise ImError(
                ErrorCode.IM_ATTACHMENT_INVALID,
                f"不支持的图片格式：{ext or '无扩展名'}",
                status_code=415,
            )
        return "image", ext
    if ext not in FILE_EXTENSIONS:
        raise ImError(
            ErrorCode.IM_ATTACHMENT_INVALID,
            f"不支持的文件类型：{ext or '无扩展名'}",
            status_code=415,
        )
    return "file", ext


def validate_image_file(file_path: Path) -> tuple[str, int, int]:
    """使用 Pillow 校验真实图片格式、像素总数 ≤ 25MP 与结构完整性，返回 `(mime_type, width, height)`。"""
    try:
        with Image.open(file_path) as img:
            fmt = (img.format or "").upper()
            if fmt not in _ALLOWED_PIL_FORMATS:
                raise ImError(
                    ErrorCode.IM_ATTACHMENT_INVALID,
                    f"不支持的图片编码格式：{fmt or 'unknown'}",
                    status_code=415,
                )
            width, height = img.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise ImError(
                    ErrorCode.IM_ATTACHMENT_INVALID,
                    "图片尺寸非法或超过 2500 万像素上限",
                    status_code=400,
                )
            img.verify()
            return _ALLOWED_PIL_FORMATS[fmt], int(width), int(height)
    except ImError:
        raise
    except (
        Image.DecompressionBombError,
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
    ) as exc:
        raise ImError(
            ErrorCode.IM_ATTACHMENT_INVALID,
            f"无效或损坏的图片文件：{exc}",
            status_code=400,
        ) from exc


def read_image_dimensions(file_path: Path) -> tuple[int, int]:
    """快速只读解析磁盘图片头宽高（不解码像素）。"""
    with Image.open(file_path) as img:
        w, h = img.size
        return int(w), int(h)


@dataclass(frozen=True)
class PreparedAttachmentUpload:
    attachment_id: str
    conversation_id: str
    uploader_id: int
    kind: str
    filename: str
    ext: str
    max_bytes: int
    conv_dir: Path
    temp_path: Path
    final_path: Path
    rel_path: str


@dataclass(frozen=True)
class ResolvedAttachmentDownload:
    attachment_id: str
    conversation_id: str
    kind: str
    filename: str
    mime_type: str
    file_path: Path
    size_bytes: int


def _unlink_quiet(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


class _AttachmentsMixin:
    def prepare_attachment_upload(
        self,
        actor_id: int,
        conversation_id: str,
        *,
        raw_filename: Optional[str],
        kind: str = "auto",
    ) -> PreparedAttachmentUpload:
        """上传前快速校验：成员/归档/DM隐私/未绑定上限20/文件名消毒/白名单扩展名。"""
        aid = int(actor_id)
        cid = (conversation_id or "").strip()
        if not cid or not _is_safe_path_segment(cid):
            raise ImError(ErrorCode.IM_CONVERSATION_NOT_FOUND, "会话不存在", status_code=404)

        clean_name = sanitize_filename(raw_filename)
        if not clean_name:
            raise ImError(ErrorCode.IM_ATTACHMENT_INVALID, "文件名无效", status_code=400)
        resolved_kind, ext = resolve_attachment_kind(clean_name, kind)

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            access = _resolve_conv_access(self, conn, aid, cid, require_not_archived=True)
            _assert_dm_sendable(self, conn, access.conv, aid)
            unbound = int(
                conn.execute(
                    "SELECT COUNT(*) FROM im_attachments"
                    " WHERE uploader_id = ? AND message_id IS NULL",
                    (aid,),
                ).fetchone()[0]
                or 0
            )
            if unbound >= MAX_UNBOUND_ATTACHMENTS_PER_USER:
                raise ImRateLimitedError(
                    retry_after=60,
                    detail=f"未发送的临时附件数量已达上限（{MAX_UNBOUND_ATTACHMENTS_PER_USER} 个）",
                )

        att_id = f"att_{secrets.token_hex(8)}"
        files_root = self.files_dir  # type: ignore[attr-defined]
        conv_dir = files_root / cid
        final_path = conv_dir / f"{att_id}{ext}"
        temp_path = conv_dir / f".tmp_{att_id}_{secrets.token_hex(4)}"
        rel_path = f"{cid}/{att_id}{ext}"
        max_bytes = MAX_IMAGE_BYTES if resolved_kind == "image" else MAX_FILE_BYTES
        return PreparedAttachmentUpload(
            attachment_id=att_id,
            conversation_id=cid,
            uploader_id=aid,
            kind=resolved_kind,
            filename=clean_name,
            ext=ext,
            max_bytes=max_bytes,
            conv_dir=conv_dir,
            temp_path=temp_path,
            final_path=final_path,
            rel_path=rel_path,
        )

    def finalize_attachment_upload(
        self,
        prepared: PreparedAttachmentUpload,
        *,
        size_bytes: int,
    ) -> dict:
        """校验图片（如适用）、原子落盘，并在 `BEGIN IMMEDIATE` 中二次校验后入库。"""
        if size_bytes <= 0:
            _unlink_quiet(prepared.temp_path)
            raise ImError(ErrorCode.IM_ATTACHMENT_INVALID, "不能上传空文件", status_code=400)
        if size_bytes > prepared.max_bytes:
            _unlink_quiet(prepared.temp_path)
            raise ImError(
                ErrorCode.IM_ATTACHMENT_INVALID, "附件大小超过上限", status_code=413
            )

        width: Optional[int] = None
        height: Optional[int] = None
        try:
            if prepared.kind == "image":
                mime_type, width, height = validate_image_file(prepared.temp_path)
            else:
                mime_type = _FILE_MIME_TYPES.get(prepared.ext, "application/octet-stream")
        except BaseException:
            _unlink_quiet(prepared.temp_path)
            raise

        # 事务前先只读查询 knowledge.db 所需状态，缩短 im.db 写锁持有时间
        preloaded_live: Optional[tuple[Optional[dict], bool]] = None
        peer_info: Optional[dict] = None
        peer_checked = False
        with closing(self._connect()) as rconn:  # type: ignore[attr-defined]
            conv_meta = rconn.execute(
                "SELECT type, library_id, dm_pair_key FROM im_conversations WHERE id = ?",
                (prepared.conversation_id,),
            ).fetchone()
            if conv_meta is not None:
                if str(conv_meta["type"]) == "library_group" and conv_meta["library_id"]:
                    preloaded_live = self._query_library_live_state_ro(  # type: ignore[attr-defined]
                        str(conv_meta["library_id"])
                    )
                elif str(conv_meta["type"]) == "dm":
                    peer_id = _peer_from_pair_key(conv_meta["dm_pair_key"], prepared.uploader_id)
                    if peer_id is not None:
                        peer_info = self.get_active_user(peer_id)  # type: ignore[attr-defined]
                        peer_checked = True

        moved = False
        now_iso = _utc_iso_now()
        try:
            os.replace(prepared.temp_path, prepared.final_path)
            moved = True
            with self._write_tx() as conn:  # type: ignore[attr-defined]
                access = _resolve_conv_access(
                    self,
                    conn,
                    prepared.uploader_id,
                    prepared.conversation_id,
                    require_not_archived=True,
                    preloaded_live=preloaded_live,
                )
                _assert_dm_sendable(
                    self,
                    conn,
                    access.conv,
                    prepared.uploader_id,
                    peer_info=peer_info,
                    peer_checked=peer_checked,
                )
                unbound = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM im_attachments"
                        " WHERE uploader_id = ? AND message_id IS NULL",
                        (prepared.uploader_id,),
                    ).fetchone()[0]
                    or 0
                )
                if unbound >= MAX_UNBOUND_ATTACHMENTS_PER_USER:
                    raise ImRateLimitedError(
                        retry_after=60,
                        detail=f"未发送的临时附件数量已达上限（{MAX_UNBOUND_ATTACHMENTS_PER_USER} 个）",
                    )

                conn.execute(
                    """
                    INSERT INTO im_attachments (
                        id, conversation_id, uploader_id, kind,
                        filename, mime_type, size_bytes, rel_path, message_id, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (
                        prepared.attachment_id,
                        prepared.conversation_id,
                        prepared.uploader_id,
                        prepared.kind,
                        prepared.filename,
                        mime_type,
                        int(size_bytes),
                        prepared.rel_path,
                        now_iso,
                    ),
                )
        except BaseException:
            if moved:
                _unlink_quiet(prepared.final_path)
            else:
                _unlink_quiet(prepared.temp_path)
            raise

        result: dict = {
            "attachment_id": prepared.attachment_id,
            "conversation_id": prepared.conversation_id,
            "kind": prepared.kind,
            "filename": prepared.filename,
            "mime_type": mime_type,
            "size_bytes": int(size_bytes),
        }
        if prepared.kind == "image" and width is not None and height is not None:
            result["width"] = width
            result["height"] = height
        return result

    def resolve_attachment_download(
        self, actor_id: int, attachment_id: str
    ) -> ResolvedAttachmentDownload:
        """鉴权并定位可下载的附件文件（成员校验 + 未绑定越权 404 + 撤回 404 + 路径包含校验）。"""
        aid = int(actor_id)
        att_id = (attachment_id or "").strip()
        if not att_id:
            raise ImError(ErrorCode.IM_ATTACHMENT_NOT_FOUND, "附件不存在", status_code=404)

        with closing(self._connect()) as conn:  # type: ignore[attr-defined]
            att = conn.execute(
                "SELECT * FROM im_attachments WHERE id = ?", (att_id,)
            ).fetchone()
            if att is None:
                raise ImError(ErrorCode.IM_ATTACHMENT_NOT_FOUND, "附件不存在", status_code=404)

            conv_id = str(att["conversation_id"])
            # 先校验活跃成员（归档会话允许原成员只读下载历史附件）
            _resolve_conv_access(self, conn, aid, conv_id, require_not_archived=False)

            msg_id = att["message_id"]
            if msg_id is None:
                if int(att["uploader_id"]) != aid:
                    raise ImError(
                        ErrorCode.IM_ATTACHMENT_NOT_FOUND, "附件不存在或不可访问", status_code=404
                    )
            else:
                msg = conn.execute(
                    "SELECT is_recalled FROM im_messages WHERE id = ? AND conversation_id = ?",
                    (str(msg_id), conv_id),
                ).fetchone()
                if msg is None or int(msg["is_recalled"]) != 0:
                    raise ImError(
                        ErrorCode.IM_ATTACHMENT_NOT_FOUND, "附件所属消息已撤回或不存在", status_code=404
                    )

            rel_path = str(att["rel_path"] or "")
            resolved = _resolve_contained_path(self.files_dir, rel_path)  # type: ignore[attr-defined]
            if resolved is None or not resolved.is_file():
                raise ImError(ErrorCode.IM_ATTACHMENT_NOT_FOUND, "附件文件不存在", status_code=404)

            return ResolvedAttachmentDownload(
                attachment_id=str(att["id"]),
                conversation_id=conv_id,
                kind=str(att["kind"]),
                filename=str(att["filename"]),
                mime_type=str(att["mime_type"]),
                file_path=resolved,
                size_bytes=int(att["size_bytes"] or 0),
            )

    def prune_orphan_attachments(
        self,
        *,
        db_max_age_seconds: float = ORPHAN_DB_MAX_AGE_SECONDS,
        disk_min_age_seconds: float = ORPHAN_DISK_MIN_AGE_SECONDS,
        now: Optional[float] = None,
    ) -> int:
        """清理孤儿附件（DB 超 24h 未绑定行 + 磁盘超 600s 未登记残留与空目录），返回清理总数 `int`。"""
        db_exists = self.db_path.exists()  # type: ignore[attr-defined]
        files_root: Path = self.files_dir  # type: ignore[attr-defined]
        files_exists = files_root.exists()
        if not db_exists and not files_exists:
            return 0

        now_ts = time.time() if now is None else float(now)
        db_cutoff = now_ts - float(db_max_age_seconds)
        disk_cutoff = now_ts - float(disk_min_age_seconds)

        deleted_db = 0
        rel_paths_to_unlink: list[str] = []

        # 1. BEGIN IMMEDIATE 删除 message_id IS NULL AND created_at < now - 24h 的 DB 行
        if db_exists:
            with self._write_tx() as conn:  # type: ignore[attr-defined]
                orphan_rows = conn.execute(
                    "SELECT id, rel_path, created_at FROM im_attachments WHERE message_id IS NULL"
                ).fetchall()
                stale_ids: list[str] = []
                for r in orphan_rows:
                    ts = _parse_iso_ts(r["created_at"])
                    if ts is not None and ts < db_cutoff:
                        stale_ids.append(str(r["id"]))
                        rel_paths_to_unlink.append(str(r["rel_path"] or ""))
                for i in range(0, len(stale_ids), 500):
                    batch = stale_ids[i : i + 500]
                    marks = ",".join("?" * len(batch))
                    cur = conn.execute(
                        f"DELETE FROM im_attachments WHERE id IN ({marks}) AND message_id IS NULL",
                        batch,
                    )
                    deleted_db += max(0, cur.rowcount)

            # 提交后尽力删盘
            for rel in rel_paths_to_unlink:
                _safe_unlink_rel_path(files_root, rel)

        # 2. 扫描 im/files/ 对账磁盘孤儿（不在 im_attachments.rel_path 且 mtime < now - 600s）
        deleted_disk = 0
        if files_root.exists():
            known_rel_paths: set[str] = set()
            if db_exists:
                with closing(self._connect()) as conn:  # type: ignore[attr-defined]
                    for r in conn.execute("SELECT rel_path FROM im_attachments").fetchall():
                        raw = str(r["rel_path"] or "").replace("\\", "/").lstrip("/")
                        if raw:
                            known_rel_paths.add(raw)

            resolved_root = files_root.resolve()
            for dirpath, _dirnames, filenames in os.walk(resolved_root, topdown=False):
                cur_dir = Path(dirpath)
                for fname in filenames:
                    fpath = cur_dir / fname
                    try:
                        rel_posix = fpath.resolve().relative_to(resolved_root).as_posix()
                    except (OSError, ValueError):
                        continue
                    if rel_posix in known_rel_paths:
                        continue
                    try:
                        st = fpath.stat()
                    except OSError:
                        continue
                    if st.st_mtime < disk_cutoff:
                        try:
                            fpath.unlink()
                            deleted_disk += 1
                        except OSError as exc:
                            logger.warning(
                                "清理磁盘孤儿附件失败 path=%s err=%s", rel_posix, exc
                            )

                # 清理空子目录（绝不删除 files 根目录本身）
                if cur_dir != resolved_root:
                    try:
                        if not any(cur_dir.iterdir()):
                            cur_dir.rmdir()
                    except OSError:
                        pass

        return int(deleted_db + deleted_disk)
