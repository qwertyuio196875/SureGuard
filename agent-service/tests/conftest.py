"""聊天 SSE 端点的测试接缝。

后续切片（trace / 理赔查询 / 转人工）都复用这里的三个 fixture：
- db_session：外层事务 + 结束回滚，测试写入不落库；
- client：走真实路由/依赖注入的 ASGI HTTP 客户端，模型层被 FakeStreamAgent 顶掉；
- chat_thread：事务内的测试会话数据，满足路由的归属校验。

注意：不运行 app 的 lifespan（不 init_checkpointer、不 init_insurance_agent），
启动接缝只依赖 Postgres 可连，模型调用全部走 mock。
"""
import atexit  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402
from urllib.parse import unquote, urlsplit  # noqa: E402

# 顶层只做无网络的环境准备：engine 在 app.infra.database 导入时创建，
# 但真正的 PG/Redis 容器与 Alembic 迁移推迟到首个需要数据库的 fixture，
# 这样 pytest -m unit 完全不碰 Docker。DB_* 随后在 _db_runtime 中按真实测试库重新绑定。
_REPO_ROOT = Path(__file__).resolve().parents[2]
_ALEMBIC_INI = _REPO_ROOT / "agent-service" / "alembic.ini"
logger = logging.getLogger(__name__)


def _apply_db_env_from_url(url: str) -> None:
    """把连接串拆成 app.core.config 认的 DB_* 环境变量。"""
    parts = urlsplit(url)
    os.environ["DB_HOST"] = parts.hostname or "localhost"
    os.environ["DB_PORT"] = str(parts.port or 5432)
    os.environ["DB_NAME"] = parts.path.lstrip("/") or "insurance"
    if parts.username:
        os.environ["DB_USER"] = unquote(parts.username)
    # 显式写入（哪怕是空串），避免落回 .env 里的旧密码
    os.environ["DB_PASSWORD"] = unquote(parts.password or "")


def _start_postgres_container() -> str | None:
    """有 Docker 时用 Testcontainers 起一个空的 postgres:16，由 Alembic 初始化。"""
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:
        return None
    try:
        container = PostgresContainer(
            "postgres:16",
            username="insurance",
            password="insurance",
            dbname="insurance",
        )
        container.start()
    except Exception as exc:  # Docker 未启动 / 拉镜像失败等，回退到本地库
        logger.warning("[conftest] Testcontainers 启动失败，回退到 TEST_DATABASE_URL 或 localhost：%s", exc)
        return None
    atexit.register(container.stop)
    return container.get_connection_url()


def _upgrade_database() -> None:
    """执行 Alembic 迁移；已有旧结构但未 stamp 的库先 stamp baseline，避免重复建表。"""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    from app.core.config import DatabaseSettings

    url = DatabaseSettings().build_url("postgresql+psycopg")
    cfg = Config(str(_ALEMBIC_INI))
    cfg.attributes["connection_url"] = url
    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    try:
        with engine.connect() as conn:
            inspector = sa.inspect(conn)
            has_business = inspector.has_table("products")
            has_alembic = inspector.has_table("alembic_version")
        if has_business and not has_alembic:
            command.stamp(cfg, "0001_baseline")
        command.upgrade(cfg, "head")
    finally:
        engine.dispose()


def _start_redis_container() -> str | None:
    """有 Docker 时用 Testcontainers 起一个隔离的 redis:7-alpine，优先用外部 Redis。"""
    external = os.environ.get("TEST_REDIS_URL")
    if external:
        return external
    try:
        from testcontainers.community.redis import RedisContainer

        container = RedisContainer("redis:7-alpine")
        container.start()
    except Exception as exc:  # Docker 未启动 / 拉镜像失败等
        logger.warning("[conftest] Redis Testcontainers 启动失败：%s", exc)
        return None

    def _stop_container():
        # 解释器退出时 stdout 已关闭，屏蔽 urllib3 的 DEBUG 日志噪音
        logging.getLogger("urllib3.connectionpool").setLevel(logging.CRITICAL)
        container.stop()

    atexit.register(_stop_container)
    host = container.get_container_host_ip()
    port = container.get_exposed_port(container.port)
    return f"redis://{host}:{port}/0"


# 测试不发起真实模型/RAG 调用；无 .env 的 CI/新克隆环境补占位值，显式设置的环境变量优先
_TEST_ENV_DEFAULTS = {
    "APP_NAME": "sureguard-test",
    "DEEPSEEK_API_KEY": "pytest-placeholder-key",
    "DASHSCOPE_API_KEY": "pytest-placeholder-key",
    "DASHSCOPE_BASE_URL": "https://example.invalid/v1",
    "MINERU_TOKEN": "pytest-placeholder-token",
}
for _env_key, _env_default in _TEST_ENV_DEFAULTS.items():
    os.environ.setdefault(_env_key, _env_default)

_TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
if _TEST_DATABASE_URL:
    _apply_db_env_from_url(_TEST_DATABASE_URL)
else:
    os.environ["DB_HOST"] = "localhost"

import asyncio  # noqa: E402
import json  # noqa: E402
from collections.abc import AsyncIterator  # noqa: E402
from functools import partial  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

# app/rag/__init__.py 在导入时就建 Milvus 连接，而 app.main 的导入链
# （agents.tools -> app.rag.models）会触发它——真实服务部署环境有 Milvus，
# 测试接缝没有也不需要 RAG：用桩模块顶掉 app.rag 包本体，
# __path__ 指回真实目录，子模块（如 app.rag.models 的 ParentChunk）照常真实导入。
_rag_stub = types.ModuleType("app.rag")
_rag_stub.__path__ = [str(Path(__file__).resolve().parents[1] / "app" / "rag")]
_rag_stub.retriever = None  # 旧导入路径（from app.rag import retriever）的兼容占位
_rag_stub.get_retriever = lambda: None  # tools.py 现从包级导入 get_retriever；冒烟不触发，需要时可按需替换 fake
_rag_stub.close_rag = lambda: None  # 仅 lifespan 关闭时引用，接缝不跑 lifespan
sys.modules["app.rag"] = _rag_stub

from app.infra.database import AsyncSessionFactory, engine, get_session, get_session_factory  # noqa: E402
from app.main import app  # noqa: E402
from app.modules.chat_thread.models import ChatThread  # noqa: E402
from tests.factories import (  # noqa: E402
    create_chat_thread,
    create_claim,
    create_handoff_ticket,
    create_product,
    create_user,
)

# 测试专用 user_id，避开 users 表真实主键，防止与手工数据撞号
TEST_USER_ID = 900_000_001


def _rebind_engine() -> None:
    """把全局 AsyncEngine 在原地指向惰性启动的测试库，兼容所有已按值 import engine 的模块。"""
    from app.core.config import settings

    new_engine = create_async_engine(
        settings.db.url,
        echo=settings.db.echo,
        pool_size=settings.db.pool_size,
        max_overflow=settings.db.max_overflow,
        pool_timeout=settings.db.pool_timeout,
        pool_recycle=settings.db.pool_recycle,
        pool_pre_ping=True,
    )
    old_sync_engine = engine.sync_engine
    engine.sync_engine = new_engine.sync_engine
    AsyncSessionFactory.configure(bind=engine)
    old_sync_engine.dispose()


@pytest.fixture(scope="session")
def _db_runtime() -> None:
    """首个数据库测试触发：拉起 PG 容器（或使用 TEST_DATABASE_URL）、迁移并绑定全局 engine。"""
    url = _TEST_DATABASE_URL or _start_postgres_container()
    if url:
        _apply_db_env_from_url(url)
    else:
        os.environ["DB_HOST"] = "localhost"
    # settings 在模块导入时已用占位 DB_* 构建，容器 URL 确定后需原地刷新，
    # 否则 _rebind_engine 与运行时读取 settings.db.url 的组件仍指向占位库
    from app.core.config import settings

    settings.db.__init__()
    _upgrade_database()
    _rebind_engine()


@pytest.fixture(scope="session")
def redis_url() -> str:
    """惰性启动统一 Redis 测试实例，供依赖 Redis 的测试复用。"""
    url = _start_redis_container()
    assert url, "Redis 不可用：请设置 TEST_REDIS_URL 或启动 Docker"
    return url


@pytest_asyncio.fixture
def factories(db_session: AsyncSession) -> SimpleNamespace:
    """绑定到当前测试事务的 5 类数据工厂，均只 flush 不 commit。"""
    return SimpleNamespace(
        create_user=partial(create_user, db_session),
        create_product=partial(create_product, db_session),
        create_chat_thread=partial(create_chat_thread, db_session),
        create_claim=partial(create_claim, db_session),
        create_handoff_ticket=partial(create_handoff_ticket, db_session),
    )


