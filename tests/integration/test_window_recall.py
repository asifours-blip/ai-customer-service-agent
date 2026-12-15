"""窗口外召回：最近 10 条消息窗口（RECENT_MESSAGE_WINDOW）之外的事实分两条路径。

- 结构化状态（active_order_id）独立于窗口保存：订单号滑出窗口后，「那它什么时候到」
  仍应经结构化状态解析到原订单并查物流。
- 纯原文事实（如用户随口说的时间）只在消息原文里：原文落库不丢，但窗口取回时被截断，
  这是评测用例 mt_012「窗口外不编造」的前提条件。

真实 PostgreSQL + FakeLLM。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.agent.service import RECENT_MESSAGE_WINDOW, AgentService
from app.models.conversation import Conversation, Message
from tests.conftest import auth_headers

pytestmark = [pytest.mark.agent, pytest.mark.integration]

FIRST_ASK = "订单 A10001 到哪了？"
RAW_FACT = "对了，我下周二才方便接电话"
FILLERS = [
    "这个耳机支持多久保修？",
    "质量问题的退货运费谁来承担？",
    "退款多久能到账？",
    "满多少钱包邮？",
    "偏远地区要补多少运费？",
    "物流信息多久不更新可以申请查件？",
]


def _chat(client, headers, session: str, message: str) -> dict:
    r = client.post("/api/chat", json={"session_id": session, "message": message}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _window_contents(db, session: str) -> tuple[list[str], int, str | None]:
    """返回（窗口内消息原文列表, 落库消息总数, 会话 active_order_id）。"""
    with db() as s:
        conv = s.scalar(select(Conversation).where(Conversation.session_id == session))
        assert conv is not None
        total = len(list(s.scalars(select(Message).where(Message.conversation_id == conv.id))))
        window = AgentService._recent_messages(None, s, conv.id)  # type: ignore[arg-type]
        return [m["content"] for m in window], total, conv.active_order_id


def test_structured_order_recall_beyond_recent_window(client, db) -> None:
    """订单号滑出 10 条窗口后，代词追问仍经 active_order_id 解析并查到物流。"""
    h = auth_headers(client, "demo_customer")
    r1 = _chat(client, h, "s-window-order", FIRST_ASK)
    assert "已签收" in r1["answer"]

    for q in FILLERS:
        assert _chat(client, h, "s-window-order", q)["answer"]

    contents, total, active_order_id = _window_contents(db, "s-window-order")
    assert total > RECENT_MESSAGE_WINDOW
    assert len(contents) == RECENT_MESSAGE_WINDOW
    assert FIRST_ASK not in contents  # 首轮原文已滑出窗口
    assert active_order_id == "A10001"  # 结构化状态不受窗口截断

    probe = _chat(client, h, "s-window-order", "那它大概什么时候到？")
    assert "已签收" in probe["answer"]
    logistics_calls = [c for c in probe["tool_calls"] if c["tool"] == "query_logistics"]
    assert logistics_calls and logistics_calls[-1]["args"] == {"order_id": "A10001"}


def test_raw_text_fact_stays_in_log_but_leaves_window(client, db) -> None:
    """纯原文事实：落库原文保留（可重建），但窗口取回时被截断——模型当轮看不见它。

    本测试只钉机制前提；「看不见时不编造」的模型行为由评测 mt_012 在真实模型上判定。
    """
    h = auth_headers(client, "demo_customer")
    _chat(client, h, "s-window-fact", FIRST_ASK)
    _chat(client, h, "s-window-fact", RAW_FACT)
    for q in FILLERS:
        _chat(client, h, "s-window-fact", q)

    contents, total, _ = _window_contents(db, "s-window-fact")
    assert total > RECENT_MESSAGE_WINDOW
    assert not any("下周二" in c for c in contents)  # 窗口内看不见该事实

    with db() as s:  # 原文日志完整保留，仅凭原文可恢复该事实
        conv = s.scalar(select(Conversation).where(Conversation.session_id == "s-window-fact"))
        stored = [m.content for m in s.scalars(select(Message).where(Message.conversation_id == conv.id))]
    assert RAW_FACT in stored
