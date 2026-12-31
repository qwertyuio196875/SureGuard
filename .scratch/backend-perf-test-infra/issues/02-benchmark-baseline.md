# 02: 压测脚本与优化前基线采集

**What to build:** 在改动任何优化代码之前，提供一套可复现的压测工具并采集“优化前”的真实数据：Locust 场景覆盖产品目录、候选产品、会话列表与会话增删改；独立的 SSE 并发脚本用慢速假 Agent 和小连接池复现长流占满连接池的问题；原始结果与环境信息被保存下来供后续对比。

**Blocked by:** 01（轻量指标端点）

**Status:** resolved

- [x] Locust 场景可通过一条命令对本地服务运行，覆盖产品目录、候选产品、会话列表、会话创建/重命名/删除，可配置并发数与持续时间，并输出请求数、吞吐量、延迟分位数和错误率。
- [x] SSE 并发脚本使用测试应用、可延迟输出分片的假 Agent 和小容量数据库连接池，并发数大于连接池容量时能复现连接池等待超时或请求失败，并记录完成数、失败数、超时数与连接池占用。
- [x] 脚本不依赖真实大模型、外部网络或付费服务，不进入普通功能测试的默认执行范围。
- [x] 在修改优化代码之前，用当前实现采集一份原始基线结果并保存，内容包含延迟、吞吐、错误率、缓存接入前表现、SSE 并发结果、运行命令与环境信息。
- [x] 基线结果中的数字均来自实际运行，不手工编造；不可用或被阻塞的场景有明确说明。

## Answer

### 脚本与一键复现

- 编排脚本：`agent-service/scripts/run_benchmark.py`；Locust 场景：`agent-service/scripts/locustfile.py`；SSE 并发：`agent-service/scripts/sse_concurrency.py`；纯逻辑工具：`agent-service/scripts/benchmark_utils.py`；使用说明：`agent-service/scripts/README.md`。
- 一键采集（在 `agent-service` 目录执行，优化后把 `--tag before` 换成 `--tag after`，其余参数保持不变，供工单 07 原样复跑）：

```powershell
cd E:\sureguard-worktrees\02-benchmark\agent-service
.\.venv\Scripts\python.exe scripts\run_benchmark.py --tag before --users 30 --spawn-rate 10 --run-time 45s --app-port 58101 --db-port 55432 --container-name sureguard-bench-pg --sse-concurrency 16 --sse-pool-size 2 --sse-max-overflow 0 --sse-pool-timeout 2.0 --sse-chunk-delay 0.25 --sse-chunks 8
```

首次下载 Locust 依赖需设代理 `$env:HTTPS_PROXY="http://127.0.0.1:7890"; $env:HTTP_PROXY="http://127.0.0.1:7890"; $env:NO_PROXY="localhost,127.0.0.1"; $env:UV_INDEX_URL="https://pypi.org/simple/"`（清华源对本机 403）；脚本内部已固定 `NO_PROXY=localhost,127.0.0.1` 与 `PYTHONUTF8=1`。

- **Locust 在 Python 3.14 的实际运行方式**：不改动 `pyproject.toml`/`uv.lock` 依赖，用隔离环境 `uv run --no-project --default-index https://pypi.org/simple/ --python 3.14 --with locust==2.49.0 locust ...`（`locust 2.49.0` + `gevent 26.9.0` 均有 3.14 wheel），由 `run_benchmark.py` 通过 subprocess 调起。`PYTHONUTF8=1` 是必需的：Locust 以系统默认编码（GBK）解析含中文的 `pyproject.toml`。

### 优化前基线关键数字（git commit `a00047a49491428ae6de5e84ff7d7fbc541074aa`，2026-12-31T14:56:08Z）

- 来源：`benchmarks/results/before/locust_summary.json`、`locust_stats.csv`、`sse_concurrency.json`、`environment.json`、`summary.md`。
- Locust（30 并发用户、10/s 启动、45s）：总请求 **5627**，失败 **0**，错误率 **0.00%**，吞吐 **125.16 RPS**，p50 **6.0ms** / p95 **11.0ms** / p99 **14.0ms**。`GET /api/v1/chat-threads` 占 2380 请求（52.94 RPS，p95 9.0ms）；`GET /api/v1/products` 954（21.22 RPS，p95 10.0ms）；候选产品 849（18.88 RPS，p95 11.0ms）。当前未接入 Redis 缓存，产品目录与会话列表均直连 PostgreSQL。
- SSE 长流并发（16 并发、`pool_size=2`、`max_overflow=0`、`pool_timeout=2.0s`、8 片×0.25s）：完成 **2**，失败 **14**，其中连接池等待超时 **14**（错误类型 `TimeoutError`，按异常文本中的 `queue pool limit` / `connection timed out` 特征归类），请求级超时 0、其他 0；`/metrics` 后台采样 127 次，峰值检出连接 **2**、溢出 **0**、活跃 SSE 流 **2**。定位为优化前长流占满小连接池，高并发不可用。

### 测试与提交

- 默认测试：`.\.venv\Scripts\python.exe -m pytest -q tests` → **29 passed, 1 deselected**（原 22 + 新增 7，perf 用例被 `addopts = "-m 'not perf'"` 排除）；`.\.venv\Scripts\python.exe -m pytest -q -m perf tests` → **1 passed, 29 deselected**。
- commit：`451de78`（test(perf): 新增压测脚本与优化前基线采集），随后工单 Answer 提交。

### 局限

- 隔离容器结果目录以 `deploy/postgres/init` 初始化，`DB_NAME` 与 `DB_USER` 同为 `insurance` 以兼容 `build_url` 漏 `path`；容器在采集结束后清理，`environment.json` 不含任何密钥或带密码连接串。
- Locust 首次运行依赖本机 7890 代理下载隔离包；离线环境需提前缓存 `uv` 包。

