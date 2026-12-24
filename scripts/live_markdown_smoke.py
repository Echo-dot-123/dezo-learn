"""对线上站点的 Markdown 端到端冒烟（临时管理员）。只创建带随机后缀的草稿文章，结束时删除；不修改任何已有数据。

用法：BASE_URL=https://站点 ADMIN_USER=临时账号 ADMIN_PW=密码 python scripts/live_markdown_smoke.py [截图目录]
"""
import os
import re
import sys
import uuid
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ["BASE_URL"].rstrip("/")
USER, PW = os.environ["ADMIN_USER"], os.environ["ADMIN_PW"]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else None
TAG = uuid.uuid4().hex[:5]
results = []

DOC = """## 概览

行内代码 `SELECT * FROM t`，~~旧写法~~，**加粗**，直接贴网址 https://example.com/a?b=1 也能点。

| 左对齐 | 居中 | 右对齐 |
| :--- | :---: | ---: |
| 苹果 | `code` | 12 |
| 香蕉<br>第二行 | 说明 | 3 |

- [x] 已完成
- [ ] 待办

第一行
回车后第二行

```sql
SELECT 1;
```

荧光笔 ==黄底== ==红:红底==，彩色文字 {红:红字} {蓝:蓝字}。

::: 警告 先备份再操作
框里也能用 **粗体**、`代码` 和 ==重点==。

- 列表项
:::

::: 成功
完成
:::

脚注[^1]。

[^1]: 这是脚注。
"""


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name} {detail}", flush=True)


