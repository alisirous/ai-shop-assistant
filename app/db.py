"""SQLite layer: schema definition and a small connection helper.

This is the single source of truth for the database structure. The seed script
(`app/seed.py`) calls `init_db()` to create the tables, and the tool functions
(step 4) use `get_connection()` to read and write real data.

The schema is intentionally simple but realistic:

    products  - the store catalog (name, category, specs, price, stock)
    orders    - customer orders (one product per order, to keep the demo clean)

Run a quick check with:
    python -m app.db
"""

import sqlite3

from app.config import DB_PATH

# --- Schema ------------------------------------------------------------------
# Kept as a single string so the whole structure is visible in one place.
SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    sku       TEXT    NOT NULL UNIQUE,   -- stable product code (e.g. VS-HP-X100)
    name      TEXT    NOT NULL,          -- display name
    category  TEXT    NOT NULL,          -- e.g. Headphones, Laptops, Speakers
    specs     TEXT    NOT NULL,          -- key specs as readable text (used by RAG)
    price     REAL    NOT NULL,          -- price in USD
    stock     INTEGER NOT NULL           -- units currently in stock
);

CREATE TABLE IF NOT EXISTS orders (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_name  TEXT    NOT NULL,
    customer_email TEXT    NOT NULL DEFAULT '',  -- where the confirmation is sent
    product_id     INTEGER NOT NULL REFERENCES products(id),
    quantity       INTEGER NOT NULL,
    status         TEXT    NOT NULL,      -- Processing | Shipped | Delivered | Return requested | ...
    created_at     TEXT    NOT NULL,      -- ISO-8601 timestamp
    return_reason  TEXT    NOT NULL DEFAULT ''  -- set when a return is requested
);
"""


def get_connection() -> sqlite3.Connection:
    """Open a connection to the SQLite database.

    Rows come back as `sqlite3.Row` so callers can use column names
    (e.g. `row["price"]`) instead of positional indexes.
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # Enforce the orders -> products foreign key.
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    """Create the tables if they do not already exist."""
    with get_connection() as conn:
        conn.executescript(SCHEMA)


if __name__ == "__main__":
    # Manual check: create the schema and list the tables.
    init_db()
    with get_connection() as conn:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    print(f"Database ready at: {DB_PATH}")
    print("Tables:", ", ".join(t["name"] for t in tables) or "(none)")
