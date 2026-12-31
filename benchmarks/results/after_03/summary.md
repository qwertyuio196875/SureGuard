# 性能基准结果：after_03

- 采集时间（UTC）：2026-12-31T15:11:06.745716+00:00
- git commit：`a0896a208c27ed4d02f90a1885ad8009c6a905a0`（分支 `feat/perf-03-sse-session`）
- 缓存状态：优化后配置，详见对应 commit 与实现
- 复现命令：`.\.venv\Scripts\python.exe scripts\run_benchmark.py --tag after_03 --users 30 --spawn-rate 10 --run-time 45s --app-port 58102 --db-port 55433 --container-name sureguard-bench-pg-03 --sse-concurrency 16 --sse-pool-size 2 --sse-max-overflow 0 --sse-pool-timeout 2.0 --sse-chunk-delay 0.25 --sse-chunks 8`

## Locust 非 SSE 场景

- 未采集（--skip-locust 或执行失败，见 environment.json）。

## SSE 长流并发场景

- 并发=16，连接池=2+0，池等待超时=2.0s，流时长约 2.00s
- 完成=16，失败=0，连接池超时=0，请求级超时=0，其他失败=0，错误类型={}
- /metrics 峰值：检出连接=2，溢出=0，活跃 SSE 流=16
- 耗时=2.22s，/metrics 采样=135 次

## 缓存接入前表现与受阻说明

- 优化后配置，详见对应 commit 与实现。
- 受阻说明：无，全部场景采集成功。

## 原始数据

- `environment.json`：机器/容器/参数/命令/提交哈希
- `locust_stats.csv`、`locust_stats_history.csv`、`locust_failures.csv`、`locust_summary.json`
- `metrics_after_locust.txt`、`metrics_snapshot.json`
- `sse_concurrency.json`
