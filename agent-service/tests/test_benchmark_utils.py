"""压测工具纯逻辑单元测试：不依赖真实压测、Locust 或外部服务。"""
import csv
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

from scripts.benchmark_utils import (
    LocustLoad,
    build_locust_command,
    build_uvicorn_command,
    parse_metrics,
    summarize_locust_stats,
)


def test_parse_metrics_extracts_pool_and_stream_gauges():
    text = """# HELP db_pool_checked_out_connections 当前从数据库连接池检出的连接数
# TYPE db_pool_checked_out_connections gauge
db_pool_checked_out_connections 2.0
db_pool_size 2.0
db_pool_overflow 0.0
active_sse_streams 14.0
"""
    assert parse_metrics(text) == {
        "db_pool_checked_out_connections": 2.0,
        "db_pool_size": 2.0,
        "db_pool_overflow": 0.0,
        "active_sse_streams": 14.0,
    }


def test_summarize_locust_stats_uses_total_row_and_keeps_endpoints(tmp_path: Path):
    csv_path = tmp_path / "locust_stats.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=[
            "Type", "Name", "Request Count", "Failure Count", "Requests/s",
            "50%", "95%", "99%",
        ])
        writer.writeheader()
        writer.writerow({
            "Type": "GET", "Name": "/api/v1/products",
            "Request Count": "80", "Failure Count": "0", "Requests/s": "2.0",
            "50%": "10", "95%": "20", "99%": "30",
        })
        writer.writerow({
            "Type": "GET", "Name": "/api/v1/chat-threads",
            "Request Count": "20", "Failure Count": "5", "Requests/s": "0.5",
            "50%": "15", "95%": "40", "99%": "60",
        })
        writer.writerow({
            "Type": "", "Name": "Total",
            "Request Count": "100", "Failure Count": "5", "Requests/s": "2.5",
            "50%": "12", "95%": "25", "99%": "45",
        })

    summary = summarize_locust_stats(csv_path)
    assert summary["requests"] == 100
    assert summary["failures"] == 5
    assert summary["error_rate"] == pytest.approx(0.05)
    assert summary["rps"] == pytest.approx(2.5)
    assert summary["p50_ms"] == pytest.approx(12.0)
    assert summary["p95_ms"] == pytest.approx(25.0)
    assert summary["p99_ms"] == pytest.approx(45.0)
    assert len(summary["endpoints"]) == 2


def test_summarize_locust_stats_accepts_aggregated_row(tmp_path: Path):
    """Locust 2.49 的 CSV 汇总行名为 Aggregated。"""
    csv_path = tmp_path / "locust_stats.csv"
    csv_path.write_text(
        "Type,Name,Request Count,Failure Count,Requests/s,50%,95%,99%\n"
        ",Aggregated,42,1,1.4,5,9,12\n",
        encoding="utf-8",
    )
    summary = summarize_locust_stats(csv_path)
    assert summary["requests"] == 42
    assert summary["failures"] == 1
    assert summary["p99_ms"] == 12.0
    assert summary["endpoints"] == []


def test_summarize_locust_stats_rejects_missing_total_row(tmp_path: Path):
    csv_path = tmp_path / "empty_stats.csv"
    csv_path.write_text("Type,Name,Request Count\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Total"):
        summarize_locust_stats(csv_path)


def test_build_locust_command_uses_isolated_python314_and_headless_flags():
    cmd = build_locust_command(
        locustfile=Path("scripts/locustfile.py"),
        host="http://127.0.0.1:58101",
        load=LocustLoad(users=30, spawn_rate=10, run_time="45s"),
        csv_prefix=Path("benchmarks/results/before/locust"),
    )
    assert cmd[:4] == ["uv", "run", "--no-project", "--default-index"]
    assert "https://pypi.org/simple/" in cmd
    assert "--python" in cmd and "3.14" in cmd
    assert "--with" in cmd and "locust==2.49.0" in cmd
    assert "locust" in cmd
    tail = cmd[cmd.index("locust") + 1:]
    assert "-f" in tail and Path(tail[tail.index("-f") + 1]) == Path("scripts/locustfile.py")
    assert "--headless" in tail
    assert tail[tail.index("--users") + 1] == "30"
    assert tail[tail.index("--spawn-rate") + 1] == "10"
    assert tail[tail.index("--run-time") + 1] == "45s"
    assert tail[tail.index("--host") + 1] == "http://127.0.0.1:58101"
    assert "--csv" in tail


@pytest.mark.parametrize(
    ("sys_platform", "expect_selector_loop"),
    [("win32", True), ("linux", False)],
)
def test_build_uvicorn_command_only_forces_selector_loop_on_windows(
    sys_platform: str, expect_selector_loop: bool
):
    cmd = build_uvicorn_command(
        python_executable="python", host="127.0.0.1", port=58101, sys_platform=sys_platform
    )
    assert cmd[:6] == ["python", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1"]
    assert "--port" in cmd and cmd[cmd.index("--port") + 1] == "58101"
    assert ("--loop" in cmd) is expect_selector_loop
    if expect_selector_loop:
        assert cmd[cmd.index("--loop") + 1] == "asyncio:SelectorEventLoop"
    assert "--no-access-log" in cmd


@pytest.mark.parametrize(
    ("sys_platform", "expect_proxy"),
    [("win32", True), ("linux", False)],
)
def test_no_proxy_env_only_sets_local_proxy_on_windows(
    monkeypatch: pytest.MonkeyPatch, sys_platform: str, expect_proxy: bool
):
    from scripts import run_benchmark

    monkeypatch.setattr(run_benchmark.sys, "platform", sys_platform)
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    env = run_benchmark._no_proxy_env(extra_proxy=True)
    assert (env.get("HTTP_PROXY") == "http://127.0.0.1:7890") is expect_proxy
    assert (env.get("HTTPS_PROXY") == "http://127.0.0.1:7890") is expect_proxy
    assert env["NO_PROXY"] == "localhost,127.0.0.1"
    assert env["PYTHONUTF8"] == "1"
