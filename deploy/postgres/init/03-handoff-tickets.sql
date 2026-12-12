CREATE TABLE IF NOT EXISTS handoff_tickets (
    id UUID PRIMARY KEY,
    ticket_no VARCHAR(40) NOT NULL UNIQUE,
    user_id BIGINT NOT NULL REFERENCES users(id),
    thread_id VARCHAR(120) NOT NULL,
    summary TEXT NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'pending',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_handoff_tickets_status CHECK (status IN ('pending', 'processing', 'closed'))
);

CREATE INDEX IF NOT EXISTS idx_handoff_tickets_user ON handoff_tickets(user_id);

COMMENT ON TABLE handoff_tickets IS '转人工真实工单，会话中命中转人工意图后由智能体创建';
COMMENT ON COLUMN handoff_tickets.id IS '工单主键';
COMMENT ON COLUMN handoff_tickets.ticket_no IS '对外展示的受理编号，如 HT-20261212-1A2B3C4D';
COMMENT ON COLUMN handoff_tickets.user_id IS '发起转人工的登录用户，取自服务端校验过的身份';
COMMENT ON COLUMN handoff_tickets.thread_id IS '所属会话，即 LangGraph thread_id';
COMMENT ON COLUMN handoff_tickets.summary IS '本轮用户诉求摘要，供人工坐席快速了解上下文';
COMMENT ON COLUMN handoff_tickets.status IS '工单状态：pending 待受理、processing 处理中、closed 已关闭';
COMMENT ON COLUMN handoff_tickets.created_at IS '建单时间';
COMMENT ON COLUMN handoff_tickets.updated_at IS '状态最后更新时间';
