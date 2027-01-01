"""Alembic baseline 迁移的端到端验证（真实 postgres:16 容器）。

覆盖三种初始化路径：
1. 新库 upgrade head 的结构/种子与直接执行 3 个 init SQL 完全一致；
2. downgrade base 后再 upgrade head 可完整重建；
3. 旧库（已直接执行 3 个 init SQL）stamp 0001_baseline 后 upgrade head 不重复建表。
"""
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

pytestmark = pytest.mark.integration

_REPO_ROOT = Path(__file__).resolve().parents[2]
_AGENT_ROOT = _REPO_ROOT / "agent-service"
_ALEMBIC_INI = _AGENT_ROOT / "alembic.ini"
_INIT_SQL_DIR = _REPO_ROOT / "deploy" / "postgres" / "init"
_SQL_FILES = (
    "01-init-biz-schema.sql",
    "02-init-agent-schema.sql",
    "03-handoff-tickets.sql",
)
_BASELINE_REVISION = "0001_baseline"
_HEAD_REVISION = "0002_query_indexes"
# head 相对 init SQL 的索引变化：新增两个查询覆盖索引，删除被最左前缀覆盖的旧理赔索引
_INDEXES_REMOVED = {"idx_claims_user"}
_INDEXES_ADDED = {"idx_claims_user_submitted", "idx_products_active_candidates"}


def _psycopg_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(("postgresql+psycopg", parts.netloc, parts.path, "", ""))


def _database_url(admin_url: str, name: str) -> str:
    parts = urlsplit(admin_url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", "", ""))


def _create_database(admin_url: str, name: str) -> str:
    engine = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=sa.pool.NullPool)
    with engine.connect() as conn:
        conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}"')
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    engine.dispose()
    return _database_url(admin_url, name)


def _alembic_config(url: str) -> Config:
    cfg = Config(str(_ALEMBIC_INI))
    cfg.attributes["connection_url"] = url
    return cfg


def _exec_init_sql(url: str) -> None:
    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    with engine.connect() as conn:
        for filename in _SQL_FILES:
            conn.exec_driver_sql((_INIT_SQL_DIR / filename).read_text(encoding="utf-8"))
        conn.commit()
    engine.dispose()


def _schema_snapshot(url: str) -> tuple[set[str], set[str], set[str]]:
    """返回非 alembic_version 的表名、索引名、约束名集合。"""
    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    with engine.connect() as conn:
        tables = set(
            conn.exec_driver_sql(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            ).scalars()
        )
        indexes = set(
            conn.exec_driver_sql(
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            ).scalars()
        )
        constraints = set(
            conn.exec_driver_sql(
                "SELECT conname FROM pg_constraint c "
                "JOIN pg_class t ON c.conrelid = t.oid "
                "JOIN pg_namespace n ON t.relnamespace = n.oid "
                "WHERE n.nspname = 'public' AND t.relname <> 'alembic_version'"
            ).scalars()
        )
    engine.dispose()
    return tables, indexes, constraints


def _assert_schema_matches_head(migrated_url: str, direct_url: str) -> None:
    """表/约束与 init SQL 一致，索引只放宽预期的两个新增与一个删除。"""
    tables, indexes, constraints = _schema_snapshot(migrated_url)
    base_tables, base_indexes, base_constraints = _schema_snapshot(direct_url)
    assert tables == base_tables
    assert constraints == base_constraints
    assert indexes == (base_indexes - _INDEXES_REMOVED) | _INDEXES_ADDED


def _assert_baseline_seed(url: str) -> None:
    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    with engine.connect() as conn:
        products = conn.exec_driver_sql("SELECT count(*) FROM products").scalar_one()
        demo_user = conn.exec_driver_sql("SELECT id FROM users WHERE username = 'demo'").scalar_one_or_none()
        product_seq = conn.exec_driver_sql("SELECT last_value FROM products_id_seq").scalar_one()
        user_seq = conn.exec_driver_sql("SELECT last_value FROM users_id_seq").scalar_one()
    engine.dispose()
    assert products == 12
    assert demo_user == 1
    assert product_seq == 12
    assert user_seq == 1


@pytest.fixture(scope="module")
def pg_admin_url():
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:
        pytest.skip("未安装 testcontainers")
    container = PostgresContainer(
        "postgres:16",
        username="insurance",
        password="insurance",
        dbname="insurance",
    )
    container.start()
    yield _psycopg_url(container.get_connection_url())
    container.stop()


def test_upgrade_head_matches_init_sql(pg_admin_url):
    import time

    direct_url = _create_database(pg_admin_url, "mig_direct")
    _exec_init_sql(direct_url)

    migrated_url = _create_database(pg_admin_url, "mig_fresh")
    started = time.perf_counter()
    command.upgrade(_alembic_config(migrated_url), "head")
    elapsed = time.perf_counter() - started
    print(f"\n[alembic] upgrade head 耗时: {elapsed:.3f}s")

    engine = sa.create_engine(migrated_url, poolclass=sa.pool.NullPool)
    with engine.connect() as conn:
        revision = conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
    engine.dispose()
    assert revision == _HEAD_REVISION
    _assert_baseline_seed(migrated_url)
    _assert_schema_matches_head(migrated_url, direct_url)


def test_downgrade_base_then_upgrade_head(pg_admin_url):
    url = _create_database(pg_admin_url, "mig_roundtrip")
    direct_url = _database_url(pg_admin_url, "mig_direct")
    cfg = _alembic_config(url)

    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")

    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    with engine.connect() as conn:
        tables = set(conn.exec_driver_sql("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").scalars())
    engine.dispose()
    assert tables == {"alembic_version"}

    command.upgrade(cfg, "head")
    _assert_baseline_seed(url)
    _assert_schema_matches_head(url, direct_url)


def test_legacy_database_stamp_then_upgrade(pg_admin_url):
    url = _create_database(pg_admin_url, "mig_legacy")
    direct_url = _database_url(pg_admin_url, "mig_direct")
    _exec_init_sql(url)
    cfg = _alembic_config(url)

    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    with engine.connect() as conn:
        assert not sa.inspect(conn).has_table("alembic_version")
    engine.dispose()

    command.stamp(cfg, _BASELINE_REVISION)
    command.upgrade(cfg, "head")

    _assert_baseline_seed(url)
    _assert_schema_matches_head(url, direct_url)
