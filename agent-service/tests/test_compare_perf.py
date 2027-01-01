"""性能基线生成与回归比较的纯逻辑单元测试：不触发真实压测或 Docker。"""
import copy
import json
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

from scripts import compare_perf, perf_baseline

REPO_ROOT = Path(__file__).resolve().parents[2]
AFTER_DIR = REPO_ROOT / "benchmarks" / "results" / "after"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "perf.yml"

TOLERANCE = {
    "latency_rel_tolerance": 0.7,
    "latency_abs_ms_floor": 4.0,
    "error_rate_abs_tolerance": 0.01,
}


def make_baseline() -> dict:
    return {
        "schema_version": 1,
        "environment": {"os": "Windows 11", "cache_enabled": True},
        "scenario": {"users": 30, "spawn_rate": 10, "run_time": "45s"},
        "metrics": {
            "overall": {
                "error_rate": 0.0, "p50_ms": 5.0, "p95_ms": 12.0, "p99_ms": 16.0,
                "rps": 126.0,
            },
            "endpoints": {
                "GET /api/v1/chat-threads": {
                    "error_rate": 0.0, "p50_ms": 4.0, "p95_ms": 9.0, "p99_ms": 13.0,
                    "rps": 52.0,
                },
                "POST /api/v1/chat-threads": {
                    "error_rate": 0.0, "p50_ms": 9.0, "p95_ms": 15.0, "p99_ms": 20.0,
                    "rps": 7.0,
                },
            },
        },
        "tolerance": dict(TOLERANCE),
    }


def make_current(baseline: dict) -> dict:
    """从基线构造等价的 Locust 汇总格式（端点按列表、错误率按 failures/requests 推导）。"""
    overall = baseline["metrics"]["overall"]
    endpoints = []
    for name, item in baseline["metrics"]["endpoints"].items():
        endpoints.append({
            "name": name,
            "requests": 100,
            "failures": round(item["error_rate"] * 100),
            "rps": item["rps"],
            "p50_ms": item["p50_ms"],
            "p95_ms": item["p95_ms"],
            "p99_ms": item["p99_ms"],
        })
    return {
        "requests": 5700,
        "failures": round(overall["error_rate"] * 5700),
        "error_rate": overall["error_rate"],
        "rps": overall["rps"],
        "p50_ms": overall["p50_ms"],
        "p95_ms": overall["p95_ms"],
        "p99_ms": overall["p99_ms"],
        "endpoints": endpoints,
    }


