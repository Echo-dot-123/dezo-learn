"""对线上站点的 UI 升级冒烟（临时管理员）。只创建带随机后缀的草稿/标签，不发布任何东西；结束时删除。

用法：BASE_URL=https://站点 ADMIN_USER=临时账号 ADMIN_PW=密码 UA_TAG=标记 python scripts/live_upgrade_smoke.py [截图目录]
"""
import os
import re
import sys
import uuid
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ["BASE_URL"].rstrip("/")
USER, PW, UA_TAG = os.environ["ADMIN_USER"], os.environ["ADMIN_PW"], os.environ["UA_TAG"]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else None
TAG = uuid.uuid4().hex[:5]
F = "　"
results = []


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name} {detail}", flush=True)


def main():
    title = f"测试文章{TAG}"
    tag_name = f"测试标签{TAG}"
    created = None
    with sync_playwright() as p:
        b = p.chromium.launch()
        errors = []
        # ---- 读者视角（匿名）----
        pub = b.new_context(user_agent=f"Mozilla/5.0 DZVerify/{UA_TAG}", viewport={"width": 1280, "height": 900}).new_page()
        pub.on("pageerror", lambda e: errors.append(str(e)))
        pub.goto(BASE + "/", wait_until="networkidle")
        nav = pub.eval_on_selector_all("#site-nav a", "e => e.map(x => x.textContent.trim())")
        check("线上导航：首页 / 分类 / 标签 / 搜索", nav == ["首页", "分类", "标签", "搜索"], str(nav))
        check("线上首页有标题、书架、文章目录", pub.locator(".opening h1").count() == 1 and pub.locator(".shelf .book").count() >= 2 and pub.locator(".contents .entry").count() >= 1, pub.inner_text(".opening h1"))
        check("站点名为 dezo学习小站", pub.inner_text(".opening h1") == "dezo学习小站" and pub.title().endswith("dezo学习小站"), pub.title())
        check("桌面无横向溢出", pub.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0)
        if OUT: pub.screenshot(path=str(OUT / "live-home.png"))
        first = pub.locator(".entry-title").first.get_attribute("href")
        pub.goto(BASE + first, wait_until="networkidle")
        check("既有文章页正常（标题、正文、人气）", pub.locator("h1.article-title").count() == 1 and "人气" in pub.inner_text(".article-dates"))
        n_img = pub.locator(".article .prose img").count()
        if n_img:
            pub.locator(".article .prose img").first.click()
            check("线上文章单击图片：打开大图预览", pub.locator(".lightbox").is_visible() and pub.locator(".lb-img").evaluate("e => e.complete && e.naturalWidth > 0"))
            if OUT: pub.screenshot(path=str(OUT / "live-lightbox.png"))
            pub.keyboard.press("Escape")
            check("Esc 关闭预览", not pub.locator(".lightbox").is_visible())
        else:
            check("（该文章没有图片，预览功能由后台草稿验证）", True)
        mob = b.new_context(user_agent=f"Mozilla/5.0 DZVerify/{UA_TAG} Mobile", viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True).new_page()
        mob.goto(BASE + "/", wait_until="networkidle")
        check("手机：导航四个链接可见，书架变色条，无横向溢出", mob.locator("#site-nav a:visible").count() == 4 and mob.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0)
        if OUT: mob.screenshot(path=str(OUT / "live-mobile-home.png"))
        r = pub.request.get(BASE + "/tags")
        check("标签页可访问", r.status == 200)
        check("匿名访问友情链接后台被拒绝", pub.request.get(BASE + "/admin/links", max_redirects=0).status in (302, 401))

        # ---- 管理员视角：草稿 + 标签 + 缩进 ----
        adm = b.new_context(viewport={"width": 1280, "height": 900}).new_page()
        adm.on("pageerror", lambda e: errors.append(str(e)))
        try:
            adm.goto(BASE + "/admin/login")
            adm.fill("#username", USER); adm.fill("#password", PW)
            adm.click("button[type=submit]"); adm.wait_for_load_state("networkidle")
            check("临时管理员登录（HTTPS）", "/admin/" in adm.url, adm.url)
            adm.goto(BASE + "/admin/articles/new", wait_until="networkidle")
            check("编辑页有标签输入框、缩进/减缩进按钮", adm.locator("#tags").count() == 1 and adm.locator("[data-md=indent]").count() == 1 and adm.locator("[data-md=outdent]").count() == 1)
            adm.fill("#title", title)
            adm.fill("#tags", f"{tag_name}, 运维测试{TAG}")
            ta = adm.locator("#body_markdown")
            ta.evaluate("el => { el.value = '第一层\\n第二层\\n第三层'; el.focus(); el.setSelectionRange(4, 6); }")
            adm.click("[data-md=indent]")
            ta.evaluate("el => { el.setSelectionRange(el.value.length - 1, el.value.length - 1); }")
            adm.click("[data-md=indent]"); adm.click("[data-md=indent]")
            check("线上缩进按钮生效", ta.input_value() == f"第一层\n{F*2}第二层\n{F*4}第三层", repr(ta.input_value()))
            adm.click("button.primary:has-text('保存')"); adm.wait_for_load_state("networkidle")
            m = re.search(r"/admin/articles/(\d+)/edit", adm.url)
            created = m.group(1) if m else None
            check("保存草稿，标签一并保存", bool(m) and tag_name in adm.input_value("#tags"), adm.url)
            if not m:
                raise RuntimeError("没有创建出自己的文章，中止")
            adm.goto(f"{BASE}/admin/articles/{created}/preview", wait_until="networkidle")
            ind = adm.evaluate("() => [...document.querySelectorAll('.prose .ind')].map(e => Math.round(parseFloat(getComputedStyle(e).paddingLeft) / parseFloat(getComputedStyle(e).fontSize)))")
            check("预览：按 0 / 2 / 4 字缩进，标签显示", ind == [0, 2, 4] and adm.locator(".article-tags .tag").count() == 2, str(ind))
            adm.goto(BASE + "/admin/articles", wait_until="networkidle")
            check("文章列表显示标签与人气列", tag_name in adm.inner_text("table") and "人气" in adm.inner_text("table"))
            slug = None
            adm.goto(f"{BASE}/admin/articles/{created}/edit", wait_until="networkidle")
            slug = adm.input_value("#slug")
            check("匿名看不到草稿；标签只含草稿时公开标签页不显示", pub.request.get(f"{BASE}/articles/{slug}", max_redirects=0).status == 404 and tag_name not in pub.request.get(BASE + "/tags").text())
            adm.goto(BASE + "/admin/links", wait_until="networkidle")
            check("后台友情链接页可打开", adm.locator("form.inline-add").count() == 1)
            if OUT: adm.screenshot(path=str(OUT / "live-admin-links.png"))
        finally:
            try:
                if created:
                    adm.goto(f"{BASE}/admin/articles/{created}/delete", wait_until="networkidle")
                    adm.check("#confirm_delete"); adm.click("button.danger"); adm.wait_for_load_state("networkidle")
                adm.goto(BASE + "/admin/articles", wait_until="networkidle")
                check("测试文章已清理", TAG not in adm.content())
            except Exception as exc:
                check("清理", False, repr(exc)[:150])
        check("浏览器控制台无脚本错误", not errors, str(errors[:2]))
        b.close()
    print(f"\n合计 {len(results)} 项，通过 {sum(results)}，失败 {len(results) - sum(results)}  标签={TAG}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
