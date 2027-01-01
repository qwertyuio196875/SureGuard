# SureGuard（安心保）— 保险垂类多智能体客服与业务后端系统

面向保险垂直领域的智能客服与业务协同全栈系统。覆盖多险种产品检索、基于保险条款的父子文档混合检索 RAG 问答、按登录用户强隔离的理赔进度查询，以及带结构化受理编号的转人工工单闭环。

后端基于 **FastAPI + LangGraph** 构建异步多智能体编排服务，通过 **SSE（Server-Sent Events）** 实时流式输出推理文本与节点执行轨迹，并依托 **PostgreSQL + Milvus** 完成业务数据持久化、多轮会话状态检查点（Checkpointer）与高召回知识检索。

## 界面预览

| 产品商城 | 智能顾问（含执行轨迹） |
|:---:|:---:|
| ![产品商城](docs/images/sureguard-home.jpg) | ![智能顾问](docs/images/sureguard-advisor.jpg) |
| **产品详情** | **演示登录** |
| ![产品详情](docs/images/sureguard-product-detail.jpg) | ![演示登录](docs/images/sureguard-login.jpg) |

## 系统架构

![SureGuard 系统架构](docs/images/sureguard-architecture.svg)

会话历史与图状态由 LangGraph Checkpointer 持久化到 PostgreSQL；条款检索命中 Milvus 中的子知识块后，回溯 PostgreSQL 中的完整父块。

## 核心链路

![SureGuard 对话核心链路](docs/images/sureguard-chat-workflow.svg)

一次对话请求从 `chat_service` 进入，经意图路由分发到保险顾问、理赔查询、转人工或闲聊/兜底节点，最终统一通过 SSE 返回。

## 后端核心能力

### 1. 父子文档分块与混合检索（Parent-Child RAG + Hybrid Search）

- **非结构化条款清洗**：用 **MinerU** 解析复杂排版的保险条款与费率表 PDF，结合大模型规范化为结构清晰的 Markdown。
- **两级分块**：离线脚本 `scripts/ingest_rag.py` 按条款标题切分完整语义的父知识块（Parent Chunks）写入 PostgreSQL，再按固定字符窗口切分细粒度子知识块（Child Chunks）并计算向量写入 Milvus。
- **双路召回**：线上同时执行稠密向量检索（Dense）与稀疏全文检索（BM25），命中子块后回溯完整父块注入上下文，兼顾召回精度与免责条款的上下文完整性。

### 2. 身份边界与防越权

- **身份不从对话文本解析**：理赔查询与转人工建单只使用路由层从 `x-user-id` 请求头取得的用户标识，注入节点运行上下文；即使消息里出现他人案件号或手机号，也只查当前用户的数据。
- **可追溯的多轮会话**：基于 LangGraph Checkpointer 将会话历史与图状态持久化到 PostgreSQL；闲聊意图有规则识别与连续轮次阈值，超出后收敛并引导回保险业务。

> 演示登录只在前端本地建立会话（预填 `admin / 123456`，对应演示用户 `id=1`），后端不校验账号密码。生产环境应在网关层完成真实认证后再注入用户标识。

### 3. 全链路流式可观测性（SSE + Execution Trace）

- `POST /api/v1/chat` 以异步生成器输出 SSE：一边推送模型生成的文本，一边通过结构化 `additional_info` 事件下发当前路由节点、检索状态与工具动作，前端据此渲染 Agent 执行轨迹。
- 轨迹包含本轮意图、所走工作流与具体动作（如「查询本人理赔记录（3 笔）」「创建人工工单（HT-…）」）。

### 4. 工程规范与无外部依赖集成测试

- **异步数据访问**：SQLAlchemy 2.0 异步引擎（`postgresql+asyncpg`）与连接池；结构化日志用 `structlog` 输出统一上下文。
- **测试接缝**：`pytest + pytest-asyncio + httpx` 中构造确定性 LLM 接缝，不消耗真实模型 Token 即可端到端跑通 LangGraph 状态图、SSE 分片解析与落库校验；每个用例在独立事务中运行并回滚，数据零污染。

