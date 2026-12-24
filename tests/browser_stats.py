"""真浏览器验证：页脚访问统计的显示、心跳刷新数字、手机布局、后台概览。使用本地测试库。
用法：TEST_DATABASE_URL=...xxx_test... python tests/browser_stats.py [截图目录]
"""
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
from app.services import stats  # noqa: E402

PW = "Stats-Check-Passw0rd"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="stats-shots-"))
OUT.mkdir(parents=True, exist_ok=True)
results = []


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name} {detail}", flush=True)


def main():
    app = create_app({"APP_ENV": "testing", "SECRET_KEY": "stats-check-secret-key-0123456789abcdef0123456789", "DATABASE_URL": os.environ["TEST_DATABASE_URL"],
                      "STORAGE_ROOT": tempfile.mkdtemp(prefix="stats-storage-"), "SITE_NAME": "统计测试站"}, use_environment=False)
    with app.app_context():
        with db.engine.begin() as c:
            c.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            for (t,) in c.execute(text("SHOW TABLES")).fetchall():
                if t != "alembic_version":
                    c.execute(text(f"TRUNCATE TABLE `{t}`"))
            c.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        u = AdminUser(username="admin"); u.set_password(PW); db.session.add(u); db.session.commit()
        from app.services.publishing import create_draft
        from app.models.content import STATUS_PUBLISHED
        from app.utils import utcnow
        a = create_draft("统计测试文章", body_markdown="## 小节\n\n正文", slug="stats-demo")
        a.status = STATUS_PUBLISHED; a.published_at = utcnow(); db.session.commit()
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    from playwright.sync_api import sync_playwright

    def numbers(page):
        return page.evaluate("() => Object.fromEntries([...document.querySelectorAll('#site-stats [data-stat]')].map(e => [e.dataset.stat, e.textContent]))")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        ctx_a = browser.new_context(viewport={"width": 1280, "height": 800}, user_agent="Mozilla/5.0 Chrome/120 Alice")
        a = ctx_a.new_page(); a.on("pageerror", lambda e: errors.append(str(e)))
        a.clock.install()
        a.goto(base + "/", wait_until="networkidle")
        check("首次打开：页脚显示 总访问量 1 / 今日访客 1 / 当前在线 1", numbers(a) == {"total_visits": "1", "today": "1", "online": "1"}, str(numbers(a)))
        text_ = a.inner_text("#site-stats")
        check("页脚文字格式", "总访问量：1 人次" in text_ and "今日访客：1 人" in text_ and "当前在线：1 人" in text_, repr(text_))
        a.screenshot(path=str(OUT / "stats-desktop.png"))

        a.goto(base + "/articles/stats-demo", wait_until="networkidle")
        check("同一访客刷新/翻页：访问仍是 1 人次（30 分钟内不重复）", numbers(a)["total_visits"] == "1" and numbers(a)["today"] == "1", str(numbers(a)))

        # 第二位访客（不同浏览器信息）打开后，第一位的页脚在下一次心跳时更新
        ctx_b = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, user_agent="Mozilla/5.0 (iPhone) Safari Bob")
        b = ctx_b.new_page(); b.on("pageerror", lambda e: errors.append(str(e)))
        b.goto(base + "/", wait_until="networkidle")
        check("第二位访客看到：总 2 / 今日 2 / 在线 2", numbers(b) == {"total_visits": "2", "today": "2", "online": "2"}, str(numbers(b)))
        check("手机宽度：页脚统计不溢出、三项都可见", b.evaluate("document.documentElement.scrollWidth") <= 391 and b.locator("#site-stats span:visible").count() == 3)
        b.screenshot(path=str(OUT / "stats-mobile.png"))

        a.clock.run_for(61000)   # 快进 61 秒，触发心跳
        a.wait_for_function("() => document.querySelector('[data-stat=online]').textContent === '2'", timeout=8000)
        check("心跳：不刷新页面，第一位访客的页脚自动变成 在线 2 / 总 2 / 今日 2", numbers(a) == {"total_visits": "2", "today": "2", "online": "2"}, str(numbers(a)))

        # 页面在后台时不发心跳
        sent = []
        a.on("request", lambda r: sent.append(r.url) if r.url.endswith("/stats/ping") else None)
        a.evaluate("() => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => true}); document.dispatchEvent(new Event('visibilitychange')); }")
        a.clock.run_for(180000)
        check("页面在后台标签页时暂停心跳", sent == [], str(sent))
        a.evaluate("() => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => false}); document.dispatchEvent(new Event('visibilitychange')); }")
        a.wait_for_timeout(500)
        check("切回前台立即发一次心跳", len(sent) >= 1, str(sent))

        # 关掉第二位后，超过 5 分钟没有活动就不再算在线
        with app.app_context():
            from datetime import timedelta
            db.session.execute(text("UPDATE visitor_days SET last_seen = :t WHERE page_views > 0 AND visitor_hash IN (SELECT h FROM (SELECT visitor_hash h FROM visitor_days ORDER BY id DESC LIMIT 1) x)"), {"t": utcnow() - timedelta(minutes=6)})
            db.session.commit()
        stats.reset_cache()
        a.clock.run_for(61000)
        a.wait_for_function("() => document.querySelector('[data-stat=online]').textContent === '1'", timeout=8000)
        check("超过 5 分钟没有活动的访客不再算“在线”，但仍在今日访客与总数里", numbers(a) == {"total_visits": "2", "today": "2", "online": "1"}, str(numbers(a)))

        # 后台概览
        adm = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
        adm.on("pageerror", lambda e: errors.append(str(e)))
        adm.goto(base + "/admin/login"); adm.fill("#username", "admin"); adm.fill("#password", PW)
        adm.click("button[type=submit]"); adm.wait_for_load_state("networkidle")
        adm.goto(base + "/admin/", wait_until="networkidle")
        body = adm.inner_text("main")
        check("后台概览有访问统计与最近 7 天表格", "访问统计" in body and "当前在线" in body and "累计访问" in body and len(adm.locator("table.data-table tbody tr").all()) >= 7)
        check("管理员打开后台不计入统计", numbers(a)["total_visits"] == "2")
        adm.screenshot(path=str(OUT / "stats-admin.png"), full_page=True)
        check("浏览器控制台无脚本错误", not errors, str(errors[:2]))
        browser.close()
    server.shutdown()
    print(f"\n合计 {len(results)} 项，通过 {sum(results)}，失败 {len(results) - sum(results)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
