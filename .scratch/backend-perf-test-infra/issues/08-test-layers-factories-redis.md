# 08: 测试分层、数据工厂与 Testcontainers Redis

**What to build:** 在优化模块完成后整理测试体系：按 unit、integration、perf 标记分层并默认排除 perf；把重复造数逻辑收敛为可复用的测试数据工厂；把 Testcontainers 从仅 PostgreSQL 扩展为 PostgreSQL + Redis，数据库通过迁移初始化，同时保持既有行为覆盖不丢失。

**Blocked by:** 07（优化前后基准报告与最终基线结果）

**Status:** ready-for-agent

- [ ] pytest 配置提供 `unit`、`integration`、`perf` 三类标记；PR 默认运行排除 perf 的功能测试集合，单独命令可按标记运行任一层；所有既有与新增测试完成合适标记。
- [ ] 提供可复用的数据工厂或 fixture，用于创建用户、产品、会话线程、理赔记录与转人工工单；造数遵循约束并随测试事务回滚，现有测试中重复的造数代码迁移到工厂。
- [ ] 测试容器同时提供 PostgreSQL 16 与 Redis；PostgreSQL 通过 Alembic 迁移初始化；没有 Docker 时允许分别用环境变量指定外部 PostgreSQL 与 Redis 地址。
- [ ] 现有 17 个集成用例与优化模块新增测试的行为覆盖全部保留并通过；测试仍可离线重复运行，不访问真实模型与外网。
- [ ] CI 中功能测试可以正常启动迁移后的 PostgreSQL 与 Redis 容器并通过，不依赖手动预置数据库或缓存。