## 功能模块概览

| 模块 | 核心职责 |
| --- | --- |
| **意图编排与对话**（`agents` / `chat`） | 多意图路由、SSE 流式响应、执行轨迹封包、`chat_threads` 会话生命周期 |
| **条款知识库**（`rag`） | 12 款产品条款解析、父子分块入库、Dense + BM25 混合检索 |
| **理赔查询**（`claims`） | 按当前用户查询本人理赔记录，提交时间倒序，状态枚举与金额格式化 |
| **转人工工单**（`handoff`） | 落库 `handoff_tickets`，生成唯一受理编号 `HT-<YYYYMMDD>-<8位hex>` |
| **产品目录**（`product`） | 多险种分类过滤，并为保险顾问提供结构化候选产品工具 |

## 技术栈

| 维度 | 选型与说明 |
| --- | --- |
| **后端核心** | Python 3.14+、FastAPI、LangGraph、LangChain、SQLAlchemy 2（asyncpg）、Pydantic v2、structlog |
| **数据与检索** | PostgreSQL 16（业务数据 / 父知识块 / Checkpointer）、Milvus 3.0（Dense + BM25）、etcd、MinIO、Attu |
| **模型与解析** | DeepSeek `deepseek-v4-flash`（对话 / 意图识别）、DashScope、Ollama `qwen3-embedding:0.6b`（Embedding）、MinerU（PDF 解析） |
| **质量保障** | pytest、pytest-asyncio、httpx、pytest-cov、Allure；unit / integration / perf 分层，覆盖率门禁 73%（当前 74.79%） |
| **缓存与迁移** | Redis 7（热点读 Cache-Aside）、Alembic（baseline + 索引版本化管理） |
| **前端与部署** | Vite 6 + React 18 + TypeScript 5.6 + Ant Design 5；Docker Compose；前端镜像内 Nginx（`proxy_buffering off` 支持 SSE） |

## 目录结构

```text
SureGuard/
├── GLOSSARY.md                  # 业务与工程术语表
├── benchmarks/                  # 性能基准原始结果、对比报告与性能回归基线
├── agent-service/               # 核心后端与 AI 智能体服务（FastAPI + LangGraph）
│   ├── app/
│   │   ├── agents/              # 意图路由、保险顾问、编排状态图、理赔 / 转人工节点
│   │   ├── modules/             # chat / chat_thread / product / claims / handoff
│   │   ├── rag/                 # 条款解析、分块、混合检索与父块回溯
│   │   ├── infra/               # 异步连接池、Redis 缓存、指标、Checkpointer
│   │   └── core/                # 配置、日志、异常
│   ├── alembic/                 # 迁移环境、0001_baseline 与 0002_query_indexes
│   ├── tests/                   # unit / integration / perf 分层测试与测试数据工厂
│   ├── scripts/                 # 知识库导入、压测、索引 EXPLAIN 与性能基线比较
│   ├── data/raw/                # 条款 PDF（kb）与费率表 PDF（rate_tables）
│   └── scripts/ingest_rag.py    # 离线知识库构建脚本
├── frontend/                    # React + TypeScript 前端（含 Nginx 配置）
├── deploy/                      # Docker Compose 与 PostgreSQL 初始化脚本
│   └── postgres/init/           # 01 业务与理赔表 / 02 会话与父知识块表 / 03 转人工工单表（Alembic baseline 单一事实源）
└── docs/
    ├── adr/                     # 架构决策记录（0001–0004）
    ├── agents/                  # 面向智能体的协作约定
    └── images/                  # README 展示用图
```

