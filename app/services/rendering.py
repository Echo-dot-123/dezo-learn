"""Markdown → 安全 HTML。

流程：markdown-it-py（禁用原始 HTML，限制链接协议）→ nh3 白名单清理（二次防线）。
管理员预览、已发布文章、导入结果均使用同一个 render_markdown()，保证“预览即所得”。
"""
from __future__ import annotations

import re
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlsplit

import nh3
from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.container import container_plugin
from mdit_py_plugins.footnote import footnote_plugin
from pygments import highlight as pyg_highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

# 正文图片只允许应用管理的媒体地址
MEDIA_URL_RE = re.compile(r"^/media/[0-9a-f]{32}$")
ALLOWED_LINK_SCHEMES = {"http", "https", "mailto"}
LANG_RE = re.compile(r"^[A-Za-z0-9_+#.-]{1,30}$")
HEADING_ID_RE = re.compile(r"^sec-\d{1,5}$")
FOOTNOTE_ID_RE = re.compile(r"^(?:fn|fnref)\d{1,4}(?::\d{1,3})?$")
SPAN_CLASS_RE = re.compile(r"^[a-z0-9]{1,4}$")
CODE_CLASS_RE = re.compile(r"^language-[A-Za-z0-9_+#.-]{1,30}$")
ALIGN_CLASSES = {"al-l", "al-c", "al-r"}
TASK_SPAN_CLASSES = {"tk tk-done", "tk tk-todo"}

# ---- 句子缩进：行首的全角空格（U+3000）个数 = 缩进的字数（1 个 = 1 个汉字宽），最多 12 个（编辑器每级加 2 个）----
INDENT_CHAR = "\u3000"
INDENT_MARK = "\ue000"  # 渲染前临时替换行首的 U+3000：Markdown 解析会 strip() 掉段首的 U+3000，改成私有区字符才能保住
MAX_INDENT = 12
IND_CLASSES = {f"ind ind-{k}" for k in range(0, MAX_INDENT + 1)}

# ---- 颜色提醒：提示框（::: 类型）、荧光笔（==文字==）、彩色文字（{红:文字}）----
# 提示框类型：写法里可用的名字 → (样式名, 默认标题)
CALLOUT_TYPES = {
    "info": ("info", "提示"), "note": ("info", "提示"), "tip": ("info", "提示"), "提示": ("info", "提示"),
    "caution": ("caution", "注意"), "注意": ("caution", "注意"),
    "warning": ("warning", "警告"), "警告": ("warning", "警告"),
    "danger": ("danger", "危险"), "error": ("danger", "危险"), "危险": ("danger", "危险"),
    "success": ("success", "成功"), "ok": ("success", "成功"), "成功": ("success", "成功"),
}
CALLOUT_CLASSES = {f"callout callout-{name}" for name, _ in CALLOUT_TYPES.values()}
CALLOUT_TITLE_MAX = 60
# 荧光笔底色（黄色是默认，不带 class）与文字颜色。只开放固定名单，不接受任意色值。
HIGHLIGHT_COLORS = {"黄": "", "绿": "hl-green", "蓝": "hl-blue", "红": "hl-red", "粉": "hl-pink", "紫": "hl-purple", "橙": "hl-orange"}
TEXT_COLORS = {"红": "c-red", "绿": "c-green", "蓝": "c-blue", "橙": "c-orange", "紫": "c-purple", "灰": "c-gray"}
HIGHLIGHT_CLASSES = {c for c in HIGHLIGHT_COLORS.values() if c}
TEXT_COLOR_CLASSES = set(TEXT_COLORS.values())
_COLOR_PREFIX_RE = re.compile(r"^([黄绿蓝红粉紫橙灰])色?[:：]")
# 标签 → 允许的 class 取值（其余 class 一律丢弃；用户无法写原始 HTML，class 只会来自我们自己的渲染规则）
CLASS_WHITELIST = {
    "th": ALIGN_CLASSES, "td": ALIGN_CLASSES,
    "li": {"task-item", "footnote-item"},
    "ol": {"footnotes-list"}, "sup": {"footnote-ref"}, "section": {"footnotes"},
    "hr": {"footnotes-sep"}, "a": {"footnote-backref"}, "pre": {"highlight"},
    "div": CALLOUT_CLASSES, "mark": HIGHLIGHT_CLASSES, "p": {"callout-title"},
}

