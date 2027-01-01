# Alembic 数据库迁移

`0001_baseline` 是唯一基线迁移，直接按 01 → 02 → 03 顺序读取仓库根 `deploy/postgres/init/` 下的 3 个 SQL 文件执行；这些 SQL 是表结构、约束、索引与种子数据的单一事实源，不要复制定义到迁移脚本中。

## 连接配置

`env.py` 按以下优先级选择目标库，凭据不写入 `alembic.ini`：

1. 环境变量 `ALEMBIC_DATABASE_URL`（完整 SQLAlchemy URL）；
2. Python API 调用时传入 `Config.attributes["connection_url"]`；
3. `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` / `DB_PASSWORD`（显式拼接库名，规避 `DatabaseSettings.build_url` 漏 path 的问题）。

未显式设置 `DB_*` 时会补读 `agent-service/.env`；进程环境变量始终优先。

## 常用命令

在 `agent-service` 目录执行（从其他目录执行也可，路径相对 `alembic.ini` 与 `__file__` 解析）：

```powershell
# 新库：建表 + 种子
alembic upgrade head

# 已有旧结构库（曾由 /docker-entrypoint-initdb.d 直接执行 SQL，未 stamp）
alembic stamp 0001_baseline
alembic upgrade head

# 降级：仅 drop baseline 创建的业务表，不动 LangGraph checkpoints* 表
alembic downgrade base
```

测试容器（`tests/conftest.py`）、`scripts/run_benchmark.py` 与 `deploy/docker-compose.yml` 均不再挂载 `deploy/postgres/init` 到 `/docker-entrypoint-initdb.d`，统一执行 `alembic upgrade head`；`conftest.py` 对已有旧结构的 `TEST_DATABASE_URL` 会自动先 `stamp 0001_baseline`。

LangGraph checkpoint 表（`checkpoints*` 等）仍由应用启动时 `init_checkpointer` 创建，不属于 Alembic 管理范围。
