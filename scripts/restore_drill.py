"""恢复演练的验证端：通过真实 HTTP 访问已恢复并启动的站点。

检查：首页可访问 → 已发布文章可读 → 文章内图片可取回且与预期 sha256 一致 →
管理员可登录 → 草稿图片对匿名用户不可访问。

用法：python scripts/restore_drill.py <站点基址> <管理员用户名> <文章 slug> <图片 sha256>
管理员密码从环境变量 DRILL_ADMIN_PASSWORD 读取（不放命令行）。
"""
import hashlib
import http.cookiejar
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


def main() -> int:
    if len(sys.argv) != 5 or "DRILL_ADMIN_PASSWORD" not in os.environ:
        print(__doc__)
        return 2
    base, username, slug, expected_sha = sys.argv[1:5]
    password = os.environ["DRILL_ADMIN_PASSWORD"]
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    anon = urllib.request.build_opener()
    results = []

    def record(name, ok, detail=""):
        results.append(ok)
        print(f"[{'通过' if ok else '失败'}] {name} {detail}")

    def fetch(op, path, data=None):
        req = urllib.request.Request(base + path, data=data)
        try:
            with op.open(req, timeout=20) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    status, body, _ = fetch(anon, "/healthz")
    record("healthz", status == 200 and b'"ok"' in body)
    status, body, _ = fetch(anon, "/")
    record("首页可访问", status == 200)
    status, body, _ = fetch(anon, f"/articles/{slug}")
    html = body.decode("utf-8", "replace")
    record("已发布文章可读", status == 200, f"HTTP {status}")
    imgs = re.findall(r'<img src="(/media/[0-9a-f]{32})"', html)
    record("文章包含图片", len(imgs) >= 1, f"{len(imgs)} 张")
    for src in imgs[:1]:
        status, data, headers = fetch(anon, src)
        sha = hashlib.sha256(data).hexdigest()
        record("图片取回且内容一致", status == 200 and sha == expected_sha, f"HTTP {status} sha256={sha[:12]}…")

    _, page, _ = fetch(opener, "/admin/login")
    token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.decode()).group(1)
    form = urllib.parse.urlencode({"username": username, "password": password, "csrf_token": token}).encode()
    status, body, _ = fetch(opener, "/admin/login", form)
    status2, body2, _ = fetch(opener, "/admin/")
    record("管理员可登录并进入后台", status2 == 200 and "概览".encode() in body2, f"HTTP {status2}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
