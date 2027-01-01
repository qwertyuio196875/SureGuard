# 11: 文档收尾：术语表、ADR 与 README 基准章节

**What to build:** 补齐让新成员和面试官能快速理解项目的文档：根目录术语表统一业务与工程术语；四篇 ADR 记录关键取舍及后果；README 更新 Redis 与迁移启动步骤、基准结果摘要、复现命令、性能回归用法和已知局限，并保证全部内容与实际实现及实测数字一致。

**Blocked by:** 10（性能回归比较脚本与手动/定时性能任务）

**Status:** resolved

- [x] 新增根目录 `GLOSSARY.md`，至少包含会话线程、候选产品、理赔记录、转人工工单、状态快照，以及会话边界、会话工厂、缓存 key 规范等本方案统一使用的工程术语，定义与代码实际行为一致。
- [x] 新增四篇 ADR：SSE 对话请求不持有数据库事务、热点读采用 Redis Cache-Aside 与写后删缓存、查询索引变更由 Alembic 版本化管理、性能回归采用基线比较且不阻塞 PR；每篇包含背景、决策、原因与后果，并注明实施中若发生方案调整（如 Alembic baseline 回退）的实际情况。
- [x] README 补充本地 Redis 服务启动方式、Alembic 初始化与旧库标记 baseline 步骤、测试分层运行命令、压测与性能回归的运行方式。
- [x] README 的基准章节包含优化前后结果摘要（缓存、索引、SSE 并发）、指标含义、复现命令、环境信息与已知局限，所有数字与 07 的报告一致，不写未实测的数字。
- [x] 文档中不包含真实密钥、密码或个人数据；命令按文档可执行。

## Answer

### 5 条验收落点

1. **术语表**：新增根目录 `GLOSSARY.md`，覆盖工单全部 8 个必选术语（会话线程、候选产品、理赔记录、转人工工单、状态快照、会话边界、会话工厂、缓存 key 规范），并补产品目录、Cache-Aside、Alembic Baseline、性能基线比较；每条均标明代码位置/表名，并显式区分「会话工厂」（数据库 `async_sessionmaker`）与 `tests/factories.py`「测试数据工厂」。
2. **四篇 ADR**（均含状态、背景、决策、原因含备选方案权衡、后果、实施调整与现状核实）：
   - `docs/adr/0001-sse-no-long-transaction.md`：SSE 对话请求不持有数据库事务
   - `docs/adr/0002-redis-cache-aside.md`：热点读采用 Redis Cache-Aside 与写后删缓存
   - `docs/adr/0003-alembic-query-indexes.md`：查询索引变更由 Alembic 版本化管理（如实写明**未发生 baseline 回退**，一次落定 `0001_baseline` 执行既有 init SQL；并记录真实调整：移除 compose init 挂载、`env.py` 拼接库名、Sort 未消但仍采用新索引）
   - `docs/adr/0004-baseline-perf-regression.md`：性能回归采用基线比较且不阻塞 PR（容差校准与跨平台 loop 调整）
3. **README 运行与测试章节**：`README.md` 的「技术栈」「目录结构」「本地部署与运行 / 1. 启动基础设施 / 2. 配置并启动后端（含 Redis 环境变量、Alembic 初始化与旧库 stamp）/ 4. 运行自动化测试」补充 compose `redis` 服务、`REDIS_*` 配置、新库 `python -m alembic upgrade head`、旧库 `stamp 0001_baseline` + `upgrade head`、unit/integration/perf 分层命令、`--cov=app` 73% 门禁与 `--alluredir` 报告生成（含 JDK/Allure CLI 前提；**Review 修复补充**：`-m unit` 已不依赖 Docker，见文末补充）。
4. **README 基准章节**：新增「压测与性能基准」（采集环境与参数、口径 A/B 与缓存/索引/SSE 摘要表、指标含义、复现命令与退出码、5 项已知局限）及「文档索引」；全部数字逐字对照 `benchmarks/comparison-report.md` 与 `benchmarks/results/after/environment.json`，未改动 `benchmarks/`。
5. **安全与命令核对**：凭据相关字面值均为 `<...>` 占位；全部文档相对链接脚本校验无断链；`python -m alembic --help`、`scripts/run_benchmark.py --help`、`scripts/compare_perf.py --help`、`python -m scripts.benchmark_indexes --help` 逐一实跑确认参数名；未对主库执行 `upgrade`/`stamp`/`downgrade`，未重跑压测。

### 核对方式与测试结果

- 逐条打开 `agent-service/app/modules/chat/router.py`、`service.py`、`agents/schemas.py`、`infra/redis.py`、`core/config.py`、`modules/product/router.py`、`repository.py`、`modules/chat_thread/router.py`、`service.py`、`alembic/env.py`、`alembic/versions/0001_baseline.py`、`0002_query_indexes.py`、`deploy/docker-compose.yml`、`.github/workflows/ci.yml`、`perf.yml` 核实文档描述。
- README 与 `benchmarks/comparison-report.md` 关键数字字符串程序化比对一致（125.16/126.34/125.84、85.14%、3259/569/957、1277/1320、3.530/3.014、234/142、0.152/0.133、0.022/0.023、2.203s/2.233s/2.229s、环境字段等）。
- marker 收集核对：`unit` 28/82、`integration` 53/82、`perf` 1/82，与 README 一致。
- 主 venv 全量测试（cwd `agent-service`）：`& E:\SureGuard\agent-service\.venv\Scripts\python.exe -m pytest -q tests` → **81 passed, 1 deselected, 16 warnings in 10.61s**，无回归。
- 远端 GitHub Actions 未实跑（不 push）；`alembic upgrade/stamp` 仅对照代码与 `--help` 验证，未对数据库执行。

### Review 修复补充

- README 中「`-m unit` 仍需 Docker」更新为惰性容器 + 35 项 unit 无 Docker 实测（`DOCKER_HOST=tcp://127.0.0.1:9`）；CI 产物段补充 `allure-report` HTML 与 `allure-results` 原始数据的区别。
- README 与 `benchmarks/comparison-report.md` 补入 `pg_stat_statements` 直接 DB 请求减少量（SELECT -58.41%，全部 SQL -55.00%）与证据路径；`docs/adr/0004` 与 `perf.yml` 回归失败语义对齐；`.scratch/backend-perf-test-infra/spec.md` 第 111 行后追加 A2 实施调整说明（`row_number()` 单 SQL 等价替代 `VALUES`+LATERAL）。
- 全量测试现 93 passed, 1 deselected，unit 35 / integration 58 / perf 1；覆盖率 ≥73% 门禁通过。
