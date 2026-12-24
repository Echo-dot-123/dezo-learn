"""常用 Markdown 写法的渲染结果（不依赖数据库）。每项都对应一次实测中发现的问题或需要守住的行为。"""
import re
from html.parser import HTMLParser

import pytest

from app.services.rendering import extract_toc, make_summary, render_markdown


def elements(html):
    found = []

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            found.append((tag, dict(attrs)))

    P().feed(html)
    return found


# ---------- 基础写法（实测正常，需守住） ----------
def test_inline_code_is_escaped_and_supports_backticks():
    html = render_markdown("用 `SELECT * FROM t WHERE a<b` 查询，`` a`b ``")
    assert "<code>SELECT * FROM t WHERE a&lt;b</code>" in html and "<code>a`b</code>" in html


def test_inline_code_does_not_interpret_markdown_or_html():
    html = render_markdown("`**不是粗体** <script>alert(1)</script>`")
    assert "<strong>" not in html and "<script" not in html and "&lt;script&gt;" in html


def test_basic_table_with_code_and_pipe_escape():
    html = render_markdown("| 表达式 | 说明 |\n| --- | --- |\n| `a \\| b` | 按位或 |\n| 普通 | <b>x</b> |\n")
    assert '<div class="table-wrap"' in html and "<th>表达式</th>" in html
    assert "<code>a | b</code>" in html and "&lt;b&gt;x&lt;/b&gt;" in html


def test_nested_lists_quotes_headings_and_ordered_start():
    html = render_markdown("- 一\n  - 一.一\n    - 一.一.一\n\n3. 三\n4. 四\n\n> 外\n>> 内\n\n# h1\n###### h6")
    assert html.count("<ul>") == 3 and '<ol start="3">' in html and html.count("<blockquote>") == 2
    assert [t["level"] for t in extract_toc(html, max_level=6)] == [1, 6]


def test_hard_breaks_and_escapes():
    assert "第一行<br>" in render_markdown("第一行  \n第二行") and "第一行<br>" in render_markdown("第一行\\\n第二行")
    assert "第一行<br>\n第二行" in render_markdown("第一行\n第二行")  # 本站约定：回车就是换行（空一行才分段）
    assert "<em>" not in render_markdown("\\*不是斜体\\*")


# ---------- 实测发现的缺陷 ----------
def test_strikethrough_renders_instead_of_being_stripped():
    """回归：markdown-it 输出 <s>，曾因白名单只有 <del> 而被整个剥掉，读者看不到删除线。"""
    html = render_markdown("~~删除~~ 与 **粗**")
    assert "<s>删除</s>" in html and "<strong>粗</strong>" in html


def test_table_alignment_uses_classes_not_inline_style():
    """回归：:---: 等对齐会生成内联 style，被清理丢弃（且违反 CSP），对齐失效。"""
    html = render_markdown("| 左 | 中 | 右 | 默认 |\n| :--- | :---: | ---: | --- |\n| a | b | c | d |\n")
    assert re.findall(r"<th class=\"(al-[lcr])\">", html) == ["al-l", "al-c", "al-r"]
    assert re.findall(r"<td class=\"(al-[lcr])\">", html) == ["al-l", "al-c", "al-r"]
    assert "<th>默认</th>" in html and "<td>d</td>" in html
    assert "style" not in html


def test_task_lists():
    html = render_markdown("- [x] 已完成 **粗**\n- [ ] 待办\n- 普通项\n- [x]\n1. [ ] 有序里的任务\n")
    assert html.count('class="task-item"') == 4
    assert '<span class="tk tk-done">☑</span> 已完成 <strong>粗</strong>' in html
    assert '<span class="tk tk-todo">☐</span> 待办' in html and "<li>普通项</li>" in html
    assert "[x]" not in html and "[ ]" not in html


def test_task_marker_in_code_or_middle_of_text_is_left_alone():
    html = render_markdown("- 文字 [x] 中间\n\n`- [ ] 代码里`\n\n```\n- [ ] 围栏里\n```\n")
    assert "tk" not in html and "文字 [x] 中间" in html and "- [ ] 围栏里" in html


def test_bare_https_urls_become_links_but_only_explicit_schemes():
    html = render_markdown("访问 https://example.com/a?b=1&c=2 看；也有 http://a.cn。example.com 与 a@b.cn 不自动转换")
    assert '<a href="https://example.com/a?b=1&amp;c=2" rel="noopener noreferrer nofollow">' in html
    assert '<a href="http://a.cn"' in html
    assert html.count("<a ") == 2


