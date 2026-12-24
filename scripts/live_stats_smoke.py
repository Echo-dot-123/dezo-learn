"""对线上站点的访问统计冒烟：用一个独一无二的 User-Agent 访问，结束后由服务器端按该 UA 精确删除自己产生的统计行。

用法：BASE_URL=https://站点 ADMIN_USER=临时账号 ADMIN_PW=密码 UA_TAG=标记 python scripts/live_stats_smoke.py
只读取页面；不创建文章、不修改任何内容。
"""
import os
import re
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ["BASE_URL"].rstrip("/")
USER, PW, TAG = os.environ["ADMIN_USER"], os.environ["ADMIN_PW"], os.environ["UA_TAG"]
UA = f"Mozilla/5.0 DZVerify/{TAG}"
results = []


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name} {detail}", flush=True)


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_context(user_agent=UA, viewport={"width": 1280, "height": 800}).new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        nums = lambda: page.evaluate("() => Object.fromEntries([...document.querySelectorAll('#site-stats [data-stat]')].map(e => [e.dataset.stat, e.textContent]))")
        page.goto(BASE + "/", wait_until="networkidle")
        first = nums()
        check("线上首页页脚显示三项统计", set(first) == {"total_visits", "today", "online"} and all(re.fullmatch(r"[\d,]+", v) for v in first.values()), str(first))
        check("至少有 1 人在线、今日 ≥ 1、累计 ≥ 1（含本次访问）", all(int(v.replace(",", "")) >= 1 for v in first.values()), str(first))
        page.goto(BASE + "/search?q=a", wait_until="networkidle")
        second = nums()
        check("同一访客再打开页面：累计访问不增加（30 分钟内）", second["total_visits"] == first["total_visits"], f"{first} -> {second}")
        r = page.request.post(BASE + "/stats/ping")
        check("心跳接口返回统计数据（不需要 CSRF 令牌）", r.status == 200 and set(r.json()) >= {"online", "today", "total_visits"}, str(r.status))
        check("心跳响应不允许缓存", r.headers.get("cache-control") == "no-store")
        check("GET 心跳接口被拒绝（405）", page.request.get(BASE + "/stats/ping").status == 405)
        check("安全响应头仍在（CSP 含 script-src 'self'）", "script-src 'self'" in (page.request.get(BASE + "/").headers.get("content-security-policy") or ""))
        page.goto(BASE + "/admin/login")
        page.fill("#username", USER); page.fill("#password", PW)
        page.click("button[type=submit]"); page.wait_for_load_state("networkidle")
        page.goto(BASE + "/admin/", wait_until="networkidle")
        body = page.inner_text("main")
        check("后台概览显示访问统计与最近 7 天", "访问统计" in body and "当前在线" in body and "累计访问" in body and page.locator("table.data-table").count() >= 2)
        page.goto(BASE + "/admin/articles", wait_until="networkidle")
        check("后台页面没有公开页脚统计", page.locator("#site-stats").count() == 0)
        anon = b.new_context().new_page()
        anon.goto(BASE + "/admin/login", wait_until="networkidle")
        check("登录页没有公开页脚统计", anon.locator("#site-stats").count() == 0)
        b.close()
    check("浏览器控制台无脚本错误", not errors, str(errors[:2]))
    print(f"\n合计 {len(results)} 项，通过 {sum(results)}，失败 {len(results) - sum(results)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
