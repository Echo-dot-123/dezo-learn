"""测试辅助：上传、运行 worker。"""
from __future__ import annotations

import io
import re

from app.extensions import db
from app.models import Article, ImportJob, StoredFile


def upload(client, name, data, images=None, category_id="0", token=None):
    form = {
        "csrf_token": token or client.token,
        "document": (io.BytesIO(data), name),
        "category_id": category_id,
    }
    if images:
        form["images"] = [(io.BytesIO(content), fname) for fname, content in images]
    return client.post("/admin/imports", data=form, content_type="multipart/form-data")


def run_worker(app, once=True):
    from app.services.importers.runner import run_worker as _run

    with app.app_context():
        return _run(once=once)


def job_and_article(app, job_id=None):
    with app.app_context():
        job = db.session.get(ImportJob, job_id) if job_id else db.session.query(ImportJob).order_by(ImportJob.id.desc()).first()
        article = db.session.get(Article, job.article_id)
        return {
            "job_id": job.id, "status": job.status, "code": job.error_code, "message": job.safe_error_message,
            "warnings": list(job.warnings or []), "article_id": article.id, "slug": article.slug, "title": article.title,
            "attempts": job.attempt_count,
        }


def import_ok(app, client, name, data, images=None):
    r = upload(client, name, data, images)
    assert r.status_code == 302, r.get_data(as_text=True)[:600]
    run_worker(app)
    info = job_and_article(app)
    assert info["status"] == "succeeded", info
    return info


def image_ids(app, article_id, kind="image"):
    with app.app_context():
        return [f.id for f in db.session.query(StoredFile).filter_by(article_id=article_id, kind=kind)]


def image_srcs(html):
    return re.findall(r'<img src="(/media/[0-9a-f]{32})"', html)


def hrefs(html: str) -> list[str]:
    """正文里所有真实 <a href> 的值（被转义成文字的内容不算）。"""
    from html.parser import HTMLParser

    found = []

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == "a":
                found.append(dict(attrs).get("href", ""))

    P().feed(html)
    return found


def assert_only_safe_hrefs(html: str) -> None:
    for href in hrefs(html):
        assert href.startswith(("http://", "https://", "mailto:", "/", "#")), href


def prose(html: str) -> str:
    """只取文章正文区域（页面外壳里有站点自己的脚本标签，不属于用户内容）。"""
    match = re.search(r'<div class="prose[^"]*">(.*?)</div>\s*<footer class="article-foot"', html, re.S)
    assert match, "找不到正文区域"
    return match.group(1)


def main_list(html: str) -> str:
    """只保留页面主内容：去掉顶部导航、书架、右栏（热门文章、标签）和页脚，避免断言被这些区域里的标题干扰。"""
    for pattern in (r'<header class="site-head">.*?</header>', r'<nav class="shelf".*?</nav>', r'<aside class="aside".*?</aside>', r'<footer class="site-foot">.*?</footer>'):
        html = re.sub(pattern, "", html, flags=re.S)
    return html
