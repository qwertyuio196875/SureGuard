# 工单 07：SureGuard 优化前后基准对比报告

本报告全部数字来自实际运行输出，原始文件位于 `benchmarks/results/`。对比采用两种口径，避免把 SQL/连接池优化的收益归功于 Redis：

- **口径 A（整体优化前 → 优化后）**：`benchmarks/results/before/`（commit `a00047a`，无缓存、旧连接池/查询）vs `benchmarks/results/after/`（commit `2ceb79e`，含全部优化并开启 Redis）。
- **口径 B（缓存本身归因）**：同一优化后代码只切换 `REDIS_ENABLED`，`benchmarks/results/after_cache_off/`（关闭缓存）vs `benchmarks/results/after/`（开启缓存）。

`benchmarks/results/after/` 即后续性能回归基线的原始实测来源（`locust_summary.json` 保持既有 schema：`requests, failures, error_rate, rps, p50_ms, p95_ms, p99_ms, endpoints`）。

## 1. 采集环境与复现命令

### 机器与软件环境

| 项目 | 实测值 |
| --- | --- |
| OS | Windows 11（`Windows-11-10.0.26320-SP0`） |
| CPU | 24 逻辑处理器（宿主机共享，容器未设 CPU 限额） |
| 内存 | 16886468608 bytes（约 15.7 GiB，容器未设内存限额） |
| Python | 3.14.9（`E:\SureGuard\agent-service\.venv\Scripts\python.exe`） |
| 数据库 | `postgres:16`，宿主端口 `55432`，容器 `sureguard-bench-pg`；`DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=20`, `DB_POOL_TIMEOUT=30` |
| 缓存 | `redis:7-alpine`，宿主端口 `56379`，容器 `sureguard-bench-redis`，`REDIS_URL=redis://127.0.0.1:56379/0`（仅缓存开启场景） |
| 应用 | 本地单进程 uvicorn，端口 `58101`，`/metrics` 暴露 Prometheus 文本 |
| 优化前 commit | `a00047a49491428ae6de5e84ff7d7fbc541074aa`（`before`，采集 UTC `2026-12-31T14:56:08.998393+00:00`） |
| 优化后 commit | `2ceb79e6511782eda4ae9aa2a93f63a1f5eabdbc`（分支 `feat/perf-07-benchmark-report`；`after_cache_off` 采集 UTC `2027-01-01T01:27:58.745033+00:00`，`after` 采集 UTC `2027-01-01T01:28:59.902033+00:00`） |

三份 `environment.json` 完整记录了机器、容器 inspect、参数、缓存状态与复现命令：`benchmarks/results/before/environment.json`、`benchmarks/results/after_cache_off/environment.json`、`benchmarks/results/after/environment.json`。哑值 LLM key 与隔离容器本地口令仅注入子进程环境，未写入结果文件。

### 数据规模与压测参数

- **Locust 基准库**：`alembic upgrade head` 建表后的空产品表（产品目录与候选接口返回空集），脚本预置 5 条 chat_threads 供 SSE 会话使用（SSE 预置 user_id=`910000002`）；Locust 默认 `BENCH_USER_ID=1`，创建→重命名→删除会话自清理。参数：30 用户、spawn-rate=10、run-time=45s、.wait_time=0.1–0.4s，读写混合（GET 占主导）。
- **索引对照库**（独立一次性 Testcontainers PG16）：users=2000（另加 1 个低理赔对照用户）、products=10000、claims=200000（另加 5 条），同一库同一份数据先后升级 `0001_baseline` 与 `0002_query_indexes`，每次升级后 `ANALYZE`；见 `benchmarks/results/query-index/report.md`。
- **SSE 长流并发**：16 并发、连接池 `2+0`（pool_size=2、max_overflow=0）、池等待超时 2.0s、chunk 延迟 0.25s × 8 chunk（流约 2.00s）、请求超时 8.0s；使用离线假 Agent。
- **缓存窗口指标**：Locust 开始前/结束后各抓一次 `/metrics`（`metrics_before_locust.txt`、`metrics_after_locust.txt`），计算 `cache_hits_total`/`cache_misses_total`/`cache_invalidations_total`/`cache_fallback_errors_total` 增量；同时用 `docker exec sureguard-bench-pg psql -U insurance -d insurance -t -A -c "SELECT xact_commit FROM pg_stat_database WHERE datname='insurance'"` 取事务提交数差值作为 DB 工作量代理指标；汇总在 `cache_window_metrics.json`。

### 完整复现命令

统一在 worktree 的 `agent-service` 目录下运行，先设置本机代理与 UTF-8：

