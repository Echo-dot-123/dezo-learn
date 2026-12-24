"""桌面 / 手机布局检查（需要 playwright 与 chromium，开发辅助工具，不属于运行依赖）。

用法：
  uv pip install playwright && python -m playwright install chromium
  TEST_DATABASE_URL=...study_dezo_test... python scripts/layout_check.py [截图目录]

会清空并写入测试库的合成内容，分别在 1280px 与 390px 视口下检查每个页面是否出现整页横向溢出，
并检查表格、代码块是否在自身容器内滚动。退出码非 0 表示发现问题。
"""
from __future__ import annotations

import io
import json
import os
import sys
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
from app.models.storage import KIND_IMAGE  # noqa: E402
from app.services.publishing import create_draft  # noqa: E402
from app.utils import utcnow  # noqa: E402

PASSWORD = "Layout-Check-Passw0rd"
LONG_TITLE = "这是一个非常非常长的文章标题用来检查手机窄屏下标题是否会撑破页面而不是正常换行显示出来" * 2
LONG_TOKEN = "https://example.com/" + "very-long-path-segment-" * 12

BODY = f"""## 概述

这是一篇用于检查布局的合成文章。下面是一个很长的链接：{LONG_TOKEN}

还有一个没有空格的超长英文串：{"A" * 160}

## 宽表格

| 列一 | 列二 | 列三 | 列四 | 列五 | 列六 | 列七 | 列八 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 内容内容内容内容 | 内容内容内容内容 | 内容内容内容内容 | 内容内容内容内容 | 内容内容内容内容 | 内容内容内容内容 | 内容内容内容内容 | 内容内容内容内容 |
| 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |

## 代码

```python
def very_long_function_name_for_layout_testing(argument_one, argument_two, argument_three, argument_four, argument_five):
    return argument_one + argument_two + argument_three + argument_four + argument_five  # a very long trailing comment
```

### 引用与列表

> 一段引用文字，用来检查引用块在窄屏上的显示效果。

- 列表项一
- 列表项二
  - 嵌套列表项

1. 有序一
2. 有序二

## 图片

__IMAGE__

## 结尾

最后一段文字。
"""


