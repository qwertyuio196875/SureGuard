"""独立合成数据生成器：向压测/隔离库批量灌入用户、产品与理赔，支持按种子清理。

用法（在 agent-service 目录，复用主工作区解释器）：
    python -m scripts.generate_synthetic_data --users 2000 --products 10000 --claims 200000
    python -m scripts.generate_synthetic_data --cleanup
"""
import argparse
import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid5

from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.core.config import settings

# 与测试/种子数据隔离的高位主键段：每个 seed 占 1000 万，避免与 conftest 的 900_000_001 撞号
SYNTH_ID_START = 910_000_000
SYNTH_ID_STRIDE = 10_000_000
PRODUCT_NAME_PREFIX = "[SYNTH]"
CLAIM_NUMBER_PREFIX = "SYNTH"
USERNAME_PREFIX = "synth_"
_CLAIM_NAMESPACE = UUID("9d2f5b3e-0f8a-4e1c-9b70-1e42a7c6d501")
CATEGORIES = ("medical", "critical_illness", "accident", "life")
CLAIM_STATUSES = ("submitted", "reviewing", "approved", "rejected", "paid")
_BASE_SUBMITTED_AT = datetime(2026, 1, 1, tzinfo=timezone.utc)

_INSERT_USERS = text(
    "INSERT INTO users (id, username, email, password_hash, display_name, status) "
    "VALUES (:id, :username, :email, :password_hash, :display_name, :status)"
)
_INSERT_PRODUCTS = text(
    "INSERT INTO products (id, name, clause_name, category, insurer, description, "
    "min_premium, max_premium, status) "
    "VALUES (:id, :name, :clause_name, :category, :insurer, :description, "
    ":min_premium, :max_premium, :status)"
)
_INSERT_CLAIMS = text(
    "INSERT INTO claims (id, user_id, product_id, claim_number, claim_type, "
    "amount, description, status, submitted_at, updated_at) "
    "VALUES (:id, :user_id, :product_id, :claim_number, :claim_type, "
    ":amount, :description, :status, :submitted_at, :updated_at)"
)


@dataclass(frozen=True)
class SyntheticDataConfig:
    """合成数据规模与分批参数，避免生成函数参数过多。"""

    users: int
    products: int
    claims: int
    seed: int = 0
    batch_size: int = 5000


def _id_range(seed: int) -> tuple[int, int | None]:
    low = SYNTH_ID_START + seed * SYNTH_ID_STRIDE
    return low, low + SYNTH_ID_STRIDE


def _default_dsn() -> str:
    return settings.db.build_url("postgresql+asyncpg")


def _user_rows(seed: int, low: int, start: int, end: int) -> list[dict[str, object]]:
    return [
        {
            "id": low + i,
            "username": f"{USERNAME_PREFIX}{seed}_{i}",
            "email": f"{USERNAME_PREFIX}{seed}_{i}@synthetic.local",
            "password_hash": "synthetic-only",
            "display_name": f"{PRODUCT_NAME_PREFIX} 用户 {i}",
            "status": "active",
        }
        for i in range(start, end)
    ]


