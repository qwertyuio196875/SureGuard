# 查询索引优化 EXPLAIN 前后对比

## 实验条件

- 数据库：PostgreSQL 16（一次性 Testcontainers 容器，实验结束自动销毁），同一库同一份数据先后升级 `0001_baseline` 与 `0002_query_indexes`，每次升级后均 `ANALYZE`。
- 合成数据：users=2000（另加 1 个低理赔对照用户），products=10000，claims=200000（另加 5 条）。
- 候选产品参数：`categories=['medical', 'critical_illness', 'accident', 'life']`，`premium_min=3000`，`limit_per_category=5`。
- 理赔列表常规参数：`user_id=910000007`（该用户 100 条理赔，占总理赔 0.05%）。
- 理赔列表高选择性对照：`user_id=910002000`（仅 5 条理赔，占 0.0025%）。
- 每条查询先预热一次再采集 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`，原始 JSON 见 `explain-before.json` / `explain-after.json`；复现命令：`python -m scripts.benchmark_indexes`。

## 候选产品单 SQL（ProductRepository.find_candidates）

| 指标 | baseline (0001) | head (0002) |
| --- | --- | --- |
| 顶层节点 | Subquery Scan | Subquery Scan |
| 扫描节点 | Subquery Scan, Seq Scan | Subquery Scan, Bitmap Heap Scan, Bitmap Index Scan(idx_products_active_candidates) |
| 使用的索引 | 无 | idx_products_active_candidates |
| 命中目标索引 idx_products_active_candidates | 否 | 是 |
| 存在 Sort 节点 | 是 | 是 |
| Planning Time (ms) | 0.066 | 0.076 |
| Execution Time (ms) | 3.530 | 3.014 |
| Shared Hit Blocks | 234 | 142 |
| Shared Read Blocks | 0 | 0 |

说明：head 命中部分索引 `idx_products_active_candidates`，其 `WHERE status = 'active'` 直接过滤停售行，`(category, min_premium ASC NULLS LAST, id ASC)` 让 `Bitmap Index Scan` 只需扫描满足 `min_premium < 3000` 的索引页；因 Bitmap Heap Scan 按物理块顺序回填元组，仍需 Sort 完成`WindowAgg` 的分区排序，但共享块访问从 234 降到 142，执行时间从 3.530 ms 降到 3.014 ms。

## 理赔用户列表：常规用户（ClaimRepository.list_by_user）

| 指标 | baseline (0001) | head (0002) |
| --- | --- | --- |
| 顶层节点 | Sort | Sort |
| 扫描节点 | Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user) | Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user_submitted) |
| 使用的索引 | idx_claims_user | idx_claims_user_submitted |
| 命中目标索引 idx_claims_user_submitted | 否 | 是 |
| 存在 Sort 节点 | 是 | 是 |
| Planning Time (ms) | 0.041 | 0.042 |
| Execution Time (ms) | 0.152 | 0.133 |
| Shared Hit Blocks | 102 | 103 |
| Shared Read Blocks | 0 | 0 |

说明：该用户 100 条理赔分散在 102 个堆块上，两个版本都采用 `Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user)` → `Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user_submitted)`。位图堆扫描按物理块顺序输出，无法直接提供 `submitted_at DESC, id ASC` 顺序，因此 Sort 节点仍保留；head 的新复合索引 `idx_claims_user_submitted` 取代旧 `idx_claims_user` 被选中，但执行时间 0.152 → 0.133 ms、共享块 102 → 103，属于亚毫秒级噪声，此选择性下收益不明显。下方给出高选择性参数对照。

## 理赔用户列表：高选择性对照（ClaimRepository.list_by_user）

| 指标 | baseline (0001) | head (0002) |
| --- | --- | --- |
| 顶层节点 | Sort | Sort |
| 扫描节点 | Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user) | Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user_submitted) |
| 使用的索引 | idx_claims_user | idx_claims_user_submitted |
| 命中目标索引 idx_claims_user_submitted | 否 | 是 |
| 存在 Sort 节点 | 是 | 是 |
| Planning Time (ms) | 0.039 | 0.044 |
| Execution Time (ms) | 0.022 | 0.023 |
| Shared Hit Blocks | 3 | 4 |
| Shared Read Blocks | 0 | 0 |

说明：高选择性对照用户实际只有 5 条理赔，但 `user_id` 列统计信息估算 Plan Rows=100，优化器在两个版本仍都选择 `Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user)` → `Bitmap Heap Scan, Bitmap Index Scan(idx_claims_user_submitted)`，Sort 节点保留；head 命中 `idx_claims_user_submitted`，执行时间从 0.022 ms 变为 0.023 ms，共享块从 3 变为 4。原因：优化器对高选择性用户仍高估行数，因此未切换到按索引顺序输出、免 Sort 的 Index Scan；若要让此类查询稳定免 Sort，需要提高 `user_id` 统计精度（如提高 statistics target）后再验证。

## 结论

- 两个新索引在相同数据与参数下均被优化器实际采用（以 `Index Name` 为准），旧 `idx_claims_user` 已删除且被新复合索引最左前缀覆盖。
- 部分索引缩小候选产品扫描范围：共享块 234 → 142，执行时间 3.530 → 3.014 ms。
- 理赔查询在新旧索引间完成切换，但因优化器选择 Bitmap Index Scan + Sort（位图扫描不保证排序），两个理赔场景的 Sort 均未消除；常规用户耗时 0.152 → 0.133 ms、高选择性对照 0.022 → 0.023 ms；不夸大未实测到的 Sort 消除收益。
- 所有数值来自同一库同一份合成数据的真实 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` 实测，无人工构造。
