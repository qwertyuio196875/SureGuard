"""性能回归比较：只依赖标准库，按基线容差判断延迟分位数与错误率。

退出码契约：
  0  全部场景的延迟分位数与错误率在容差内；
  1  发现回归：至少一个场景的一项指标超出容差，stdout 与 JSON/Markdown 报告
     明确列出场景名、指标名、基线值、实测值、允许上限与超出幅度；
  2  输入缺失或格式错误（基线/当前结果文件缺失、JSON 语法损坏、必需字段缺失、
     字段类型不对或为负数、基线中的场景端点在当前结果中缺失），stderr 给出中文原因。
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = _REPO_ROOT / "benchmarks" / "perf-baseline.json"
LATENCY_METRICS = ("p50_ms", "p95_ms", "p99_ms")
CHECK_METRICS = ("error_rate", *LATENCY_METRICS)


class InputError(ValueError):
    """预期内的输入错误，由 CLI 转换为退出码 2 与中文提示。"""


def _require(mapping: dict[str, object], key: str, path: str) -> object:
    if key not in mapping:
        raise InputError(f"{path} 缺少必需字段：{key}")
    return mapping[key]


def _number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{label} 类型错误：需为非负数值，实际为 {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise InputError(f"{label} 不能为负数或非有限值：{value!r}")
    return number


def _validate_dict(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise InputError(f"{label} 格式错误：应为 JSON 对象")
    return value


def _validate_tolerance(tolerance: object) -> dict[str, float]:
    _validate_dict(tolerance, "容差 tolerance")
    return {
        key: _number(_require(tolerance, key, "tolerance"), f"tolerance.{key}")
        for key in ("latency_rel_tolerance", "latency_abs_ms_floor", "error_rate_abs_tolerance")
    }


def _validate_metrics(item: object, label: str, *, endpoint: bool) -> dict[str, float]:
    block = _validate_dict(item, label)
    result: dict[str, float] = {}
    for metric in CHECK_METRICS:
        if endpoint and metric == "error_rate" and "error_rate" not in block:
            # Locust 单端点汇总没有 error_rate，按 failures / requests 推导（0–1 比率）
            requests = _number(_require(block, "requests", label), f"{label}.requests")
            failures = _number(_require(block, "failures", label), f"{label}.failures")
            result[metric] = failures / requests if requests else 0.0
        else:
            result[metric] = _number(_require(block, metric, label), f"{label}.{metric}")
    return result


def _validate_baseline(baseline: object) -> tuple[dict[str, float], dict[str, dict[str, float]], dict[str, float]]:
    root = _validate_dict(baseline, "基线文件")
    metrics = _validate_dict(_require(root, "metrics", "基线文件"), "基线 metrics")
    overall = _validate_metrics(
        _require(metrics, "overall", "基线 metrics"), "基线 metrics.overall", endpoint=False
    )
    endpoints_raw = _validate_dict(
        _require(metrics, "endpoints", "基线 metrics"), "基线 metrics.endpoints"
    )
    endpoints = {
        str(name): _validate_metrics(item, f"基线场景 {name}", endpoint=False)
        for name, item in endpoints_raw.items()
    }
    tolerance = _validate_tolerance(_require(root, "tolerance", "基线文件"))
    return overall, endpoints, tolerance


def _validate_current(current: object, expected_names: list[str]) -> tuple[dict[str, float], dict[str, dict[str, float]]]:
    root = _validate_dict(current, "当前结果文件")
    overall = _validate_metrics(root, "当前结果 overall", endpoint=False)
    raw_endpoints = _require(root, "endpoints", "当前结果文件")
    if not isinstance(raw_endpoints, list):
        raise InputError("当前结果 endpoints 格式错误：应为端点对象数组")
    endpoints: dict[str, dict] = {}
    for item in raw_endpoints:
        entry = _validate_dict(item, "当前结果端点")
        name = _require(entry, "name", "当前结果端点")
        if not isinstance(name, str) or not name:
            raise InputError(f"当前结果端点 name 类型错误：{name!r}")
        endpoints[name] = _validate_metrics(entry, f"当前结果场景 {name}", endpoint=True)
    missing = [name for name in expected_names if name not in endpoints]
    if missing:
        raise InputError(f"当前结果缺失基线场景端点：{', '.join(missing)}")
    return overall, endpoints


def _limit(base: float, metric: str, tolerance: dict) -> float:
    if metric == "error_rate":
        return base + tolerance["error_rate_abs_tolerance"]
    return max(
        base * (1 + tolerance["latency_rel_tolerance"]),
        base + tolerance["latency_abs_ms_floor"],
    )


def compare_performance(baseline: dict, current: dict) -> dict:
    """返回结构化比较结果；非法输入抛 InputError（由 CLI 转为退出码 2）。"""
    base_overall, base_endpoints, tolerance = _validate_baseline(baseline)
    cur_overall, cur_endpoints = _validate_current(current, list(base_endpoints))
    scenarios = [("overall", base_overall, cur_overall)]
    scenarios += [(name, base_endpoints[name], cur_endpoints[name]) for name in sorted(base_endpoints)]

    checks: list[dict] = []
    for scenario, base_metrics, cur_metrics in scenarios:
        for metric in CHECK_METRICS:
            base_value = base_metrics[metric]
            cur_value = cur_metrics[metric]
            limit = _limit(base_value, metric, tolerance)
            excess = cur_value - limit
            passed = excess <= 1e-9
            checks.append({
                "scenario": scenario,
                "metric": metric,
                "baseline": base_value,
                "current": cur_value,
                "limit": limit,
                "excess": round(max(0.0, excess), 6),
                "status": "PASS" if passed else "FAIL",
            })
    violations = [check for check in checks if check["status"] == "FAIL"]
    return {
        "passed": not violations,
        "tolerance": tolerance,
        "checks": checks,
        "violations": violations,
    }


def _format_value(metric: str, value: float) -> str:
    if metric == "error_rate":
        return f"{value * 100:.2f}%"
    return f"{value:.1f}ms"


def _format_excess(check: dict) -> str:
    if check["status"] == "PASS":
        return "-"
    if check["metric"] == "error_rate":
        return f"+{check['excess'] * 100:.2f} 个百分点"
    return f"+{check['excess']:.1f}ms"


def render_markdown(result: dict) -> str:
    lines = [
        f"# 性能回归比较结果：{'PASS' if result['passed'] else 'FAIL'}",
        "",
        "- 判断口径：延迟上限 = max(基线 × (1 + rel), 基线 + abs_ms_floor)；"
        "错误率上限 = 基线 + error_rate_abs_tolerance；RPS 仅作参考不单独判失败。",
        "- 容差：" + json.dumps(result["tolerance"], ensure_ascii=False),
        "",
        "| 场景 | 指标 | 基线 | 实测 | 允许上限 | 超出幅度 | 结论 |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for check in result["checks"]:
        metric = check["metric"]
        lines.append(
            f"| {check['scenario']} | {metric} | "
            f"{_format_value(metric, check['baseline'])} | "
            f"{_format_value(metric, check['current'])} | "
            f"{_format_value(metric, check['limit'])} | "
            f"{_format_excess(check)} | {check['status']} |"
        )
    lines += ["", f"- 共 {len(result['checks'])} 项检查，"
                  f"通过 {len(result['checks']) - len(result['violations'])} 项，"
                  f"回归 {len(result['violations'])} 项。", ""]
    if result["violations"]:
        lines.append("## 回归明细")
        lines.append("")
        for check in result["violations"]:
            metric = check["metric"]
            lines.append(
                f"- 场景 `{check['scenario']}` 指标 `{metric}`："
                f"基线 {_format_value(metric, check['baseline'])}，"
                f"实测 {_format_value(metric, check['current'])}，"
                f"允许上限 {_format_value(metric, check['limit'])}，"
                f"超出幅度 {_format_excess(check)}"
            )
        lines.append("")
    return "\n".join(lines)


def _load_json(path: Path, label: str) -> dict:
    if not path.is_file():
        raise InputError(f"{label}文件不存在：{path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InputError(f"{label} JSON 格式错误：{path}（{exc.msg}）") from exc
    except UnicodeDecodeError as exc:
        raise InputError(f"{label} 编码错误：{path}（需 UTF-8）") from exc
    except OSError as exc:
        raise InputError(f"{label}无法读取：{path}（{exc.strerror}）") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按性能基线容差比较最新 Locust 结果")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE,
                        help="基线 JSON 路径，默认 benchmarks/perf-baseline.json")
    parser.add_argument("--current", type=Path, required=True,
                        help="当前 locust_summary.json 路径，或 run_benchmark 结果目录")
    parser.add_argument("--json-out", type=Path,
                        help="JSON 报告输出路径，默认写入当前结果目录 comparison.json")
    parser.add_argument("--md-out", type=Path,
                        help="Markdown 报告输出路径，默认写入当前结果目录 comparison.md")
    args = parser.parse_args(argv)
    # Windows 控制台默认 GBK，强制 UTF-8 以免中文报告/错误原因乱码
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        baseline = _load_json(args.baseline, "基线")
        current_dir = args.current if args.current.is_dir() else args.current.parent
        current_path = args.current / "locust_summary.json" if args.current.is_dir() else args.current
        current = _load_json(current_path, "当前结果")
        result = compare_performance(baseline, current)
        json_out = args.json_out or current_dir / "comparison.json"
        md_out = args.md_out or current_dir / "comparison.md"
        report_md = render_markdown(result)
        json_out.parent.mkdir(parents=True, exist_ok=True)
        md_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        md_out.write_text(report_md, encoding="utf-8")
        print(report_md)
        print(f"[compare-perf] 报告已写入 {json_out} 与 {md_out}")
        return 0 if result["passed"] else 1
    except InputError as exc:
        print(f"[compare-perf] 输入错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
