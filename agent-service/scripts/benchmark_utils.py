"""压测编排的纯逻辑工具：CSV/指标解析与可复现命令构造。"""
import csv
from pathlib import Path

METRIC_NAMES = (
    "db_pool_checked_out_connections",
    "db_pool_size",
    "db_pool_overflow",
    "active_sse_streams",
)


def parse_metrics(text: str) -> dict[str, float]:
    """从 Prometheus 文本格式中读取所需 gauge 的当前值。"""
    values: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, _, rest = line.partition(" ")
        if name in METRIC_NAMES:
            values[name] = float(rest.split()[0])
    return values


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


def build_locust_command(
    *,
    locustfile: Path,
    host: str,
    users: int,
    spawn_rate: int,
    run_time: str,
    csv_prefix: Path,
    index_url: str = "https://pypi.org/simple/",
    locust_version: str = "2.49.0",
    python_version: str = "3.14",
) -> list[str]:
    """用隔离的 Python 3.14 环境调起 Locust，不改动项目 lock 与依赖。"""
    return [
        "uv", "run", "--no-project", "--default-index", index_url,
        "--python", python_version, "--with", f"locust=={locust_version}",
        "locust",
        "-f", str(locustfile),
        "--headless",
        "--users", str(users),
        "--spawn-rate", str(spawn_rate),
        "--run-time", run_time,
        "--host", host,
        "--csv", str(csv_prefix),
        "--csv-full-history",
        "--only-summary",
    ]
