# Code Review：`master..feat/perf-optimization`

- 固定点：`master`（`8bebf47b519500c1f166cd5eec5c6c511e219c07`，与 merge-base 相同）
- 评审时 HEAD：`b9c5c6a`（52 条提交，`git ls-files --others --exclude-standard` 为空）
- Diff 命令：`git diff --merge-base master`、`git ls-files --others --exclude-standard`
- 评审方式：Standards 与 Spec 两个独立子智能体并行只读评审；两轴结果不合并重排。

---

## Standards

评审范围与规范来源确认：规范来源为 `AGENTS.md`、`docs/agents/domain.md`、`GLOSSARY.md`、`docs/adr/0001~0004` 及全局 `AGENTS.md` / `common.md` / `python-standards.md` / `java-standards.md` / `git-workflow.md`。仓库无 `CODING_STANDARDS.md` / `CONTRIBUTING.md` / `.ruff.toml`。`pyproject.toml` 未配置 ruff/mypy，Python 规范项无工具强制。52 条提交信息符合 Conventional Commits；缓存 TTL/抖动/空值短 TTL/写后删、索引 EXPLAIN 依据、日志脱敏、无泄露密钥等已核对通过。

### (a) 成文规范核对

**硬性违规**
1. 裸吞异常 `except Exception: pass`：`agent-service/scripts/sse_concurrency.py:206-207`（采样失败静默丢弃，导致峰值统计失真）。→ 捕具体异常并记录计数/告警。严重度：中。
2. 函数超过 50 行（`python-standards.md`「函数不超过 50 行」）：
   - `agent-service/scripts/run_benchmark.py:315-587` `main()` 273 行、`:224-312` `_write_summary()` 89 行（中）
   - `agent-service/scripts/benchmark_indexes.py:207-296` `_build_report()` 90 行、`:299-355` `run_benchmark()` 57 行（低）
   - `agent-service/scripts/sse_concurrency.py:158-288` `run_sse_concurrency()` 131 行（中）
   - `agent-service/scripts/generate_synthetic_data.py:63-137` `generate_synthetic_data()` 75 行（低）
   - `agent-service/tests/test_synthetic_data.py:21-75` 测试函数 55 行（低）
3. 参数超过 5 个（同上「参数不超过 5 个」）：
   - `sse_concurrency.py:158-172` `run_sse_concurrency` 12 个参数 → 数据类打包（中）
   - `benchmark_utils.py:132-143` `build_locust_command` 9 个参数（低）
   - `generate_synthetic_data.py:63-71` `generate_synthetic_data` 6 个参数（低）
   - `tests/test_redis_cache.py:279,309` 两个测试 6 个 fixture 参数（低）
4. 新增函数缺类型标注（`python-standards.md`「新增函数写参数和返回值标注」）：
   - `app/infra/redis.py:51-58` `cache_get_or_load` 无返回标注、`loader` 未标注、`adapter` 未参数化（中）
   - `scripts/compare_perf.py:28..88` 多个校验 helper 入参/返回未标注（低）
   - `sse_concurrency.py:195,229` 内部协程函数无返回标注（低）

**可商榷项**
- `print` 用于 CLI 输出（脚本 stdout 即接口；conftest 回退提示 2 处宜改 `logger`）。
- 子进程无超时：`run_benchmark.py` 多处 `docker`/`alembic`/`locust` `subprocess.run` 无 `timeout=`；`perf.yml` 无 `timeout-minutes`（中）。
- 路由层承载缓存业务逻辑：`product/router.py:28-35`、`chat_thread/router.py:45-52` 拼 key/选 TTL（宜下沉 service，中）。
- `generate_synthetic_data.py:178-189` 单事务插 20 万行未分批提交（中）。
- 脚本/夹具中硬编码离线哑值凭据（隔离容器口令与哑值 API key；非真实密钥，可集中常量并注明，低）。
- `docs/adr/0004-baseline-perf-regression.md:18` 写比较步骤 `continue-on-error: true`，与 `.github/workflows/perf.yml:41-48` 实际不符（应改 ADR 对齐实际，低）。
- `tests/test_compare_perf.py:5` 直接 `import yaml` 但未在 dev 依赖声明 `pyyaml`（低）。
- `chat/service.py:21-95` `chat_stream()` 75 行、`orchestrator.py:96-146` `claim_node()` 51 行改动后仍超 50 行（低）。

