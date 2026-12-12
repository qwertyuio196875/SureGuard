# 01: 测试接缝脚手架

**What to build:** 一条从聊天 SSE 端点驱动、模型调用被 mock、数据库在事务中回滚的测试入口，附一条 smoke 断言证明 SSE 事件序列可被断言。从这以后每张切片都能在同一接缝上验证，不必各搭各的。

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] 存在可运行的测试入口，能从聊天 SSE 端点发送一条用户消息并接收完整事件流
- [ ] 模型调用被隔离（mock），测试不依赖真实模型或网络
- [ ] 数据库写操作在测试事务中回滚，不污染真实数据
- [ ] 至少一条 smoke 断言通过：可断言事件序列（message / done）
