from sqlalchemy import *
from sqlalchemy.orm import aliased
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.product.models import Product
from decimal import Decimal

class ProductRepository:

    def __init__(self, session: AsyncSession):
        self.session = session


    async def query_by_category(
        self,
        category: str | None = None,
    ) -> list[Product]:

        # 1.动态组装查询条件
        # 1.1.产品必须是上架产品，status是active
        conditions = [Product.status == 'active']
        # 1.1.分类条件
        if category:
            conditions.append(Product.category == category)

        # 2.执行查询
        result = await self.session.scalars(
            select(Product)
            .where(*conditions)
            .order_by(Product.id.asc())
        )

        # 3.返回结果
        return result.all()

    async def find_candidates(
        self,
        categories: list[str],
        premium_min: Decimal | None,
        limit_per_category: int,
    ) -> list[Product]:
        ordered_categories = list(dict.fromkeys(categories))
        if not ordered_categories:
            return []

        # 一次查询用窗口函数给每个险种按原价升序、同价按 id 升序编号，再截取前 N 条
        # 实施调整：选用等价 row_number() 单 SQL 替代 VALUES+LATERAL，外部顺序/去重/条数语义一致
        ranked = (
            select(
                Product,
                func.row_number()
                .over(
                    partition_by=Product.category,
                    order_by=(Product.min_premium.asc().nullslast(), Product.id.asc()),
                )
                .label("rn"),
            )
            .where(
                Product.status == "active",
                Product.category.in_(ordered_categories),
            )
        )
        if premium_min is not None:
            ranked = ranked.where(Product.min_premium < premium_min)

        subquery = ranked.subquery()
        ranked_product = aliased(Product, subquery)
        rows = (
            await self.session.scalars(
                select(ranked_product)
                .where(subquery.c.rn <= limit_per_category)
                .order_by(
                    ranked_product.category.asc(),
                    ranked_product.min_premium.asc().nullslast(),
                    ranked_product.id.asc(),
                )
            )
        ).all()

        # SQL 已按险种内顺序排好，这里只按调用方险种首次出现顺序重新分组
        grouped: dict[str, list[Product]] = {category: [] for category in ordered_categories}
        for product in rows:
            grouped[product.category].append(product)
        return [product for category in ordered_categories for product in grouped[category]]