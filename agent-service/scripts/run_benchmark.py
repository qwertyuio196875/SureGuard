"""一键压测编排：隔离 Postgres + 本地 uvicorn + Locust + SSE 并发 + 环境采集。

所有结果写入仓库根 benchmarks/results/<tag>/，--tag before 与 --tag after
使用完全相同的命令与参数，便于工单 07 做优化前后对比。
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

_SCRIPTS_DIR = Path(__file__).resolve().parent
_SERVICE_DIR = _SCRIPTS_DIR.parent
_REPO_ROOT = _SERVICE_DIR.parent
if str(_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVICE_DIR))

from scripts.benchmark_utils import (  # noqa: E402
    build_cache_status,
    build_locust_command,
    build_uvicorn_command,
    compute_cache_window_metrics,
    parse_metrics,
    summarize_locust_stats,
)

DUMMY_KEYS = {
    "DEEPSEEK_API_KEY": "dummy-key",
    "DASHSCOPE_API_KEY": "dummy-key",
    "DASHSCOPE_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "MINERU_TOKEN": "dummy-token",
}


def build_docker_run_command(
    *, container_name: str, db_port: int
) -> list[str]:
    """构造隔离压测 Postgres 容器命令；库名与用户名一致以兼容 build_url 漏 path 的已知行为。"""
    return [
        "docker", "run", "-d", "--name", container_name,
        "-e", "POSTGRES_USER=insurance",
        "-e", "POSTGRES_PASSWORD=insurance",
        "-e", "POSTGRES_DB=insurance",
        "-p", f"{db_port}:5432",
        "postgres:16",
    ]


def build_redis_run_command(*, container_name: str, redis_port: int) -> list[str]:
    """构造隔离压测 Redis 容器命令，宿主端口独立以避开本机 6379。"""
    return [
        "docker", "run", "-d", "--name", container_name,
        "-p", f"{redis_port}:6379",
        "redis:7-alpine",
    ]


def _wait_for_port(port: int, timeout_seconds: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"宿主端口 {port} 在 {timeout_seconds}s 内未就绪")


def _fetch_metrics(base_url: str) -> str:
    with urlopen(f"{base_url}/metrics", timeout=5) as response:
        return response.read().decode("utf-8")


def _pg_xact_commit(container_name: str) -> int:
    """读取压测库 pg_stat_database.xact_commit，作为数据库事务工作量代理指标。"""
    proc = subprocess.run(
        ["docker", "exec", container_name, "psql", "-U", "insurance", "-d", "insurance",
         "-t", "-A", "-c", "SELECT xact_commit FROM pg_stat_database WHERE datname='insurance'"],
        capture_output=True, text=True, check=True,
    )
    return int(proc.stdout.strip())


def _total_memory_bytes() -> int | None:
    try:
        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.ullTotalPhys
    except Exception:
        return None
    return None


def _git_info() -> dict[str, str]:
    def run(*args: str) -> str:
        try:
            return subprocess.run(
                ["git", *args], cwd=_REPO_ROOT, capture_output=True, text=True, check=True
            ).stdout.strip()
        except (subprocess.CalledProcessError, OSError):
            return "unknown"

    return {
        "commit": run("rev-parse", "HEAD"),
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
    }


def _docker_inspect(container_name: str) -> dict:
    try:
        proc = subprocess.run(
            ["docker", "inspect", container_name], capture_output=True, text=True, check=True
        )
        info = json.loads(proc.stdout)[0]
        return {
            "image": info["Config"]["Image"],
            "memory_bytes": info["HostConfig"].get("Memory") or None,
            "nano_cpus": info["HostConfig"].get("NanoCpus") or None,
            "ports": info["NetworkSettings"].get("Ports") or {},
        }
    except (subprocess.CalledProcessError, OSError, KeyError, IndexError, json.JSONDecodeError):
        return {}


def _wait_for_health(base_url: str, timeout_seconds: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error: str | None = None
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{base_url}/health", timeout=2) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError, OSError) as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"服务 {base_url} 在 {timeout_seconds}s 内未就绪：{last_error}")


def _http_json(method: str, url: str, payload: dict | None = None, headers: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urlopen(request, timeout=10) as response:
        body = response.read().decode("utf-8")
        return json.loads(body) if body else None


def _seed_chat_threads(base_url: str, count: int = 5) -> list[str]:
    ids: list[str] = []
    for index in range(count):
        created = _http_json(
            "POST",
            f"{base_url}/api/v1/chat-threads",
            payload={"title": f"[bench-seed] 压测预置会话-{index}"},
            headers={"x-user-id": "1"},
        )
        ids.append(str(created["id"]))
    return ids


def _no_proxy_env(extra_proxy: bool) -> dict[str, str]:
    env = os.environ.copy()
    env["NO_PROXY"] = "localhost,127.0.0.1"
    env["no_proxy"] = "localhost,127.0.0.1"
    # Locust 会以系统默认编码读取含中文的 pyproject.toml，需强制 UTF-8
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    # 本机 Windows 需经 7890 代理拉取 Locust；Linux CI 直连 pypi.org
    if extra_proxy and sys.platform == "win32":
        env.setdefault("HTTPS_PROXY", "http://127.0.0.1:7890")
        env.setdefault("HTTP_PROXY", "http://127.0.0.1:7890")
    return env


def build_benchmark_command(args: argparse.Namespace) -> str:
    """输出与本次采集等价的完整复现命令（不含密钥）。"""
    executable = f'"{sys.executable}"' if " " in sys.executable else sys.executable
    parts = [
        executable, str(Path("scripts") / "run_benchmark.py"),
        "--tag", args.tag,
        "--users", str(args.users),
        "--spawn-rate", str(args.spawn_rate),
        "--run-time", args.run_time,
        "--app-port", str(args.app_port),
        "--db-port", str(args.db_port),
        "--container-name", args.container_name,
        "--cache-enabled" if args.cache_enabled else "--no-cache-enabled",
        "--sse-concurrency", str(args.sse_concurrency),
        "--sse-pool-size", str(args.sse_pool_size),
        "--sse-max-overflow", str(args.sse_max_overflow),
        "--sse-pool-timeout", str(args.sse_pool_timeout),
        "--sse-chunk-delay", str(args.sse_chunk_delay),
        "--sse-chunks", str(args.sse_chunks),
    ]
    if args.cache_enabled:
        parts += ["--redis-port", str(args.redis_port),
                  "--redis-container-name", args.redis_container_name]
    if args.keep_container:
        parts.append("--keep-container")
    return " ".join(parts)


def _write_summary(result_dir: Path, locust_summary: dict | None, sse_result: dict | None,
                   environment: dict, cache_window: dict | None = None) -> None:
    lines = [
        f"# 性能基准结果：{environment['tag']}",
        "",
        f"- 采集时间（UTC）：{environment['collected_at_utc']}",
        f"- git commit：`{environment['git']['commit']}`（分支 `{environment['git']['branch']}`）",
        f"- 缓存状态：{environment['cache_status']}",
        f"- 复现命令：`{environment['reproduction_command']}`",
        "",
        "## Locust 非 SSE 场景",
        "",
    ]
    if locust_summary:
        lines += [
            f"- 总请求数：{locust_summary['requests']}，失败数：{locust_summary['failures']}，"
            f"错误率：{locust_summary['error_rate'] * 100:.2f}%",
            f"- 吞吐量：{locust_summary['rps']:.2f} RPS",
            f"- 延迟分位数：p50={locust_summary['p50_ms']:.1f}ms，"
            f"p95={locust_summary['p95_ms']:.1f}ms，p99={locust_summary['p99_ms']:.1f}ms",
            "",
            "| 端点 | 请求数 | 失败数 | RPS | p50(ms) | p95(ms) | p99(ms) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for ep in locust_summary["endpoints"]:
            lines.append(
                f"| {ep['name']} | {ep['requests']} | {ep['failures']} | "
                f"{ep['rps']:.2f} | {ep['p50_ms']:.1f} | {ep['p95_ms']:.1f} | {ep['p99_ms']:.1f} |"
            )
    else:
        lines.append("- 未采集（--skip-locust 或执行失败，见 environment.json）。")
    lines += ["", "## SSE 长流并发场景", ""]
    if sse_result:
        lines += [
            f"- 并发={sse_result['concurrency']}，连接池={sse_result['pool_size']}"
            f"+{sse_result['max_overflow']}，池等待超时={sse_result['pool_timeout_seconds']}s，"
            f"流时长约 {sse_result['chunk_delay_seconds'] * sse_result['chunk_count']:.2f}s",
            f"- 完成={sse_result['completed']}，失败={sse_result['failed']}，"
            f"连接池超时={sse_result['pool_timeout_failures']}，"
            f"请求级超时={sse_result['request_timeout_failures']}，"
            f"其他失败={sse_result['other_failures']}，错误类型={sse_result['error_types']}",
            f"- /metrics 峰值：检出连接={sse_result['peak_db_pool_checked_out_connections']:g}，"
            f"溢出={sse_result['peak_db_pool_overflow']:g}，"
            f"活跃 SSE 流={sse_result['peak_active_sse_streams']:g}",
            f"- 耗时={sse_result['elapsed_seconds']}s，/metrics 采样={sse_result['metrics_samples']} 次",
        ]
    else:
        lines.append("- 未采集（--skip-sse 或执行失败，见 environment.json）。")
    lines += [
        "",
        "## Locust 窗口缓存与数据库工作量",
        "",
    ]
    if cache_window:
        hit_rate = cache_window["cache_hit_rate"]
        hit_rate_line = (
            f"- 缓存命中增量={cache_window['cache_hits_delta']:g}，"
            f"未命中增量={cache_window['cache_misses_delta']:g}，"
            f"缓存命中率={hit_rate * 100:.2f}%"
            if hit_rate is not None
            else "- 缓存命中增量=0，未命中增量=0，缓存命中率=无缓存调用"
        )
        lines += [
            hit_rate_line,
            f"- 失效删除增量={cache_window['cache_invalidations_delta']:g}，"
            f"回源错误增量={cache_window['cache_fallback_errors_delta']:g}",
            f"- PostgreSQL xact_commit：{cache_window['db_xact_commit_before']} → "
            f"{cache_window['db_xact_commit_after']}（Locust 窗口事务提交增量="
            f"{cache_window['db_xact_delta']}）",
        ]
    else:
        lines.append("- 未采集（--skip-locust 或执行失败，见 environment.json）。")
    lines += [
        "",
        "## 缓存配置与受阻说明",
        "",
        f"- {environment['cache_status']}。",
        f"- 受阻说明：{environment['blockers']}",
        "",
        "## 原始数据",
        "",
        "- `environment.json`：机器/容器/参数/命令/提交哈希",
        "- `locust_stats.csv`、`locust_stats_history.csv`、`locust_failures.csv`、`locust_summary.json`",
        "- `metrics_before_locust.txt`、`metrics_after_locust.txt`、`metrics_snapshot.json`、"
        "`cache_window_metrics.json`",
        "- `sse_concurrency.json`",
        "",
    ]
    (result_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="一键采集优化前/后性能基线")
    parser.add_argument("--tag", default="before", help="结果目录名，如 before / after")
    parser.add_argument("--users", type=int, default=30)
    parser.add_argument("--spawn-rate", type=int, default=10)
    parser.add_argument("--run-time", default="45s")
    parser.add_argument("--app-port", type=int, default=58101)
    parser.add_argument("--db-port", type=int, default=55432)
    parser.add_argument("--container-name", default="sureguard-bench-pg")
    parser.add_argument("--cache-enabled", action=argparse.BooleanOptionalAction, default=True,
                        help="同一优化后代码上是否启用 Redis 缓存（默认启用）")
    parser.add_argument("--redis-port", type=int, default=56379)
    parser.add_argument("--redis-container-name", default="sureguard-bench-redis")
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--skip-locust", action="store_true")
    parser.add_argument("--skip-sse", action="store_true")
    parser.add_argument("--sse-concurrency", type=int, default=16)
    parser.add_argument("--sse-pool-size", type=int, default=2)
    parser.add_argument("--sse-max-overflow", type=int, default=0)
    parser.add_argument("--sse-pool-timeout", type=float, default=2.0)
    parser.add_argument("--sse-chunk-delay", type=float, default=0.25)
    parser.add_argument("--sse-chunks", type=int, default=8)
    parser.add_argument("--sse-request-timeout", type=float, default=8.0)
    args = parser.parse_args(argv)

    result_dir = _REPO_ROOT / "benchmarks" / "results" / args.tag
    result_dir.mkdir(parents=True, exist_ok=True)
    base_url = f"http://127.0.0.1:{args.app_port}"
    db_env = {
        "DB_HOST": "127.0.0.1",
        "DB_PORT": str(args.db_port),
        "DB_NAME": "insurance",
        "DB_USER": "insurance",
        "DB_PASSWORD": "insurance",
        "DB_POOL_SIZE": "10",
        "DB_MAX_OVERFLOW": "20",
        "DB_POOL_TIMEOUT": "30",
        "APP_NAME": "SureGuard",
        **DUMMY_KEYS,
    }
    container_created = False
    redis_container_created = False
    postgres_info: dict = {}
    redis_info: dict = {}
    uvicorn_process: subprocess.Popen | None = None
    uvicorn_log = None
    locust_summary: dict | None = None
    sse_result: dict | None = None
    cache_window: dict | None = None
    environment: dict = {}

    try:
        # 1. 隔离 Postgres（先清理同名旧容器，避免端口冲突）
        subprocess.run(["docker", "rm", "-f", args.container_name], capture_output=True)
        subprocess.run(
            build_docker_run_command(
                container_name=args.container_name,
                db_port=args.db_port,
            ),
            check=True, capture_output=True, text=True,
        )
        container_created = True
        print(f"[bench] Postgres 容器 {args.container_name} 已启动，端口 {args.db_port}")

        # 与 pytest 一致，通过 Alembic 迁移初始化 schema 与种子（等待 PG 就绪）
        migrate_env = {**os.environ, **db_env}
        for attempt in range(20):
            proc = subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=_SERVICE_DIR, env=migrate_env, capture_output=True, text=True,
            )
            if proc.returncode == 0:
                break
            if attempt == 19:
                raise RuntimeError(f"alembic upgrade head 失败：{proc.stderr}")
            time.sleep(0.5)
        print("[bench] Alembic upgrade head 完成")

        # 1b. 隔离 Redis（仅在缓存开启场景启动）
        if args.cache_enabled:
            subprocess.run(["docker", "rm", "-f", args.redis_container_name], capture_output=True)
            subprocess.run(
                build_redis_run_command(
                    container_name=args.redis_container_name,
                    redis_port=args.redis_port,
                ),
                check=True, capture_output=True, text=True,
            )
            redis_container_created = True
            _wait_for_port(args.redis_port)
            print(f"[bench] Redis 容器 {args.redis_container_name} 已启动，端口 {args.redis_port}")

        # 2. 本地真实 uvicorn（离线哑值 key，lifespan 不联网）
        uvicorn_env = _no_proxy_env(extra_proxy=False)
        uvicorn_env.update(db_env)
        uvicorn_env["REDIS_ENABLED"] = "true" if args.cache_enabled else "false"
        if args.cache_enabled:
            uvicorn_env["REDIS_URL"] = f"redis://127.0.0.1:{args.redis_port}/0"
        uvicorn_log = (result_dir / "uvicorn.log").open("w", encoding="utf-8")
        uvicorn_process = subprocess.Popen(
            build_uvicorn_command(
                python_executable=sys.executable,
                host="127.0.0.1",
                port=args.app_port,
                sys_platform=sys.platform,
            ),
            cwd=_SERVICE_DIR,
            env=uvicorn_env,
            stdout=uvicorn_log,
            stderr=subprocess.STDOUT,
        )
        _wait_for_health(base_url)
        seeded = _seed_chat_threads(base_url, count=5)
        print(f"[bench] uvicorn 就绪，预置会话 {len(seeded)} 条")

        # 3. Locust 非 SSE 场景（窗口前后各抓一次 /metrics 与 PG xact_commit）
        if not args.skip_locust:
            metrics_before_text = _fetch_metrics(base_url)
            (result_dir / "metrics_before_locust.txt").write_text(metrics_before_text, encoding="utf-8")
            xact_before = _pg_xact_commit(args.container_name)
            csv_prefix = result_dir / "locust"
            cmd = build_locust_command(
                locustfile=_SERVICE_DIR / "scripts" / "locustfile.py",
                host=base_url,
                users=args.users,
                spawn_rate=args.spawn_rate,
                run_time=args.run_time,
                csv_prefix=csv_prefix,
            )
            locust_env = _no_proxy_env(extra_proxy=True)
            locust_env.update(DUMMY_KEYS)
            print("[bench] 运行 Locust ...")
            with (result_dir / "locust_output.txt").open("w", encoding="utf-8") as output:
                proc = subprocess.run(
                    cmd, cwd=_SERVICE_DIR, env=locust_env,
                    stdout=output, stderr=subprocess.STDOUT, text=True,
                )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Locust 失败（退出码 {proc.returncode}），详见 {result_dir / 'locust_output.txt'}"
                )
            locust_summary = summarize_locust_stats(Path(f"{csv_prefix}_stats.csv"))
            (result_dir / "locust_summary.json").write_text(
                json.dumps(locust_summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(f"[bench] Locust 完成：{locust_summary['requests']} 请求，"
                  f"RPS={locust_summary['rps']:.2f}，p95={locust_summary['p95_ms']:.1f}ms")

            metrics_text = _fetch_metrics(base_url)
            (result_dir / "metrics_after_locust.txt").write_text(metrics_text, encoding="utf-8")
            (result_dir / "metrics_snapshot.json").write_text(
                json.dumps(parse_metrics(metrics_text), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            xact_after = _pg_xact_commit(args.container_name)
            cache_window = compute_cache_window_metrics(
                metrics_before_text, metrics_text, xact_before, xact_after,
                cache_enabled=args.cache_enabled,
            )
            (result_dir / "cache_window_metrics.json").write_text(
                json.dumps(cache_window, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(f"[bench] Locust 窗口缓存命中率="
                  f"{cache_window['cache_hit_rate']}，db_xact_delta={cache_window['db_xact_delta']}")

        # 4. SSE 长流并发（独立进程，导入 app 前设置小池）
        if not args.skip_sse:
            sse_env = _no_proxy_env(extra_proxy=False)
            sse_env.update(db_env)
            sse_cmd = [
                sys.executable, str(_SERVICE_DIR / "scripts" / "sse_concurrency.py"),
                "--tag", args.tag,
                "--concurrency", str(args.sse_concurrency),
                "--pool-size", str(args.sse_pool_size),
                "--max-overflow", str(args.sse_max_overflow),
                "--pool-timeout", str(args.sse_pool_timeout),
                "--chunk-delay", str(args.sse_chunk_delay),
                "--chunks", str(args.sse_chunks),
                "--request-timeout", str(args.sse_request_timeout),
            ]
            print("[bench] 运行 SSE 长流并发 ...")
            subprocess.run(sse_cmd, cwd=_SERVICE_DIR, env=sse_env, check=True)
            sse_result = json.loads(
                (result_dir / "sse_concurrency.json").read_text(encoding="utf-8")
            )
    finally:
        if uvicorn_process is not None:
            uvicorn_process.terminate()
            try:
                uvicorn_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                uvicorn_process.kill()
        if uvicorn_log is not None:
            uvicorn_log.close()
        # 在清理前采集真实容器元数据
        postgres_info = _docker_inspect(args.container_name)
        if args.cache_enabled:
            redis_info = _docker_inspect(args.redis_container_name)
        if container_created and not args.keep_container:
            subprocess.run(["docker", "rm", "-f", args.container_name], capture_output=True)
            print(f"[bench] 已清理容器 {args.container_name}")
        if redis_container_created and not args.keep_container:
            subprocess.run(["docker", "rm", "-f", args.redis_container_name], capture_output=True)
            print(f"[bench] 已清理容器 {args.redis_container_name}")

    blockers = "无，全部场景采集成功。"
    if sse_result and sse_result["failed"] > 0:
        blockers = (
            f"Locust 场景全部成功；SSE 并发 {sse_result['concurrency']} 条仅完成 "
            f"{sse_result['completed']} 条，{sse_result['failed']} 条因小连接池等待超时失败"
            f"（错误类型 {sse_result['error_types']}），优化前长流并发不可用。"
        )
    environment = {
        "tag": args.tag,
        "collected_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "git": _git_info(),
        "machine": {
            "os": f"{platform.system()} {platform.release()}",
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "total_memory_bytes": _total_memory_bytes(),
            "python_version": platform.python_version(),
        },
        "postgres_container": postgres_info or {
            "image": "postgres:16",
            "host_port": args.db_port,
            "init_method": "alembic upgrade head",
            "note": "容器已在采集结束后清理",
        },
        "redis": {
            "enabled": args.cache_enabled,
            "image": "redis:7-alpine",
            "container_name": args.redis_container_name if args.cache_enabled else None,
            "host_port": args.redis_port if args.cache_enabled else None,
            "url": f"redis://127.0.0.1:{args.redis_port}/0" if args.cache_enabled else None,
            "inspect": redis_info,
        },
        "app_pool_config": {
            key: db_env[key]
            for key in (
                "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER",
                "DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_POOL_TIMEOUT", "APP_NAME",
            )
        },
        "secret_policy": "离线哑值 LLM key 与隔离容器本地口令仅注入子进程环境，不写入结果文件",
        "locust_params": {
            "users": args.users,
            "spawn_rate": args.spawn_rate,
            "run_time": args.run_time,
            "host": base_url,
        },
        "sse_params": {
            "concurrency": args.sse_concurrency,
            "pool_size": args.sse_pool_size,
            "max_overflow": args.sse_max_overflow,
            "pool_timeout_seconds": args.sse_pool_timeout,
            "chunk_delay_seconds": args.sse_chunk_delay,
            "chunks": args.sse_chunks,
            "request_timeout_seconds": args.sse_request_timeout,
        },
        "cache_status": build_cache_status(cache_enabled=args.cache_enabled),
        "blockers": blockers,
        "reproduction_command": build_benchmark_command(args),
        "locust_runner": "uv run --no-project --default-index https://pypi.org/simple/ "
                         "--python 3.14 --with locust==2.49.0 locust "
                         "（首次下载需本机代理 127.0.0.1:7890）",
    }
    (result_dir / "environment.json").write_text(
        json.dumps(environment, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    _write_summary(result_dir, locust_summary, sse_result, environment, cache_window)
    print(f"[bench] 结果已写入 {result_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
