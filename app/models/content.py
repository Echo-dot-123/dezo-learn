from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Table, Text
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.utils import utcnow

# MySQL 使用 MEDIUMTEXT（最大 16 MB），其他方言退化为 TEXT。
LongText = Text().with_variant(MEDIUMTEXT(), "mysql")

STATUS_DRAFT = "draft"
STATUS_PUBLISHED = "published"


class Category(db.Model):
    """分类，支持任意多级：通过 parent_id 自引用。名称由管理员随意取，同一父分类下不重名即可。"""

    __tablename__ = "categories"
    __table_args__ = (
        Index("ix_categories_parent_id_name", "parent_id", "name"),
        {"mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 名称不再全局唯一（"索引"可以同时出现在 MySQL 和 Oracle 之下）；同一父分类下的唯一性由应用保证。
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT"), nullable=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    articles = relationship("Article", back_populates="category")
    parent = relationship("Category", remote_side=[id], back_populates="children")
    children = relationship("Category", back_populates="parent", order_by="Category.sort_order, Category.name")


# 文章 ↔ 标签（多对多）。文章或标签被删除时，关联行由数据库级联清理。
article_tags = Table(
    "article_tags",
    db.metadata,
    Column("article_id", Integer, ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
    Index("ix_article_tags_tag_id", "tag_id"),
    mysql_charset="utf8mb4",
)


class Tag(db.Model):
    """文章标签。名称不区分大小写、全站唯一（数据库排序规则 utf8mb4_0900_ai_ci 保证）。"""

    __tablename__ = "tags"
    __table_args__ = ({"mysql_charset": "utf8mb4"},)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    articles = relationship("Article", secondary=article_tags, back_populates="tags")


class Article(db.Model):
    __tablename__ = "articles"
    __table_args__ = (
        CheckConstraint("status in ('draft','published')", name="status_valid"),
        Index("ix_articles_status_published_at", "status", "published_at"),
        Index("ix_articles_category_id_status", "category_id", "status"),
        {"mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    # body_markdown 是权威源；body_html 是经过清理的渲染缓存，每次保存/发布都会重建。
    body_markdown: Mapped[str] = mapped_column(LongText, nullable=False, default="")
    body_html: Mapped[str] = mapped_column(LongText, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_DRAFT)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 乐观锁：每次 UPDATE 自动 +1；编辑表单携带读取时的版本号，避免两个页面互相覆盖。
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 阅读数（人气）：每位访客每天对同一篇文章只计一次；只用原生 SQL 自增，不改变 version / updated_at。
    view_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    category = relationship("Category", back_populates="articles")
    tags = relationship("Tag", secondary=article_tags, back_populates="articles", order_by="Tag.name")
    files = relationship("StoredFile", back_populates="article", cascade="all, delete-orphan", passive_deletes=True)
    import_job = relationship(
        "ImportJob", back_populates="article", uselist=False, cascade="all, delete-orphan", passive_deletes=True
    )

    __mapper_args__ = {"version_id_col": version}

    @property
    def is_published(self) -> bool:
        return self.status == STATUS_PUBLISHED
