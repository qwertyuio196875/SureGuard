# 性能基准结果：before

- 采集时间（UTC）：2026-12-31T14:56:08.998393+00:00
- git commit：`a00047a49491428ae6de5e84ff7d7fbc541074aa`（分支 `feat/perf-02-benchmark`）
- 缓存状态：未接入 Redis 缓存，产品目录与会话列表均直连 PostgreSQL（优化前基线）
- 复现命令：`.\.venv\Scripts\python.exe scripts\run_benchmark.py --tag before --users 30 --spawn-rate 10 --run-time 45s --app-port 58101 --db-port 55432 --container-name sureguard-bench-pg --sse-concurrency 16 --sse-pool-size 2 --sse-max-overflow 0 --sse-pool-timeout 2.0 --sse-chunk-delay 0.25 --sse-chunks 8`

## Locust 非 SSE 场景

- 总请求数：5627，失败数：0，错误率：0.00%
- 吞吐量：125.16 RPS
- 延迟分位数：p50=6.0ms，p95=11.0ms，p99=14.0ms

| 端点 | 请求数 | 失败数 | RPS | p50(ms) | p95(ms) | p99(ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| DELETE /api/v1/chat-threads/{id} | 289 | 0 | 6.43 | 8.0 | 12.0 | 15.0 |
| GET /api/v1/chat-threads | 2380 | 0 | 52.94 | 5.0 | 9.0 | 13.0 |
| GET /api/v1/products | 954 | 0 | 21.22 | 5.0 | 10.0 | 12.0 |
| GET /api/v1/products/candidates | 849 | 0 | 18.88 | 7.0 | 11.0 | 14.0 |
| GET /api/v1/products?category=... | 577 | 0 | 12.83 | 5.0 | 10.0 | 14.0 |
| PATCH /api/v1/chat-threads/{id} | 289 | 0 | 6.43 | 8.0 | 12.0 | 14.0 |
| POST /api/v1/chat-threads | 289 | 0 | 6.43 | 9.0 | 15.0 | 45.0 |

## SSE 长流并发场景

- 并发=16，连接池=2+0，池等待超时=2.0s，流时长约 2.00s
- 完成=2，失败=14，连接池超时=14，请求级超时=0，其他失败=0，错误类型={'TimeoutError': 14}
- /metrics 峰值：检出连接=2，溢出=0，活跃 SSE 流=2
- 耗时=2.203s，/metrics 采样=127 次

## 缓存接入前表现与受阻说明

- 未接入 Redis 缓存，产品目录与会话列表均直连 PostgreSQL（优化前基线）。
- 受阻说明：Locust 场景全部成功；SSE 并发 16 条仅完成 2 条，14 条因小连接池等待超时失败（错误类型 {'TimeoutError': 14}），优化前长流并发不可用。

## 原始数据

- `environment.json`：机器/容器/参数/命令/提交哈希
- `locust_stats.csv`、`locust_stats_history.csv`、`locust_failures.csv`、`locust_summary.json`
- `metrics_after_locust.txt`、`metrics_snapshot.json`
- `sse_concurrency.json`
