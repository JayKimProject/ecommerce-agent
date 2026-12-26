"""Regression tests for seeding, promotions, orders and refunds — no API calls."""
import asyncio
import json

import pytest

from ecommerce_agent.agents import (
    AnalyticsAgent,
    CatalogAgent,
    CustomerServiceAgent,
    MarketingAgent,
    OrderAgent,
)
from ecommerce_agent.database import get_connection, init_db


@pytest.fixture
def db_path(tmp_path):
    return init_db(tmp_path / "test.db")


def call(agent_cls, db_path, tool, **args):
    agent = agent_cls(db_path, "test-key")
    return json.loads(asyncio.run(agent.call_tool(tool, args)))


def scalar(db_path, sql, params=()):
    conn = get_connection(db_path)
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def execute(db_path, sql, params=()):
    conn = get_connection(db_path)
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def stock(db_path, product_id):
    return scalar(db_path, "SELECT quantity FROM inventory WHERE product_id = ?", (product_id,))


def order(db_path, *lines, customer_id="CUST001"):
    items = [{"product_id": p, "quantity": q} for p, q in lines]
    return call(OrderAgent, db_path, "create_order", customer_id=customer_id, items=items)


# ── Seeding ────────────────────────────────────────────────────────────────

def test_restart_does_not_change_revenue(db_path):
    before = call(AnalyticsAgent, db_path, "sales_summary")
    init_db(db_path)
    init_db(db_path)
    assert call(AnalyticsAgent, db_path, "sales_summary") == before


def test_restart_keeps_user_changes(db_path):
    placed = order(db_path, ("PROD003", 2))
    call(MarketingAgent, db_path, "deactivate_promotion", promotion_id=1)
    init_db(db_path)
    assert stock(db_path, "PROD003") == 18
    assert call(OrderAgent, db_path, "get_order", order_id=placed["order_id"])["total"] == placed["total"]
    assert scalar(db_path, "SELECT is_active FROM promotions WHERE id = 1") == 0


def test_databases_damaged_by_old_versions_are_repaired(db_path):
    clean = call(AnalyticsAgent, db_path, "sales_summary")
    execute(db_path, "INSERT INTO order_items(order_id,product_id,quantity,price) "
                     "SELECT order_id,product_id,quantity,price FROM order_items")
    execute(db_path, "UPDATE promotions SET start_date = start_date || ' %', end_date = end_date || ' %'")
    init_db(db_path)
    assert call(AnalyticsAgent, db_path, "sales_summary") == clean
    assert len(call(CatalogAgent, db_path, "get_active_promotions")) == 2


# ── Promotions ─────────────────────────────────────────────────────────────

def test_catalog_and_marketing_see_the_same_promotions(db_path):
    catalog = call(CatalogAgent, db_path, "get_active_promotions")
    assert {p["name"] for p in catalog} == {"Summer Electronics Sale", "Book Lovers Week"}
    assert call(MarketingAgent, db_path, "get_active_promotions") == catalog


@pytest.mark.parametrize("product_id, charged", [
    ("PROD001", 637.49),  # 749.99 less 15%
    ("PROD002", 509.99),  # 599.99 less 15%
    ("PROD003", 295.80),  # 348.00 less 15%
    ("PROD006", 130.00),  # clothing promotion is inactive
])
def test_active_discount_is_charged(db_path, product_id, charged):
    placed = order(db_path, (product_id, 1))
    assert placed["total"] == charged
    assert call(OrderAgent, db_path, "get_order", order_id=placed["order_id"])["total"] == charged


def test_best_discount_wins_and_does_not_stack(db_path):
    call(MarketingAgent, db_path, "create_promotion", name="Flash", description="",
         discount_percent=50, category_id="CAT001", days_active=1)
    placed = order(db_path, ("PROD003", 1))
    assert placed["total"] == 174.00
    assert placed["items"][0]["discount_percent"] == 50


