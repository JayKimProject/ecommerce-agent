"""Tests for the database layer — no API calls."""
import tempfile
from pathlib import Path

import pytest

from ecommerce_agent.database import init_db, get_connection


@pytest.fixture
def db_path():
    with tempfile.TemporaryDirectory() as tmp:
        yield init_db(Path(tmp) / "test.db")


def test_init_creates_tables(db_path):
    conn = get_connection(db_path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"products", "categories", "customers", "orders", "order_items", "inventory", "support_tickets", "promotions"}.issubset(tables)
    conn.close()


def test_seed_products(db_path):
    conn = get_connection(db_path)
    count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    assert count >= 16
    conn.close()


def test_seed_categories(db_path):
    conn = get_connection(db_path)
    cats = {r[0] for r in conn.execute("SELECT id FROM categories").fetchall()}
    assert {"CAT001", "CAT002", "CAT003", "CAT004"}.issubset(cats)
    conn.close()


def test_seed_inventory_matches_products(db_path):
    conn = get_connection(db_path)
    prod_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    inv_count  = conn.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
    assert inv_count == prod_count
    conn.close()


def test_seed_promotions(db_path):
    conn = get_connection(db_path)
    count = conn.execute("SELECT COUNT(*) FROM promotions").fetchone()[0]
    assert count >= 2
    conn.close()


def test_low_stock_item_exists(db_path):
    conn = get_connection(db_path)
    low = conn.execute(
        "SELECT COUNT(*) FROM inventory WHERE quantity <= reorder_level"
    ).fetchone()[0]
    assert low >= 1, "Expected at least one low-stock item in seed data"
    conn.close()
