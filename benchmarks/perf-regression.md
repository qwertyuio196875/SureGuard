# 性能回归基线、容差校准与本地验证

## 1. 基线来源与环境

- 校准日期（UTC）：2027-01-01；机器：Windows 11（10.0.26320）、24 vCPU、16 GiB 内存、Python 3.14.9。
- 隔离依赖：Docker `postgres:16`（端口 55432，Alembic upgrade head 初始化）+ `redis:7-alpine`（端口 56379），应用连接池 `DB_POOL_SIZE=10 / DB_MAX_OVERFLOW=20 / DB_POOL_TIMEOUT=30`，`REDIS_ENABLED=true`。
- 场景固定：`--users 30 --spawn-rate 10 --run-time 45s --cache-enabled`，与工单 07 的 `after` 完全一致。
- 提交版基线：`benchmarks/perf-baseline.json`（由 `agent-service/scripts/perf_baseline.py` 从 `benchmarks/results/after/locust_summary.json` 与 `environment.json` 生成）。
- 校准样本来源：`benchmarks/results/after/`（工单 07 最终优化后基线，commit `2ceb79e`）+ 本轮 3 次实测 `benchmarks/results/perf_calib_1..3/`；核心指标另存精简汇总 `benchmarks/perf_calibration_summary.json`，临时大目录已删除，`after/`、`before/`、`after_cache_off/` 未改动。
- 口径：全局 `error_rate` 与单端点 `failures / requests` 均为 **0–1 小数比率**（`requests==0` 时为 0.0），Locust 单端点原表没有 `error_rate` 字段；延迟分位数为毫秒。

## 2. 4 个校准样本完整指标表

