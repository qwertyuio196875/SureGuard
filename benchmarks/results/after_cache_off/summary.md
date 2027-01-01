# 性能基准结果：after_cache_off

- 采集时间（UTC）：2027-01-01T01:27:58.745033+00:00
- git commit：`2ceb79e6511782eda4ae9aa2a93f63a1f5eabdbc`（分支 `feat/perf-07-benchmark-report`）
- 缓存状态：本代码关闭 Redis 缓存（REDIS_ENABLED=false）：产品目录与会话列表均直连 PostgreSQL（同一优化后代码的缓存关闭对照）
- 复现命令：`E:\SureGuard\agent-service\.venv\Scripts\python.exe scripts\run_benchmark.py --tag after_cache_off --users 30 --spawn-rate 10 --run-time 45s --app-port 58101 --db-port 55432 --container-name sureguard-bench-pg --no-cache-enabled --sse-concurrency 16 --sse-pool-size 2 --sse-max-overflow 0 --sse-pool-timeout 2.0 --sse-chunk-delay 0.25 --sse-chunks 8`

## Locust 非 SSE 场景

- 总请求数：5661，失败数：0，错误率：0.00%
- 吞吐量：125.84 RPS
- 延迟分位数：p50=6.0ms，p95=12.0ms，p99=19.0ms

| 端点 | 请求数 | 失败数 | RPS | p50(ms) | p95(ms) | p99(ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| DELETE /api/v1/chat-threads/{id} | 303 | 0 | 6.74 | 9.0 | 13.0 | 18.0 |
| GET /api/v1/chat-threads | 2363 | 0 | 52.53 | 5.0 | 11.0 | 17.0 |
| GET /api/v1/products | 850 | 0 | 18.89 | 6.0 | 11.0 | 15.0 |
| GET /api/v1/products/candidates | 937 | 0 | 20.83 | 7.0 | 12.0 | 20.0 |
| GET /api/v1/products?category=... | 602 | 0 | 13.38 | 5.0 | 11.0 | 18.0 |
| PATCH /api/v1/chat-threads/{id} | 303 | 0 | 6.74 | 8.0 | 13.0 | 17.0 |
| POST /api/v1/chat-threads | 303 | 0 | 6.74 | 9.0 | 15.0 | 65.0 |

## SSE 长流并发场景

- 并发=16，连接池=2+0，池等待超时=2.0s，流时长约 2.00s
- 完成=16，失败=0，连接池超时=0，请求级超时=0，其他失败=0，错误类型={}
- /metrics 峰值：检出连接=2，溢出=0，活跃 SSE 流=16
- 耗时=2.233s，/metrics 采样=132 次

## Locust 窗口缓存与数据库工作量

- 缓存命中增量=0，未命中增量=0，缓存命中率=无缓存调用
- 失效删除增量=0，回源错误增量=0
- PostgreSQL xact_commit：6 → 1283（Locust 窗口事务提交增量=1277）

## 缓存配置与受阻说明

- 本代码关闭 Redis 缓存（REDIS_ENABLED=false）：产品目录与会话列表均直连 PostgreSQL（同一优化后代码的缓存关闭对照）。
- 受阻说明：无，全部场景采集成功。

## 原始数据

- `environment.json`：机器/容器/参数/命令/提交哈希
- `locust_stats.csv`、`locust_stats_history.csv`、`locust_failures.csv`、`locust_summary.json`
- `metrics_before_locust.txt`、`metrics_after_locust.txt`、`metrics_snapshot.json`、`cache_window_metrics.json`
- `sse_concurrency.json`
