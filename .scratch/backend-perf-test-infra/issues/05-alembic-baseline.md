# 05: Alembic 迁移基线

**What to build:** 引入 Alembic 并建立与当前数据库结构、演示种子数据一致的 baseline 版本，让本地新库、测试容器与 CI 都通过同一条迁移命令初始化数据库，为后续索引变更提供可回滚的版本管理能力。

**Blocked by:** 02（压测脚本与优化前基线采集）

**Status:** resolved

- [x] Alembic 配置与 baseline 版本可用，baseline 复用现有初始化 SQL 中的建表与种子数据内容，升级到 head 后的表结构与演示数据与改造前一致（包含演示用户与 12 个演示产品）。
- [x] 本地编排、测试容器和 CI 不再依赖挂载初始化 SQL 自动执行，统一通过迁移命令初始化数据库；文档或命令说明如何执行升级。
- [x] 在全新 PostgreSQL 16 容器中执行升级成功，降级后再升级结果一致；已有旧结构的数据库可通过标记 baseline 后升级到 head，且不会重复建表或重复写入种子数据。
- [x] 现有功能测试在迁移初始化的测试数据库上全部通过；测试接缝仍保持事务回滚隔离。
- [x] 初始化 SQL 文件的内容仍作为 baseline 的来源保留，不出现两份各自演化的结构定义。

## Answer

### Baseline revision

- 确切 revision id：`0001_baseline`（`down_revision = None`，head）。
- `agent-service/alembic/versions/0001_baseline.py` 的 `upgrade()` 用 `Path(__file__).resolve().parents[3] / "deploy" / "postgres" / "init"` 按 01 → 02 → 03 顺序读取 3 个 SQL 文件（UTF-8），通过 `op.get_bind().exec_driver_sql(...)` 执行；不依赖 cwd，不在迁移里复制任何结构定义。3 个 SQL 文件内容一个字节未改，仍是单一事实源。
- `downgrade()` 显式列出全部 18 张 baseline 业务表按子表 → 父表顺序 `DROP TABLE IF EXISTS ... CASCADE`，不误删 LangGraph `checkpoints*` 表（由应用启动 `init_checkpointer` 负责）。

### 连接与初始化方式变化

- `agent-service/alembic.ini` 的 `sqlalchemy.url` 仅为占位，凭据不落文件；`alembic/env.py` 优先级 `ALEMBIC_DATABASE_URL` > `Config.attributes["connection_url"]` > `DB_*` 显式拼 `postgresql+psycopg://user:pass@host:port/dbname`（显式拼 `.name` 库名，规避 `DatabaseSettings.build_url` 漏 path 导致连 `DB_USER` 同名库的问题；当 `DB_NAME == DB_USER` 时与 app URL 一致）。用 `Path(__file__).resolve()` 定位，任意目录执行 `-c <abs>/alembic.ini` 均验证可用。
- `agent-service/tests/conftest.py` 仅改顶部初始化区域（原 1-67 行，现 1-94 行）：Testcontainers `postgres:16` 去掉 `with_volume_mapping`，启动后进程内 `alembic.command.upgrade(cfg, "head")`；`TEST_DATABASE_URL` 同样执行迁移，并在 `products` 存在且 `alembic_version` 不存在时先 `command.stamp(cfg, "0001_baseline")` 再 `upgrade head`。下半部分 fixture / `FakeStreamAgent` / `client` / `db_session` / `parse_sse` 与外层事务回滚隔离未动。
- `deploy/docker-compose.yml` 仅删 `postgres` 服务的 `/docker-entrypoint-initdb.d` 挂载行（compose 中无 backend 服务，执行迁移见文档）；`.github/workflows/ci.yml` 更新过时注释，`uv run pytest -q tests` 保持可用。
- `agent-service/scripts/run_benchmark.py` 同步改为起容器后执行 `alembic upgrade head`（移除挂载），冒烟 `--tag alembic-smoke --skip-locust --skip-sse --app-port 58199 --db-port 55499 --container-name sureguard-alembic-smoke-pg` 通过，临时结果目录与容器已清理，未触碰 `benchmarks/results/before/`。
- 文档：`agent-service/alembic/README.md`（新增）与 `agent-service/scripts/README.md`（追加迁移段落）。新库 `cd agent-service && alembic upgrade head`；已有旧结构库 `alembic stamp 0001_baseline` 后 `alembic upgrade head`；降级 `alembic downgrade base`。

