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
| **质量保障** | pytest、pytest-asyncio、httpx；17 项异步接口、状态机与事务集成用例 |
| **前端与部署** | Vite 6 + React 18 + TypeScript 5.6 + Ant Design 5；Docker Compose；前端镜像内 Nginx（`proxy_buffering off` 支持 SSE） |

## 目录结构

```text
SureGuard/
├── agent-service/               # 核心后端与 AI 智能体服务（FastAPI + LangGraph）
│   ├── app/
│   │   ├── agents/              # 意图路由、保险顾问、编排状态图、理赔 / 转人工节点
│   │   ├── modules/             # chat / chat_thread / product / claims / handoff
│   │   ├── rag/                 # 条款解析、分块、混合检索与父块回溯
│   │   ├── infra/               # 异步连接池、Checkpointer
│   │   └── core/                # 配置、日志、异常
│   ├── tests/                   # SSE / 执行轨迹 / 理赔隔离 / 工单事务测试
│   ├── data/raw/                # 条款 PDF（kb）与费率表 PDF（rate_tables）
│   └── scripts/ingest_rag.py    # 离线知识库构建脚本
├── frontend/                    # React + TypeScript 前端（含 Nginx 配置）
├── deploy/                      # Docker Compose 与 PostgreSQL 初始化脚本
│   └── postgres/init/           # 01 业务与理赔表 / 02 会话与父知识块表 / 03 转人工工单表
└── docs/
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

拉起 PostgreSQL 16、etcd、MinIO、Milvus 3.0 与 Attu（Milvus 管理界面）。PostgreSQL 容器首次启动会自动执行 `postgres/init/` 下的建表与演示数据脚本。Compose 未编排前端与 AI 服务，需按下面步骤分别启动。

### 2. 配置并启动后端

在 `agent-service/.env` 中填写数据库连接与模型密钥：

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

DEEPSEEK_API_KEY=<DeepSeek API Key>
CHAT_MODEL=deepseek-v4-flash
DASHSCOPE_API_KEY=<DashScope API Key>
DASHSCOPE_BASE_URL=<DashScope Base URL>

MINERU_TOKEN=<MinerU Token>
MILVUS_HOST=127.0.0.1
MILVUS_PORT=19530
```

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

### 4. 运行自动化集成测试

测试默认连接本地 PostgreSQL，通过测试接缝模拟大模型响应，不产生外部 API 费用：

```bash
cd agent-service
uv sync --dev
uv run pytest -q tests
```

### 5. 启动前端

```bash
cd frontend
npm ci
npm run dev
```

浏览器访问 <http://localhost:5173>。开发服务器把 `/api` 代理到 `127.0.0.1:8001`；如需修改，复制 `.env.example` 为 `.env.local` 并调整 `VITE_BACKEND_HOST` / `VITE_BACKEND_PORT`。演示登录预填 `admin / 123456`，登录后前端以 `x-user-id: 1` 访问后端。

## 数据说明

- `deploy/postgres/init/01-init-biz-schema.sql`：业务表（用户、产品、费率、试算、订单、方案、保单、理赔等）及演示数据。
- `deploy/postgres/init/02-init-agent-schema.sql`：`chat_threads` 与 `parent_chunks`；会话消息正文由 Checkpointer 保存在 PostgreSQL。
- `deploy/postgres/init/03-handoff-tickets.sql`：`handoff_tickets`，`ticket_no` 唯一，状态 `pending / processing / closed`。

## 范围与边界

- 已实现：产品浏览、演示登录、AI 顾问与条款 RAG、闲聊、会话管理、SSE 流式与执行轨迹、本人理赔进度查询、转人工工单落库。
- 不在本快照：真实账号认证与网关鉴权、工单状态流转与坐席端查询（`processing / closed` 已预留）、保费试算 / 投保下单 / 方案管理接口。

## 许可证

本项目暂未声明开源许可证。
