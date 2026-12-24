"""真浏览器验证：Markdown 工具栏、快捷键、列表回车续写、撤销，以及写出的各种语法在读者页面上的真实显示效果。
使用本地测试库（不碰任何线上数据）。用法：TEST_DATABASE_URL=...xxx_test... python tests/browser_markdown.py [截图目录]
"""
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import AdminUser  # noqa: E402

PW = "Markdown-Check-Passw0rd"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="md-shots-"))
OUT.mkdir(parents=True, exist_ok=True)
results = []


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name} {detail}", flush=True)


FULL_DOC = """## 概览

行内代码 `SELECT * FROM t`，~~旧写法~~，**加粗**，*斜体*，直接贴网址 https://example.com/a?b=1 也能点。

## 表格

| 左对齐 | 居中 | 右对齐 |
| :--- | :---: | ---: |
| 苹果 | `code` | 12 |
| 香蕉<br>第二行 | 说明很长很长很长很长很长很长很长很长很长很长 | 345 |

## 任务

- [x] 已完成
- [ ] 待办
  - [ ] 子任务

## 换行

第一行
回车后的第二行

新的一段

## 提醒

荧光笔 ==黄底== ==红:红底== ==绿:绿底==，彩色文字 {红:红字} {蓝:蓝字} {橙:橙字}。

::: 警告 先备份再操作
这里有 ==重点== 与 `代码`。

- 列表项
:::

::: 提示
蓝色提示框
:::

::: 危险
红色
:::

::: 成功
绿色
:::

::: 注意
黄色
:::

## 代码

```sql
SELECT 1;
```

脚注示例[^1]。

[^1]: 这是脚注。
"""


