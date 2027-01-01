from decimal import Decimal

from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.infra.redis import cache_get_or_load, product_catalog_key
from .models import Product
from .repository import ProductRepository
from .schemas import ProductResponse

_PRODUCTS_ADAPTER = TypeAdapter(list[ProductResponse])


class ProductService:

    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = ProductRepository(session)

    async def list_product(
        self,
        category: str | None = None,
    ) -> list[Product]:
        return await self.repository.query_by_category(category)

    async def list_product_cached(self, category: str | None = None) -> list[ProductResponse]:
        """产品目录目前只读；未来新增写接口时须同步删除 product_catalog_key 对应 key。"""
        return await cache_get_or_load(
            product_catalog_key(category),
            _PRODUCTS_ADAPTER,
            lambda: self.list_product(category),
            ttl=settings.redis.ttl_product,
            empty_ttl=settings.redis.ttl_empty,
        )

    async def list_candidates(
        self,
        categories: list[str],
        premium_min: Decimal | None,
        limit_per_category: int,
    ) -> list[Product]:
        return await self.repository.find_candidates(
            categories=categories,
            premium_min=premium_min,
            limit_per_category=limit_per_category,
        )
