# 性能回归比较结果：PASS

- 判断口径：延迟上限 = max(基线 × (1 + rel), 基线 + abs_ms_floor)；错误率上限 = 基线 + error_rate_abs_tolerance；RPS 仅作参考不单独判失败。
- 容差：{"latency_rel_tolerance": 0.7, "latency_abs_ms_floor": 4.0, "error_rate_abs_tolerance": 0.01}

| 场景 | 指标 | 基线 | 实测 | 允许上限 | 超出幅度 | 结论 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| overall | error_rate | 0.00% | 0.00% | 1.00% | - | PASS |
| overall | p50_ms | 5.0ms | 5.0ms | 9.0ms | - | PASS |
| overall | p95_ms | 12.0ms | 11.0ms | 20.4ms | - | PASS |
| overall | p99_ms | 16.0ms | 16.0ms | 27.2ms | - | PASS |
| DELETE /api/v1/chat-threads/{id} | error_rate | 0.00% | 0.00% | 1.00% | - | PASS |
| DELETE /api/v1/chat-threads/{id} | p50_ms | 10.0ms | 9.0ms | 17.0ms | - | PASS |
| DELETE /api/v1/chat-threads/{id} | p95_ms | 14.0ms | 13.0ms | 23.8ms | - | PASS |
| DELETE /api/v1/chat-threads/{id} | p99_ms | 19.0ms | 15.0ms | 32.3ms | - | PASS |
| GET /api/v1/chat-threads | error_rate | 0.00% | 0.00% | 1.00% | - | PASS |
| GET /api/v1/chat-threads | p50_ms | 4.0ms | 4.0ms | 8.0ms | - | PASS |
| GET /api/v1/chat-threads | p95_ms | 9.0ms | 9.0ms | 15.3ms | - | PASS |
| GET /api/v1/chat-threads | p99_ms | 13.0ms | 14.0ms | 22.1ms | - | PASS |
| GET /api/v1/products | error_rate | 0.00% | 0.00% | 1.00% | - | PASS |
| GET /api/v1/products | p50_ms | 3.0ms | 3.0ms | 7.0ms | - | PASS |
| GET /api/v1/products | p95_ms | 7.0ms | 7.0ms | 11.9ms | - | PASS |
| GET /api/v1/products | p99_ms | 13.0ms | 9.0ms | 22.1ms | - | PASS |
| GET /api/v1/products/candidates | error_rate | 0.00% | 0.00% | 1.00% | - | PASS |
| GET /api/v1/products/candidates | p50_ms | 7.0ms | 7.0ms | 11.9ms | - | PASS |
| GET /api/v1/products/candidates | p95_ms | 12.0ms | 11.0ms | 20.4ms | - | PASS |
| GET /api/v1/products/candidates | p99_ms | 19.0ms | 22.0ms | 32.3ms | - | PASS |
| GET /api/v1/products?category=... | error_rate | 0.00% | 0.00% | 1.00% | - | PASS |
| GET /api/v1/products?category=... | p50_ms | 3.0ms | 3.0ms | 7.0ms | - | PASS |
| GET /api/v1/products?category=... | p95_ms | 6.0ms | 7.0ms | 10.2ms | - | PASS |
| GET /api/v1/products?category=... | p99_ms | 11.0ms | 18.0ms | 18.7ms | - | PASS |
| PATCH /api/v1/chat-threads/{id} | error_rate | 0.00% | 0.00% | 1.00% | - | PASS |
| PATCH /api/v1/chat-threads/{id} | p50_ms | 10.0ms | 10.0ms | 17.0ms | - | PASS |
| PATCH /api/v1/chat-threads/{id} | p95_ms | 14.0ms | 14.0ms | 23.8ms | - | PASS |
| PATCH /api/v1/chat-threads/{id} | p99_ms | 16.0ms | 24.0ms | 27.2ms | - | PASS |
| POST /api/v1/chat-threads | error_rate | 0.00% | 0.00% | 1.00% | - | PASS |
| POST /api/v1/chat-threads | p50_ms | 9.0ms | 10.0ms | 15.3ms | - | PASS |
| POST /api/v1/chat-threads | p95_ms | 15.0ms | 14.0ms | 25.5ms | - | PASS |
| POST /api/v1/chat-threads | p99_ms | 20.0ms | 25.0ms | 34.0ms | - | PASS |

- 共 32 项检查，通过 32 项，回归 0 项。