```powershell
$env:HTTP_PROXY="http://127.0.0.1:7890"; $env:HTTPS_PROXY="http://127.0.0.1:7890"; $env:NO_PROXY="localhost,127.0.0.1"; $env:PYTHONUTF8="1"
```

```powershell
# 优化后代码、关闭缓存（缓存归因对照组）
& E:\SureGuard\agent-service\.venv\Scripts\python.exe scripts\run_benchmark.py --tag after_cache_off --no-cache-enabled

# 优化后代码、开启 Redis 缓存（最终基线，工单 10 依据）
& E:\SureGuard\agent-service\.venv\Scripts\python.exe scripts\run_benchmark.py --tag after --cache-enabled

# 索引 EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) 缺索引 vs 有索引
& E:\SureGuard\agent-service\.venv\Scripts\python.exe -m scripts.benchmark_indexes

# 候选产品固定单 SQL 等价性验证
& E:\SureGuard\agent-service\.venv\Scripts\python.exe -m pytest -q tests/test_candidates_query.py
```

`--cache-enabled` 为 `BooleanOptionalAction`（默认开启），关闭场景使用 `--no-cache-enabled`；开启时自动启动 `redis:7-alpine` `--redis-port 56379 --redis-container-name sureguard-bench-redis`。脚本内 Locust 通过 `uv run --no-project --default-index https://pypi.org/simple/ --python 3.14 --with locust==2.49.0 locust` 隔离运行（首次下载依赖需上述代理）。含全部显式参数的命令逐字记录在 `environment.json` 的 `reproduction_command` 与各 `summary.md`。

## 2. 总体 Locust 对比（口径 A：整体优化前 → 优化后）

来源：`benchmarks/results/before/locust_summary.json`、`benchmarks/results/after/locust_summary.json`。

| 指标 | before（优化前） | after（优化后，缓存开） | 变化 |
| --- | ---: | ---: | ---: |
| 请求数 | 5627 | 5700 | +73（1.30%） |
| 失败数 / 错误率 | 0 / 0.00% | 0 / 0.00% | 持平 |
| 吞吐量 RPS | 125.16 | 126.34 | +1.18（+0.94%） |
| p50 延迟 | 6.0 ms | 5.0 ms | -1.0 ms |
| p95 延迟 | 11.0 ms | 12.0 ms | +1.0 ms（略升） |
| p99 延迟 | 14.0 ms | 16.0 ms | +2.0 ms（略升） |

**结论与归因**：非 SSE 的短请求场景在优化前已接近本机 Locust 发包上限（约 125 RPS，CPU/网络与客户端等待 0.1–0.4s 主导），因此整体 RPS 无显著提升；p50 下降 1ms，但 p95/p99 略升 1–2ms，属于共享 Windows/Docker 环境噪声与长尾抖动，不能据此宣称整体延迟大幅优化。真正的大幅改善在 SSE 长流并发（见第 4 节）与 SQL 扫描范围（见第 5 节）。

## 3. 缓存本身归因对比（口径 B：after_cache_off → after）

来源：`benchmarks/results/after_cache_off/locust_summary.json`、`benchmarks/results/after/locust_summary.json`、两份 `cache_window_metrics.json` 与两份 `summary.md`。

| 指标 | after_cache_off（同一代码，关缓存） | after（同一代码，开缓存） | 变化 |
| --- | ---: | ---: | ---: |
| 请求数 | 5661 | 5700 | +39 |
| 失败数 / 错误率 | 0 / 0.00% | 0 / 0.00% | 持平 |
| 吞吐量 RPS | 125.84 | 126.34 | +0.50（+0.40%） |
| p50 延迟 | 6.0 ms | 5.0 ms | -1.0 ms |
| p95 延迟 | 12.0 ms | 12.0 ms | 持平 |
| p99 延迟 | 19.0 ms | 16.0 ms | -3.0 ms |
| 缓存命中增量 / 未命中增量 | 0 / 0 | 3259 / 569 | 命中率 85.14% |
| 缓存失效删除增量 / 回源错误增量 | 0 / 0 | 957 / 0 | 无回源异常 |
| PostgreSQL `xact_commit` 增量（Locust 窗口） | 1277（6→1283） | 1320（6→1326） | +43（+3.37%，未下降） |

**分端点延迟（缓存开启收益集中于被缓存的读接口）**：