def main():
    url = os.environ["TEST_DATABASE_URL"]
    app = create_app({"APP_ENV": "testing", "SECRET_KEY": "md-check-secret-key-0123456789abcdef0123456789", "DATABASE_URL": url,
                      "STORAGE_ROOT": tempfile.mkdtemp(prefix="md-storage-"), "SITE_NAME": "Markdown 测试站"}, use_environment=False)
    with app.app_context():
        with db.engine.begin() as c:
            c.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            for (t,) in c.execute(text("SHOW TABLES")).fetchall():
                if t != "alembic_version":
                    c.execute(text(f"TRUNCATE TABLE `{t}`"))
            c.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        u = AdminUser(username="admin"); u.set_password(PW); db.session.add(u); db.session.commit()
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/admin/login")
        page.fill("#username", "admin"); page.fill("#password", PW)
        page.click("button[type=submit]"); page.wait_for_load_state("networkidle")
        page.goto(base + "/admin/articles/new")
        page.fill("#title", "Markdown 测试")
        page.fill("#body_markdown", "初始")
        page.click("button.primary:has-text('保存')"); page.wait_for_load_state("networkidle")
        article_url = page.url
        ta = page.locator("#body_markdown")

        def put(value, start=None, end=None):
            """设置正文与选区（start/end 为 None 时光标放末尾）。"""
            ta.evaluate("""(el, [v, s, e]) => { el.value = v; el.focus();
                el.setSelectionRange(s === null ? v.length : s, e === null ? (s === null ? v.length : s) : e); }""", [value, start, end])

        def val():
            return ta.input_value()

        def sel():
            return ta.evaluate("el => el.value.slice(el.selectionStart, el.selectionEnd)")

        def tool(name):
            page.click(f"#md-toolbar button[data-md={name}]")

        # ---------------- 工具栏：行内格式 ----------------
        put("abc", 0, 3); tool("bold")
        check("加粗：选中文字被 ** 包住且仍保持选中", val() == "**abc**" and sel() == "abc", repr(val()))
        tool("bold")
        check("再点一次加粗：取消加粗", val() == "abc" and sel() == "abc", repr(val()))
        put("", 0, 0); tool("bold")
        check("无选中时加粗：插入占位文字并选中，可直接覆盖输入", val() == "**加粗文字**" and sel() == "加粗文字", repr(val()))
        page.keyboard.type("重点")
        check("占位文字被选中，直接输入即可替换", val() == "**重点**", repr(val()))
        put("**x**", 2, 3); tool("italic")
        check("在加粗文字里加斜体 → 粗斜体（不会误把加粗当成斜体取消）", val() == "***x***", repr(val()))
        put("", 0, 0); tool("italic")
        check("斜体占位", val() == "*斜体文字*", repr(val()))
        put("旧", 0, 1); tool("strike")
        check("删除线", val() == "~~旧~~", repr(val()))
        put("SELECT", 0, 6); tool("code")
        check("行内代码", val() == "`SELECT`", repr(val()))
        put("", 0, 0); tool("code")
        check("行内代码占位", val() == "`代码`" and sel() == "代码", repr(val()))

        # ---------------- 荧光笔 / 彩色文字 / 提示框 ----------------
        put("重点", 0, 2); tool("mark")
        check("荧光笔按钮：选中文字被 == 包住并保持选中", val() == "==重点==" and sel() == "重点", repr(val()))
        tool("mark")
        check("再点一次：取消荧光笔", val() == "重点" and sel() == "重点", repr(val()))
        put("", 0, 0); tool("mark")
        check("荧光笔无选中：插入占位文字并选中", val() == "==重点文字==" and sel() == "重点文字", repr(val()))
        put("重点", 0, 2); page.select_option("#md-hl", label="红")
        check("荧光色下拉：选红色 → ==红:文字==，文字仍被选中", val() == "==红:重点==" and sel() == "重点", repr(val()))
        page.select_option("#md-hl", label="绿")
        check("换一种荧光色：替换前缀而不是叠加", val() == "==绿:重点==", repr(val()))
        page.select_option("#md-hl", label="黄")
        check("选回黄色：变成最简写法 ==文字==", val() == "==重点==", repr(val()))
        page.select_option("#md-hl", label="黄")
        check("同色再选一次：取消", val() == "重点", repr(val()))
        check("下拉选完自动复位到提示项，且焦点回到正文", page.eval_on_selector("#md-hl", "e => e.selectedIndex") == 0 and page.evaluate("document.activeElement.id") == "body_markdown")
        put("", 0, 0); page.select_option("#md-hl", label="蓝")
        check("荧光色无选中：插入带颜色的占位文字", val() == "==蓝:重点文字==" and sel() == "重点文字", repr(val()))
        put("文字", 0, 2); page.select_option("#md-color", label="红")
        check("文字色下拉：{红:文字}", val() == "{红:文字}" and sel() == "文字", repr(val()))
        page.select_option("#md-color", label="绿")
        check("换文字色：替换前缀", val() == "{绿:文字}", repr(val()))
        page.select_option("#md-color", label="绿")
        check("同色再选：取消", val() == "文字", repr(val()))
        put("", 0, 0); page.select_option("#md-color", label="紫")
        check("文字色无选中：插入占位", val() == "{紫:文字}" and sel() == "文字", repr(val()))
        put("说明文字", 0, 4); page.select_option("#md-callout", label="警告")
        check("提示框：选中文字放进框里，独占一段", val() == "::: 警告\n说明文字\n:::\n\n" and sel() == "说明文字", repr(val()))
        page.keyboard.press("Control+Z")
        check("Ctrl+Z 可以撤销下拉里的操作", val() == "说明文字", repr(val()))
        put("前文"); page.select_option("#md-callout", label="提示")
        check("提示框：无选中时插入模板，与前文空一行并选中“内容”", val() == "前文\n\n::: 提示\n内容\n:::\n\n" and sel() == "内容", repr(val()))
        for kind in ("注意", "危险", "成功"):
            put(""); page.select_option("#md-callout", label=kind)
            check(f"提示框类型「{kind}」", val().startswith(f"::: {kind}\n内容\n:::"), repr(val()))

        # ---------------- 手动换行 ----------------
        put("甲乙", 1, 1); tool("br")
        check("换行按钮：在光标处插入 <br>，光标停在它后面", val() == "甲<br>乙" and ta.evaluate("el => el.selectionStart") == 5, repr(val()))
        page.keyboard.type("丙")
        check("插入后可以接着输入", val() == "甲<br>丙乙", repr(val()))
        put("选中的文字", 0, 3); tool("br")
        check("有选中文字时：不删除文字，<br> 加在选区后面", val() == "选中的<br>文字", repr(val()))
        put("| 列 | 值 |\n| --- | --- |\n| 甲乙 | x |", 27, 27); tool("br")
        check("在表格单元格里也能插入换行", "| 甲<br>乙 | x |" in val(), repr(val()))
        put("文字\n下一行"); page.keyboard.press("Enter")
        check("普通回车仍是普通换行（不插入任何符号）", val() == "文字\n下一行\n", repr(val()))

        # ---------------- 链接 ----------------
        put("看文档", 1, 3); tool("link")
        check("链接：选中文字变成 [文字](https://)，且地址部分被选中便于粘贴", val() == "看[文档](https://)" and sel() == "https://", repr(val()))
        put("https://example.com/x", 0, 21); tool("link")
        check("选中网址时：变成 [链接文字](网址)，选中“链接文字”", val() == "[链接文字](https://example.com/x)" and sel() == "链接文字", repr(val()))
        put("", 0, 0); tool("link")
        check("无选中时插入链接模板", val() == "[链接文字](https://)", repr(val()))

        # ---------------- 行首格式 ----------------
        put("标题"); tool("heading"); a = val()
        tool("heading"); b = val(); tool("heading"); c = val(); tool("heading"); d = val()
        check("标题按钮循环：## → ### → #### → 取消", [a, b, c, d] == ["## 标题", "### 标题", "#### 标题", "标题"], str([a, b, c, d]))
        put("一\n二\n三", 0, 5); tool("ul")
        check("无序列表：多行一起加 - ", val() == "- 一\n- 二\n- 三", repr(val()))
        tool("ul")
        check("再点一次：取消列表", val() == "一\n二\n三", repr(val()))
        put("一\n二\n三", 0, 5); tool("ol")
        check("有序列表：自动编号 1. 2. 3.", val() == "1. 一\n2. 二\n3. 三", repr(val()))
        tool("task")
        check("有序列表上点任务：转换为任务列表而不是叠加", val() == "- [ ] 一\n- [ ] 二\n- [ ] 三", repr(val()))
        put("引", 0, 1); tool("quote")
        check("引用", val() == "> 引", repr(val()))
        put("a\nb", 0, 3); tool("quote"); tool("quote")
        check("引用可以取消", val() == "a\nb", repr(val()))

        # ---------------- 代码块、表格、分隔线 ----------------
        put("前文\n\nprint(1)\nprint(2)\n\n后文", 4, 21); tool("codeblock")
        check("代码块：选中的多行被围栏包住，前后空行保持", val() == "前文\n\n```\nprint(1)\nprint(2)\n```\n\n后文", repr(val()))
        put("前文"); tool("codeblock")
        check("代码块：无选中时插入模板并选中“代码”", val() == "前文\n\n```\n代码\n```\n\n" and sel() == "代码", repr(val()))
        put("前文"); tool("table")
        check("表格：插入 3 列模板，与前文之间空一行", val().startswith("前文\n\n| 列1 | 列2 | 列3 |\n| --- | --- | --- |\n| 内容 | 内容 | 内容 |"), repr(val()[:70]))
        put("上\n\n下", 1, 1); tool("hr")
        check("分隔线：独占一段", "\n\n---\n\n" in val() and val().startswith("上"), repr(val()))

        # ---------------- 快捷键与撤销 ----------------
        put("快捷", 0, 2); page.keyboard.press("Control+B")
        check("Ctrl+B 加粗", val() == "**快捷**", repr(val()))
        page.keyboard.press("Control+Z")
        check("Ctrl+Z 可以撤销工具栏的操作", val() == "快捷", repr(val()))
        put("文字", 0, 2); page.keyboard.press("Control+I")
        check("Ctrl+I 斜体", val() == "*文字*", repr(val()))
        put("文字", 0, 2); page.keyboard.press("Control+K")
        check("Ctrl+K 链接", val() == "[文字](https://)", repr(val()))

        # ---------------- 列表回车续写 ----------------
        put("- 项目一"); page.keyboard.press("Enter")
        check("无序列表回车：自动续写“- ”", val() == "- 项目一\n- ", repr(val()))
        page.keyboard.type("项目二"); page.keyboard.press("Enter"); page.keyboard.press("Enter")
        check("空项再按回车：去掉标记、结束列表", val() == "- 项目一\n- 项目二\n", repr(val()))
        put("1. 甲"); page.keyboard.press("Enter")
        check("有序列表回车：编号递增", val() == "1. 甲\n2. ", repr(val()))
        put("- [x] 已完成"); page.keyboard.press("Enter")
        check("任务列表回车：续写未勾选的任务项", val() == "- [x] 已完成\n- [ ] ", repr(val()))
        put("  - 缩进项"); page.keyboard.press("Enter")
        check("缩进的列表项回车：保持缩进", val() == "  - 缩进项\n  - ", repr(val()))
        put("普通一行"); page.keyboard.press("Enter")
        check("非列表行回车：保持浏览器默认换行", val() == "普通一行\n", repr(val()))
        put("- 中间断开", 4, 4); page.keyboard.press("Enter")
        check("光标不在行尾时回车：只是普通换行，不续写标记", val() == "- 中间\n断开", repr(val()))
        put("- 输入法"); composing = ta.evaluate("""el => { el.focus(); el.setSelectionRange(el.value.length, el.value.length);
            const ev = new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true, cancelable: true});
            const notPrevented = el.dispatchEvent(ev); return [notPrevented, el.value]; }""")
        check("中文输入法选词时的回车不会被当成列表续写（事件未被拦截，正文不变）", composing[0] is True and composing[1] == "- 输入法", str(composing))
        ime229 = ta.evaluate("""el => { const ev = new KeyboardEvent('keydown', {key: 'Enter', keyCode: 229, bubbles: true, cancelable: true});
            return [el.dispatchEvent(ev), el.value]; }""")
        check("keyCode 229（部分浏览器的输入法回车）同样不拦截", ime229[0] is True and ime229[1] == "- 输入法", str(ime229))

        # ---------------- 工具栏动作会触发预览与未保存提示 ----------------
        put("预览", 0, 2); tool("bold")
        page.wait_for_function("() => document.querySelector('#preview-surface strong') !== null", timeout=8000)
        check("工具栏操作后右侧实时预览同步更新", "预览" in page.inner_text("#preview-surface strong"))
        check("工具栏操作会标记“有未保存的修改”", page.is_visible("#dirty-note"))

        # ---------------- 完整文档：保存、发布、读者页面实际效果 ----------------
        put(FULL_DOC, 0, 0)
        ta.evaluate("el => el.dispatchEvent(new Event('input', {bubbles: true}))")
        page.wait_for_function("() => document.querySelector('#preview-surface table') !== null", timeout=8000)
        page.screenshot(path=str(OUT / "md-editor.png"))
        page.click("button.primary:has-text('保存')"); page.wait_for_load_state("networkidle")
        check("保存含各种语法的完整文档", "已保存" in page.content())
        tok = page.evaluate("document.querySelector('input[name=csrf_token]').value")
        aid = re.search(r"/articles/(\d+)/edit", article_url).group(1)
        ctx.request.post(f"{base}/admin/articles/{aid}/publish", form={"csrf_token": tok}, max_redirects=0)
        with app.app_context():
            slug = db.session.execute(text("SELECT slug FROM articles")).scalar()

        for label, vp, mobile in (("desktop", {"width": 1280, "height": 900}, False), ("mobile", {"width": 390, "height": 844}, True)):
            anon = browser.new_context(viewport=vp, is_mobile=mobile).new_page()
            anon.on("pageerror", lambda e: errors.append(str(e)))
            anon.goto(f"{base}/articles/{slug}", wait_until="networkidle")
            info = anon.evaluate("""() => {
                const cs = (el, p) => getComputedStyle(el)[p];
                const ths = [...document.querySelectorAll('.prose th')].map(e => cs(e, 'textAlign'));
                const tds = [...document.querySelectorAll('.prose tbody tr:first-child td')].map(e => cs(e, 'textAlign'));
                const s = document.querySelector('.prose s');
                const task = document.querySelector('.prose li.task-item');
                const a = document.querySelector('.prose p a');
                const fn = document.querySelector('.prose sup.footnote-ref a');
                const target = fn ? document.querySelector(fn.getAttribute('href')) : null;
                const wrap = document.querySelector('.table-wrap');
                return {ths, tds,
                    strike: s ? cs(s, 'textDecorationLine') : null,
                    taskBullet: task ? cs(task, 'listStyleType') : null,
                    taskCount: document.querySelectorAll('.prose li.task-item').length,
                    taskDone: document.querySelectorAll('.prose .tk-done').length,
                    link: a ? a.getAttribute('href') : null,
                    footnoteTarget: !!target,
                    inlineCode: document.querySelector('.prose p code') ? document.querySelector('.prose p code').textContent : null,
                    highlighted: !!document.querySelector('.prose pre.highlight code.language-sql'),
                    tableScrolls: wrap ? cs(wrap, 'overflowX') : null,
                    callouts: [...document.querySelectorAll('.prose .callout')].map(e => [e.className, cs(e, 'borderLeftColor'), e.querySelector('.callout-title').textContent]),
                    calloutList: !!document.querySelector('.prose .callout-warning li') && !!document.querySelector('.prose .callout-warning code') && !!document.querySelector('.prose .callout-warning mark'),
                    marks: [...document.querySelectorAll('.prose > p > mark')].map(e => cs(e, 'backgroundColor')),
                    colors: [...document.querySelectorAll('.prose span[class^=c-]')].map(e => cs(e, 'color')),
                    paraBreak: (() => { const h = [...document.querySelectorAll('.prose h2')].find(e => e.textContent === '换行'); const p = h && h.nextElementSibling;
                        return p ? [p.querySelectorAll('br').length, p.textContent.trim(), p.getBoundingClientRect().height] : null; })(),
                    cellBreak: document.querySelectorAll('.prose td br').length,
                    pageOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
                    inlineStyles: document.querySelectorAll('.prose [style]').length};
            }""")
            check(f"[{label}] 表格对齐生效：表头 左/中/右", info["ths"] == ["left", "center", "right"], str(info["ths"]))
            check(f"[{label}] 表格对齐生效：单元格 左/中/右", info["tds"] == ["left", "center", "right"], str(info["tds"]))
            check(f"[{label}] 删除线真的画出来了", info["strike"] == "line-through", str(info["strike"]))
            check(f"[{label}] 任务列表：3 项、1 项已勾选、没有圆点", info["taskCount"] == 3 and info["taskDone"] == 1 and info["taskBullet"] == "none", str(info))
            check(f"[{label}] 直接贴的网址变成了可点击链接", info["link"] == "https://example.com/a?b=1", str(info["link"]))
            check(f"[{label}] 行内代码与代码块高亮", info["inlineCode"] == "SELECT * FROM t" and info["highlighted"])
            check(f"[{label}] 脚注链接能跳到脚注", info["footnoteTarget"])
            check(f"[{label}] 回车换行：同一段里显示为两行；表格单元格里的 <br> 也生效",
                  info["paraBreak"] and info["paraBreak"][0] == 1 and info["paraBreak"][2] > 40 and info["cellBreak"] == 1, str(info["paraBreak"]) + str(info["cellBreak"]))
            check(f"[{label}] 5 种提示框：标题与边框颜色（警告橙/提示蓝/危险红/成功绿/注意黄褐）",
                  [(c[0], c[1], c[2]) for c in info["callouts"]] == [
                      ("callout callout-warning", "rgb(181, 71, 8)", "先备份再操作"), ("callout callout-info", "rgb(31, 79, 214)", "提示"),
                      ("callout callout-danger", "rgb(180, 35, 24)", "危险"), ("callout callout-success", "rgb(5, 96, 58)", "成功"),
                      ("callout callout-caution", "rgb(138, 90, 0)", "注意")], str(info["callouts"]))
            check(f"[{label}] 提示框里的列表、行内代码、荧光笔照常显示", info["calloutList"])
            check(f"[{label}] 荧光笔底色：黄/红/绿", info["marks"] == ["rgb(255, 240, 163)", "rgb(255, 213, 208)", "rgb(201, 240, 212)"], str(info["marks"]))
            check(f"[{label}] 彩色文字：红/蓝/橙", info["colors"] == ["rgb(180, 35, 24)", "rgb(29, 78, 216)", "rgb(181, 71, 8)"], str(info["colors"]))
            check(f"[{label}] 表格在自己的容器里横向滚动", info["tableScrolls"] in ("auto", "scroll"), str(info["tableScrolls"]))
            check(f"[{label}] 页面没有整页横向溢出，也没有内联样式", not info["pageOverflow"] and info["inlineStyles"] == 0, str(info["pageOverflow"]))
            anon.screenshot(path=str(OUT / f"md-public-{label}.png"), full_page=True)

        # ---------------- 速查面板（手机宽度） ----------------
        mp = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True).new_page()
        mp.goto(base + "/admin/login"); mp.fill("#username", "admin"); mp.fill("#password", PW)
        mp.click("button[type=submit]"); mp.wait_for_load_state("networkidle")
        mp.goto(article_url, wait_until="networkidle")
        mp.click(".md-help summary")
        check("手机端：写法速查可展开，页面不横向溢出", mp.evaluate("document.documentElement.scrollWidth") <= 391 and mp.is_visible(".md-help table"))
        check("手机端：工具栏按钮与下拉全部可见（自动换行）", mp.locator("#md-toolbar button:visible").count() == 18 and mp.locator("#md-toolbar select:visible").count() == 3)
        mp.screenshot(path=str(OUT / "md-help-mobile.png"), full_page=False)
        check("浏览器控制台无脚本错误", not errors, str(errors[:2]))
        browser.close()
    server.shutdown()
    print(f"\n合计 {len(results)} 项，通过 {sum(results)}，失败 {len(results) - sum(results)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
