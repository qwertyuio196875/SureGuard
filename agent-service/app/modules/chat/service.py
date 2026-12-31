from fastapi.sse import ServerSentEvent
from langchain.messages import HumanMessage
from langchain_core.messages import AIMessage
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.schemas import AgentContext
from app.infra.metrics import active_sse_streams
from app.modules.chat_thread.repository import ChatThreadRepository
from app.modules.chat_thread.exceptions import ChatThreadNotFound
from .schema import ChatRequest


class ChatService:

    def __init__(self, session: AsyncSession, agent: CompiledStateGraph):
        self.agent = agent
        # 保留请求事务session，经运行期上下文注入图节点（工单03：理赔查询）
        self.session = session
        self.repository = ChatThreadRepository(session)

    async def chat_stream(self, user_id: int, request: ChatRequest):
        """实现Agent流式对话的函数"""

        # 1.校验，判断当前thread_id是否属于当前用户
        chat_thread = await self.repository.required_owner(user_id, request.thread_id)
        if not chat_thread:
            # 指定会话不属于当前用户
            raise ChatThreadNotFound()

        # 2.组织消息
        _input = {"messages": [HumanMessage(request.message)]}

        # 3.组织config，实现会话记忆
        config = {"configurable": {"thread_id": request.thread_id}}

        # 身份与数据库session经图运行期上下文注入（工单03：理赔节点只认这个通道，
        # 不由模型从消息解析）；session与本服务同一事务，测试接缝的回滚约定传导到节点
        context = AgentContext(user_id=user_id, session=self.session)

        # 4.调用Agent：归属校验通过后才计入活跃流，正常结束/异常/客户端断开统一在 finally 回落
        active_sse_streams.inc()
        try:
            stream = await self.agent.astream_events(
                _input,
                config,
                version="v3",
                context=context,
            )

            # 5.返回结果
            # 本轮路由选定的工作流，从顶层 values 事件的图状态里提取
            active_workflow = ""
            # 本轮节点写入的执行动作（如理赔查询），同样取自顶层 values 快照
            trace_actions: list[str] = []
            async for event in stream:
                method = event['method']
                # 判断事件类型，可以是messages、interrupts等等
                if method == 'values':
                    # 顶层namespace为空，data是图的全量状态快照；子图（chitchat等）的
                    # values事件带namespace，其同名字段是子图内部状态，不能覆盖本轮路由结果
                    if not event['params'].get('namespace'):
                        snapshot = event['params'].get('data') or {}
                        active_workflow = snapshot.get('active_workflow') or active_workflow
                        # route 节点每轮清零，故按快照最新值覆盖（空也要覆盖），
                        # 不能用 or 保旧值，否则上一轮的查询动作会残留进本轮轨迹
                        if 'trace_actions' in snapshot:
                            trace_actions = snapshot['trace_actions'] or []
                elif method == 'messages':
                    data = event['params']['data'][0]
                    if isinstance(data, AIMessage):
                        yield ServerSentEvent(data=data.text, event="message")
                    elif data.get('delta') and data['delta'].get('text'):
                        yield ServerSentEvent(data=data['delta'].get('text'), event="message")

            # 6.执行轨迹：复用前端已支持的 additional_info 通道下发，不新增SSE事件类型。
            # 当前架构中意图与所走工作流同为 route 节点的 active_workflow，两个字段都保留，
            # 后续意图与工作流解耦（如理赔工单）时只需改这里的取值；
            # actions 是本轮节点写入状态的真实动作记录（如理赔查询），无动作时为空列表
            if active_workflow:
                yield ServerSentEvent(
                    data={
                        "type": "trace",
                        "intent": active_workflow,
                        "workflow": active_workflow,
                        "actions": trace_actions,
                    },
                    event="additional_info",
                )

            yield ServerSentEvent(data="END", event="done")
        finally:
            active_sse_streams.dec()
