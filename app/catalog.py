"""Catalog/orders data layer with pluggable backends.

The agent's tools (`check_stock`, `get_order`, `create_order`) and the RAG
indexer read the catalog and orders through a single, small backend interface.
That decoupling is what lets the same agent run on completely different data
sources without changing the agent loop, the tool schemas, or the chat UI.

Two backends are available, chosen by the CATALOG_BACKEND env var:
  - "sqlite" (default): the local SQLite database in app/db.py. Zero setup.
  - "sheets":           a live Google Sheet (app/sheets.py). A real external
                        integration - the agent reads the catalog live and
                        writes orders back to the spreadsheet.

Every backend speaks the same three primitives and returns plain dicts so the
tools layer stays backend-agnostic:
  get_products()    -> [{sku, name, category, specs, price, stock}, ...]
  get_order(id)     -> {order_id, customer_name, product, quantity,
                        unit_price, status, created_at} | None
  persist_order(..) -> new order id (appends the order and decrements stock)
"""

from __future__ import annotations

from typing import Protocol

from app.config import CATALOG_BACKEND
from app.db import get_connection


class CatalogBackend(Protocol):
    """The interface every catalog backend implements."""

    def get_products(self) -> list[dict]: ...

    def get_order(self, order_id: int) -> dict | None: ...

    def persist_order(
        self,
        product: dict,
        quantity: int,
        customer_name: str,
        customer_email: str,
        status: str,
        created_at: str,
    ) -> int: ...

    def update_order_status(
        self, order_id: int, status: str, return_reason: str = ""
    ) -> bool: ...


class SqliteBackend:
    """Default backend: reads and writes the local SQLite database."""

    def get_products(self) -> list[dict]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT sku, name, category, specs, price, stock "
                "FROM products ORDER BY sku"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_order(self, order_id: int) -> dict | None:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT o.id, o.customer_name, o.customer_email, o.quantity, "
                "o.status, o.created_at, o.return_reason, "
                "p.name AS product_name, p.price AS unit_price "
                "FROM orders o JOIN products p ON o.product_id = p.id "
                "WHERE o.id = ?",
                (order_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "order_id": row["id"],
            "customer_name": row["customer_name"],
            "customer_email": row["customer_email"],
            "product": row["product_name"],
            "quantity": row["quantity"],
            "unit_price": row["unit_price"],
            "status": row["status"],
            "created_at": row["created_at"],
            "return_reason": row["return_reason"],
        }

    def persist_order(
        self,
        product: dict,
        quantity: int,
        customer_name: str,
        customer_email: str,
        status: str,
        created_at: str,
    ) -> int:
        with get_connection() as conn:
            prow = conn.execute(
                "SELECT id FROM products WHERE sku = ?", (product["sku"],)
            ).fetchone()
            product_id = prow["id"]
            cursor = conn.execute(
                "INSERT INTO orders (customer_name, customer_email, product_id, "
                "quantity, status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (customer_name, customer_email, product_id, quantity, status,
                 created_at),
            )
            conn.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ?",
                (quantity, product_id),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def update_order_status(
        self, order_id: int, status: str, return_reason: str = ""
    ) -> bool:
        """Update an order's status (and return reason). True if a row changed."""
        with get_connection() as conn:
            cursor = conn.execute(
                "UPDATE orders SET status = ?, return_reason = ? WHERE id = ?",
                (status, return_reason, order_id),
            )
            conn.commit()
            return cursor.rowcount > 0


# The backend is created once and reused. SheetsBackend is imported lazily so
# the SQLite path never needs gspread installed or any Google config present.
_backend: CatalogBackend | None = None


def get_backend() -> CatalogBackend:
    """Return the configured catalog backend, creating it once on first use."""
    global _backend
    if _backend is None:
        if CATALOG_BACKEND == "sheets":
            from app.sheets import SheetsBackend

            _backend = SheetsBackend()
        else:
            _backend = SqliteBackend()
    return _backend


def active_backend_name() -> str:
    """Human-readable name of the active backend (for /health, logging)."""
    return "sheets" if CATALOG_BACKEND == "sheets" else "sqlite"
