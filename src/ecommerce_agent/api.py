"""FastAPI HTTP server — REST endpoints + streaming chat."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from .database import get_connection, init_db, DEFAULT_DB
from .orchestrator import Orchestrator

app = FastAPI(
    title="E-Commerce Multi-Agent API",
    description="Seven cooperating AI agents running an e-commerce store.",
    version="0.1.0",
)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_db_path: Path = DEFAULT_DB
_orchestrator: Optional[Orchestrator] = None


def get_orchestrator() -> Orchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = Orchestrator(db_path=_db_path)
    return _orchestrator


# ── Request / Response models ──────────────────────────────────────────────

class ChatRequest(BaseModel):
    message: str
    show_routing: bool = False


class ChatResponse(BaseModel):
    response: str
    agents_used: list[str] = []


# ── Routes ─────────────────────────────────────────────────────────────────

@app.on_event("startup")
async def startup():
    global _db_path
    _db_path = init_db(os.environ.get("ECOMMERCE_DB", str(DEFAULT_DB)))


@app.get("/health")
async def health():
    return {"status": "ok", "agents": ["catalog", "inventory", "order", "customer_service", "marketing", "analytics", "orchestrator"]}


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    orch = get_orchestrator()
    response, log = await orch.chat(req.message)
    return ChatResponse(
        response=response,
        agents_used=[e["agent"] for e in log] if req.show_routing else [],
    )


# ── Read-only data endpoints ───────────────────────────────────────────────

@app.get("/products")
async def list_products(category: str = "", max_price: float = 0, q: str = ""):
    conn = get_connection(_db_path)
    sql = """
        SELECT p.id, p.name, p.description, p.price, c.name as category, i.quantity as stock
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
    conn.close()
    return [dict(r) for r in rows]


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
async def active_promotions():
    conn = get_connection(_db_path)
    rows = conn.execute("""
        SELECT pr.*, c.name as category_name FROM promotions pr
        LEFT JOIN categories c ON pr.category_id = c.id
        WHERE pr.is_active = 1 AND pr.end_date >= date('now')
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]
