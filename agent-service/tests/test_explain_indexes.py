"""独立测试库 + 真实 Repository SQL 的 EXPLAIN 索引断言（spec L168）。

在现有测试 PG 实例上创建独立临时库、执行 Alembic upgrade head 并写入合成规模数据，
捕获真实 Repository 发出的 SQL 后执行 EXPLAIN (ANALYZE, BUFFERS)，
避免影响 db_session 的外层回滚测试库，也不手写简化 SQL 替代真实查询。
"""
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.infra.database import engine as test_engine
from app.modules.claims.repository import ClaimRepository
from app.modules.product.repository import ProductRepository

pytestmark = pytest.mark.integration

_EXPLAIN_DB = "explain_plan_test"
_EXPLAIN_USER_ID = 970_000_001
_PRODUCT_ID_BASE = 970_000_000
_CLAIM_USERS = 100
_CLAIM_PER_USER = 200
_CLAIM_ROWS = _CLAIM_USERS * _CLAIM_PER_USER
_PRODUCT_ROWS = 4_000


def _sync_admin_url() -> str:
    """从当前测试 PG 连接串推导同实例 postgres 管理库（psycopg 同步驱动）的 URL。"""
    from app.core.config import settings  # 延迟读取，拿到惰性容器刷新后的 DB_* 配置

    url = sa.make_url(settings.db.url)
    return url.set(
        drivername="postgresql+psycopg", database="postgres", query={"connect_timeout": "5"}
    ).render_as_string(hide_password=False)


def _admin_exec(sql: str) -> None:
    admin = sa.create_engine(
        _sync_admin_url(), isolation_level="AUTOCOMMIT", poolclass=sa.pool.NullPool
    )
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(sql)
    finally:
        admin.dispose()


def _alembic_config(url: str) -> Config:
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes["connection_url"] = url
    return cfg


def _explain_url() -> str:
    from app.core.config import settings  # 延迟读取，拿到惰性容器刷新后的 DB_* 配置

    url = sa.make_url(settings.db.url)
    return url.set(
        drivername="postgresql+psycopg", database=_EXPLAIN_DB
    ).render_as_string(hide_password=False)


@pytest.fixture
def explain_db_url(_db_runtime: None) -> Any:
    """创建独立临时库并执行 head 迁移，测试结束终止连接后删除。"""
    url = _explain_url()
    _admin_exec(
        f'SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = \'{_EXPLAIN_DB}\''
    )
    _admin_exec(f'DROP DATABASE IF EXISTS "{_EXPLAIN_DB}"')
    _admin_exec(f'CREATE DATABASE "{_EXPLAIN_DB}"')
    try:
        command.upgrade(_alembic_config(url), "head")
        yield url
    finally:
        _admin_exec(
            f'SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = \'{_EXPLAIN_DB}\''
        )
        _admin_exec(f'DROP DATABASE IF EXISTS "{_EXPLAIN_DB}"')


async def _seed_synthetic_scale(session: AsyncSession) -> None:
    """一次性集合 INSERT 写入合成规模数据并更新统计信息。"""
    await session.execute(
        text(
            "INSERT INTO users (id, username, email, password_hash) "
            "SELECT :uid + g - 1, 'explain-u-' || g, 'explain-u-' || g || '@test.local', 'pytest-only' "
            "FROM generate_series(1, :n) g"
        ),
        {"uid": _EXPLAIN_USER_ID, "n": _CLAIM_USERS},
    )
    await session.execute(
        text(
            "INSERT INTO claims (id, user_id, claim_number, claim_type, status, submitted_at) "
            "SELECT gen_random_uuid(), :uid + ((g - 1) / :per_user), 'EXPL-CLM-' || g, 'medical', "
            "'submitted', now() - (g * interval '1 minute') "
            "FROM generate_series(1, :rows) g"
        ),
        {"uid": _EXPLAIN_USER_ID, "per_user": _CLAIM_PER_USER, "rows": _CLAIM_ROWS},
    )
    await session.execute(
        text(
            "INSERT INTO products (id, name, clause_name, category, insurer, image_url, description, "
            "min_premium, status) "
            "SELECT :base + g, 'explain-p-' || g, 'explain-c-' || g, "
            "(ARRAY['medical', 'critical_illness', 'accident', 'life'])[1 + (g % 4)], "
            "'explain-insurer', '', '', (g % 500) + 10.00, 'active' "
            "FROM generate_series(1, :rows) g"
        ),
        {"base": _PRODUCT_ID_BASE, "rows": _PRODUCT_ROWS},
    )
    await session.commit()
    for table in ("users", "claims", "products"):
        await session.execute(text(f"ANALYZE {table}"))


@dataclass
class _ExecutedSql:
    """真实执行的 SQL 文本及其绑定参数。"""

    statement: str
    parameters: Any


class _CaptureRepositorySql:
    """在 before_cursor_execute 中记录真实 Repository 实际执行的 select 语句。"""

    def __init__(self) -> None:
        self.statements: list[_ExecutedSql] = []

    # SQLAlchemy before_cursor_execute 事件要求固定的 6 参数签名，不可缩减。
    def __call__(
        self,
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        lowered = statement.lower()
        if lowered.lstrip().startswith("select") and ("claims" in lowered or "products" in lowered):
            self.statements.append(_ExecutedSql(statement, parameters))


async def _capture_real_sql(url: str) -> tuple[_ExecutedSql, _ExecutedSql]:
    """运行两个真实 Repository 方法并取回它们实际执行的 SQL 与参数。"""
    async_url = sa.make_url(url).set(drivername="postgresql+asyncpg")
    async_engine = create_async_engine(async_url)
    capture = _CaptureRepositorySql()
    sa.event.listen(async_engine.sync_engine, "before_cursor_execute", capture)
    try:
        async with AsyncSession(async_engine) as session:
            await _seed_synthetic_scale(session)
            await ClaimRepository(session).list_by_user(_EXPLAIN_USER_ID)
            await ProductRepository(session).find_candidates(
                ["medical", "critical_illness", "accident", "life"], Decimal("3000"), 5
            )
    finally:
        await async_engine.dispose()
    claim_sql = next(item for item in capture.statements if "claims" in item.statement.lower())
    product_sql = next(item for item in capture.statements if "products" in item.statement.lower())
    return claim_sql, product_sql


async def _explain_plan(url: str, query: _ExecutedSql) -> str:
    async_url = sa.make_url(url).set(drivername="postgresql+asyncpg")
    engine = create_async_engine(async_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            result = await conn.exec_driver_sql(
                f"EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) {query.statement}",
                query.parameters,
            )
        return "\n".join(row[0] for row in result.all())
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_explain_uses_covering_indexes_on_real_repository_sql(explain_db_url: str) -> None:
    """真实 Repository SQL 在合成规模独立库上命中 head 迁移新增的两个覆盖索引。"""
    claim_sql, product_sql = await _capture_real_sql(explain_db_url)
    claim_plan = await _explain_plan(explain_db_url, claim_sql)
    product_plan = await _explain_plan(explain_db_url, product_sql)

    # 理赔列表：idx_claims_user_submitted 索引扫描，无 Seq Scan
    assert "idx_claims_user_submitted" in claim_plan, claim_plan
    assert "Seq Scan on claims" not in claim_plan, claim_plan
    # 候选产品窗口函数：内层扫描走 idx_products_active_candidates，无 Seq Scan
    assert "idx_products_active_candidates" in product_plan, product_plan
    assert "Seq Scan on products" not in product_plan, product_plan
