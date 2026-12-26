"""Order Agent — place orders, track shipments, handle returns."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from ..database import active_promotions, get_connection, refundable_amount
from .base import BaseAgent, _tool

_STATUS_ETA = {
    "processing": "3–5 business days",
    "shipped":    "1–2 business days",
    "delivered":  "Delivered",
    "cancelled":  "N/A",
}


def _discounted(price: float, percent: float) -> float:
    """Unit price after a percentage discount, rounded to the cent."""
    amount = Decimal(str(price)) * (100 - Decimal(str(percent))) / 100
    return float(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


class OrderAgent(BaseAgent):
    name = "order_agent"
    role = "Order Processing Specialist"
    system_prompt = """\
You are the Order Processing Specialist for an e-commerce platform.
Your job: create orders, track shipments, process cancellations and returns.
Before placing any order, use ask_inventory_agent to verify stock and ask_catalog_agent
to confirm product details. create_order applies active promotions automatically, so report the
prices and total it returns and never discount them again. Provide clear order summaries with itemized totals and delivery estimates."""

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
                  "Place a new order for a customer. Active promotions are applied automatically.",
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
                # Merge repeated products so stock is checked against the full quantity
                quantities: dict[str, int] = {}
                for item in args["items"]:
                    qty = item["quantity"]
                    if type(qty) is not int or qty < 1:
                        return json.dumps({"error": f"Quantity for {item['product_id']} must be a whole number of at least 1"})
                    quantities[item["product_id"]] = quantities.get(item["product_id"], 0) + qty
                if not quantities:
                    return json.dumps({"error": "An order needs at least one item"})

                # Hold the write lock from the stock check until the order is saved
                conn.execute("BEGIN IMMEDIATE")

                # Validate customer
                customer = conn.execute(
                    "SELECT id, name FROM customers WHERE id = ?", (args["customer_id"],)
                ).fetchone()
                if not customer:
                    return json.dumps({"error": f"Customer {args['customer_id']} not found"})

                # Validate and price items
                promotions = active_promotions(conn)
                order_items = []
                for pid, qty in quantities.items():
                    prod = conn.execute(
                        "SELECT id, category_id, name, price FROM products WHERE id = ? AND is_active = 1",
                        (pid,),
                    ).fetchone()
                    if not prod:
                        return json.dumps({"error": f"Product {pid} not found"})
                    stock = conn.execute(
                        "SELECT quantity FROM inventory WHERE product_id = ?", (pid,)
                    ).fetchone()
                    if not stock or stock["quantity"] < qty:
                        return json.dumps({"error": f"Insufficient stock for {prod['name']} (requested {qty}, available {stock['quantity'] if stock else 0})"})
                    # Best matching promotion only; discounts don't stack
                    percent = max(
                        (p["discount_percent"] for p in promotions
                         if p["category_id"] in (None, prod["category_id"]) and 0 < p["discount_percent"] < 100),
                        default=0,
                    )
                    price = _discounted(prod["price"], percent)
                    order_items.append({
                        "product_id": pid, "quantity": qty,
                        "list_price": prod["price"], "discount_percent": percent,
                        "unit_price": price, "subtotal": round(qty * price, 2),
                    })

                # Create order
                order_id = f"ORD{uuid.uuid4().hex[:6].upper()}"
                conn.execute(
                    "INSERT INTO orders(id,customer_id,status,shipping_address,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                    (order_id, args["customer_id"], "processing", f"Address of {customer['name']}", now, now),
                )
                for item in order_items:
                    conn.execute(
                        "INSERT INTO order_items(order_id,product_id,quantity,price) VALUES (?,?,?,?)",
                        (order_id, item["product_id"], item["quantity"], item["unit_price"]),
                    )
                    conn.execute(
                        "UPDATE inventory SET quantity = quantity - ?, last_updated = ? WHERE product_id = ?",
                        (item["quantity"], now, item["product_id"]),
                    )
                conn.commit()
                return json.dumps({
                    "order_id": order_id,
                    "customer": customer["name"],
                    "total": round(sum(i["subtotal"] for i in order_items), 2),
                    "status": "processing",
                    "eta": _STATUS_ETA["processing"],
                    "items": order_items,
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
                conn.execute("BEGIN IMMEDIATE")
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
                # Record the refund we promise below, so it can't be issued again
                refund = refundable_amount(conn, args["order_id"])
                if refund > 0:
                    conn.execute(
                        "INSERT INTO refunds(order_id,amount,reason,created_at) VALUES (?,?,?,?)",
                        (args["order_id"], refund, f"Order cancelled: {args['reason']}", now),
                    )
                conn.commit()
                return json.dumps({"order_id": args["order_id"], "status": "cancelled", "refund_amount": refund, "refund": "3-5 business days"})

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
