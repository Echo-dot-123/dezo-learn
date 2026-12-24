from __future__ import annotations

import re

from flask import abort, current_app, jsonify, render_template, request, send_file
from flask_login import current_user
from sqlalchemy import select, text

from app.extensions import db
from app.models import Article, StoredFile
from app.models.content import STATUS_PUBLISHED
from app.models.storage import KIND_IMAGE
from app.public import bp
from app.extensions import csrf
from app.services import categories, queries, shelf, stats, tags as tags_service
from app.services.rendering import extract_toc

MEDIA_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _category_from_request(nodes):
    """按 ?category=<slug> 找分类（只在已建好的树里找，所以不可达的异常数据也不会被访问）。"""
    slug = (request.args.get("category") or "").strip()
    if not slug:
        return None
    return next((n for n in nodes.values() if n.slug == slug), None)


def category_slug_given() -> bool:
    return bool((request.args.get("category") or "").strip())


@bp.route("/")
def index():
    roots, nodes = categories.load_tree()
    current = _category_from_request(nodes)
    unknown_category = bool(request.args.get("category")) and current is None
    page = queries.parse_page(request.args.get("page"))
    per_page = current_app.config["PER_PAGE"]
    if unknown_category:
        result = queries.Page(items=[], page=1, per_page=per_page, total=0)
    else:
        ids = categories.subtree_ids(current.id, nodes) if current else None
        result = queries.list_published(page, per_page, ids)
    _count_page_view()
    extra: dict = {}
    if current is not None:
        extra["cat_map"] = shelf.build_map(current)
        extra["cat_tags"] = tags_service.for_categories(categories.subtree_ids(current.id, nodes))
    elif not unknown_category:
        extra["shelf"] = shelf.build_shelf(roots, queries.count_published())
    return render_template(
        "public/index.html",
        result=result,
        category=current,
        unknown_category=unknown_category,
        tree_roots=roots,
        nodes=nodes,
        q="",
        show_banner=not category_slug_given(),
        **extra,
    )


@bp.route("/search")
def search():
    q, terms = queries.normalize_query(request.args.get("q"))
    roots, nodes = categories.load_tree()
    current = _category_from_request(nodes)
    page = queries.parse_page(request.args.get("page"))
    per_page = current_app.config["PER_PAGE"]
    if terms:
        ids = categories.subtree_ids(current.id, nodes) if current else None
        result = queries.search_published(terms, page, per_page, ids)
    else:
        result = queries.Page(items=[], page=1, per_page=per_page, total=0)
    excerpts = {a.id: queries.excerpt(a.body_markdown, terms) for a in result.items} if terms else {}
    _count_page_view()
    return render_template(
        "public/search.html",
        result=result,
        q=q,
        has_terms=bool(terms),
        category=current,
        tree_roots=roots,
        nodes=nodes,
        excerpts=excerpts,
    )


@bp.route("/articles/<slug>")
def article(slug: str):
    item = db.session.scalar(
        select(Article).where(Article.slug == slug, Article.status == STATUS_PUBLISHED)
    )
    if item is None:
        abort(404)
    _count_page_view()
    counted = _count_article_view(item.id)
    return render_template(
        "public/article.html", article=item, toc=extract_toc(item.body_html), preview=False,
        cat_node=categories.node_for(item.category_id), views=(item.view_count or 0) + (1 if counted else 0),
    )


@bp.route("/tags")
def tag_index():
    return render_template("public/tags.html", cloud=tags_service.cloud(500))


@bp.route("/tags/<int:tag_id>")
def tag(tag_id: int):
    item = tags_service.get_tag(tag_id)
    if item is None or tags_service.published_count(tag_id) == 0:
        abort(404)
    page = queries.parse_page(request.args.get("page"))
    result = queries.list_by_tag(tag_id, page, current_app.config["PER_PAGE"])
    _count_page_view()
    return render_template("public/tag.html", tag=item, result=result, nodes=categories.load_tree()[1])


@bp.route("/media/<media_id>")
def media(media_id: str):
    """图片访问：所属文章已发布，或请求者是管理员。其余一律 404（不暴露是否存在）。

    只提供 kind=image；原文件与待转换附件没有任何对外路由。
    """
    if not MEDIA_ID_RE.match(media_id):
        abort(404)
    stored = db.session.get(StoredFile, media_id)
    if stored is None or stored.kind != KIND_IMAGE:
        abort(404)
    if stored.article.status != STATUS_PUBLISHED and not current_user.is_authenticated:
        abort(404)
    storage = current_app.extensions["storage"]
    try:
        path = storage.path_for(stored.storage_key)
    except ValueError:
        abort(404)
    if not path.is_file():
        abort(404)
    response = send_file(
        path,
        mimetype=stored.mime_type,
        as_attachment=False,
        conditional=True,
        etag=stored.sha256,
        max_age=0,
    )
    # 不设置长期公开缓存：取消发布后再次请求会重新校验权限。
    response.headers["Cache-Control"] = "private, no-cache"
    response.headers["Content-Disposition"] = "inline"
    return response


@bp.route("/healthz")
def healthz():
    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        return jsonify(status="degraded"), 503
    return jsonify(status="ok")


# ---------------- 访问统计 ----------------
def _count_page_view() -> None:
    """读者页面（首页、搜索、文章）在渲染之前调用：这样页脚里的数字就已包含本次访问。

    404、静态文件、图片、健康检查、后台都不会走到这里，不计入；HEAD 请求与浏览器预取也不算。
    """
    if request.method != "GET":
        return
    if "prefetch" in (request.headers.get("Sec-Purpose", "") + request.headers.get("Purpose", "")).lower():
        return
    stats.record(request.remote_addr or "", request.headers.get("User-Agent", ""), is_admin=current_user.is_authenticated)


def _count_article_view(article_id: int) -> bool:
    if request.method != "GET" or "prefetch" in (request.headers.get("Sec-Purpose", "") + request.headers.get("Purpose", "")).lower():
        return False
    return stats.record_article_view(article_id, request.remote_addr or "", request.headers.get("User-Agent", ""), is_admin=current_user.is_authenticated)


@bp.route("/stats/ping", methods=["POST"])
@csrf.exempt  # 只更新“最近活动时间”，不改任何内容；没有登录态、没有可被跨站利用的副作用
def stats_ping():
    """页面打开期间每分钟一次的心跳：保持“在线”状态，并返回最新数字供页脚刷新。"""
    if not current_app.config["STATS_PUBLIC"] or request.headers.get("Sec-Fetch-Site") == "cross-site":
        return "", 204
    stats.record(request.remote_addr or "", request.headers.get("User-Agent", ""), page_view=False, is_admin=current_user.is_authenticated)
    data = stats.snapshot()
    response = jsonify(data or {})
    response.headers["Cache-Control"] = "no-store"
    return response
