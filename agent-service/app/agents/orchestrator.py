import re
from collections.abc import Sequence
from datetime import datetime, timezone
from uuid import uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.config import get_config
from langgraph.constants import START, END
from langgraph.graph import StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command

from .schemas import AgentContext, InsuranceAgentState, Intent
from .intent_router import router
from .chitchat import init_chitchat_agent
from .insurance_advisor import init_insurance_advisor
from app.core.logging import get_logger
from app.modules.claims.models import Claim
from app.modules.claims.repository import ClaimRepository
from app.modules.handoff.repository import HandoffTicketRepository

logger = get_logger(__name__)

# 1.定义节点

# 1.1.意图识别节点
def route_node(state: InsuranceAgentState) -> Command[Intent]:
    # 获取上一轮的路由结果
    previous_workflow = state.get("active_workflow", "")
    # 获取用户本轮的提问问题
    messages = state['messages']
    # 准备上下文
    previous_ai_message = find_previous_ai_message(messages)
    context = f"上一轮工作流：{previous_workflow} \n 上一轮AI回复的信息：{previous_ai_message}"

    # 调用路由工具，完成意图识别
    result = router.route(messages[-1].text, context)

    if isinstance(result, str):
        # 当前识别出的是寒暄，直接返回固定回复结果
        return Command(
            update={
                "active_workflow": "chitchat",
                "previous_workflow": previous_workflow,
                # 每轮从空动作集起步，避免上一轮的查询动作残留进本轮轨迹
                "trace_actions": [],
                "messages": [AIMessage(content=result)]
            },
            goto=END
        )

    return Command(
        update={
            "active_workflow": result.intent,
            "previous_workflow": previous_workflow,
            "trace_actions": []
        },
        goto=result.intent
    )

def find_previous_ai_message(messages: list[BaseMessage]) -> str:
    """查找本轮用户消息之前最近一条可展示的AI回复"""

    for message in reversed(messages[:-1]):
        # 跳过非AIMessage
        if not isinstance(message, AIMessage):
            continue
        # 跳过工具消息
        if message.tool_calls:
            continue
        # 如果是正常AIMessage，直接返回
        if message.text:
            return message.text
    # 如果是空消息
    return ""

# 1.2.保险方案推荐咨询节点
# def recommendation_node(state: InsuranceAgentState):
#     return {"messages": [AIMessage("保险方案推荐功能尚未完成~")]}

# 1.3.理赔咨询节点
# 展示用中文名，取值与 claims 表的 CHECK 约束一致；映射不到时原样显示，不编造
CLAIM_TYPE_LABELS = {
    "medical": "医疗险",
    "accident": "意外险",
    "critical_illness": "重疾险",
    "life": "寿险",
}
CLAIM_STATUS_LABELS = {
    "submitted": "已提交",
    "reviewing": "审核中",
    "approved": "已通过",
    "rejected": "已拒赔",
    "paid": "已赔付",
}


async def claim_node(
    state: InsuranceAgentState,
    runtime: Runtime[AgentContext],
):
    """理赔咨询：只按运行期上下文注入的登录身份查本人理赔案件。

    不解析消息内容取身份，消息里出现他人保单号/手机号也不会查到他人数据。
    """
    ctx = runtime.context
    if ctx is None or ctx.user_id is None:
        # 上下文缺失说明调用链异常，引导重新登录，不暴露内部细节
        return {"messages": [AIMessage("登录状态已失效，请重新登录后再查询理赔进度。")]}

    try:
        # 短会话只读查询本人理赔记录，查询结束立即归还连接
        async with ctx.session_factory() as session:
            claims = await ClaimRepository(session).list_by_user(ctx.user_id)
    except Exception:
        # 查询故障对用户只给友好提示（堆栈进日志），不让异常打断SSE流
        logger.exception("理赔查询失败，user_id=%s", ctx.user_id)
        return {
            "messages": [AIMessage("理赔查询暂时不可用，请稍后再试。")],
            "trace_actions": ["查询本人理赔记录（失败）"],
        }

    action = f"查询本人理赔记录（{len(claims)}笔）"
    if not claims:
        return {
            "messages": [AIMessage(
                "未查到你的理赔记录。如果你还没有提交理赔申请，"
                "可以告诉我出险情况，我来介绍申请流程；也可以转人工协助。"
            )],
            "trace_actions": [action],
        }

    return {
        "messages": [AIMessage(_format_claims_message(claims))],
        "trace_actions": [action],
    }


def _format_claims_message(claims: Sequence[Claim]) -> str:
    """把本人理赔记录渲染为按提交时间从新到旧的中文列表。"""
    lines = [f"已查到你的 {len(claims)} 笔理赔申请，按提交时间从新到旧："]
    for index, claim in enumerate(claims, start=1):
        amount = f"{claim.amount:.2f} 元" if claim.amount is not None else "暂未录入"
        claim_number = f"，案件号：{claim.claim_number}" if claim.claim_number else ""
        lines.append(
            f"{index}. {CLAIM_TYPE_LABELS.get(claim.claim_type, claim.claim_type)}理赔，"
            f"状态：{CLAIM_STATUS_LABELS.get(claim.status, claim.status)}，"
            f"金额：{amount}{claim_number}，"
            f"提交时间：{claim.submitted_at:%Y-%m-%d %H:%M}，"
            f"更新时间：{claim.updated_at:%Y-%m-%d %H:%M}"
        )
    lines.append("以上仅限本人名下的理赔记录，他人案件需由本人登录后查询。")
    return "\n".join(lines)