_ALLOWED_TAGS = {
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote",
    "pre", "code", "em", "strong", "del", "s", "sup", "section", "a", "img",
    "table", "thead", "tbody", "tr", "th", "td", "span", "mark", "div",
}
_ALLOWED_ATTRIBUTES = {
    **{f"h{i}": {"id"} for i in range(1, 7)},
    "a": {"href", "title", "class", "id"},
    "img": {"src", "alt", "loading"},
    "ol": {"start", "class"},
    "li": {"id", "class"},
    "span": {"class"},
    "pre": {"class"},
    "code": {"class"},
    "th": {"class"}, "td": {"class"},
    "sup": {"class"}, "section": {"class"}, "hr": {"class"},
    "div": {"class"}, "mark": {"class"}, "p": {"class"},
}


def _is_safe_link(url: str) -> bool:
    candidate = (url or "").strip()
    if any(ord(ch) < 0x20 for ch in candidate):
        return False
    try:
        scheme = urlsplit(candidate).scheme.lower()
    except ValueError:
        return False
    return scheme == "" or scheme in ALLOWED_LINK_SCHEMES


def _highlight(code: str, lang: str, attrs: str) -> str:
    name = (lang or "").strip().split()[0] if (lang or "").strip() else ""
    if not name or not LANG_RE.match(name):
        return ""
    try:
        lexer = get_lexer_by_name(name)
    except ClassNotFound:
        return ""
    body = pyg_highlight(code, lexer, HtmlFormatter(nowrap=True, classprefix=""))
    return f'<pre class="highlight"><code class="language-{escape(name)}">{body}</code></pre>\n'


def _render_image(self, tokens, idx, options, env):
    token = tokens[idx]
    src = token.attrGet("src") or ""
    alt = self.renderInlineAsText(token.children or [], options, env)
    if MEDIA_URL_RE.match(src):
        return f'<img src="{escape(src, quote=True)}" alt="{escape(alt, quote=True)}" loading="lazy">'
    label = alt.strip() or "无说明"
    return f'<span class="img-missing">[图片未显示：{escape(label)}]</span>'


def _assign_heading_ids(state) -> None:
    counter = 0
    for token in state.tokens:
        if token.type == "heading_open":
            counter += 1
            token.attrSet("id", f"sec-{counter}")


_ALIGN_STYLE = re.compile(r"^text-align:\s*(left|center|right)$")


def _table_alignment_classes(state) -> None:
    """GFM 表格对齐（:--- / :---: / ---:）会生成内联 style，被安全清理丢弃且违反 CSP；改成 class。"""
    for token in state.tokens:
        if token.type in ("th_open", "td_open") and token.attrGet("style"):
            match = _ALIGN_STYLE.match(token.attrGet("style").strip())
            token.attrs.pop("style", None)
            if match:
                token.attrSet("class", {"left": "al-l", "center": "al-c", "right": "al-r"}[match.group(1)])


_TASK_RE = re.compile(r"^\[([ xX])\](?:\s+|$)")


def _task_lists(state) -> None:
    """- [ ] 待办 / - [x] 已完成：渲染为带符号的列表项（不使用 <input>，沿用最小白名单）。"""
    tokens = state.tokens
    for i in range(len(tokens) - 2):
        if tokens[i].type != "list_item_open" or tokens[i + 1].type != "paragraph_open" or tokens[i + 2].type != "inline":
            continue
        inline = tokens[i + 2]
        match = _TASK_RE.match(inline.content)
        if not match or not inline.children or inline.children[0].type != "text":
            continue
        first = inline.children[0]
        first.content = _TASK_RE.sub("", first.content, count=1)
        done = match.group(1) in ("x", "X")
        marker = Token("html_inline", "", 0)
        marker.content = f'<span class="tk {"tk-done" if done else "tk-todo"}">{"☑" if done else "☐"}</span> '
        inline.children.insert(0, marker)
        inline.content = _TASK_RE.sub("", inline.content, count=1)
        tokens[i].attrSet("class", "task-item")


