"""PDF 导入：只支持带文本层的 PDF（pypdf 抽取文本）。

不保证恢复：标题层级、图片、复杂表格、多栏、公式。
扫描件/文本过少 → 明确失败（需要 OCR），不会生成“成功但无正文”的文章。
加密 PDF → 明确失败，提示先解除密码；不尝试解密，也不保存任何口令。
"""
from __future__ import annotations

import re
from pathlib import Path

from app.services.importers.common import ConversionResult, ImportFailure, Limits

CJK_RE = re.compile(r"[㐀-鿿豈-﫿　-〿＀-￯]")
SENTENCE_END_RE = re.compile(r"[。！？；：.!?;:”’」』）)\]】…]$")
LIST_START_RE = re.compile(r"^\s*(?:[•●○◦▪■□·\-–—*]|\d{1,3}[.、)）]|[（(]\d{1,3}[)）]|[①-⑳])\s*(.*)$")
MD_LINE_START_RE = re.compile(r"^(\s*)(#{1,6}\s|[-+*]\s|\d+[.)]\s|>|\|)")
MIN_CHARS_PER_PAGE = 20  # 平均每页有效字符低于此值视为无文本层
OCR_MESSAGE = "需要 OCR，当前版本不支持自动转换。该 PDF 没有可提取的文字层（可能是扫描件）。"


def escape_markdown(text: str) -> str:
    text = text.replace("\\", "\\\\")
    text = re.sub(r"([*_`\[\]<>~|])", r"\\\1", text)
    return text


def _join(prev: str, nxt: str) -> str:
    if prev.endswith("-") and nxt[:1].islower() and len(prev) > 1 and prev[-2].isalpha():
        return prev[:-1] + nxt  # 英文行尾连字符断词
    if CJK_RE.search(prev[-1:]) or CJK_RE.search(nxt[:1]):
        return prev + nxt
    return prev + " " + nxt


def reconstruct_paragraphs(page_text: str) -> list[str]:
    """把按行折断的文本恢复为段落（启发式，不保证正确）。

    规则：空行分段；以项目符号/编号开头的行单独成项；
    上一行明显短于本页常见行宽且以句末标点结束时分段，否则视为同一段的折行。
    """
    raw_lines = [ln.strip() for ln in page_text.replace("\r", "\n").replace("\f", "\n").split("\n")]
    lengths = sorted(len(ln) for ln in raw_lines if ln)
    full = lengths[int(len(lengths) * 0.8)] if lengths else 0  # 取 80 分位作为“满行”宽度

    paragraphs: list[str] = []
    current = ""
    previous_line = ""
    for line in raw_lines:
        if not line:
            if current:
                paragraphs.append(current)
                current, previous_line = "", ""
            continue
        list_match = LIST_START_RE.match(line)
        starts_item = bool(list_match) and bool(list_match.group(1)) and not re.match(r"^\d{4}$", line.split()[0] if line.split() else "")
        if current and (starts_item or _is_paragraph_break(previous_line, full)):
            paragraphs.append(current)
            current = ""
        current = _join(current, line) if current else line
        previous_line = line
    if current:
        paragraphs.append(current)
    return paragraphs


def _is_paragraph_break(previous_line: str, full_width: int) -> bool:
    if not previous_line or full_width < 12:
        return False
    return len(previous_line) < full_width * 0.6 and bool(SENTENCE_END_RE.search(previous_line))


def _format_paragraph(paragraph: str) -> str:
    list_match = LIST_START_RE.match(paragraph)
    if list_match and list_match.group(1):
        marker = paragraph[: len(paragraph) - len(list_match.group(1))].strip()
        body = escape_markdown(list_match.group(1))
        if re.match(r"^\d{1,3}[.、)）]$", marker):
            return f"{re.sub(r'[^0-9]', '', marker)}. {body}"
        return f"- {body}"
    escaped = escape_markdown(paragraph)
    if MD_LINE_START_RE.match(escaped):
        escaped = "\\" + escaped
    return escaped


