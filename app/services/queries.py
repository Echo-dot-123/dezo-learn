"""公众页面使用的查询。所有查询只涉及 published 文章。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import case, func, select
from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models import Article, Category, article_tags
from app.models.content import STATUS_PUBLISHED

MAX_QUERY_LENGTH = 100
MAX_TERMS = 5
MAX_TERM_LENGTH = 50
MAX_PER_PAGE = 50


@dataclass
class Page:
    items: list
    page: int
    per_page: int
    total: int

    @property
    def pages(self) -> int:
        return max(1, (self.total + self.per_page - 1) // self.per_page)

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.pages


def parse_page(raw, default: int = 1) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(1, min(value, 100000))


def normalize_query(raw: str | None) -> tuple[str, list[str]]:
    """返回（用于回显的关键词, 去重后的检索词列表）。限制长度与词数。"""
    text = re.sub(r"\s+", " ", (raw or "").strip())[:MAX_QUERY_LENGTH]
    terms: list[str] = []
    for term in text.split(" "):
        term = term[:MAX_TERM_LENGTH]
        if term and term.lower() not in [t.lower() for t in terms]:
            terms.append(term)
    return text, terms[:MAX_TERMS]


def published_query():
    return select(Article).where(Article.status == STATUS_PUBLISHED).options(selectinload(Article.tags))


def paginate(query, page: int, per_page: int) -> Page:
    per_page = max(1, min(per_page, MAX_PER_PAGE))
    total = db.session.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    items = db.session.scalars(query.limit(per_page).offset((page - 1) * per_page)).all()
    return Page(items=list(items), page=page, per_page=per_page, total=total)


def list_published(page: int, per_page: int, category_ids: list[int] | None = None) -> Page:
    """category_ids：分类自身及全部下级分类的 id（为 None 表示不按分类过滤）。"""
    query = published_query()
    if category_ids is not None:
        query = query.where(Article.category_id.in_(category_ids))
    query = query.order_by(Article.published_at.desc(), Article.id.desc())
    return paginate(query, page, per_page)


def list_by_tag(tag_id: int, page: int, per_page: int) -> Page:
    query = (
        published_query()
        .join(article_tags, article_tags.c.article_id == Article.id)
        .where(article_tags.c.tag_id == tag_id)
        .order_by(Article.published_at.desc(), Article.id.desc())
    )
    return paginate(query, page, per_page)


def count_published() -> int:
    return db.session.scalar(select(func.count(Article.id)).where(Article.status == STATUS_PUBLISHED)) or 0


def latest_published(limit: int = 8) -> list:
    return list(db.session.scalars(published_query().order_by(Article.published_at.desc(), Article.id.desc()).limit(limit)))


def hot_published(limit: int = 8) -> list:
    """按阅读数（人气）从高到低；还没有任何阅读的文章不进榜。"""
    return list(db.session.scalars(
        published_query().where(Article.view_count > 0)
        .order_by(Article.view_count.desc(), Article.published_at.desc(), Article.id.desc()).limit(limit)
    ))


def search_published(terms: list[str], page: int, per_page: int, category_ids: list[int] | None = None) -> Page:
    """参数化 LIKE 搜索标题、摘要、正文 Markdown；多个词为 AND 关系。"""
    query = published_query()
    if category_ids is not None:
        query = query.where(Article.category_id.in_(category_ids))
    title_hits = []
    for term in terms:
        # autoescape=True 会转义 % _ 与转义符本身，用户输入不会被当作通配符。
        query = query.where(
            Article.title.contains(term, autoescape=True)
            | Article.summary.contains(term, autoescape=True)
            | Article.body_markdown.contains(term, autoescape=True)
        )
        title_hits.append(case((Article.title.contains(term, autoescape=True), 1), else_=0))
    if title_hits:
        score = title_hits[0]
        for extra in title_hits[1:]:
            score = score + extra
        query = query.order_by(score.desc())
    query = query.order_by(Article.published_at.desc(), Article.id.desc())
    return paginate(query, page, per_page)


def excerpt(markdown_text: str, terms: list[str], width: int = 80) -> str:
    """围绕第一个命中词截取纯文本片段；无命中返回空串。"""
    from app.services.rendering import html_to_text, render_markdown

    text = html_to_text(render_markdown(markdown_text))
    lowered = text.lower()
    for term in terms:
        position = lowered.find(term.lower())
        if position >= 0:
            start = max(0, position - width // 2)
            end = min(len(text), position + len(term) + width)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(text) else ""
            return f"{prefix}{text[start:end]}{suffix}"
    return ""
