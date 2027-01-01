# 10: 性能回归比较脚本与手动/定时性能任务

**What to build:** 把优化后的压测结果沉淀为仓库内的性能基线 JSON，提供带容差的比较脚本和可手动或定时触发的性能任务：延迟分位数或错误率相对基线恶化超过容差才失败，并上传压测与比较报告，不阻塞普通 PR。

**Blocked by:** 07（优化前后基准报告与最终基线结果）、09（覆盖率门禁、Allure 报告与 CI 拆分）

**Status:** resolved

- [x] 依据 07 保存的优化后实测结果生成并提交基线 JSON，内容包含环境标识、场景参数、延迟分位数与错误率；容差通过重复运行观察波动后校准，并在文档中写明依据。
- [x] 比较脚本读取最新压测结果与基线 JSON，对关键场景的延迟分位数和错误率按容差判断：在容差内通过，超出任一项时返回失败并指出场景与指标，缺少或格式错误的输入给出明确错误。
- [x] 比较逻辑有独立单元测试，覆盖容差内通过、延迟超限失败、错误率超限失败、基线缺失或损坏、场景缺失等分支，不依赖真实压测运行。
- [x] 提供可通过手动触发或定时运行的性能任务：启动所需依赖、运行 Locust 场景、执行比较并上传结果报告；任务失败不会影响 PR 必需检查。
- [x] 性能任务在当前仓库环境可运行并产出一次真实结果；若因环境或权限无法在远端触发，需给出本地等价命令与实际运行结果并说明限制。

## Answer

**远端 GitHub Actions 未触发（遵守不 push 约束），第 5 条按工单兜底条款给出本地等价实跑结果。**

- **基线**：`benchmarks/perf-baseline.json`（`schema_version=1`，由 `agent-service/scripts/perf_baseline.py` 从 `benchmarks/results/after/locust_summary.json` + `environment.json` 生成；含 `environment`、`scenario`（users=30 / spawn_rate=10 / run_time=45s / cache_enabled=true）、`metrics.overall` 与 7 个端点、`tolerance`）。基线总体 `error_rate=0.0`、`p50=5.0`、`p95=12.0`、`p99=16.0`、`rps=126.3409`。
- **容差校准**：4 个样本 = 07 `after` + 本轮 `perf_calib_1..3`（同场景参数，均 0 失败），完整样本表、统计与权衡见 `benchmarks/perf-regression.md`，核心指标汇总见 `benchmarks/perf_calibration_summary.json`。公式：延迟上限 `max(基线 * 1.7, 基线 + 4.0ms)`；错误率上限 `基线 + 0.01`（0–1 比率 = 1 个百分点）；RPS 仅参考不判失败。波动摘要：overall p50=5.0 恒定，p95 11–12ms，p99 14–17ms（+6.25%/+1ms）；端点 p50 最大 +11.11%/+1ms，p95 最大 +16.67%/+1ms，p99 常态最大 +31.58%/+6ms（candidates 19→25ms），全部错误率 0.00%。已知误报边界：`calib_3` POST p99=64ms 单次尾部毛刺超 34.0ms 上限，为保留 2 倍延迟劣化检出能力有意不放宽。
- **比较脚本**：`agent-service/scripts/compare_perf.py`（纯标准库，纯函数 `compare_performance` 可 import），示例 `python scripts/compare_perf.py --baseline ../benchmarks/perf-baseline.json --current ../benchmarks/results/perf-ci --json-out ../benchmarks/results/perf-ci/comparison.json --md-out ../benchmarks/results/perf-ci/comparison.md`；不传输出参数则默认写当前结果目录并打印 Markdown。退出码 `0` 通过 / `1` 回归超限（报告列场景、指标、基线、实测、上限、超出幅度）/ `2` 输入缺失、损坏或基线场景缺失（中文 stderr，无 traceback）。
- **本地真实验证**（worktree `agent-service` 目录，主 venv 解释器）：`run_benchmark.py --tag perf_local_check --cache-enabled --users 30 --spawn-rate 10 --run-time 45s` 产出 5696 请求、0 失败、126.25 RPS；`compare_perf.py --baseline ../benchmarks/perf-baseline.json --current ../benchmarks/results/perf_local_check` 实测**退出码 0（32/32 PASS）**，产物留存 `benchmarks/perf-regression-local-check/`。关键数字（p50/p95/p99 ms）：overall 5/11/16；DELETE 9/13/15、GET chat-threads 4/9/14、GET products 3/7/9、candidates 7/11/22、category 3/7/18、PATCH 10/14/24、POST 10/14/25，错误率全 0.00%。注入回归：所有 p95×3 → **退出码 1**（8 项回归，如 overall p95 12→33，上限 20.4，超 +12.6ms）；整体 `error_rate=0.2` → **退出码 1**（overall 0.00%→20.00%，上限 1.00%，超 +19 个百分点）；坏基线/缺字段/缺场景 → **退出码 2**。
- **工作流**：`.github/workflows/perf.yml` 仅 `workflow_dispatch` + `schedule`（每日 UTC 03:17 `17 3 * * *`），无 `pull_request`/`push`，不属于 PR 必需检查；job `perf-regression` 在 `ubuntu-latest` 拉取 PG16+Redis7、跑 Locust 与比较脚本并追加 `$GITHUB_STEP_SUMMARY`；`actions/upload-artifact@v4` 带 `if: always()`，比较步骤不加 `continue-on-error: true`。
- **测试**：`E:\SureGuard\agent-service\.venv\Scripts\python.exe -m pytest -q tests`（81 passed, 1 deselected，较基线 62 新增 19 条）、`--cov=app --cov-report=term`（总覆盖 74.79%，通过 73% 门禁）、`-m unit tests`（28 passed, 54 deselected）；新增 `tests/test_compare_perf.py`（15 条 unit）与 `tests/test_benchmark_utils.py` 新增 4 个参数化用例（该文件共 9 条，含 Windows/Linux `--loop` 与代理差异）。跨平台修复：`run_benchmark.py` 仅 Windows 传 `--loop asyncio:SelectorEventLoop`，仅 Windows 注入本地 7890 代理。

### Review 修复补充

- `docs/adr/0004-baseline-perf-regression.md` 已与 `.github/workflows/perf.yml` 对齐：比较步骤不设 `continue-on-error`，手动/定时任务回归时 job 失败退出（非 PR 门禁），报告上传与 `$GITHUB_STEP_SUMMARY` 用 `if: always()` 留存；job 超时 20 分钟。
- `benchmarks/comparison-report.md:45` 的 `--cache-enabled:$false` 修正为 `--no-cache-enabled`；`run_benchmark.py` 拆函数并给 `subprocess.run` 补 `timeout=`，同时加入 `pg_stat_statements` 直接 SQL 请求量采集。
- 新增同参数两轮实测（`cache_on_dbreq` / `cache_off_dbreq`，30 用户、45s）：业务 SELECT 5607→2332（-58.41%）、全部 SQL calls 29787→13404（-55.00%），RPS 124.51→125.30，p99 43.0→15.0ms，0 失败；证据 `benchmarks/db-request-reduction-summary.json`。
