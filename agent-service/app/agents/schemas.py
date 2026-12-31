from dataclasses import dataclass
from typing import Literal

from langgraph.graph import MessagesState
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 路由意图常量
Intent = Literal[
    "chitchat",
    "recommendation_plan",
    "claim",
    "human_handoff",
    "fallback",
]


class RouteResult(BaseModel):
    """意图识别结果"""

    intent: Intent = Field(description="本轮消息应该进入的工作流")
    reason: str = Field(description="判断该意图的理由")


class InsuranceAgentState(MessagesState):
    """保险顾问主Graph状态"""

    previous_workflow: Intent
    active_workflow: Intent
    # 本轮已执行的动作（如理赔查询），由节点写入、route 节点每轮清零，
    # ChatService 从顶层 values 快照取出后随执行轨迹下发
    trace_actions: list[str]


@dataclass
class AgentContext:
    """图运行期上下文：只由服务端在已校验登录的请求链路上注入。

    身份与数据库会话工厂不经模型传参，节点据此拒绝消息中的他人标识；
    节点用工厂按需开短会话并立即释放，测试接缝的回滚约定可传导到节点。
    """

    user_id: int
    session_factory: async_sessionmaker[AsyncSession]