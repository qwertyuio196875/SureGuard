"""候选产品与理赔列表查询的覆盖索引，并删除被最左前缀覆盖的旧理赔索引。

Revision ID: 0002_query_indexes
Revises: 0001_baseline
"""
from alembic import op

revision = "0002_query_indexes"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 服务 ClaimRepository.list_by_user 的 user_id 过滤与 submitted_at DESC, id ASC 排序
    op.execute(
        "CREATE INDEX idx_claims_user_submitted "
        "ON claims (user_id, submitted_at DESC, id ASC)"
    )
    # 服务 ProductRepository.find_candidates 的在售筛选与险种内最低保费排序（窗口函数可免排序）
    op.execute(
        "CREATE INDEX idx_products_active_candidates "
        "ON products (category, min_premium ASC NULLS LAST, id ASC) "
        "WHERE status = 'active'"
    )
    op.drop_index("idx_claims_user", table_name="claims")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_products_active_candidates")
    op.execute("DROP INDEX IF EXISTS idx_claims_user_submitted")
    op.execute("CREATE INDEX IF NOT EXISTS idx_claims_user ON claims (user_id)")
