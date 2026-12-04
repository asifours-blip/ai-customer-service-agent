"""D-023：售后资格闸门下沉 service 层，REST 与 Agent 共用。真实 PostgreSQL。

判定顺序（归属 → 幂等重放 → 重复检测 → 资格）的每条边界各有一例：
- 超窗口 / 未签收 → 422 NOT_ELIGIBLE（reason_code 随错误体返回）
- 售后类目无订单 → 422 VALIDATION_FAILED；OTHER 无订单仍可建单
- 已有同类进行中工单 → 409 DUPLICATE 先于资格（种子 T10002）
- 窗口过后幂等重放 → 返回原工单，不被资格闸门误伤
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models.base import utcnow
from app.models.order import Order
from app.models.ticket import Ticket
from app.services import tickets as ticket_service
from app.services.errors import IneligibleError
from tests.conftest import auth_headers

pytestmark = pytest.mark.integration


def _add_order(db, order_id: str, *, user_id: str = "U001", delivered_days_ago: int) -> None:
    with db() as s:
        s.add(
            Order(
                id=order_id,
                user_id=user_id,
                product_id="P001",
                status="DELIVERED",
                amount=Decimal("299.00"),
                delivered_at=utcnow() - timedelta(days=delivered_days_ago),
            )
        )
        s.commit()


def _ticket_count(db, order_id: str) -> int:
    with db() as s:
        return int(s.scalar(select(func.count()).select_from(Ticket).where(Ticket.order_id == order_id)) or 0)


def test_rest_refund_beyond_window_rejected(client, db) -> None:
    _add_order(db, "A90010", delivered_days_ago=20)
    resp = client.post(
        "/api/tickets",
        json={"order_id": "A90010", "category": "REFUND", "title": "超期退货"},
        headers=auth_headers(client, "demo_customer"),
    )
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["type"] == "NOT_ELIGIBLE"
    assert detail["reason_code"] == "BEYOND_RETURN_WINDOW"
    assert detail["details"]["allowed_days"] == 7
    assert _ticket_count(db, "A90010") == 0


def test_rest_exchange_beyond_window_rejected(client) -> None:
    # A20001 属 U002、签收 20 天：EXCHANGE 窗口 15 天已过，且无同类进行中工单
    resp = client.post(
        "/api/tickets",
        json={"order_id": "A20001", "category": "EXCHANGE", "title": "超期换货"},
        headers=auth_headers(client, "second_customer"),
    )
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["type"] == "NOT_ELIGIBLE"
    assert detail["reason_code"] == "BEYOND_EXCHANGE_WINDOW"


def test_rest_refund_on_undelivered_order_rejected(client) -> None:
    # A10003 仍 PENDING：状态不符 → ORDER_NOT_DELIVERED
    resp = client.post(
        "/api/tickets",
        json={"order_id": "A10003", "category": "REFUND", "title": "未签收退货"},
        headers=auth_headers(client, "demo_customer"),
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["reason_code"] == "ORDER_NOT_DELIVERED"


def test_rest_after_sales_without_order_rejected(client) -> None:
    resp = client.post(
        "/api/tickets",
        json={"category": "REFUND", "title": "无订单退款"},
        headers=auth_headers(client, "demo_customer"),
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["type"] == "VALIDATION_FAILED"


def test_rest_other_without_order_still_allowed(client) -> None:
    resp = client.post(
        "/api/tickets",
        json={"category": "OTHER", "title": "发票抬头修改"},
        headers=auth_headers(client, "demo_customer"),
    )
    assert resp.status_code == 201, resp.text


def test_rest_refund_within_window_created(client) -> None:
    # A10001 签收 3 天：7 天退货窗口内，且无同类进行中工单
    resp = client.post(
        "/api/tickets",
        json={"order_id": "A10001", "category": "REFUND", "title": "耳机退款"},
        headers=auth_headers(client, "demo_customer"),
    )
    assert resp.status_code == 201, resp.text


def test_duplicate_precedes_eligibility(client) -> None:
    # 种子 T10002：U002/A20001/REFUND/PROCESSING。A20001 虽已超退货窗口，
    # 重复检测先于资格 → 409 DUPLICATE，而非 422 NOT_ELIGIBLE
    resp = client.post(
        "/api/tickets",
        json={"order_id": "A20001", "category": "REFUND", "title": "重复退款"},
        headers=auth_headers(client, "second_customer"),
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["type"] == "DUPLICATE"


def test_replay_after_window_returns_original(client, db) -> None:
    _add_order(db, "A90011", delivered_days_ago=6)
    h = auth_headers(client, "demo_customer")
    payload = {
        "order_id": "A90011",
        "category": "REFUND",
        "title": "窗口内退款",
        "idempotency_key": "gate-replay-0001",
    }
    first = client.post("/api/tickets", json=payload, headers=h)
    assert first.status_code == 201, first.text

    # 把签收时间推到窗口外：同 key 同内容重放必须返回原工单，资格闸门不拦重放
    with db() as s:
        order = s.get(Order, "A90011")
        assert order is not None
        order.delivered_at = utcnow() - timedelta(days=30)
        s.commit()

    replay = client.post("/api/tickets", json=payload, headers=h)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert _ticket_count(db, "A90011") == 1


def test_service_repair_on_shipped_order_rejected(db) -> None:
    # A10002 仍 SHIPPED：service 层直接调用同样被闸门拦下（Agent 工具路径共用）
    with db() as s, pytest.raises(IneligibleError) as exc_info:
        ticket_service.create_ticket(
            s, user_id="U001", category="REPAIR", title="表带断裂", order_id="A10002"
        )
    assert exc_info.value.code == "NOT_ELIGIBLE"
    assert exc_info.value.reason_code == "ORDER_NOT_DELIVERED"
