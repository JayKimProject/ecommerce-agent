"""Tests for uncertain chat failures and for keeping other sites and devices out — no real API calls."""
import asyncio
import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from click.testing import CliRunner

from ecommerce_agent import cli
from ecommerce_agent.agents import OrderAgent
from ecommerce_agent.database import get_connection
from .test_web import FakeClaude, asks, client, db_path, live, says  # noqa: F401

LOST = anthropic.APIConnectionError(request=httpx.Request("POST", "http://test"))


def cut_off(text="", reason="max_tokens"):
    content = [SimpleNamespace(type="text", text=text)] if text else []
    return SimpleNamespace(stop_reason=reason, content=content)


def places_order():
    block = SimpleNamespace(type="tool_use", id="t2", name="create_order", input={
        "customer_id": "CUST002", "items": [{"product_id": "PROD003", "quantity": 1}]})
    return SimpleNamespace(stop_reason="tool_use", content=[block])


def order_count(path):
    conn = get_connection(path)
    try:
        return conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    finally:
        conn.close()


def ask(client, message="Order headphones for CUST002", **kwargs):
    return client.post("/chat", json={"message": message, "show_routing": True}, **kwargs)


# ── Uncertain failures ─────────────────────────────────────────────────────

def test_failure_before_any_agent_ran_is_safe_to_retry(client, live):
    live(LOST)
    reply = ask(client)
    assert reply.status_code == 502
    assert reply.json()["safe_to_retry"] is True


def test_failure_after_an_order_was_saved_is_not_safe_to_retry(client, live, db_path):
    orch = live(asks("order_agent"), LOST)
    orch._agents["order_agent"]._client = FakeClaude(places_order(), says("Saved."))
    reply = ask(client)
    assert order_count(db_path) == 11
    assert reply.status_code == 502
    assert reply.json()["safe_to_retry"] is False
    assert "already be done" in reply.json()["detail"]


@pytest.mark.parametrize("last", [cut_off(), cut_off("Your order"), cut_off(reason="refusal")])
def test_cut_off_reply_keeps_its_text_and_warns(client, live, db_path, last):
    orch = live(asks("order_agent"), last)
    orch._agents["order_agent"]._client = FakeClaude(places_order(), says("Saved."))
    body = ask(client).json()
    assert order_count(db_path) == 11
    assert "may already be done" in body["response"]
    assert body["response"].startswith("".join(b.text for b in last.content))
    assert body["agents_used"] == ["order_agent"]


def test_cut_off_reply_without_agents_does_not_mention_orders(client, live):
    live(cut_off("We sell"))
    response = ask(client).json()["response"]
    assert response.startswith("We sell") and "cut short" in response
    assert "already be done" not in response


def test_cut_off_specialist_warns_the_orchestrator(db_path):
    agent = OrderAgent(db_path, "test-key")
    agent._client = FakeClaude(places_order(), cut_off("Order pla"))
    reply = asyncio.run(agent.process("order"))
    assert reply.startswith("Order pla") and "may already be done" in reply


def test_simultaneous_chats_keep_separate_logs(db_path):
    from ecommerce_agent.orchestrator import Orchestrator

    class Slow(FakeClaude):
        async def create(self, **kwargs):
            await asyncio.sleep(0.01)
            first = kwargs["messages"][0]["content"]
            if len(kwargs["messages"]) > 1:
                return says("done")
            return asks("order_agent" if first == "a" else "catalog_agent")

    orch = Orchestrator(db_path, "test-key")
    orch._client = Slow()
    for agent in orch._agents.values():
        async def process(query):
            await asyncio.sleep(0.01)
            return "ok"
        agent.process = process

    async def both():
        return await asyncio.gather(orch.chat("a"), orch.chat("b"))

    (_, a), (_, b) = asyncio.run(both())
    assert [e["agent"] for e in a] == ["order_agent"]
    assert [e["agent"] for e in b] == ["catalog_agent"]


# ── Other websites ─────────────────────────────────────────────────────────

ORDER = {"customer_id": "CUST002", "items": [{"product_id": "PROD006", "quantity": 1}], "expected_total": 130.00}


@pytest.mark.parametrize("origin", ["https://evil.example", "http://testserver:9999", "null"])
def test_other_sites_cannot_chat_or_order(client, db_path, origin):
    headers = {"Origin": origin, "Idempotency-Key": "k" * 20}
    assert ask(client, headers=headers).status_code == 403
    assert client.post("/orders", json=ORDER, headers=headers).status_code == 403
    assert client.post("/chat", content=json.dumps({"message": "hi"}),
                       headers={"Origin": origin, "Content-Type": "text/plain"}).status_code == 403
    assert order_count(db_path) == 10


def test_other_sites_cannot_read_replies(client):
    reply = client.get("/orders/ORD001", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in reply.headers
    preflight = client.options("/chat", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in preflight.headers


def test_own_page_and_command_line_still_work(client):
    assert ask(client, headers={"Origin": "http://testserver"}).status_code == 200
    assert ask(client).status_code == 200  # curl sends no Origin


@pytest.mark.parametrize("host, status", [
    ("127.0.0.1:8000", 200), ("localhost:8000", 200), ("[::1]:8000", 200), ("LOCALHOST", 200),
    ("evil.example:8000", 403), ("127.0.0.1.evil.example", 403), ("", 403)])
def test_local_server_rejects_other_host_names(client, monkeypatch, host, status):
    monkeypatch.setenv("ECOMMERCE_LOCAL_ONLY", "1")
    assert client.get("/health", headers={"Host": host}).status_code == status


# ── Other devices ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("args, host, local", [
    ([], "127.0.0.1", "1"), (["--host", "localhost"], "localhost", "1"), (["--host", "0.0.0.0"], "0.0.0.0", "")])
def test_serve_is_local_unless_asked(tmp_path, monkeypatch, args, host, local):
    started = {}
    monkeypatch.setenv("ECOMMERCE_DB", "")
    monkeypatch.setenv("ECOMMERCE_LOCAL_ONLY", "")
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: started.update(
        kw, local=cli.os.environ["ECOMMERCE_LOCAL_ONLY"]))
    result = CliRunner().invoke(cli.main, ["serve", "--db", str(tmp_path / "s.db"), *args])
    assert result.exit_code == 0, result.output
    assert (started["host"], started["local"]) == (host, local)
    assert ("no login" in result.output) == (not local)
