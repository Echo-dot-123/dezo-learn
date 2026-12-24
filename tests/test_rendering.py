"""Markdown 渲染与 XSS 清理（验收 8）。不依赖数据库。"""
import re

import pytest

from app.services.rendering import extract_toc, make_summary, render_markdown

MEDIA = "/media/" + "a" * 32


@pytest.mark.parametrize(
    "payload",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "<a href=\"javascript:alert(1)\">x</a>",
        "<iframe src=\"https://evil.example\"></iframe>",
        "<svg onload=alert(1)></svg>",
        "<div onclick=\"alert(1)\">x</div>",
        "<style>body{display:none}</style>",
        "<object data=\"x\"></object>",
        "<form action=\"https://evil\"><input></form>",
    ],
)
def test_raw_html_never_becomes_active(payload):
    html = render_markdown(f"前文\n\n{payload}\n\n后文")
    assert "<script" not in html and "<iframe" not in html and "<svg" not in html
    assert "<form" not in html and "<style" not in html and "<object" not in html
    assert not re.search(r"<[a-z]+[^>]*\son\w+=", html, re.I)
    assert "javascript:" not in html.lower() or "<a " not in html.lower()


@pytest.mark.parametrize(
    "link",
    [
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        " javascript:alert(1)",
        "vbscript:msgbox(1)",
        "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
        "file:///etc/passwd",
        "java\tscript:alert(1)",
    ],
)
def test_dangerous_link_schemes_are_not_rendered_as_links(link):
    html = render_markdown(f"[点我]({link})")
    assert "<a " not in html
    assert 'href="javascript' not in html.lower()


def test_safe_links_keep_rel_and_scheme():
    html = render_markdown("[a](https://example.com) [b](/articles/x) [c](mailto:a@b.cn)")
    assert 'href="https://example.com"' in html
    assert 'rel="noopener noreferrer nofollow"' in html
    assert 'href="/articles/x"' in html and 'href="mailto:a@b.cn"' in html


def test_angle_bracket_autolink_with_bad_scheme_is_blocked():
    assert "<a " not in render_markdown("<javascript:alert(1)>")


def test_images_only_allow_managed_media_urls():
    ok = render_markdown(f"![图](<{MEDIA}>)")
    assert f'src="{MEDIA}"' in ok and "<img" in ok
    for src in ["https://example.com/a.png", "//evil.com/a.png", "/static/x.png", "file:///etc/passwd",
                "data:image/png;base64,AAAA", "javascript:alert(1)", "/media/../etc/passwd", "../a.png"]:
        html = render_markdown(f"![说明文字]({src})")
        assert "<img" not in html, src
        assert "img-missing" in html or "![说明文字]" in html  # 显示占位或保留字面文本，不加载资源


def _elements(html):
    """解析出真实元素 [(tag, {attr: value})]，被转义成文字的内容不会出现在这里。"""
    from html.parser import HTMLParser

    found = []

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            found.append((tag, dict(attrs)))

    P().feed(html)
    return found


def test_alt_text_is_escaped():
    html = render_markdown(f'![x" onerror="alert(1)]({MEDIA})')
    imgs = [attrs for tag, attrs in _elements(html) if tag == "img"]
    assert len(imgs) == 1
    assert set(imgs[0]) <= {"src", "alt", "loading"}
    assert imgs[0]["alt"] == 'x" onerror="alert(1)'  # 只是 alt 的文字内容


def test_code_fence_is_highlighted_and_escaped():
    html = render_markdown('```python\nprint("<script>alert(1)</script>")\n```')
    assert '<pre class="highlight"><code class="language-python">' in html
    assert "<script" not in html
    assert "&lt;script&gt;" in html


def test_code_fence_with_malicious_language_is_plain():
    html = render_markdown('```"><script>alert(1)</script>\ncode\n```')
    assert "<script" not in html


def test_unknown_language_still_renders_code():
    html = render_markdown("```nosuchlang\nx = 1\n```")
    assert "<pre><code" in html and "x = 1" in html


def test_tables_are_wrapped_for_horizontal_scroll():
    html = render_markdown("| a | b |\n| --- | --- |\n| 1 | 2 |")
    assert '<div class="table-wrap" tabindex="0"><table>' in html and "</table></div>" in html
    assert "<th>" in html and "<td>" in html


def test_literal_table_text_does_not_get_wrapped():
    html = render_markdown("文字里写 `<table>` 标签")
    assert "table-wrap" not in html
    assert "&lt;table&gt;" in html


def test_heading_ids_and_toc():
    html = render_markdown("# 一级\n\n## 二级 A\n\n### 三级\n\n## 二级 B\n\n##### 太深")
    toc = extract_toc(html)
    assert [t["level"] for t in toc] == [1, 2, 3, 2]
    assert [t["text"] for t in toc] == ["一级", "二级 A", "三级", "二级 B"]
    assert all(re.match(r"^sec-\d+$", t["id"]) for t in toc)
    assert len({t["id"] for t in toc}) == 4


def test_user_cannot_inject_ids_or_classes():
    html = render_markdown('<h2 id="evil" class="x">t</h2>\n\n<span class="admin">y</span>')
    assert _elements(html) == [("p", {}), ("p", {})]  # 原始 HTML 只会变成被转义的文字
    # 即使 markdown 自己生成的元素，也不能带上用户可控的 id/class
    html = render_markdown("## 标题")
    assert [(t, a) for t, a in _elements(html) if t == "h2"] == [("h2", {"id": "sec-1"})]


def test_summary_is_plain_text_and_truncated():
    s = make_summary("# 标题\n\n" + "很长的正文。" * 100, limit=50)
    assert len(s) <= 50 and "<" not in s and s.endswith("…")


def test_empty_markdown():
    assert render_markdown("") == ""


def test_summary_skips_headings_code_and_tables_but_falls_back():
    body = "## 概述\n\n真正的第一段。\n\n```python\nsecret_code()\n```\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\n第二段。"
    summary = make_summary(body)
    assert summary == "真正的第一段。 第二段。"
    assert make_summary("## 只有标题") == "只有标题"  # 没有正文时不返回空摘要
