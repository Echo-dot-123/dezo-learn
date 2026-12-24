"""对线上站点的端到端冒烟：多级分类 + 粘贴图片。只创建带随机后缀的测试数据，文章只建草稿（读者不可见），结束时全部删除。

用法：BASE_URL=https://站点 ADMIN_USER=临时账号 ADMIN_PW=密码 python scripts/live_smoke.py [截图目录]
不会读取、修改或删除任何其他已有数据。找不到自己创建的数据时中止，不会"凑合"操作别的记录。
"""
import base64
import io
import os
import re
import sys
import uuid
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

BASE = os.environ["BASE_URL"].rstrip("/")
USER, PW = os.environ["ADMIN_USER"], os.environ["ADMIN_PW"]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else None
TAG = uuid.uuid4().hex[:5]
results = []


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name} {detail}", flush=True)


def png_b64(color):
    buf = io.BytesIO()
    Image.new("RGB", (140, 90), color).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def main():
    names = [f"测试大类{TAG}", f"测试小类{TAG}", f"测试细类{TAG}"]
    title = f"测试文章{TAG}"
    created = {"article": None}
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1280, "height": 900})
        try:
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
        except Exception:
            pass
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.goto(BASE + "/admin/login")
            page.fill("#username", USER); page.fill("#password", PW)
            page.click("button[type=submit]"); page.wait_for_load_state("networkidle")
            check("临时管理员登录（HTTPS）", "/admin/" in page.url, page.url)

            # ---- 多级分类：大类 → 小类 → 细类 ----
            for i, name in enumerate(names):
                page.goto(BASE + "/admin/categories", wait_until="networkidle")
                page.fill("#cat-name", name)
                if i:
                    page.select_option("#cat-parent", label=" / ".join(names[:i]))
                page.click("form.inline-add button.primary"); page.wait_for_load_state("networkidle")
                check(f"添加{['大类', '小类', '细类'][i]}「{name}」", "分类已添加" in page.content(), "" if "分类已添加" in page.content() else page.inner_text(".flashes")[:80])
            page.goto(BASE + "/admin/categories", wait_until="networkidle")
            depths = page.evaluate("""(tag) => [...document.querySelectorAll('tbody tr')].filter(r => r.querySelector('input[name=name]').value.endsWith(tag))
                .map(r => r.querySelector('td').className)""", TAG)
            check("后台分类表按层级缩进（depth-0 / 1 / 2）", sorted(depths) == ["depth-0", "depth-1", "depth-2"], str(depths))
            if OUT: page.screenshot(path=str(OUT / "live-categories.png"), full_page=True)

            # ---- 新建文章并归入细类 ----
            page.goto(BASE + "/admin/articles/new", wait_until="networkidle")
            page.fill("#title", title)
            page.select_option("#category_id", label=" / ".join(names))
            page.fill("#body_markdown", "第一段文字\n\n第三段文字")
            page.click("button.primary:has-text('保存')"); page.wait_for_load_state("networkidle")
            m = re.search(r"/admin/articles/(\d+)/edit", page.url)
            created["article"] = m.group(1) if m else None
            check("新建文章（草稿）并归入三级分类", bool(m), page.url)
            if not m:
                raise RuntimeError("没有创建出自己的文章，中止")
            slug = page.input_value("#slug")

            # ---- 真实剪贴板 + Ctrl+V 在正文中间粘贴图片 ----
            ta = page.locator("#body_markdown")
            ta.evaluate("el => { const i = el.value.indexOf('\\n\\n第三段'); el.focus(); el.setSelectionRange(i, i); }")
            page.evaluate("""async (b64) => { const bin = atob(b64); const a = new Uint8Array(bin.length); for (let i=0;i<bin.length;i++) a[i]=bin.charCodeAt(i);
                await navigator.clipboard.write([new ClipboardItem({'image/png': new Blob([a], {type: 'image/png'})})]); }""", png_b64((30, 90, 200)))
            page.keyboard.press("Control+V")
            page.wait_for_function("() => /\\/media\\/[0-9a-f]{32}/.test(document.getElementById('body_markdown').value)", timeout=15000)
            body = ta.input_value()
            check("线上真实 Ctrl+V 粘贴图片：自动上传并插入", True)
            check("图片插在第一段与第三段之间，前后各一个空行", re.fullmatch(r"第一段文字\n\n!\[粘贴图片-\d{8}-\d{6}\]\(/media/[0-9a-f]{32}\)\n\n第三段文字", body) is not None, repr(body[:100]))
            page.wait_for_selector("#preview-surface img", timeout=10000)
            check("实时预览里图片已显示", page.evaluate("() => document.querySelector('#preview-surface img').naturalWidth > 0"))
            page.click("button.primary:has-text('保存')"); page.wait_for_load_state("networkidle")
            check("保存含图片的正文", "已保存" in page.content())
            if OUT: page.screenshot(path=str(OUT / "live-paste.png"))

            # ---- 管理员预览：面包屑是三级分类；匿名看不到草稿与图片 ----
            page.goto(f"{BASE}/admin/articles/{created['article']}/preview", wait_until="networkidle")
            crumbs = page.evaluate("() => [...document.querySelectorAll('.article-category a')].map(a => a.textContent)")
            check("预览页面包屑显示完整三级路径", crumbs == names, str(crumbs))
            check("预览里的图片能显示", page.evaluate("() => { const i = document.querySelector('.prose img'); return !!i && i.complete && i.naturalWidth > 0; }"))
            img_src = page.evaluate("() => document.querySelector('.prose img').getAttribute('src')")
            anon = b.new_context().new_page()
            check("匿名访问草稿文章 → 404", anon.request.get(f"{BASE}/articles/{slug}", max_redirects=0).status == 404)
            check("匿名访问草稿的图片 → 404", anon.request.get(BASE + img_src).status == 404)
        finally:
            # ---- 清理：只删本次创建的 ----
            try:
                if created["article"]:
                    page.goto(f"{BASE}/admin/articles/{created['article']}/delete", wait_until="networkidle")
                    page.check("#confirm_delete"); page.click("button.danger"); page.wait_for_load_state("networkidle")
                for name in reversed(names):
                    page.goto(BASE + "/admin/categories", wait_until="networkidle")
                    row = page.locator("tbody tr", has=page.locator(f"input[name=name][value='{name}']"))
                    if row.count() == 1:
                        page.once("dialog", lambda d: d.accept())
                        row.locator("button.danger-link").click(); page.wait_for_load_state("networkidle")
                page.goto(BASE + "/admin/categories", wait_until="networkidle")
                check("测试分类与文章已清理", TAG not in page.content())
            except Exception as exc:
                check("清理", False, repr(exc)[:150])
            b.close()
    check("浏览器控制台无脚本错误", not errors, str(errors[:2]))
    print(f"\n合计 {len(results)} 项，通过 {sum(results)}，失败 {len(results) - sum(results)}  标签={TAG}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