def test_autolink_does_not_apply_inside_code_and_never_to_dangerous_schemes():
    html = render_markdown("`https://example.com`\n\n```\nhttps://example.com\n```\n\njavascript:alert(1) data:text/html,x ftp://x.y/z vbscript:x file:///etc/passwd")
    assert "<a " not in html


def test_footnotes_render_with_backrefs_and_safe_ids():
    """回归：[^1] 曾被当作链接定义，生成指向乱码地址的链接。"""
    html = render_markdown("文字[^1]，再引用[^1]，另一处[^n]。\n\n[^1]: 脚注内容 **粗**\n[^n]: 第二条")
    assert '<sup class="footnote-ref"><a href="#fn1" id="fnref1"' in html and 'id="fnref1:1"' in html
    assert '<li id="fn1" class="footnote-item">' in html and 'class="footnote-backref"' in html
    assert "%E8%84%9A" not in html and '<section class="footnotes">' in html
    for tag, attrs in elements(html):
        if "id" in attrs:
            assert re.fullmatch(r"(fn|fnref)\d{1,4}(:\d{1,3})?|sec-\d+", attrs["id"]), attrs
    assert "只有引用[^x]" in render_markdown("只有引用[^x]")  # 没有定义时保持原样


# ---------- 新增能力不能放松安全 ----------
@pytest.mark.parametrize("payload", [
    '<th class="al-c" onclick="alert(1)">x</th>',
    '<span class="tk tk-done" onmouseover="alert(1)">x</span>',
    '<li class="task-item" id="fn1" style="color:red">x</li>',
    '<a href="javascript:alert(1)" class="footnote-backref" id="evil">x</a>',
    '<section class="footnotes"><script>alert(1)</script></section>',
    '<input type="checkbox" checked onclick="alert(1)">',
    '<sup class="footnote-ref"><a href="#fn1" id="x" onclick="alert(1)">1</a></sup>',
    '<div class="callout callout-danger" onclick="alert(1)">x</div>',
    '<p class="callout-title" style="color:red">x</p>',
    '<mark class="hl-red" onmouseover="alert(1)">x</mark>',
    '<span class="c-red" style="position:fixed">x</span>',
])
def test_raw_html_with_our_classes_is_still_just_text(payload):
    html = render_markdown(f"前文\n\n{payload}\n\n后文")
    tags = {t for t, _ in elements(html)}
    assert tags <= {"p"}  # 原始 HTML 只会变成被转义的文字，不会生成任何元素
    assert "<script" not in html and "<input" not in html


def test_user_controlled_text_cannot_forge_classes_ids_or_styles():
    md = ('[链接](https://a.cn "t")\n\n- [x] <b>x</b> [bad](javascript:alert(1))\n\n'
          '| a |\n| :---: |\n| <img src=x onerror=alert(1)> |\n\n'
          '脚注[^1]\n\n[^1]: <script>alert(1)</script> [x](javascript:alert(2))\n')
    html = render_markdown(md)
    for tag, attrs in elements(html):
        assert not any(k.startswith("on") or k == "style" for k in attrs), (tag, attrs)
        if tag == "a":
            assert not attrs.get("href", "").lower().startswith(("javascript:", "data:", "vbscript:"))
        assert tag in {"p", "ul", "ol", "li", "span", "table", "thead", "tbody", "tr", "th", "td", "a", "sup", "section", "hr", "div"}, tag
    assert "<script" not in html and "<img" not in html and "<input" not in html


def test_class_values_outside_the_whitelist_are_dropped():
    from app.services.rendering import sanitize_html

    cleaned = sanitize_html('<table><tr><th class="evil al-c">a</th><td class="al-c">b</td></tr></table><li class="x">c</li><span class="tk tk-done evil">d</span>'
                            '<a href="#fn1" id="fnref1" class="footnote-backref bad">e</a><ol class="footnotes-list x"></ol>')
    assert 'class="evil' not in cleaned and 'class="x"' not in cleaned and "bad" not in cleaned and "tk-done evil" not in cleaned
    assert '<td class="al-c">' in cleaned and 'id="fnref1"' in cleaned


def test_summary_ignores_markdown_syntax_in_new_features():
    s = make_summary("- [x] 完成了 **重要** 的事 ~~旧~~ 见 https://example.com[^1]\n\n[^1]: 脚注", limit=200)
    assert "<" not in s and "[x]" not in s and "完成了" in s