### (b) Fowler 基线 smell（判断题）
1. `test_metrics_endpoint.py:84-88` 与 `:152-156` 重复定义 `_collect_stream`（低）。
2. `benchmark_utils.py:20-29` `parse_metrics` 与 `:32-41` `_parse_cache_counters` 循环形状重复（低）。
3. 迁移/索引辅助 `_psycopg_url`/`_database_url`/`_alembic_config`/`_index_definitions` 在 3 个测试/脚本重复（低）。
4. 缓存 key 字符串手工重复拼接（`chat_thread` 四处、`product` 一处），读写存在漂移风险 → 统一 key 构造函数（中）。
5. `DatabaseSettings.build_url` 漏库名路径的规避拼 URL 逻辑在 `alembic/env.py`、`conftest.py`、`generate_synthetic_data.py` 三处重复（中）。
6. `sse_concurrency` 池/流参数组与 `run_benchmark` 环境字段组形成 Data Clumps（中）。
7. `run_benchmark.py` 多职责聚合（Divergent Change，可用同文件拆函数收敛，避免大范围搬文件）（中）。
8. `build_locust_command` 的 `index_url`/`locust_version`/`python_version` 为 Speculative Generality（无人传非默认值，内联常量）（低）。

Standards 汇总：硬性违规 14 处（4 类），判断题 smell 8 条。最严重：`sse_concurrency.py` 裸吞异常与超长函数/12 参数、缓存 key 手工重复。

---

## Spec

评审前只读验证：全量 pytest `81 passed, 1 deselected`、覆盖率 `74.79%`（门禁 73% 通过）；`uv lock --check` 通过；无未跟踪文件。

### (a) 缺失或部分实现
- **A1**（`spec.md:168`「查询计划断言使用独立测试数据库，避免影响回滚测试事务」）：`tests/test_explain_indexes.py` 用共享 `db_session` 外层事务，且 EXPLAIN 的手写简化 SQL 而非真实 Repository SQL。部分覆盖。
- **A2**（`spec.md:111` 指定 `VALUES` 数据源 + 横向关联单 SQL）：`repository.py:50-70` 用 `row_number()` 窗口函数实现。外部语义等价（测试通过），实现机制偏离。
- **A3**（`spec.md:129` 缓存前后期采集「数据库请求减少量」）：报告只有命中率与未下降的 `xact_commit` 代理（1277→1320），未直接采集数据库请求数减少量。
- **A4**（`spec.md:145`「Allure 报告在 CI 中生成并作为构建产物上传」）：`ci.yml` 只生成并上传原始 `allure-results/`，未在 CI `allure generate` 生成报告上传（工单 09 文字允许原始结果，spec 要求生成报告）。
- **A5**（`spec.md:164`「写入数据库失败时不产生脏缓存」、`spec.md:103`「提交成功后再删除缓存」）：`test_redis_cache.py` 用 `allow_nested_begin` 把 `session.begin()` 替换为 flush，未测真实 commit/rollback 边界。
- **A6**（`spec.md:138` `unit` 定义为「无外部服务、纯逻辑」）：`conftest.py:114,121` 模块导入即启动 PG/Redis 容器，导致 `-m unit` 仍需 Docker。

