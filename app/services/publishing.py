"""文章写入、发布状态转换与删除。所有状态变更与内容写入在同一事务内完成。"""
from __future__ import annotations

import logging

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import db
from app.models import Article, StoredFile
from app.models.content import STATUS_DRAFT, STATUS_PUBLISHED
from app.models.imports import JOB_PROCESSING, JOB_QUEUED, JOB_SUCCEEDED
from app.services.rendering import make_summary, render_markdown
from app.utils import is_valid_slug, slugify, utcnow

log = logging.getLogger(__name__)

TITLE_MAX = 200
SUMMARY_MAX = 500


class ArticleError(Exception):
    """可直接展示给管理员的业务错误。"""


class EditConflict(ArticleError):
    pass


def unique_slug(base: str, exclude_id: int | None = None) -> str:
    candidate = slugify(base)
    suffix = 1
    root = candidate
    while True:
        query = select(Article.id).where(Article.slug == candidate)
        existing = db.session.scalar(query)
        if existing is None or existing == exclude_id:
            return candidate
        suffix += 1
        candidate = f"{root}-{suffix}"[:120]


def create_draft(title: str, *, category_id: int | None = None, slug: str | None = None,
                 summary: str = "", body_markdown: str = "") -> Article:
    title = (title or "").strip()
    if not title:
        raise ArticleError("标题不能为空。")
    if len(title) > TITLE_MAX:
        raise ArticleError(f"标题不能超过 {TITLE_MAX} 个字符。")
    _check_body_size(body_markdown)
    if slug:
        slug = slug.strip().lower()
        if not is_valid_slug(slug):
            raise ArticleError("地址标识只能包含小写字母、数字和连字符。")
        if db.session.scalar(select(Article.id).where(Article.slug == slug)):
            raise ArticleError("该地址标识已被使用。")
    else:
        slug = unique_slug(title)
    article = Article(
        slug=slug,
        title=title,
        summary=(summary or "").strip()[:SUMMARY_MAX],
        body_markdown=body_markdown or "",
        body_html=render_markdown(body_markdown or ""),
        status=STATUS_DRAFT,
        category_id=category_id or None,
    )
    if not article.summary and body_markdown:
        article.summary = make_summary(body_markdown)
    db.session.add(article)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise ArticleError("保存失败：地址标识冲突，请更换后重试。") from None
    return article


def _check_body_size(body: str) -> None:
    limit = current_app.config["MAX_BODY_CHARS"]
    if len(body or "") > limit:
        raise ArticleError(f"正文过长（上限 {limit} 个字符）。")


def update_article(article: Article, *, title: str, summary: str, body_markdown: str,
                   category_id: int | None, version: int, slug: str | None = None) -> None:
    """保存编辑。version 为表单读取时的版本号，不匹配说明别处已修改。"""
    if article.version != version:
        raise EditConflict("这篇文章已在其他页面被修改。请复制你的改动，刷新后重新编辑，以免覆盖对方内容。")
    title = (title or "").strip()
    if not title:
        raise ArticleError("标题不能为空。")
    if len(title) > TITLE_MAX:
        raise ArticleError(f"标题不能超过 {TITLE_MAX} 个字符。")
    _check_body_size(body_markdown)
    if slug is not None and article.published_at is None:
        slug = slug.strip().lower()
        if slug and slug != article.slug:  # 留空表示保持当前地址标识
            if not is_valid_slug(slug):
                raise ArticleError("地址标识只能包含小写字母、数字和连字符。")
            if db.session.scalar(select(Article.id).where(Article.slug == slug, Article.id != article.id)):
                raise ArticleError("该地址标识已被使用。")
            article.slug = slug
    article.title = title
    article.body_markdown = body_markdown or ""
    article.body_html = render_markdown(article.body_markdown)
    summary = (summary or "").strip()
    article.summary = summary[:SUMMARY_MAX] if summary else make_summary(article.body_markdown)
    article.category_id = category_id or None
    article.updated_at = utcnow()
    try:
        db.session.flush()
    except StaleDataError:
        db.session.rollback()
        raise EditConflict("这篇文章刚刚被修改，请刷新后重新编辑。") from None
    except IntegrityError:
        db.session.rollback()
        raise ArticleError("保存失败：数据冲突，请检查地址标识。") from None


def publish(article: Article) -> None:
    job = article.import_job
    if job is not None and job.status in (JOB_QUEUED, JOB_PROCESSING):
        raise ArticleError("文件仍在导入中，导入完成后才能发布。")
    if job is not None and job.status != JOB_SUCCEEDED:
        raise ArticleError("导入失败的草稿不能发布。请重新导入，或删除后重新上传。")
    if not (article.title or "").strip():
        raise ArticleError("标题不能为空。")
    if not (article.body_markdown or "").strip():
        raise ArticleError("正文为空，不能发布。")
    article.body_html = render_markdown(article.body_markdown)
    article.status = STATUS_PUBLISHED
    article.published_at = utcnow()
    _flush_checked()


def unpublish(article: Article) -> None:
    article.status = STATUS_DRAFT
    _flush_checked()


def _flush_checked() -> None:
    try:
        db.session.flush()
    except StaleDataError:
        db.session.rollback()
        raise EditConflict("这篇文章刚刚被修改，请刷新后重试。") from None


def delete_article(article: Article) -> None:
    """先在事务中删除数据库记录，提交成功后再删除磁盘文件，避免出现“记录在、文件没了”。"""
    storage = current_app.extensions["storage"]
    keys = [f.storage_key for f in db.session.scalars(select(StoredFile).where(StoredFile.article_id == article.id))]
    db.session.delete(article)
    db.session.flush()
    from app.services import tags as tags_service  # 文章删除后，不再被任何文章使用的标签一并清理（避免编辑页候选里留下“幽灵标签”）

    tags_service.remove_orphans()
    db.session.commit()
    failed = storage.delete_many(keys)
    if failed:
        log.warning("删除文章后有 %d 个文件未能从磁盘清除", len(failed))
