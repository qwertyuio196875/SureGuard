# 0004: 性能回归采用基线比较且不阻塞 PR

- **状态**：已采纳（2027-01-01，工单 10 实施并验证）
- **相关术语**：[性能基线比较](../../GLOSSARY.md#性能基线比较-performance-baseline-comparison)、[缓存 key 规范](../../GLOSSARY.md#缓存-key-规范-cache-key-convention)

## 背景

项目已有 `scripts/run_benchmark.py` 与 `benchmarks/comparison-report.md` 提供一次性优化前后对比，但缺少可持续的回归检测机制：每次手动跑压测只得到绝对数字，没有“是否劣化”的自动判定；而若把共享 Windows/Docker 环境下的 Locust 压测设为 PR 必过门禁，又会被环境噪声与偶发尾部毛刺反复误拦。因此需要一套固定场景、固定容差、可解释的基线比较，并明确它在 CI 中的定位。

## 决策

1. **提交版基线来自优化后实测**：`benchmarks/perf-baseline.json`（`schema_version=1`）由 `agent-service/scripts/perf_baseline.py` 从 `benchmarks/results/after/locust_summary.json` 与 `environment.json` 生成；场景固定为 `--users 30 --spawn-rate 10 --run-time 45s --cache-enabled`（隔离 PG16 + Redis7，应用池 `10/20/30`）。基线 `overall`：`error_rate=0.0`、`p50=5.0ms`、`p95=12.0ms`、`p99=16.0ms`、`rps=126.3409`。
2. **容差公式**：基于 4 个零失败样本（`after` + `perf_calib_1..3`，`benchmarks/perf-regression.md` 与 `benchmarks/perf_calibration_summary.json`）校准：
   - 延迟上限 = `max(基线 × 1.7, 基线 + 4.0ms)`（覆盖 Locust 毫秒取整粒度）；
   - 错误率上限 = `基线 + 0.01`（0–1 比率，即 1 个百分点；基线为 0 时相对容差无意义）；
   - 对每个场景（overall + 7 个端点）的 `error_rate`、`p50_ms`、`p95_ms`、`p99_ms` 逐项判定，共 32 项；RPS 仅作参考，不单独判失败。
3. **比较脚本与退出码**：`agent-service/scripts/compare_perf.py`（仅标准库，纯函数 `compare_performance(baseline, current)`）支持 `--baseline`、`--current`（`locust_summary.json` 或结果目录）、`--json-out`、`--md-out`；退出码 `0` 通过 / `1` 回归超限（输出场景、指标、基线、实测、上限、超出幅度）/ `2` 输入缺失、JSON 损坏或必需字段缺失（stderr 中文原因）。
4. **不阻塞 PR**：`.github/workflows/perf.yml` 仅由 `workflow_dispatch` 与 `schedule`（cron `17 3 * * *`，UTC 每日 03:17）触发，不在 `pull_request` / `push` 触发；job `perf-regression` 在 `ubuntu-latest` 上起 PG16 + Redis7，跑 `run_benchmark.py --tag perf-ci --cache-enabled --users 30 --spawn-rate 10 --run-time 45s` 与 `compare_perf.py` 比对 `../benchmarks/perf-baseline.json`，追加 `$GITHUB_STEP_SUMMARY`。比较步骤不设 `continue-on-error`，手动/定时任务发现回归时 job 以失败退出（但不阻塞 PR）；追加 `$GITHUB_STEP_SUMMARY` 与上传 `benchmarks/results/perf-ci/`（含比较 JSON/MD）步骤使用 `if: always()` 保证失败时也留存报告。PR 的功能质量门禁由 `.github/workflows/ci.yml` 的 `functional-quality` 独立承担。

## 原因（含备选方案权衡）

- **基线取优化后实测**：以当前稳定态为起点守护后续回归，避免用旧性能掩盖已获得的 SSE 与缓存收益；若未来有意接受新基线，需显式更新 `benchmarks/perf-baseline.json` 并记录校准依据。
- **选用比例 + 绝对下限的宽容差**：常态抖动为 overall p50 稳定 5.0ms、p95 11–12ms、p99 14–17ms（+6.25%/+1ms），单端点 p50 最大 +11.11%/1ms、p95 最大 +16.67%/1ms、p99 常态最大 +31.58%/6ms；`1.7×` 或 `+4ms` 既覆盖这些抖动，又能对基线 >4ms 指标的 2 倍持续劣化判失败（如 overall p95 12→24ms > 上限 20.4ms；POST p95 15→30ms > 25.5ms）。对基线 3–4ms 的极低延迟指标，4ms 下限意味着需 >2.33 倍（如 3→8ms）才失败，这是为规避毫秒取整噪声的有意让步。
- **备选 A：严格阈值（如 +10% 或固定 +2ms）**：共享 Windows/Docker 环境下必然频繁误报，压测结果失去可信度。
- **备选 B：把 perf job 设为 PR 必过门禁**：PR 每次都要等 45s + 容器拉起，且偶发毛刺会阻断无关改动；因此拆分为手动/定时回归 + 始终上传报告，由人查看趋势与明细。
- **备选 C：只比整体 RPS**：本地短请求已接近 ~125 RPS 发包上限（口径 A 125.16→126.34 RPS），吞吐不敏感；改以分端点延迟与错误率为主，更能定位真实退化。

## 后果

- **收益**：本地实测 `perf_local_check`（30 用户 / 45s / 缓存开，5696 请求、0 失败、126.25 RPS）经 `compare_perf.py` 判为退出码 `0`、`32/32 PASS`；人为污染验证坏输入退出码 `1`（p95 注入 33ms 判 8 项回归、错误率 0.2 判超限）与 `2`（缺字段/缺文件）；`tests/test_compare_perf.py` 与 `tests/test_benchmark_utils.py` 覆盖纯逻辑与跨平台工具路径。
- **代价与已知误报边界**：`calib_3` 出现单次 `POST /api/v1/chat-threads` p99=64ms 尾部毛刺，超出该端点 34.0ms 上限；若放宽到 `3.2×` 包容此点，将丧失 2 倍持续劣化的检出能力，权衡后接受小概率单次毛刺误报（可手动重跑确认）。容差较宽对 3–4ms 指标也降低灵敏度。
- **风险**：远端 GitHub Actions 尚未实跑（工单 10 禁止 push），`perf.yml` 在 Linux CI 上的端到端执行需集成后确认；报告上传不受比较结果影响（`if: always()`），便于事后分析。

## 实施调整与现状核实

- **跨平台调整**：Linux CI 不设本机代理；仅 Windows 下 `scripts/run_benchmark.py` 强制 `--loop asyncio:SelectorEventLoop` 与注入本机 `127.0.0.1:7890` 代理（`fix` 提交 `4806cb5`），`tests/test_benchmark_utils.py` 中相关用例按 `os.name` 分流，避免在 Linux 上误判。
- **CI 职责拆分**：`.github/workflows/ci.yml` 只承担 PR/push 的功能质量与覆盖率/Allure 产物；`.github/workflows/perf.yml` 只承担手动+定时性能回归，不参与 PR 门禁。
- 现状核实：`benchmarks/perf-baseline.json`、`benchmarks/perf-regression.md`、`agent-service/scripts/compare_perf.py`、`agent-service/scripts/run_benchmark.py` 与 `.github/workflows/perf.yml` 与上述决策一致。
