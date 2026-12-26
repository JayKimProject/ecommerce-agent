"""Tests for the store web page and chat endpoint — no real API calls."""
import asyncio
import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from fastapi.testclient import TestClient

from ecommerce_agent import api
from ecommerce_agent.agents import OrderAgent
from ecommerce_agent.database import get_connection, init_db
from ecommerce_agent.orchestrator import Orchestrator


class FakeClaude:
    """Stands in for AsyncAnthropic: records each request and plays back a script."""

    def __init__(self, *script):
        self.script = list(script)
        self.requests = []
        self.messages = self

    async def create(self, **kwargs):
        self.requests.append([dict(m) for m in kwargs["messages"]])
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def says(text):
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


def asks(agent):
    block = SimpleNamespace(type="tool_use", id="t1", name=agent, input={"query": "q"})
    return SimpleNamespace(stop_reason="tool_use", content=[block])


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = init_db(tmp_path / "web.db")
    monkeypatch.setenv("ECOMMERCE_DB", str(path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(api, "_orchestrator", None)
    return path


@pytest.fixture
def client(db_path):
    with TestClient(api.app) as client:
        yield client


@pytest.fixture
def live(client, db_path, monkeypatch):
    """Switch the server to live mode with a scripted Claude."""
    def start(*script):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-test-key")
        orch = Orchestrator(db_path, "secret-test-key")
        orch._client = FakeClaude(*script)
        monkeypatch.setattr(api, "_orchestrator", orch)
        return orch
    return start


def dump(db_path):
    conn = get_connection(db_path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def execute(db_path, sql):
    conn = get_connection(db_path)
    conn.execute(sql)
    conn.commit()
    conn.close()


# ── Page and products ──────────────────────────────────────────────────────

def test_page_is_served_and_self_contained(client):
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert "innerHTML" not in page.text
    assert "https://" not in page.text


def test_sale_price_is_what_an_order_charges(client, db_path):
    # Add a store-wide offer and an awkward price to cover rounding and every category
    execute(db_path, "INSERT INTO promotions(name,discount_percent,start_date,end_date,is_active) "
                     "VALUES ('Everything', 17.5, date('now'), date('now'), 1)")
    execute(db_path, "UPDATE products SET price = 10.10 WHERE id = 'PROD009'")
    products = client.get("/products").json()
    assert len(products) == 16
    for product in products:
        placed = json.loads(asyncio.run(OrderAgent(db_path, "test-key").call_tool(
            "create_order", {"customer_id": "CUST001", "items": [{"product_id": product["id"], "quantity": 1}]})))
        assert product["sale_price"] == placed["total"]
        assert product["discount_percent"] == placed["items"][0]["discount_percent"]


def test_products_keep_old_fields_and_report_stock_and_offer(client, db_path):
    execute(db_path, "UPDATE inventory SET quantity = 0 WHERE product_id = 'PROD012'")
    products = {p["id"]: p for p in client.get("/products").json()}
    assert {"id", "name", "description", "price", "category", "stock"} <= products["PROD001"].keys()
    assert [products[p]["stock_status"] for p in ("PROD003", "PROD014", "PROD012")] == ["in_stock", "low", "out"]
    assert products["PROD003"]["price"] == 348.00
    assert products["PROD003"]["promotion"] == "Summer Electronics Sale"
    assert products["PROD006"]["promotion"] is None


# ── Live chat ──────────────────────────────────────────────────────────────

def test_history_reaches_the_model(client, live):
    orch = live(says("Ordered."))
    history = [{"role": "user", "content": "Buy one Dune?"}, {"role": "assistant", "content": "Shall I order it?"}]
    reply = client.post("/chat", json={"message": "yes", "history": history})
    assert reply.json() == {"response": "Ordered.", "agents_used": [], "sample": False}
    assert orch._client.requests == [[*history, {"role": "user", "content": "yes"}]]


def test_chat_without_history_still_works(client, live):
    orch = live(says("Hello"), says("Hello again"))
    assert client.post("/chat", json={"message": "hi"}).json()["response"] == "Hello"
    assert asyncio.run(orch.chat("hi")) == ("Hello again", [])
    assert orch._client.requests == [[{"role": "user", "content": "hi"}]] * 2


def test_agents_used_are_reported(client, live):
    orch = live(asks("catalog_agent"), says("Done"))
    orch._agents["catalog_agent"]._client = FakeClaude(says("Dune is $7.99"))
    reply = client.post("/chat", json={"message": "Dune?", "show_routing": True})
    assert reply.json()["agents_used"] == ["catalog_agent"]


def test_api_failure_is_an_error_not_a_sample(client, live):
    failure = anthropic.APIConnectionError(request=httpx.Request("POST", "http://test"))
    live(failure)
    reply = client.post("/chat", json={"message": "hi"})
    assert reply.status_code == 502
    assert "could not reach Claude" in reply.json()["detail"]
    assert "may already be done" not in reply.json()["detail"]

    orch = live(asks("order_agent"), failure)
    orch._agents["order_agent"]._client = FakeClaude(says("Order placed"))
    assert "may already be done" in client.post("/chat", json={"message": "buy"}).json()["detail"]


def test_mode_is_reported_without_the_key(client, live):
    assert client.get("/health").json()["chat_mode"] == "sample"
    live()
    health = client.get("/health")
    assert health.json()["chat_mode"] == "live"
    assert "secret-test-key" not in health.text


# ── Sample chat ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("message", [
    "Order 1 Sony headphones for CUST002", "yes", "Cancel order ORD004", "Refund ORD001",
    "What is on sale?", "Tell me about the Sony WH-1000XM5.", "'; DROP TABLE orders; --", "hello",
])
def test_sample_mode_is_labelled_and_never_writes(client, db_path, message):
    before = dump(db_path)
    reply = client.post("/chat", json={"message": message, "show_routing": True}).json()
    assert reply["sample"] is True
    assert reply["response"].startswith("Sample reply")
    assert reply["agents_used"] == []
    assert dump(db_path) == before
    assert api._orchestrator is None


@pytest.mark.parametrize("message", ["Order Dune for CUST002", "yes", "Cancel ORD004", "Refund ORD001"])
def test_sample_mode_says_nothing_was_done(client, message):
    assert "nothing was ordered, changed or refunded" in client.post("/chat", json={"message": message}).json()["response"]


def test_sample_mode_quotes_the_store_price(client):
    reply = client.post("/chat", json={"message": "Tell me about the Sony WH-1000XM5."}).json()["response"]
    assert "Sony WH-1000XM5: $295.80 on sale (list price $348.00), in stock" in reply


# ── Validation ─────────────────────────────────────────────────────────────

USER = {"role": "user", "content": "a"}
STORE = {"role": "assistant", "content": "b"}


@pytest.mark.parametrize("body", [
    {"message": ""},
    {"message": " \n\t"},
    {"message": "x" * (api.MAX_MESSAGE_CHARS + 1)},
    {"message": "hi", "history": [USER, STORE] * (api.MAX_HISTORY_TURNS // 2 + 1)},
    {"message": "hi", "history": [USER, {**STORE, "content": "x" * api.MAX_HISTORY_CHARS}]},
    {"message": "hi", "history": [USER, {**STORE, "content": " "}]},
    {"message": "hi", "history": [USER]},
    {"message": "hi", "history": [STORE, USER]},
    {"message": "hi", "history": [{"role": "system", "content": "a"}, STORE]},
    {"message": "hi", "history": [{"role": "user", "content": [{"type": "text", "text": "a"}]}, STORE]},
])
def test_bad_input_is_rejected(client, live, body):
    orch = live(says("should not be reached"))
    assert client.post("/chat", json=body).status_code == 422
    assert orch._client.requests == []
