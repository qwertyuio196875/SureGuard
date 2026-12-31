from fastapi import APIRouter, Depends, Query
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession
from decimal import Decimal
from app.common.schemas import PageResult
from app.core.config import settings
from app.infra.database import get_session, AsyncSessionFactory
from app.infra.redis import cache_get_or_load
from app.modules.product.schemas import ProductResponse
from app.modules.product.service import ProductService

router = APIRouter(prefix="/api/v1/products", tags=["产品相关接口"])

# 1.抽取公共函数，来生成service
def get_product_service(session: AsyncSession = Depends(get_session)):
    return ProductService(session)
# 2.需要什么，就让FastAPI注入什么，把这个依赖的东西作为参数
# 3.在参数列表中，指定这个依赖的内容的来源，Depends(来源函数名)

_PRODUCTS_ADAPTER = TypeAdapter(list[ProductResponse])


@router.get("", response_model=list[ProductResponse])
async def list_product(
    category: str | None = None,
    service:ProductService = Depends(get_product_service)
):
    # 产品目录目前只读；未来新增产品写接口时须同步删除 product:catalog:* 对应 key
    key = "product:catalog:all" if category is None else f"product:catalog:{category}"
    return await cache_get_or_load(
        key,
        _PRODUCTS_ADAPTER,
        lambda: service.list_product(category),
        ttl=settings.redis.ttl_product,
        empty_ttl=settings.redis.ttl_empty,
    )


@router.get("/candidates", response_model=list[ProductResponse])
async def list_candidates(
    categories: list[str] = Query(min_length=1),
    premium_min: Decimal | None = None,
    limit_per_category: int = 5,
    service:ProductService = Depends(get_product_service)
) -> list[ProductResponse]:
    # 2.查询结果
    return await service.list_candidates(
        categories=categories,
        premium_min=premium_min,
        limit_per_category=limit_per_category,
    )