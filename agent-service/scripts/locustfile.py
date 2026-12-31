"""Locust 压测场景：产品目录、候选产品、会话列表与会话增删改。

不调用 /api/v1/chat，不依赖真实大模型；会话创建后立即重命名并删除，
避免长时间压测导致数据无限膨胀。运行方式见 scripts/README.md。
"""
import os
import random
import uuid

from locust import HttpUser, between, task

BENCH_USER_ID = os.environ.get("BENCH_USER_ID", "1")
HEADERS = {"x-user-id": BENCH_USER_ID}
CATEGORIES = ("critical_illness", "medical", "life", "accident")


def build_candidate_params(*categories: str, premium_min: str = "1000", limit_per_category: int = 3):
    """按 Locust 参数格式构造重复 categories 与保费上限、每类条数。"""
    params = [("categories", category) for category in categories]
    params.append(("premium_min", premium_min))
    params.append(("limit_per_category", str(limit_per_category)))
    return params


class ProductAndThreadUser(HttpUser):
    """演示用户视角的读写混合场景，读请求权重占主导。"""

    wait_time = between(0.1, 0.4)

    @task(3)
    def list_products_all(self):
        self.client.get("/api/v1/products", name="GET /api/v1/products")

    @task(2)
    def list_products_by_category(self):
        category = random.choice(CATEGORIES)
        self.client.get(
            "/api/v1/products",
            params={"category": category},
            name="GET /api/v1/products?category=...",
        )

    @task(3)
    def list_candidates(self):
        picked = random.sample(CATEGORIES, k=2)
        self.client.get(
            "/api/v1/products/candidates",
            params=build_candidate_params(*picked),
            name="GET /api/v1/products/candidates",
        )

    @task(8)
    def list_threads(self):
        self.client.get(
            "/api/v1/chat-threads",
            headers=HEADERS,
            name="GET /api/v1/chat-threads",
        )

    @task(1)
    def create_rename_delete_thread(self):
        title = f"[locust] {uuid.uuid4().hex[:8]}"
        response = self.client.post(
            "/api/v1/chat-threads",
            json={"title": title},
            headers=HEADERS,
            name="POST /api/v1/chat-threads",
        )
        if response.status_code != 200:
            return
        thread_id = response.json()["id"]
        try:
            self.client.patch(
                f"/api/v1/chat-threads/{thread_id}",
                json={"title": title + "-renamed"},
                headers=HEADERS,
                name="PATCH /api/v1/chat-threads/{id}",
            )
        finally:
            self.client.delete(
                f"/api/v1/chat-threads/{thread_id}",
                headers=HEADERS,
                name="DELETE /api/v1/chat-threads/{id}",
            )
