# 06: 候选产品单 SQL、索引与合成数据验证

**What to build:** 把按险种循环查询候选产品改为单条 SQL，为理赔列表和候选产品补上覆盖排序与筛选的索引并删除被覆盖的旧理赔索引；提供独立的合成数据脚本，用 `EXPLAIN ANALYZE` 记录索引优化前后的执行计划与耗时，同时证明接口结果与改造前完全等价。

**Blocked by:** 05（Alembic 迁移基线）

**Status:** resolved

- [x] 候选产品接口对任意险种列表只执行一条数据库查询 SQL；返回结果与改造前等价：重复险种按首次出现去重保序、只包含在售产品、传入保费上限时仅保留起保费严格小于上限的产品、起保费升序且空值排最后、同价按 id 升序、每个险种最多返回指定条数、无匹配险种不产生记录。
- [x] 新增版本迁移创建理赔复合索引 `idx_claims_user_submitted (user_id, submitted_at DESC, id ASC)` 与产品部分索引 `idx_products_active_candidates (category, min_premium ASC NULLS LAST, id ASC) WHERE status = 'active'`，并删除被复合索引最左前缀覆盖的旧单列理赔索引；降级迁移可恢复旧结构，降级后再次升级成功。
- [x] 合成数据脚本可配置用户数、产品数与理赔记录数，使用批量生成方式快速造数，默认规模足以明显区分顺序扫描与索引扫描；脚本独立于迁移和业务种子数据，可在单独的压测数据库或可清理的数据集中运行，不污染正常开发与测试数据。
- [x] 教学/文档级的对比证据：在相同合成数据与查询参数下，记录候选人查询与理赔列表查询在缺索引（baseline）与有索引（head）时的 `EXPLAIN (ANALYZE, BUFFERS)` 关键计划节点与执行耗时，并说明索引为何被使用；某项未变快时如实记录原因。
- [x] 测试覆盖候选产品等价性矩阵（含重复险种、边界保费、空起保费、停售产品、条数限制）、单 SQL 断言、迁移后索引存在与升降级往返、合成数据小规模生成与清理，以及现有理赔查询行为不回归。

## Answer

### 改了什么、为什么

- `agent-service/app/modules/product/repository.py`：`ProductRepository.find_candidates` 由每个险种循环查库改为单条窗口函数 SQL。原因：按险种 N 次查询产生 N 次网络往返与重复扫描，单 SQL 让一次扫描配合部分索引即可完成筛选、排名与限额；查询后在 Python 中仅按调用方险种首次出现顺序重排分组，保证与原实现逐条等价（重复险种去重保序、`status='active'`、保费严格 `<`、空保费 `NULLS LAST`、同价 `id ASC`、每险种限额、无匹配险种不产出），且不动 `product/service.py` / `router.py` 以避开并行工单 04 的缓存层。
- `agent-service/alembic/versions/0002_query_indexes.py`：`revision="0002_query_indexes"`、`down_revision="0001_baseline"`。新增理赔复合索引与产品部分索引，删除被复合索引最左前缀覆盖的 `idx_claims_user`；downgrade 恢复原索引，往返多次幂等。未修改 `0001_baseline.py` 或 `deploy/postgres/init/*.sql`。
- 索引 DDL：
  ```sql
  CREATE INDEX idx_claims_user_submitted ON claims (user_id, submitted_at DESC, id ASC);
  CREATE INDEX idx_products_active_candidates ON products (category, min_premium ASC NULLS LAST, id ASC) WHERE status = 'active';
  DROP INDEX idx_claims_user;
  ```
  注：PostgreSQL 的 `pg_indexes.indexdef` 会把默认升序 `NULLS LAST` 规范化为不带修饰的列名（`(category, min_premium, id)`、末列默认 `ASC` 被省略），索引语义不变。
- `agent-service/scripts/generate_synthetic_data.py`：批量 Core `INSERT` 造数，独立高位 ID 段 `910000000 + seed*10000000`、产品名 `[SYNTH]` 前缀、理赔号 `SYNTH-`，只清理合成行不碰种子数据；造数后 `ANALYZE`。核心 async 函数 `generate_synthetic_data` / `cleanup_synthetic_data` / `analyze_tables` 可导入供测试复用。
- `agent-service/scripts/benchmark_indexes.py`：一次性 PG16 Testcontainers 容器 + 临时库，同库同数据先后 `upgrade 0001_baseline` → 造数/ANALYZE → `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` → `upgrade 0002_query_indexes` → ANALYZE → 相同参数再次 EXPLAIN，最后自动销毁容器。
- 测试：`agent-service/tests/test_candidates_query.py`（保留原循环实现的参考函数作 oracle，9 组等价性矩阵 + `before_cursor_execute` 单条 SELECT 断言 + 理赔排序回归）、`test_query_indexes_migration.py`（独立临时库升降级往返与索引定义）、`test_synthetic_data.py`（小规模造数与清理）、`test_alembic_migrations.py`（适配 head 索引增量）。

### 单 SQL 核心写法