| 端点 | 关缓存 p50 / p95 / p99 (ms) | 开缓存 p50 / p95 / p99 (ms) |
| --- | --- | --- |
| GET /api/v1/products | 6 / 11 / 15 | 3 / 7 / 13 |
| GET /api/v1/products?category=... | 5 / 11 / 18 | 3 / 6 / 11 |
| GET /api/v1/chat-threads | 5 / 11 / 17 | 4 / 9 / 13 |
| GET /api/v1/products/candidates（不缓存） | 7 / 12 / 20 | 7 / 12 / 19 |
| POST /api/v1/chat-threads | 9 / 15 / 65 | 9 / 15 / 20 |

**结论**：缓存命中率 85.14%（3259/3828 次缓存读取），被缓存的产品目录与会话列表接口 p50/p95 明显下降（产品全量 6→3ms、11→7ms；分类产品 5→3ms、11→6ms；会话列表 5→4ms、11→9ms）。但数据库事务提交数代理指标并未下降（1277→1320）：`xact_commit` 包含 SELECT 自动提交事务和会话 POST/PATCH/DELETE 写事务，两轮写操作次数不同（303 vs 319 组），且共享环境噪声明显，因此**不能用该指标证明 Redis 减少了 DB 事务数**；缓存的 DB 减压效果应结合命中率与被缓存接口的延迟下降来看，若需精确查询数应使用 `pg_stat_statements` 或 DB  Query 计数器另行采集。会话列表写后删除缓存已有 957 次失效删除与 0 次回源错误佐证（会话写请求触发）。

### 补充实测：数据库 SQL 请求次数直接对比（pg_stat_statements）

2027-01-01 在同一优化后代码上串行复测两轮，镜像 `postgres:16` 加 `-c shared_preload_libraries=pg_stat_statements`，迁移后 `CREATE EXTENSION IF NOT EXISTS pg_stat_statements`，Locust 正式计时窗口开始前 `SELECT pg_stat_statements_reset()`，结束后直接读取 `sum(calls)` 与 `sum(calls) FILTER (WHERE query ILIKE 'SELECT%')`。参数与口径 B 一致（30 用户、spawn-rate=10、run-time=45s），精简证据见 `benchmarks/db-request-reduction-summary.json`。

| 指标 | 关缓存（`cache_off_dbreq`） | 开缓存（`cache_on_dbreq`） | 开缓存减少 |
| --- | ---: | ---: | ---: |
| 请求数 / 失败数 | 5602 / 0 | 5656 / 0 | — |
| 吞吐量 RPS | 124.51 | 125.30 | +0.79 |
| p50 / p95 / p99 (ms) | 7.0 / 12.0 / 43.0 | 5.0 / 11.0 / 15.0 | -2.0 / -1.0 / -28.0 |
| 缓存命中率 | 无缓存调用 | 86.21% | — |
| **业务 SELECT 调用数** | **5607** | **2332** | **-3275（-58.41%）** |
| 全部 SQL 调用数（含 BEGIN/COMMIT/写语句） | 29787 | 13404 | -16383（-55.00%） |
| `xact_commit` 增量（代理指标） | 1278 | 1243 | -35（-2.74%） |

以业务 SELECT 调用数为主指标，开缓存相对关缓存直接减少 3275 次（58.41%）；全部 SQL 调用数减少 16383 次（55.00%），两者趋势一致，而 `xact_commit` 受写事务与自动提交事务混合影响只小幅变化，印证前述“不能用 xact_commit 证明 DB 减压”的谨慎结论。

## 4. SSE 长流并发改造前后对比

来源：`benchmarks/results/before/sse_concurrency.json`、`benchmarks/results/after_cache_off/sse_concurrency.json`、`benchmarks/results/after/sse_concurrency.json` 及各 `summary.md`。参数完全一致：16 并发、池 2+0、池超时 2.0s、chunk 0.25s×8。

| 指标 | before（改造前） | after_cache_off | after（改造后） | 变化 |
| --- | ---: | ---: | ---: | --- |
| 完成流数 | 2 | 16 | 16 | 2 → 16（100% 完成） |
| 失败数 | 14 | 0 | 0 | 14 → 0 |
| 连接池超时数 | 14 | 0 | 0 | 14 → 0 |
| 请求超时 / 其他失败 | 0 / 0 | 0 / 0 | 0 / 0 | — |
| 错误类型 | `{'TimeoutError': 14}` | `{}` | `{}` | 消除 |
| `/metrics` 峰值检出连接 | 2 | 2 | 2 | 连接上限保持 2 |
| `/metrics` 峰值溢出 | 0 | 0 | 0 | 未扩池 |
| `/metrics` 峰值活跃 SSE 流 | 2 | 16 | 16 | 2 → 16（流不占用 DB 连接） |
| 耗时 / 采样次数 | 2.203s / 127 | 2.233s / 132 | 2.229s / 132 | 与假流时长 2.00s 一致 |

