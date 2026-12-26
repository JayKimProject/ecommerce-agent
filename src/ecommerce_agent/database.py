"""
SQLite database layer — schema creation, seed data, and query helpers.
All agents share one DB file; each opens its own connection.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

DEFAULT_DB = Path.home() / ".ecommerce_agent" / "store.db"

# ── Schema ─────────────────────────────────────────────────────────────────

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS categories (
    id   TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT
);

CREATE TABLE IF NOT EXISTS products (
    id          TEXT PRIMARY KEY,
    category_id TEXT REFERENCES categories(id),
    name        TEXT NOT NULL,
    description TEXT,
    price       REAL NOT NULL,
    is_active   INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS customers (
    id         TEXT PRIMARY KEY,
    email      TEXT UNIQUE NOT NULL,
    name       TEXT NOT NULL,
    phone      TEXT,
    address    TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS orders (
    id               TEXT PRIMARY KEY,
    customer_id      TEXT REFERENCES customers(id),
    status           TEXT DEFAULT 'processing',
    shipping_address TEXT,
    created_at       TEXT DEFAULT (datetime('now')),
    updated_at       TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS order_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   TEXT REFERENCES orders(id),
    product_id TEXT REFERENCES products(id),
    quantity   INTEGER NOT NULL,
    price      REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS inventory (
    product_id    TEXT PRIMARY KEY REFERENCES products(id),
    quantity      INTEGER DEFAULT 0,
    reorder_level INTEGER DEFAULT 5,
    last_updated  TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS support_tickets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id TEXT REFERENCES customers(id),
    order_id    TEXT REFERENCES orders(id),
    subject     TEXT NOT NULL,
    description TEXT,
    status      TEXT DEFAULT 'open',
    resolution  TEXT,
    created_at  TEXT DEFAULT (datetime('now')),
    updated_at  TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS promotions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    description      TEXT,
    discount_percent REAL NOT NULL,
    start_date       TEXT,
    end_date         TEXT,
    category_id      TEXT,
    is_active        INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS refunds (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   TEXT NOT NULL REFERENCES orders(id),
    amount     REAL NOT NULL CHECK (amount > 0),
    reason     TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

-- One row per cart checkout, so a repeated request finds its order instead of placing another
CREATE TABLE IF NOT EXISTS order_requests (
    idempotency_key TEXT PRIMARY KEY,
    order_id        TEXT NOT NULL REFERENCES orders(id),
    request         TEXT NOT NULL,
    created_at      TEXT DEFAULT (datetime('now'))
);
"""

# ── Seed data ──────────────────────────────────────────────────────────────

