"""FastAPI HTTP server — REST endpoints + streaming chat."""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Literal, Optional

import anthropic
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from .database import active_promotions, best_price, get_connection, init_db, DEFAULT_DB
from .orchestrator import Orchestrator
from .sample import sample_reply

logger = logging.getLogger(__name__)

app = FastAPI(
    title="E-Commerce Multi-Agent API",
    description="Seven cooperating AI agents running an e-commerce store.",
    version="0.1.0",
)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_INDEX = Path(__file__).parent / "static" / "index.html"
_PAGE_HEADERS = {
    "Cache-Control": "no-cache",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}

_db_path: Path = DEFAULT_DB
_orchestrator: Optional[Orchestrator] = None


def get_orchestrator() -> Orchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = Orchestrator(db_path=_db_path)
    return _orchestrator


def chat_mode() -> str:
    """'live' with an API key, otherwise 'sample': canned replies that change nothing."""
    return "live" if os.environ.get("ANTHROPIC_API_KEY", "").strip() else "sample"


# ── Request / Response models ──────────────────────────────────────────────

MAX_MESSAGE_CHARS = 4_000
MAX_HISTORY_TURNS = 20
MAX_HISTORY_CHARS = 40_000


def _not_blank(text: str) -> str:
    if not text.strip():
        raise ValueError("must not be blank")
    return text


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=MAX_HISTORY_CHARS)

    _check_content = field_validator("content")(_not_blank)