# ---------- 提示框与彩色标记 ----------
def _callout_parts(params: str):
    """'warning 先备份' → ('warning', '警告', '先备份')；类型不认识返回 None。"""
    text = (params or "").strip()
    if not text:
        return None
    first, _, rest = text.partition(" ")
    kind = CALLOUT_TYPES.get(first.lower())
    if kind is None:
        return None
    return kind[0], kind[1], rest.strip()[:CALLOUT_TITLE_MAX]


def _callout_validate(params: str, *_args) -> bool:
    return _callout_parts(params) is not None


def _callout_render(self, tokens, idx, options, env):
    token = tokens[idx]
    if token.nesting == -1:
        return "</div>\n"
    name, default_title, title = _callout_parts(token.info)  # type: ignore[misc]
    return f'<div class="callout callout-{name}">\n<p class="callout-title">{escape(title or default_title)}</p>\n'


def _find_closer(src: str, pos: int, maximum: int, closer: str, *, not_before: str = "") -> int:
    """从 pos 起找 closer；跳过反斜杠转义和反引号行内代码，找不到返回 -1。"""
    i = pos
    while i < maximum:
        ch = src[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "`":
            j = i
            while j < maximum and src[j] == "`":
                j += 1
            run = src[i:j]
            k = src.find(run, j, maximum)
            while k != -1 and ((k + len(run) < maximum and src[k + len(run)] == "`") or src[k - 1] == "`"):
                k = src.find(run, k + 1, maximum)
            i = k + len(run) if k != -1 else j
            continue
        if src.startswith(closer, i) and not (not_before and i + len(closer) < maximum and src[i + len(closer)] in not_before):
            return i
        i += 1
    return -1


def _inline_wrapper(state, content_start: int, content_end: int, end: int, silent: bool, tag: str, cls: str) -> bool:
    if not silent:
        old_max = state.posMax
        state.pos, state.posMax = content_start, content_end
        opened = state.push(f"{tag}_open", tag, 1)
        if cls:
            opened.attrSet("class", cls)
        state.md.inline.tokenize(state)
        state.push(f"{tag}_close", tag, -1)
        state.posMax = old_max
    state.pos = end
    return True


def _highlight_rule(state, silent: bool) -> bool:
    """==重点== 或 ==红:重点==（荧光笔）。"""
    src, start, maximum = state.src, state.pos, state.posMax
    if src[start:start + 2] != "==" or start + 2 >= maximum:
        return False
    if start > 0 and src[start - 1].isascii() and src[start - 1].isalnum():  # a==b==c 之类不是标记
        return False
    content_start = start + 2
    if src[content_start] in " \t\n=":
        return False
    cls = ""
    prefix = _COLOR_PREFIX_RE.match(src[content_start:maximum])
    if prefix:
        cls = HIGHLIGHT_COLORS[prefix.group(1)]
        content_start += prefix.end()
    close = _find_closer(src, content_start, maximum, "==", not_before="=")
    if close == -1 or close == content_start or src[close - 1] in " \t\n":
        return False
    return _inline_wrapper(state, content_start, close, close + 2, silent, "mark", cls)


def _text_color_rule(state, silent: bool) -> bool:
    """{红:文字}（彩色文字）。名字不在固定名单里就保持原样。"""
    src, start, maximum = state.src, state.pos, state.posMax
    if src[start] != "{":
        return False
    prefix = re.match(r"([红绿蓝橙紫灰])色?[:：]", src[start + 1:maximum])
    if not prefix:
        return False
    content_start = start + 1 + prefix.end()
    close = _find_closer(src, content_start, maximum, "}")
    if close == -1 or close == content_start:
        return False
    return _inline_wrapper(state, content_start, close, close + 1, silent, "span", TEXT_COLORS[prefix.group(1)])


_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _protect_indent(text: str) -> str:
    """把正文里（代码块之外）行首的全角空格临时换成私有区字符，供 _indent_lines 识别。"""
    text = text.replace(INDENT_MARK, "")
    out: list[str] = []
    fence = None
    for line in text.split("\n"):
        match = _FENCE_RE.match(line)
        if fence:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
                fence = None
            out.append(line)
            continue
        if match and not (match.group(1)[0] == "`" and "`" in match.group(2)):
            fence = match.group(1)
            out.append(line)
            continue
        count = len(line) - len(line.lstrip(INDENT_CHAR))
        if count and line[count:].strip():
            out.append(INDENT_MARK * count + line[count:])
        else:
            out.append(line)
    return "\n".join(out)


def _indent_lines(state) -> None:
    """段落里以全角空格开头的句子 → 按字数缩进。只要段落里有一行缩进，整段每一行都包成独立的块（行间换行由块本身承担）。"""
    tokens = state.tokens
    for i in range(1, len(tokens)):
        token = tokens[i]
        if token.type != "inline" or tokens[i - 1].type != "paragraph_open" or not token.children:
            continue
        lines: list[list] = [[]]
        forced = [False]  # 这一行是否由 <br> / 行尾反斜杠 / 两个空格强制换出来的（强制换行的行沿用上一行的缩进）
        for child in token.children:
            if child.type in ("softbreak", "hardbreak"):
                lines.append([])
                forced.append(child.type == "hardbreak")
            else:
                lines[-1].append(child)
        levels = []
        for index, line in enumerate(lines):
            count = 0
            if line and line[0].type == "text":
                text = line[0].content
                count = len(text) - len(text.lstrip(INDENT_MARK))
                if count:
                    line[0].content = text[count:]
                    count = min(count, MAX_INDENT)
            if not count and forced[index] and index:
                count = levels[index - 1]
            levels.append(count)
        if not any(levels):
            continue
        rebuilt = []
        for line, count in zip(lines, levels):
            opener = Token("html_inline", "", 0)
            opener.content = f'<span class="ind ind-{count}">'
            closer = Token("html_inline", "", 0)
            closer.content = "</span>"
            rebuilt += [opener, *line, closer]
        token.children = rebuilt


_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)


