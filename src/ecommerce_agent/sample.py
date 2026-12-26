"""Sample chat replies for when no API key is set. Text only: nothing here touches the database."""
from __future__ import annotations

import re

_ACTION = re.compile(r"\b(order|buy|purchase|refund|cancel|return|track|ship|deliver|ticket|yes)", re.I)
_SALE = re.compile(r"\b(sale|deal|discount|offer|promotion)", re.I)
_STOCK = {"in_stock": "in stock", "low": "low in stock", "out": "out of stock"}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 3 or w.isdigit()}


def _describe(product: dict) -> str:
    price = f"${product['sale_price']:,.2f}"
    if product["sale_price"] < product["price"]:
        price += f" on sale (list price ${product['price']:,.2f})"
    return f"- {product['name']}: {price}, {_STOCK[product['stock_status']]}"


def sample_reply(message: str, products: list[dict]) -> str:
    """A canned answer built from the product list. Must never claim that something was done."""
    if _ACTION.search(message):
        return ("Sample reply: nothing was ordered, changed or refunded. "
                "Once the store has an API key, its agents can handle this request.")
    if _SALE.search(message):
        found = [p for p in products if p["sale_price"] < p["price"]]
        intro = "these products are on sale today."
    else:
        asked = _words(message)
        scores = [(len(asked & _words(p["name"])), p) for p in products]
        best = max((score for score, _ in scores), default=0)
        found = [p for score, p in scores if best and score == best]
        intro = "here is what the product list says."
    if not found:
        return ("Sample reply: once the store has an API key, its agents will answer this. "
                "For now, try asking about a product by name or what is on sale.")
    return "\n".join([f"Sample reply: {intro}", *map(_describe, found[:5])])