class ChatRequest(BaseModel):
    message: str = Field(max_length=MAX_MESSAGE_CHARS)
    show_routing: bool = False
    history: list[ChatTurn] = Field(default=[], max_length=MAX_HISTORY_TURNS)

    _check_message = field_validator("message")(_not_blank)

    @field_validator("history")
    @classmethod
    def _check_history(cls, turns: list[ChatTurn]) -> list[ChatTurn]:
        if [t.role for t in turns] != ["user", "assistant"] * (len(turns) // 2):
            raise ValueError("must be user/assistant pairs, oldest first")
        if sum(len(t.content) for t in turns) > MAX_HISTORY_CHARS:
            raise ValueError(f"must be at most {MAX_HISTORY_CHARS} characters in total")
        return turns


class ChatResponse(BaseModel):
    response: str
    agents_used: list[str] = []
    sample: bool = False


# ── Routes ─────────────────────────────────────────────────────────────────

@app.on_event("startup")
async def startup():
    global _db_path
    _db_path = init_db(os.environ.get("ECOMMERCE_DB", str(DEFAULT_DB)))


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(_INDEX, headers=_PAGE_HEADERS)


@app.get("/health")
async def health():
    return {"status": "ok", "chat_mode": chat_mode(), "agents": ["catalog", "inventory", "order", "customer_service", "marketing", "analytics", "orchestrator"]}


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    if chat_mode() == "sample":
        return ChatResponse(response=sample_reply(req.message, await list_products()), sample=True)
    orch = get_orchestrator()
    try:
        response, log = await orch.chat(req.message, [t.model_dump() for t in req.history])
    except anthropic.AnthropicError as exc:
        logger.exception("Chat failed")
        raise HTTPException(status_code=502, detail=_chat_error(exc, bool(orch.routing_log))) from exc
    return ChatResponse(
        response=response,
        agents_used=[e["agent"] for e in log] if req.show_routing else [],
    )


def _chat_error(exc: Exception, agents_started: bool) -> str:
    """What went wrong, in words a shopper or the owner can act on."""
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        text = "Claude did not accept the API key. Check ANTHROPIC_API_KEY and restart the server."
    elif isinstance(exc, anthropic.RateLimitError):
        text = "Claude is getting too many requests. Wait a minute, then try again."
    elif isinstance(exc, anthropic.APIConnectionError):
        text = "The server could not reach Claude. Check its internet connection, then try again."
    else:
        text = "Claude could not answer. The server log has the details."
    if agents_started:
        # An agent may have saved an order or refund before the failure
        text += " Part of your request may already be done, so ask what happened before repeating an order or refund."
    return text


# ── Read-only data endpoints ───────────────────────────────────────────────

@app.get("/products")
async def list_products(category: str = "", max_price: float = 0, q: str = ""):
    conn = get_connection(_db_path)
    sql = """
        SELECT p.id, p.name, p.description, p.price, c.name as category, i.quantity as stock,
               p.category_id, i.reorder_level
        FROM products p
        JOIN categories c ON p.category_id = c.id
        LEFT JOIN inventory i ON p.id = i.product_id
        WHERE p.is_active = 1
    """
    params = []
    if q:
        sql += " AND (p.name LIKE ? OR p.description LIKE ?)"; params += [f"%{q}%", f"%{q}%"]
    if category:
        sql += " AND p.category_id = ?"; params.append(category)
    if max_price:
        sql += " AND p.price <= ?"; params.append(max_price)
    sql += " ORDER BY p.name"
    rows = conn.execute(sql, params).fetchall()
    promotions = active_promotions(conn)
    conn.close()
    products = []
    for row in rows:
        product = dict(row)
        reorder_level = product.pop("reorder_level") or 0
        stock = product["stock"] or 0
        product["stock_status"] = "out" if stock <= 0 else "low" if stock <= reorder_level else "in_stock"
        product["sale_price"], product["discount_percent"], product["promotion"] = best_price(
            product["price"], product["category_id"], promotions)
        products.append(product)
    return products


@app.get("/products/{product_id}")
async def get_product(product_id: str):
    conn = get_connection(_db_path)
    row = conn.execute("""
        SELECT p.*, c.name as category_name, i.quantity as stock
        FROM products p JOIN categories c ON p.category_id = c.id
        LEFT JOIN inventory i ON p.id = i.product_id
        WHERE p.id = ?
    """, (product_id,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Product not found")
    return dict(row)


@app.get("/orders/{order_id}")
async def get_order(order_id: str):
    conn = get_connection(_db_path)
    order = conn.execute("""
        SELECT o.*, c.name as customer_name FROM orders o
        JOIN customers c ON o.customer_id = c.id WHERE o.id = ?
    """, (order_id,)).fetchone()
    if not order:
        conn.close()
        raise HTTPException(status_code=404, detail="Order not found")
    items = conn.execute("""
        SELECT oi.*, p.name as product_name FROM order_items oi
        JOIN products p ON oi.product_id = p.id WHERE oi.order_id = ?
    """, (order_id,)).fetchall()
    conn.close()
    d = dict(order)
    d["items"] = [dict(i) for i in items]
    d["total"] = round(sum(i["quantity"] * i["price"] for i in items), 2)
    return d


@app.get("/analytics/dashboard")
async def dashboard():
    conn = get_connection(_db_path)
    summary = conn.execute("""
        SELECT COUNT(DISTINCT o.id) as total_orders,
               ROUND(SUM(oi.quantity * oi.price), 2) as total_revenue,
               COUNT(DISTINCT o.customer_id) as customers
        FROM orders o JOIN order_items oi ON o.id = oi.order_id
        WHERE o.status != 'cancelled'
    """).fetchone()
    top = conn.execute("""
        SELECT p.name, SUM(oi.quantity) as units
        FROM order_items oi JOIN products p ON oi.product_id = p.id
        JOIN orders o ON oi.order_id = o.id WHERE o.status != 'cancelled'
        GROUP BY p.id ORDER BY units DESC LIMIT 3
    """).fetchall()
    low = conn.execute("""
        SELECT p.name, i.quantity FROM inventory i
        JOIN products p ON i.product_id = p.id
        WHERE i.quantity <= i.reorder_level ORDER BY i.quantity
    """).fetchall()
    conn.close()
    return {
        "summary": dict(summary),
        "top_products": [dict(r) for r in top],
        "low_stock_alerts": [dict(r) for r in low],
    }


@app.get("/promotions")
async def list_promotions():
    conn = get_connection(_db_path)
    promotions = active_promotions(conn)
    conn.close()
    return promotions