def _product_rows(low: int, start: int, end: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for i in range(start, end):
        min_premium = None if i % 20 == 0 else 100 + (i * 37) % 9000
        rows.append(
            {
                "id": low + i,
                "name": f"{PRODUCT_NAME_PREFIX} 产品 {i}",
                "clause_name": f"{PRODUCT_NAME_PREFIX} 条款 {i}.pdf",
                "category": CATEGORIES[i % len(CATEGORIES)],
                "insurer": f"{PRODUCT_NAME_PREFIX} 保险公司",
                "description": "[SYNTH] 性能验证合成产品",
                "min_premium": min_premium,
                "max_premium": None if min_premium is None else min_premium + 500,
                # 混入停售产品，验证部分索引只覆盖在售行
                "status": "inactive" if i % 10 == 0 else "active",
            }
        )
    return rows


def _claim_rows(config: SyntheticDataConfig, low: int, start: int, end: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for i in range(start, end):
        # 按插入顺序递减时间，贴合真实理赔按时间追加的物理分布，便于索引顺序扫描
        submitted_at = _BASE_SUBMITTED_AT - timedelta(minutes=i)
        rows.append(
            {
                "id": uuid5(_CLAIM_NAMESPACE, f"{config.seed}:{i}"),
                "user_id": low + (i % config.users),
                "product_id": low + (i % config.products) if config.products else None,
                "claim_number": f"{CLAIM_NUMBER_PREFIX}-{config.seed}-{i}",
                "claim_type": CATEGORIES[i % len(CATEGORIES)],
                "amount": 500 + (i * 13) % 9500,
                "description": "[SYNTH] 性能验证合成理赔",
                "status": CLAIM_STATUSES[i % len(CLAIM_STATUSES)],
                "submitted_at": submitted_at,
                "updated_at": submitted_at + timedelta(days=1),
            }
        )
    return rows


def _row_batches(
    config: SyntheticDataConfig,
) -> Iterator[tuple[str, TextClause, list[dict[str, object]]]]:
    """按外键依赖顺序（users → products → claims）逐批产出待插入行。"""
    low, _ = _id_range(config.seed)
    if config.users == 0 and config.claims > 0:
        raise ValueError("claims > 0 时 users 必须大于 0（claims.user_id 有外键约束）")

    for start in range(0, config.users, config.batch_size):
        end = min(start + config.batch_size, config.users)
        yield "users", _INSERT_USERS, _user_rows(config.seed, low, start, end)
    for start in range(0, config.products, config.batch_size):
        end = min(start + config.batch_size, config.products)
        yield "products", _INSERT_PRODUCTS, _product_rows(low, start, end)
    for start in range(0, config.claims, config.batch_size):
        end = min(start + config.batch_size, config.claims)
        yield "claims", _INSERT_CLAIMS, _claim_rows(config, low, start, end)


async def generate_synthetic_data(
    conn: AsyncConnection, config: SyntheticDataConfig
) -> dict[str, int]:
    """按批插入合成数据；调用方负责事务提交/回滚。"""
    inserted = {"users": 0, "products": 0, "claims": 0}
    for name, sql, rows in _row_batches(config):
        await conn.execute(sql, rows)
        inserted[name] += len(rows)
    return inserted


async def generate_synthetic_data_batched(
    engine: AsyncEngine, config: SyntheticDataConfig
) -> dict[str, int]:
    """每批独立事务提交，避免 20 万行单事务长时间占锁。"""
    inserted = {"users": 0, "products": 0, "claims": 0}
    for name, sql, rows in _row_batches(config):
        async with engine.begin() as conn:
            await conn.execute(sql, rows)
        inserted[name] += len(rows)
    return inserted


async def cleanup_synthetic_data(
    conn: AsyncConnection,
    *,
    seed: int | None = None,
) -> dict[str, int]:
    """按外键顺序删除合成理赔、产品、用户，不触碰业务种子数据。"""
    low, high = _id_range(seed) if seed is not None else (SYNTH_ID_START, None)
    claim_pattern = f"{CLAIM_NUMBER_PREFIX}-{seed}-%" if seed is not None else f"{CLAIM_NUMBER_PREFIX}-%"
    params: dict[str, object] = {"low": low, "claim_pattern": claim_pattern}
    claim_where = "claim_number LIKE :claim_pattern"
    range_where = "id >= :low"
    if high is not None:
        params["high"] = high
        range_where += " AND id < :high"
        claim_where += " AND user_id >= :low AND user_id < :high"

    deleted: dict[str, int] = {}
    for name, sql in (
        ("claims", f"DELETE FROM claims WHERE {claim_where}"),
        ("products", f"DELETE FROM products WHERE {range_where} AND name LIKE :name_pattern"),
        ("users", f"DELETE FROM users WHERE {range_where} AND username LIKE :username_pattern"),
    ):
        params["name_pattern"] = f"{PRODUCT_NAME_PREFIX}%"
        params["username_pattern"] = f"{USERNAME_PREFIX}%"
        result = await conn.execute(text(sql), params)
        deleted[name] = result.rowcount
    return deleted


async def analyze_tables(conn: AsyncConnection) -> None:
    """更新统计信息，让 EXPLAIN 的代价估算反映真实数据量。"""
    autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
    await autocommit_conn.execute(text("ANALYZE users, products, claims"))


async def _run(args: argparse.Namespace) -> None:
    engine = create_async_engine(args.dsn or _default_dsn(), pool_size=2)
    try:
        if args.cleanup:
            async with engine.begin() as conn:
                result = await cleanup_synthetic_data(conn, seed=args.seed)
        else:
            config = SyntheticDataConfig(
                users=args.users,
                products=args.products,
                claims=args.claims,
                seed=args.seed,
                batch_size=args.batch_size,
            )
            result = await generate_synthetic_data_batched(engine, config)
            async with engine.connect() as conn:
                await analyze_tables(conn)
        print(result)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="生成或清理隔离的合成压测数据")
    parser.add_argument("--dsn", default=None, help="目标库 DSN，默认取 settings.db.url")
    parser.add_argument("--users", type=int, default=2000)
    parser.add_argument("--products", type=int, default=10000)
    parser.add_argument("--claims", type=int, default=200000)
    parser.add_argument("--seed", type=int, default=0, help="数据段编号（0 对应 910000000 起）")
    parser.add_argument("--batch-size", type=int, default=5000)
    parser.add_argument("--cleanup", action="store_true", help="仅清理合成数据")
    args = parser.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
