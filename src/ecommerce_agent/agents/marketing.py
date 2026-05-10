"""Marketing Agent — promotions, product copy, and campaign management."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ..database import get_connection
from .base import BaseAgent, _tool


class MarketingAgent(BaseAgent):
    name = "marketing_agent"
    role = "Marketing & Promotions Specialist"
    system_prompt = """\
You are the Marketing & Promotions Specialist for an e-commerce platform.
Your job: create compelling promotions, write persuasive product descriptions, and design campaigns.
Before writing copy or planning campaigns, use ask_analytics_agent to get real sales data — top sellers,
revenue by category, and trends. Ground every recommendation in actual numbers.
Write in an engaging, benefit-focused style. Highlight value, urgency, and customer benefits."""

    def get_peer_tools(self) -> list[dict]:
        if "analytics_agent" not in self._peers:
            return []
        return [_tool(
            "ask_analytics_agent",
            "Ask the Analytics Agent for real sales data — top sellers, revenue trends, category performance — to inform marketing decisions.",
            {"query": {"type": "string", "description": "Analytics question, e.g. 'What are the top 5 products by revenue this month?'"}},
        )]

    async def call_tool(self, name: str, args: dict) -> str:
        if name == "ask_analytics_agent":
            return await self.call_peer("analytics_agent", args["query"])
        return await self._call_own_tool(name, args)

    def get_tools(self) -> list[dict]:
        return [
            _tool("get_active_promotions",
                  "List all active promotions with their details.",
                  {}, required=[]),
            _tool("create_promotion",
                  "Create a new discount promotion for a product category.",
                  {"name":             {"type": "string"},
                   "description":      {"type": "string"},
                   "discount_percent": {"type": "number"},
                   "category_id":      {"type": "string"},
                   "days_active":      {"type": "integer", "description": "How many days the promo runs"}}),
            _tool("deactivate_promotion",
                  "Deactivate an active promotion by ID.",
                  {"promotion_id": {"type": "integer"}}),
            _tool("get_product_for_copy",
                  "Get product details to write marketing copy for.",
                  {"product_id": {"type": "string"}}),
            _tool("get_top_sellers",
                  "Get the best-selling products to feature in campaigns.",
                  {"limit": {"type": "integer", "description": "Number of top sellers to return"}}),
            _tool("get_category_performance",
                  "Get sales count per category to identify high-performing areas.",
                  {}, required=[]),
        ]

    async def _call_own_tool(self, name: str, args: dict) -> str:
        conn = get_connection(self.db_path)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        today = now[:10]
        try:
            if name == "get_active_promotions":
                rows = conn.execute("""
                    SELECT pr.*, c.name as category_name
                    FROM promotions pr
                    LEFT JOIN categories c ON pr.category_id = c.id
                    WHERE pr.is_active = 1 AND pr.end_date >= ?
                """, (today,)).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "create_promotion":
                from datetime import timedelta
                end_date = (datetime.now(timezone.utc) + timedelta(days=args.get("days_active", 7))).strftime("%Y-%m-%d")
                conn.execute("""
                    INSERT INTO promotions(name,description,discount_percent,start_date,end_date,category_id,is_active)
                    VALUES (?,?,?,?,?,?,1)
                """, (args["name"], args["description"], args["discount_percent"], today, end_date, args.get("category_id")))
                conn.commit()
                promo_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                return json.dumps({"promotion_id": promo_id, "name": args["name"], "discount": f"{args['discount_percent']}%", "end_date": end_date})

            if name == "deactivate_promotion":
                conn.execute("UPDATE promotions SET is_active = 0 WHERE id = ?", (args["promotion_id"],))
                conn.commit()
                return json.dumps({"promotion_id": args["promotion_id"], "status": "deactivated"})

            if name == "get_product_for_copy":
                row = conn.execute("""
                    SELECT p.*, c.name as category_name, i.quantity as stock
                    FROM products p
                    JOIN categories c ON p.category_id = c.id
                    LEFT JOIN inventory i ON p.id = i.product_id
                    WHERE p.id = ?
                """, (args["product_id"],)).fetchone()
                return json.dumps(dict(row) if row else {"error": "Product not found"})

            if name == "get_top_sellers":
                limit = args.get("limit", 5)
                rows = conn.execute("""
                    SELECT p.id, p.name, p.price, SUM(oi.quantity) as units_sold,
                           SUM(oi.quantity * oi.price) as revenue
                    FROM order_items oi
                    JOIN products p ON oi.product_id = p.id
                    JOIN orders o ON oi.order_id = o.id
                    WHERE o.status != 'cancelled'
                    GROUP BY p.id ORDER BY units_sold DESC LIMIT ?
                """, (limit,)).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "get_category_performance":
                rows = conn.execute("""
                    SELECT c.name as category, COUNT(DISTINCT o.id) as orders,
                           SUM(oi.quantity) as units_sold,
                           ROUND(SUM(oi.quantity * oi.price), 2) as revenue
                    FROM order_items oi
                    JOIN products p ON oi.product_id = p.id
                    JOIN categories c ON p.category_id = c.id
                    JOIN orders o ON oi.order_id = o.id
                    WHERE o.status != 'cancelled'
                    GROUP BY c.id ORDER BY revenue DESC
                """).fetchall()
                return json.dumps([dict(r) for r in rows])

        finally:
            conn.close()
        return json.dumps({"error": f"Unknown tool: {name}"})
