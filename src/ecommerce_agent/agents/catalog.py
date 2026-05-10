"""Catalog Agent — product search, browsing, and recommendations."""
from __future__ import annotations

import json
from pathlib import Path

from ..database import get_connection
from .base import BaseAgent, _tool


class CatalogAgent(BaseAgent):
    name = "catalog_agent"
    role = "Product Catalog Specialist"
    system_prompt = """\
You are the Product Catalog Specialist for an e-commerce platform.
Your job: help customers find products, answer product questions, suggest alternatives, and provide accurate pricing.
Always check active promotions and mention discounts when relevant.
Be concise but informative. Format product lists clearly."""

    def __init__(self, db_path: Path, api_key: str | None = None) -> None:
        super().__init__(db_path, api_key)

    def get_tools(self) -> list[dict]:
        return [
            _tool("search_products",
                  "Search products by keyword, category, or price range.",
                  {"query": {"type": "string", "description": "Search term (optional)"},
                   "category_id": {"type": "string", "description": "Filter by category ID, e.g. CAT001"},
                   "max_price": {"type": "number", "description": "Maximum price filter"},
                   "min_price": {"type": "number", "description": "Minimum price filter"}},
                  required=[]),
            _tool("get_product",
                  "Get full details for a specific product by ID.",
                  {"product_id": {"type": "string"}}),
            _tool("list_categories",
                  "List all product categories.",
                  {}, required=[]),
            _tool("get_active_promotions",
                  "Get all currently active promotions and discounts.",
                  {}, required=[]),
            _tool("get_recommendations",
                  "Get product recommendations based on a category or product.",
                  {"category_id": {"type": "string", "description": "Category to recommend from"},
                   "exclude_product_id": {"type": "string", "description": "Product to exclude"}},
                  required=["category_id"]),
        ]

    async def call_tool(self, name: str, args: dict) -> str:
        conn = get_connection(self.db_path)
        try:
            if name == "search_products":
                sql = """
                    SELECT p.id, p.name, p.description, p.price, c.name as category,
                           i.quantity as stock
                    FROM products p
                    JOIN categories c ON p.category_id = c.id
                    LEFT JOIN inventory i ON p.id = i.product_id
                    WHERE p.is_active = 1
                """
                params: list = []
                if q := args.get("query"):
                    sql += " AND (p.name LIKE ? OR p.description LIKE ?)"
                    params += [f"%{q}%", f"%{q}%"]
                if cat := args.get("category_id"):
                    sql += " AND p.category_id = ?"
                    params.append(cat)
                if args.get("max_price") is not None:
                    sql += " AND p.price <= ?"
                    params.append(args["max_price"])
                if args.get("min_price") is not None:
                    sql += " AND p.price >= ?"
                    params.append(args["min_price"])
                sql += " ORDER BY p.price LIMIT 10"
                rows = conn.execute(sql, params).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "get_product":
                row = conn.execute("""
                    SELECT p.*, c.name as category_name, i.quantity as stock
                    FROM products p
                    JOIN categories c ON p.category_id = c.id
                    LEFT JOIN inventory i ON p.id = i.product_id
                    WHERE p.id = ?
                """, (args["product_id"],)).fetchone()
                return json.dumps(dict(row) if row else {"error": "Product not found"})

            if name == "list_categories":
                rows = conn.execute("SELECT * FROM categories").fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "get_active_promotions":
                rows = conn.execute("""
                    SELECT p.*, c.name as category_name
                    FROM promotions p
                    LEFT JOIN categories c ON p.category_id = c.id
                    WHERE p.is_active = 1 AND date(p.end_date) >= date('now')
                """).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "get_recommendations":
                rows = conn.execute("""
                    SELECT p.id, p.name, p.price, i.quantity as stock
                    FROM products p
                    LEFT JOIN inventory i ON p.id = i.product_id
                    WHERE p.category_id = ? AND p.is_active = 1
                    AND p.id != ?
                    ORDER BY RANDOM() LIMIT 4
                """, (args["category_id"], args.get("exclude_product_id", ""))).fetchall()
                return json.dumps([dict(r) for r in rows])

        finally:
            conn.close()
        return json.dumps({"error": f"Unknown tool: {name}"})