def _br_rule(state, silent: bool) -> bool:
    """正文里只有“<br>”这一个 HTML 写法被当作强制换行（表格单元格里没法回车，要靠它）；其余 HTML 仍是普通文字。"""
    if state.src[state.pos] != "<":
        return False
    match = _BR_RE.match(state.src, state.pos, state.posMax)
    if not match:
        return False
    if not silent:
        state.push("hardbreak", "br", 0)
    state.pos = match.end()
    return True


def _build_parser() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "breaks": True, "linkify": True, "highlight": _highlight})
    md.enable(["table", "strikethrough", "linkify"])
    # 只把明确以 http(s):// 开头的文本识别为链接；不猜测 example.com 或邮箱，避免误伤
    md.linkify.set({"fuzzy_link": False, "fuzzy_email": False, "fuzzy_ip": False})
    md.use(footnote_plugin)
    container_plugin(md, "callout", validate=_callout_validate, render=_callout_render)
    md.inline.ruler.before("html_inline", "dezo_br", _br_rule)
    md.inline.ruler.before("emphasis", "dezo_highlight", _highlight_rule)
    md.inline.ruler.before("emphasis", "dezo_text_color", _text_color_rule)
    md.validateLink = _is_safe_link
    md.add_render_rule("image", _render_image)
    md.core.ruler.push("dezo_heading_ids", _assign_heading_ids)
    md.core.ruler.push("dezo_table_align", _table_alignment_classes)
    md.core.ruler.push("dezo_task_lists", _task_lists)
    md.core.ruler.push("dezo_indent", _indent_lines)
    return md


