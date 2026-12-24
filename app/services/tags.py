"""文章标签：解析输入、保存、清理孤立标签、前台查询（标签云、同标签文章）。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import delete, func, select

from app.extensions import db
from app.models import Article, Tag, article_tags
from app.models.content import STATUS_PUBLISHED

TAG_MAX_LENGTH = 30
MAX_TAGS_PER_ARTICLE = 10
# 输入时可用 英文逗号、中文逗号、顿号、分号、换行 分隔
_SPLIT_RE = re.compile(r"[,，、;；\n\r]+")
_BAD_CHARS_RE = re.compile(r"[\x00-\x1f\x7f<>\"'`\\/]")


class TagError(Exception):
    """可直接展示给管理员的标签错误。"""


def parse_tags(raw: str | None) -> list[str]:
    """把“a, b，c”解析成去重（不区分大小写）、保持输入顺序的标签名列表；不合法时抛 TagError。"""
    names: list[str] = []
    seen: set[str] = set()
    for part in _SPLIT_RE.split(raw or ""):
        name = re.sub(r"\s+", " ", part).strip()
        if not name:
            continue
        if len(name) > TAG_MAX_LENGTH:
            raise TagError(f"标签「{name[:12]}…」太长，每个标签最多 {TAG_MAX_LENGTH} 个字。")
        if _BAD_CHARS_RE.search(name):
            raise TagError(f"标签「{name}」含有不能使用的字符（引号、尖括号、斜杠等）。")
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            names.append(name)
    if len(names) > MAX_TAGS_PER_ARTICLE:
        raise TagError(f"每篇文章最多 {MAX_TAGS_PER_ARTICLE} 个标签，现在有 {len(names)} 个。")
    return names


def set_article_tags(article: Article, names: list[str]) -> None:
    """把文章的标签设为 names（已有的复用，没有的新建），并清理不再使用的标签。"""
    wanted = []
    for name in names:
        tag = db.session.scalar(select(Tag).where(Tag.name == name))  # 排序规则不区分大小写
        if tag is None:
            tag = Tag(name=name)
            db.session.add(tag)
            db.session.flush()
        wanted.append(tag)
    article.tags = wanted
    db.session.flush()
    remove_orphans()


def remove_orphans() -> int:
    """删除没有任何文章使用的标签。"""
    used = select(article_tags.c.tag_id)
    result = db.session.execute(delete(Tag).where(Tag.id.not_in(used)))
    return result.rowcount or 0


def tags_text(article: Article | None) -> str:
    return ", ".join(t.name for t in (article.tags if article else []))


def all_tag_names() -> list[str]:
    """编辑页的候选提示。"""
    return list(db.session.scalars(select(Tag.name).order_by(Tag.name)))


@dataclass
class CloudTag:
    id: int
    name: str
    count: int
    size: int  # 1~5，用于标签云字号


def cloud(limit: int = 40) -> list[CloudTag]:
    """只统计已发布文章的标签，按文章数降序取前 limit 个，再按名称排序展示。"""
    rows = db.session.execute(
        select(Tag.id, Tag.name, func.count(Article.id))
        .join(article_tags, article_tags.c.tag_id == Tag.id)
        .join(Article, Article.id == article_tags.c.article_id)
        .where(Article.status == STATUS_PUBLISHED)
        .group_by(Tag.id, Tag.name)
        .order_by(func.count(Article.id).desc(), Tag.name)
        .limit(limit)
    ).all()
    if not rows:
        return []
    top = max(r[2] for r in rows)
    low = min(r[2] for r in rows)
    span = max(1, top - low)
    items = [CloudTag(id=r[0], name=r[1], count=r[2], size=1 + round(4 * (r[2] - low) / span)) for r in rows]
    return sorted(items, key=lambda t: t.name.casefold())


def for_categories(category_ids: list[int], limit: int = 12) -> list[CloudTag]:
    """这些分类（含下级）里已发布文章用到的标签，按文章数降序，再按名称。size 固定为 3（不用于字号）。"""
    if not category_ids:
        return []
    rows = db.session.execute(
        select(Tag.id, Tag.name, func.count(Article.id))
        .join(article_tags, article_tags.c.tag_id == Tag.id)
        .join(Article, Article.id == article_tags.c.article_id)
        .where(Article.status == STATUS_PUBLISHED, Article.category_id.in_(category_ids))
        .group_by(Tag.id, Tag.name)
        .order_by(func.count(Article.id).desc(), Tag.name)
        .limit(limit)
    ).all()
    return [CloudTag(id=r[0], name=r[1], count=r[2], size=3) for r in rows]


def get_tag(tag_id: int) -> Tag | None:
    return db.session.get(Tag, tag_id)


def published_count(tag_id: int) -> int:
    return db.session.scalar(
        select(func.count(Article.id))
        .join(article_tags, article_tags.c.article_id == Article.id)
        .where(article_tags.c.tag_id == tag_id, Article.status == STATUS_PUBLISHED)
    ) or 0
