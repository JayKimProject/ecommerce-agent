"""Order Agent — place orders, track shipments, handle returns."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ..database import get_connection
from .base import BaseAgent, _tool

_STATUS_ETA = {
    "processing": "3–5 business days",
    "shipped":    "1–2 business days",
    "delivered":  "Delivered",
    "cancelled":  "N/A",
}


class OrderAgent(BaseAgent):
    name = "order_agent"
    role = "Order Processing Specialist"
    system_prompt = """\
You are the Order Processing Specialist for an e-commerce platform.
Your job: create orders, track shipments, process cancellations and returns.
Before placing any order, use ask_inventory_agent to verify stock and ask_catalog_agent
to confirm product details. Provide clear order summaries with itemized totals and delivery estimates."""

    def get_peer_tools(self) -> list[dict]:
        tools = []
        if "inventory_agent" in self._peers:
            tools.append(_tool(
                "ask_inventory_agent",
                "Ask the Inventory Agent to check stock levels before placing an order.",
                {"query": {"type": "string", "description": "Stock check question, e.g. 'Is PROD001 in stock? How many units?'"}},
            ))
        if "catalog_agent" in self._peers:
            tools.append(_tool(
                "ask_catalog_agent",
                "Ask the Catalog Agent to verify product details, pricing, or promotions.",
                {"query": {"type": "string", "description": "Product detail question"}},
            ))
        return tools

    async def call_tool(self, name: str, args: dict) -> str:
        if name == "ask_inventory_agent":
            return await self.call_peer("inventory_agent", args["query"])
        if name == "ask_catalog_agent":
            return await self.call_peer("catalog_agent", args["query"])
        return await self._call_own_tool(name, args)

    def get_tools(self) -> list[dict]:
        return [
            _tool("create_order",
                  "Place a new order for a customer.",
                  {"customer_id": {"type": "string"},
                   "items": {"type": "array",
                             "items": {"type": "object",
                                       "properties": {"product_id": {"type": "string"},
                                                      "quantity": {"type": "integer"}},
                                       "required": ["product_id", "quantity"]}}}),
            _tool("get_order",
                  "Get full details of an order by order ID.",
                  {"order_id": {"type": "string"}}),
            _tool("get_customer_orders",
                  "List all orders for a customer.",
                  {"customer_id": {"type": "string"}}),
            _tool("cancel_order",
                  "Cancel an order (only if status is 'processing').",
                  {"order_id": {"type": "string"},
                   "reason": {"type": "string"}}),
            _tool("track_order",
                  "Get the current status and ETA for an order.",
                  {"order_id": {"type": "string"}}),
            _tool("process_return",
                  "Initiate a return for a delivered order.",
                  {"order_id": {"type": "string"},
                   "reason": {"type": "string"}}),
        ]

    async def _call_own_tool(self, name: str, args: dict) -> str:
        conn = get_connection(self.db_path)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        try:
            if name == "create_order":
                # Validate customer
                customer = conn.execute(
                    "SELECT id, name FROM customers WHERE id = ?", (args["customer_id"],)
                ).fetchone()
                if not customer:
                    return json.dumps({"error": f"Customer {args['customer_id']} not found"})

                # Validate and price items
                order_items = []
                total = 0.0
                for item in args["items"]:
                    prod = conn.execute(
                        "SELECT id, name, price FROM products WHERE id = ? AND is_active = 1",
                        (item["product_id"],),
                    ).fetchone()
                    if not prod:
                        return json.dumps({"error": f"Product {item['product_id']} not found"})
                    stock = conn.execute(
                        "SELECT quantity FROM inventory WHERE product_id = ?", (item["product_id"],)
                    ).fetchone()
                    if not stock or stock["quantity"] < item["quantity"]:
                        return json.dumps({"error": f"Insufficient stock for {prod['name']} (requested {item['quantity']}, available {stock['quantity'] if stock else 0})"})
                    order_items.append((prod["id"], item["quantity"], prod["price"]))
                    total += prod["price"] * item["quantity"]

                # Create order
                order_id = f"ORD{uuid.uuid4().hex[:6].upper()}"
                conn.execute(
                    "INSERT INTO orders(id,customer_id,status,shipping_address,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                    (order_id, args["customer_id"], "processing", f"Address of {customer['name']}", now, now),
                )
                for pid, qty, price in order_items:
                    conn.execute(
                        "INSERT INTO order_items(order_id,product_id,quantity,price) VALUES (?,?,?,?)",
                        (order_id, pid, qty, price),
                    )
                    conn.execute(
                        "UPDATE inventory SET quantity = quantity - ?, last_updated = ? WHERE product_id = ?",
                        (qty, now, pid),
                    )
                conn.commit()
                return json.dumps({
                    "order_id": order_id,
                    "customer": customer["name"],
                    "total": round(total, 2),
                    "status": "processing",
                    "eta": _STATUS_ETA["processing"],
                    "items": [{"product_id": p, "quantity": q, "unit_price": pr, "subtotal": round(q*pr,2)} for p,q,pr in order_items],
                })

            if name == "get_order":
                order = conn.execute(
                    "SELECT o.*, c.name as customer_name FROM orders o JOIN customers c ON o.customer_id = c.id WHERE o.id = ?",
                    (args["order_id"],),
                ).fetchone()
                if not order:
                    return json.dumps({"error": "Order not found"})
                items = conn.execute("""
                    SELECT oi.*, p.name as product_name FROM order_items oi
                    JOIN products p ON oi.product_id = p.id
                    WHERE oi.order_id = ?
                """, (args["order_id"],)).fetchall()
                d = dict(order)
                d["items"] = [dict(i) for i in items]
                d["total"] = round(sum(i["quantity"] * i["price"] for i in items), 2)
                d["eta"] = _STATUS_ETA.get(d["status"], "Unknown")
                return json.dumps(d)

            if name == "get_customer_orders":
                rows = conn.execute("""
                    SELECT o.id, o.status, o.created_at,
                           SUM(oi.quantity * oi.price) as total
                    FROM orders o
                    JOIN order_items oi ON o.id = oi.order_id
                    WHERE o.customer_id = ?
                    GROUP BY o.id ORDER BY o.created_at DESC
                """, (args["customer_id"],)).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "cancel_order":
                order = conn.execute(
                    "SELECT status FROM orders WHERE id = ?", (args["order_id"],)
                ).fetchone()
                if not order:
                    return json.dumps({"error": "Order not found"})
                if order["status"] != "processing":
                    return json.dumps({"error": f"Cannot cancel order in status '{order['status']}'"})
                conn.execute(
                    "UPDATE orders SET status='cancelled', updated_at=? WHERE id=?",
                    (now, args["order_id"]),
                )
                # Restore inventory
                items = conn.execute(
                    "SELECT product_id, quantity FROM order_items WHERE order_id = ?",
                    (args["order_id"],),
                ).fetchall()
                for item in items:
                    conn.execute(
                        "UPDATE inventory SET quantity = quantity + ? WHERE product_id = ?",
                        (item["quantity"], item["product_id"]),
                    )
                conn.commit()
                return json.dumps({"order_id": args["order_id"], "status": "cancelled", "refund": "3-5 business days"})

            if name == "track_order":
                order = conn.execute(
                    "SELECT id, status, created_at, updated_at FROM orders WHERE id = ?",
                    (args["order_id"],),
                ).fetchone()
                if not order:
                    return json.dumps({"error": "Order not found"})
                d = dict(order)
                d["eta"] = _STATUS_ETA.get(d["status"], "Unknown")
                return json.dumps(d)

            if name == "process_return":
                order = conn.execute(
                    "SELECT status FROM orders WHERE id = ?", (args["order_id"],)
                ).fetchone()
                if not order:
                    return json.dumps({"error": "Order not found"})
                if order["status"] != "delivered":
                    return json.dumps({"error": f"Can only return delivered orders, current status: {order['status']}"})
                conn.execute(
                    "UPDATE orders SET status='return_requested', updated_at=? WHERE id=?",
                    (now, args["order_id"]),
                )
                conn.commit()
                return json.dumps({
                    "order_id": args["order_id"],
                    "status": "return_requested",
                    "instructions": "Print the prepaid label from your account. Refund issued within 5 business days of receipt.",
                })

        finally:
            conn.close()
        return json.dumps({"error": f"Unknown tool: {name}"})