### (b) Scope creep
- **B1**（`spec.md:189,195`）：`b17fbbe fix(rag): 新增 get_retriever 惰性获取入口供工具调用`（`tools.py`、`rag/__init__.py`）在 `master..HEAD` 内但与 spec 无关。**核查**：属 spec 开工前分支/工作区已存在的预置改动，按要求保留不覆盖、不回退，记录归属说明。
- **B2**（`spec.md:189`）：`pyproject.toml` 增加非默认 `pypi.org` 索引，既有包 `uv.lock` source URL 由清华改为 pypi.org（包版本未变；本机清华源 403，离线锁文件已自洽，避免再次换源抖动）。记录原因不强行回退。

### (c) 看似已实现但实现有误
- **C1**（`spec.md:121` 无新索引 baseline 与 head 对比）：`benchmark_indexes.py` 先 `upgrade 0002` 再同时采 `indexes_before` 和 `indexes_after`，导致 `benchmarks/results/query-index/explain-before.json` 的 `meta.indexes_before` 错为 head 索引（无 `idx_claims_user`）。
- **C2**（`spec.md:106,119` 环境配置连接地址/密码与 Alembic 初始化）：`alembic/env.py` 把含特殊字符密码经 `quote_plus` 编码（产生 `%`）后直接 `config.set_main_option("sqlalchemy.url", ...)`，触发 `ValueError: invalid interpolation syntax`，真实含特殊字符密码下 `alembic upgrade head` 直接崩溃。最严重问题。
- **C3**（`spec.md:127` SSE 并发脚本可复用构造）：`sse_concurrency.py` 只覆盖 `get_session` 依赖，而路由已改用 `get_session_factory`；自定义 engine/池时脚本会误用全局工厂（当前 `main` 因环境变量巧合未暴露）。
- **C4**（`spec.md:153` 可复现）：`benchmarks/comparison-report.md:45` 复现命令写成 `--cache-enabled:$false`，`BooleanOptionalAction` 只接受 `--no-cache-enabled`。
- **C5**（`spec.md:96`「Redis 异常时直接回源数据库，不阻断请求」）：`app/infra/redis.py:72` `adapter.validate_json(raw)` 在 try 外，缓存内容损坏/结构过期时 `ValidationError` 直接抛成 500 而非回源降级。

### 已知权衡/豁免核对（不计为缺陷）
- 工单 12 Playwright 选做未实施：`spec.md:72,147,188` 与工单 12 明确豁免，有依据。
- 基线 JSON 用优化后校准结果、容差 `max(1.7x, +4ms)` 与错误率 `+0.01`：工单 10 与 `benchmarks/perf-regression.md` 已按 `spec.md:133` 写明校准依据与权衡。
- 远端 GitHub Actions 未跑（不 push）：工单 09/10 验收兜底条款允许本地等价验证。
- 进程内指标多 worker 局限、产品只读靠 TTL：均有 `spec.md:107,104` 明确依据。

Spec 汇总：(a) 6 条（A1–A6），(b) 2 条（B1–B2），(c) 5 条（C1–C5）。最严重：C2 Alembic URL `%` 插值崩溃；其次 C1 基线索引元数据错误。

---

## 处理结论与最终验证记录（主智能体复核）

### 逐条处理结果

