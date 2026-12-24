from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db


class VisitorDay(db.Model):
    """某位访客在某一天的访问记录。

    访客只用“哈希”表示：HMAC(SECRET_KEY, 日期|IP|浏览器信息)，每天不同，不保存真实 IP，也无法还原；
    同一访客不同日期的记录之间无法关联。
    """

    __tablename__ = "visitor_days"
    __table_args__ = (
        UniqueConstraint("day", "visitor_hash", name="uq_visitor_days_day_hash"),
        Index("ix_visitor_days_last_seen", "last_seen"),
        {"mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, nullable=False)  # 站点本地日期（Asia/Shanghai）
    visitor_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    first_seen: Mapped[datetime] = mapped_column(DateTime, nullable=False)  # UTC
    last_seen: Mapped[datetime] = mapped_column(DateTime, nullable=False)  # UTC
    visits: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # 次数：间隔超过 30 分钟再来算新的一次
    page_views: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class DailyStat(db.Model):
    """已归档的每日汇总（`flask stats-prune` 把较早的 visitor_days 汇总到这里并删除明细）。"""

    __tablename__ = "daily_stats"
    __table_args__ = ({"mysql_charset": "utf8mb4"},)

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    visitors: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    visits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_views: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ArticleVisitor(db.Model):
    """某位访客某天看过某篇文章（只存当天哈希，用于“同一访客同一天同一篇只计一次阅读”）。"""

    __tablename__ = "article_visitors"
    __table_args__ = (
        UniqueConstraint("article_id", "day", "visitor_hash", name="uq_article_visitors"),
        Index("ix_article_visitors_day", "day"),
        {"mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(Integer, nullable=False)  # 不设外键：文章删除后由 stats-prune 清理，写入也更轻
    day: Mapped[date] = mapped_column(Date, nullable=False)
    visitor_hash: Mapped[str] = mapped_column(String(64), nullable=False)
