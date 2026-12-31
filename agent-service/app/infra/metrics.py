"""只读性能指标：独立 Prometheus 注册表，直接读取连接池统计与活跃 SSE 流计数。"""
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, generate_latest

from app.infra.database import engine

# 独立注册表不挂载进程/Python 默认指标，避免暴露启动命令行等环境信息
REGISTRY = CollectorRegistry()

db_pool_checked_out_connections = Gauge(
    "db_pool_checked_out_connections", "当前从数据库连接池检出的连接数", registry=REGISTRY
)
db_pool_size = Gauge(
    "db_pool_size", "数据库连接池大小", registry=REGISTRY
)
db_pool_overflow = Gauge(
    "db_pool_overflow", "数据库连接池当前溢出连接数", registry=REGISTRY
)
active_sse_streams = Gauge(
    "active_sse_streams", "当前活跃的 SSE 对话流数量", registry=REGISTRY
)

cache_hits = Counter("cache_hits", "缓存命中次数", registry=REGISTRY)
cache_misses = Counter("cache_misses", "缓存未命中次数", registry=REGISTRY)
# 语义：成功执行 DEL 的次数（key 原本不存在也算成功）；删除异常只计 cache_fallback_errors
cache_invalidations = Counter("cache_invalidations", "缓存失效删除成功次数", registry=REGISTRY)
cache_fallback_errors = Counter(
    "cache_fallback_errors", "缓存读写删异常回源数据库次数", registry=REGISTRY
)


def render_metrics() -> bytes:
    """刷新连接池快照并输出 Prometheus 文本格式。"""
    pool = engine.pool
    db_pool_checked_out_connections.set(pool.checkedout())
    db_pool_size.set(pool.size())
    db_pool_overflow.set(pool.overflow())
    return generate_latest(REGISTRY)
