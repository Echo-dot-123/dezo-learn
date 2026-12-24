"""真浏览器验证"在正文里直接粘贴 / 拖入图片"（Playwright + Chromium，使用本地测试库，不碰任何线上数据）。

用法：TEST_DATABASE_URL=...xxx_test... python tests/browser_paste.py [截图目录]
优先使用真实的系统剪贴板 + Ctrl+V（授权剪贴板后写入图片再按键粘贴），若环境不支持则退回到
构造 ClipboardEvent，并在结果里注明走的是哪条路径。
"""
import base64
import io
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402
from sqlalchemy import text  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import AdminUser, Category, StoredFile  # noqa: E402

PW = "Paste-Check-Passw0rd"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="paste-shots-"))
OUT.mkdir(parents=True, exist_ok=True)
results = []


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name} {detail}", flush=True)


def png_b64(color, size=(120, 80)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def main():
    url = os.environ["TEST_DATABASE_URL"]
    storage = tempfile.mkdtemp(prefix="paste-storage-")
    app = create_app({"APP_ENV": "testing", "SECRET_KEY": "paste-check-secret-key-0123456789abcdef", "DATABASE_URL": url,
                      "STORAGE_ROOT": storage, "SITE_NAME": "粘贴测试站"}, use_environment=False)
    with app.app_context():
        with db.engine.begin() as c:
            c.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            for (t,) in c.execute(text("SHOW TABLES")).fetchall():
                if t != "alembic_version":
                    c.execute(text(f"TRUNCATE TABLE `{t}`"))
            c.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        u = AdminUser(username="admin")
        u.set_password(PW)
        db.session.add(u)
        db.session.commit()
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        try:
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
        except Exception:
            pass
        page = ctx.new_page()
        console = []
        page.on("pageerror", lambda e: console.append(str(e)))
        page.goto(base + "/admin/login")
        page.fill("#username", "admin")
        page.fill("#password", PW)
        page.click("button[type=submit]")
        page.wait_for_load_state("networkidle")

        # ---- 1. 新文章（还没保存）：给出明确提示，不会丢图 ----
        page.goto(base + "/admin/articles/new")
        page.fill("#title", "粘贴测试")
        page.click("#body_markdown")
        page.evaluate("""(b64) => { const bin = atob(b64); const a = new Uint8Array(bin.length); for (let i=0;i<bin.length;i++) a[i]=bin.charCodeAt(i);
            const dt = new DataTransfer(); dt.items.add(new File([a], 'image.png', {type: 'image/png'}));
            document.getElementById('body_markdown').dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }""", png_b64((9, 9, 9)))
        check("新文章未保存时粘贴图片：提示先保存，正文没有被污染",
              "请先点" in page.inner_text("#paste-status") and page.input_value("#body_markdown") == "")
        page.fill("#body_markdown", "第一段文字")
        page.click("button.primary:has-text('保存')")
        page.wait_for_load_state("networkidle")
        check("保存后进入编辑页", "/edit" in page.url, page.url)
        article_url = page.url
        check("编辑页的编辑器带有图片上传地址", bool(page.get_attribute("#editor", "data-image-url")))

        # ---- 2. 真实剪贴板 + Ctrl+V，粘贴到正文中间 ----
        ta = page.locator("#body_markdown")
        ta.fill("第一段文字\n\n第三段文字")
        ta.evaluate("el => { const i = el.value.indexOf('\\n\\n第三段'); el.focus(); el.setSelectionRange(i, i); }")  # 光标在第一段末尾
        real = True
        try:
            page.evaluate("""async (b64) => { const bin = atob(b64); const a = new Uint8Array(bin.length); for (let i=0;i<bin.length;i++) a[i]=bin.charCodeAt(i);
                await navigator.clipboard.write([new ClipboardItem({'image/png': new Blob([a], {type: 'image/png'})})]); }""", png_b64((200, 30, 30)))
            page.keyboard.press("Control+V")
        except Exception as exc:
            real = False
            print("  真实剪贴板不可用，改用构造事件：", type(exc).__name__)
        if real:
            try:
                page.wait_for_function("() => /\\/media\\/[0-9a-f]{32}/.test(document.getElementById('body_markdown').value)", timeout=5000)
            except Exception:
                real = False
                print("  真实 Ctrl+V 没有触发粘贴，改用构造事件")
        if not real:
            ta.evaluate("el => { const i = el.value.indexOf('\\n\\n第三段'); el.focus(); el.setSelectionRange(i, i); }")
            page.evaluate("""(b64) => { const bin = atob(b64); const a = new Uint8Array(bin.length); for (let i=0;i<bin.length;i++) a[i]=bin.charCodeAt(i);
                const dt = new DataTransfer(); dt.items.add(new File([a], 'image.png', {type: 'image/png'}));
                document.getElementById('body_markdown').dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }""", png_b64((200, 30, 30)))
        page.wait_for_function("() => /\\/media\\/[0-9a-f]{32}/.test(document.getElementById('body_markdown').value)", timeout=10000)
        check(f"粘贴图片（{'真实剪贴板 + Ctrl+V' if real else '构造的粘贴事件'}）自动上传并插入", True)
        body = ta.input_value()
        import re

        m = re.search(r"!\[粘贴图片-\d{8}-\d{6}\]\(/media/([0-9a-f]{32})\)", body)
        check("图片 Markdown 带有时间戳名称与受管地址", bool(m), body[:120].replace("\n", "⏎"))
        order_ok = body.index("第一段文字") < body.index("![") < body.index("第三段文字")
        check("图片插在光标所在位置（第一段与第三段之间）", order_ok)
        check("上传完成后没有残留“上传中”占位符", "上传中" not in body)
        check("图片前后恰好各留一个空行，不堆叠多余换行", "第一段文字\n\n![" in body and ")\n\n第三段文字" in body, repr(body[:90]))
        check("状态提示：图片已插入", "图片已插入" in page.inner_text("#paste-status"))
        page.wait_for_selector("#preview-surface img", timeout=8000)
        loaded = page.evaluate("() => { const i = document.querySelector('#preview-surface img'); return i.complete && i.naturalWidth > 0; }")
        page.wait_for_timeout(300)
        check("右侧实时预览里图片显示出来", loaded or page.evaluate("() => document.querySelector('#preview-surface img').naturalWidth > 0"))
        check("图片同步进入“文章图片”列表", page.locator("#image-list .image-item").count() == 1)
        page.screenshot(path=str(OUT / "paste-result.png"))

        # ---- 3. 普通文字粘贴不受影响 ----
        ta.evaluate("el => { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }")
        not_prevented = page.evaluate("""() => { const dt = new DataTransfer(); dt.setData('text/plain', 'hello');
            return document.getElementById('body_markdown').dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }""")
        check("纯文字粘贴保持浏览器默认行为（事件未被拦截）", not_prevented)

        # ---- 4. 拖入图片文件 ----
        ta.evaluate("el => { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }")
        page.evaluate("""(b64) => { const bin = atob(b64); const a = new Uint8Array(bin.length); for (let i=0;i<bin.length;i++) a[i]=bin.charCodeAt(i);
            const dt = new DataTransfer(); dt.items.add(new File([a], '架构图.png', {type: 'image/png'}));
            const el = document.getElementById('body_markdown');
            el.dispatchEvent(new DragEvent('dragover', {dataTransfer: dt, bubbles: true, cancelable: true}));
            el.dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true})); }""", png_b64((30, 160, 60), (90, 60)))
        page.wait_for_function("() => document.getElementById('body_markdown').value.includes('![架构图]')", timeout=10000)
        check("拖入图片文件：保留原文件名作为图片说明", "![架构图](/media/" in ta.input_value())

        # ---- 4b. 资源管理器里“复制图片文件”再粘贴：剪贴板是文件而不是图片数据，类型可能为空 ----
        for fname, ftype in (("本地照片.png", "image/png"), ("无类型.jpg", "")):
            ta.evaluate("el => { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }")
            page.evaluate("""([b64, fname, ftype]) => { const bin = atob(b64); const a = new Uint8Array(bin.length); for (let i=0;i<bin.length;i++) a[i]=bin.charCodeAt(i);
                const dt = new DataTransfer(); dt.items.add(new File([a], fname, {type: ftype}));
                document.getElementById('body_markdown').dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }""", [png_b64((120, 60, 200)), fname, ftype])
            stem = fname.rsplit(".", 1)[0]
            page.wait_for_function("(stem) => document.getElementById('body_markdown').value.includes('![' + stem + '](/media/')", arg=stem, timeout=10000)
            check(f"粘贴“复制的图片文件”{fname}（类型={ftype or '空'}）：自动上传并插入", f"![{stem}](/media/" in ta.input_value())

        # ---- 5. 连续粘贴两张：互不干扰 ----
        for color in ((10, 10, 220), (220, 220, 10)):
            page.evaluate("""(b64) => { const bin = atob(b64); const a = new Uint8Array(bin.length); for (let i=0;i<bin.length;i++) a[i]=bin.charCodeAt(i);
                const dt = new DataTransfer(); dt.items.add(new File([a], 'image.png', {type: 'image/png'}));
                const el = document.getElementById('body_markdown'); el.focus(); el.setSelectionRange(el.value.length, el.value.length);
                el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }""", png_b64(color))
        page.wait_for_function("() => document.getElementById('body_markdown').value.split('](/media/').length - 1 >= 6 && !document.getElementById('body_markdown').value.includes('上传中')", timeout=15000)
        urls = re.findall(r"\(/media/([0-9a-f]{32})\)", ta.input_value())
        check("连续粘贴多张：全部成功且地址各不相同", len(urls) == 6 and len(set(urls)) == 6, f"{len(urls)} 张")

        # ---- 6. 不支持的图片格式（SVG）：明确报错，占位符被清掉 ----
        before = ta.input_value()
        page.evaluate("""() => { const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script>alert(1)</script></svg>';
            const dt = new DataTransfer(); dt.items.add(new File([svg], 'evil.svg', {type: 'image/svg+xml'}));
            const el = document.getElementById('body_markdown'); el.focus(); el.setSelectionRange(el.value.length, el.value.length);
            el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }""")
        page.wait_for_function("() => document.getElementById('paste-status').textContent.includes('失败')", timeout=10000)
        after = ta.input_value()
        check("SVG 被拒绝并给出明确提示", "不受支持" in page.inner_text("#paste-status") or "仅支持" in page.inner_text("#paste-status"), page.inner_text("#paste-status"))
        check("失败后正文恢复原样（占位符已清除，没有留下坏链接）", after.strip() == before.strip() and "上传中" not in after)

        # ---- 7. 保存 → 刷新 → 内容与图片仍在；发布后匿名可见 ----
        page.click("button.primary:has-text('保存')")
        page.wait_for_load_state("networkidle")
        page.goto(article_url)
        saved = page.input_value("#body_markdown")
        check("保存并刷新后图片地址仍在正文里", len(re.findall(r"\(/media/[0-9a-f]{32}\)", saved)) == 6)
        check("“文章图片”列表显示全部 6 张", page.locator("#image-list .image-item").count() == 6)
        tok = page.evaluate("document.querySelector('input[name=csrf_token]').value")
        aid = re.search(r"/articles/(\d+)/edit", article_url).group(1)
        ctx.request.post(f"{base}/admin/articles/{aid}/publish", form={"csrf_token": tok}, max_redirects=0)
        with app.app_context():
            slug = db.session.execute(text("SELECT slug FROM articles")).scalar()
            files = db.session.query(StoredFile).filter_by(kind="image").all()
            check("数据库里恰好有 6 张图片记录（SVG 没有入库）", len(files) == 6)
            check("磁盘文件都是重新编码后的合法图片", all((Path(storage) / "files" / f.storage_key[:2] / f.storage_key).read_bytes()[:4] == b"\x89PNG" for f in files))
        anon = browser.new_context().new_page()
        anon.goto(f"{base}/articles/{slug}")
        anon.wait_for_load_state("networkidle")
        ok_imgs = anon.evaluate("() => [...document.querySelectorAll('.prose img')].map(i => i.complete && i.naturalWidth > 0)")
        check("匿名读者看到文章里的 6 张图片", len(ok_imgs) == 6 and all(ok_imgs), str(ok_imgs))
        anon.screenshot(path=str(OUT / "paste-public.png"), full_page=True)
        check("浏览器控制台无脚本错误", not console, str(console[:2]))
        browser.close()
    server.shutdown()
    print(f"\n合计 {len(results)} 项，通过 {sum(results)}，失败 {len(results) - sum(results)}")
    (OUT / "paste-report.json").write_text(json.dumps({"passed": sum(results), "total": len(results)}), encoding="utf-8")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
