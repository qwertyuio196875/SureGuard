"""0002_query_indexes 的索引定义与升降级往返验证（独立临时库）。"""
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

pytestmark = pytest.mark.integration

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ALEMBIC_INI = _REPO_ROOT / "agent-service" / "alembic.ini"
_NEW_INDEXES = ("idx_claims_user_submitted", "idx_products_active_candidates")


def _psycopg_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(("postgresql+psycopg", parts.netloc, parts.path, "", ""))


def _database_url(admin_url: str, name: str) -> str:
    parts = urlsplit(admin_url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", "", ""))


def _alembic_config(url: str) -> Config:
    cfg = Config(str(_ALEMBIC_INI))
    cfg.attributes["connection_url"] = url
    return cfg


def _index_definitions(url: str) -> dict[str, str]:
    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    try:
        with engine.connect() as conn:
            rows = conn.exec_driver_sql(
                "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'"
            ).all()
        return dict(rows)
    finally:
        engine.dispose()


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


@pytest.fixture
def temp_db_url(pg_admin_url):
    name = f"qidx_{uuid4().hex[:10]}"
    admin = sa.create_engine(pg_admin_url, isolation_level="AUTOCOMMIT", poolclass=sa.pool.NullPool)
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    admin.dispose()
    try:
        yield _database_url(pg_admin_url, name)
    finally:
        admin = sa.create_engine(pg_admin_url, isolation_level="AUTOCOMMIT", poolclass=sa.pool.NullPool)
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


def test_query_indexes_upgrade_downgrade_roundtrip(temp_db_url):
    cfg = _alembic_config(temp_db_url)

    command.upgrade(cfg, "0001_baseline")
    before = _index_definitions(temp_db_url)
    assert "idx_claims_user" in before
    assert all(name not in before for name in _NEW_INDEXES)

    command.upgrade(cfg, "head")
    head = _index_definitions(temp_db_url)
    assert "idx_claims_user" not in head
    assert "idx_claims_user_policy_updated" in head
    assert "idx_claims_user_submitted" in head
    # PostgreSQL 省略末列默认 ASC，故实际定义为 (user_id, submitted_at DESC, id)
    assert "(user_id, submitted_at DESC, id)" in head["idx_claims_user_submitted"]

    assert "idx_products_active_candidates" in head
    product_def = head["idx_products_active_candidates"]
    # PostgreSQL 将默认升序且 NULLS LAST 规范化为不带修饰的列名
    assert "(category, min_premium, id)" in product_def
    assert "WHERE" in product_def and "active" in product_def

    command.downgrade(cfg, "0001_baseline")
    down = _index_definitions(temp_db_url)
    assert "idx_claims_user" in down
    assert all(name not in down for name in _NEW_INDEXES)

    # 降级后再次升级（含重复往返）必须成功且索引定义一致
    for _ in range(2):
        command.upgrade(cfg, "head")
        assert _index_definitions(temp_db_url) == head
        command.downgrade(cfg, "0001_baseline")
        assert _index_definitions(temp_db_url) == down
