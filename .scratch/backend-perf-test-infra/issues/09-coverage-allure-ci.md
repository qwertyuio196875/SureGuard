# 09: 覆盖率门禁、Allure 报告与 CI 拆分

**What to build:** 在测试分层基础上把质量控制接入 CI：PR 任务运行不含 perf 的功能测试、执行基于实测基线设定的覆盖率门禁，并产出覆盖率报告与 Allure 测试报告作为构建产物；性能相关任务从 PR 必需流程中分离。

**Blocked by:** 08（测试分层、数据工厂与 Testcontainers Redis）

**Status:** resolved

- [x] 先测量当前功能测试的实际覆盖率，再把覆盖率门禁设在略低于实测基线的位置；门禁低于阈值时 CI 返回失败，配置中保留阈值来源说明。
- [x] CI 的 PR 流程运行排除 perf 标记的功能测试，自动启动所需 PostgreSQL 与 Redis 容器，并上传覆盖率报告与 Allure 测试结果作为构建产物。
- [x] 生成的 Allure 报告能正确展示用例名称、通过/失败状态与耗时；失败用例有可定位的错误信息。
- [x] 性能压测不放在 PR 必需流程中，CI 结构清楚地区分功能质量任务与性能任务，后续性能任务可在不修改 PR 必需步骤的情况下独立触发。
- [x] 功能测试、覆盖率门禁与报告上传在 CI 远端环境实际通过；若受仓库权限或环境限制未能在远端验证，需在结果中明确说明并给出本地等价验证结果。

## Answer

**远端 CI 未执行（遵守不 push/不建 PR 约束），以下为本地等价验证结果。** 所有验证在 worktree `E:\sureguard-worktrees\09-coverage-allure`（分支 `feat/perf-09-coverage-allure`，基线 `7328da3`）完成。

### 改动文件
- `agent-service/pyproject.toml`：`[dependency-groups].dev` 增加 `allure-pytest>=2.17.0`、`pytest-cov>=7.1.0`；新增 `[tool.coverage.run]`（`source = ["app"]`）与 `[tool.coverage.report]`（`fail_under = 73`、`show_missing = true`），注释保留阈值来源。
- `agent-service/uv.lock`：`uv lock --index https://pypi.org/simple/` 更新，仅新增 `allure-pytest 2.17.0`、`allure-python-commons 2.17.0`、`coverage 7.18.1`、`pytest-cov 7.1.0`，既有包版本无变化（因走 pypi.org 解析，既有包 source URL 由清华镜像改为 pypi.org，清华镜像 URL 在 pyproject 中保持不变）。
- `.github/workflows/ci.yml`：job 改名 `functional-quality`（`pytest (functional + coverage + Allure)`），保留 `push [master, main]` + `pull_request`，`permissions: contents: read`；执行 `uv run pytest -m "not perf" tests --cov=app --cov-report=xml --cov-report=term --alluredir=allure-results`，覆盖率门禁单一来源为 `pyproject.toml`；`actions/upload-artifact@v4` 上传 `coverage.xml` + `.coverage` 与 `allure-results/`，两步均带 `if: always()`；注释说明 PG16/Redis7 由 conftest Testcontainers 自举、ubuntu-latest 自带 Docker。
- `.github/workflows/perf.yml`（新增）：仅 `workflow_dispatch:` 触发，不含 `pull_request` / `push` / `schedule`，注明不属于 PR 必需检查、定时与 Locust 基线比较由工单 10 扩展；提供最小冒烟 `uv run pytest -m perf -q tests/test_sse_concurrency_perf.py`。
- `.gitignore`：补 `.coverage`、`coverage.xml`、`coverage.json`、`htmlcov/`、`allure-results/`、`allure-report/`。
- 本工单文件：状态 `claimed` → `resolved`，验收项全勾选，追加本 Answer。