def _seed(conn: sqlite3.Connection) -> None:
    now = datetime.utcnow()
    fmt = "%Y-%m-%d %H:%M:%S"
    date_fmt = "%Y-%m-%d"

    # categories
    conn.executemany("INSERT OR IGNORE INTO categories VALUES (?,?,?)", [
        ("CAT001", "Electronics",    "Gadgets, computers, and accessories"),
        ("CAT002", "Clothing",       "Apparel for all occasions"),
        ("CAT003", "Books",          "Fiction, non-fiction, and reference"),
        ("CAT004", "Home & Garden",  "Furniture, decor, and outdoor"),
    ])

    # products
    conn.executemany("INSERT OR IGNORE INTO products VALUES (?,?,?,?,?,?)", [
        # Electronics
        ("PROD001","CAT001","ASUS TUF Gaming Laptop F15","15.6\" FHD, RTX 3060, 16GB RAM, 512GB SSD",749.99,1),
        ("PROD002","CAT001","Acer Nitro 5","15.6\" FHD, RTX 3050, 8GB RAM, 256GB SSD",599.99,1),
        ("PROD003","CAT001","Sony WH-1000XM5","Industry-leading noise cancelling headphones",348.00,1),
        ("PROD004","CAT001","Samsung 65\" 4K QLED TV","65 inch QLED 4K Smart TV with HDR",997.99,1),
        ("PROD005","CAT001","Apple iPad Air","M2 chip, 10.9-inch Liquid Retina display, 256GB",749.00,1),
        # Clothing
        ("PROD006","CAT002","Nike Air Max 270","Men's running shoes with Air Max unit",130.00,1),
        ("PROD007","CAT002","Levi's 501 Jeans","Classic straight-fit jeans, stonewash blue",68.00,1),
        ("PROD008","CAT002","Patagonia Better Sweater","Fleece jacket, recycled materials",139.00,1),
        ("PROD009","CAT002","Hanes Premium T-Shirt 5-Pack","Everyday comfort tees, assorted colors",29.99,1),
        # Books
        ("PROD010","CAT003","Atomic Habits","James Clear — build good habits, break bad ones",13.99,1),
        ("PROD011","CAT003","The Pragmatic Programmer","20th Anniversary Edition — software craftsmanship",44.99,1),
        ("PROD012","CAT003","Dune","Frank Herbert's sci-fi masterpiece",9.99,1),
        ("PROD013","CAT003","Designing Data-Intensive Applications","O'Reilly — distributed systems deep dive",54.99,1),
        # Home & Garden
        ("PROD014","CAT004","Dyson V15 Detect","Cordless vacuum with laser dust detection",649.99,1),
        ("PROD015","CAT004","Instant Pot Duo 7-in-1","6 Quart electric pressure cooker",89.99,1),
        ("PROD016","CAT004","IKEA KALLAX Shelf","4x4 cube storage unit, white",229.00,1),
    ])

    # customers
    conn.executemany("INSERT OR IGNORE INTO customers VALUES (?,?,?,?,?,?)", [
        ("CUST001","alice@example.com","Alice Johnson","555-0101","123 Maple St, Austin TX 78701",  (now-timedelta(days=400)).strftime(fmt)),
        ("CUST002","bob@example.com",  "Bob Smith",   "555-0102","456 Oak Ave, Seattle WA 98101",  (now-timedelta(days=300)).strftime(fmt)),
        ("CUST003","carol@example.com","Carol White", "555-0103","789 Pine Rd, Chicago IL 60601",   (now-timedelta(days=250)).strftime(fmt)),
        ("CUST004","dave@example.com", "Dave Brown",  "555-0104","321 Elm St, Miami FL 33101",      (now-timedelta(days=200)).strftime(fmt)),
        ("CUST005","eve@example.com",  "Eve Davis",   "555-0105","654 Cedar Blvd, Denver CO 80201", (now-timedelta(days=150)).strftime(fmt)),
        ("CUST006","frank@example.com","Frank Miller", "555-0106","987 Birch Ln, Boston MA 02101",  (now-timedelta(days=100)).strftime(fmt)),
        ("CUST007","grace@example.com","Grace Wilson", "555-0107","246 Walnut Dr, Portland OR 97201",(now-timedelta(days=80)).strftime(fmt)),
        ("CUST008","henry@example.com","Henry Lee",    "555-0108","135 Spruce Way, NYC NY 10001",   (now-timedelta(days=60)).strftime(fmt)),
    ])

    # orders + items
    orders = [
        ("ORD001","CUST001","delivered",(now-timedelta(days=90)).strftime(fmt)),
        ("ORD002","CUST002","delivered",(now-timedelta(days=60)).strftime(fmt)),
        ("ORD003","CUST003","shipped",  (now-timedelta(days=10)).strftime(fmt)),
        ("ORD004","CUST004","processing",(now-timedelta(days=2)).strftime(fmt)),
        ("ORD005","CUST001","delivered",(now-timedelta(days=45)).strftime(fmt)),
        ("ORD006","CUST005","cancelled",(now-timedelta(days=30)).strftime(fmt)),
        ("ORD007","CUST006","shipped",  (now-timedelta(days=5)).strftime(fmt)),
        ("ORD008","CUST007","processing",(now-timedelta(days=1)).strftime(fmt)),
        ("ORD009","CUST008","delivered",(now-timedelta(days=20)).strftime(fmt)),
        ("ORD010","CUST002","processing",(now-timedelta(days=1)).strftime(fmt)),
    ]
    for o in orders:
        conn.execute(
            "INSERT OR IGNORE INTO orders(id,customer_id,status,shipping_address,created_at) VALUES (?,?,?,?,?)",
            (o[0], o[1], o[2], f"Ship to customer {o[1]}", o[3]),
        )

    items = [
        ("ORD001","PROD001",1,749.99), ("ORD001","PROD003",1,348.00),
        ("ORD002","PROD007",2,68.00),  ("ORD002","PROD009",1,29.99),
        ("ORD003","PROD004",1,997.99),
        ("ORD004","PROD005",1,749.00), ("ORD004","PROD010",1,13.99),
        ("ORD005","PROD015",1,89.99),  ("ORD005","PROD016",1,229.00),
        ("ORD006","PROD002",1,599.99),
        ("ORD007","PROD006",1,130.00), ("ORD007","PROD008",1,139.00),
        ("ORD008","PROD011",1,44.99),  ("ORD008","PROD013",1,54.99),
        ("ORD009","PROD014",1,649.99),
        ("ORD010","PROD012",3,9.99),
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO order_items(order_id,product_id,quantity,price) VALUES (?,?,?,?)",
        items,
    )

    # inventory
    conn.executemany("INSERT OR IGNORE INTO inventory VALUES (?,?,?,?)", [
        ("PROD001",5,3,  now.strftime(fmt)),
        ("PROD002",8,5,  now.strftime(fmt)),
        ("PROD003",20,10,now.strftime(fmt)),
        ("PROD004",3,2,  now.strftime(fmt)),
        ("PROD005",7,4,  now.strftime(fmt)),
        ("PROD006",30,10,now.strftime(fmt)),
        ("PROD007",25,10,now.strftime(fmt)),
        ("PROD008",12,6, now.strftime(fmt)),
        ("PROD009",50,20,now.strftime(fmt)),
        ("PROD010",100,30,now.strftime(fmt)),
        ("PROD011",40,15,now.strftime(fmt)),
        ("PROD012",75,20,now.strftime(fmt)),
        ("PROD013",35,10,now.strftime(fmt)),
        ("PROD014",2,3,  now.strftime(fmt)),   # low stock!
        ("PROD015",15,8, now.strftime(fmt)),
        ("PROD016",6,4,  now.strftime(fmt)),
    ])

    # support tickets
    conn.executemany(
        "INSERT OR IGNORE INTO support_tickets(id,customer_id,order_id,subject,description,status,resolution,created_at) VALUES (?,?,?,?,?,?,?,?)",
        [
            (1,"CUST001","ORD001","Headphones crackling","Left ear has crackling sound after 2 weeks","open",   None, (now-timedelta(days=5)).strftime(fmt)),
            (2,"CUST002","ORD002","Wrong size jeans",    "Ordered M but received S","resolved","Replacement shipped",(now-timedelta(days=55)).strftime(fmt)),
            (3,"CUST003","ORD003","Delivery delayed",    "Tracking shows no movement for 3 days","open",   None, (now-timedelta(days=2)).strftime(fmt)),
            (4,"CUST006","ORD006","Cancel order",        "Changed my mind before shipment","resolved","Order cancelled, refund in 3-5 days",(now-timedelta(days=29)).strftime(fmt)),
        ],
    )

    # promotions
    conn.executemany(
        "INSERT OR IGNORE INTO promotions(id,name,description,discount_percent,start_date,end_date,category_id,is_active) VALUES (?,?,?,?,?,?,?,?)",
        [
            (1,"Summer Electronics Sale","15% off all electronics",15.0, (now-timedelta(days=5)).strftime(date_fmt), (now+timedelta(days=25)).strftime(date_fmt),"CAT001",1),
            (2,"Book Lovers Week",       "20% off all books",      20.0, (now-timedelta(days=2)).strftime(date_fmt), (now+timedelta(days=5)).strftime(date_fmt), "CAT003",1),
            (3,"Winter Clearance",       "30% off clothing",       30.0, (now-timedelta(days=30)).strftime(date_fmt),(now-timedelta(days=1)).strftime(date_fmt), "CAT002",0),
        ],
    )


