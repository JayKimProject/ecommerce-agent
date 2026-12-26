"""Tests for cart checkout (POST /orders) — no API key and no real API calls."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from ecommerce_agent import api
from ecommerce_agent.agents import OrderAgent
from ecommerce_agent.database import get_connection, init_db

KEY = "a" * 32


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = init_db(tmp_path / "cart.db")
    monkeypatch.setenv("ECOMMERCE_DB", str(path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return path


@pytest.fixture
def client(db_path):
    with TestClient(api.app) as client:
        yield client


def body(total, *lines, customer_id="CUST002"):
    return {"customer_id": customer_id, "expected_total": total,
            "items": [{"product_id": p, "quantity": q} for p, q in lines]}


def post(client, order, key=KEY):
    return client.post("/orders", json=order, headers={"Idempotency-Key": key})


def query(db_path, sql):
    conn = get_connection(db_path)
    try:
        rows = conn.execute(sql).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def dump(db_path):
    conn = get_connection(db_path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def order_count(db_path):
    return query(db_path, "SELECT COUNT(*) FROM orders")[0][0]


def stock(db_path, product_id):
    return query(db_path, f"SELECT quantity FROM inventory WHERE product_id = '{product_id}'")[0][0]


# ── Prices ─────────────────────────────────────────────────────────────────

def test_price_charged_is_the_price_shown(client, db_path):
    query(db_path, "UPDATE products SET price = 10.10 WHERE id = 'PROD009'")
    query(db_path, "INSERT INTO promotions(name,discount_percent,start_date,end_date,is_active) "
                   "VALUES ('Everything', 17.5, date('now'), date('now'), 1)")
    shown = [p for p in client.get("/products").json() if p["stock"] >= 3]
    cents = sum(round(p["sale_price"] * 100) * 3 for p in shown)  # the page's own sum
    reply = post(client, body(cents / 100, *[(p["id"], 3) for p in shown]))
    assert reply.status_code == 200
    order = reply.json()
    assert order["total"] == cents / 100
    assert {i["product_id"]: i["unit_price"] for i in order["items"]} == {p["id"]: p["sale_price"] for p in shown}
    assert client.get(f"/orders/{order['order_id']}").json()["total"] == order["total"]


@pytest.mark.parametrize("change", [
    "UPDATE products SET price = 400 WHERE id = 'PROD003'",
    "UPDATE promotions SET is_active = 0",
])
def test_changed_total_is_rejected_and_writes_nothing(client, db_path, change):
    query(db_path, change)
    before = dump(db_path)
    reply = post(client, body(295.80, ("PROD003", 1)))
    assert reply.status_code == 409
    assert "not $295.80. Nothing was ordered" in reply.json()["detail"]
    assert dump(db_path) == before
    # The same attempt can go through once the customer has seen the new total
    total = {p["id"]: p["sale_price"] for p in client.get("/products").json()}["PROD003"]
    assert post(client, body(total, ("PROD003", 1))).json()["total"] == total


# ── Repeated requests ──────────────────────────────────────────────────────

def test_retry_returns_the_first_order(client, db_path):
    order = body(1299.98, ("PROD014", 2))
    first = post(client, order)
    assert stock(db_path, "PROD014") == 0
    query(db_path, "UPDATE products SET price = 1 WHERE id = 'PROD014'")  # neither stock nor price matters now
    again = post(client, order)
    assert first.status_code == again.status_code == 200
    assert again.json() == first.json()
    assert order_count(db_path) == 11


@pytest.mark.parametrize("other", [
    body(260, ("PROD006", 2)), body(130, ("PROD006", 1), customer_id="CUST003"), body(131, ("PROD006", 1)),
])
def test_same_key_with_another_order_is_rejected(client, db_path, other):
    first = post(client, body(130, ("PROD006", 1))).json()
    before = dump(db_path)
    reply = post(client, other)
    assert reply.status_code == 409
    assert first["order_id"] in reply.json()["detail"]
    assert dump(db_path) == before


def test_simultaneous_requests_with_one_key_create_one_order(client, db_path):
    order = body(130, ("PROD006", 1))
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: post(client, order), range(8)))
    assert [r.status_code for r in replies] == [200] * 8
    assert len({r.json()["order_id"] for r in replies}) == 1
    assert order_count(db_path) == 11
    assert stock(db_path, "PROD006") == 29


def test_simultaneous_orders_cannot_oversell(client, db_path):
    order = body(649.99, ("PROD014", 1))
    with ThreadPoolExecutor(6) as pool:
        replies = list(pool.map(lambda n: post(client, order, key=f"{n}" * 32), range(6)))
    assert sorted(r.status_code for r in replies) == [200, 200, 409, 409, 409, 409]
    assert stock(db_path, "PROD014") == 0


# ── Validation ─────────────────────────────────────────────────────────────

LINE = {"product_id": "PROD006", "quantity": 1}


@pytest.mark.parametrize("change, status", [
    ({"customer_id": "CUST999"}, 404),
    ({"items": [{**LINE, "product_id": "PROD999"}]}, 404),
    ({"items": [{**LINE, "quantity": 31}]}, 409),
    ({"items": [{**LINE, "quantity": 16}, {**LINE, "quantity": 16}]}, 409),
    ({"items": []}, 422),
    ({"items": [LINE] * (api.MAX_ORDER_LINES + 1)}, 422),
    *[({"items": [{**LINE, "quantity": q}]}, 422) for q in (0, -1, 1.5, 1.0, "1", True, None, api.MAX_LINE_QUANTITY + 1)],
    ({"items": [{**LINE, "price": 0.01}]}, 422),
    ({"customer_id": ""}, 422),
    ({"customer_id": "x" * 65}, 422),
    *[({"expected_total": t}, 422) for t in (None, -1, 129.999, "abc")],
])
def test_bad_orders_are_rejected_and_write_nothing(client, db_path, change, status):
    before = dump(db_path)
    assert post(client, {**body(130, ("PROD006", 1)), **change}).status_code == status
    assert dump(db_path) == before


@pytest.mark.parametrize("content", [
    "", "{", json.dumps(body(float("nan"), ("PROD006", 1))), json.dumps(body(130, ("PROD006", float("inf")))),
    json.dumps(body(130, ("PROD006", 1), customer_id="\ud800")),
])
def test_broken_json_is_a_client_error(client, db_path, content):
    reply = client.post("/orders", content=content,
                        headers={"Content-Type": "application/json", "Idempotency-Key": KEY})
    assert reply.status_code == 422
    assert order_count(db_path) == 10


@pytest.mark.parametrize("headers", [{}, {"Idempotency-Key": "short"}, {"Idempotency-Key": "x" * 65}])
def test_a_usable_key_is_required(client, headers):
    assert client.post("/orders", json=body(130, ("PROD006", 1)), headers=headers).status_code == 422


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
def test_only_json_is_accepted(client, db_path, content_type):
    headers = {"Idempotency-Key": KEY, **({"Content-Type": content_type} if content_type else {})}
    reply = client.post("/orders", content=json.dumps(body(130, ("PROD006", 1))), headers=headers)
    assert reply.status_code == 415
    assert order_count(db_path) == 10


def test_reply_does_not_identify_the_customer(client):
    text = post(client, body(130, ("PROD006", 1))).text
    for private in ("Bob", "bob@example.com", "Oak Ave", "Address"):
        assert private not in text


# ── Shared with the order agent ────────────────────────────────────────────

def agent_order(db_path, *lines, customer_id="CUST001"):
    items = [{"product_id": p, "quantity": q} for p, q in lines]
    return json.loads(asyncio.run(OrderAgent(db_path, "test-key").call_tool(
        "create_order", {"customer_id": customer_id, "items": items})))


def test_agent_reply_is_unchanged(db_path):
    placed = agent_order(db_path, ("PROD003", 2))
    order_id = placed.pop("order_id")
    assert list(placed.items()) == [
        ("customer", "Alice Johnson"), ("total", 591.60), ("status", "processing"), ("eta", "3–5 business days"),
        ("items", [{"product_id": "PROD003", "quantity": 2, "list_price": 348.0, "discount_percent": 15.0,
                    "unit_price": 295.80, "subtotal": 591.60}]),
    ]
    saved = query(db_path, f"SELECT customer_id, shipping_address FROM orders WHERE id = '{order_id}'")[0]
    assert tuple(saved) == ("CUST001", "Address of Alice Johnson")
    assert stock(db_path, "PROD003") == 18


@pytest.mark.parametrize("lines, customer_id, error", [
    ([("PROD006", 1)], "NOPE", "Customer NOPE not found"),
    ([("NOPE", 1)], "CUST001", "Product NOPE not found"),
    ([("PROD014", 3)], "CUST001", "Insufficient stock for Dyson V15 Detect (requested 3, available 2)"),
    ([("PROD006", 0)], "CUST001", "Quantity for PROD006 must be a whole number of at least 1"),
    ([], "CUST001", "An order needs at least one item"),
])
def test_agent_errors_are_unchanged(db_path, lines, customer_id, error):
    before = dump(db_path)
    assert agent_order(db_path, *lines, customer_id=customer_id) == {"error": error}
    assert dump(db_path) == before


# ── Existing databases ─────────────────────────────────────────────────────

def test_existing_database_gains_the_table(db_path):
    placed = agent_order(db_path, ("PROD006", 1))
    query(db_path, "DROP TABLE order_requests")
    with TestClient(api.app) as client:  # startup runs init_db
        order = body(130, ("PROD006", 1))
        first = post(client, order)
        assert first.status_code == 200
        assert post(client, order).json() == first.json()
        assert client.get(f"/orders/{placed['order_id']}").status_code == 200
    assert order_count(db_path) == 12
    assert stock(db_path, "PROD006") == 28
