"""Inventory Agent — stock levels, availability, and reorder management."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ..database import get_connection
from .base import BaseAgent, _tool


class InventoryAgent(BaseAgent):
    name = "inventory_agent"
    role = "Inventory Manager"
    system_prompt = """\
You are the Inventory Manager for an e-commerce platform.
Your job: check stock levels, flag low-inventory items, update quantities, and advise on availability.
Always give exact quantities and reorder levels. Flag items below reorder threshold as urgent."""

    def get_tools(self) -> list[dict]:
        return [
            _tool("check_stock",
                  "Check current stock level for a product.",
                  {"product_id": {"type": "string"}}),
            _tool("check_multiple_stock",
                  "Check stock for multiple product IDs at once.",
                  {"product_ids": {"type": "array", "items": {"type": "string"}}}),
            _tool("get_low_stock_alerts",
                  "List all products at or below their reorder level.",
                  {}, required=[]),
            _tool("update_stock",
                  "Update the stock quantity for a product (add or remove units).",
                  {"product_id": {"type": "string"},
                   "delta": {"type": "integer", "description": "Units to add (positive) or remove (negative)"},
                   "reason": {"type": "string", "description": "Reason for adjustment"}}),
            _tool("get_full_inventory",
                  "Get inventory snapshot for all products.",
                  {}, required=[]),
        ]

    async def call_tool(self, name: str, args: dict) -> str:
        conn = get_connection(self.db_path)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        try:
            if name == "check_stock":
                row = conn.execute("""
                    SELECT i.*, p.name FROM inventory i
                    JOIN products p ON i.product_id = p.id
                    WHERE i.product_id = ?
                """, (args["product_id"],)).fetchone()
                if not row:
                    return json.dumps({"error": "Product not found"})
                d = dict(row)
                d["status"] = "LOW" if d["quantity"] <= d["reorder_level"] else "OK"
                return json.dumps(d)

            if name == "check_multiple_stock":
                placeholders = ",".join("?" * len(args["product_ids"]))
                rows = conn.execute(f"""
                    SELECT i.*, p.name FROM inventory i
                    JOIN products p ON i.product_id = p.id
                    WHERE i.product_id IN ({placeholders})
                """, args["product_ids"]).fetchall()
                result = []
                for r in rows:
                    d = dict(r)
                    d["status"] = "LOW" if d["quantity"] <= d["reorder_level"] else "OK"
                    result.append(d)
                return json.dumps(result)

            if name == "get_low_stock_alerts":
                rows = conn.execute("""
                    SELECT i.product_id, p.name, i.quantity, i.reorder_level
                    FROM inventory i JOIN products p ON i.product_id = p.id
                    WHERE i.quantity <= i.reorder_level
                    ORDER BY (i.quantity - i.reorder_level)
                """).fetchall()
                return json.dumps([dict(r) for r in rows])

            if name == "update_stock":
                conn.execute("""
                    UPDATE inventory
                    SET quantity = MAX(0, quantity + ?), last_updated = ?
                    WHERE product_id = ?
                """, (args["delta"], now, args["product_id"]))
                conn.commit()
                row = conn.execute(
                    "SELECT quantity FROM inventory WHERE product_id = ?",
                    (args["product_id"],),
                ).fetchone()
                return json.dumps({"product_id": args["product_id"], "new_quantity": row["quantity"] if row else 0})

            if name == "get_full_inventory":
                rows = conn.execute("""
                    SELECT i.product_id, p.name, i.quantity, i.reorder_level, i.last_updated,
                           CASE WHEN i.quantity <= i.reorder_level THEN 'LOW' ELSE 'OK' END as status
                    FROM inventory i JOIN products p ON i.product_id = p.id
                    ORDER BY status DESC, p.name
                """).fetchall()
                return json.dumps([dict(r) for r in rows])

        finally:
            conn.close()
        return json.dumps({"error": f"Unknown tool: {name}"})
