"""导入器共用工具：异常、ZIP 安全检查、图片校验与重编码、Markdown 扫描。

本模块会在独立转换子进程中运行，不依赖 Flask 或数据库。
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

MEDIA_PLACEHOLDER = "dezo-media:"
ALLOWED_UPLOAD_IMAGE_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
# DOCX 内嵌图片额外允许 GIF/BMP，统一转成 PNG 保存。
DOCX_EXTRA_IMAGE_FORMATS = {"GIF", "BMP"}
MIME_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


class ImportFailure(Exception):
    """可以直接展示给管理员的导入失败原因。code 为稳定的机器可读标识。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ImageOut:
    index: int
    path: str  # 子进程输出目录内的相对文件名
    mime: str
    original_name: str
    size: int


@dataclass
class ConversionResult:
    title: str = ""
    summary: str = ""
    markdown: str = ""
    images: list[ImageOut] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Limits:
    max_document_bytes: int
    max_image_bytes: int
    max_pdf_pages: int
    max_image_pixels: int
    max_zip_entries: int
    max_zip_uncompressed_bytes: int
    max_zip_ratio: int

    @classmethod
    def from_dict(cls, data: dict) -> "Limits":
        return cls(**{k: int(data[k]) for k in cls.__dataclass_fields__})  # type: ignore[attr-defined]


# ---------------- ZIP（DOCX）安全检查 ----------------
def _bad_zip_name(name: str) -> bool:
    if not name or "\\" in name or "\x00" in name:
        return True
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return True
    return ".." in PurePosixPath(name).parts


def check_zip_safety(path: Path, limits: Limits, deep: bool = False) -> None:
    """拒绝路径穿越、条目过多、解压体积过大或压缩比异常的 ZIP。

    deep=True 时实际流式解压并按真实字节数计数，防止伪造的头部大小信息。
    不会把任何条目写入磁盘。
    """
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ImportFailure("corrupt_file", "文件已损坏或不是有效的 .docx 文档。") from None
    except (OSError, ValueError):
        raise ImportFailure("corrupt_file", "无法读取该文件，请确认它是完整的 .docx 文档。") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > limits.max_zip_entries:
            raise ImportFailure("zip_limit", "文档内部结构异常（条目过多），已拒绝处理。")
        declared_total = 0
        for info in infos:
            if _bad_zip_name(info.filename):
                raise ImportFailure("zip_path", "文档内部包含不安全的路径，已拒绝处理。")
            declared_total += info.file_size
            if declared_total > limits.max_zip_uncompressed_bytes:
                raise ImportFailure("zip_limit", "文档解压后体积过大，已拒绝处理。")
            if info.file_size > 1024 * 1024 and info.compress_size > 0:
                if info.file_size / info.compress_size > limits.max_zip_ratio:
                    raise ImportFailure("zip_limit", "文档压缩比异常，疑似压缩炸弹，已拒绝处理。")
        names = {info.filename for info in infos}
        if "[Content_Types].xml" not in names or "word/document.xml" not in names:
            raise ImportFailure("not_docx", "这不是有效的 Word (.docx) 文档。")
        if deep:
            actual_total = 0
            for info in infos:
                if info.is_dir():
                    continue
                try:
                    with archive.open(info) as handle:
                        while True:
                            chunk = handle.read(1024 * 256)
                            if not chunk:
                                break
                            actual_total += len(chunk)
                            if actual_total > limits.max_zip_uncompressed_bytes:
                                raise ImportFailure("zip_limit", "文档解压后体积过大，已拒绝处理。")
                except (zipfile.BadZipFile, zlib_error, EOFError, NotImplementedError, RuntimeError):
                    raise ImportFailure("corrupt_file", "文档内部数据已损坏。") from None


try:  # zlib.error 在损坏的压缩流上抛出
    from zlib import error as zlib_error
except ImportError:  # pragma: no cover
    zlib_error = ValueError


