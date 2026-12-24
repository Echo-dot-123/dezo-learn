"""合成测试样例生成器（不含任何真实文档或隐私内容）。

tests/fixtures/ 下提交的样例文件由 `python -m tests.make_fixtures` 用这里的函数生成。
"""
from __future__ import annotations

import io
import struct
import zipfile
import zlib

from PIL import Image


def make_png(size=(40, 30), color=(30, 90, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def make_jpeg(size=(40, 30), color=(200, 60, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def make_webp(size=(40, 30), color=(60, 160, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "WEBP")
    return buf.getvalue()


def make_gif(size=(10, 10)) -> bytes:
    buf = io.BytesIO()
    Image.new("P", size).save(buf, "GIF")
    return buf.getvalue()


SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script>alert(1)</script></svg>'


def make_docx(with_image=True, with_table=True, extra_paragraph: str | None = None) -> bytes:
    from docx import Document
    from docx.shared import Inches

    doc = Document()
    doc.add_heading("合成测试文档标题", level=1)
    doc.add_paragraph("这是第一段正文，用于验证段落转换。包含 English words 与数字 12345。")
    doc.add_heading("第一节 列表", level=2)
    doc.add_paragraph("无序条目一", style="List Bullet")
    doc.add_paragraph("无序条目二", style="List Bullet")
    doc.add_paragraph("有序条目甲", style="List Number")
    doc.add_paragraph("有序条目乙", style="List Number")
    if with_table:
        doc.add_heading("第二节 表格", level=2)
        table = doc.add_table(rows=3, cols=2)
        table.style = "Table Grid"
        cells = [("列A", "列B"), ("单元格1", "含竖线 a|b"), ("单元格3", "单元格4")]
        for r, (a, b) in enumerate(cells):
            table.cell(r, 0).text = a
            table.cell(r, 1).text = b
    if with_image:
        doc.add_heading("第三节 图片", level=2)
        doc.add_paragraph("下面是一张嵌入图片：")
        png = io.BytesIO(make_png((60, 40)))
        doc.add_picture(png, width=Inches(1.2))
    p = doc.add_paragraph("链接示例：")
    _add_hyperlink(p, "https://example.com/doc", "示例链接")
    if extra_paragraph:
        doc.add_paragraph(extra_paragraph)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _add_hyperlink(paragraph, url, text):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    part = paragraph.part
    r_id = part.relate_to(
        url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = text
    run.append(t)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def make_docx_with_js_link() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading("恶意链接文档", level=1)
    p = doc.add_paragraph("点击：")
    _add_hyperlink(p, "javascript:alert(1)", "危险链接")
    doc.add_paragraph("正文内容足够长，避免被判定为空文档。")
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def make_zip_bomb_docx(uncompressed_mb=60) -> bytes:
    """合法结构的 DOCX，但包含一个高压缩比的大条目。"""
    base = io.BytesIO(make_docx(with_image=False, with_table=False))
    out = io.BytesIO()
    with zipfile.ZipFile(base) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item.filename, src.read(item.filename))
        dst.writestr("word/media/bomb.bin", b"\x00" * (uncompressed_mb * 1024 * 1024))
    return out.getvalue()


def make_traversal_docx() -> bytes:
    base = io.BytesIO(make_docx(with_image=False, with_table=False))
    out = io.BytesIO()
    with zipfile.ZipFile(base) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item.filename, src.read(item.filename))
        dst.writestr("../../evil.txt", b"x")
    return out.getvalue()


def make_pdf(pages: list[list[str]] | None = None, title: str | None = None) -> bytes:
    """文本层 PDF（拉丁字符，pypdf 可稳定抽取）。"""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pages = pages or [
        [
            "Synthetic Test Document",
            "",
            "This is the first paragraph of the synthetic PDF. It wraps over several visual lines so that the",
            "importer has to join broken lines back into one paragraph for the reader.",
            "",
            "Second paragraph starts here and it is also long enough to count as real text content in the file.",
            "- first bullet item with enough words",
            "- second bullet item with enough words",
        ],
        ["Page two has more text. It continues the discussion with additional sentences for extraction tests."],
    ]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    if title:
        c.setTitle(title)
    for lines in pages:
        y = 800
        for line in lines:
            c.drawString(50, y, line)
            y -= 16
        c.showPage()
    c.save()
    return buf.getvalue()


def make_scanned_pdf() -> bytes:
    """只含图片、没有文字层的 PDF。"""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.drawImage(ImageReader(io.BytesIO(make_png((300, 400), (240, 240, 240)))), 50, 300, width=300, height=400)
    c.showPage()
    c.save()
    return buf.getvalue()


def make_encrypted_pdf(password="secret-pass") -> bytes:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(make_pdf()))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


SAMPLE_MD = """---
title: 合成 Markdown 笔记
summary: 用于测试的 Markdown 摘要
---

# 合成 Markdown 笔记

这是一段正文，包含 **粗体**、*斜体* 和 `行内代码`。

## 代码示例

```python
def hello(name):
    return f"hello {name}"
```

## 表格

| 名称 | 数值 |
| --- | --- |
| 甲 | 1 |
| 乙 | 2 |

## 图片

![本地图片](images/pic-a.png)

![缺失图片](missing.png)

![远程图片](https://example.com/remote.png)

![危险路径](../../etc/passwd)

[危险链接](javascript:alert(1))

[正常链接](https://example.com)
"""


def make_markdown_bytes(text: str = SAMPLE_MD) -> bytes:
    return text.encode("utf-8")


def make_pdf_bomb_header() -> bytes:
    """文件头像 PDF 但内容损坏。"""
    return b"%PDF-1.7\n" + b"garbage" * 50