def convert_pdf(source_path: Path, limits: Limits, out_dir: Path, display_name: str) -> ConversionResult:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(source_path), strict=False)
    except (PdfReadError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ImportFailure("corrupt_file", "PDF 文件已损坏或无法解析。") from None
    except Exception:
        raise ImportFailure("corrupt_file", "PDF 文件已损坏或无法解析。") from None

    try:
        encrypted = reader.is_encrypted
    except Exception:
        encrypted = False
    if encrypted:
        raise ImportFailure("encrypted_pdf", "该 PDF 已加密。请先在其他工具中解除密码保护后再上传（系统不会保存文档密码）。")

    try:
        page_count = len(reader.pages)
    except Exception:
        raise ImportFailure("corrupt_file", "PDF 文件已损坏，无法读取页面。") from None
    if page_count == 0:
        raise ImportFailure("corrupt_file", "PDF 中没有页面。")
    if page_count > limits.max_pdf_pages:
        raise ImportFailure("too_many_pages", f"PDF 共 {page_count} 页，超过 {limits.max_pdf_pages} 页的上限。")

    result = ConversionResult()
    blocks: list[str] = []
    empty_pages: list[int] = []
    failed_pages: list[int] = []
    total_chars = 0
    for number in range(page_count):
        try:
            text = _extract_page_text(reader.pages[number])
        except Exception:
            failed_pages.append(number + 1)
            continue
        paragraphs = reconstruct_paragraphs(text)
        chars = sum(len(re.sub(r"\s", "", p)) for p in paragraphs)
        total_chars += chars
        if chars == 0:
            empty_pages.append(number + 1)
            continue
        # 链接引用定义不会被渲染，只在编辑器里作为页间边界提示。
        blocks.append(f"[//]: # (PDF 第 {number + 1} 页开始)")
        previous_was_item = False
        for paragraph in paragraphs:
            formatted = _format_paragraph(paragraph)
            is_item = formatted.startswith(("- ", "1. ")) or bool(re.match(r"^\d+\. ", formatted))
            if is_item and previous_was_item:
                blocks[-1] += "\n" + formatted  # 相邻列表项合并为紧凑列表
            else:
                blocks.append(formatted)
            previous_was_item = is_item

    if total_chars < max(MIN_CHARS_PER_PAGE, MIN_CHARS_PER_PAGE * page_count):
        raise ImportFailure("ocr_required", OCR_MESSAGE)

    metadata_title = ""
    try:
        metadata_title = (reader.metadata.title or "").strip() if reader.metadata else ""
    except Exception:
        pass
    first_line = ""
    for block in blocks:
        if not block.startswith("[//]:"):
            first_line = re.sub(r"\\(.)", r"\1", block)
            break
    if metadata_title and len(metadata_title) <= 120:
        result.title = metadata_title
    elif first_line and len(first_line) <= 60:
        result.title = first_line
    else:
        result.title = Path(display_name).stem or "未命名文档"
    result.title = result.title[:200]
    result.markdown = "\n\n".join(blocks) + "\n"

    result.warnings.append("PDF 导入只提取文字：标题层级、图片、复杂表格、多栏排版与公式不会被还原，请在编辑器中核对并整理。")
    result.warnings.append("正文中的 [//]: # (PDF 第 N 页开始) 是页间边界提示（读者不可见），整理完成后可删除；跨页的段落可能被拆开。")
    if empty_pages:
        result.warnings.append(f"第 {_pages(empty_pages)} 页没有可提取的文字（可能是图片页）。")
    if failed_pages:
        result.warnings.append(f"第 {_pages(failed_pages)} 页文字提取失败，已跳过。")
    return result


def _extract_page_text(page) -> str:
    """优先用 layout 模式（保留纵向间距，便于识别段落边界）；失败时回退默认模式。"""
    try:
        text = page.extract_text(extraction_mode="layout") or ""
        # layout 模式用空格还原横向位置：压缩多余空格并去掉缩进，避免污染正文。
        return "\n".join(re.sub(r"[ \t]{2,}", " ", line).strip() for line in text.split("\n"))
    except Exception:
        return page.extract_text() or ""


def _pages(numbers: list[int], limit: int = 10) -> str:
    shown = "、".join(str(n) for n in numbers[:limit])
    return shown + (f" 等共 {len(numbers)}" if len(numbers) > limit else "")
