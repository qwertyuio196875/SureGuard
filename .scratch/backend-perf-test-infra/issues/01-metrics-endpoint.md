# 01: 轻量指标端点

**What to build:** 新增一个只读的指标端点，让压测和回归测试能直接读取服务当前的数据库连接池占用与活跃 SSE 流数量，为优化前的基线采集提供统一观测口径，不需要部署 Prometheus、Grafana 等额外服务。

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] 请求指标端点返回成功，并以 Prometheus 文本格式输出至少包含数据库连接池检出连接数、池大小、溢出连接数以及活跃 SSE 流数量的指标。
- [x] 有 SSE 流正在进行时活跃流指标随之增加，流正常结束或异常中断后计数能够回落，不出现泄漏。
- [x] 指标只读且不暴露任何密钥、连接串或用户数据；现有接口的响应结构与行为保持不变。
- [x] 测试覆盖指标端点可访问、指标名存在、活跃流计数在流的开始与结束前后发生变化，且所有现有测试保持通过。

## Answer

- **改了什么**：
  - 新增 `agent-service/app/infra/metrics.py`：独立 `CollectorRegistry`（不暴露默认进程指标）与 4 个 Gauge，`render_metrics()` 每次读取 `app.infra.database.engine.pool` 的 `checkedout()/size()/overflow()` 并输出 Prometheus 文本；
  - `agent-service/app/main.py`：新增只读 `GET /metrics`，返回 `text/plain; version=0.0.4; charset=utf-8`；
  - `agent-service/app/modules/chat/service.py`：会话归属校验通过后才 `active_sse_streams.inc()`，整个 SSE 生成过程包在 `try/finally` 中 `dec()`，覆盖正常结束、异常与客户端断开；
  - `agent-service/pyproject.toml`、`agent-service/uv.lock`：新增 `prometheus-client>=0.27.0`，保留原清华源索引；
  - 新增 `agent-service/tests/test_metrics_endpoint.py`：5 个离线可重复测试（沿用现有 conftest/Testcontainers/FakeStreamAgent 模式，使用可控慢速 FakeStreamAgent）。
- **端点与指标名**：`GET /metrics`；`db_pool_checked_out_connections`、`db_pool_size`、`db_pool_overflow`、`active_sse_streams`。
- **测试命令与真实结果**：`.\.venv\Scripts\python.exe -m pytest -q tests` → `22 passed, 14 warnings in 0.47s`（现有 17 + 新增 5）；`uv lock --check` → `Resolved 149 packages in 1ms`。
- **commit**：`fcd728a234d7f6fec4a661c024dc243ecba03bad`（本分支本地提交，未推送）
- **局限**：
  - 指标为进程内 Gauge，多 worker/多进程部署只反映当前进程，需各实例聚合才得全局值；
  - 连接池指标在 `/metrics` 被请求时采样，不是连续时序；
  - 本环境未提供 `skill` 工具，TDD 流程按「先写失败测试 → 最小实现 → 重构」手工执行；
  - `httpx.ASGITransport` 会缓冲整条响应，客户端提前断开测试通过取消在途 ASGI 请求任务来模拟。
