# 0003: 查询索引变更由 Alembic 版本化管理

- **状态**：已采纳（2027-01-01，工单 05 基线 + 工单 06 索引与查询改造）
- **相关术语**：[Alembic Baseline](../../GLOSSARY.md#alembic-baseline基线迁移)、[候选产品](../../GLOSSARY.md#候选产品-candidate-products)、[理赔记录](../../GLOSSARY.md#理赔记录-claim)、[状态快照](../../GLOSSARY.md#状态快照-checkpoint)

## 背景

项目原有 `deploy/postgres/init/01-init-biz-schema.sql`、`02-init-agent-schema.sql`、`03-handoff-tickets.sql` 通过 compose 的 `/docker-entrypoint-initdb.d` 首次建库执行，没有迁移版本管理；新增索引与替换旧索引无法在已有库上安全重放。同时候选产品查询按险种循环发出多条 SQL，理赔列表查询排序缺复合索引，需要把 DDL 与 SQL 改写纳入可回滚、可复核的版本化流程。

## 决策

1. **基线迁移单一事实源**：`agent-service/alembic/versions/0001_baseline.py`（revision `0001_baseline`，`down_revision = None`）的 `upgrade()` 按 01→02→03 顺序读取仓库根 `deploy/postgres/init/` 下的 3 个 SQL 文件（UTF-8），用 `op.get_bind().exec_driver_sql(...)` 执行，**不复制 SQL 定义**；`downgrade()` 显式按外键依赖顺序 `DROP TABLE IF EXISTS ... CASCADE` 删除 18 张 baseline 业务表，不动 LangGraph `checkpoints*` 表（由 `init_checkpointer` 管理）。
2. **连接配置不落凭据**：`agent-service/alembic.ini` 的 `script_location = %(here)s/alembic`（相对 ini 解析，与 cwd 无关），`sqlalchemy.url` 只是占位符；`agent-service/alembic/env.py` 按 `ALEMBIC_DATABASE_URL` > `Config.attributes["connection_url"]` > `DB_HOST`/`DB_PORT`/`DB_NAME`/`DB_USER`/`DB_PASSWORD`（显式拼接完整库名，规避 `DatabaseSettings.build_url` 漏 path）的优先级取 URL，未显式设置 `DB_*` 时补读 `agent-service/.env`。
3. **统一执行入口**：`deploy/docker-compose.yml` 移除 postgres 的 init SQL 挂载；`tests/conftest.py`、`scripts/run_benchmark.py` 均改为执行 `alembic upgrade head`。新库直接 `alembic upgrade head`；已按旧 init SQL 建好表但没有 `alembic_version` 的旧库先 `alembic stamp 0001_baseline` 再 `upgrade head`（`conftest.py` 对外接 `TEST_DATABASE_URL` 自动执行该分支）。
4. **增量索引迁移**：`0002_query_indexes.py`（revision `0002_query_indexes`，`down_revision = "0001_baseline"`）执行：

   ```sql
   CREATE INDEX idx_claims_user_submitted ON claims (user_id, submitted_at DESC, id ASC);
   CREATE INDEX idx_products_active_candidates ON products (category, min_premium ASC NULLS LAST, id ASC) WHERE status = 'active';
   DROP INDEX idx_claims_user;
   ```

   `downgrade()` 反向恢复原索引；不修改 `0001_baseline.py` 或 `deploy/postgres/init/*.sql`。
5. **SQL 改写**：`agent-service/app/modules/product/repository.py:36-83` 的 `find_candidates` 从每险种 1 SQL 改为固定 1 条 `row_number() OVER (PARTITION BY category ORDER BY min_premium ASC NULLS LAST, id ASC)` 查询，`WHERE status='active'` + `category.in_(...)` + 可选 `min_premium < premium_min`，外层筛选 `rn <= limit_per_category` 并在 Python 按 `dict.fromkeys(categories)` 首次出现顺序分组；`categories=[]` 在路由层返回 422。

## 原因（含备选方案权衡）

- **基线执行既有 init SQL**：避免维护两套 schema 定义导致漂移；`alembic stamp` 让旧库零重建接入版本管理，`downgrade base` 可按顺序清理业务表以便测试重复建库。
- **备选 A：把 3 份 init SQL 复制到 0001_baseline**：违背单一事实源，后续增删列需要双改，收益为零。
- **备选 B：保留 compose `/docker-entrypoint-initdb.d` 并另起增量编号 SQL 文件**：手工编号难追踪已应用状态，已有库无法安全重放，且测试容器启动顺序不可控。
- **备选 C：按险种并行查库 + Python 合并（保留原循环）**：仍存在 N 次扫描与 SQL 往返，无法借助部分索引减少扫描块。
- **索引取舍**：`idx_products_active_candidates` 是部分索引，只索引 `status='active'` 的产品，与 `find_candidates` 谓词严格一致；`idx_claims_user_submitted` 覆盖 `(user_id, submitted_at DESC, id ASC)` 并用最左前缀替代旧 `idx_claims_user`。

## 后果

- **收益**：
  - 启动效率：测试采集阶段 `pytest --collect-only` 从 9.008s（直跑 3 份 init SQL）降至 6.561s，其中 `alembic upgrade head` 约 0.255s；测试环境未变慢。
  - 索引实测（独立一次性 PG16：users=2000、products=10000、claims=200000，同一库同一数据升级 `0001_baseline` 与 `0002_query_indexes` 并各自 `ANALYZE`；`benchmarks/results/query-index/report.md`）：候选产品 SQL 由 `Subquery Scan, Seq Scan` 变为 `Subquery Scan, Bitmap Heap Scan, Bitmap Index Scan(idx_products_active_candidates)`，Execution Time 3.530→3.014ms（-14.6%）、Shared Hit 234→142（-39.3%）；理赔列表（常规用户 100 条）由 `idx_claims_user` 切到 `idx_claims_user_submitted`，0.152→0.133ms、Shared Hit 102→103；`tests/test_explain_indexes.py` 在更小合成数据（100 用户 / 200 理赔 = 20,000 行，4,000 在售产品）上断言两个新索引命中且无 Seq Scan。
  - 候选产品 SQL 固定 1 条，`tests/test_candidates_query.py` 以 9 组参数矩阵与“每险种 1 SQL”oracle 做等价性比对并断言仅 1 条 SELECT。
- **代价与保留问题**：两个查询的 **Sort 节点均未消除**——Bitmap Heap Scan 按物理块顺序输出，候选产品仍需 Sort 供 `WindowAgg` 分区排序；理赔查询高选择性对照（5 条）因优化器高估 Plan Rows=100 而未切换免 Sort 的 Index Scan，0.022→0.023ms、Shared Hit 3→4。若要稳定免 Sort，需提高 `user_id` 统计精度后重测。
- **风险**：`alembic.ini` 注释保持 ASCII（Alembic 1.20 在 Windows 下按 locale 读 ini，中文注释曾触发 GBK 编码问题）；旧库 stamp 需要对结构一致性负责，`tests/test_alembic_migrations.py` 用 3 个 PG16 Testcontainers 场景验证新库、降级重建与旧库 stamp 后的 schema 完全一致。

## 实施调整与现状核实

- **未发生 baseline 回退**：规格中的「第 4 天若 Alembic baseline 拖慢测试环境则退回追加编号 SQL」是风险预案，实际提交历史 `c63ce58` 一次落定为执行既有 init SQL 的 `0001_baseline`，之后未回退；`0002_query_indexes` 作为增量迁移叠加。
- **真实发生的调整**：① 由 compose 挂载 init SQL 改为统一 `alembic upgrade head`，移除挂载并更新 `conftest.py`、`run_benchmark.py`、`ci.yml` 注释与 `agent-service/alembic/README.md`、`agent-service/scripts/README.md`；② `env.py` 显式拼接库名以修复 `DatabaseSettings.build_url` 漏 path；③ 尽管 Sort 未消，候选部分索引仍因扫描块数下降 39.3% 而被采用；④ 理赔排序索引仅将旧 `idx_claims_user` 替换，不为消除 Sort 额外提高统计目标。
- 现状核实：`agent-service/alembic/versions/0001_baseline.py`、`0002_query_indexes.py`、`env.py`、`alembic.ini` 与 `deploy/docker-compose.yml` 与上述决策一致。
