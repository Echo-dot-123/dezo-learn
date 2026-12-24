"""公众权限边界：只读、原文件不可得、草稿/取消发布的图片不可访问、静态目录不泄漏（验收 2、6、7、9）。"""
import io
import re

import pytest

from app.extensions import db
from app.models import Article, StoredFile
from tests import factories as f
from tests.helpers import image_srcs, import_ok, upload

WRITE_ENDPOINTS = [
    ("POST", "/admin/articles/new"), ("POST", "/admin/articles/1/edit"), ("POST", "/admin/articles/1/publish"),
    ("POST", "/admin/articles/1/unpublish"), ("POST", "/admin/articles/1/delete"), ("POST", "/admin/imports"),
    ("POST", "/admin/categories"), ("POST", "/admin/articles/1/images"), ("PUT", "/articles/x"), ("DELETE", "/articles/x"),
    ("POST", "/articles/x"), ("POST", "/"), ("POST", "/media/" + "a" * 32), ("PATCH", "/"),
]


@pytest.mark.parametrize("method,path", WRITE_ENDPOINTS)
def test_public_cannot_write_anything(app, client, make_article, method, path):
    make_article(title="受保护文章", slug="x", body="原文")
    r = client.open(path, method=method, data={"title": "hack", "body_markdown": "hacked"})
    assert r.status_code in (302, 400, 401, 404, 405)
    with app.app_context():
        assert db.session.query(Article).count() == 1
        assert db.session.query(Article).one().body_markdown == "原文"


def import_with_image(app, admin_client):
    """导入带图片的 Markdown，返回 (article_id, slug, image_id)。"""
    info = import_ok(app, admin_client, "n.md", "# 带图\n\n![图](pic.png)\n".encode(), images=[("pic.png", f.make_png((50, 50)))])
    with app.app_context():
        image = db.session.query(StoredFile).filter_by(article_id=info["article_id"], kind="image").one()
        return info["article_id"], info["slug"], image.id


def test_draft_image_is_not_public_but_admin_can_see_it(app, admin_client, client):
    aid, slug, image_id = import_with_image(app, admin_client)
    assert client.get(f"/media/{image_id}").status_code == 404  # 草稿图片：猜到地址也不行
    assert admin_client.get(f"/media/{image_id}").status_code == 200
    prev = admin_client.get(f"/admin/articles/{aid}/preview").get_data(as_text=True)
    assert f"/media/{image_id}" in prev


def test_published_image_is_public_then_closed_on_unpublish(app, admin_client, client):
    aid, slug, image_id = import_with_image(app, admin_client)
    admin_client.post(f"/admin/articles/{aid}/publish", data={"csrf_token": admin_client.token})
    page = client.get(f"/articles/{slug}").get_data(as_text=True)
    assert f"/media/{image_id}" in image_srcs(page)[0]
    r = client.get(f"/media/{image_id}")
    assert r.status_code == 200 and r.mimetype == "image/png"
    assert r.headers["Cache-Control"] == "private, no-cache"  # 不设置长期公开缓存
    assert "max-age=" not in r.headers["Cache-Control"] and "public" not in r.headers["Cache-Control"]
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["Content-Disposition"] == "inline"
    # 取消发布 → 文章与仅属于它的媒体都不再公开（验收 9）
    admin_client.post(f"/admin/articles/{aid}/unpublish", data={"csrf_token": admin_client.token})
    assert client.get(f"/articles/{slug}").status_code == 404
    assert client.get(f"/media/{image_id}").status_code == 404
    assert admin_client.get(f"/media/{image_id}").status_code == 200  # 管理员仍可见


def test_conditional_request_still_rechecks_permission(app, admin_client, client):
    aid, slug, image_id = import_with_image(app, admin_client)
    admin_client.post(f"/admin/articles/{aid}/publish", data={"csrf_token": admin_client.token})
    etag = client.get(f"/media/{image_id}").headers["ETag"]
    assert client.get(f"/media/{image_id}", headers={"If-None-Match": etag}).status_code == 304
    admin_client.post(f"/admin/articles/{aid}/unpublish", data={"csrf_token": admin_client.token})
    assert client.get(f"/media/{image_id}", headers={"If-None-Match": etag}).status_code == 404  # 带缓存凭据也不放行


