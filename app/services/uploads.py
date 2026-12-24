"""上传阶段的同步校验（在 Web 进程中，只做廉价检查；真正的转换在子进程）。"""
from __future__ import annotations

import re
from pathlib import Path

from app.services.importers.common import (
    ALLOWED_UPLOAD_IMAGE_FORMATS,
    ImportFailure,
    Limits,
    check_zip_safety,
)

DOC_FORMATS = {".md": "md", ".markdown": "md", ".docx": "docx", ".pdf": "pdf"}
DOC_MIME = {
    "md": "text/markdown",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class UploadError(Exception):
    """可直接展示的上传校验错误；status 为建议的 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def display_name(filename: str) -> str:
    """仅用于显示的文件名：取最后一段、去掉控制字符，不参与任何磁盘路径。"""
    name = (filename or "").replace("\\", "/").split("/")[-1]
    name = CONTROL_RE.sub("", name).strip()
    return (name or "未命名文件")[:255]


def detect_format(filename: str) -> str:
    ext = Path(display_name(filename)).suffix.lower()
    if ext == ".doc":
        raise UploadError("暂不支持旧版 .doc 文件。请先用 Word 另存为 .docx 后重新上传。")
    fmt = DOC_FORMATS.get(ext)
    if fmt is None:
        raise UploadError("不支持的文件类型。第一版支持 .docx、.pdf、.md（Markdown）。")
    return fmt


def sniff_document(path: Path, fmt: str, limits: Limits) -> None:
    """按内容校验，而不只看扩展名。"""
    with open(path, "rb") as handle:
        head = handle.read(1024)
    if not head:
        raise UploadError("文件是空的。")
    if fmt == "pdf":
        if b"%PDF-" not in head:
            raise UploadError("文件内容不是有效的 PDF，请确认文件没有被改名或损坏。")
    elif fmt == "docx":
        if not head.startswith(b"PK\x03\x04"):
            raise UploadError("文件内容不是有效的 .docx 文档，请确认文件没有被改名或损坏。")
        try:
            check_zip_safety(path, limits, deep=False)
        except ImportFailure as exc:
            raise UploadError(exc.message) from None
    else:  # md
        if head.startswith((b"%PDF", b"PK\x03\x04", b"\x89PNG", b"\xff\xd8\xff")) or b"\x00" in head:
            raise UploadError("文件内容不是文本，扩展名与实际格式不符。")
        try:
            path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise UploadError("Markdown 文件必须是 UTF-8 编码，请另存为 UTF-8 后重试。") from None


def sniff_image(path: Path, limits: Limits) -> None:
    """用 Pillow 只读取头信息，检查格式与像素规模（不解码整张图）。"""
    from PIL import Image, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = limits.max_image_pixels
    try:
        with Image.open(path) as image:
            fmt = (image.format or "").upper()
            width, height = image.size
    except Image.DecompressionBombError:
        raise UploadError("图片像素尺寸过大，请缩小后再上传。") from None
    except (UnidentifiedImageError, OSError, ValueError):
        raise UploadError("图片无法识别或已损坏，仅支持 PNG、JPEG、WebP。") from None
    if fmt not in ALLOWED_UPLOAD_IMAGE_FORMATS:
        raise UploadError("图片格式不受支持，仅支持 PNG、JPEG、WebP（不接受 SVG、GIF 等）。")
    if width * height > limits.max_image_pixels:
        raise UploadError("图片像素尺寸过大。")