def write_json(path: Path, payload: dict | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def run_cli(tmp_path: Path, baseline, current, *, baseline_name="baseline.json",
            current_name="locust_summary.json"):
    base_path = write_json(tmp_path / baseline_name, baseline)
    cur_path = write_json(tmp_path / "run" / current_name, current)
    json_out = tmp_path / "run" / "comparison.json"
    md_out = tmp_path / "run" / "comparison.md"
    code = compare_perf.main([
        "--baseline", str(base_path),
        "--current", str(cur_path),
        "--json-out", str(json_out),
        "--md-out", str(md_out),
    ])
    return code, json_out, md_out


def test_baseline_self_and_within_tolerance_pass(tmp_path: Path, capsys):
    baseline = make_baseline()
    current = make_current(baseline)
    result = compare_perf.compare_performance(baseline, current)
    assert result["passed"] is True
    assert result["violations"] == []

    # 略超基线但在容差内：延迟 +2ms、错误率 +0.005
    current["p95_ms"] += 2.0
    current["error_rate"] = 0.005
    current["endpoints"][1]["p99_ms"] += 2.0
    current["endpoints"][1]["failures"] = 1
    code, json_out, md_out = run_cli(tmp_path, baseline, current)
    assert code == 0
    assert json.loads(json_out.read_text(encoding="utf-8"))["passed"] is True
    assert "PASS" in md_out.read_text(encoding="utf-8")
    assert "回归明细" not in capsys.readouterr().out


def test_latency_exceeded_overall_and_endpoint_fails_with_details(tmp_path: Path, capsys):
    baseline = make_baseline()
    current = make_current(baseline)
    current["p95_ms"] = 30.0  # 上限 12*1.7=20.4
    current["endpoints"][1]["p99_ms"] = 45.0  # 上限 20*1.7=34.0
    result = compare_perf.compare_performance(baseline, current)
    assert result["passed"] is False
    pairs = {(v["scenario"], v["metric"]) for v in result["violations"]}
    assert ("overall", "p95_ms") in pairs
    assert ("POST /api/v1/chat-threads", "p99_ms") in pairs

    code, json_out, md_out = run_cli(tmp_path, baseline, current)
    assert code == 1
    report = json.loads(json_out.read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert len(report["violations"]) == 2
    stdout = capsys.readouterr().out
    md = md_out.read_text(encoding="utf-8")
    for text in (stdout, md):
        assert "overall" in text and "p95_ms" in text
        assert "POST /api/v1/chat-threads" in text and "p99_ms" in text
        assert "20.4" in text and "34.0" in text
        assert "超出幅度" in text


def test_error_rate_exceeded_fails(tmp_path: Path):
    baseline = make_baseline()
    current = make_current(baseline)
    current["error_rate"] = 0.2
    current["failures"] = 1140
    current["endpoints"][0]["failures"] = 30  # 端点错误率 0.3，上限 0.01
    code, json_out, md_out = run_cli(tmp_path, baseline, current)
    assert code == 1
    report = json.loads(json_out.read_text(encoding="utf-8"))
    scenarios = {(v["scenario"], v["metric"]) for v in report["violations"]}
    assert ("overall", "error_rate") in scenarios
    assert ("GET /api/v1/chat-threads", "error_rate") in scenarios
    assert "error_rate" in md_out.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("case", "mutate", "expected"),
    [
        ("基线文件不存在", None, "基线文件不存在"),
        ("基线非法 JSON", "invalid_json", "JSON 格式错误"),
        ("基线缺 metrics", "missing_metrics", "缺少必需字段"),
        ("基线字段类型错", "wrong_type", "类型错误"),
        ("基线负数", "negative", "不能为负数"),
    ],
)
def test_invalid_baseline_returns_2(tmp_path: Path, capsys, case, mutate, expected):
    baseline = make_baseline()
    current = make_current(baseline)
    base_path = tmp_path / "baseline.json"
    if mutate is None:
        base_path = tmp_path / "not_exists.json"
    elif mutate == "invalid_json":
        write_json(base_path, "{not json")
    else:
        if mutate == "missing_metrics":
            del baseline["metrics"]
        elif mutate == "wrong_type":
            baseline["metrics"]["overall"]["p95_ms"] = "fast"
        elif mutate == "negative":
            baseline["tolerance"]["latency_abs_ms_floor"] = -1
        write_json(base_path, baseline)
    cur_path = write_json(tmp_path / "locust_summary.json", current)
    code = compare_perf.main([
        "--baseline", str(base_path), "--current", str(cur_path),
        "--json-out", str(tmp_path / "comparison.json"),
        "--md-out", str(tmp_path / "comparison.md"),
    ])
    assert code == 2
    err = capsys.readouterr().err
    assert expected in err, f"{case}: {err}"
    assert "Traceback" not in err


@pytest.mark.parametrize("case", ["missing", "corrupt", "wrong_type"])
def test_invalid_current_returns_2(tmp_path: Path, capsys, case):
    baseline = make_baseline()
    base_path = write_json(tmp_path / "baseline.json", baseline)
    cur_path = tmp_path / "locust_summary.json"
    if case == "missing":
        cur_path = tmp_path / "no_summary.json"
    elif case == "corrupt":
        write_json(cur_path, "[]")
    else:
        current = make_current(baseline)
        current["endpoints"][0]["p99_ms"] = None
        cur_path = write_json(cur_path, current)
    code = compare_perf.main(["--baseline", str(base_path), "--current", str(cur_path)])
    assert code == 2
    assert "Traceback" not in capsys.readouterr().err


def test_missing_scenario_returns_2_with_name(tmp_path: Path, capsys):
    baseline = make_baseline()
    current = make_current(baseline)
    current["endpoints"] = [e for e in current["endpoints"]
                            if e["name"] != "POST /api/v1/chat-threads"]
    code, _, _ = run_cli(tmp_path, baseline, current)
    assert code == 2
    err = capsys.readouterr().err
    assert "POST /api/v1/chat-threads" in err
    assert "缺失" in err


def test_current_accepts_result_directory(tmp_path: Path):
    baseline = make_baseline()
    current = make_current(baseline)
    base_path = write_json(tmp_path / "baseline.json", baseline)
    run_dir = tmp_path / "perf-ci"
    write_json(run_dir / "locust_summary.json", current)
    code = compare_perf.main(["--baseline", str(base_path), "--current", str(run_dir)])
    assert code == 0
    assert (run_dir / "comparison.json").is_file()
    assert (run_dir / "comparison.md").is_file()


def test_build_baseline_from_after_result():
    summary = json.loads((AFTER_DIR / "locust_summary.json").read_text(encoding="utf-8"))
    environment = json.loads((AFTER_DIR / "environment.json").read_text(encoding="utf-8"))
    scenario = {**environment["locust_params"], "cache_enabled": environment["redis"]["enabled"]}
    baseline = perf_baseline.build_baseline(summary, environment, scenario, TOLERANCE)
    assert baseline["schema_version"] == 1
    assert baseline["scenario"]["users"] == 30
    assert baseline["scenario"]["run_time"] == "45s"
    assert baseline["environment"]["os"] == "Windows 11"
    assert baseline["environment"]["cache_enabled"] is True
    assert baseline["environment"]["postgres_image"] == "postgres:16"
    assert baseline["environment"]["redis_image"] == "redis:7-alpine"
    assert baseline["metrics"]["overall"]["error_rate"] == 0.0
    assert baseline["metrics"]["overall"]["p95_ms"] == 12.0
    assert len(baseline["metrics"]["endpoints"]) == 7
    endpoint = baseline["metrics"]["endpoints"]["GET /api/v1/products"]
    assert endpoint["error_rate"] == 0.0
    assert endpoint["p99_ms"] == 13.0
    assert baseline["tolerance"] == TOLERANCE


def test_perf_workflow_is_manual_or_scheduled_only_and_uploads_always():
    workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    triggers = workflow[True] if True in workflow else workflow["on"]
    assert "workflow_dispatch" in triggers
    assert "schedule" in triggers
    assert "pull_request" not in triggers
    assert "push" not in triggers
    job = workflow["jobs"]["perf-regression"]
    assert job.get("timeout-minutes") == 20
    steps = job["steps"]
    uploads = [step for step in steps if "upload-artifact" in step.get("uses", "")]
    assert uploads
    assert all(step.get("if") == "always()" for step in uploads)
    assert all(not step.get("continue-on-error") for step in steps)
    summary = [step for step in steps if "GITHUB_STEP_SUMMARY" in step.get("run", "")]
    assert summary and all(step.get("if", "").startswith("always()") for step in summary)


def test_ci_workflow_generates_and_uploads_allure_html():
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    workflow = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    job = workflow["jobs"]["functional-quality"]
    assert job.get("timeout-minutes") == 15
    steps = job["steps"]
    generate = [step for step in steps if step.get("name") == "Generate Allure report"]
    assert generate and generate[0].get("if") == "always()"
    assert "allure generate allure-results --clean -o allure-report" in generate[0]["run"]
    html_upload = [step for step in steps if step.get("name") == "Upload Allure HTML report"]
    assert html_upload and html_upload[0].get("if") == "always()"
    assert html_upload[0]["with"]["name"] == "allure-report"
    assert "agent-service/allure-report/" in html_upload[0]["with"]["path"]
    raw_upload = [step for step in steps if step.get("name") == "Upload Allure results"]
    assert raw_upload and raw_upload[0]["with"]["name"] == "allure-results"