def test_media_ids_are_unguessable_random(app, admin_client):
    first = import_with_image(app, admin_client)[2]
    second = import_with_image(app, admin_client)[2]
    assert re.fullmatch(r"[0-9a-f]{32}", first) and re.fullmatch(r"[0-9a-f]{32}", second) and first != second


@pytest.mark.parametrize("bad", ["1", "abc", "../../etc/passwd", "a" * 31, "A" * 32, "g" * 32, "%2e%2e%2f", "a" * 33, "0" * 32])
def test_media_rejects_bad_or_unknown_ids(client, bad):
    assert client.get(f"/media/{bad}").status_code == 404


def test_original_files_have_no_download_route(app, admin_client, client):
    info = import_ok(app, admin_client, "secret-name.md", "# 机密\n\n内容\n".encode())
    admin_client.post(f"/admin/articles/{info['article_id']}/publish", data={"csrf_token": admin_client.token})
    with app.app_context():
        src = db.session.query(StoredFile).filter_by(kind="source").one()
        sid, key = src.id, src.storage_key
    for who in (client, admin_client):  # 公众与管理员都不能通过媒体路由取原文件
        assert who.get(f"/media/{sid}").status_code == 404
        assert who.get(f"/media/{key}").status_code == 404
    for path in (f"/files/{key}", f"/uploads/{key}", f"/static/{key}", f"/static/files/{key}", f"/download/{sid}",
                 f"/admin/files/{sid}", f"/admin/download/{sid}", f"/admin/imports/{info['job_id']}/source",
                 f"/static/../var/storage/files/{key[:2]}/{key}", f"/static/..%2fvar%2fstorage%2ffiles%2f{key[:2]}%2f{key}"):
        for who in (client, admin_client):
            assert who.get(path).status_code in (302, 404, 405), path
    page = client.get(f"/articles/{info['slug']}").get_data(as_text=True)
    assert key not in page and sid not in page and "secret-name" not in page and "下载" not in page  # 公众页面无原文件入口


def test_attachment_kind_is_never_served(app, admin_client, client):
    upload(admin_client, "a.md", "# t\n\n![x](a.png)".encode(), images=[("a.png", f.make_png())])
    with app.app_context():
        att = db.session.query(StoredFile).filter_by(kind="attachment").one()
        aid = att.id
    assert admin_client.get(f"/media/{aid}").status_code == 404 and client.get(f"/media/{aid}").status_code == 404


def test_storage_root_is_outside_static_and_not_web_mapped(app):
    from pathlib import Path

    static_dir = Path(app.static_folder).resolve()
    storage = app.extensions["storage"].root.resolve()
    assert static_dir not in storage.parents and storage != static_dir
    assert Path(app.root_path).resolve() not in storage.parents


def test_static_cannot_escape_to_project_files(client):
    for path in ("/static/../config.py", "/static/..%2fconfig.py", "/static/%2e%2e/%2e%2e/.env", "/static/../../wsgi.py",
                 "/static/css/../../config.py"):
        assert client.get(path).status_code == 404


def test_static_has_only_code_assets(app):
    from pathlib import Path

    allowed = {".css", ".js", ".svg", ".png", ".ico", ".txt", ".woff2"}
    for p in Path(app.static_folder).rglob("*"):
        if p.is_file():
            assert p.suffix in allowed, p


def test_directory_listing_and_unknown_routes(client):
    for path in ("/static/", "/static", "/var/", "/admin/static", "/instance/", "/.env", "/wsgi.py", "/.git/config"):
        assert client.get(path).status_code in (301, 302, 404)
        assert client.get(path).status_code != 200


def test_public_pages_expose_no_admin_links_or_drafts(app, client, make_article):
    make_article(title="公开文", slug="pub")
    make_article(title="草稿文", slug="draft", published=False)
    for path in ("/", "/search?q=文", "/articles/pub"):
        html = client.get(path).get_data(as_text=True)
        assert "草稿文" not in html and "/admin" not in html


def test_security_headers_present(client):
    r = client.get("/")
    csp = r.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Referrer-Policy"] == "same-origin"