# ---------- 颜色提醒：提示框 / 荧光笔 / 彩色文字 ----------
CALLOUT_CASES = [("提示", "info", "提示"), ("注意", "caution", "注意"), ("警告", "warning", "警告"), ("危险", "danger", "危险"), ("成功", "success", "成功"),
                 ("info", "info", "提示"), ("caution", "caution", "注意"), ("warning", "warning", "警告"), ("danger", "danger", "危险"), ("success", "success", "成功")]


@pytest.mark.parametrize("word,css,title", CALLOUT_CASES)
def test_callout_types_use_default_titles(word, css, title):
    html = render_markdown(f"::: {word}\n内容\n:::\n")
    assert f'<div class="callout callout-{css}">' in html and f'<p class="callout-title">{title}</p>' in html
    assert "<p>内容</p>" in html and html.count("<div") == 1 and html.count("</div>") == 1


def test_callout_custom_title_and_block_content():
    html = render_markdown("::: warning 先备份再操作\n含 **粗体**、`代码` 和 [链接](https://a.cn)\n\n- 列表一\n- 列表二\n\n```sql\nSELECT 1;\n```\n:::\n\n后面的段落")
    assert '<p class="callout-title">先备份再操作</p>' in html and "<strong>粗体</strong>" in html and "<li>列表二</li>" in html
    assert 'class="language-sql"' in html and html.rstrip().endswith("<p>后面的段落</p>")
    assert html.index("</div>") < html.index("后面的段落")  # 框在 ::: 结束处关闭


def test_callout_title_is_escaped_and_capped():
    html = render_markdown("::: info <script>alert(1)</script> & <b>x</b>\n正文\n:::")
    assert "<script" not in html and "&lt;script&gt;" in html and "<b>" not in html
    assert len(re.search(r'<p class="callout-title">(.*?)</p>', render_markdown("::: info " + "长" * 500 + "\n正文\n:::")).group(1)) == 60


def test_callout_edge_cases():
    unknown = render_markdown("::: foo\n正文\n:::")
    assert "callout" not in unknown and "::: foo" in unknown            # 不认识的类型按普通文字
    assert "callout" not in render_markdown("::: \n正文\n:::") and "callout" not in render_markdown(":: info\n正文\n::")
    assert render_markdown("::: info\n没写结束标记").count("</div>") == 1   # 文末自动闭合
    assert "callout" not in render_markdown("```\n::: info\n内容\n:::\n```")  # 代码块里不解析
    nested = render_markdown("- 项\n\n  ::: success\n  列表里的提示框\n  :::\n")
    assert "callout-success" in nested and "<li>" in nested
    outer = render_markdown(":::: warning\n外层\n\n::: info\n内层\n:::\n::::")
    assert outer.count('class="callout ') == 2 and outer.count("</div>") == 2


def test_highlight_default_and_colored():
    html = render_markdown("==重点== 与 ==红:红底== ==绿色：全角冒号== ==黄:黄== ==蓝:**粗**==")
    assert "<mark>重点</mark>" in html and '<mark class="hl-red">红底</mark>' in html and '<mark class="hl-green">全角冒号</mark>' in html
    assert "<mark>黄</mark>" in html and '<mark class="hl-blue"><strong>粗</strong></mark>' in html


@pytest.mark.parametrize("text", [
    "a == b == c", "1==2==3", "====", "== 空格开头==", "==空格结尾 ==", "==未闭合", "== ==", "`==代码里==`", "\\==转义==", "==黑:不认识的颜色==",
])
def test_highlight_leaves_non_markup_alone(text):
    html = render_markdown(text)
    if text == "==黑:不认识的颜色==":
        assert "<mark>黑:不认识的颜色</mark>" in html  # 前缀不是颜色名时，整段按普通高亮、冒号保留
    else:
        assert "<mark" not in html


def test_highlight_works_with_other_inline_syntax():
    html = render_markdown("**==粗加高亮==**，==高亮里有 `a==b` 代码==，==含 [链接](https://a.cn)== 与脚注[^1]\n\n[^1]: x")
    assert "<strong><mark>粗加高亮</mark></strong>" in html and "<code>a==b</code>" in html and '<mark>含 <a href="https://a.cn"' in html


def test_text_colors():
    html = render_markdown("{红:红字} {绿色：绿} {蓝:**粗蓝**} {橙:a} {紫:b} {灰:c}")
    for cls in ("c-red", "c-green", "c-blue", "c-orange", "c-purple", "c-gray"):
        assert f'<span class="{cls}">' in html
    assert '<span class="c-blue"><strong>粗蓝</strong></span>' in html


