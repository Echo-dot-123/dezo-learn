"""访问统计：visitor_days（访客当日明细，只存哈希）与 daily_stats（归档汇总）。

只新增两张表，不改动已有表；降级即删除这两张表（统计数据会丢失，其他数据不受影响）。
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "visitor_days",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("visitor_hash", sa.String(length=64), nullable=False),
        sa.Column("first_seen", sa.DateTime(), nullable=False),
        sa.Column("last_seen", sa.DateTime(), nullable=False),
        sa.Column("visits", sa.Integer(), nullable=False),
        sa.Column("page_views", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("day", "visitor_hash", name="uq_visitor_days_day_hash"),
        mysql_charset="utf8mb4",
    )
    op.create_index("ix_visitor_days_last_seen", "visitor_days", ["last_seen"], unique=False)
    op.create_table(
        "daily_stats",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("visitors", sa.Integer(), nullable=False),
        sa.Column("visits", sa.Integer(), nullable=False),
        sa.Column("page_views", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("day"),
        mysql_charset="utf8mb4",
    )


def downgrade():
    op.drop_table("daily_stats")
    op.drop_index("ix_visitor_days_last_seen", table_name="visitor_days")
    op.drop_table("visitor_days")