@pytest.mark.parametrize("start, end", [("2000-01-01", "2000-01-02"), ("2999-01-01", "2999-01-02")])
def test_expired_and_future_promotions_are_not_charged(db_path, start, end):
    execute(db_path, "UPDATE promotions SET start_date = ?, end_date = ?", (start, end))
    assert order(db_path, ("PROD003", 1))["total"] == 348.00


@pytest.mark.parametrize("percent", [-10, 0, 100, 150])
def test_impossible_discounts_are_rejected(db_path, percent):
    result = call(MarketingAgent, db_path, "create_promotion", name="Bad", description="",
                  discount_percent=percent, category_id="CAT001", days_active=1)
    assert "error" in result
    assert scalar(db_path, "SELECT COUNT(*) FROM promotions") == 3


# ── Orders ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("quantity", [-5, 0, 0.5, "2", True, None])
def test_invalid_quantity_is_rejected(db_path, quantity):
    assert "error" in order(db_path, ("PROD003", quantity))
    assert stock(db_path, "PROD003") == 20
    assert scalar(db_path, "SELECT COUNT(*) FROM orders") == 10


def test_empty_order_is_rejected(db_path):
    assert "error" in order(db_path)
    assert scalar(db_path, "SELECT COUNT(*) FROM orders") == 10


def test_repeated_lines_cannot_oversell(db_path):
    assert "error" in order(db_path, ("PROD001", 4), ("PROD001", 4))
    assert stock(db_path, "PROD001") == 5


def test_repeated_lines_are_merged(db_path):
    placed = order(db_path, ("PROD001", 2), ("PROD001", 3))
    assert [i["quantity"] for i in placed["items"]] == [5]
    assert stock(db_path, "PROD001") == 0


# ── Refunds ────────────────────────────────────────────────────────────────

def refund(db_path, order_id, amount):
    return call(CustomerServiceAgent, db_path, "issue_refund",
                order_id=order_id, amount=amount, reason="test")


@pytest.mark.parametrize("order_id, amount", [
    ("NOPE", 10), ("ORD001", 1098), ("ORD001", -5), ("ORD001", 0),
    ("ORD001", 0.001), ("ORD001", float("nan")), ("ORD001", "10"), ("ORD006", 10),
])
def test_invalid_refund_is_rejected(db_path, order_id, amount):
    assert "error" in refund(db_path, order_id, amount)
    assert scalar(db_path, "SELECT COUNT(*) FROM refunds") == 0


def test_refunds_are_recorded_and_capped_at_the_amount_paid(db_path):
    first = refund(db_path, "ORD001", 1000)  # paid 1097.99
    second = refund(db_path, "ORD001", 97.99)
    assert first["status"] == second["status"] == "approved"
    assert first["confirmation"] != second["confirmation"]
    assert "error" in refund(db_path, "ORD001", 0.01)
    assert scalar(db_path, "SELECT ROUND(SUM(amount), 2) FROM refunds") == 1097.99


def test_cancelling_refunds_only_what_is_left(db_path):
    refund(db_path, "ORD010", 10)  # paid 29.97
    cancelled = call(OrderAgent, db_path, "cancel_order", order_id="ORD010", reason="test")
    assert cancelled["refund_amount"] == 19.97
    assert "error" in refund(db_path, "ORD010", 1)
    assert stock(db_path, "PROD012") == 78


# ── API ────────────────────────────────────────────────────────────────────

def test_api_matches_the_agents(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from ecommerce_agent.api import app

    db_path = init_db(tmp_path / "api.db")
    monkeypatch.setenv("ECOMMERCE_DB", str(db_path))
    with TestClient(app) as client:  # startup runs init_db a second time
        assert client.get("/promotions").json() == call(CatalogAgent, db_path, "get_active_promotions")
        summary = client.get("/analytics/dashboard").json()["summary"]
        assert summary["total_revenue"] == call(AnalyticsAgent, db_path, "sales_summary")["total_revenue"]
