"""分类改为多级：新增 parent_id、sort_order；名称不再全局唯一。

对现有数据安全：
- 现有分类全部变成一级分类（parent_id 为空），文章与分类的关系不变；
- 只放宽约束（删除 name 唯一索引），不会因为现有数据而失败；
- 新增列都有默认值。

降级说明：downgrade 会重新要求名称全局唯一，如果已存在同名的不同层级分类，降级会失败，
这是有意的（避免静默丢数据）；回滚请优先使用升级前的数据库备份。

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("categories", schema=None) as batch_op:
        batch_op.add_column(sa.Column("parent_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"))
        batch_op.create_index("ix_categories_parent_id_name", ["parent_id", "name"], unique=False)
        batch_op.create_foreign_key(
            op.f("fk_categories_parent_id_categories"), "categories", ["parent_id"], ["id"], ondelete="RESTRICT"
        )
        batch_op.drop_constraint("uq_categories_name", type_="unique")


def downgrade():
    with op.batch_alter_table("categories", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("fk_categories_parent_id_categories"), type_="foreignkey")
        batch_op.drop_index("ix_categories_parent_id_name")
        batch_op.drop_column("sort_order")
        batch_op.drop_column("parent_id")
        batch_op.create_unique_constraint("uq_categories_name", ["name"])
