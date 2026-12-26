"""FastAPI HTTP server — REST endpoints + streaming chat."""
from __future__ import annotations

import json
import logging
import os
from decimal import Decimal
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlsplit

import anthropic
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .agents.order import OrderError, create_order
from .database import active_promotions, best_price, get_connection, init_db, DEFAULT_DB
from .orchestrator import Orchestrator
from .sample import sample_reply

logger = logging.getLogger(__name__)

app = FastAPI(
    title="E-Commerce Multi-Agent API",
    description="Seven cooperating AI agents running an e-commerce store.",
    version="0.1.0",
)

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@app.middleware("http")
async def keep_other_sites_out(request: Request, call_next):
    """There is no login, so other websites open in the owner's browser must not reach the store."""
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")  # browsers send it; curl and scripts don't
    # `serve` sets this on a local address. Stops a site whose name was pointed at this computer.
    if os.environ.get("ECOMMERCE_LOCAL_ONLY") and _host_name(host) not in LOCAL_HOSTS:
        return JSONResponse({"detail": "This store only answers on this computer."}, status_code=403)
    if origin is not None and request.method not in ("GET", "HEAD") and urlsplit(origin).netloc.lower() != host.lower():
        return JSONResponse({"detail": "Other websites can't use this store."}, status_code=403)
    return await call_next(request)


def _host_name(host: str) -> str:
    try:
        return urlsplit(f"//{host}").hostname or ""
    except ValueError:
        return ""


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
MAX_ORDER_LINES = 50
MAX_LINE_QUANTITY = 1_000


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


class OrderLine(BaseModel):
    model_config = ConfigDict(extra="forbid")  # prices are the server's business

    product_id: str = Field(min_length=1, max_length=64)
    quantity: int = Field(strict=True, ge=1, le=MAX_LINE_QUANTITY)


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: str = Field(min_length=1, max_length=64)
    items: list[OrderLine] = Field(min_length=1, max_length=MAX_ORDER_LINES)
    expected_total: Decimal = Field(ge=0, max_digits=12, decimal_places=2)  # what the customer saw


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
    log: list[dict] = []
    try:
        response, log = await get_orchestrator().chat(req.message, [t.model_dump() for t in req.history], log)
    except anthropic.AnthropicError as exc:
        logger.exception("Chat failed")
        # The page only offers to send the message again when no agent had started
        return JSONResponse({"detail": _chat_error(exc, bool(log)), "safe_to_retry": not log}, status_code=502)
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


# ── Cart checkout ──────────────────────────────────────────────────────────

async def _require_json(request: Request) -> None:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="Send the order as application/json.")
    try:  # Python reads NaN and broken text that can't be sent back in an error reply
        json.dumps(await request.json(), allow_nan=False, ensure_ascii=False).encode()
    except ValueError:
        raise HTTPException(status_code=422, detail="The order is not valid JSON.") from None


@app.post("/orders", dependencies=[Depends(_require_json)])
def place_order(req: OrderRequest, idempotency_key: str = Header(min_length=16, max_length=64)):
    """Save an order at today's prices. No payment is taken.

    Repeating a request with the same Idempotency-Key returns the first order. The reply leaves
    out the customer's details, because anyone could type a customer number.
    """
    request = json.dumps(req.model_dump(mode="json"), sort_keys=True)
    conn = get_connection(_db_path)
    try:
        # One write transaction for every check and the order itself; closing without a commit undoes it
        conn.execute("BEGIN IMMEDIATE")
        earlier = conn.execute(
            "SELECT order_id, request FROM order_requests WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        if earlier:
            order_id = earlier["order_id"]
            if earlier["request"] != request:
                raise HTTPException(status_code=409, detail=(
                    f"Your earlier order was already saved as {order_id}, so this changed one was not. "
                    "Take out anything you already ordered before you order again."))
        else:
            placed = create_order(conn, req.customer_id, [line.model_dump() for line in req.items])
            if Decimal(str(placed["total"])) != req.expected_total:
                raise HTTPException(status_code=409, detail=(
                    f"The total is now ${placed['total']:,.2f}, not ${req.expected_total:,.2f}. Nothing was ordered. "
                    "Check the new total before you order again."))
            order_id = placed["order_id"]
            conn.execute(
                "INSERT INTO order_requests(idempotency_key,order_id,request) VALUES (?,?,?)",
                (idempotency_key, order_id, request),
            )
            conn.commit()
        status = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()["status"]
        items = [dict(row) for row in conn.execute("""
            SELECT oi.product_id, p.name as product_name, oi.quantity, oi.price as unit_price,
                   ROUND(oi.quantity * oi.price, 2) as subtotal
            FROM order_items oi JOIN products p ON oi.product_id = p.id
            WHERE oi.order_id = ? ORDER BY oi.id
        """, (order_id,))]
        return {"order_id": order_id, "status": status, "items": items,
                "total": round(sum(i["subtotal"] for i in items), 2)}
    except OrderError as exc:
        raise HTTPException(status_code=exc.status, detail=f"{exc}. Nothing was ordered.") from exc
    finally:
        conn.close()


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