def _repair(conn: sqlite3.Connection) -> None:
    """Undo damage earlier versions did to existing databases on every start."""
    # Seeded orders have one line per product; later copies are duplicates.
    conn.execute("""
        DELETE FROM order_items
        WHERE order_id IN ('ORD001','ORD002','ORD003','ORD004','ORD005',
                           'ORD006','ORD007','ORD008','ORD009','ORD010')
        AND id NOT IN (SELECT MIN(id) FROM order_items GROUP BY order_id, product_id)
    """)
    # Seeded promotion dates were stored as '2026-01-31 %', which SQLite can't parse.
    for col in ("start_date", "end_date"):
        conn.execute(f"UPDATE promotions SET {col} = substr({col}, 1, 10) WHERE {col} LIKE '____-__-__ %'")


# ── Public helpers ─────────────────────────────────────────────────────────

def get_connection(db_path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | str = DEFAULT_DB) -> Path:
    """Create the schema, and seed data only if the DB is new."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = get_connection(path)
    try:
        conn.executescript(SCHEMA)
        conn.execute("BEGIN IMMEDIATE")  # so two processes can't both seed
        if conn.execute("SELECT 1 FROM products LIMIT 1").fetchone():
            _repair(conn)
        else:
            _seed(conn)
        conn.commit()
    finally:
        conn.close()
    return path


def active_promotions(conn: sqlite3.Connection) -> list[dict]:
    """Promotions running today. Every agent and the API must use this one query."""
    rows = conn.execute("""
        SELECT pr.*, c.name as category_name
        FROM promotions pr
        LEFT JOIN categories c ON pr.category_id = c.id
        WHERE pr.is_active = 1
        AND date('now') BETWEEN date(pr.start_date) AND date(pr.end_date)
        ORDER BY pr.id
    """).fetchall()
    return [dict(r) for r in rows]


def best_price(price: float, category_id: str | None, promotions: list[dict]) -> tuple[float, float, str | None]:
    """(unit price, discount percent, promotion name) a customer pays right now.

    Orders and the product list must both use this, so the price shown is the price charged.
    """
    # Best matching promotion only; discounts don't stack
    best = max(
        (p for p in promotions
         if p["category_id"] in (None, category_id) and 0 < p["discount_percent"] < 100),
        key=lambda p: p["discount_percent"],
        default={"discount_percent": 0, "name": None},
    )
    amount = Decimal(str(price)) * (100 - Decimal(str(best["discount_percent"]))) / 100
    amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(amount), best["discount_percent"], best["name"]


def refundable_amount(conn: sqlite3.Connection, order_id: str) -> float:
    """What was paid for an order, less refunds already recorded."""
    paid = conn.execute(
        "SELECT COALESCE(SUM(quantity * price), 0) FROM order_items WHERE order_id = ?", (order_id,)
    ).fetchone()[0]
    refunded = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM refunds WHERE order_id = ?", (order_id,)
    ).fetchone()[0]
    return round(paid - refunded, 2)
