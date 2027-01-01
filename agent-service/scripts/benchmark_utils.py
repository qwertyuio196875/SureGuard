"""压测编排的纯逻辑工具：CSV/指标解析与可复现命令构造。"""
import csv
from dataclasses import dataclass
from pathlib import Path

METRIC_NAMES = (
    "db_pool_checked_out_connections",
    "db_pool_size",
    "db_pool_overflow",
    "active_sse_streams",
)

_CACHE_COUNTERS = (
    "cache_hits_total",
    "cache_misses_total",
    "cache_invalidations_total",
    "cache_fallback_errors_total",
)

_LOCUST_INDEX_URL = "https://pypi.org/simple/"
_LOCUST_VERSION = "2.49.0"
_LOCUST_PYTHON_VERSION = "3.14"


def _parse_named_metrics(text: str, names: tuple[str, ...]) -> dict[str, float]:
    """从 Prometheus 文本格式中读取给定名称集合的数值。"""
    values: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, _, rest = line.partition(" ")
        if name in names:
            values[name] = float(rest.split()[0])
    return values


def parse_metrics(text: str) -> dict[str, float]:
    """从 Prometheus 文本格式中读取所需 gauge 的当前值。"""
    return _parse_named_metrics(text, METRIC_NAMES)


def _parse_cache_counters(text: str) -> dict[str, float]:
    """从 Prometheus 文本格式中读取缓存 Counter 的累计值。"""
    return _parse_named_metrics(text, _CACHE_COUNTERS)


@dataclass(frozen=True)
class PgWindowStats:
    """Locust 窗口前后的 PostgreSQL 工作量快照（事务与 pg_stat_statements 调用数）。"""

    xact_before: int | None = None
    xact_after: int | None = None
    sql_before: tuple[int, int] | None = None
    sql_after: tuple[int, int] | None = None


def compute_cache_window_metrics(
    before_text: str,
    after_text: str,
    pg_stats: PgWindowStats,
    *,
    cache_enabled: bool = True,
) -> dict:
    """按 Locust 窗口前后 /metrics 与 PostgreSQL 统计计算缓存命中及 SQL 请求减少量。"""
    before = _parse_cache_counters(before_text)
    after = _parse_cache_counters(after_text)
    deltas = {
        name: after.get(name, 0.0) - before.get(name, 0.0)
        for name in _CACHE_COUNTERS
    }
    cache_lookups = deltas["cache_hits_total"] + deltas["cache_misses_total"]
    sql_delta = _tuple_delta(pg_stats.sql_before, pg_stats.sql_after)
    return {
        "cache_enabled": cache_enabled,
        "cache_hits_delta": deltas["cache_hits_total"],
        "cache_misses_delta": deltas["cache_misses_total"],
        "cache_hit_rate": deltas["cache_hits_total"] / cache_lookups if cache_lookups else None,
        "cache_invalidations_delta": deltas["cache_invalidations_total"],
        "cache_fallback_errors_delta": deltas["cache_fallback_errors_total"],
        "db_xact_commit_before": pg_stats.xact_before,
        "db_xact_commit_after": pg_stats.xact_after,
        "db_xact_delta": _pair_delta(pg_stats.xact_before, pg_stats.xact_after),
        "db_sql_calls_before": pg_stats.sql_before[0] if pg_stats.sql_before else None,
        "db_sql_calls_after": pg_stats.sql_after[0] if pg_stats.sql_after else None,
        "db_sql_calls_delta": sql_delta[0],
        "db_sql_select_calls_before": pg_stats.sql_before[1] if pg_stats.sql_before else None,
        "db_sql_select_calls_after": pg_stats.sql_after[1] if pg_stats.sql_after else None,
        "db_sql_select_calls_delta": sql_delta[1],
    }


def _pair_delta(before: int | None, after: int | None) -> int | None:
    return None if before is None or after is None else after - before


