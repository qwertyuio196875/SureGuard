"""perf 标记的 SSE 独立进程压测入口，默认 pytest 不执行。"""
import json
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.perf
def test_sse_concurrency_cli_completes_with_small_pool(tmp_path: Path):
    """独立进程导入 app 前设置小池，验证 SSE 流不持连接时 12 并发全部完成。"""
    service_dir = Path(__file__).resolve().parents[1]
    result_path = tmp_path / "sse_concurrency.json"
    command = [
        sys.executable, str(service_dir / "scripts" / "sse_concurrency.py"),
        "--result", str(result_path),
        "--concurrency", "12",
        "--pool-size", "2",
        "--max-overflow", "0",
        "--pool-timeout", "1.0",
        "--chunk-delay", "0.15",
        "--chunks", "4",
        "--request-timeout", "6.0",
    ]
    proc = subprocess.run(
        command, cwd=service_dir, capture_output=True, text=True, timeout=90
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result["concurrency"] == 12
    assert result["completed"] == 12, result
    assert result["failed"] == 0, result
    assert result["pool_timeout_failures"] == 0
    assert result["peak_db_pool_checked_out_connections"] <= 2
    assert result["peak_active_sse_streams"] >= 2
