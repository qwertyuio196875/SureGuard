# 后端性能压测与基线采集脚本

所有脚本在 `agent-service` 目录下执行；结果写入仓库根 `benchmarks/results/<tag>/`。
业务代码本身不包含任何压测专用分支，优化前后用同一套命令与参数复跑。

## 一键采集（推荐）

```powershell
cd E:\sureguard-worktrees\02-benchmark\agent-service
.\.venv\Scripts\python.exe scripts\run_benchmark.py --tag before
```

优化后采集只需把 `--tag before` 换成 `--tag after`，其余参数完全一致：

```powershell
.\.venv\Scripts\python.exe scripts\run_benchmark.py --tag after
```

`run_benchmark.py` 自动完成：启动隔离 `postgres:16` 容器并执行 `alembic upgrade head`（库名与 `DB_USER` 均为 `insurance` 以兼容 `build_url` 漏 `path` 的已知行为）→ 启动本地真实 `uvicorn app.main:app`（离线哑值 LLM key，不联网）→ 预置 5 条会话 → 运行 Locust → 采集 `/metrics` → 运行 SSE 长流并发脚本 → 清理容器与服务 → 写 `environment.json` 与 `summary.md`。

常用参数：`--users 30 --spawn-rate 10 --run-time 45s --app-port 58101 --db-port 55432 --container-name sureguard-bench-pg --keep-container`；SSE 侧参数 `--sse-concurrency 16 --sse-pool-size 2 --sse-max-overflow 0 --sse-pool-timeout 2 --sse-chunk-delay 0.25 --sse-chunks 8 --sse-request-timeout 8`。只跑单一场景可加 `--skip-locust` 或 `--skip-sse`。

## Locust 运行方式（Python 3.14）

项目自身 Python 为 3.14，清华 PyPI 源对本机返回 403，因此不修改 `pyproject.toml`/`uv.lock`，
用隔离的 `uv run --no-project` 环境运行 Locust（`locust==2.49.0` + `gevent==26.9.0` 均有 3.14 wheel）。
首次下载依赖时需设置本机代理：

```powershell
$env:HTTPS_PROXY="http://127.0.0.1:7890"
$env:HTTP_PROXY="http://127.0.0.1:7890"
$env:NO_PROXY="localhost,127.0.0.1"
$env:PYTHONUTF8="1"
uv run --no-project --default-index https://pypi.org/simple/ --python 3.14 --with locust==2.49.0 locust ^
  -f scripts/locustfile.py --headless --host http://127.0.0.1:58101 ^
  -u 30 -r 10 -t 45s --csv=..\benchmarks\results\before\locust ^
  --csv-full-history --only-summary
```

`run_benchmark.py` 会自动执行等价命令（已带 `NO_PROXY=localhost,127.0.0.1` 避免本地请求走代理）。

## SSE 长流并发脚本

```powershell
.\.venv\Scripts\python.exe scripts\sse_concurrency.py --tag before ^
  --concurrency 16 --pool-size 2 --max-overflow 0 --pool-timeout 2 ^
  --chunk-delay 0.25 --chunks 8 --request-timeout 8
```

脚本在导入 `app` 前设置 `DB_POOL_SIZE`/`DB_MAX_OVERFLOW`/`DB_POOL_TIMEOUT`，使全局 `engine` 与 `/metrics` 共用同一个小连接池；使用 ASGITransport + 可延迟分片的 `SlowFakeStreamAgent`，后台高频采样 `/metrics` 记录峰值检出连接、溢出与活跃流。结果写入 `benchmarks/results/<tag>/sse_concurrency.json`。

perf 标记的 pytest 入口（默认 `pytest` 排除）：

```powershell
.\.venv\Scripts\python.exe -m pytest -q -m perf tests
```

## 结果文件

`locust_stats.csv`（含 `Total` 行与每个端点行）、`locust_stats_history.csv`、`locust_failures.csv`、`locust_summary.json`、`locust_output.txt`、`metrics_after_locust.txt`、`metrics_snapshot.json`、`sse_concurrency.json`、`environment.json`、`summary.md`、`uvicorn.log`。

## 数据库初始化（Alembic）

测试容器（`tests/conftest.py`）、`deploy/docker-compose.yml` 的 postgres 与本脚本均已不再挂载 `deploy/postgres/init` 到 `/docker-entrypoint-initdb.d`，统一由 Alembic baseline 迁移 `0001_baseline` 读取这 3 个 SQL 文件执行（单一事实源）。详见 `alembic/README.md`：

- 新库：`cd agent-service && alembic upgrade head`（环境变量 `DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD`，也可设 `ALEMBIC_DATABASE_URL`）。
- 已有旧结构库（未 stamp）：`alembic stamp 0001_baseline && alembic upgrade head`。
- 降级：`alembic downgrade base`。
- LangGraph checkpoint 表仍由应用启动时的 `init_checkpointer` 负责，不属于 Alembic 管理范围。