**结论**：改造前 16 条长流中 14 条因等待连接池超时失败（连接被 SSE 流长期持有）；改造后在连接池仍为 `2+0`、峰值检出连接仅 2 的前提下，16 条流全部完成，活跃流峰值 16，证明流式响应期间不持有数据库连接、请求在节点内短事务提交后释放连接。缓存开/关对此场景无影响。

## 5. 索引与 SQL 对比（工单 06 证据）

来源：`benchmarks/results/query-index/report.md`、`benchmarks/results/query-index/explain-before.json`、`benchmarks/results/query-index/explain-after.json`、`agent-service/tests/test_candidates_query.py`；复现命令 `python -m scripts.benchmark_indexes`。

> 元数据勘误：`explain-before.json` 的 `meta.indexes_before` 已按升级前真实 `pg_indexes` 口径修正（含旧 `idx_claims_user`，不含两个新索引），采集脚本顺序亦同步修正；已实测的 EXPLAIN 计划与耗时数字未变。

### 候选产品查询（单 SQL + 部分索引）

| 指标 | 0001_baseline（缺索引） | 0002_query_indexes（有索引） |
| --- | --- | --- |
| 扫描节点 | `Subquery Scan, Seq Scan` | `Subquery Scan, Bitmap Heap Scan, Bitmap Index Scan(idx_products_active_candidates)` |
| 命中目标索引 | 否 | 是（`idx_products_active_candidates`：`(category, min_premium ASC NULLS LAST, id ASC) WHERE status = 'active'`） |
| Sort 节点 | 是 | 是（Bitmap Heap Scan 按物理块顺序，仍需 Sort 供 `WindowAgg` 分区排序） |
| Execution Time | 3.530 ms | 3.014 ms（-14.6%） |
| Shared Hit Blocks | 234 | 142（-39.3%） |
| Shared Read Blocks | 0 | 0 |

SQL 层面：`ProductRepository.find_candidates` 改为固定 1 条带 `row_number()` 的 SQL，`agent-service/tests/test_candidates_query.py` 以 9 组参数矩阵与“每险种 1 SQL”逐条循环 oracle 做等价性比对，并断言只发出 1 条 SELECT（从每险种 1 SQL 降为固定 1 SQL）。

### 理赔用户列表（复合索引 `idx_claims_user_submitted`）

| 场景 | 指标 | 0001_baseline | 0002_query_indexes |
| --- | --- | --- | --- |
| 常规用户（100 条理赔） | 扫描节点 / Sort | `Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user)` / 是 | `Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user_submitted)` / 是 |
| | Execution Time / Shared Hit | 0.152 ms / 102 | 0.133 ms / 103 |
| 高选择性对照（5 条理赔） | 扫描节点 / Sort | `Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user)` / 是 | `Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user_submitted)` / 是 |
| | Execution Time / Shared Hit | 0.022 ms / 3 | 0.023 ms / 4 |

**结论**：两个新索引在相同数据下均被优化器实际采用，旧 `idx_claims_user` 已删除并由新复合索引最左前缀覆盖。候选产品部分索引将共享块访问从 234 降到 142、执行时间 3.530→3.014ms；理赔查询完成索引切换，但 Sort 未消除。

## 6. 未提升或提升不明显的指标（如实记录）

1. **Locust 整体 RPS / p95 / p99（口径 A）**：125.16→126.34 RPS（+0.94%），p95 11→12ms、p99 14→16ms 反而略升。可能原因：本机 Locust 客户端与共享 Windows/Docker 环境成为瓶颈，短请求已被压至 ~125 RPS 上限；长尾受宿主机其他容器与 GC/调度抖动影响。
2. **数据库事务提交数代理指标（口径 B）**：1277→1320（+3.37%），开缓存后未观察到下降。可能原因：`pg_stat_database.xact_commit` 同时统计 SELECT 自动提交与会话写事务，且两轮写事务次数不同；窗口内缓存命中的读并未以“事务数”形式减少。直接按 `pg_stat_statements` 计数的新一轮实测（第 3 节补充实测）显示业务 SELECT 减少 58.41%，与该代理指标的“不敏感”结论并不矛盾。
3. **理赔查询索引的 Sort 与耗时**：常规用户 0.152→0.133ms、Shared Hit 102→103，高选择性对照 0.022→0.023ms、Shared Hit 3→4（反而 +1 块）。可能原因：Bitmap Heap Scan 按物理块顺序输出，不提供 `(submitted_at DESC, id ASC)` 顺序；高选择性用户 `user_id` 统计估算 Plan Rows=100（实际 5 条），优化器高估行数而未切换为免 Sort 的 Index Scan。若要稳定免 Sort，需提高 `user_id` 统计精度（statistics target）后重测。
4. **候选产品接口缓存收益**：`GET /api/v1/products/candidates` 未接入缓存，关/开缓存 p50/p95/p99 均约 7/12/20→7/12/19ms，变化仅属噪声；其收益来自单 SQL 改写与部分索引，而非 Redis。
5. **POST / PATCH / DELETE 写接口**：p50/p95 基本不变（如 DELETE 9/13→10/14ms），写路径仍直连数据库并触发缓存失效，未见缓存带来的延迟改善；关缓存轮 POST p99=65ms 属单次长尾抖动。

