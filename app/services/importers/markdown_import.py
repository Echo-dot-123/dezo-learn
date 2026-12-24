"""Markdown 导入：解析引用、匹配附加图片、生成转换结果。

规则（写入文档，测试覆盖）：
- 仅匹配本次一并上传的图片；绝不读取服务器本地路径，也不抓取远程资源。
- 引用路径先 URL 解码、统一斜杠；含 `..`、绝对路径（/、\\、盘符）、带协议（http:、file:、data: 等）的引用一律不解析并给出警告。
- 相对路径按“文件名（忽略大小写）”匹配上传的图片，`img/a.png` 与 `a.png` 都匹配 a.png。
- 上传的图片出现同名（忽略大小写）时，在上传阶段就要求重命名，这里不会遇到歧义。
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from app.services.importers.common import (
    MEDIA_PLACEHOLDER,
    MIME_EXTENSIONS,
    ConversionResult,
    ImageOut,
    ImportFailure,
    Limits,
    describe_bad_links,
    process_image,
    scan_markdown,
    strip_leading_h1,
    summarize_list,
)

SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:")
FRONT_MATTER_RE = re.compile(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.S)
INLINE_IMAGE_RE = re.compile(r'(!\[[^\]\n]*\]\(\s*)(<[^>\n]*>|[^)\s]+)((?:\s+"[^"\n]*"|\s+\'[^\'\n]*\')?\s*\))')
REF_DEF_RE = re.compile(r"^(\s{0,3}\[[^\]\n]+\]:\s*)(<[^>\n]*>|\S+)(.*)$")


def classify_reference(raw: str) -> tuple[str, str]:
    """返回 (类别, 规范化后的文件名)。类别：local / remote / absolute / traversal / empty。"""
    ref = raw.strip()
    if ref.startswith("<") and ref.endswith(">"):
        ref = ref[1:-1].strip()
    if not ref:
        return "empty", ""
    if ref.startswith("//") or SCHEME_RE.match(ref):
        return "remote", ref
    decoded = unquote(ref.split("#", 1)[0].split("?", 1)[0]).replace("\\", "/")
    if decoded.startswith("/") or WINDOWS_ABS_RE.match(decoded):
        return "absolute", decoded
    parts = [p for p in decoded.split("/") if p not in ("", ".")]
    if ".." in parts or any("\x00" in p for p in parts):
        return "traversal", decoded
    if not parts:
        return "empty", ""
    return "local", parts[-1]


def split_front_matter(text: str) -> tuple[dict, str]:
    match = FRONT_MATTER_RE.match(text)
    if not match:
        return {}, text
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip().lower() in {"title", "summary", "description"}:
            meta[key.strip().lower()] = value.strip().strip("\"'")
    return meta, text[match.end():]


def _first_h1(markdown_text: str) -> str:
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").parse(markdown_text)
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and token.tag == "h1" and index + 1 < len(tokens):
            return tokens[index + 1].content.strip()
    return ""


def _code_line_ranges(markdown_text: str) -> list[tuple[int, int]]:
    from markdown_it import MarkdownIt

    ranges = []
    for token in MarkdownIt("commonmark").parse(markdown_text):
        if token.type in ("fence", "code_block") and token.map:
            ranges.append((token.map[0], token.map[1]))
    return ranges


def convert_markdown(source_path: Path, attachments: list[dict], limits: Limits, out_dir: Path,
                     display_name: str) -> ConversionResult:
    raw = source_path.read_bytes()
    if b"\x00" in raw:
        raise ImportFailure("bad_encoding", "文件包含二进制内容，不是有效的 Markdown 文本。")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportFailure("bad_encoding", "Markdown 文件必须是 UTF-8 编码，请另存为 UTF-8 后重试。") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    result = ConversionResult()
    meta, body = split_front_matter(text)
    title = meta.get("title") or _first_h1(body) or Path(display_name).stem or "未命名文档"
    result.title = title[:200]
    result.summary = (meta.get("summary") or meta.get("description") or "")[:500]
    body = strip_leading_h1(body, title)

    # 1) 先处理所有附加图片：校验并重编码，保留成功的。
    by_name: dict[str, int] = {}
    originals: dict[int, str] = {}
    for att in attachments:
        name = att["name"]
        try:
            data, mime, _size = process_image(
                Path(att["path"]).read_bytes(), max_bytes=limits.max_image_bytes, max_pixels=limits.max_image_pixels
            )
        except ImportFailure as exc:
            result.warnings.append(f"附加图片「{name}」无法使用：{exc.message}")
            continue
        index = len(result.images) + 1
        file_name = f"img-{index}.{MIME_EXTENSIONS[mime]}"
        (out_dir / file_name).write_bytes(data)
        result.images.append(ImageOut(index=index, path=file_name, mime=mime, original_name=name, size=len(data)))
        by_name[name.casefold()] = index
        originals[index] = name

    # 2) 替换引用（跳过代码块内的示例文本）。
    used: set[int] = set()
    remote, absolute, traversal, unresolved = [], [], [], []
    seen_raw: set[str] = set()

    def resolve(raw_url: str) -> str | None:
        kind, key = classify_reference(raw_url)
        seen_raw.add(unquote(raw_url.strip().strip("<>").strip()))
        if kind == "remote":
            remote.append(key)
            return None
        if kind == "absolute":
            absolute.append(key)
            return None
        if kind == "traversal":
            traversal.append(key)
            return None
        if kind != "local":
            return None
        index = by_name.get(key.casefold())
        if index is None:
            unresolved.append(key)
            return None
        used.add(index)
        return f"{MEDIA_PLACEHOLDER}{index}"

    protected = _code_line_ranges(body)
    lines = body.split("\n")
    for number, line in enumerate(lines):
        if any(start <= number < end for start, end in protected):
            continue
        if "![" in line:
            def replace_inline(match):
                placeholder = resolve(match.group(2))
                return match.group(1) + placeholder + match.group(3) if placeholder else match.group(0)

            line = INLINE_IMAGE_RE.sub(replace_inline, line)
        ref_match = REF_DEF_RE.match(line)
        if ref_match:
            placeholder = resolve(ref_match.group(2)) if _is_image_candidate(ref_match.group(2)) else None
            if placeholder:
                line = ref_match.group(1) + placeholder + ref_match.group(3)
        lines[number] = line
    body = "\n".join(lines)

    # 3) 警告
    if remote:
        result.warnings.append(
            f"文档引用了 {len(remote)} 个外部图片（{summarize_list(remote)}）。出于安全考虑不会自动抓取，"
            "已保留引用文本；请在编辑器中上传图片并替换。"
        )
    if absolute:
        result.warnings.append(f"以下图片使用了绝对路径，已拒绝解析：{summarize_list(absolute)}。")
    if traversal:
        result.warnings.append(f"以下图片路径包含「..」，已拒绝解析：{summarize_list(traversal)}。")
    if unresolved:
        result.warnings.append(
            f"以下图片引用没有对应的附加图片：{summarize_list(sorted(set(unresolved)))}。请重新导入并同时选择这些图片，或在编辑器中上传。"
        )
    unused = [originals[i] for i in originals if i not in used]
    if unused:
        result.warnings.append(
            f"以下附加图片没有被文档引用，已放入文章图片库，可在编辑器中插入：{summarize_list(unused)}。"
        )
    scanned = scan_markdown(body)
    leftover = [
        src for src, _alt in scanned["images"]
        if not src.startswith(MEDIA_PLACEHOLDER) and unquote(src) not in seen_raw
    ]
    if leftover:
        result.warnings.append(f"有 {len(leftover)} 处图片引用格式无法自动处理，请在预览中核对。")
    bad_links = sorted(set(scanned["bad_links"]))
    if bad_links:
        result.warnings.append(
            f"文档中有 {len(bad_links)} 个不安全的链接（{describe_bad_links(bad_links)}），渲染时会被禁用，只显示为普通文字。"
        )
    result.markdown = body.strip("\n") + "\n"
    if not result.markdown.strip():
        raise ImportFailure("empty_document", "文档内容为空。")
    return result


def _is_image_candidate(url: str) -> bool:
    kind, key = classify_reference(url)
    return kind == "local" and bool(re.search(r"\.(png|jpe?g|webp)$", key, re.I))