| 场景 | 指标 | after | calib_1 | calib_2 | calib_3 | 最小 | 最大 | 相对基线最大涨幅 | 相对基线最大绝对差 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| overall | p50_ms | 5.0 | 5.0 | 5.0 | 5.0 | 5.0 | 5.0 | 0.00% | 0.0ms |
| overall | p95_ms | 12.0 | 11.0 | 12.0 | 12.0 | 11.0 | 12.0 | 0.00% | 0.0ms |
| overall | p99_ms | 16.0 | 14.0 | 15.0 | 17.0 | 14.0 | 17.0 | 6.25% | 1.0ms |
| overall | error_rate | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | - | 0.0000 |
| DELETE /api/v1/chat-threads/{id} | p50_ms | 10.0 | 9.0 | 10.0 | 10.0 | 9.0 | 10.0 | 0.00% | 0.0ms |
| DELETE /api/v1/chat-threads/{id} | p95_ms | 14.0 | 13.0 | 14.0 | 14.0 | 13.0 | 14.0 | 0.00% | 0.0ms |
| DELETE /api/v1/chat-threads/{id} | p99_ms | 19.0 | 15.0 | 17.0 | 17.0 | 15.0 | 19.0 | 0.00% | 0.0ms |
| DELETE /api/v1/chat-threads/{id} | error_rate | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | - | 0.0000 |
| GET /api/v1/chat-threads | p50_ms | 4.0 | 4.0 | 4.0 | 4.0 | 4.0 | 4.0 | 0.00% | 0.0ms |
| GET /api/v1/chat-threads | p95_ms | 9.0 | 9.0 | 9.0 | 9.0 | 9.0 | 9.0 | 0.00% | 0.0ms |
| GET /api/v1/chat-threads | p99_ms | 13.0 | 14.0 | 12.0 | 14.0 | 12.0 | 14.0 | 7.69% | 1.0ms |
| GET /api/v1/chat-threads | error_rate | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | - | 0.0000 |
| GET /api/v1/products | p50_ms | 3.0 | 3.0 | 3.0 | 3.0 | 3.0 | 3.0 | 0.00% | 0.0ms |
| GET /api/v1/products | p95_ms | 7.0 | 7.0 | 6.0 | 6.0 | 6.0 | 7.0 | 0.00% | 0.0ms |
| GET /api/v1/products | p99_ms | 13.0 | 8.0 | 8.0 | 9.0 | 8.0 | 13.0 | 0.00% | 0.0ms |
| GET /api/v1/products | error_rate | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | - | 0.0000 |
| GET /api/v1/products/candidates | p50_ms | 7.0 | 7.0 | 7.0 | 7.0 | 7.0 | 7.0 | 0.00% | 0.0ms |
| GET /api/v1/products/candidates | p95_ms | 12.0 | 11.0 | 11.0 | 11.0 | 11.0 | 12.0 | 0.00% | 0.0ms |
| GET /api/v1/products/candidates | p99_ms | 19.0 | 14.0 | 25.0 | 14.0 | 14.0 | 25.0 | 31.58% | 6.0ms |
| GET /api/v1/products/candidates | error_rate | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | - | 0.0000 |
| GET /api/v1/products?category=... | p50_ms | 3.0 | 3.0 | 3.0 | 3.0 | 3.0 | 3.0 | 0.00% | 0.0ms |
| GET /api/v1/products?category=... | p95_ms | 6.0 | 7.0 | 7.0 | 7.0 | 6.0 | 7.0 | 16.67% | 1.0ms |
| GET /api/v1/products?category=... | p99_ms | 11.0 | 9.0 | 9.0 | 9.0 | 9.0 | 11.0 | 0.00% | 0.0ms |
| GET /api/v1/products?category=... | error_rate | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | - | 0.0000 |
| PATCH /api/v1/chat-threads/{id} | p50_ms | 10.0 | 9.0 | 10.0 | 10.0 | 9.0 | 10.0 | 0.00% | 0.0ms |
| PATCH /api/v1/chat-threads/{id} | p95_ms | 14.0 | 12.0 | 14.0 | 15.0 | 12.0 | 15.0 | 7.14% | 1.0ms |
| PATCH /api/v1/chat-threads/{id} | p99_ms | 16.0 | 14.0 | 18.0 | 19.0 | 14.0 | 19.0 | 18.75% | 3.0ms |
| PATCH /api/v1/chat-threads/{id} | error_rate | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | - | 0.0000 |
| POST /api/v1/chat-threads | p50_ms | 9.0 | 9.0 | 10.0 | 10.0 | 9.0 | 10.0 | 11.11% | 1.0ms |
| POST /api/v1/chat-threads | p95_ms | 15.0 | 14.0 | 14.0 | 16.0 | 14.0 | 16.0 | 6.67% | 1.0ms |
| POST /api/v1/chat-threads | p99_ms | 20.0 | 16.0 | 17.0 | 64.0 | 16.0 | 64.0 | 220.00% | 44.0ms |
| POST /api/v1/chat-threads | error_rate | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | 0.00% | - | 0.0000 |

- 4 个样本全部 `failures=0`，整体与全部 7 个端点 `error_rate` 最大值均为 `0.00%`（比率 0.0）。
- 整体 RPS 范围 125.01–126.91（相对基线 -1.05% ~ +0.45%），仅作参考展示，不因吞吐单独判失败。
- 除 `POST /api/v1/chat-threads` 在 `calib_3` 的 `p99_ms=64.0`（同轮 `p95_ms=16.0`、失败 0，其余 3 样本为 16/17/20ms）这一次尾部毛刺外，所有端点 p50/p95/p99 最大相对基线涨幅为 +31.58%（`GET /api/v1/products/candidates` p99，19→25ms），最大绝对增加 +6.0ms；整体 p99 最大 17.0ms（+6.25%）。

## 3. 容差公式、取值与权衡

提交版 `benchmarks/perf-baseline.json` 的 `tolerance`：

```json
{
  "latency_rel_tolerance": 0.7,
  "latency_abs_ms_floor": 4.0,
  "error_rate_abs_tolerance": 0.01,
  "formula": "延迟上限 = max(基线 * (1 + latency_rel_tolerance), 基线 + latency_abs_ms_floor)；错误率上限 = 基线 + error_rate_abs_tolerance（比率，0.01 = 1 个百分点）"
}
```

判断公式（对每个场景的 `p50_ms` / `p95_ms` / `p99_ms` 与 `error_rate` 分别应用）：

