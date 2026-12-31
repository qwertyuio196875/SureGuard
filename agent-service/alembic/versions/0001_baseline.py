"""业务基线结构与演示数据（复用 deploy/postgres/init 下的 3 个 SQL）

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-31
"""
from pathlib import Path

from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

# 与 deploy/postgres/init 保持单一事实源，按文件顺序执行
_INIT_SQL_DIR = Path(__file__).resolve().parents[3] / "deploy" / "postgres" / "init"
_SQL_FILES = (
    "01-init-biz-schema.sql",
    "02-init-agent-schema.sql",
    "03-handoff-tickets.sql",
)

# 显式列出 baseline 创建的全部 18 张表，子表在前，避免 CASCADE 误删 checkpoints* 等表
_BASELINE_TABLES = (
    "handoff_tickets",
    "parent_chunks",
    "chat_threads",
    "insurance_plan_items",
    "insurance_plans",
    "policies",
    "claims",
    "orders",
    "premium_quotes",
    "rate_table_items",
    "rate_plans",
    "rate_table_files",
    "product_pricing_bindings",
    "product_pricing_schemas",
    "insurer_api_adapters",
    "products",
    "users",
    "app_metadata",
)


def upgrade() -> None:
    conn = op.get_bind()
    for filename in _SQL_FILES:
        conn.exec_driver_sql((_INIT_SQL_DIR / filename).read_text(encoding="utf-8"))


def downgrade() -> None:
    conn = op.get_bind()
    for table in _BASELINE_TABLES:
        conn.exec_driver_sql(f'DROP TABLE IF EXISTS "{table}" CASCADE')
