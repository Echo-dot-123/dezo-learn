"""DOCX 导入：Mammoth（DOCX→结构化 HTML）→ 规范化 → Markdown。

支持：标题、段落、列表、常规表格、链接、嵌入图片。
不承诺：复杂分页、浮动图形、页眉页脚、修订、公式、合并单元格的完整还原——检测到时给出警告。
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

from app.services.importers.common import (
    MEDIA_PLACEHOLDER,
    MIME_EXTENSIONS,
    ConversionResult,
    ImageOut,
    ImportFailure,
    Limits,
    check_zip_safety,
    describe_bad_links,
    process_image,
    scan_markdown,
    strip_leading_h1,
    summarize_list,
)

MAX_IMAGES = 200

STYLE_MAP = """
p[style-name='Title'] => h1:fresh
p[style-name='标题'] => h1:fresh
p[style-name='Subtitle'] => p:fresh
p[style-name='标题 1'] => h1:fresh
p[style-name='标题 2'] => h2:fresh
p[style-name='标题 3'] => h3:fresh
p[style-name='标题 4'] => h4:fresh
p[style-name='标题 5'] => h5:fresh
p[style-name='标题 6'] => h6:fresh
p[style-name='Quote'] => blockquote:fresh
p[style-name='Intense Quote'] => blockquote:fresh
p[style-name='引用'] => blockquote:fresh
"""

# 在 document.xml 里查找的特征 → 警告文案
FEATURE_MARKERS = [
    (b"<m:oMath", "文档包含数学公式，公式不会被还原，请在编辑器中核对或改用图片。"),
    (b"<w:ins ", "文档含有修订痕迹，已按“接受全部修订”的结果转换，请核对。"),
    (b"<w:del ", "文档含有修订痕迹，已按“接受全部修订”的结果转换，请核对。"),
    (b"<wp:anchor", "文档含有浮动图片或图形，位置可能与原文不同。"),
    (b"<w:txbxContent", "文档含有文本框，其内容可能丢失或位置改变，请核对。"),
]


def _detect_features(path: Path, limits: Limits) -> list[str]:
    warnings: list[str] = []
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if any(re.match(r"word/(header|footer)\d*\.xml$", n) for n in names):
                # 页眉页脚是否有内容无法廉价判断；仅在存在时提示一次
                warnings.append("页眉、页脚内容不会导入。")
            info = archive.getinfo("word/document.xml")
            if info.file_size <= 60 * 1024 * 1024:
                xml = archive.read("word/document.xml")
                seen = set()
                for marker, message in FEATURE_MARKERS:
                    if marker in xml and message not in seen:
                        seen.add(message)
                        warnings.append(message)
    except (zipfile.BadZipFile, KeyError, OSError):
        pass
    return warnings


def _normalize_html(html: str, warnings: list[str]) -> str:
    from bs4 import BeautifulSoup, NavigableString

    soup = BeautifulSoup(html, "html.parser")

    # 站内锚点（如“目录”跳转）在网页里没有意义：保留文字，去掉链接与空锚点。
    for anchor in soup.find_all("a"):
        href = anchor.get("href", "")
        if href.startswith("#") or not href:
            if anchor.get_text(strip=True):
                anchor.unwrap()
            else:
                anchor.decompose()

    for img in soup.find_all("img"):
        if str(img.get("src", "")).startswith("dezo-skip:"):
            img.replace_with(NavigableString("【图片未能转换】"))

    merged = nested = False
    for table in soup.find_all("table"):
        if table.find("table"):
            nested = True
        rows = table.find_all("tr")
        if not rows:
            table.decompose()
            continue
        for cell in table.find_all(["td", "th"]):
            if int(cell.get("colspan", 1) or 1) > 1 or int(cell.get("rowspan", 1) or 1) > 1:
                merged = True
            first = True
            for paragraph in cell.find_all("p"):
                if not first:
                    paragraph.insert_before(NavigableString(" "))
                first = False
                paragraph.unwrap()
            for item in cell.find_all("li"):
                item.insert_before(NavigableString(" • "))
                item.unwrap()
            for container in cell.find_all(["ul", "ol"]):
                container.unwrap()
            # 竖线会破坏 Markdown 表格列，markdownify 不会转义，这里手动转义。
            for text_node in list(cell.find_all(string=True)):
                if "|" in text_node:
                    text_node.replace_with(NavigableString(str(text_node).replace("|", "\\|")))
        first_row = rows[0]
        if not table.find("th"):
            for cell in first_row.find_all("td"):
                cell.name = "th"
    if merged:
        warnings.append("表格含有合并单元格，已按普通表格输出，请对照原文核对。")
    if nested:
        warnings.append("文档含有嵌套表格，已展平，请核对。")
    return str(soup)


def convert_docx(source_path: Path, limits: Limits, out_dir: Path, display_name: str) -> ConversionResult:
    import mammoth
    from markdownify import markdownify

    check_zip_safety(source_path, limits, deep=True)
    result = ConversionResult()
    style_names: set[str] = set()
    skipped_images: list[str] = []
    counter = {"n": 0}

    def convert_image(image):
        counter["n"] += 1
        position = counter["n"]
        if len(result.images) >= MAX_IMAGES:
            skipped_images.append(f"第 {position} 张（数量超限）")
            return {"src": f"dezo-skip:{position}"}
        try:
            with image.open() as handle:
                data = handle.read(limits.max_image_bytes + 1)
            processed, mime, _ = process_image(
                data, max_bytes=limits.max_image_bytes, max_pixels=limits.max_image_pixels, allow_extra=True
            )
        except ImportFailure as exc:
            kind = (image.content_type or "未知类型").split("/")[-1]
            skipped_images.append(f"第 {position} 张（{kind}：{exc.message}）")
            return {"src": f"dezo-skip:{position}"}
        except Exception:  # 单张图片异常不应使整份文档失败
            skipped_images.append(f"第 {position} 张（无法读取）")
            return {"src": f"dezo-skip:{position}"}
        index = len(result.images) + 1
        file_name = f"img-{index}.{MIME_EXTENSIONS[mime]}"
        (out_dir / file_name).write_bytes(processed)
        result.images.append(
            ImageOut(index=index, path=file_name, mime=mime, original_name=f"文档插图 {position}", size=len(processed))
        )
        return {"src": f"{MEDIA_PLACEHOLDER}{index}", "alt": (image.alt_text or f"插图 {position}")[:200]}

    try:
        with open(source_path, "rb") as handle:
            converted = mammoth.convert_to_html(
                handle, style_map=STYLE_MAP, convert_image=mammoth.images.img_element(convert_image)
            )
    except ImportFailure:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise ImportFailure("corrupt_file", "文档内容无法解析，文件可能已损坏。") from None

    other_messages = 0
    for message in converted.messages:
        text = getattr(message, "message", str(message))
        match = re.match(r"Unrecognised (?:paragraph|run|table) style: '(.+?)'", text)
        if match:
            style_names.add(match.group(1))
        elif "Image of type" in text:
            continue  # 已由图片处理逻辑统一警告
        else:
            other_messages += 1

    result.warnings.extend(_detect_features(source_path, limits))
    html = _normalize_html(converted.value, result.warnings)

    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    title = ""
    first_h1 = soup.find("h1")
    drop_first_paragraph = False
    if first_h1 and first_h1.get_text(strip=True):
        title = first_h1.get_text(strip=True)
    else:
        first_p = soup.find("p")
        text = first_p.get_text(strip=True) if first_p else ""
        if text and len(text) <= 60 and not re.search(r"[。！？!?；;，,]$", text):
            title = text
            drop_first_paragraph = True

    markdown = markdownify(html, heading_style="ATX", bullets="-", strip=["script", "style"])
    markdown = "\n".join(line.rstrip() for line in markdown.replace("\r\n", "\n").split("\n"))
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip("\n") + "\n"
    if title:
        if drop_first_paragraph and markdown.startswith(title):
            markdown = markdown[len(title):].lstrip("\n")
        else:
            markdown = strip_leading_h1(markdown, title)

    if skipped_images:
        result.warnings.append(
            f"有 {len(skipped_images)} 张图片未能转换（{summarize_list(skipped_images)}），原位置已标注，请在编辑器中补传。"
        )
    if style_names:
        result.warnings.append(
            f"文档使用了无法识别的样式（{summarize_list(sorted(style_names))}），相关内容按普通段落处理，请核对标题层级。"
        )
    if other_messages:
        result.warnings.append(f"转换过程中有 {other_messages} 处内容无法完整保留，请对照原文核对。")
    bad_links = sorted(set(scan_markdown(markdown)["bad_links"]))
    if bad_links:
        result.warnings.append(
            f"文档中有 {len(bad_links)} 个不安全的链接（{describe_bad_links(bad_links)}），渲染时会被禁用，只显示为普通文字。"
        )

    if not markdown.strip():
        raise ImportFailure("empty_document", "文档中没有可导入的文字或图片内容。")
    result.title = (title or Path(display_name).stem or "未命名文档")[:200]
    result.markdown = markdown
    return result