def main():
    title = f"Markdown测试{TAG}"
    created = None
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_context(viewport={"width": 1280, "height": 900}).new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.goto(BASE + "/admin/login")
            page.fill("#username", USER); page.fill("#password", PW)
            page.click("button[type=submit]"); page.wait_for_load_state("networkidle")
            check("临时管理员登录（HTTPS）", "/admin/" in page.url, page.url)

            page.goto(BASE + "/admin/articles/new", wait_until="networkidle")
            scripts = page.evaluate("() => [...document.scripts].map(s => s.getAttribute('src'))")
            check("编辑页引用的脚本带版本号（浏览器不会用旧缓存）", all(re.search(r"\?v=\d+$", s) for s in scripts if s and s.startswith("/static/")), str(scripts))
            check("工具栏 18 个按钮、3 个下拉与写法速查都在", page.locator("#md-toolbar button[data-md]").count() == 18 and page.locator("#md-toolbar select").count() == 3 and page.locator(".md-help").count() == 1)
            page.fill("#title", title)
            ta = page.locator("#body_markdown")
            ta.fill("初始")
            page.click("button.primary:has-text('保存')"); page.wait_for_load_state("networkidle")
            m = re.search(r"/admin/articles/(\d+)/edit", page.url)
            created = m.group(1) if m else None
            check("新建文章（草稿）", bool(created), page.url)
            if not created:
                raise RuntimeError("没有创建出自己的文章，中止")

            # 工具栏与快捷键
            ta.evaluate("el => { el.value = 'abc'; el.focus(); el.setSelectionRange(0, 3); }")
            page.click("#md-toolbar button[data-md=bold]")
            check("工具栏加粗", ta.input_value() == "**abc**", ta.input_value())
            page.keyboard.press("Control+Z")
            check("Ctrl+Z 撤销工具栏操作", ta.input_value() == "abc", ta.input_value())
            ta.evaluate("el => { el.value = '- 项目一'; el.focus(); el.setSelectionRange(el.value.length, el.value.length); }")
            page.keyboard.press("Enter")
            check("列表回车自动续写", ta.input_value() == "- 项目一\n- ", repr(ta.input_value()))

            ta.evaluate("el => { el.value = '文字'; el.focus(); el.setSelectionRange(0, 2); }")
            page.select_option("#md-callout", label="危险")
            check("提示框下拉：选中文字放进框里", ta.input_value().startswith("::: 危险\n文字\n:::"), repr(ta.input_value()))
            ta.evaluate("el => { el.value = '文字'; el.focus(); el.setSelectionRange(0, 2); }")
            page.select_option("#md-hl", label="红")
            check("荧光色下拉", ta.input_value() == "==红:文字==", repr(ta.input_value()))

            # 完整文档：实时预览 → 保存 → 预览页实际渲染
            ta.evaluate("(el, v) => { el.value = v; el.dispatchEvent(new Event('input', {bubbles: true})); }", DOC)
            page.wait_for_function("() => document.querySelector('#preview-surface table') !== null", timeout=10000)
            if OUT: page.screenshot(path=str(OUT / "live-md-editor.png"))
            page.click("button.primary:has-text('保存')"); page.wait_for_load_state("networkidle")
            check("保存含各种语法的正文", "已保存" in page.content())

            page.goto(f"{BASE}/admin/articles/{created}/preview", wait_until="networkidle")
            info = page.evaluate("""() => {
                const cs = (e, p) => getComputedStyle(e)[p];
                const s = document.querySelector('.prose s');
                const a = document.querySelector('.prose p a[href^="https://example.com"]');
                const fn = document.querySelector('.prose sup.footnote-ref a');
                return {ths: [...document.querySelectorAll('.prose th')].map(e => cs(e, 'textAlign')),
                  strike: s ? cs(s, 'textDecorationLine') : null, link: !!a,
                  tasks: document.querySelectorAll('.prose li.task-item').length, done: document.querySelectorAll('.prose .tk-done').length,
                  code: !!document.querySelector('.prose p code'), hl: !!document.querySelector('.prose pre.highlight'),
                  fn: !!(fn && document.querySelector(fn.getAttribute('href'))),
                  overflow: document.documentElement.scrollWidth > window.innerWidth + 1};
            }""")
            check("表格对齐生效（左/中/右）", info["ths"] == ["left", "center", "right"], str(info["ths"]))
            check("删除线、网址链接、行内代码、代码块高亮", info["strike"] == "line-through" and info["link"] and info["code"] and info["hl"], str(info))
            check("任务列表（2 项，1 项已勾选）", info["tasks"] == 2 and info["done"] == 1, str(info))
            check("脚注可跳转；页面无横向溢出", info["fn"] and not info["overflow"], str(info))
            col = page.evaluate("""() => { const cs = (e, p) => getComputedStyle(e)[p]; const q = s => document.querySelector(s);
                return {warn: q('.prose .callout-warning') && cs(q('.prose .callout-warning'), 'borderLeftColor'), warnTitle: q('.callout-warning .callout-title') && q('.callout-warning .callout-title').textContent,
                  ok: !!q('.prose .callout-success'), inner: !!q('.callout-warning li') && !!q('.callout-warning code') && !!q('.callout-warning mark'),
                  mark: q('.prose > p > mark') && cs(q('.prose > p > mark'), 'backgroundColor'), red: q('.prose .c-red') && cs(q('.prose .c-red'), 'color')}; }""")
            check("提示框（警告橙/成功绿）、标题、框内列表与代码", col["warn"] == "rgb(181, 71, 8)" and col["warnTitle"] == "先备份再操作" and col["ok"] and col["inner"], str(col))
            check("荧光笔黄底与红色文字", col["mark"] == "rgb(255, 240, 163)" and col["red"] == "rgb(180, 35, 24)", str(col))
            if OUT: page.screenshot(path=str(OUT / "live-md-preview.png"), full_page=True)

            slug_page = b.new_context().new_page()
            page.goto(f"{BASE}/admin/articles/{created}/edit", wait_until="networkidle")
            slug = page.input_value("#slug")
            br = page.evaluate("() => ({cell: document.querySelectorAll('.prose td br').length, para: [...document.querySelectorAll('.prose > p')].some(p => p.textContent.includes('第一行') && p.querySelectorAll('br').length === 1)})")
            check("回车换行（同段两行）与表格单元格 <br> 在线上生效", br["cell"] == 1 and br["para"], str(br))
            check("匿名访问该草稿 → 404", slug_page.request.get(f"{BASE}/articles/{slug}", max_redirects=0).status == 404)
        finally:
            try:
                if created:
                    page.goto(f"{BASE}/admin/articles/{created}/delete", wait_until="networkidle")
                    page.check("#confirm_delete"); page.click("button.danger"); page.wait_for_load_state("networkidle")
                page.goto(BASE + "/admin/articles", wait_until="networkidle")
                check("测试文章已清理", TAG not in page.content())
            except Exception as exc:
                check("清理", False, repr(exc)[:150])
            b.close()
    check("浏览器控制台无脚本错误", not errors, str(errors[:2]))
    print(f"\n合计 {len(results)} 项，通过 {sum(results)}，失败 {len(results) - sum(results)}  标签={TAG}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
