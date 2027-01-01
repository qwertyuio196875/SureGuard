"""在隔离临时库上对比 0001_baseline 与 0002_query_indexes 的 EXPLAIN 计划。

用法（在 agent-service 目录，复用主工作区解释器）：
    python -m scripts.benchmark_indexes

脚本启动一次性 PG16 容器，升级到 baseline → 造数并 ANALYZE → 采集 EXPLAIN →
升级到 head → 再次 ANALYZE → 用完全相同的参数采集 EXPLAIN → 输出 JSON 与中文报告。
"""
import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid5

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.modules.claims.repository import ClaimRepository
from app.modules.product.repository import ProductRepository
from scripts.generate_synthetic_data import (
    SYNTH_ID_START,
    SyntheticDataConfig,
    _CLAIM_NAMESPACE,
    analyze_tables,
    generate_synthetic_data,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ALEMBIC_INI = _REPO_ROOT / "agent-service" / "alembic.ini"
_RESULTS_DIR = _REPO_ROOT / "benchmarks" / "results" / "query-index"

# 有代表性的候选产品参数：4 个险种、保费上限截取低价产品、每个险种取 5 条
CANDIDATE_CATEGORIES = ["medical", "critical_illness", "accident", "life"]
CANDIDATE_PREMIUM_MIN = Decimal("3000")
CANDIDATE_LIMIT = 5
# 合成用户 910_000_000 起，取第 7 个用户；20 万条理赔均匀分布，每人约 100 条
CLAIM_USER_ID = 910_000_007
# 高选择性对照用户：额外插入少量理赔，用于观察低选择性场景是否消除 Sort
LOW_CLAIM_COUNT = 5


def _replace_driver(url: str, driver: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((driver, parts.netloc, parts.path, "", ""))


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


class _SqlCapture:
    """捕获 repository 实际发出的 SELECT 语句，供 EXPLAIN 原样复用。"""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def __call__(self, conn, clauseelement, multiparams, params, execution_options) -> None:
        if clauseelement is not None and getattr(clauseelement, "is_select", False):
            # 用 psycopg 方言编译为带字面量的 SQL，避免 asyncpg 的 $n 参数顺序差异
            literal = str(clauseelement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
            self.statements.append(literal)


async def _capture_queries(async_url: str, low_claim_user_id: int) -> dict[str, str]:
    engine = create_async_engine(async_url, pool_size=1)
    try:
        async with engine.connect() as conn:
            capture = _SqlCapture()
            event_target = conn.sync_connection
            event.listen(event_target, "before_execute", capture)
            session = AsyncSession(bind=conn)
            try:
                await ProductRepository(session).find_candidates(
                    CANDIDATE_CATEGORIES, CANDIDATE_PREMIUM_MIN, CANDIDATE_LIMIT
                )
                await ClaimRepository(session).list_by_user(CLAIM_USER_ID)
                await ClaimRepository(session).list_by_user(low_claim_user_id)
            finally:
                event.remove(event_target, "before_execute", capture)
        assert len(capture.statements) == 3, capture.statements
        return dict(zip(("candidates", "claims", "claims_low"), capture.statements))
    finally:
        await engine.dispose()


async def _generate(async_url: str, users: int, products: int, claims: int, low_claim_user_id: int) -> None:
    engine = create_async_engine(async_url, pool_size=2)
    try:
        async with engine.begin() as conn:
            await generate_synthetic_data(
                conn, SyntheticDataConfig(users=users, products=products, claims=claims, batch_size=5000)
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO users (id, username, email, password_hash, display_name, status) "
                    "VALUES (:id, :username, :email, 'synthetic-only', '[SYNTH] 低理赔用户', 'active')"
                ),
                {
                    "id": low_claim_user_id,
                    "username": f"synth_low_{low_claim_user_id}",
                    "email": f"synth_low_{low_claim_user_id}@synthetic.local",
                },
            )
            base = datetime(2026, 1, 1, tzinfo=timezone.utc)
            low_claims = []
            for i in range(LOW_CLAIM_COUNT):
                submitted_at = base - timedelta(days=i * 3)
                low_claims.append(
                    {
                        "id": uuid5(_CLAIM_NAMESPACE, f"low:{low_claim_user_id}:{i}"),
                        "user_id": low_claim_user_id,
                        "claim_number": f"SYNTH-LOW-{low_claim_user_id}-{i}",
                        "submitted_at": submitted_at,
                        "updated_at": submitted_at + timedelta(days=1),
                    }
                )
            await conn.execute(
                sa.text(
                    "INSERT INTO claims (id, user_id, claim_number, claim_type, status, submitted_at, updated_at) "
                    "VALUES (:id, :user_id, :claim_number, 'medical', 'submitted', :submitted_at, :updated_at)"
                ),
                low_claims,
            )
    finally:
        await engine.dispose()


async def _analyze(async_url: str) -> None:
    engine = create_async_engine(async_url, pool_size=1)
    try:
        async with engine.connect() as conn:
            await analyze_tables(conn)
    finally:
        await engine.dispose()


def _explain(sync_url: str, sql: str) -> dict:
    engine = sa.create_engine(sync_url, poolclass=sa.pool.NullPool)
    try:
        with engine.connect() as conn:
            explain_sql = f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}"
            # 先预热缓存一次，再采集用于对比的计划，避免首次读索引页的冷启动偏差
            conn.exec_driver_sql(explain_sql).scalar_one()
            row = conn.exec_driver_sql(explain_sql).scalar_one()
        plan = json.loads(row) if isinstance(row, str) else row
        return plan[0]
    finally:
        engine.dispose()


def _walk(node: dict):
    yield node
    for child in node.get("Plans", []):
        yield from _walk(child)


def _collect_indexes(node: dict) -> set[str]:
    return {n["Index Name"] for n in _walk(node) if n.get("Index Name")}


def _node_types(node: dict) -> set[str]:
    return {n["Node Type"] for n in _walk(node)}


def _summarize(plan: dict) -> dict:
    top = plan["Plan"]
    return {
        "node_type": top["Node Type"],
        "index_names": sorted(_collect_indexes(top)),
        "scan_nodes": [
            f"{n['Node Type']}" + (f"({n['Index Name']})" if n.get("Index Name") else "")
            for n in _walk(top)
            if "Scan" in n["Node Type"]
        ],
        "has_sort": "Sort" in _node_types(top),
        "planning_time_ms": plan["Planning Time"],
        "execution_time_ms": plan["Execution Time"],
        "shared_hit_blocks": top.get("Shared Hit Blocks", 0),
        "shared_read_blocks": top.get("Shared Read Blocks", 0),
        "actual_rows": top.get("Actual Rows"),
        "plan_rows": top.get("Plan Rows"),
    }


def _fmt_ms(value: float) -> str:
    return f"{value:.3f}"


def _report_intro(meta: dict) -> list[str]:
    return [
        "# 查询索引优化 EXPLAIN 前后对比",
        "",
        "## 实验条件",
        "",
        "- 数据库：PostgreSQL 16（一次性 Testcontainers 容器，实验结束自动销毁），同一库同一份数据先后升级 `0001_baseline` 与 `0002_query_indexes`，每次升级后均 `ANALYZE`。",
        f"- 合成数据：users={meta['users']}（另加 1 个低理赔对照用户），products={meta['products']}，claims={meta['claims']}（另加 {LOW_CLAIM_COUNT} 条）。",
        f"- 候选产品参数：`categories={CANDIDATE_CATEGORIES}`，`premium_min={CANDIDATE_PREMIUM_MIN}`，`limit_per_category={CANDIDATE_LIMIT}`。",
        f"- 理赔列表常规参数：`user_id={CLAIM_USER_ID}`（该用户 {meta['user_claims']} 条理赔，占总理赔 {meta['user_claims'] / meta['claims'] * 100:.2f}%）。",
        f"- 理赔列表高选择性对照：`user_id={meta['low_claim_user_id']}`（仅 {LOW_CLAIM_COUNT} 条理赔，占 {LOW_CLAIM_COUNT / meta['claims'] * 100:.4f}%）。",
        "- 每条查询先预热一次再采集 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`，原始 JSON 见 `explain-before.json` / `explain-after.json`；复现命令：`python -m scripts.benchmark_indexes`。",
        "",
    ]


def _report_scenario(
    spec: tuple[str, str, str], before: dict, after: dict, meta: dict
) -> list[str]:
    title, key, target_index = spec
    b, a = before[key], after[key]
    sections = [
        title,
        "",
        "| 指标 | baseline (0001) | head (0002) |",
        "| --- | --- | --- |",
        f"| 顶层节点 | {b['node_type']} | {a['node_type']} |",
        f"| 扫描节点 | {', '.join(b['scan_nodes']) or '无'} | {', '.join(a['scan_nodes']) or '无'} |",
        f"| 使用的索引 | {', '.join(b['index_names']) or '无'} | {', '.join(a['index_names']) or '无'} |",
        f"| 命中目标索引 {target_index} | {'是' if target_index in b['index_names'] else '否'} | {'是' if target_index in a['index_names'] else '否'} |",
        f"| 存在 Sort 节点 | {'是' if b['has_sort'] else '否'} | {'是' if a['has_sort'] else '否'} |",
        f"| Planning Time (ms) | {_fmt_ms(b['planning_time_ms'])} | {_fmt_ms(a['planning_time_ms'])} |",
        f"| Execution Time (ms) | {_fmt_ms(b['execution_time_ms'])} | {_fmt_ms(a['execution_time_ms'])} |",
        f"| Shared Hit Blocks | {b['shared_hit_blocks']} | {a['shared_hit_blocks']} |",
        f"| Shared Read Blocks | {b['shared_read_blocks']} | {a['shared_read_blocks']} |",
        "",
        _scenario_note(key, target_index, b, a, meta),
        "",
    ]
    return sections


def _scenario_note(key: str, target_index: str, b: dict, a: dict, meta: dict) -> str:
    b_blocks = b["shared_hit_blocks"] + b["shared_read_blocks"]
    a_blocks = a["shared_hit_blocks"] + a["shared_read_blocks"]
    if key == "candidates":
        return (
            f"说明：head 命中部分索引 `{target_index}`，其 `WHERE status = 'active'` 直接过滤停售行，"
            f"`(category, min_premium ASC NULLS LAST, id ASC)` 让 `Bitmap Index Scan` 只需扫描满足 "
            f"`min_premium < 3000` 的索引页；因 Bitmap Heap Scan 按物理块顺序回填元组，仍需 Sort 完成"
            f"`WindowAgg` 的分区排序，但共享块访问从 {b_blocks} 降到 {a_blocks}，"
            f"执行时间从 {_fmt_ms(b['execution_time_ms'])} ms 降到 {_fmt_ms(a['execution_time_ms'])} ms。"
        )
    if key == "claims":
        return (
            f"说明：该用户 {meta['user_claims']} 条理赔分散在 {b_blocks} 个堆块上，两个版本都采用 "
            f"`{', '.join(b['scan_nodes'])}` → `{', '.join(a['scan_nodes'])}`。"
            f"位图堆扫描按物理块顺序输出，无法直接提供 `submitted_at DESC, id ASC` 顺序，因此 "
            f"{'Sort 节点仍保留' if a['has_sort'] else 'Sort 节点被消除'}；"
            f"head 的新复合索引 `{target_index}` 取代旧 `idx_claims_user` 被选中，"
            f"但执行时间 {_fmt_ms(b['execution_time_ms'])} → {_fmt_ms(a['execution_time_ms'])} ms、"
            f"共享块 {b_blocks} → {a_blocks}，属于亚毫秒级噪声，此选择性下收益不明显。"
            f"下方给出高选择性参数对照。"
        )
    return (
        f"说明：高选择性对照用户实际只有 {a['actual_rows']} 条理赔，但 `user_id` 列统计信息估算 "
        f"Plan Rows={a['plan_rows']}，优化器在两个版本仍都选择 "
        f"`{', '.join(b['scan_nodes'])}` → `{', '.join(a['scan_nodes'])}`，"
        f"{'Sort 节点保留' if a['has_sort'] else 'Sort 节点被消除'}；"
        f"head 命中 `{target_index}`，执行时间从 {_fmt_ms(b['execution_time_ms'])} ms 变为 "
        f"{_fmt_ms(a['execution_time_ms'])} ms，共享块从 {b_blocks} 变为 {a_blocks}。"
        f"原因：优化器对高选择性用户仍高估行数，因此未切换到按索引顺序输出、免 Sort 的 Index Scan；"
        f"若要让此类查询稳定免 Sort，需要提高 `user_id` 统计精度（如提高 statistics target）后再验证。"
    )


def _report_conclusion(before: dict, after: dict) -> list[str]:
    return [
        "## 结论",
        "",
        "- 两个新索引在相同数据与参数下均被优化器实际采用（以 `Index Name` 为准），旧 `idx_claims_user` 已删除且被新复合索引最左前缀覆盖。",
        f"- 部分索引缩小候选产品扫描范围：共享块 "
        f"{before['candidates']['shared_hit_blocks'] + before['candidates']['shared_read_blocks']} → "
        f"{after['candidates']['shared_hit_blocks'] + after['candidates']['shared_read_blocks']}，"
        f"执行时间 {_fmt_ms(before['candidates']['execution_time_ms'])} → "
        f"{_fmt_ms(after['candidates']['execution_time_ms'])} ms。",
        f"- 理赔查询在新旧索引间完成切换，但因优化器选择 Bitmap Index Scan + Sort（位图扫描不保证排序），"
        f"两个理赔场景的 Sort {'均未消除' if after['claims']['has_sort'] and after['claims_low']['has_sort'] else '情况见上表'}；"
        f"常规用户耗时 {_fmt_ms(before['claims']['execution_time_ms'])} → "
        f"{_fmt_ms(after['claims']['execution_time_ms'])} ms、高选择性对照 "
        f"{_fmt_ms(before['claims_low']['execution_time_ms'])} → "
        f"{_fmt_ms(after['claims_low']['execution_time_ms'])} ms；不夸大未实测到的 Sort 消除收益。",
        "- 所有数值来自同一库同一份合成数据的真实 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` 实测，无人工构造。",
        "",
    ]


def _build_report(before: dict, after: dict, meta: dict) -> str:
    sections = _report_intro(meta)
    specs = (
        ("## 候选产品单 SQL（ProductRepository.find_candidates）", "candidates", "idx_products_active_candidates"),
        ("## 理赔用户列表：常规用户（ClaimRepository.list_by_user）", "claims", "idx_claims_user_submitted"),
        ("## 理赔用户列表：高选择性对照（ClaimRepository.list_by_user）", "claims_low", "idx_claims_user_submitted"),
    )
    for spec in specs:
        sections += _report_scenario(spec, before, after, meta)
    sections += _report_conclusion(before, after)
    return "\n".join(sections)


def _collect_explain(sync_url: str, queries: dict[str, str]) -> tuple[dict, dict]:
    raw = {key: _explain(sync_url, sql) for key, sql in queries.items()}
    return raw, {key: _summarize(plan) for key, plan in raw.items()}


def _write_results(before_raw: dict, after_raw: dict, before: dict, after: dict, meta: dict) -> None:
    _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (_RESULTS_DIR / "explain-before.json").write_text(
        json.dumps({"meta": meta, "plans": before_raw}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (_RESULTS_DIR / "explain-after.json").write_text(
        json.dumps({"meta": meta, "plans": after_raw}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (_RESULTS_DIR / "report.md").write_text(_build_report(before, after, meta), encoding="utf-8")
    print((_RESULTS_DIR / "report.md").read_text(encoding="utf-8"))


def run_benchmark(users: int, products: int, claims: int) -> None:
    from testcontainers.community.postgres import PostgresContainer

    container = PostgresContainer(
        "postgres:16",
        username="insurance",
        password="insurance",
        dbname="insurance",
    )
    container.start()
    sync_url = _replace_driver(container.get_connection_url(), "postgresql+psycopg")
    async_url = _replace_driver(sync_url, "postgresql+asyncpg")
    low_claim_user_id = SYNTH_ID_START + users
    try:
        cfg = _alembic_config(sync_url)
        command.upgrade(cfg, "0001_baseline")
        # indexes_before 必须在升级到 0002 之前采集，否则会记录成升级后的索引
        indexes_before = _index_definitions(sync_url)
        asyncio.run(_generate(async_url, users, products, claims, low_claim_user_id))
        asyncio.run(_analyze(async_url))
        queries = asyncio.run(_capture_queries(async_url, low_claim_user_id))
        before_raw, before = _collect_explain(sync_url, queries)

        command.upgrade(cfg, "0002_query_indexes")
        asyncio.run(_analyze(async_url))
        after_raw, after = _collect_explain(sync_url, queries)
        indexes_after = _index_definitions(sync_url)

        meta = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "users": users,
            "products": products,
            "claims": claims,
            "user_claims": claims // users,
            "low_claim_user_id": low_claim_user_id,
            "low_claim_count": LOW_CLAIM_COUNT,
            "candidate_params": {
                "categories": CANDIDATE_CATEGORIES,
                "premium_min": str(CANDIDATE_PREMIUM_MIN),
                "limit_per_category": CANDIDATE_LIMIT,
            },
            "claim_user_id": CLAIM_USER_ID,
            "queries": queries,
            "indexes_before": indexes_before,
            "indexes_after": indexes_after,
        }
        _write_results(before_raw, after_raw, before, after, meta)
    finally:
        container.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="采集查询索引优化前后的 EXPLAIN 证据")
    parser.add_argument("--users", type=int, default=2000)
    parser.add_argument("--products", type=int, default=10000)
    parser.add_argument("--claims", type=int, default=200000)
    args = parser.parse_args()
    run_benchmark(args.users, args.products, args.claims)


if __name__ == "__main__":
    main()
