# SureGuard（安心保）

一个带 AI 智能客服的保险商城演示项目。用户可以浏览保险产品，并通过智能顾问咨询产品、查询条款、获得投保建议；后端用 LangGraph 编排意图识别与多智能体工作流，结合 RAG 从保险条款 PDF 中检索答案。

> 当前为演示 / 教学快照：登录采用本地模拟，理赔咨询与转人工尚为占位实现。

## 功能

- **产品商城**：按医疗险 / 重疾险 / 寿险 / 意外险筛选浏览，内置 12 款演示产品。
- **AI 智能顾问**：意图识别后分流到不同工作流，SSE 流式回复，支持多轮会话记忆。
  - 保险顾问：可查询候选产品、通过工具检索保险条款后作答，信息不足时主动追问。
  - 闲聊：规则识别寒暄 + 大模型普通聊天，限制连续闲聊轮次并引导回保险业务。
  - 理赔咨询 / 转人工 / 兜底：目前返回固定占位文案。
- **条款 RAG 问答**：PDF 条款经 MinerU 解析、大模型规范 Markdown，按标题切父块、按字符切子块；子块写入 Milvus（稠密 + BM25 稀疏混合检索），父块写入 PostgreSQL 用于完整上下文展示。
- **会话管理**：会话的创建、列表、重命名、删除与历史消息查询。

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | Vite 6 + React 18 + TypeScript 5.6 + Ant Design 5，SSE 流式渲染 |
| AI 服务 | Python 3.14+、FastAPI、LangChain、LangGraph、SQLAlchemy 2（asyncpg）、Pydantic v2、structlog |
| 模型 | DeepSeek（对话 / 意图识别）、DashScope、Ollama `qwen3-embedding:0.6b`（Embedding）、MinerU（PDF 解析） |
| 存储 | PostgreSQL 16（业务数据 + 父知识块 + LangGraph Checkpointer）、Milvus 3.0（向量检索）、etcd、MinIO |
| 部署 | Docker Compose、Nginx 反向代理（含 SSE 透传配置） |

## 目录结构

```text
SureGuard/
├── agent-service/          # AI 智能体服务（FastAPI + LangGraph）
│   ├── app/
│   │   ├── agents/         # 意图路由、保险顾问、闲聊、编排图、工具
│   │   ├── rag/            # 知识库构建与检索
│   │   ├── modules/        # chat / chat_thread / product 接口
│   │   ├── infra/          # 数据库连接池、Checkpointer
│   │   └── core/           # 配置、日志、异常
│   ├── data/raw/           # 条款 PDF（kb）与费率表 PDF（rate_tables）
│   └── scripts/ingest_rag.py  # 知识库构建脚本
├── frontend/               # Vite + React 前端
├── deploy/                 # Docker Compose 与 PostgreSQL 初始化脚本
│   └── postgres/init/      # 业务表 / Agent 表结构与演示数据
└── docs/agents/            # 面向智能体的协作约定
```

## 快速开始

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

启动 PostgreSQL、etcd、MinIO、Milvus 及 Attu（Milvus 管理界面）。PostgreSQL 容器首次启动会自动执行 `postgres/init/` 下的建表与演示数据脚本。

Compose 中未编排前端与 AI 服务，需按下面步骤分别启动。

### 2. 配置 AI 服务

编辑 `agent-service/.env`，填入：

```text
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

密钥不要提交到 Git。

### 3. 启动 AI 服务

```bash
cd agent-service
uv sync
uv run python -m app.main
```

健康检查：

```bash
curl http://127.0.0.1:8001/health
# {"status":"ok"}
```

### 4. 构建条款知识库（条款问答需要）

先拉取 Embedding 模型：

```bash
ollama pull qwen3-embedding:0.6b
```

确认条款 PDF 位于 `agent-service/data/raw/kb/`，然后执行：

```bash
cd agent-service
uv run python scripts/ingest_rag.py
```

脚本会遍历所有产品，解析条款、切分并写入 Milvus 与 PostgreSQL。

### 5. 启动前端

```bash
cd frontend
npm ci
npm run dev
```

访问 <http://localhost:5173>。开发服务器默认把 `/api` 代理到 `127.0.0.1:8001`；如需修改，复制 `.env.example` 为 `.env.local` 并调整 `VITE_BACKEND_HOST` / `VITE_BACKEND_PORT`。

## 主要接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查 |
| POST | `/api/v1/chat` | SSE 流式对话，请求头 `x-user-id`，请求体 `{thread_id, message}` |
| GET / POST | `/api/v1/chat-threads` | 会话列表 / 创建会话 |
| GET / PATCH / DELETE | `/api/v1/chat-threads/{id}` | 历史消息 / 重命名 / 删除 |
| GET | `/api/v1/products` | 产品列表，可按 `category` 过滤 |
| GET | `/api/v1/products/candidates` | 候选产品，供保险顾问工具调用 |

演示登录为本地模拟，用户身份通过 `x-user-id` 请求头传递。

## 数据说明

- `deploy/postgres/init/01-init-biz-schema.sql`：业务表（用户、产品、费率、试算、订单、方案、保单、理赔等）及演示数据，整理自原业务服务的数据库迁移。
- `deploy/postgres/init/02-init-agent-schema.sql`：`chat_threads` 与 `parent_chunks`。会话消息正文由 LangGraph Checkpointer 保存在 PostgreSQL。

## 当前状态与待办

- 已实现：产品浏览、登录演示、AI 顾问与条款 RAG 问答、闲聊、会话管理、流式输出。
- 待实现：理赔咨询、转人工（目前为占位回复）；保费试算、投保下单、方案管理、理赔进度查询等接口尚未纳入本快照。
- 截图将在后续补充。

## 许可证

本项目暂未声明开源许可证。