# 1.4.闲聊节点
# def chitchat_node(state: InsuranceAgentState):
#     return {"messages": [AIMessage("哈哈，欢迎你来到安心保商城，今天聊点啥~")]}

# 1.5.人工
# 工单状态展示用中文名，与 handoff_tickets 的 CHECK 约束取值一致
TICKET_STATUS_LABELS = {
    "pending": "待受理",
    "processing": "处理中",
    "closed": "已关闭",
}

# 诉求摘要保留的最大字符数，坐席列表一屏可读
TICKET_SUMMARY_MAX_CHARS = 120


def build_request_summary(messages: list[BaseMessage]) -> str:
    """把本轮用户问题压成单行诉求摘要（去换行折叠空白、截断），取不到时给占位说明"""

    for message in reversed(messages):
        if isinstance(message, HumanMessage) and message.text and message.text.strip():
            summary = re.sub(r"\s+", " ", message.text).strip()
            if len(summary) > TICKET_SUMMARY_MAX_CHARS:
                return summary[:TICKET_SUMMARY_MAX_CHARS] + "……"
            return summary
    return "（未能提取本轮诉求，请查看会话记录）"


def generate_ticket_no() -> str:
    """受理编号：HT-日期-8位随机十六进制，随机段取自 uuid4（非密码用途，仅防撞号）"""

    return f"HT-{datetime.now(timezone.utc):%Y%m%d}-{uuid4().hex[:8].upper()}"


async def human_handoff_node(
    state: InsuranceAgentState,
    runtime: Runtime[AgentContext],
):
    """转人工：创建真实工单落库，回复受理编号与状态。

    用户标识只取运行期上下文注入的已校验身份，不从消息解析；
    所属会话取运行时 config 的 thread_id（ChatService 注入的会话id）。
    """
    ctx = runtime.context
    if ctx is None or ctx.user_id is None:
        # 上下文缺失说明调用链异常，引导重新登录，不建单、不暴露内部细节
        return {"messages": [AIMessage("登录状态已失效，请重新登录后再转人工。")]}

    thread_id = str((get_config() or {}).get("configurable", {}).get("thread_id", ""))
    ticket_no = generate_ticket_no()

    try:
        # 短事务内建单并显式提交；失败由 session.begin() 自动回滚，
        # 测试接缝的外层事务会把这次提交降级为 SAVEPOINT，回滚约定不受影响
        async with ctx.session_factory() as session, session.begin():
            ticket = await HandoffTicketRepository(session).create(
                ticket_no=ticket_no,
                user_id=ctx.user_id,
                thread_id=thread_id,
                summary=build_request_summary(state["messages"]),
            )
    except Exception:
        # 建单故障对用户只给友好提示（堆栈进日志），不让异常打断SSE流
        logger.exception("人工工单创建失败，user_id=%s", ctx.user_id)
        return {
            "messages": [AIMessage("人工工单创建暂时不可用，请稍后再试或重新进入会话。")],
            "trace_actions": ["创建人工工单（失败）"],
        }

    return {
        "messages": [AIMessage(
            f"已为你创建人工工单，受理编号 {ticket.ticket_no}，"
            f"当前状态：{TICKET_STATUS_LABELS.get(ticket.status, ticket.status)}。"
            "人工坐席会尽快跟进，请留意本会话的消息。"
        )],
        "trace_actions": [f"创建人工工单（{ticket.ticket_no}）"],
    }

# 1.6.fallback
def fallback_node(state: InsuranceAgentState):
    return {"messages": [AIMessage("无法识别您的意图，请再说一遍~~")]}

# 2.创建Graph，用Edge连接Node
async def init_insurance_agent(checkpointer):
    # 建造器：声明运行期上下文类型，ChatService 注入已校验身份与事务 session
    builder = StateGraph(InsuranceAgentState, context_schema=AgentContext)

    # 添加节点
    builder.add_node("route", route_node)
    builder.add_node("recommendation_plan",await init_insurance_advisor())
    builder.add_node("chitchat", init_chitchat_agent())
    builder.add_node("claim", claim_node)
    builder.add_node("human_handoff", human_handoff_node)
    builder.add_node("fallback", fallback_node)

    # 添加Edge，连Node
    builder.add_edge(START, "route")
    builder.add_edge("recommendation_plan", END)
    builder.add_edge("claim", END)
    builder.add_edge("human_handoff", END)
    builder.add_edge("fallback", END)
    builder.add_edge("chitchat", END)

    # 编译Graph
    return builder.compile(checkpointer=checkpointer)