class FakeStreamAgent:
    """顶替编译后的 LangGraph 图（app.state.agent）。

    调用约定与真实 Pregel.astream_events(version="v3") 一致：
    普通方法返回一个既可 await 又可 async 迭代的对象，
    事件形状与 ChatService 消费的 messages 事件相同
    （method / params.data，data 元素带 delta.text），
    因此 service 层代码一行不用改，也不碰真实模型和网络。

    workflow 非空时按真实图的事件顺序补发顶层 values 快照
    （首个在路由前、无 active_workflow；末个带本轮路由结果），
    供执行轨迹切片断言；默认 None 与工单 01 冒烟行为完全一致。
    """

    def __init__(self, chunks=("你好，", "这是 fake agent 的回复。"), workflow=None,
                 trace_actions=None, chunk_delay: float = 0.0):
        self.chunks = chunks
        self.workflow = workflow
        # 工单03：模拟节点写入图状态的执行动作，None 时事件形状与工单02完全一致
        self.trace_actions = trace_actions
        # 慢速模式：每个事件前等待，用于验证推流期间不占用数据库连接
        self.chunk_delay = chunk_delay
        # 记录每次调用的入参，供后续切片断言 input/config
        self.calls: list[dict] = []

    def astream_events(self, _input, config, **kwargs):
        self.calls.append({"input": _input, "config": config, **kwargs})
        events = [
            # 真实流的首个 values 事件是输入状态快照，路由结果尚未产生
            {"method": "values", "params": {"namespace": [], "data": {}}},
        ]
        events += [
            {"method": "messages", "params": {"data": [{"delta": {"text": text}}]}}
            for text in self.chunks
        ]
        if self.workflow:
            snapshot = {"active_workflow": self.workflow}
            if self.trace_actions is not None:
                snapshot["trace_actions"] = self.trace_actions
            events.append({
                "method": "values",
                "params": {"namespace": [], "data": snapshot},
            })
        return _FakeRunStream(events, chunk_delay=self.chunk_delay)


class _FakeRunStream:
    """模拟 AsyncGraphRunStream：await 得到自身，再作为异步事件源被迭代。"""

    def __init__(self, events, chunk_delay: float = 0.0):
        self._events = events
        self._chunk_delay = chunk_delay

    def __await__(self):
        async def _resolve():
            return self
        return _resolve().__await__()

    def __aiter__(self) -> AsyncIterator[dict]:
        async def _gen() -> AsyncIterator[dict]:
            for event in self._events:
                if self._chunk_delay > 0:
                    await asyncio.sleep(self._chunk_delay)
                yield event
        return _gen()


@pytest_asyncio.fixture
async def db_session(_db_runtime: None) -> AsyncIterator[AsyncSession]:
    """整条测试包在一个未提交的外层事务里，结束时无条件回滚。

    session 绑定到已 begin 的 connection：被测代码即使调用
    session.commit() 也只释放 SAVEPOINT，外层回滚后不留任何数据。
    """
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection,
            expire_on_commit=False,
            autoflush=False,
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


@pytest_asyncio.fixture
async def session_factory(
    db_session: AsyncSession,
) -> async_sessionmaker[AsyncSession]:
    """绑定到测试外层事务的会话工厂，供服务与节点短会话复用。

    create_savepoint 让短会话的 commit 只释放 SAVEPOINT，随测试外层事务一并回滚。
    """
    return async_sessionmaker(
        bind=db_session.bind,
        expire_on_commit=False,
        autoflush=False,
        join_transaction_mode="create_savepoint",
    )


@pytest_asyncio.fixture
async def chat_thread(db_session: AsyncSession) -> ChatThread:
    """事务内创建一条属于 TEST_USER_ID 的会话，满足路由归属校验。"""
    return await create_chat_thread(db_session, user_id=TEST_USER_ID, title="[pytest] 接缝冒烟会话")


@pytest_asyncio.fixture
async def fake_agent() -> FakeStreamAgent:
    """暴露 fake agent，供断言调用入参（如后续切片的 config/trace 字段）。"""
    return FakeStreamAgent()


@pytest_asyncio.fixture
async def client(
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    chat_thread: ChatThread,
    fake_agent: FakeStreamAgent,
) -> AsyncIterator[AsyncClient]:
    """驱动 SSE 端点的 HTTP 客户端。

    - get_session 依赖被替换为事务内的同一个 session（非流式接口仍走它）；
    - get_session_factory 依赖被替换为绑定测试事务的会话工厂，
      归属校验与节点短会话可读到未提交的 chat_thread，且随测试回滚；
    - app.state.agent 被替换为 fake_agent，lifespan 不执行。
    """
    async def override_get_session() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.state.agent = fake_agent
    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()
        if hasattr(app.state, "agent"):
            del app.state.agent


async def parse_sse(response) -> list[dict]:
    """把 SSE 响应体逐行解析成 {event, data} 列表。

    FastAPI 的 ServerSentEvent 会把 data 做 JSON 序列化
    （纯字符串也会带引号，如 "END"），这里统一解码回 Python 值，
    非 JSON 内容按原样返回。
    """
    events: list[dict] = []
    current: dict[str, object] = {}
    async for line in response.aiter_lines():
        if not line:
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith("event:"):
            current["event"] = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            raw = line.removeprefix("data:").strip()
            try:
                current["data"] = json.loads(raw)
            except json.JSONDecodeError:
                current["data"] = raw
    if current:
        events.append(current)
    return events