@pytest.mark.parametrize("text", ["{黑:不行}", "{黄:黄字难读，不提供}", "{red:英文名不支持}", "{红:未闭合", "{红:}", "`{红:代码里}`", "\\{红:转义}", "{红}"])
def test_text_color_only_for_fixed_names(text):
    assert 'class="c-' not in render_markdown(text)


def test_colors_cannot_be_arbitrary_values_or_inject_styles():
    html = render_markdown("{红:x} ==红:y== {red;position:fixed:z} =={#ff0000:w}== {红:<b onclick=1>t</b>}")
    for tag, attrs in elements(html):
        assert "style" not in attrs and not any(k.startswith("on") for k in attrs), (tag, attrs)
        assert tag in {"p", "span", "mark"}, tag
    assert "#ff0000" in html and "position:fixed" in html  # 作为普通文字原样显示


def test_color_classes_outside_whitelist_are_dropped():
    from app.services.rendering import sanitize_html

    cleaned = sanitize_html('<div class="callout callout-danger evil">a</div><div class="x">b</div><mark class="hl-red bad">c</mark><mark class="hl-gold">d</mark>'
                            '<span class="c-red evil">e</span><span class="c-pink">f</span><p class="callout-title x">g</p><p class="callout-title">h</p>')
    assert 'class="callout callout-danger evil"' not in cleaned and 'class="x"' not in cleaned and "bad" not in cleaned
    assert "hl-gold" not in cleaned and "evil" not in cleaned and "c-pink" not in cleaned
    assert 'class="callout-title x"' not in cleaned and '<p class="callout-title">h</p>' in cleaned
    assert "<div>a</div>" in cleaned and "<mark>d</mark>" in cleaned


def test_summary_ignores_color_syntax():
    s = make_summary("::: warning 标题\n==重点== 与 {红:红字} 正文\n:::", limit=200)
    assert "==" not in s and "{" not in s and ":::" not in s and "重点" in s and "红字" in s


def test_color_syntax_does_not_break_headings_toc_or_tables():
    html = render_markdown("## 带 ==高亮== 的标题\n\n| 列 | 值 |\n| --- | --- |\n| {红:红} | ==黄== |\n")
    assert [t["text"] for t in extract_toc(html)] == ["带 高亮 的标题"]
    assert '<td><span class="c-red">红</span></td>' in html and "<td><mark>黄</mark></td>" in html


# ---------- 手动换行 ----------
def test_enter_is_a_line_break_and_blank_line_is_a_new_paragraph():
    html = render_markdown("第一行\n第二行\n\n新段落")
    assert "<p>第一行<br>\n第二行</p>" in html and "<p>新段落</p>" in html
    assert render_markdown("只有一行").count("<br>") == 0


def test_all_line_break_spellings_give_exactly_one_br():
    for text in ("甲\n乙", "甲\\\n乙", "甲  \n乙", "甲<br>乙", "甲<BR/>乙", "甲<br />乙"):
        assert render_markdown(text).count("<br>") == 1, text


def test_br_tag_works_in_table_cells_lists_and_headings():
    html = render_markdown("| 列 | 值 |\n| --- | --- |\n| 甲<br>乙 | x |\n\n- 项<br>续\n\n## 标题<br>二")
    assert "<td>甲<br>\n乙</td>" in html and "<li>项<br>\n续</li>" in html and "标题<br>\n二</h2>" in html
    assert [t["text"] for t in extract_toc(html)] == ["标题 二"]


def test_only_a_bare_br_tag_is_recognised_other_html_stays_text():
    html = render_markdown("<brx> <b>粗</b> <br onclick=alert(1)> <br class=x> `<br>` <img src=x>")
    assert "<br" not in html.replace("&lt;br", "")  # 没有生成任何真实 br
    assert "&lt;br onclick=alert(1)&gt;" in html and "<code>&lt;br&gt;</code>" in html and "<img" not in html and "<b>" not in html


def test_line_breaks_inside_callouts_tasks_and_footnotes():
    html = render_markdown("::: 提示\n框里\n回车\n:::\n\n- [ ] 任务\n  续行\n\n脚注[^1]\n\n[^1]: 第一行\n    第二行")
    assert "<p>框里<br>\n回车</p>" in html and "任务<br>\n续行" in html


def test_summary_and_search_text_not_polluted_by_breaks():
    s = make_summary("第一行\n第二行<br>第三行\n\n第四段", limit=100)
    assert "<" not in s and "第一行 第二行" in s and "第三行" in s