- 延迟允许上限 = `max(基线 * (1 + 0.7), 基线 + 4.0ms)`，实测值 `<=` 上限则 PASS，否则 FAIL；对数值指标 `max(基线 * 1.7, 基线 + 4)` 取较大者，覆盖 Locust 毫秒取整粒度。
- 错误率允许上限 = `基线 + 0.01`（即基线 0.00% + 1.00 个百分点）；因基线为 0.0，纯相对容差无效，故用绝对比率上限。
- RPS 在基线与报告中保留参考值，不单独判失败。

选择依据与权衡：

- 观察到的常态抖动（p50 最大 +11.11%/1ms、p95 最大 +16.67%/1ms、p99 常态最大 +31.58%/6ms，以及本地验证轮 `GET /api/v1/products?category=...` p99 18ms 相对 11ms 的 +63.64%/7ms）均落在 `1.7 倍` 或 `+4ms` 上限内：例如 11ms p99 上限 `max(18.7, 15)=18.7ms`；错误率上限 `0.01`（1 个百分点）远高于 0 失败的实测。
- 检出能力：对基线 >4ms 的延迟指标，2 倍劣化（如整体 p95 12→24ms，上限 20.4ms；POST p95 15→30ms，上限 25.5ms）必失败；对基线 3–4ms 的极低延迟指标，4ms 绝对下限意味着需 >2.33 倍（如 3→8ms）才判失败，这是为避免毫秒取整噪声误报的有意让步。错误率 1% 上限意味着连接池耗尽等导致数百个请求失败时必失败（本地坏输入验证 `error_rate=0.2` 超出幅度 +19 个百分点）。
- 明确遗留的误报边界：`calib_3` 的 `POST /api/v1/chat-threads` p99=64ms 为单次共享 Windows 环境尾部毛刺，超出该端点 34.0ms 上限；若把容差放宽到 3.2 倍以覆盖这一个点，则 2 倍持续性劣化将无法捕获。权衡后优先保证对 2 倍延迟劣化与错误率飙升的检出，接受小概率单次 p99 尾部毛刺误报（可手动重跑确认）。

## 4. 比较脚本与退出码契约

脚本：`agent-service/scripts/compare_perf.py`（仅 Python 标准库，纯函数 `compare_performance(baseline, current)` 可独立 import）。

```bash
# 在 agent-service 目录执行；--current 可传 locust_summary.json 或 run_benchmark 结果目录
python scripts/compare_perf.py --baseline ../benchmarks/perf-baseline.json \
  --current ../benchmarks/results/perf-ci \
  --json-out ../benchmarks/results/perf-ci/comparison.json \
  --md-out ../benchmarks/results/perf-ci/comparison.md
```

- 默认行为：不传 `--json-out` / `--md-out` 时，自动写到当前结果目录（`--current` 为目录则写入该目录，否则写入其所在目录）的 `comparison.json` 与 `comparison.md`，并把 Markdown 对比表打印到 stdout。
- 比较范围：`overall` 与基线中全部 7 个场景端点的 `error_rate`、`p50_ms`、`p95_ms`、`p99_ms`（共 32 项）。
- 退出码契约：
  - `0`：全部在容差内通过；
  - `1`：至少一个场景的一项指标超出容差，stdout / JSON / Markdown 明确列出场景名、指标名、基线值、实测值、允许上限与超出幅度；
  - `2`：输入缺失或格式错误（基线或当前结果文件不存在、JSON 语法损坏、必需字段缺失、字段类型不对或为负数、基线中的场景端点在当前结果中缺失），stderr 输出具体中文原因，不打印裸 traceback。

## 5. 性能工作流（不阻塞 PR）

- 文件：`.github/workflows/perf.yml`，job `perf-regression` 运行于 `ubuntu-latest`。
- 触发条件：仅 `workflow_dispatch` 与 `schedule`（每日 UTC 03:17，`cron: 17 3 * * *`），**没有 `pull_request` / `push` 触发**，不属于 PR 必需检查。
- 步骤：checkout → setup uv → Python 3.14 → `uv sync --dev` → `uv run python scripts/run_benchmark.py --tag perf-ci --cache-enabled --users 30 --spawn-rate 10 --run-time 45s`（自起隔离 PG16 + Redis7 容器，Linux 下使用 uvicorn 默认事件循环、直连 pypi 拉起隔离 Locust）→ 比较脚本产出 `comparison.json` / `comparison.md` → 追加 `$GITHUB_STEP_SUMMARY`。
- 报告上传步骤 `actions/upload-artifact@v4` 带 `if: always()`，比较步骤不加 `continue-on-error: true`，保证回归失败（退出码 1）时既能真实失败又能下载压测与比较报告。

