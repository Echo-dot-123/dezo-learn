from __future__ import annotations

import re
from urllib.parse import urlsplit

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.admin import bp
from app.admin.forms import ArticleForm, CategoryForm, EmptyForm, LinkForm
from app.extensions import db
from app.models import Article, Category, FriendLink, ImportJob
from app.models.content import STATUS_DRAFT, STATUS_PUBLISHED
from app.models.imports import JOB_FAILED, JOB_PROCESSING, JOB_QUEUED
from app.models.storage import KIND_IMAGE
from app.services import categories as categories_service
from app.services import publishing, queries, tags as tags_service
from app.services.publishing import ArticleError, EditConflict
from app.services.tags import TagError
from app.services.rendering import extract_toc, render_markdown


def _get_article(article_id: int) -> Article:
    article = db.session.get(Article, article_id)
    if article is None:
        abort(404)
    return article


def _category_choices() -> list[tuple[int, str]]:
    return categories_service.choices(include_uncategorized=True)


def _import_locked(article: Article) -> bool:
    job = article.import_job
    return job is not None and job.status in (JOB_QUEUED, JOB_PROCESSING)


# ---------------- 概览 ----------------
@bp.route("/")
def dashboard():
    def count(*conditions):
        return db.session.scalar(select(func.count(Article.id)).where(*conditions)) or 0

    stats = {
        "published": count(Article.status == STATUS_PUBLISHED),
        "drafts": count(Article.status == STATUS_DRAFT),
        "importing": db.session.scalar(
            select(func.count(ImportJob.id)).where(ImportJob.status.in_([JOB_QUEUED, JOB_PROCESSING]))
        ),
        "failed": db.session.scalar(select(func.count(ImportJob.id)).where(ImportJob.status == JOB_FAILED)),
    }
    recent = db.session.scalars(select(Article).order_by(Article.updated_at.desc()).limit(8)).all()
    from app.services import stats as stats_service

    return render_template(
        "admin/dashboard.html", stats=stats, recent=recent,
        visit_stats=stats_service.snapshot(use_cache=False), visit_days=_safe_recent_days(),
    )


def _safe_recent_days():
    from app.services import stats as stats_service

    try:
        return stats_service.recent_days(7)
    except Exception:  # noqa: BLE001 统计表出问题时概览页仍要能打开
        return []


# ---------------- 文章列表 ----------------
@bp.route("/articles")
def articles():
    status = request.args.get("status", "")
    q = (request.args.get("q") or "").strip()[:100]
    query = select(Article)
    if status in (STATUS_DRAFT, STATUS_PUBLISHED):
        query = query.where(Article.status == status)
    elif status == "failed":
        query = query.join(ImportJob, ImportJob.article_id == Article.id).where(ImportJob.status == JOB_FAILED)
    elif status == "importing":
        query = query.join(ImportJob, ImportJob.article_id == Article.id).where(
            ImportJob.status.in_([JOB_QUEUED, JOB_PROCESSING])
        )
    if q:
        query = query.where(Article.title.contains(q, autoescape=True))
    query = query.order_by(Article.updated_at.desc(), Article.id.desc())
    result = queries.paginate(query, queries.parse_page(request.args.get("page")), 20)
    cat_paths = {i: n.path for i, n in categories_service.load_tree()[1].items()}
    return render_template("admin/articles.html", result=result, status=status, q=q, form=EmptyForm(), cat_paths=cat_paths)


# ---------------- 新建 / 编辑 ----------------
@bp.route("/articles/new", methods=["GET", "POST"])
def article_new():
    form = ArticleForm()
    form.category_id.choices = _category_choices()
    if form.validate_on_submit():
        try:
            tag_names = tags_service.parse_tags(form.tags.data)
            article = publishing.create_draft(
                form.title.data,
                category_id=form.category_id.data or None,
                slug=(form.slug.data or "").strip() or None,
                summary=form.summary.data or "",
                body_markdown=form.body_markdown.data or "",
            )
            tags_service.set_article_tags(article, tag_names)
            db.session.commit()
        except (ArticleError, TagError) as exc:
            db.session.rollback()
            flash(str(exc), "error")
        else:
            flash("草稿已创建。", "success")
            return redirect(url_for("admin.article_edit", article_id=article.id))
    return render_template("admin/edit.html", form=form, article=None, images=[], job=None, locked=False,
                           tag_suggestions=tags_service.all_tag_names())