### 覆盖率实测与门禁阈值来源
- 测量日期 2027-01-01，基线提交 `7328da3`，命令：`pytest -m "not perf" -q tests --cov=app --cov-report=term-missing`。
- 实测 **74.79%**（718/960 语句覆盖，242 未覆盖；报告取整显示 75%）。`--cov=app` 仅覆盖 `app` 包，不含测试与 `scripts/`。
- 门禁设 **73**：向下取整 74 再留 1 个百分点余量，既避免测试抖动误伤，又阻止明显回退；阈值来源与重测命令写在 `pyproject.toml` 注释中。
- 正向验证：`pytest -m "not perf" -q tests --cov=app --cov-report=xml --cov-report=term`（不传 `--cov-fail-under`，读配置）→ `Required test coverage of 73.0% reached. Total coverage: 74.79%`，`62 passed, 1 deselected`，**退出码 0**，产出 `coverage.xml`。
- 反向验证：`pytest -m unit -q tests --cov=app --cov-fail-under=99` → `ERROR: Coverage failure: total of 51 is less than fail-under=99` / `FAIL Required test coverage of 99% not reached. Total coverage: 51.46%`，`9 passed, 54 deselected`，**退出码 1**。

### Allure 报告验证
- `pytest -m "not perf" -q tests --cov=app --cov-report=term --alluredir=allure-results`：退出码 0，生成 62 个 `*-result.json`。每个用例 `name`/`fullName` 非空，`status=passed`，顶层 `start`/`stop` 存在，耗时 0–1041 ms。
- 负向探针：临时创建 `tests/test_zz_allure_fail_probe.py`（`assert 1 == 2, "allure-failure-probe-expected"`），运行 `pytest -q tests/test_zz_allure_fail_probe.py --cov=app --cov-fail-under=0 --alluredir=allure-results`（退出码 1），验证后立即删除该文件。生成 1 个 `status=failed` 结果，`statusDetails.message` = `AssertionError: allure-failure-probe-expected\nassert 1 == 2`，`statusDetails.trace` 非空（217 字符，含文件行号）。
- 真实 Allure CLI：从 Maven Central 经 7890 代理下载 `allure-commandline 2.46.2` 到仓库外 `C:\Users\33569\AppData\Local\Temp\opencode\allure-cli`，用 JDK 21 执行 `allure.bat generate <allure-results> -o <临时 html 目录> --clean` → `Report successfully generated`（退出码 0）。报告数据：`widgets/summary.json` `statistic = {passed: 62, failed: 1, broken: 0, skipped: 0, total: 63}`，`time.duration = 23151 ms`；`data/suites.csv` 63 行含 `NAME`/`STATUS`/`DURATION IN MS`；`data/test-cases/*.json` 63 个，全部有 `name` 与 `time.duration`，失败用例 `statusMessage` 含 `allure-failure-probe-expected`、`statusTrace` 非空可定位。所有生成物位于 gitignore 目录或仓库外，未提交。

### 工作流 YAML 校验与本地等价验证清单
- Python `yaml.safe_load` 校验（含 PyYAML 将 `on` 解析为布尔 `True` 的处理）：`ci.yml` 触发 `push [master, main]` + `pull_request`，job `functional-quality`，无 perf 测试命令、无命令行 `--cov-fail-under`，上传步骤 2 个且均 `if: always()`、路径含 `coverage.xml` 与 `allure-results/`；`perf.yml` 触发仅 `workflow_dispatch`，job `perf-smoke` 运行 `-m perf`。
- 默认全套件最终复测（探针已删除）：`E:\SureGuard\agent-service\.venv\Scripts\python.exe -m pytest -q tests` → **62 passed, 1 deselected**（退出码 0），功能测试覆盖无回退。
- 远端 GitHub Actions 未运行：本任务严格禁止 push、建 PR，因此验收第 5 条以本地等价验证证据闭环；远端真实运行需在合并至集成分支并推送后由 GitHub Actions 验证。

### Review 修复补充

- `.github/workflows/ci.yml` 新增 `Generate Allure report`（`if: always()`，先 `command -v allure` 否则下载固定版本 2.46.2，执行与本地验证一致的 `allure generate allure-results --clean -o allure-report`）与 `Upload Allure HTML report`（`if: always()`，`actions/upload-artifact@v4`，artifact `allure-report`）；原有 `allure-results` 与覆盖率上传步骤保留。
- `ci.yml` / `perf.yml` 的 job 补 `timeout-minutes: 15`（perf 压测 job 20），`perf.yml` 写 `$GITHUB_STEP_SUMMARY` 步骤补 `if: always()`；`dev` 依赖显式声明 `pyyaml` 并离线更新 lock，`uv lock --check` 通过。
- 已用 PyYAML 解析验证两个 workflow 语法与步骤条件；远端 GitHub Actions 仍未执行（遵守不 push 约束）。