## 6. 本地等价真实运行与退出码验证（2027-01-01）

远端 GitHub Actions 未触发（遵守不 push 约束）；以下为同场景参数、同比较脚本的本地等价实跑结果。

压测复现命令（worktree `agent-service` 目录，需本机代理 127.0.0.1:7890）：

```powershell
$env:HTTP_PROXY="http://127.0.0.1:7890"; $env:HTTPS_PROXY="http://127.0.0.1:7890"; $env:NO_PROXY="localhost,127.0.0.1"; $env:PYTHONUTF8="1"
& "E:\SureGuard\agent-service\.venv\Scripts\python.exe" scripts/run_benchmark.py --tag perf_local_check --cache-enabled --users 30 --spawn-rate 10 --run-time 45s
```

真实比较命令与结果：

`& "E:\SureGuard\agent-service\.venv\Scripts\python.exe" scripts/compare_perf.py --baseline ../benchmarks/perf-baseline.json --current ../benchmarks/results/perf_local_check` → **退出码 0，32/32 PASS**；产物留存于 `benchmarks/perf-regression-local-check/comparison.json` 与 `comparison.md`。

最终本地真实回归压测关键数字（`perf_local_check`，整体 5696 请求、0 失败、126.25 RPS）：

| 场景 | 错误率 | p50(ms) | p95(ms) | p99(ms) | p95 上限(ms) | p99 上限(ms) | 结论 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| overall | 0.00% | 5.0 | 11.0 | 16.0 | 20.4 | 27.2 | PASS |
| DELETE /api/v1/chat-threads/{id} | 0.00% | 9.0 | 13.0 | 15.0 | 23.8 | 32.3 | PASS |
| GET /api/v1/chat-threads | 0.00% | 4.0 | 9.0 | 14.0 | 15.3 | 22.1 | PASS |
| GET /api/v1/products | 0.00% | 3.0 | 7.0 | 9.0 | 11.9 | 22.1 | PASS |
| GET /api/v1/products/candidates | 0.00% | 7.0 | 11.0 | 22.0 | 20.4 | 32.3 | PASS |
| GET /api/v1/products?category=... | 0.00% | 3.0 | 7.0 | 18.0 | 10.2 | 18.7 | PASS |
| PATCH /api/v1/chat-threads/{id} | 0.00% | 10.0 | 14.0 | 24.0 | 23.8 | 27.2 | PASS |
| POST /api/v1/chat-threads | 0.00% | 10.0 | 14.0 | 25.0 | 25.5 | 34.0 | PASS |

坏输入 / 回归注入验证（复制当前 `locust_summary.json` 到临时文件后调用真实 CLI 子进程）：

| 验证输入 | 退出码 | 回归项数 | 典型回归明细（场景 / 指标 / 基线 / 实测 / 上限 / 超出幅度） |
| --- | ---: | ---: | --- |
| 所有 `p95_ms` 放大 3 倍 | 1 | 8 | `overall` / `p95_ms` / 12.0 / 33.0 / 20.4 / +12.6ms |
| 整体 `error_rate` 改为 0.2 | 1 | 1 | `overall` / `error_rate` / 0.00% / 20.00% / 1.00% / +19.00 个百分点 |
| 基线文件不存在 / 非法 JSON / 缺字段 / 类型错 / 负数 | 2 | - | stderr 中文原因，无 traceback（单测覆盖） |
| 当前结果不存在 / 损坏 / 字段类型错 / 缺失基线场景端点 | 2 | - | stderr 指出缺失场景名等具体原因（单测覆盖） |

单测验证：`agent-service/tests/test_compare_perf.py`（15 条，模块级 `pytest.mark.unit`）与 `tests/test_benchmark_utils.py`（9 条，含 Windows/Linux loop 与代理差异）均不依赖真实压测或 Docker。