@bp.route("/articles/<int:article_id>/edit", methods=["GET", "POST"])
def article_edit(article_id: int):
    article = _get_article(article_id)
    form = ArticleForm(obj=article if request.method == "GET" else None)
    form.category_id.choices = _category_choices()
    locked = _import_locked(article)
    if request.method == "GET":
        form.category_id.data = article.category_id or 0
        form.version.data = article.version
        form.tags.data = tags_service.tags_text(article)
    elif form.validate_on_submit():
        if locked:
            flash("文件正在导入，完成后才能编辑。", "error")
        else:
            try:
                tag_names = tags_service.parse_tags(form.tags.data)
                publishing.update_article(
                    article,
                    title=form.title.data,
                    summary=form.summary.data or "",
                    body_markdown=form.body_markdown.data or "",
                    category_id=form.category_id.data or None,
                    version=form.version.data or 0,
                    slug=form.slug.data,
                )
                tags_service.set_article_tags(article, tag_names)
                db.session.commit()
            except EditConflict as exc:
                db.session.rollback()
                flash(str(exc), "error")
            except (ArticleError, TagError) as exc:
                db.session.rollback()
                flash(str(exc), "error")
            else:
                flash("已保存。", "success")
                return redirect(url_for("admin.article_edit", article_id=article.id))
        db.session.rollback()
        article = _get_article(article_id)  # 重新读取，避免展示被回滚的对象状态
    images = [f for f in article.files if f.kind == KIND_IMAGE]
    return render_template(
        "admin/edit.html",
        form=form,
        article=article,
        images=images,
        job=article.import_job,
        locked=locked,
        action_form=EmptyForm(),
        tag_suggestions=tags_service.all_tag_names(),
    )


@bp.route("/articles/<int:article_id>/preview")
def article_preview(article_id: int):
    article = _get_article(article_id)
    html = render_markdown(article.body_markdown)
    return render_template(
        "public/article.html",
        article=article,
        preview_html=html,
        toc=extract_toc(html),
        preview=True,
        cat_node=categories_service.node_for(article.category_id),
    )


@bp.route("/preview", methods=["POST"])
def preview_fragment():
    """编辑器实时预览：复用正式渲染与清理流程。"""
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("markdown", ""))
    if len(text) > current_app.config["MAX_BODY_CHARS"]:
        return jsonify({"ok": False, "error": "正文过长，无法预览。"}), 413
    return jsonify({"ok": True, "html": render_markdown(text)})


# ---------------- 状态操作（全部 POST） ----------------
@bp.route("/articles/<int:article_id>/publish", methods=["POST"])
def article_publish(article_id: int):
    article = _get_article(article_id)
    try:
        publishing.publish(article)
        db.session.commit()
    except ArticleError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        flash("已发布，读者现在可以访问。", "success")
    return redirect(request.form.get("next_page") if _safe_admin_next(request.form.get("next_page")) else url_for("admin.article_edit", article_id=article_id))


@bp.route("/articles/<int:article_id>/unpublish", methods=["POST"])
def article_unpublish(article_id: int):
    article = _get_article(article_id)
    try:
        publishing.unpublish(article)
        db.session.commit()
    except ArticleError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        flash("已取消发布，公开地址将返回 404。", "success")
    return redirect(request.form.get("next_page") if _safe_admin_next(request.form.get("next_page")) else url_for("admin.article_edit", article_id=article_id))


def _safe_admin_next(target: str | None) -> bool:
    return bool(target) and target.startswith("/admin/") and "//" not in target and "\\" not in target


@bp.route("/articles/<int:article_id>/delete", methods=["GET", "POST"])
def article_delete(article_id: int):
    """GET 显示确认页（只读）；POST 且勾选确认后才真正删除。"""
    article = _get_article(article_id)
    form = EmptyForm()
    if request.method == "POST":
        if not form.validate_on_submit():
            abort(400)
        if request.form.get("confirm_delete") != "yes":
            flash("请勾选确认框后再删除。", "error")
        else:
            title = article.title
            publishing.delete_article(article)
            flash(f"已删除「{title}」。", "success")
            return redirect(url_for("admin.articles"))
    return render_template("admin/delete_confirm.html", article=article, form=form)


# ---------------- 分类（多级） ----------------
def _int_field(name: str, default: int = 0) -> int:
    try:
        return int((request.form.get(name) or "").strip() or default)
    except ValueError:
        return default


def _sort_value() -> int:
    return max(-9999, min(9999, _int_field("sort_order", 0)))