### Alembic 启动耗时实测与检查点结论

- 改造前 `pytest -q tests --collect-only`：`9.008s`（容器首启直接跑 3 个 init SQL）。
- 改造后 `pytest -q tests --collect-only`：`6.561s`；单次 `alembic upgrade head`：`0.255s`（无容器启动）。
- 结论：Alembic 迁移未拖慢测试环境，反而略快（_init SQL_ 由一条驱动 SQL 批量执行），检查点要求的回退预案**无需启用**，保留 Alembic 方案。

### 验证结果

- 新增 `agent-service/tests/test_alembic_migrations.py` 3 个 PG16 Testcontainers 端到端测试，全部通过：
  1. 新库 `upgrade head`：revision 为 `0001_baseline`，12 个产品、演示用户 `id=1`、`products_id_seq=12`、`users_id_seq=1`，`information_schema` 表名/索引名/约束名集合与 3 个 SQL 直建库完全一致。
  2. `downgrade base` 后仅剩 `alembic_version` 表，再 `upgrade head` 结果与 SQL 直建库一致。
  3. 模拟旧库（手工执行 3 个 SQL、无 `alembic_version`）→ `stamp 0001_baseline` → `upgrade head` 成功，不重复建表/不重复写种子，schema 与种子一致。
- 命令 `cd agent-service && .\.venv\Scripts\python.exe -m pytest -q --tb=short tests`：`32 passed, 1 deselected, 14 warnings in 5.52s`（基线 29 passed + 新增 3 passed）。
- `git merge feat/perf-optimization`：`Already up to date.`，合并后复跑 pytest 仍为 `32 passed, 1 deselected`。
- 依赖：`pyproject.toml` 加 `alembic>=1.20.1`，`uv.lock` 仅增量新增 alembic/mako/markupsafe 三包（106 行），未改 `[[tool.uv.index]]` 清华 URL。

### 文件清单与风险

- 新增：`agent-service/alembic.ini`、`agent-service/alembic/env.py`、`agent-service/alembic/script.py.mako`、`agent-service/alembic/versions/0001_baseline.py`、`agent-service/alembic/README.md`、`agent-service/tests/test_alembic_migrations.py`。
- 修改：`agent-service/pyproject.toml`、`agent-service/uv.lock`、`agent-service/tests/conftest.py`（仅顶部）、`agent-service/scripts/run_benchmark.py`、`agent-service/scripts/README.md`、`deploy/docker-compose.yml`（仅 postgres 挂载）、`.github/workflows/ci.yml`（仅注释）、本工单文件。
- 风险：本地已有旧 `postgres_data` 卷的 compose 用户需手动执行一次 `alembic stamp 0001_baseline`（测试 conftest 已自动处理）；`alembic.ini` 注释保持 ASCII，因 Alembic 1.20 在 Windows 按 locale 读取 ini，中文注释会触发 GBK 解码错误。

### Review 修复补充

- `DatabaseSettings.build_url` 补上 `path=self.name` 与 `-> str`，`alembic/env.py`、`tests/conftest.py`、`scripts/generate_synthetic_data.py` 统一复用，消除三处手工 `quote_plus` 拼 URL；`set_main_option` 对 `%` 做 `%%` 转义，含 `@`/`:`/`/`/`#`/`%` 特殊字符密码不再崩溃。