## 7. 已知局限

1. **共享 Windows/Docker 环境性能波动**：宿主机同时运行其他容器（`hm-*`、`qa-ticket-*` 等，未触碰），CPU/IO 非独占；容器未设 CPU/内存限额，不同轮次的长尾分位数与 `xact_commit` 存在噪声，跨轮次微小差异不宜作强结论。
2. **进程内计数器在多 worker/多进程下的局限**：`/metrics` 的 `cache_hits_total`、`cache_misses_total`、`active_sse_streams`、`db_pool_checked_out_connections` 等为进程内Prometheus 计数器/仪表；本次基准为单进程 uvicorn 可直接读取，若部署多 worker 或多实例，需按实例聚合（如 Prometheus 多目标抓取后 sum），否则单实例读数会低估全局命中/活跃流。
3. **产品当前只读，未做产品写后失效实测**：产品目录无写接口，因此仅会话列表验证了写后删除缓存（957 次失效、0 回源错误）；产品缓存的写后失效路径未在本基准实测。
4. **离线假 Agent 与空产品数据**：压测不调用 `/api/v1/chat`、不依赖真实大模型/Milvus；SSE 时长为固定假流参数（0.25s×8），不含真实模型首 token、推理与 Milvus 检索耗时；Locust 库产品表为空（预置仅 5 条会话），缓存命中来自空结果缓存，与生产万级产品数据量不同（索引 EXPLAIN 另用 10000 products/200000 claims 的合成数据验证）。
5. **缓存窗口指标只覆盖脚本时间窗**：`cache_window_metrics.json` 只统计 Locust 开始前/后两次 `/metrics` 抓取之间的增量，不含预置会话写入、启动阶段与 SSE 阶段的缓存计数；`xact_commit` 仅作 DB 工作量代理，不是查询数。同窗口的 `pg_stat_statements` 直接 SQL 调用数已补齐（见第 3 节补充实测）。
6. **`uvicorn.log` 未提交**：两轮运行产生的 `uvicorn.log` 为 1.7MB/2.9MB SQL echo 噪声（无 ERROR/Traceback），按“不提交大体积无用日志”约定清理；关键证据已保存在 `locust_output.txt`、`metrics_*.txt`、`cache_window_metrics.json` 与 `summary.md`。
7. **口径 A 环境非严格一致**：`before` 基于 commit `a00047a`，`after` 基于 `2ceb79e`，包含 SSE、缓存、SQL 与索引全部改造；缓存自身贡献应看口径 B（`after_cache_off` vs `after`），不可将 SQL/连接池改动归功于 Redis。

## 8. 结论索引（每个结论对应原始文件）

| 结论 | 原始文件（相对 `benchmarks/`） |
| --- | --- |
| 整体优化前/后 Locust 延迟、RPS、错误率 | `results/before/locust_summary.json`, `results/after/locust_summary.json`, `results/before/summary.md`, `results/after/summary.md` |
| 缓存开/关对照与命中率、DB xact 增量 | `results/after_cache_off/locust_summary.json`, `results/after/locust_summary.json`, `results/after_cache_off/cache_window_metrics.json`, `results/after/cache_window_metrics.json`, `results/after/metrics_before_locust.txt`, `results/after/metrics_after_locust.txt` |
| SSE 长流并发改造前后 | `results/before/sse_concurrency.json`, `results/after_cache_off/sse_concurrency.json`, `results/after/sse_concurrency.json` |
| 索引 EXPLAIN 计划、耗时、shared hit | `results/query-index/explain-before.json`, `results/query-index/explain-after.json`, `results/query-index/report.md` |
| 环境、参数、commit、采集时间、复现命令 | `results/before/environment.json`, `results/after_cache_off/environment.json`, `results/after/environment.json` |
| 候选产品固定单 SQL 证据 | `../agent-service/tests/test_candidates_query.py` |