# ---------------- 图片 ----------------
def process_image(raw: bytes, *, max_bytes: int, max_pixels: int, allow_extra: bool = False) -> tuple[bytes, str, tuple[int, int]]:
    """校验并重编码图片，返回（字节, mime, (宽, 高)）。拒绝 SVG 与未知格式。

    重编码会丢弃 EXIF、内嵌脚本及非图像数据。
    """
    from PIL import Image, ImageOps, UnidentifiedImageError

    if len(raw) > max_bytes:
        raise ImportFailure("image_too_large", f"图片超过 {max_bytes // (1024 * 1024)} MiB 的大小限制。")
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        probe = Image.open(io.BytesIO(raw))
        fmt = (probe.format or "").upper()
        width, height = probe.size
    except Image.DecompressionBombError:
        raise ImportFailure("image_too_large", "图片像素尺寸过大。") from None
    except (UnidentifiedImageError, OSError, ValueError):
        raise ImportFailure("bad_image", "图片无法识别或已损坏，仅支持 PNG、JPEG、WebP。") from None
    allowed = set(ALLOWED_UPLOAD_IMAGE_FORMATS) | (DOCX_EXTRA_IMAGE_FORMATS if allow_extra else set())
    if fmt not in allowed:
        raise ImportFailure("bad_image", "图片格式不受支持，仅支持 PNG、JPEG、WebP。")
    if width * height > max_pixels or width < 1 or height < 1:
        raise ImportFailure("image_too_large", "图片像素尺寸过大。")
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
        image = ImageOps.exif_transpose(image)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ImportFailure("bad_image", "图片数据已损坏，无法解码。") from None

    out = io.BytesIO()
    if fmt == "JPEG":
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.save(out, "JPEG", quality=90, optimize=True)
        mime = "image/jpeg"
    elif fmt == "WEBP":
        image = image.convert("RGBA") if image.mode in ("RGBA", "LA", "P") else image.convert("RGB")
        image.save(out, "WEBP", quality=90)
        mime = "image/webp"
    else:  # PNG / GIF / BMP → PNG
        if image.mode not in ("RGB", "RGBA", "L", "LA"):
            image = image.convert("RGBA" if "transparency" in image.info or image.mode == "P" else "RGB")
        image.save(out, "PNG", optimize=True)
        mime = "image/png"
    return out.getvalue(), mime, (width, height)


# ---------------- Markdown 扫描 ----------------
def scan_markdown(markdown_text: str) -> dict:
    """用与渲染相同的解析器找出图片引用与被拒绝的链接，用于生成警告。"""
    from markdown_it import MarkdownIt

    from app.services.rendering import _is_safe_link  # 轻量模块级函数，无 Flask 依赖

    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    images: list[tuple[str, str]] = []
    bad_links: list[str] = []
    tokens = md.parse(markdown_text)

    def walk(items):
        for token in items:
            if token.type == "image":
                images.append((token.attrGet("src") or "", token.content))
            elif token.type == "link_open":
                href = token.attrGet("href") or ""
                if not _is_safe_link(href):
                    bad_links.append(href)
            if token.children:
                walk(token.children)

    walk(tokens)
    # markdown-it 对不安全协议的链接不生成 link_open，而是保留为字面文本；单独用正则补充统计。
    for match in re.finditer(r"\]\(\s*<?\s*((?:javascript|vbscript|data|file):[^)\s>]*)", markdown_text, re.I):
        bad_links.append(match.group(1))
    return {"images": images, "bad_links": bad_links}


def summarize_list(items: list[str], limit: int = 5) -> str:
    shown = [i if len(i) <= 60 else i[:57] + "…" for i in items[:limit]]
    extra = len(items) - len(shown)
    text = "、".join(shown)
    return text + (f" 等共 {len(items)} 个" if extra > 0 else "")


def describe_bad_links(links: list[str]) -> str:
    """按协议汇总被拒绝的链接，如“javascript: 1 个”，不回显完整内容。"""
    counts: dict[str, int] = {}
    for link in links:
        scheme = link.strip().split(":", 1)[0].lower()[:20] or "未知"
        counts[scheme] = counts.get(scheme, 0) + 1
    return "、".join(f"{scheme}: {n} 个" for scheme, n in sorted(counts.items()))


def strip_leading_h1(markdown_text: str, title: str) -> str:
    """若正文以与标题相同的一级标题开头，去掉它，避免页面出现两个相同标题。"""
    match = re.match(r"^\s*#\s+(.+?)\s*#*\s*\n+", markdown_text)
    if match and title and match.group(1).strip() == title.strip():
        return markdown_text[match.end():]
    return markdown_text