_PARSER = _build_parser()


def _attribute_filter(tag: str, attr: str, value: str):
    if attr == "id":
        if tag.startswith("h") and len(tag) == 2:
            return value if HEADING_ID_RE.match(value) else None
        if tag in ("li", "a"):  # 脚注：只接受 fn1 / fnref1 / fnref1:1 这种固定格式
            return value if FOOTNOTE_ID_RE.match(value) else None
        return None
    if attr == "class":
        if tag == "span":
            return value if (SPAN_CLASS_RE.match(value) or value == "img-missing" or value in TASK_SPAN_CLASSES or value in TEXT_COLOR_CLASSES or value in IND_CLASSES) else None
        if tag == "code":
            return value if CODE_CLASS_RE.match(value) else None
        if tag == "li":  # 任务项 / 脚注项；两者不会同时出现
            return value if value in CLASS_WHITELIST["li"] else None
        return value if value in CLASS_WHITELIST.get(tag, ()) else None
    if tag == "a" and attr == "href":
        return value
    if tag == "img":
        if attr == "src":
            return value if MEDIA_URL_RE.match(value) else None
        if attr == "loading":
            return "lazy" if value == "lazy" else None
        return value
    if tag == "ol" and attr == "start":
        return value if value.isdigit() and len(value) <= 6 else None
    return value


def sanitize_html(html: str) -> str:
    return nh3.clean(
        html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRIBUTES,
        attribute_filter=_attribute_filter,
        url_schemes=ALLOWED_LINK_SCHEMES,
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
    )


def render_markdown(text: str) -> str:
    """渲染并清理 Markdown，返回可直接嵌入页面的 HTML。"""
    raw = _PARSER.render(_protect_indent(text or ""))
    clean = sanitize_html(raw)
    # 清理后只剩白名单标签，字面量 <table> 一定是真实标签；包一层以便窄屏横向滚动。
    clean = clean.replace("<table>", '<div class="table-wrap" tabindex="0"><table>').replace(
        "</table>", "</table></div>"
    )
    return clean


# ---------- 目录与摘要 ----------
class _TocParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []
        self._current: dict | None = None

    def handle_starttag(self, tag, attrs):
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            attrs_d = dict(attrs)
            if attrs_d.get("id"):
                self._current = {"level": int(tag[1]), "id": attrs_d["id"], "text": ""}

    def handle_data(self, data):
        if self._current is not None:
            self._current["text"] += data

    def handle_endtag(self, tag):
        if self._current is not None and tag == f"h{self._current['level']}":
            self._current["text"] = re.sub(r"\s+", " ", self._current["text"]).strip()  # 标题里的换行折叠成空格
            if self._current["text"]:
                self.items.append(self._current)
            self._current = None


def extract_toc(html: str, max_level: int = 4) -> list[dict]:
    parser = _TocParser()
    parser.feed(html or "")
    return [item for item in parser.items if item["level"] <= max_level]


class _TextParser(HTMLParser):
    BLOCK = {"p", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "pre", "blockquote"}
    HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self, skip: set[str] | None = None):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = skip or set()
        self._depth = 0  # >0 表示处于被跳过的元素内部

    def handle_starttag(self, tag, attrs):
        if tag in self._skip:
            self._depth += 1
        if tag in self.BLOCK or (tag == "span" and (dict(attrs).get("class") or "").startswith("ind ")):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self._skip and self._depth:
            self._depth -= 1

    def handle_data(self, data):
        if not self._depth:
            self.parts.append(data)


def html_to_text(html: str, skip: set[str] | None = None) -> str:
    parser = _TextParser(skip)
    parser.feed(html or "")
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip()


def make_summary(markdown_text: str, limit: int = 120) -> str:
    """自动摘要：优先取正文段落（跳过小标题、代码块、表格），没有则退化为全部文字。"""
    html = render_markdown(markdown_text)
    text = html_to_text(html, skip=_TextParser.HEADINGS | {"pre", "table"}) or html_to_text(html)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"