```python
ordered_categories = list(dict.fromkeys(categories))
if not ordered_categories:
    return []
ranked = (
    select(Product, func.row_number().over(
        partition_by=Product.category,
        order_by=(Product.min_premium.asc().nullslast(), Product.id.asc()),
    ).label("rn"))
    .where(Product.status == "active", Product.category.in_(ordered_categories))
)
if premium_min is not None:
    ranked = ranked.where(Product.min_premium < premium_min)
subquery = ranked.subquery()
ranked_product = aliased(Product, subquery)
rows = (await self.session.scalars(
    select(ranked_product)
    .where(subquery.c.rn <= limit_per_category)
    .order_by(ranked_product.category.asc(), ranked_product.min_premium.asc().nullslast(), ranked_product.id.asc())
)).all()
# SQL 已按险种内顺序排好，只按首次险种出现顺序重排分组
```

### 合成数据脚本用法

```powershell
# 在 agent-service 目录、复用主工作区解释器
& E:\SureGuard\agent-service\.venv\Scripts\python.exe -m scripts.generate_synthetic_data --users 2000 --products 10000 --claims 200000
& E:\SureGuard\agent-service\.venv\Scripts\python.exe -m scripts.generate_synthetic_data --cleanup --seed 0
& E:\SureGuard\agent-service\.venv\Scripts\python.exe -m scripts.benchmark_indexes
```
参数：`--users`(2000)/`--products`(10000)/`--claims`(200000)/`--dsn`（默认 `settings.db.url` + `DB_NAME` 并转 asyncpg）/`--seed`(0)/`--batch-size`(5000)/`--cleanup`。

### baseline vs head 实测 EXPLAIN（同一库同一数据，PG16，2000 用户 / 10000 产品 / 200000 理赔）

证据文件：`benchmarks/results/query-index/explain-before.json`、`explain-after.json`、`report.md`。

| 查询 | 版本 | 顶层节点 / 扫描索引 | Sort | Planning (ms) | Execution (ms) | Shared Hit / Read Blocks |
| --- | --- | --- | --- | --- | --- | --- |
| 候选产品单 SQL（`categories` 4 类、`premium_min=3000`、`limit=5`） | baseline (0001) | Subquery Scan / Seq Scan（无索引） | 是 | 0.066 | 3.530 | 234 / 0 |
| 候选产品单 SQL | head (0002) | Subquery Scan / Bitmap Index Scan(`idx_products_active_candidates`) | 是 | 0.076 | 3.014 | 142 / 0 |
| 理赔列表（`user_id=910000007`，100 条，占 0.05%） | baseline (0001) | Sort / Bitmap Index Scan(`idx_claims_user`) | 是 | 0.041 | 0.152 | 102 / 0 |
| 理赔列表（同上） | head (0002) | Sort / Bitmap Index Scan(`idx_claims_user_submitted`) | 是 | 0.042 | 0.133 | 103 / 0 |
| 理赔列表高选择性对照（`user_id=910002000`，5 条） | baseline (0001) | Sort / Bitmap Index Scan(`idx_claims_user`) | 是 | 0.039 | 0.022 | 3 / 0 |
| 理赔列表高选择性对照（同上） | head (0002) | Sort / Bitmap Index Scan(`idx_claims_user_submitted`) | 是 | 0.044 | 0.023 | 4 / 0 |

解释：产品部分索引以 `WHERE status='active'` 过滤停售行，并用 `(category, min_premium ASC NULLS LAST, id ASC)` 缩小扫描范围，共享块 234→142、执行时间 3.530→3.014 ms；因 Bitmap Heap Scan 按物理块回填，仍需 Sort 做分区排序。理赔侧两个版本均被优化器选为 Bitmap Index Scan + Sort（位图扫描不保证输出顺序），新复合索引取代旧 `idx_claims_user` 被实际采用，但 Sort 未消除；`user_id` 统计信息对 5 条理赔的用户仍估算 Plan Rows=100，未切换到免 Sort 的 Index Scan，因此常规与高选择性场景的耗时变化都在亚毫秒级噪声内，如实记录不夸大收益。

### 测试与跳过项

- 命令：`& E:\SureGuard\agent-service\.venv\Scripts\python.exe -m pytest -q tests`（cwd `agent-service`）
- 结果：41 passed, 1 deselected（性能标记默认排除），0 skipped，0 failed。
- 未做/未验证：未对真实生产库执行 EXPLAIN，也未提高 `claims.user_id` statistics target 验证免 Sort 的 Index Scan（需后续独立调优）。


### Review 修复补充

- `scripts/benchmark_indexes.py` 改为在 `upgrade` 到 `0002` 之前采集 `meta.indexes_before`，并修正 `benchmarks/results/query-index/explain-before.json` 的 `meta.indexes_before` 为 `0001_baseline` 真实 `pg_indexes` 定义（含旧 `idx_claims_user`、不含新索引），EXPLAIN 计划与耗时数字未改，已在 `benchmarks/comparison-report.md` 加脚注。
- `tests/test_explain_indexes.py` 改为在独立临时库（`explain_plan_test`）上 `upgrade head` + 20,000 claims / 4,000 products 合成数据，用 `before_cursor_execute` 捕获真实 Repository SQL 后执行 `EXPLAIN (ANALYZE, BUFFERS)`，断言实测命中的 `idx_products_active_candidates` 与 `idx_claims_user_submitted`；测试数据与库均由 fixture 清理。
