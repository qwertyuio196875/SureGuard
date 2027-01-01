"""从工单 07 的优化后压测结果生成仓库内性能回归基线 JSON。"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPTS_DIR.parent.parent
DEFAULT_RESULTS_DIR = _REPO_ROOT / "benchmarks" / "results" / "after"
DEFAULT_OUT = _REPO_ROOT / "benchmarks" / "perf-baseline.json"

# 来源：benchmarks/perf-regression.md 中 4 个校准样本（after + perf_calib_1..3）的实测波动。
DEFAULT_TOLERANCE = {
    "latency_rel_tolerance": 0.7,
    "latency_abs_ms_floor": 4.0,
    "error_rate_abs_tolerance": 0.01,
    "formula": (
        "延迟上限 = max(基线 * (1 + latency_rel_tolerance), 基线 + latency_abs_ms_floor)；"
        "错误率上限 = 基线 + error_rate_abs_tolerance（比率，0.01 = 1 个百分点）"
    ),
}


def _metric_block(item: dict, *, endpoint: bool) -> dict:
    if endpoint:
        requests = item["requests"]
        error_rate = item["failures"] / requests if requests else 0.0
    else:
        error_rate = item["error_rate"]
    return {
        "error_rate": error_rate,
        "p50_ms": item["p50_ms"],
        "p95_ms": item["p95_ms"],
        "p99_ms": item["p99_ms"],
        "rps": item["rps"],
    }


def build_baseline(
    locust_summary: dict, environment: dict, scenario: dict, tolerance: dict
) -> dict:
    """把一次 Locust 汇总与环境采集结果组装为提交版基线 dict（纯函数）。"""
    machine = environment.get("machine", {})
    postgres = environment.get("postgres_container", {})
    redis = environment.get("redis", {})
    env_block = {
        "os": machine.get("os"),
        "platform": machine.get("platform"),
        "cpu_count": machine.get("cpu_count"),
        "total_memory_bytes": machine.get("total_memory_bytes"),
        "python_version": machine.get("python_version"),
        "postgres_image": postgres.get("image"),
        "redis_image": redis.get("image"),
        "cache_enabled": redis.get("enabled"),
        "app_pool_config": environment.get("app_pool_config", {}),
        "git_commit": environment.get("git", {}).get("commit"),
        "collected_at_utc": environment.get("collected_at_utc"),
    }
    return {
        "schema_version": 1,
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": "benchmarks/results/after/locust_summary.json",
        "environment": env_block,
        "scenario": dict(scenario),
        "metrics": {
            "overall": _metric_block(locust_summary, endpoint=False),
            "endpoints": {
                item["name"]: _metric_block(item, endpoint=True)
                for item in locust_summary["endpoints"]
            },
        },
        "tolerance": dict(tolerance),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从优化后压测结果生成性能基线 JSON")
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR,
                        help="压测结果目录，默认 benchmarks/results/after")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help="输出路径，默认 benchmarks/perf-baseline.json")
    parser.add_argument("--latency-rel-tolerance", type=float,
                        default=DEFAULT_TOLERANCE["latency_rel_tolerance"])
    parser.add_argument("--latency-abs-ms-floor", type=float,
                        default=DEFAULT_TOLERANCE["latency_abs_ms_floor"])
    parser.add_argument("--error-rate-abs-tolerance", type=float,
                        default=DEFAULT_TOLERANCE["error_rate_abs_tolerance"])
    args = parser.parse_args(argv)

    summary = json.loads((args.results_dir / "locust_summary.json").read_text(encoding="utf-8"))
    environment = json.loads((args.results_dir / "environment.json").read_text(encoding="utf-8"))
    scenario = {
        **environment["locust_params"],
        "cache_enabled": environment["redis"]["enabled"],
        "container_images": {
            "postgres": environment["postgres_container"]["image"],
            "redis": environment["redis"]["image"],
        },
    }
    tolerance = {
        "latency_rel_tolerance": args.latency_rel_tolerance,
        "latency_abs_ms_floor": args.latency_abs_ms_floor,
        "error_rate_abs_tolerance": args.error_rate_abs_tolerance,
        "formula": DEFAULT_TOLERANCE["formula"],
    }
    baseline = build_baseline(summary, environment, scenario, tolerance)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[perf-baseline] 已写入 {args.out}（{len(baseline['metrics']['endpoints'])} 个场景端点）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
