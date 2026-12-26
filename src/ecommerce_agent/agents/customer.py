"""Customer Service Agent — support tickets, FAQs, refunds."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ..database import get_connection, refundable_amount
from .base import BaseAgent, _tool

_FAQS = {
    "return":    "You can return any item within 30 days of delivery. Initiate via the Orders page or ask our agent.",
    "shipping":  "Standard shipping: 3-5 business days. Express: 1-2 business days (+$12.99). Free standard shipping on orders over $75.",
    "payment":   "We accept Visa, Mastercard, Amex, PayPal, and Apple Pay. All transactions are encrypted.",
    "tracking":  "Track your order via the 'Track Order' option. Tracking is available once your order ships.",
    "warranty":  "Electronics carry a 1-year manufacturer warranty. Clothing is covered for 90 days against defects.",
    "cancel":    "Orders can be cancelled within 1 hour of placement if still in 'processing' status.",
    "discount":  "Check our Promotions page for current deals. Subscribe to the newsletter for exclusive codes.",
    "contact":   "Support hours: Mon-Fri 8am-8pm EST, Sat-Sun 9am-5pm EST. Email: support@store.example.com",
}


class CustomerServiceAgent(BaseAgent):
    name = "customer_service_agent"
    role = "Customer Service Representative"
    system_prompt = """\
You are a Customer Service Representative for an e-commerce platform.
Your job: resolve customer issues empathetically, answer FAQs, process refunds, and manage support tickets.
When a customer mentions an order, use ask_order_agent to fetch the latest order details directly.
Always acknowledge the customer's frustration when applicable. Be warm, professional, and solution-focused.
Offer concrete next steps and timelines for every issue."""

    def get_peer_tools(self) -> list[dict]:
        if "order_agent" not in self._peers:
            return []
        return [_tool(
            "ask_order_agent",
            "Ask the Order Agent for live order status, tracking, or to initiate a cancellation/return on the customer's behalf.",
            {"query": {"type": "string", "description": "Order-related question or action, e.g. 'Get details for ORD001' or 'Cancel order ORD004'"}},
        )]

    async def call_tool(self, name: str, args: dict) -> str:
        if name == "ask_order_agent":
            return await self.call_peer("order_agent", args["query"])
        return await self._call_own_tool(name, args)

    def get_tools(self) -> list[dict]:
        return [
            _tool("get_customer",
                  "Look up a customer by ID or email.",
                  {"identifier": {"type": "string", "description": "Customer ID (CUST###) or email"}}),
            _tool("get_faq",
                  "Get answer to a frequently asked question.",
                  {"topic": {"type": "string", "description": "Topic: return, shipping, payment, tracking, warranty, cancel, discount, contact"}}),
            _tool("create_ticket",
                  "Create a new support ticket for a customer issue.",
                  {"customer_id": {"type": "string"},
                   "order_id":    {"type": "string", "description": "Related order ID (optional)"},
                   "subject":     {"type": "string"},
                   "description": {"type": "string"}},
                  required=["customer_id", "subject", "description"]),
            _tool("get_ticket",
                  "Get details of a support ticket.",
                  {"ticket_id": {"type": "integer"}}),
            _tool("get_customer_tickets",
                  "List all support tickets for a customer.",
                  {"customer_id": {"type": "string"}}),
            _tool("resolve_ticket",
                  "Resolve a support ticket with a resolution note.",
                  {"ticket_id":   {"type": "integer"},
                   "resolution":  {"type": "string"}}),
            _tool("issue_refund",
                  "Issue a full or partial refund for an order, up to the amount paid. Cancelled orders are already refunded.",
                  {"order_id": {"type": "string"},
                   "amount":   {"type": "number", "description": "Refund amount in USD"},
                   "reason":   {"type": "string"}}),
        ]

    async def _call_own_tool(self, name: str, args: dict) -> str:
        conn = get_connection(self.db_path)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        try:
            if name == "get_customer":
                ident = args["identifier"]
                row = conn.execute(
                    "SELECT * FROM customers WHERE id = ? OR email = ?", (ident, ident)
                ).fetchone()
                if not row:
                    return json.dumps({"error": "Customer not found"})
                d = dict(row)
                orders = conn.execute(
                    "SELECT COUNT(*) as count FROM orders WHERE customer_id = ?", (d["id"],)
                ).fetchone()
                d["total_orders"] = orders["count"] if orders else 0
                return json.dumps(d)

            if name == "get_faq":
                topic = args["topic"].lower()
                for key in _FAQS:
                    if key in topic or topic in key:
                        return json.dumps({"topic": key, "answer": _FAQS[key]})
                return json.dumps({"topics": list(_FAQS.keys()), "answer": "Please specify one of the listed topics."})

            if name == "create_ticket":
                conn.execute(
                    "INSERT INTO support_tickets(customer_id,order_id,subject,description,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                    (args["customer_id"], args.get("order_id"), args["subject"], args["description"], "open", now, now),
                )
                conn.commit()
                ticket_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                return json.dumps({"ticket_id": ticket_id, "status": "open", "message": "Ticket created. We'll respond within 24 hours."})

            if name == "get_ticket":
                row = conn.execute(
                    "SELECT t.*, c.name as customer_name FROM support_tickets t JOIN customers c ON t.customer_id = c.id WHERE t.id = ?",
                    (args["ticket_id"],),
                ).fetchone()
                return json.dumps(dict(row) if row else {"error": "Ticket not found"})

            if name == "get_customer_tickets":
                rows = conn.execute(
                    "SELECT id, subject, status, created_at FROM support_tickets WHERE customer_id = ? ORDER BY created_at DESC",
                    (args["customer_id"],),
                ).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "resolve_ticket":
                conn.execute(
                    "UPDATE support_tickets SET status='resolved', resolution=?, updated_at=? WHERE id=?",
                    (args["resolution"], now, args["ticket_id"]),
                )
                conn.commit()
                return json.dumps({"ticket_id": args["ticket_id"], "status": "resolved"})

            if name == "issue_refund":
                order_id, amount = args["order_id"], args["amount"]
                reason = args.get("reason", "Customer request")
                if type(amount) not in (int, float) or not 0.01 <= amount < float("inf"):
                    return json.dumps({"error": "Refund amount must be at least $0.01"})
                amount = round(amount, 2)

                # Hold the write lock so two refunds can't both pass the limit check
                conn.execute("BEGIN IMMEDIATE")
                order = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()
                if not order:
                    return json.dumps({"error": "Order not found"})
                if order["status"] == "cancelled":
                    return json.dumps({"error": "Order was cancelled and is refunded automatically"})
                available = refundable_amount(conn, order_id)
                if amount > available:
                    return json.dumps({"error": f"Refund exceeds the ${available:.2f} still refundable on this order"})
                refund_id = conn.execute(
                    "INSERT INTO refunds(order_id,amount,reason,created_at) VALUES (?,?,?,?)",
                    (order_id, amount, reason, now),
                ).lastrowid
                conn.commit()
                return json.dumps({
                    "order_id": order_id,
                    "refund_amount": amount,
                    "reason": reason,
                    "status": "approved",
                    "eta": "3-5 business days to original payment method",
                    "confirmation": f"REF-{order_id}-{refund_id}",
                })

        finally:
            conn.close()
        return json.dumps({"error": f"Unknown tool: {name}"})