def seed(app, storage):
    with db.engine.begin() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for (table,) in conn.execute(text("SHOW TABLES")).fetchall():
            if table != "alembic_version":
                conn.execute(text(f"TRUNCATE TABLE `{table}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    user = AdminUser(username="admin")
    user.set_password(PASSWORD)
    db.session.add(user)
    cats = [Category(name=n, slug=s) for n, s in (("后端开发", "backend"), ("前端", "frontend"), ("读书笔记", "reading"))]
    db.session.add_all(cats)
    db.session.commit()

    first = create_draft(LONG_TITLE, category_id=cats[0].id, body_markdown="x")
    img = io.BytesIO()
    Image.new("RGB", (1600, 900), (40, 90, 210)).save(img, "PNG")
    blob = storage.save_bytes(img.getvalue())
    stored = StoredFile(article_id=first.id, kind=KIND_IMAGE, storage_key=blob.storage_key, original_name="大图.png",
                        mime_type="image/png", size_bytes=blob.size, sha256=blob.sha256)
    db.session.add(stored)
    db.session.flush()
    from app.services.publishing import update_article

    update_article(first, title=LONG_TITLE, summary="", body_markdown=BODY.replace("__IMAGE__", f"![大图](/media/{stored.id})"),
                   category_id=cats[0].id, version=first.version)
    first.status, first.published_at = "published", utcnow()
    for i in range(14):
        a = create_draft(f"示例笔记 {i + 1:02d}：学习记录", category_id=cats[i % 3].id,
                         body_markdown=f"## 小节\n\n这是第 {i + 1} 篇笔记的正文，包含关键词布局检查。")
        a.status, a.published_at = "published", utcnow()
    draft = create_draft("尚未发布的草稿", body_markdown="草稿内容")
    db.session.commit()
    return first.slug, first.id, draft.id


def main() -> int:
    from playwright.sync_api import sync_playwright

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        print("需要设置 TEST_DATABASE_URL（库名以 _test 结尾）")
        return 2
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "var" / "layout-shots")
    out_dir.mkdir(parents=True, exist_ok=True)
    storage_root = ROOT / "var" / "layout-storage"
    app = create_app({"APP_ENV": "testing", "SECRET_KEY": "layout-check-secret-key-0123456789abcdef",
                      "DATABASE_URL": url, "STORAGE_ROOT": str(storage_root), "PER_PAGE": 5,
                      "SITE_NAME": "dezo学习小站", "SITE_DESCRIPTION": "个人学习文档整理，记录与分享"}, use_environment=False)
    with app.app_context():
        slug, article_id, draft_id = seed(app, app.extensions["storage"])
    server = make_server("127.0.0.1", 0, app, threaded=True)
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    base = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    public_pages = {"home": "/", "home-page2": "/?page=2", "category": "/?category=backend",
                    "search": "/search?q=布局检查", "search-empty": "/search?q=没有这个词yyy", "article": f"/articles/{slug}",
                    "notfound": "/articles/not-exist"}
    admin_pages = {"admin-dashboard": "/admin/", "admin-articles": "/admin/articles", "admin-edit": f"/admin/articles/{article_id}/edit",
                   "admin-import": "/admin/imports/new", "admin-categories": "/admin/categories",
                   "admin-delete": f"/admin/articles/{draft_id}/delete"}
    problems, report = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for label, viewport in (("desktop", {"width": 1280, "height": 900}), ("mobile", {"width": 390, "height": 844})):
            ctx = browser.new_context(viewport=viewport, device_scale_factor=1, is_mobile=(label == "mobile"))
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

            def check(name, path):
                page.goto(base + path, wait_until="networkidle")
                metrics = page.evaluate("""() => ({
                    sw: document.documentElement.scrollWidth, iw: window.innerWidth,
                    bodySw: document.body.scrollWidth,
                    wide: [...document.querySelectorAll('.table-wrap, pre')].map(e => ({tag: e.tagName, sw: e.scrollWidth, cw: e.clientWidth, ow: getComputedStyle(e).overflowX})),
                    tiny: [...document.querySelectorAll('a, button, input, select, textarea')].filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && r.height < 24 && !e.closest('.toc-list, .pagination, .tags, .ranked, .site-nav, .wordmark, .footer-links, .row-actions, .article-foot, .article-category, .crumbs, .entry, .sublist, .prose, .admin-nav, .hint, .flash, td, .contents-title, .brand, .admin-brand, .skip-link, .image-meta, .small, p, li, footer'); }).length
                })""")
                overflow = metrics["sw"] > metrics["iw"] + 1 or metrics["bodySw"] > metrics["iw"] + 1
                scroll_ok = all(w["ow"] in ("auto", "scroll") for w in metrics["wide"])
                row = {"viewport": label, "page": name, "scrollWidth": metrics["sw"], "innerWidth": metrics["iw"],
                       "page_overflow": overflow, "inner_scrollers_ok": scroll_ok, "wide_blocks": metrics["wide"]}
                report.append(row)
                if overflow:
                    problems.append(f"[{label}] {name}: 整页横向溢出 scrollWidth={metrics['sw']} > {metrics['iw']}")
                if not scroll_ok:
                    problems.append(f"[{label}] {name}: 表格/代码块没有自己的横向滚动")
                page.screenshot(path=str(out_dir / f"{label}-{name}.png"), full_page=True)

            for name, path in public_pages.items():
                check(name, path)
                if name == "notfound":
                    errors.clear()  # 故意访问不存在的页面，浏览器会记录一条 404 资源错误，属于预期
            if label == "mobile":  # 目录折叠交互
                page.goto(base + f"/articles/{slug}", wait_until="networkidle")
                visible_before = page.locator("#toc-list").is_visible()
                page.click(".toc-toggle")
                visible_after = page.locator("#toc-list").is_visible()
                report.append({"viewport": label, "page": "toc-toggle", "before": visible_before, "after": visible_after})
                if visible_before or not visible_after:
                    problems.append("[mobile] 目录折叠/展开交互异常")
                page.screenshot(path=str(out_dir / "mobile-article-toc-open.png"), full_page=False)
            else:
                page.goto(base + f"/articles/{slug}", wait_until="networkidle")
                toc_visible = page.locator("#toc-list").is_visible()
                toggle_visible = page.locator(".toc-toggle").is_visible()
                report.append({"viewport": label, "page": "toc-desktop", "toc_visible": toc_visible, "toggle_visible": toggle_visible})
                if not toc_visible or toggle_visible:
                    problems.append("[desktop] 桌面端应直接显示侧边目录，不显示折叠按钮")
            # 登录并检查后台
            page.goto(base + "/admin/login", wait_until="networkidle")
            page.screenshot(path=str(out_dir / f"{label}-admin-login.png"), full_page=True)
            page.fill("#username", "admin")
            page.fill("#password", PASSWORD)
            page.click("button[type=submit]")
            page.wait_for_load_state("networkidle")
            for name, path in admin_pages.items():
                check(name, path)
            if errors:
                problems.append(f"[{label}] 浏览器控制台/脚本错误: {errors[:3]}")
            ctx.close()
        browser.close()
    server.shutdown()
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"checked": len(report), "problems": problems}, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