## 核心 API 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/health` | 服务健康检查探针 |
| `POST` | `/api/v1/chat` | SSE 流式对话；请求头 `x-user-id`，请求体 `{thread_id, message}`；`additional_info` 事件下发执行轨迹 |
| `GET / POST` | `/api/v1/chat-threads` | 会话列表 / 创建会话 |
| `GET` | `/api/v1/chat-threads/{id}/messages` | 查询指定会话的历史消息 |
| `PATCH / DELETE` | `/api/v1/chat-threads/{id}` | 重命名 / 删除会话 |
| `GET` | `/api/v1/products` | 按 `category` 险种维度查询产品列表 |
| `GET` | `/api/v1/products/candidates` | 结构化候选产品检索，供保险顾问工具调用 |

## 本地部署与运行

### 前置条件

- Docker 与 Docker Compose
- Python 3.14+ 与 [uv](https://docs.astral.sh/uv/)
- Node.js 20+ 与 npm
- Ollama（本地运行 Embedding 模型）
- DeepSeek / DashScope API Key、MinerU Token

### 1. 启动基础设施

```bash
cd deploy
docker compose up -d
```

拉起 PostgreSQL 16、Redis 7、etcd、MinIO、Milvus 3.0 与 Attu（Milvus 管理界面）。Redis 服务 `hm-redis`（`redis:7-alpine`）默认映射 `${REDIS_PORT:-6379}:6379` 并带 `redis-cli ping` 健康检查；若使用外部 Redis，可只启动其他服务并在 `.env` 中填写 `REDIS_URL`。**PostgreSQL 不再挂载 `/docker-entrypoint-initdb.d`，首次启动不会自动执行 `postgres/init/` 下的 SQL**，建表与演示数据统一由 Alembic 管理（见下一步）。Compose 未编排前端与 AI 服务，需按下面步骤分别启动。

### 2. 配置并启动后端

在 `agent-service/.env` 中填写数据库连接、Redis 与模型密钥：

```env
APP_NAME=安心保
APP_HOST=127.0.0.1
APP_PORT=8001
APP_DEBUG=true
LOGGING_LEVEL=INFO

DB_HOST=localhost
DB_PORT=5432
DB_NAME=insurance
DB_USER=insurance
DB_PASSWORD=<与 docker-compose 中 POSTGRES_PASSWORD 一致>

REDIS_ENABLED=true
REDIS_URL=redis://127.0.0.1:6379/0
REDIS_PASSWORD=<可选，Redis 认证密码；留空表示无密码>
REDIS_TTL_PRODUCT=300
REDIS_TTL_THREAD=60
REDIS_TTL_EMPTY=30
REDIS_TTL_JITTER=0.2

DEEPSEEK_API_KEY=<DeepSeek API Key>
CHAT_MODEL=deepseek-v4-flash
DASHSCOPE_API_KEY=<DashScope API Key>
DASHSCOPE_BASE_URL=<DashScope Base URL>

MINERU_TOKEN=<MinerU Token>
MILVUS_HOST=127.0.0.1
MILVUS_PORT=19530
```

`REDIS_ENABLED=false` 或 Redis 不可达/超时时，缓存接口直接回源数据库并记 WARN，不阻断业务。缓存 key 规范与 TTL 见 [GLOSSARY.md](GLOSSARY.md#缓存-key-规范cache-key-convention) 与 [ADR 0002](docs/adr/0002-redis-cache-aside.md)。

#### Alembic 初始化与旧库标记 baseline

在 `agent-service` 目录执行数据库迁移（使用项目 venv 的 Python 或 `uv run python`；`alembic.ini` 的 `script_location` 相对配置文件解析，凭据不写入 ini）。连接按 `ALEMBIC_DATABASE_URL` > `DB_*` 环境变量 > `agent-service/.env` 的优先级选取：

```bash
cd agent-service
# 新库：0001_baseline（按 01→02→03 执行 deploy/postgres/init/ 下 SQL）+ 0002_query_indexes（索引变更）
python -m alembic upgrade head

# 旧库：已按 deploy/postgres/init/ 建好表、但尚无 alembic_version 表时
python -m alembic stamp 0001_baseline
python -m alembic upgrade head

# 查看当前版本；如需重建可降级（仅 DROP baseline 的 18 张业务表，不动 checkpoints*）
python -m alembic current
```

Windows PowerShell 下可直接用主虚拟环境，例如 `& E:\SureGuard\agent-service\.venv\Scripts\python.exe -m alembic upgrade head`；也可显式传 `-c alembic.ini` 或用 `$env:ALEMBIC_DATABASE_URL="postgresql+psycopg://<user>:<password>@127.0.0.1:5432/insurance"` 覆盖目标库。详细说明见 `agent-service/alembic/README.md` 与 [ADR 0003](docs/adr/0003-alembic-query-indexes.md)。

安装依赖并启动：

```bash
cd agent-service
uv sync
uv run python -m app.main
# 健康检查：curl http://127.0.0.1:8001/health -> {"status":"ok"}
```

### 3. 构建条款知识库

```bash
ollama pull qwen3-embedding:0.6b
cd agent-service
uv run python scripts/ingest_rag.py
```

确认条款 PDF 位于 `agent-service/data/raw/kb/`。脚本会遍历产品，解析条款、切分并写入 Milvus 与 PostgreSQL。

### 4. 运行自动化测试

测试通过确定性接缝模拟大模型响应，不产生外部 API 费用。集成测试首次请求数据库/Redis 时由 `tests/conftest.py` 惰性启动 Testcontainers PG16 + Redis7 并执行 `alembic upgrade head`（`pytest -m unit` 不启动任何容器）；设置 `TEST_DATABASE_URL` / `TEST_REDIS_URL` 可改用外部数据库与 Redis（外接旧库无 `alembic_version` 时会自动 `stamp 0001_baseline`）：

```bash
cd agent-service
uv sync --dev

# 默认全量（pyproject.toml 的 addopts = "-m 'not perf'"，自动排除 perf）
pytest -q tests

# 按分层标记运行
pytest -q -m unit tests          # 纯逻辑单测（当前 35 项，无需 Docker）
pytest -q -m integration tests   # 接口、事务、缓存、迁移等集成测试（当前 58 项，惰性启动容器）
pytest -q -m perf tests          # 性能用例（test_sse_concurrency_perf.py，需 Docker，耗时数秒）

# 覆盖率与 Allure 报告（门禁 [tool.coverage.report] fail_under = 73，当前 74.79%）
pytest -m "not perf" -q tests --cov=app --cov-report=xml --cov-report=term --alluredir=allure-results
```

- `--cov=app` 只统计 `app` 包（不含 `scripts/`）；低于 73% 时 pytest 以退出码 1 失败。
- 本地生成 Allure 报告需自行安装 Allure CLI 与 JDK（如 JDK 21），再执行 `allure generate allure-results -o allure-report --clean` 或 `allure serve allure-results`。CI 的 `.github/workflows/ci.yml` 会自动执行同一条 `allure generate allure-results --clean -o allure-report` 命令，并上传 `allure-report`（HTML 报告，下载解压后用任意静态服务器或 Allure 打开）与 `allure-results`（原始 JSON 数据）两个 artifact。`coverage.xml`、`.coverage`、`allure-results/`、`allure-report/` 均已在 `.gitignore` 中。
- **unit 层不依赖 Docker**：`pytest -m unit -q` 在 `DOCKER_HOST=tcp://127.0.0.1:9`（Docker 不可达）下同样 35 项全通过，证明容器仅在集成测试请求 DB/Redis fixture 时惰性启动。
- 测试数据由 `tests/factories.py` 的 5 个工厂（`create_user`、`create_product`、`create_chat_thread`、`create_claim`、`create_handoff_ticket`）与 `factories` fixture 构造，与「[会话工厂](GLOSSARY.md#会话工厂-session-factory)」是不同概念。

### 5. 启动前端

```bash
cd frontend
npm ci
npm run dev
```

浏览器访问 <http://localhost:5173>。开发服务器把 `/api` 代理到 `127.0.0.1:8001`；如需修改，复制 `.env.example` 为 `.env.local` 并调整 `VITE_BACKEND_HOST` / `VITE_BACKEND_PORT`。演示登录预填 `admin / 123456`，登录后前端以 `x-user-id: 1` 访问后端。

## 压测与性能基准

所有数字来自 `benchmarks/comparison-report.md` 与 `benchmarks/results/`，原始 JSON/指标文件在对应标签目录下；**本基准不调用真实大模型或 Milvus，也不对生产库执行**。`scripts/run_benchmark.py` 自起隔离的 `postgres:16` + `redis:7-alpine` 容器与本地单进程 uvicorn，执行 `alembic upgrade head`，在 `finally` 中清理容器。

### 1. 采集环境与压测参数

| 项目 | 实测值 |
| --- | --- |
| OS / CPU / 内存 | Windows 11（`Windows-11-10.0.26320-SP0`）、24 逻辑处理器、16886468608 bytes（约 15.7 GiB） |
| Python | 3.14.9（`E:\SureGuard\agent-service\.venv\Scripts\python.exe`） |
| 数据库 | `postgres:16`，宿主端口 `55432`，容器 `sureguard-bench-pg`；池 `DB_POOL_SIZE=10 / DB_MAX_OVERFLOW=20 / DB_POOL_TIMEOUT=30` |
| 缓存 | `redis:7-alpine`，宿主端口 `56379`，容器 `sureguard-bench-redis`，`REDIS_URL=redis://127.0.0.1:56379/0`（仅缓存开场景） |
| 应用 | 本地单进程 uvicorn，端口 `58101`，`/metrics` 暴露 Prometheus 文本 |
| Locust 场景 | 30 用户、spawn-rate=10、run-time=45s、`.wait_time=0.1–0.4s`，读写混合；空产品表 + 预置 5 条 chat_threads（`BENCH_USER_ID=1`） |
| SSE 场景 | 16 并发、池 `2+0`、池超时 2.0s、chunk 0.25s × 8（假流约 2.00s）、请求超时 8.0s，离线假 Agent |

### 2. 优化前后结果摘要

**口径 A（整体优化前 → 优化后）**：`before`（commit `a00047a`，无缓存/旧连接池与查询）vs `after`（commit `2ceb79e`，含全部优化并开启 Redis）。

| 指标 | before | after（缓存开） | 变化 |
| --- | ---: | ---: | ---: |
| 请求数 | 5627 | 5700 | +73（1.30%） |
| 失败数 / 错误率 | 0 / 0.00% | 0 / 0.00% | 持平 |
| 吞吐量 RPS | 125.16 | 126.34 | +1.18（+0.94%） |
| p50 / p95 / p99 | 6.0 / 11.0 / 14.0 ms | 5.0 / 12.0 / 16.0 ms | -1 / +1 / +2 ms |

短请求已接近本机 Locust 发包上限（约 125 RPS），整体 RPS 与 p95/p99 无显著提升；真正改善集中在 SSE 长流并发、缓存命中的读接口与 SQL 扫描范围。

**口径 B（缓存本身归因）**：同一优化后代码仅切换 `REDIS_ENABLED`，`after_cache_off` vs `after`。

| 指标 | after_cache_off（关缓存） | after（开缓存） | 变化 |
| --- | ---: | ---: | ---: |
| 请求数 | 5661 | 5700 | +39 |
| 失败数 / 错误率 | 0 / 0.00% | 0 / 0.00% | 持平 |
| 吞吐量 RPS | 125.84 | 126.34 | +0.50（+0.40%） |
| p50 / p95 / p99 | 6.0 / 12.0 / 19.0 ms | 5.0 / 12.0 / 16.0 ms | -1 / 0 / -3 ms |
| 缓存命中增量 / 未命中增量 | 0 / 0 | 3259 / 569 | 命中率 85.14% |
| 缓存失效删除增量 / 回源错误增量 | 0 / 0 | 957 / 0 | 无回源异常 |
| PostgreSQL `xact_commit` 增量（Locust 窗口） | 1277（6→1283） | 1320（6→1326） | +43（+3.37%，未下降） |

**直接 DB 请求量补充实测**（`postgres:16` + `pg_stat_statements`，30 用户 / spawn-rate 10 / run-time 45s，Locust 窗口前后 `pg_stat_statements_reset()` 后取 `sum(calls)`）：关缓存→开缓存，业务 SELECT 调用数 **5607→2332（-3275，减少 58.41%）**，全部 SQL 调用数 **29787→13404（-16383，减少 55.00%）**；两轮 RPS 124.51→125.30、p99 43.0→15.0 ms、0 失败，缓存命中率 86.21%。证据见 `benchmarks/db-request-reduction-summary.json` 与 `benchmarks/comparison-report.md` 第 3 节补充实测。

分端点 p50 / p95 / p99（ms，关→开）：`GET /api/v1/products` 6/11/15 → 3/7/13；`GET /api/v1/products?category=...` 5/11/18 → 3/6/11；`GET /api/v1/chat-threads` 5/11/17 → 4/9/13；`GET /api/v1/products/candidates`（不缓存）7/12/20 → 7/12/19；`POST /api/v1/chat-threads` 9/15/65 → 9/15/20。

**SSE 长流并发对照**（参数完全一致）：

| 指标 | before | after_cache_off | after |
| --- | ---: | ---: | ---: |
| 完成流数 | 2 | 16 | 16 |
| 失败数 / 连接池超时数 | 14 / 14 | 0 / 0 | 0 / 0 |
| 错误类型 | `{'TimeoutError': 14}` | `{}` | `{}` |
| `/metrics` 峰值检出连接 / 峰值溢出 | 2 / 0 | 2 / 0 | 2 / 0 |
| `/metrics` 峰值活跃 SSE 流 | 2 | 16 | 16 |
| 耗时 | 2.203s | 2.233s | 2.229s |

**查询与索引要点**（独立一次性 PG16：users=2000、products=10000、claims=200000，同一库升级 `0001_baseline` 与 `0002_query_indexes` 并各自 `ANALYZE`；`benchmarks/results/query-index/report.md`）：

| 查询 | 0001_baseline | 0002_query_indexes |
| --- | --- | --- |
| 候选产品固定 1 SQL（4 类、`premium_min=3000`、`limit=5`） | `Subquery Scan, Seq Scan`，3.530 ms，Shared Hit 234 | `Bitmap Index Scan(idx_products_active_candidates)`，3.014 ms（-14.6%），Shared Hit 142（-39.3%） |
| 理赔列表（常规用户 100 条） | `Bitmap Index Scan(idx_claims_user)`，0.152 ms，Shared Hit 102 | `Bitmap Index Scan(idx_claims_user_submitted)`，0.133 ms，Shared Hit 103 |
| 理赔列表（高选择性 5 条） | 0.022 ms，Shared Hit 3 | 0.023 ms，Shared Hit 4 |

两个查询的 Sort 节点均未消除（Bitmap Heap Scan 按物理块顺序输出），但仍因扫描范围下降采用新索引；`idx_claims_user` 已删除并由复合索引最左前缀覆盖。详见 [ADR 0003](docs/adr/0003-alembic-query-indexes.md)。

### 3. 指标含义

- **RPS**：Locust 每秒成功请求数；本机短请求已接近约 125 RPS 客户端发包上限，仅作参考，性能回归不按 RPS 单独判失败。
- **p50 / p95 / p99**：Locust 客户端观测的响应延迟分位数（毫秒），分别表示 50% / 95% / 99% 请求不超过该值； p99 对共享环境长尾抖动敏感。
- **error_rate**：0–1 比率（`0.00%` 对应 `0.0`），`1.00%` 对应 `0.01`；性能回归容差中的错误率增量 `+0.01` 即 1 个百分点。
- **缓存命中率**：报告中 `85.14% = 3259 / (3259 + 569)` 为 Locust 开始前/结束后两次抓取 `/metrics` 之间的 Prometheus 计数器窗口增量（`cache_window_metrics.json`），与进程内 `cache_hits_total` / `cache_misses_total` 计数器口径一致；多 worker 部署需按实例聚合，单实例读数会低估全局命中。
- **PG `xact_commit`**：`pg_stat_database` 的事务提交数增量，仅为 DB 工作量代理指标，包含 SELECT 自动提交与写事务，不是查询数；口径 B 本轮 1277→1320 未下降，不能直接据此判断 Redis 的 DB 减压效果。直接的 SQL 请求减少量已由 `pg_stat_statements` 补测（见上节与 `benchmarks/db-request-reduction-summary.json`）。

### 4. 复现命令与性能回归

在 `agent-service` 目录执行（Windows 首次拉取 Locust 依赖需本机代理 `127.0.0.1:7890`；脚本内以 `uv run --no-project --default-index https://pypi.org/simple/ --python 3.14 --with locust==2.49.0 locust` 隔离运行 Locust）；以下命令仅用于复现压测，不要对生产库执行：

```bash
# 缓存开关归因对照（--tag 决定 benchmarks/results/<tag>/ 输出目录）
python scripts/run_benchmark.py --tag after_cache_off --no-cache-enabled
python scripts/run_benchmark.py --tag after --cache-enabled --users 30 --spawn-rate 10 --run-time 45s

# 只跑 SSE 并发或只跑 Locust，可分别加 --skip-locust / --skip-sse；--keep-container 保留临时容器
# 索引 EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) 缺索引 vs 有索引
python -m scripts.benchmark_indexes

# 与提交版基线 benchmarks/perf-baseline.json 比较
python scripts/compare_perf.py --baseline ../benchmarks/perf-baseline.json \
  --current ../benchmarks/results/after \
  --json-out ../benchmarks/results/after/comparison.json \
  --md-out ../benchmarks/results/after/comparison.md
```

`run_benchmark.py` 常用参数：`--tag`、`--users`(30)、`--spawn-rate`(10)、`--run-time`(45s)、`--app-port`(58101)、`--db-port`(55432)、`--container-name`、`--cache-enabled` / `--no-cache-enabled`（默认开）、`--redis-port`(56379)、`--redis-container-name`、`--skip-locust`、`--skip-sse`、`--keep-container` 以及 `--sse-concurrency`(16)、`--sse-pool-size`(2)、`--sse-max-overflow`(0)、`--sse-pool-timeout`(2.0)、`--sse-chunk-delay`(0.25)、`--sse-chunks`(8)、`--sse-request-timeout`(8.0)。完整列表见 `python scripts/run_benchmark.py --help`。

`compare_perf.py` 对 overall + 7 个端点的 `error_rate` 与 p50/p95/p99 共 32 项逐项判定，延迟上限 `max(基线 × 1.7, 基线 + 4.0ms)`、错误率上限 `基线 + 0.01`；退出码 `0` 通过 / `1` 回归超限（输出场景、指标、基线、实测、上限与超出幅度）/ `2` 输入缺失或格式错误。`--current` 可传结果目录或单个 `locust_summary.json`，省略 `--json-out` / `--md-out` 时写到结果目录的 `comparison.json` / `comparison.md`。完整参数见 `python scripts/compare_perf.py --help`。

性能回归由 `.github/workflows/perf.yml` 以 `workflow_dispatch` 与 `schedule`（cron `17 3 * * *` UTC）触发，**不是 PR 门禁**；PR 功能质量门禁由 `.github/workflows/ci.yml` 承担。回归报告无论比较是否通过均通过 `if: always()` 上传。详见 [ADR 0004](docs/adr/0004-baseline-perf-regression.md) 与 `benchmarks/perf-regression.md`。

### 5. 已知局限

1. **共享 Windows/Docker 环境波动**：宿主机同时运行其他容器且未设 CPU/内存限额，长尾分位数与 `xact_commit` 存在噪声，跨轮次微小差异不宜作强结论。
2. **进程内计数器**：`/metrics` 的缓存与 SSE 仪表为单进程计数，多 worker/多实例需按实例聚合。
3. **产品只读**：产品目录无写接口，仅会话列表实测了写后删缓存（957 次失效、0 回源错误）；产品写后失效路径未实测。
4. **离线假 Agent 与空产品数据**：不跑 `/api/v1/chat`、不依赖真实 LLM/Milvus；SSE 使用固定假流（0.25s×8），Locust 库产品表为空（命中来自空结果缓存），索引 EXPLAIN 另用 10000 products / 200000 claims 合成数据验证。
5. **窗口指标范围**：`cache_window_metrics.json` 只覆盖 Locust 前后两次 `/metrics` 抓取的增量；`xact_commit` 只是事务代理，不是查询数（同窗口的直接 SQL 调用数另见 `benchmarks/db-request-reduction-summary.json`）。
6. **口径 A 环境非严格一致**：`before` 与 `after` 跨 commit，包含全部改造，不能把 SQL/连接池收益归功于 Redis；缓存自身贡献应看口径 B。
7. **容差误报边界与远端 CI**：容差较宽，对 3–4ms 极低延迟指标需 >2.33 倍才判失败；`calib_3` 曾出现 `POST /api/v1/chat-threads` p99=64ms 单次毛刺（上限 34.0ms），接受小概率单次误报并可手动重跑确认。远端 Linux GitHub Actions 尚未实跑（未 push）。

## 文档索引

- [GLOSSARY.md](GLOSSARY.md)：业务术语与工程术语统一定义
- [docs/adr/0001-sse-no-long-transaction.md](docs/adr/0001-sse-no-long-transaction.md)：SSE 对话请求不持有数据库事务
- [docs/adr/0002-redis-cache-aside.md](docs/adr/0002-redis-cache-aside.md)：热点读 Redis Cache-Aside 与写后删缓存
- [docs/adr/0003-alembic-query-indexes.md](docs/adr/0003-alembic-query-indexes.md)：查询索引变更由 Alembic 版本化管理
- [docs/adr/0004-baseline-perf-regression.md](docs/adr/0004-baseline-perf-regression.md)：性能回归采用基线比较且不阻塞 PR
- [benchmarks/comparison-report.md](benchmarks/comparison-report.md)：优化前后完整对比报告与原始证据索引
- [benchmarks/perf-regression.md](benchmarks/perf-regression.md)：性能基线容差校准与本地验证

## 数据说明

- `deploy/postgres/init/01-init-biz-schema.sql`：业务表（用户、产品、费率、试算、订单、方案、保单、理赔等）及演示数据。
- `deploy/postgres/init/02-init-agent-schema.sql`：`chat_threads` 与 `parent_chunks`；会话消息正文由 Checkpointer 保存在 PostgreSQL。
- `deploy/postgres/init/03-handoff-tickets.sql`：`handoff_tickets`，`ticket_no` 唯一，状态 `pending / processing / closed`。

## 范围与边界

- 已实现：产品浏览、演示登录、AI 顾问与条款 RAG、闲聊、会话管理、SSE 流式与执行轨迹、本人理赔进度查询、转人工工单落库。
- 不在本快照：真实账号认证与网关鉴权、工单状态流转与坐席端查询（`processing / closed` 已预留）、保费试算 / 投保下单 / 方案管理接口。

## 许可证

本项目暂未声明开源许可证。