@bp.route("/categories", methods=["GET", "POST"])
def categories():
    form = CategoryForm()
    if form.validate_on_submit():
        try:
            categories_service.create(
                form.name.data, _int_field("parent_id") or None, form.slug.data, _sort_value()
            )
            db.session.commit()
        except categories_service.CategoryError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        except IntegrityError:
            db.session.rollback()
            flash("保存失败：地址标识冲突，请更换后重试。", "error")
        else:
            flash("分类已添加。", "success")
            return redirect(url_for("admin.categories"))
    roots, nodes = categories_service.load_tree()
    counts = dict(
        db.session.execute(
            select(Article.category_id, func.count(Article.id)).where(Article.category_id.is_not(None)).group_by(Article.category_id)
        ).all()
    )
    return render_template(
        "admin/categories.html",
        form=form,
        rows=categories_service.flatten(roots),
        counts=counts,
        parent_choices=categories_service.choices(),
        choices_for=lambda cid: categories_service.choices(exclude_subtree_of=cid),
        max_depth=categories_service.MAX_DEPTH,
        action_form=EmptyForm(),
    )


@bp.route("/categories/<int:category_id>/update", methods=["POST"])
def category_update(category_id: int):
    """重命名、移动到别的上级分类、调整同级排序。"""
    category = db.session.get(Category, category_id) or abort(404)
    try:
        categories_service.update(category, request.form.get("name", ""), _int_field("parent_id") or None, _sort_value())
        db.session.commit()
    except categories_service.CategoryError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        flash("分类已保存。", "success")
    return redirect(url_for("admin.categories"))


@bp.route("/categories/<int:category_id>/delete", methods=["POST"])
def category_delete(category_id: int):
    category = db.session.get(Category, category_id) or abort(404)
    try:
        categories_service.delete(category)
        db.session.commit()
    except categories_service.CategoryError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        flash("分类已删除。", "success")
    return redirect(url_for("admin.categories"))


# ---------------- 友情链接（页脚） ----------------
# 没写协议时，只有“像域名”的输入（example.com、a.cn:8080/x）才补 https://；javascript:alert(1) 这类一律拒绝
_BARE_DOMAIN_RE = re.compile(r"^[\w-]+(\.[\w-]+)+(:\d{1,5})?([/?#].*)?$")


def _clean_link_url(raw: str) -> str | None:
    """只接受 http(s) 网址；返回规范化后的地址，不合法返回 None。"""
    url = (raw or "").strip()
    if not url or any(ord(ch) < 0x21 for ch in url) or "\\" in url:
        return None
    if "://" not in url:
        if not _BARE_DOMAIN_RE.match(url):
            return None
        url = "https://" + url
    try:
        parts = urlsplit(url)
        _ = parts.port  # 端口不是数字或超出范围时抛 ValueError
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return None
    return url


@bp.route("/links", methods=["GET", "POST"])
def links():
    form = LinkForm()
    if form.validate_on_submit():
        url = _clean_link_url(form.url.data)
        if url is None:
            flash("网址不正确：只支持 http:// 或 https:// 开头的地址。", "error")
        else:
            db.session.add(FriendLink(title=form.title.data.strip(), url=url, sort_order=form.sort_order.data or 0))
            db.session.commit()
            flash("友情链接已添加。", "success")
            return redirect(url_for("admin.links"))
    items = db.session.scalars(select(FriendLink).order_by(FriendLink.sort_order, FriendLink.id)).all()
    return render_template("admin/links.html", form=form, items=items, action_form=EmptyForm())


@bp.route("/links/<int:link_id>/update", methods=["POST"])
def link_update(link_id: int):
    item = db.session.get(FriendLink, link_id) or abort(404)
    form = LinkForm()
    url = _clean_link_url(form.url.data) if form.validate_on_submit() else None
    if url is None or not (form.title.data or "").strip():
        flash("保存失败：名称不能为空，网址只支持 http:// 或 https://。", "error")
    else:
        item.title, item.url, item.sort_order = form.title.data.strip(), url, form.sort_order.data or 0
        db.session.commit()
        flash("已保存。", "success")
    return redirect(url_for("admin.links"))


@bp.route("/links/<int:link_id>/delete", methods=["POST"])
def link_delete(link_id: int):
    item = db.session.get(FriendLink, link_id) or abort(404)
    EmptyForm().validate_on_submit() or abort(400)
    db.session.delete(item)
    db.session.commit()
    flash("已删除。", "success")
    return redirect(url_for("admin.links"))