def test_pages_have_no_inline_scripts_or_styles(admin_client, client, make_article):
    make_article(title="x", slug="x", body="## 标题\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\n```python\nx=1\n```")
    pages = [client.get("/").get_data(as_text=True), client.get("/articles/x").get_data(as_text=True),
             client.get("/search?q=x").get_data(as_text=True), client.get("/admin/login").get_data(as_text=True),
             admin_client.get("/admin/").get_data(as_text=True), admin_client.get("/admin/articles/1/edit").get_data(as_text=True),
             admin_client.get("/admin/articles").get_data(as_text=True), admin_client.get("/admin/categories").get_data(as_text=True),
             admin_client.get("/admin/imports/new").get_data(as_text=True)]
    for html in pages:
        assert not re.search(r"<script(?![^>]*\ssrc=)[^>]*>", html), "存在内联脚本"
        assert not re.search(r"<style", html) and not re.search(r'\sstyle="', html), "存在内联样式"
        assert not re.search(r'\son[a-z]+="', html), "存在内联事件处理器"


def test_no_external_resources_in_pages(admin_client, client, make_article):
    make_article(title="x", slug="x")
    for html in (client.get("/").get_data(as_text=True), client.get("/articles/x").get_data(as_text=True),
                 admin_client.get("/admin/").get_data(as_text=True)):
        assert not re.search(r'(src|href)="https?://', html), "页面引用了外部资源（国内访问应避免 CDN）"


def test_every_admin_post_route_enforces_csrf(app, admin_client, make_article):
    aid = make_article(published=False)
    posts = [(rule.rule, rule) for rule in app.url_map.iter_rules() if "POST" in rule.methods and rule.rule.startswith("/admin")]
    assert len(posts) >= 12
    for rule, _ in posts:
        path = re.sub(r"<int:\w+>", str(aid), rule)
        path = re.sub(r"<\w+>", "0" * 32, path)
        if path == "/admin/login":
            continue
        r = admin_client.post(path, data={"title": "x", "confirm_delete": "yes"})
        assert r.status_code == 400, f"{path} 未强制 CSRF（返回 {r.status_code}）"
    with app.app_context():
        assert db.session.get(Article, aid) is not None


def test_get_never_changes_state(app, admin_client, make_article):
    aid = make_article(title="g", published=False)
    before = None
    for path in (f"/admin/articles/{aid}/edit", f"/admin/articles/{aid}/preview", f"/admin/articles/{aid}/delete", "/admin/", "/admin/articles",
                 "/admin/categories", "/admin/imports/new"):
        assert admin_client.get(path).status_code == 200
    with app.app_context():
        a = db.session.get(Article, aid)
        assert a is not None and a.status == "draft" and a.version == 1


def test_error_pages_are_friendly_and_do_not_leak(client, app):
    r = client.get("/nonexistent")
    assert r.status_code == 404 and "Traceback" not in r.get_data(as_text=True)
    r = client.post("/")
    assert r.status_code in (400, 405)
    assert "werkzeug" not in r.get_data(as_text=True).lower() and "flask" not in r.get_data(as_text=True).lower()


def test_unhandled_exception_returns_500_page_without_details(app, client, monkeypatch):
    from app.public import routes

    def boom(*a, **k):
        raise RuntimeError("SECRET-DB-PASSWORD-xyz")

    monkeypatch.setattr(routes.queries, "list_published", boom)
    r = client.get("/")
    assert r.status_code == 500 and "SECRET-DB-PASSWORD" not in r.get_data(as_text=True) and "服务器出错" in r.get_data(as_text=True)


def test_static_urls_are_versioned_so_browsers_never_reuse_stale_scripts(app, client, admin_client):
    """回归：上线新版 editor.js 后，浏览器因 Nginx 缓存 7 天而继续用旧脚本，粘贴图片“不生效”。"""
    import os
    import re
    from pathlib import Path

    for html in (client.get("/").get_data(as_text=True), admin_client.get("/admin/articles/new").get_data(as_text=True)):
        urls = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
        assert urls and all(re.search(r"\?v=\d+$", u) for u in urls), urls
    editor = Path(app.static_folder) / "js" / "editor.js"
    first = re.search(r'/static/js/editor\.js\?v=(\d+)', admin_client.get("/admin/articles/new").get_data(as_text=True)).group(1)
    original = editor.stat().st_mtime
    try:
        os.utime(editor, (original + 100, original + 100))
        second = re.search(r'/static/js/editor\.js\?v=(\d+)', admin_client.get("/admin/articles/new").get_data(as_text=True)).group(1)
    finally:
        os.utime(editor, (original, original))
    assert first != second  # 文件一变，地址就变
    assert client.get(f"/static/js/editor.js?v={first}").status_code == 200  # 带版本号的地址仍能取到文件
