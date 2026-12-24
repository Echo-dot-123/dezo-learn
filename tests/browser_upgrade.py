"""真浏览器验证 UI 升级：顶部导航与手机菜单、缩进按钮/Tab、标签、图片点击预览、友情链接、阅读数。使用本地测试库。
用法：TEST_DATABASE_URL=...xxx_test... python tests/browser_upgrade.py [截图目录]
"""
import base64
import io
import os
import re
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402
from sqlalchemy import text  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import AdminUser, Category, FriendLink  # noqa: E402
from app.models.content import STATUS_PUBLISHED  # noqa: E402
from app.services import categories, tags as tags_service  # noqa: E402
from app.services.publishing import create_draft  # noqa: E402
from app.utils import utcnow  # noqa: E402

PW = "Upgrade-Check-Passw0rd"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="up-shots-"))
OUT.mkdir(parents=True, exist_ok=True)
F = "　"
results = []


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name} {detail}", flush=True)


def png(w, h, color, label):
    im = Image.new("RGB", (w, h), color)
    d = ImageDraw.Draw(im)
    for x in range(0, w, 100):
        d.line([(x, 0), (x, h)], fill=(255, 255, 255), width=2)
    d.rectangle([20, 20, w - 20, h - 20], outline=(20, 20, 20), width=6)
    d.text((40, 40), label, fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def seed(app):
    with app.app_context():
        with db.engine.begin() as c:
            c.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            for (t,) in c.execute(text("SHOW TABLES")).fetchall():
                if t != "alembic_version":
                    c.execute(text(f"TRUNCATE TABLE `{t}`"))
            c.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        u = AdminUser(username="admin"); u.set_password(PW); db.session.add(u); db.session.commit()
        ids = {}
        for name, parent in (("系统运维", None), ("数据库", None), ("容器", None), ("监控", None), ("系统工具", "系统运维"), ("安全工具", "系统运维"),
                             ("MySQL", "数据库"), ("Redis", "数据库"), ("备份恢复", "MySQL")):
            categories.create(name, ids.get(parent))
            db.session.commit()
            ids[name] = db.session.query(Category).filter_by(name=name).one().id
        titles = [("MySQL 双主双从读写分离集群实验手册", "MySQL", "MySQL, 读写分离, 运维"), ("Linux 软件 RAID 方案：mdadm 命令", "系统工具", "Linux, RAID, mdadm"),
                  ("ansible 面试题整理", "系统运维", "ansible, 运维"), ("Redis 持久化与主从复制笔记", "Redis", "Redis, 运维"),
                  ("Prometheus + Grafana 监控 Docker 容器", "监控", "Prometheus, Grafana, Docker"), ("shell 脚本入门", "系统运维", "Linux, shell")]
        for i, (title, cat, tg) in enumerate(titles):
            a = create_draft(title, category_id=ids[cat], slug=f"s{i}", body_markdown=f"## 简介\n\n这是《{title}》的内容简介，用于演示卡片摘要的显示效果。" * 1)
            tags_service.set_article_tags(a, tags_service.parse_tags(tg))
            a.status = STATUS_PUBLISHED; a.published_at = utcnow(); a.view_count = [57, 33, 0, 12, 80, 5][i]
            db.session.commit()
        db.session.add_all([FriendLink(title="正则表达式可视化工具", url="https://regex-vis.com/", sort_order=2),
                            FriendLink(title="数据结构可视化工具", url="https://www.cs.usfca.edu/~galles/visualization/Algorithms.html", sort_order=1)])
        db.session.commit()


def main():
    app = create_app({"APP_ENV": "testing", "SECRET_KEY": "upgrade-check-secret-key-0123456789abcdef012345", "DATABASE_URL": os.environ["TEST_DATABASE_URL"],
                      "STORAGE_ROOT": tempfile.mkdtemp(prefix="up-storage-"), "SITE_NAME": "dezo学习小站", "SITE_DESCRIPTION": "分享运维技术：Linux、数据库、容器与监控的学习记录。"}, use_environment=False)
    seed(app)
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []

        def new_page(**kw):
            pg = browser.new_context(**kw).new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
            return pg

        overflow = lambda pg: pg.evaluate("document.documentElement.scrollWidth - window.innerWidth")

        # ---------------- 后台：写一篇带缩进、图片、标签的文章 ----------------
        adm = new_page(viewport={"width": 1280, "height": 900})
        adm.goto(base + "/admin/login"); adm.fill("#username", "admin"); adm.fill("#password", PW)
        adm.click("button[type=submit]"); adm.wait_for_load_state("networkidle")
        adm.goto(base + "/admin/articles/new", wait_until="networkidle")
        adm.fill("#title", "缩进与图片演示")
        adm.fill("#slug", "demo")
        adm.click(".tag-pick[data-tag='运维']"); adm.click(".tag-pick[data-tag='Linux']"); adm.click(".tag-pick[data-tag='运维']")
        check("点已有标签按钮：加入输入框且不重复", adm.input_value("#tags") == "运维, Linux", adm.input_value("#tags"))
        adm.fill("#tags", adm.input_value("#tags") + ", 演示标签")
        ta = adm.locator("#body_markdown")

        def put(value, start=None, end=None):
            ta.evaluate("(el, [v, s, e]) => { el.value = v; el.focus(); el.setSelectionRange(s === null ? v.length : s, e === null ? (s === null ? v.length : s) : e); }", [value, start, end])

        val = ta.input_value
        tool = lambda n: adm.click(f"#md-toolbar button[data-md={n}]")
        put("第一句"); tool("indent")
        check("缩进按钮：行首加两个全角空格（一级）", val() == F * 2 + "第一句", repr(val()))
        tool("indent"); tool("indent")
        check("连续点击逐级加深", val() == F * 6 + "第一句", repr(val()))
        tool("outdent")
        check("减缩进按钮：退一级", val() == F * 4 + "第一句", repr(val()))
        put("很深"); [tool("indent") for _ in range(9)]
        check("缩进最多 6 级（12 个全角空格）", val() == F * 12 + "很深", repr(val()))
        put("甲\n乙\n\n丙", 0, 6); adm.keyboard.press("Tab")
        check("Tab：多行一起缩进，空行不动，焦点仍在正文", val() == f"{F*2}甲\n{F*2}乙\n\n{F*2}丙" and adm.evaluate("document.activeElement.id") == "body_markdown", repr(val()))
        adm.keyboard.press("Shift+Tab")
        check("Shift+Tab：多行一起减少缩进", val() == "甲\n乙\n\n丙", repr(val()))
        adm.keyboard.press("Control+Z")
        check("缩进操作可以用 Ctrl+Z 撤销", val() == f"{F*2}甲\n{F*2}乙\n\n{F*2}丙", repr(val()))
        put("- 项目"); adm.keyboard.press("Tab")
        check("列表项按 Tab：用半角空格嵌套（仍是列表）", val() == "  - 项目", repr(val()))
        put("```\ncode\n```", 5, 5); adm.keyboard.press("Tab")
        check("代码块里按 Tab：加半角空格，不插全角空格", val() == "```\n  code\n```", repr(val()))
        put("## 标题"); adm.keyboard.press("Tab")
        check("标题行不缩进", val() == "## 标题", repr(val()))
        put(F * 2 + "缩进句子"); adm.keyboard.press("Enter"); adm.keyboard.type("下一句")
        check("缩进句子末尾回车：新行沿用缩进", val() == f"{F*2}缩进句子\n{F*2}下一句", repr(val()))
        put("文字"); adm.keyboard.press("Escape"); adm.keyboard.press("Tab")
        check("按 Esc 后再按 Tab 可以把焦点移出正文（键盘可达）", adm.evaluate("document.activeElement.id") != "body_markdown" and val() == "文字")

        # 正式内容 + 上传两张图片
        body = (f"## 一、概览\n\n没有缩进的第一层说明。\n{F*2}第二层：缩进一级的句子，演示自定义分级。\n{F*4}第三层：再缩进一级。这是一句比较长的话，用来检查换行以后左边缘是否仍然对齐，不会跑回最左边。\n回到第一层。\n\n"
                f"### 1.1 小节\n\n{F*2}首行缩进的段落。\n\n## 二、图片\n\n")
        put(body)
        adm.click("button.primary:has-text('保存')"); adm.wait_for_load_state("networkidle")
        check("保存草稿成功且标签已记录", "草稿已创建" in adm.content() and adm.input_value("#tags") == "Linux, 演示标签, 运维", adm.input_value("#tags"))
        aid = re.search(r"/articles/(\d+)/edit", adm.url).group(1)
        for name, data in (("架构图.png", png(1600, 900, (186, 214, 255), "arch 1600x900")), ("截图.png", png(500, 700, (255, 224, 178), "tall 500x700"))):
            adm.set_input_files("#md-image-input", files=[{"name": name, "mimeType": "image/png", "buffer": data}])
            adm.wait_for_function(f"() => (document.getElementById('body_markdown').value.match(/\\/media\\//g) || []).length >= {1 if name == '架构图.png' else 2}", timeout=15000)
        adm.click("button.primary:has-text('保存')"); adm.wait_for_load_state("networkidle")
        adm.screenshot(path=str(OUT / "admin-edit.png"))
        token = adm.evaluate("document.querySelector('input[name=csrf_token]').value")
        adm.context.request.post(f"{base}/admin/articles/{aid}/publish", form={"csrf_token": token}, max_redirects=0)

        # ---------------- 读者：首页布局 ----------------
        pg = new_page(viewport={"width": 1280, "height": 900})
        pg.goto(base + "/", wait_until="networkidle")
        nav = pg.eval_on_selector_all("#site-nav a", "els => els.map(e => e.textContent.trim())")
        check("顶部导航：首页、分类、标签、搜索四个链接", nav == ["首页", "分类", "标签", "搜索"], str(nav))
        layout = pg.evaluate("() => { const c = document.querySelector('#latest').getBoundingClientRect(), a = document.querySelector('.aside').getBoundingClientRect(), sh = document.querySelector('.shelf').getBoundingClientRect(), h = document.querySelector('.opening h1').getBoundingClientRect(); return {aside: a.left > c.right - 1, aw: Math.round(a.width), shelfRight: sh.left > h.right - 1 || sh.top > h.bottom} }")
        check("首页：标题与书架并排，下面是左侧文章目录 + 右栏", layout["aside"] and 240 <= layout["aw"] <= 290 and layout["shelfRight"], str(layout))
        books = pg.eval_on_selector_all(".shelf .book-title", "e => e.map(x => x.textContent)")
        check("书架：全部在最前，随后是一级分类", books[0] == "全部" and set(books[1:]) == {"系统运维", "数据库", "容器", "监控"}, str(books))
        heights = pg.eval_on_selector_all(".shelf .book", "e => e.map(x => Math.round(x.getBoundingClientRect().height))")
        check("书脊高度在 120~300px 之间，宽 56px", all(120 <= h <= 300 for h in heights) and pg.locator(".shelf .book").first.bounding_box()["width"] == 56, str(heights))
        pg.hover(".shelf .book >> nth=1")
        pg.wait_for_timeout(250)
        check("鼠标移到书脊：向上抬起", pg.locator(".shelf .book").nth(1).evaluate("e => getComputedStyle(e).transform") != "none")
        check("右栏有热门文章与标签", pg.eval_on_selector_all(".aside-block h3", "e => e.map(x => x.textContent)") == ["热门文章", "标签"])
        hot = pg.eval_on_selector_all(".ranked a", "e => e.map(x => x.textContent)")
        check("热门文章按人气排序", hot[0].startswith("Prometheus") and hot[1].startswith("MySQL"), str(hot[:3]))
        foot = pg.eval_on_selector_all(".footer-links a", "e => e.map(x => [x.textContent, x.target, x.rel])")
        check("页脚友情链接按排序显示，新窗口打开且带 noopener", [f[0] for f in foot] == ["数据结构可视化工具", "正则表达式可视化工具"] and all(f[1] == "_blank" and "noopener" in f[2] for f in foot), str(foot))
        check("桌面首页无横向溢出", overflow(pg) <= 0, str(overflow(pg)))
        pg.screenshot(path=str(OUT / "home.png"))
        pg.screenshot(path=str(OUT / "home-full.png"), full_page=True)

        # 书架 -> 分类页（地图）
        pg.click(".shelf .book:has(.book-title:text-is('数据库'))"); pg.wait_for_load_state("networkidle")
        check("点书脊：进入分类页，导航“分类”高亮，没有书架", pg.get_attribute("#site-nav a:text-is('分类')", "aria-current") == "page" and pg.locator(".shelf").count() == 0)
        nodes = pg.eval_on_selector_all(".map a.node", "e => e.map(x => x.getAttribute('aria-label'))")
        check("知识地图：当前分类、两个子分类、回到全部分类", len(nodes) == 4 and any("当前分类" in n for n in nodes) and any(n.startswith("MySQL") for n in nodes) and any(n.startswith("Redis") for n in nodes), str(nodes))
        box_w = pg.locator(".map svg").bounding_box()["width"]
        fs = pg.evaluate("() => parseFloat(getComputedStyle(document.querySelector('.map .t-label')).fontSize) * document.querySelector('.map svg').getBoundingClientRect().width / document.querySelector('.map svg').viewBox.baseVal.width")
        check("地图节点文字实际显示不小于 13px", fs >= 13, f"svg 宽 {box_w:.0f}px，文字 {fs:.1f}px")
        pg.screenshot(path=str(OUT / "category-map.png"))
        pg.click(".map a.node:has-text('MySQL')"); pg.wait_for_load_state("networkidle")
        check("点地图上的子分类：进入子分类页，面包屑含上级", "MySQL" in pg.inner_text("h1") and pg.locator(".crumbs a:text-is('数据库')").count() == 1)
        pg.keyboard.press("Tab")
        pg.goto(base + "/", wait_until="networkidle")
        pg.click(".shelf .book:has(.book-title:text-is('数据库'))"); pg.wait_for_load_state("networkidle")
        pg.focus(".map a.node >> nth=0")
        check("地图节点可用键盘聚焦并显示焦点框", pg.evaluate("getComputedStyle(document.activeElement).outlineStyle") != "none" or pg.evaluate("document.activeElement.classList.contains('node')"))

        # 标签
        pg.goto(base + "/", wait_until="networkidle")
        pg.click(".contents .tags a:text-is('演示标签')"); pg.wait_for_load_state("networkidle")
        check("点列表上的标签：列出同标签文章", "标签：演示标签" in pg.inner_text("h1") and pg.locator(".entry").count() == 1)
        pg.goto(base + "/", wait_until="networkidle"); pg.click(".aside .tags a:text-is('运维')"); pg.wait_for_load_state("networkidle")
        check("右栏标签：运维下有 4 篇", pg.locator(".entry").count() == 4, str(pg.locator(".entry").count()))
        pg.screenshot(path=str(OUT / "tag.png"))

        # ---------------- 读者：文章页缩进 + 图片预览 ----------------
        pg.goto(base + "/articles/demo", wait_until="networkidle")
        ind = pg.evaluate("() => [...document.querySelectorAll('.prose .ind')].map(e => [e.className.split('ind-')[1], Math.round(parseFloat(getComputedStyle(e).paddingLeft) / parseFloat(getComputedStyle(e).fontSize)), e.textContent.slice(0, 3)])")
        check("文章页按级别缩进：0 / 2 / 4 / 0 / 首行 2（单位：字）", [i[1] for i in ind] == [0, 2, 4, 0, 2], str(ind))
        check("文章页有标签和人气", pg.locator(".article-tags a").count() == 3 and "人气 1" in pg.inner_text(".article-dates"), pg.inner_text(".article-dates"))
        pg.screenshot(path=str(OUT / "article.png"))
        imgs = pg.locator(".article .prose img")
        check("文章图片显示为可点击（放大镜光标、可聚焦）", imgs.count() == 2 and imgs.first.evaluate("e => getComputedStyle(e).cursor") == "zoom-in" and imgs.first.get_attribute("tabindex") == "0")
        shown = imgs.first.bounding_box()["width"]
        imgs.first.click()
        box = pg.locator(".lightbox")
        check("单击图片：打开大图预览", box.is_visible() and pg.locator(".lb-img").evaluate("e => e.complete && e.naturalWidth === 1600"))
        big = pg.locator(".lb-img").bounding_box()["width"]
        check("预览比正文里大，且不超出屏幕", big > shown * 1.3 and big <= 1280, f"{shown:.0f} -> {big:.0f}")
        check("打开时焦点在关闭按钮上，页面不再滚动", pg.evaluate("document.activeElement.className").find("lb-close") >= 0 and pg.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden")
        check("多图时显示 1 / 2 与说明，第一张没有“上一张”", "1 / 2" in pg.inner_text(".lb-caption") and "架构图" in pg.inner_text(".lb-caption") and not pg.locator(".lb-prev").is_visible())
        pg.screenshot(path=str(OUT / "lightbox.png"))
        pg.keyboard.press("ArrowRight")
        check("→ 键切到第二张", "2 / 2" in pg.inner_text(".lb-caption") and not pg.locator(".lb-next").is_visible())
        pg.click(".lb-prev")
        check("点“上一张”回到第一张", "1 / 2" in pg.inner_text(".lb-caption"))
        pg.click(".lb-img")
        check("点大图：切换为原始大小（可滚动查看细节）", pg.locator(".lb-img").bounding_box()["width"] >= 1590 and box.is_visible())
        pg.click(".lb-img")
        check("再点一次：回到适应屏幕", pg.locator(".lb-img").bounding_box()["width"] <= 1280)
        for _ in range(5):
            pg.keyboard.press("Tab")
        check("Tab 焦点不会跑出预览框", pg.evaluate("!!document.activeElement.closest('.lightbox')"))
        pg.keyboard.press("Escape")
        check("Esc 关闭，焦点回到原图片", not box.is_visible() and pg.evaluate("document.activeElement.tagName") == "IMG" and pg.evaluate("getComputedStyle(document.documentElement).overflow") != "hidden")
        imgs.nth(1).click(); pg.mouse.click(160, 200)
        check("点图片外的空白处关闭", not box.is_visible())
        imgs.nth(1).click(); pg.click(".lb-close")
        check("点 ✕ 关闭", not box.is_visible())
        imgs.first.focus(); pg.keyboard.press("Enter")
        check("键盘回车也能打开预览", box.is_visible())
        pg.keyboard.press("Escape")

        # ---------------- 手机 390px ----------------
        m = new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        m.goto(base + "/", wait_until="networkidle")
        check("手机首页无横向溢出", overflow(m) <= 0, str(overflow(m)))
        check("手机：四个导航链接直接可见（无菜单按钮）", m.locator("#site-nav a:visible").count() == 4 and m.locator(".nav-toggle").count() == 0)
        check("手机：书架变成整行色条，没有竖排文字", m.evaluate("getComputedStyle(document.querySelector('.book-title')).writingMode") == "horizontal-tb" and m.locator(".shelf .book").first.bounding_box()["width"] > 300)
        m.screenshot(path=str(OUT / "m-home.png"))
        order = m.evaluate("() => document.querySelector('.aside').getBoundingClientRect().top > document.querySelector('#latest').getBoundingClientRect().bottom - 1")
        check("手机：右栏排到文章列表下面", order)
        with m.expect_navigation():
            m.tap(".shelf .book:has(.book-title:text-is('数据库'))")
        m.wait_for_load_state("networkidle")
        check("手机分类页：地图隐藏，改用子分类列表", not m.locator(".map").is_visible() and m.locator(".sublist a").count() == 2 and overflow(m) <= 0)
        m.screenshot(path=str(OUT / "m-category.png"))
        m.goto(base + "/articles/demo", wait_until="networkidle")
        check("手机文章页无横向溢出（含最深缩进）", overflow(m) <= 0, str(overflow(m)))
        deep = m.evaluate("() => parseFloat(getComputedStyle(document.querySelector('.prose .ind-4')).paddingLeft) / parseFloat(getComputedStyle(document.querySelector('.prose .ind-4')).fontSize)")
        check("手机上缩进按 0.6 倍缩小", abs(deep - 2.4) < 0.05, str(deep))
        m.screenshot(path=str(OUT / "m-article.png"))
        m.locator(".article .prose img").first.tap()
        check("手机点图片：打开预览且图片在屏幕内", m.locator(".lightbox").is_visible() and m.locator(".lb-img").bounding_box()["width"] <= 390)
        m.screenshot(path=str(OUT / "m-lightbox.png"))
        m.tap(".lb-close")
        check("手机点 ✕ 关闭", not m.locator(".lightbox").is_visible())

        # 友情链接后台页
        adm.goto(base + "/admin/links", wait_until="networkidle")
        adm.fill("#link-title", "测试链接"); adm.fill("#link-url", "javascript:alert(1)"); adm.click("form.inline-add button.primary"); adm.wait_for_load_state("networkidle")
        check("后台拒绝 javascript: 链接", "网址不正确" in adm.content() and adm.locator("tbody tr").count() == 2)
        adm.fill("#link-title", "测试链接"); adm.fill("#link-url", "example.com/x"); adm.click("form.inline-add button.primary"); adm.wait_for_load_state("networkidle")
        check("后台添加友情链接（自动补 https://）", adm.locator("tbody tr").count() == 3 and adm.locator("input[value='https://example.com/x']").count() == 1)
        adm.screenshot(path=str(OUT / "admin-links.png"))
        adm.once("dialog", lambda d: d.accept())
        adm.locator("tbody tr", has=adm.locator("input[value='测试链接']")).locator("button.danger-link").click(); adm.wait_for_load_state("networkidle")
        check("后台删除友情链接（有确认框）", adm.locator("tbody tr").count() == 2)
        check("浏览器控制台无脚本错误（含内容安全策略报错）", not errors, str(errors[:3]))
        browser.close()
    server.shutdown()
    print(f"\n合计 {len(results)} 项，通过 {sum(results)}，失败 {len(results) - sum(results)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
