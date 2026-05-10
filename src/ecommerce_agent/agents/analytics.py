"""Analytics Agent — sales reports, trends, and business insights."""
from __future__ import annotations

import json
from pathlib import Path

from ..database import get_connection
from .base import BaseAgent, _tool


class AnalyticsAgent(BaseAgent):
    name = "analytics_agent"
    role = "Business Analytics Specialist"
    system_prompt = """\
You are the Business Analytics Specialist for an e-commerce platform.
Your job: generate sales reports, identify trends, measure KPIs, and provide actionable insights.
When you need product names or category context for a report, use ask_catalog_agent to enrich the data.
Always present numbers clearly. Highlight notable trends (growth, decline, anomalies).
Suggest concrete actions based on the data."""

    def get_peer_tools(self) -> list[dict]:
        if "catalog_agent" not in self._peers:
            return []
        return [_tool(
            "ask_catalog_agent",
            "Ask the Catalog Agent for product names, descriptions, or category details to enrich analytics reports.",
            {"query": {"type": "string", "description": "Product or category question to add context to a report"}},
        )]

    async def call_tool(self, name: str, args: dict) -> str:
        if name == "ask_catalog_agent":
            return await self.call_peer("catalog_agent", args["query"])
        return await self._call_own_tool(name, args)

    def get_tools(self) -> list[dict]:
        return [
            _tool("sales_summary",
                  "Get overall sales KPIs: total revenue, orders, AOV, and top category.",
                  {}, required=[]),
            _tool("revenue_by_period",
                  "Get daily or monthly revenue breakdown.",
                  {"group_by": {"type": "string", "description": "'day' or 'month'"},
                   "limit":    {"type": "integer", "description": "Number of periods to return"}}),
            _tool("top_products",
                  "Get the N best-selling products by units or revenue.",
                  {"n":          {"type": "integer"},
                   "metric":     {"type": "string", "description": "'units' or 'revenue'"}},
                  required=["n"]),
            _tool("revenue_by_category",
                  "Break down revenue and order count by product category.",
                  {}, required=[]),
            _tool("order_status_breakdown",
                  "Count of orders by status (processing, shipped, delivered, cancelled).",
                  {}, required=[]),
            _tool("customer_stats",
                  "Customer metrics: total customers, new this month, repeat buyer rate.",
                  {}, required=[]),
            _tool("customer_lifetime_value",
                  "Calculate total spend and order count for a specific customer.",
                  {"customer_id": {"type": "string"}}),
            _tool("low_stock_revenue_risk",
                  "Estimate revenue at risk from low-inventory items based on sales velocity.",
                  {}, required=[]),
        ]

    async def _call_own_tool(self, name: str, args: dict) -> str:
        conn = get_connection(self.db_path)
        try:
            if name == "sales_summary":
                row = conn.execute("""
                    SELECT
                        COUNT(DISTINCT o.id) as total_orders,
                        ROUND(SUM(oi.quantity * oi.price), 2) as total_revenue,
                        ROUND(AVG(order_totals.total), 2) as avg_order_value,
                        COUNT(DISTINCT o.customer_id) as unique_customers
                    FROM orders o
                    JOIN order_items oi ON o.id = oi.order_id
                    JOIN (
                        SELECT order_id, SUM(quantity * price) as total
                        FROM order_items GROUP BY order_id
                    ) order_totals ON o.id = order_totals.order_id
                    WHERE o.status != 'cancelled'
                """).fetchone()
                top_cat = conn.execute("""
                    SELECT c.name, ROUND(SUM(oi.quantity * oi.price),2) as rev
                    FROM order_items oi
                    JOIN products p ON oi.product_id = p.id
                    JOIN categories c ON p.category_id = c.id
                    JOIN orders o ON oi.order_id = o.id
                    WHERE o.status != 'cancelled'
                    GROUP BY c.id ORDER BY rev DESC LIMIT 1
                """).fetchone()
                d = dict(row)
                d["top_category"] = top_cat["name"] if top_cat else "N/A"
                d["top_category_revenue"] = top_cat["rev"] if top_cat else 0
                return json.dumps(d)

            if name == "revenue_by_period":
                group = args.get("group_by", "month")
                limit = args.get("limit", 6)
                fmt = "%Y-%m" if group == "month" else "%Y-%m-%d"
                rows = conn.execute(f"""
                    SELECT strftime('{fmt}', o.created_at) as period,
                           COUNT(DISTINCT o.id) as orders,
                           ROUND(SUM(oi.quantity * oi.price), 2) as revenue
                    FROM orders o JOIN order_items oi ON o.id = oi.order_id
                    WHERE o.status != 'cancelled'
                    GROUP BY period ORDER BY period DESC LIMIT ?
                """, (limit,)).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "top_products":
                n = args.get("n", 5)
                metric = args.get("metric", "revenue")
                order_col = "revenue" if metric == "revenue" else "units_sold"
                rows = conn.execute(f"""
                    SELECT p.id, p.name, p.price,
                           SUM(oi.quantity) as units_sold,
                           ROUND(SUM(oi.quantity * oi.price), 2) as revenue
                    FROM order_items oi
                    JOIN products p ON oi.product_id = p.id
                    JOIN orders o ON oi.order_id = o.id
                    WHERE o.status != 'cancelled'
                    GROUP BY p.id ORDER BY {order_col} DESC LIMIT ?
                """, (n,)).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "revenue_by_category":
                rows = conn.execute("""
                    SELECT c.name as category, c.id as category_id,
                           COUNT(DISTINCT o.id) as orders,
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

            if name == "order_status_breakdown":
                rows = conn.execute("""
                    SELECT status, COUNT(*) as count FROM orders GROUP BY status ORDER BY count DESC
                """).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "customer_stats":
                row = conn.execute("""
                    SELECT COUNT(*) as total_customers FROM customers
                """).fetchone()
                new = conn.execute("""
                    SELECT COUNT(*) as new_this_month FROM customers
                    WHERE strftime('%Y-%m', created_at) = strftime('%Y-%m', 'now')
                """).fetchone()
                repeat = conn.execute("""
                    SELECT COUNT(*) as repeat_buyers FROM (
                        SELECT customer_id FROM orders
                        WHERE status != 'cancelled'
                        GROUP BY customer_id HAVING COUNT(*) > 1
                    )
                """).fetchone()
                return json.dumps({
                    "total_customers": row["total_customers"],
                    "new_this_month": new["new_this_month"],
                    "repeat_buyers": repeat["repeat_buyers"],
                })

            if name == "customer_lifetime_value":
                row = conn.execute("""
                    SELECT c.name, c.email,
                           COUNT(DISTINCT o.id) as total_orders,
                           ROUND(SUM(oi.quantity * oi.price), 2) as lifetime_value
                    FROM customers c
                    JOIN orders o ON c.id = o.customer_id
                    JOIN order_items oi ON o.id = oi.order_id
                    WHERE c.id = ? AND o.status != 'cancelled'
                    GROUP BY c.id
                """, (args["customer_id"],)).fetchone()
                return json.dumps(dict(row) if row else {"error": "Customer not found or no orders"})

            if name == "low_stock_revenue_risk":
                rows = conn.execute("""
                    SELECT i.product_id, p.name, i.quantity, p.price,
                           ROUND(i.quantity * p.price, 2) as potential_revenue_at_risk
                    FROM inventory i JOIN products p ON i.product_id = p.id
                    WHERE i.quantity <= i.reorder_level
                    ORDER BY potential_revenue_at_risk DESC
                """).fetchall()
                total_risk = sum(r["potential_revenue_at_risk"] for r in rows)
                return json.dumps({"items": [dict(r) for r in rows], "total_revenue_at_risk": round(total_risk, 2)})

        finally:
            conn.close()
        return json.dumps({"error": f"Unknown tool: {name}"})