def _tuple_delta(
    before: tuple[int, int] | None, after: tuple[int, int] | None
) -> tuple[int | None, int | None]:
    if before is None or after is None:
        return None, None
    return after[0] - before[0], after[1] - before[1]


def build_cache_status(*, cache_enabled: bool, redis_image: str = "redis:7-alpine") -> str:
    """按实际缓存开关生成环境描述，避免硬编码“优化前/后”。"""
    if cache_enabled:
        return (
            f"已接入 Redis 缓存（{redis_image}，REDIS_ENABLED=true）："
            "产品目录与会话列表采用 Cache-Aside 读取，写后删除对应缓存 key"
        )
    return (
        "本代码关闭 Redis 缓存（REDIS_ENABLED=false）：产品目录与会话列表均直连 PostgreSQL"
        "（同一优化后代码的缓存关闭对照）"
    )


def _float_or_zero(value: str | None) -> float:
    return float(value) if value not in (None, "") else 0.0


_TOTAL_ROW_NAMES = ("Total", "Aggregated")


def summarize_locust_stats(csv_path: Path) -> dict:
    """汇总 Locust 的 *_stats.csv：总体数字取 Total/Aggregated 行，明细按端点保留。"""
    with Path(csv_path).open("r", newline="", encoding="utf-8-sig") as fp:
        rows = list(csv.DictReader(fp))
    total = next((row for row in rows if row.get("Name") in _TOTAL_ROW_NAMES), None)
    if total is None:
        raise ValueError(f"Locust 统计文件缺少 Total/Aggregated 行：{csv_path}")

    endpoints = [
        {
            "name": row["Name"],
            "method": row.get("Type", ""),
            "requests": int(row["Request Count"]),
            "failures": int(row["Failure Count"]),
            "rps": _float_or_zero(row.get("Requests/s")),
            "p50_ms": _float_or_zero(row.get("50%")),
            "p95_ms": _float_or_zero(row.get("95%")),
            "p99_ms": _float_or_zero(row.get("99%")),
        }
        for row in rows
        if row.get("Name") not in _TOTAL_ROW_NAMES
    ]
    requests = int(total["Request Count"])
    failures = int(total["Failure Count"])
    return {
        "requests": requests,
        "failures": failures,
        "error_rate": failures / requests if requests else 0.0,
        "rps": _float_or_zero(total.get("Requests/s")),
        "p50_ms": _float_or_zero(total.get("50%")),
        "p95_ms": _float_or_zero(total.get("95%")),
        "p99_ms": _float_or_zero(total.get("99%")),
        "endpoints": endpoints,
    }


@dataclass(frozen=True)
class LocustLoad:
    """Locust 压力参数，打包传入避免命令构造函数参数过多。"""

    users: int
    spawn_rate: int
    run_time: str


def build_locust_command(
    *,
    locustfile: Path,
    host: str,
    load: LocustLoad,
    csv_prefix: Path,
) -> list[str]:
    """用隔离的 Python 3.14 环境调起 Locust，不改动项目 lock 与依赖。"""
    return [
        "uv", "run", "--no-project", "--default-index", _LOCUST_INDEX_URL,
        "--python", _LOCUST_PYTHON_VERSION, "--with", f"locust=={_LOCUST_VERSION}",
        "locust",
        "-f", str(locustfile),
        "--headless",
        "--users", str(load.users),
        "--spawn-rate", str(load.spawn_rate),
        "--run-time", load.run_time,
        "--host", host,
        "--csv", str(csv_prefix),
        "--csv-full-history",
        "--only-summary",
    ]


def build_uvicorn_command(
    *, python_executable: str, host: str, port: int, sys_platform: str
) -> list[str]:
    """Windows 需要显式 SelectorEventLoop；Linux CI 沿用 uvicorn 默认事件循环。"""
    cmd = [
        python_executable, "-m", "uvicorn", "app.main:app",
        "--host", host, "--port", str(port),
    ]
    if sys_platform == "win32":
        cmd += ["--loop", "asyncio:SelectorEventLoop"]
    cmd.append("--no-access-log")
    return cmd