| 评审项 | 处理结论 | 落地说明 |
|---|---|---|
| Standards 硬性违规（裸吞异常、函数 >50 行、参数 >5 个、缺类型标注） | 已修复 | `sse_concurrency.py` 改捕具体异常并计数告警、引入 `SSEProbeConfig`；`run_benchmark.py`（`main`/`_write_summary`）、`benchmark_indexes.py`、`generate_synthetic_data.py`（另改为分批 commit）、`chat/service.py::chat_stream`、`orchestrator.py::claim_node`、`test_synthetic_data.py` 拆分至 ≤50 行；超参函数收敛参数或打包配置 dataclass；`cache_get_or_load`、`compare_perf.py` 等补齐类型标注。唯一保留：`test_explain_indexes.py` 的 SQLAlchemy `before_cursor_execute` 回调固定 6 参数属框架签名契约。提交 `748ed7a`、`13ab20a` 等。 |
| Standards 可商榷项（子进程无超时、路由层缓存、conftest 用 `print`、哑值口令硬编码、ADR 0004 与 `perf.yml` 不符、`pyyaml` 未声明） | 已修复 | 脚本 `subprocess.run` 补 `timeout=`；缓存读取下沉到 `ProductService` / `ChatThreadService` 并统一 `product_catalog_key` / `thread_list_key`；conftest 回退提示改 `logger.warning`；隔离容器哑值口令集中为可环境变量覆盖的常量并注明非敏感；ADR 0004 改为与 `perf.yml` 实际行为一致（比较步骤无 `continue-on-error`、汇总步骤 `if: always()`），两份 workflow 补 `timeout-minutes`；dev 依赖离线补 `pyyaml`（`6126c01`，未改既有包版本与 URL）。 |
| Standards smell（`_collect_stream` 重复、`parse_metrics` 重复解析、迁移/URL 工具三处重复、Data Clumps、`build_locust_command` 冗余参数等） | 已修复 | 重复函数与解析循环合并、URL 辅助复用 `DatabaseSettings.build_url` / 公共工具、`build_locust_command` 内联常量并收敛参数（`748ed7a` 等）。 |
| Spec C1（`indexes_before` 误记为升级后索引） | 已修复 | `benchmark_indexes.py` 先采 `indexes_before` 再升级；在隔离 `0001_baseline` 库实测 49 个真实索引回填 `benchmarks/results/query-index/explain-before.json`（含 `idx_claims_user`，不含两个新索引；`indexes_after` 50 个），EXPLAIN 计时数据未改动，报告加勘误脚注。 |
| Spec C2（Alembic `%` 插值崩溃 + `build_url` 缺库名） | 已修复 | `DatabaseSettings.build_url` 补 `path=self.name`；`alembic/env.py` 写 ini 选项时 `url.replace("%", "%%")` 转义、`get_main_option` 自动还原；三处重复 `quote_plus` 消除；新增 `tests/test_database_url.py` 覆盖 `@ : / # %` 特殊字符密码与往返断言（`13ab20a`）。 |
| Spec C3（SSE 脚本覆盖旧 `get_session`） | 已修复 | `sse_concurrency.py` 正确 `dependency_overrides[get_session_factory]`，外部传入自定义 engine/session_factory 真正生效（`6e7daa6`）。 |
| Spec C4（报告 `--cache-enabled:$false` 无效命令） | 已修复 | `comparison-report.md` 改为 `--no-cache-enabled`。 |
| Spec C5（缓存反序列化失败未回源） | 已修复 | `app/infra/redis.py` `_decode_hit` 捕获 `ValidationError`/`ValueError`、记指标与 WARN（不输出 payload）、删坏 key 并回源刷新缓存；新增坏缓存回源测试（`13ab20a`）。 |
| Spec A1（EXPLAIN 用共享事务与手写简化 SQL） | 已修复 | `test_explain_indexes.py` 在独立临时库 `explain_plan_test`（`alembic upgrade head`）上造数并 ANALYZE，用 `before_cursor_execute` 捕获 `ClaimRepository.list_by_user` 与 `ProductRepository.find_candidates` 真实 SQL 执行 `EXPLAIN (ANALYZE, BUFFERS)`，断言命中 `idx_claims_user_submitted` 与 `idx_products_active_candidates` 且无 Seq Scan，测完 DROP DATABASE（`d02ad02`）。 |
| Spec A2（`VALUES`+LATERAL 与 `row_number()` 实现方式差异） | 记录实施调整，保留代码 | `row_number()` 单 SQL 已通过等价测试与 EXPLAIN 实测，为避免已归档 `query-index` 报告 SQL 与代码失配不改写 SQL；已在 `spec.md` 对应段后追加实施调整说明并在 `repository.py` 注释注明。 |
| Spec A3（数据库请求减少量未直接采集） | 已修复 | 压测脚本启用 `pg_stat_statements`，Locust 窗口前 `pg_stat_statements_reset()`、结束后采 `sum(calls)`；两轮 30 用户 / 45s 实测写入 `benchmarks/db-request-reduction-summary.json`：开缓存 SELECT 2,332 次 vs 关缓存 5,607 次，**SELECT 减少 3,275 次（58.41%）**，总 SQL calls 减少 55.00%，命中率 86.21%，错误 0；已写入 `comparison-report.md` 与 README（`e97836a`）。 |
| Spec A4（CI 只上传原始 Allure 结果未生成报告） | 已修复 | `.github/workflows/ci.yml` 新增 `Generate Allure report`（`if: always()`，固定 Allure 2.46.2）与 `Upload Allure HTML report`（产物 `allure-report`），保留 `allure-results` 与覆盖率产物；README 已更新（`6e7daa6`）。 |
| Spec A5（写后删/回滚测试绕过真实 commit） | 已修复 | `test_redis_cache.py` 新增真实事务 commit/rollback 集成用例覆盖提交后删缓存、写库失败回滚不删旧缓存、删缓存失败仅告警且数据落库（`365f491`）。 |
| Spec A6（`-m unit` 仍需 Docker） | 已修复 | `conftest.py` 改为惰性启动 PG/Redis 容器并刷新 engine 与 `settings.db` 单例；主智能体复核全量通过，子智能体在 `DOCKER_HOST=tcp://127.0.0.1:9` 且清空 `TEST_DATABASE_URL`/`TEST_REDIS_URL` 下实测 `-m unit` `35 passed`（`dd5afa3`）。 |
| Spec B1（`b17fbbe` RAG `get_retriever` 预置提交在 diff 中） | 保留不回退（已说明归属） | 属 spec 开工前分支既有提交（测试 `_rag_stub` 夹具依赖 `get_retriever`），按不覆盖/不回退既有工作纪律保留并在此记录归属。 |
| Spec B2（`pyproject` 额外 pypi 索引与 lock source URL 变化） | 保留并说明原因 | 包版本未变；本机清华源返回 403，回切会导致离线/在线锁文件不一致，保留当前自洽 lock。 |
| 工单 12 Playwright 选做冒烟 | `wontfix`（选做未实施） | 符合 `spec.md:72,147,188` 与工单 12 明确豁免；工单状态为 `wontfix`，其余 01–11 工单为 `resolved`。 |
| 远端 GitHub Actions 未运行 | 已知限制（有工单 09/10 兜底许可） | 按用户约束未 push、未建 PR；`ci.yml`/`perf.yml` 本地用 PyYAML 校验语法与条件，`allure generate` 命令沿用本地 2.46.2 实测结论。首次远端运行存在 Allure CLI 下载步骤网络可用性风险。 |

### 主智能体最终验证（集成分支 `feat/perf-optimization`）

- 复核提交基点：`master` = `8bebf47b519500c1f166cd5eec5c6c511e219c07`，`git rev-list --count master..HEAD` = **62** 条提交；`git worktree list` 仅剩 `E:/SureGuard`，01–11 implementer worktree 全部清理完毕。
- 全量测试与覆盖率门禁（`agent-service` 下 `.venv` Python 实跑）：`pytest -q tests --cov=app --cov-report=term` → **93 passed, 1 deselected**（排除项为 `perf` 标记压测用例），总覆盖率 **74.82%**（门禁 `fail_under = 73` 通过）。
- `uv.lock`：离线锁文件通过 `uv lock --check`，除补 `pyyaml` dev 声明外未改既有包版本或 source URL。
- 产物与状态核对：`git status` 干净，无 `.env`、`.coverage`、`coverage.xml`、临时压测日志被跟踪；无 `sureguard-bench-*` 或 Testcontainers 残留容器。
- **Git 远程操作**：未 push、未创建 PR、未修改远程分支；集成分支 `feat/perf-optimization` 最新提交为本 review 记录提交（修复提交链 `13ab20a..d02ad02`）。
