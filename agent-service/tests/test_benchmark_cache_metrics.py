"""run_benchmark 缓存窗口指标与复现命令的纯逻辑单元测试（不依赖 Docker）。"""
import argparse
import sys

import pytest

from scripts.benchmark_utils import PgWindowStats, build_cache_status, compute_cache_window_metrics
from scripts.run_benchmark import build_benchmark_command

pytestmark = pytest.mark.unit

_METRICS_BEFORE = """# HELP cache_hits 缓存命中次数
# TYPE cache_hits counter
cache_hits_total 100.0
# TYPE cache_misses counter
cache_misses_total 40.0
# TYPE cache_invalidations counter
cache_invalidations_total 5.0
# TYPE cache_fallback_errors counter
cache_fallback_errors_total 1.0
"""

_METRICS_AFTER = """# HELP cache_hits 缓存命中次数
# TYPE cache_hits counter
cache_hits_total 250.0
# TYPE cache_misses counter
cache_misses_total 90.0
# TYPE cache_invalidations counter
cache_invalidations_total 12.0
# TYPE cache_fallback_errors counter
cache_fallback_errors_total 1.0
"""


def test_compute_cache_window_metrics_delta_and_hit_rate():
    stats = PgWindowStats(1200, 1350, (9000, 6000), (9500, 6100))
    result = compute_cache_window_metrics(
        _METRICS_BEFORE, _METRICS_AFTER, stats, cache_enabled=True
    )

    assert result["cache_enabled"] is True
    assert result["cache_hits_delta"] == 150.0
    assert result["cache_misses_delta"] == 50.0
    assert result["cache_hit_rate"] == 0.75
    assert result["cache_invalidations_delta"] == 7.0
    assert result["cache_fallback_errors_delta"] == 0.0
    assert result["db_xact_commit_before"] == 1200
    assert result["db_xact_commit_after"] == 1350
    assert result["db_xact_delta"] == 150
    assert result["db_sql_calls_delta"] == 500
    assert result["db_sql_select_calls_delta"] == 100


def test_compute_cache_window_metrics_no_cache_calls():
    result = compute_cache_window_metrics(
        "cache_hits_total 0.0\ncache_misses_total 0.0\n",
        "cache_hits_total 0.0\ncache_misses_total 0.0\n",
        PgWindowStats(100, 118),
        cache_enabled=False,
    )

    assert result["cache_enabled"] is False
    assert result["cache_hits_delta"] == 0.0
    assert result["cache_misses_delta"] == 0.0
    assert result["cache_hit_rate"] is None
    assert result["db_xact_delta"] == 18
    assert result["db_sql_calls_delta"] is None
    assert result["db_sql_select_calls_delta"] is None


def test_build_cache_status_reflects_actual_flag():
    enabled = build_cache_status(cache_enabled=True)
    disabled = build_cache_status(cache_enabled=False)

    assert "REDIS_ENABLED=true" in enabled
    assert "Redis" in enabled
    assert "REDIS_ENABLED=false" in disabled
    assert "优化前基线" not in disabled
    assert "PostgreSQL" in disabled


def _args(**overrides):
    defaults = dict(
        tag="after",
        users=30,
        spawn_rate=10,
        run_time="45s",
        app_port=58101,
        db_port=55432,
        container_name="sureguard-bench-pg",
        sse_concurrency=16,
        sse_pool_size=2,
        sse_max_overflow=0,
        sse_pool_timeout=2.0,
        sse_chunk_delay=0.25,
        sse_chunks=8,
        keep_container=False,
        cache_enabled=True,
        redis_port=56379,
        redis_container_name="sureguard-bench-redis",
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def test_build_benchmark_command_cache_on_and_off():
    on = build_benchmark_command(_args(cache_enabled=True))
    off = build_benchmark_command(_args(tag="after_cache_off", cache_enabled=False))

    assert sys.executable in on
    assert "--cache-enabled" in on
    assert "--redis-port 56379" in on
    assert "sureguard-bench-redis" in on
    assert "--no-cache-enabled" in off
    assert "--cache-enabled" not in off.replace("--no-cache-enabled", "")
    assert "--tag after_cache_off" in off
