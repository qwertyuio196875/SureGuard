# 07: 优化前后基准报告与最终基线结果

**What to build:** 在优化模块三件事全部完成后，用与优化前相同的脚本、参数和可比较环境重新运行全部基准，形成一份包含缓存前后、索引前后、SSE 并发前后对比的基准报告，并整理出“优化后”的原始结果供性能回归任务制作基线。

**Blocked by:** 03（流式对话不持有数据库连接与节点短事务）、04（Redis 缓存：产品目录与会话列表）、06（候选产品单 SQL、索引与合成数据验证）

**Status:** resolved

- [x] 在同一环境下重跑 Locust 场景（缓存接入前/后）、SSE 并发脚本（改造前/后）、索引对比（缺索引/有索引），保留原始输出与采集时间、机器与容器环境、并发数、持续时间、合成数据规模和复现命令。
- [x] 报告包含明确的对比表：延迟分位数、吞吐量、错误率；缓存命中率与数据库访问次数变化；SSE 并发完成数、连接池超时数与活跃流期间连接占用；两类查询的执行计划与耗时变化。
- [x] 报告如实列出已知局限：共享环境性能波动、进程内缓存计数的多进程局限、产品当前只读因而无写失效验证、压测使用假 Agent 不包含真实模型耗时等。
- [x] 优化后的原始压测结果被完整保存并标明所用环境，后续性能回归基线必须以此为依据，不允许用未实际运行或环境不一致的数据替代。
- [x] 报告中的每个结论都能对应到 02、03、04、06 的脚本或执行计划输出；没有提升的指标记录现象与可能原因。

## Answer

- **改动**：
  - `agent-service/scripts/run_benchmark.py` / `benchmark_utils.py`：新增 `--cache-enabled`/`--no-cache-enabled` 与隔离 `redis:7-alpine` 容器（默认端口 56379、`sureguard-bench-redis`），按实际开关生成 `cache_status`，`environment.json` 记录 Redis 启用与 inspect 元数据，复现命令统一用 `sys.executable` 并含缓存开关；Locust 窗口前后各抓 `/metrics` 与 PG `xact_commit`，输出 `cache_window_metrics.json`（兼容保留 `metrics_snapshot.json`，`locust_summary.json` schema 不变）；`finally` 可靠清理 PG/Redis 容器与 uvicorn。
  - `agent-service/tests/test_benchmark_cache_metrics.py`：`@pytest.mark.unit` 纯逻辑单测（红→绿），覆盖窗口缓存命中/未命中/命中率、DB xact 差值、缓存状态文案与命令构造。
  - `benchmarks/comparison-report.md`：完整环境、数据规模、复现命令与五类对比表（整体前后、缓存开关归因、SSE、索引/SQL、未提升指标）及已知局限，每个结论附 `benchmarks/results/...` 原始路径。
  - `benchmarks/results/after/` 与 `benchmarks/results/after_cache_off/`：两轮真实实测原始输出；`benchmarks/results/after/` 为工单 10 性能回归基线来源。
- **实测关键数字**（同一优化后 commit `2ceb79e`，Locust 30 用户/spawn 10/45s，SSE 16 并发/池 2+0/超时 2s/0.25s×8）：
  - 整体口径 `before` → `after`：RPS 125.16→126.34，p50 6→5ms、p95 11→12ms、p99 14→16ms，错误率均 0%。
  - 缓存归因 `after_cache_off` → `after`：RPS 125.84→126.34，p50 6→5ms、p95 12→12ms、p99 19→16ms，错误率均 0%；缓存命中增量 3259、未命中 569、命中率 85.14%、失效删除 957、回源错误 0；PG `xact_commit` 增量 1277→1320（代理指标未下降，原因见报告第 3/6 节）。被缓存接口收益明显：产品全量 p50/p95 6/11→3/7ms、分类产品 5/11→3/6ms、会话列表 5/11→4/9ms；候选产品未缓存，基本不变。
  - SSE：`before` 完成 2 / 失败 14 / 池超时 14（`{'TimeoutError': 14}`）/ 活跃流峰值 2；`after_cache_off` 与 `after` 均完成 16 / 失败 0 / 池超时 0 / 检出连接峰值 2 / 溢出 0 / 活跃流峰值 16。
  - 索引（`benchmarks/results/query-index/report.md`）：候选产品 `Seq Scan`→`Bitmap Index Scan(idx_products_active_candidates)`，Execution Time 3.530→3.014ms、Shared Hit 234→142，Sort 仍保留；理赔 `idx_claims_user`→`idx_claims_user_submitted`，常规用户 0.152→0.133ms / Shared Hit 102→103、高选择性对照 0.022→0.023ms / 3→4，Sort 未消除；候选产品改为固定 1 SQL（`tests/test_candidates_query.py` 9 组参数等价性验证）。
- **验证命令与结果**（cwd=`E:\sureguard-worktrees\07-benchmark-report\agent-service`）：
  - `E:\SureGuard\agent-service\.venv\Scripts\python.exe scripts\run_benchmark.py --tag after_cache_off --no-cache-enabled` → 5661 请求、RPS 125.84、p95 12.0ms、db_xact_delta=1277，容器已清理。
  - `E:\SureGuard\agent-service\.venv\Scripts\python.exe scripts\run_benchmark.py --tag after --cache-enabled` → 5700 请求、RPS 126.34、p95 12.0ms、命中率 85.14%、db_xact_delta=1320，容器已清理。
  - `E:\SureGuard\agent-service\.venv\Scripts\python.exe -m pytest -q tests` → `56 passed, 1 deselected`（基线 52 passed + 新增 4 unit 测试）。
  - `E:\SureGuard\agent-service\.venv\Scripts\python.exe -m pytest -q -m unit tests` → `4 passed, 53 deselected`。
  - `git merge --no-ff feat/perf-optimization` → `Already up to date.`（分支已基于 `75c5372`，无新提交需合并）。
  - `docker ps` 无运行容器；58101/55432/56379 均已释放，无残留 uvicorn 进程；`git status --short` 无 `.env`。
- **提交**：`2ceb79e`（领取工单）、`fca11d3`（脚本 Redis 开关与窗口指标）、`9a8ff86`（单元测试）、`b3d8e36`（对比报告与两轮实测结果）、`66e97fe`（本关单提交）。
- **已知限制**：共享 Windows/Docker 宿主噪声；`/metrics` 进程内计数在多 worker/多实例下需聚合；产品只读、仅会话列表做写后删除验证；离线假 Agent 与空产品库、SSE 固定假流不含真实模型/Milvus 耗时；`cache_window_metrics.json` 仅覆盖 Locust 时间窗，`xact_commit` 只是 DB 工作量代理；两轮 1.7/2.9MB `uvicorn.log` 为 SQL echo 噪声（无错误）未提交。详见 `benchmarks/comparison-report.md` 第 6–7 节。
