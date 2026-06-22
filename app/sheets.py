"""Google Sheets backend: a real external integration.

When CATALOG_BACKEND=sheets, the agent reads its product catalog *live* from a
Google Sheet and writes new orders back to it. A non-technical store owner can
edit the catalog or stock levels in a spreadsheet they already know, and the
agent reflects those edits on the very next question - no redeploy, no code.

This is a genuine integration: it authenticates to Google with a service
account and makes real Google Sheets API calls (read products, append orders,
update stock). Nothing here is mocked.

The spreadsheet has two tabs:
  Products: sku | name | category | specs | price | stock
  Orders:   order_id | customer_name | product_sku | product_name |
            quantity | unit_price | status | created_at

Command-line helpers (after configuring .env and sharing the sheet):
    python -m app.sheets check   # connect and list the live catalog
    python -m app.sheets push    # (re)fill the sheet from the demo seed data
"""

from __future__ import annotations

import os
import sys

from app.config import (
    GOOGLE_ORDERS_WORKSHEET,
    GOOGLE_PRODUCTS_WORKSHEET,
    GOOGLE_SERVICE_ACCOUNT_FILE,
    GOOGLE_SHEET_ID,
)

PRODUCT_HEADERS = ["sku", "name", "category", "specs", "price", "stock"]
ORDER_HEADERS = [
    "order_id",
    "customer_name",
    "customer_email",
    "product_sku",
    "product_name",
    "quantity",
    "unit_price",
    "status",
    "created_at",
    "return_reason",
]


def _open_spreadsheet():
    """Authenticate with the service account and open the configured sheet.

    Raises a clear, actionable RuntimeError for the common setup mistakes
    (gspread missing, config not set, key file absent, sheet not shared).
    """
    try:
        import gspread
    except ImportError as exc:  # pragma: no cover - depends on install
        raise RuntimeError(
            "gspread is not installed. Run: pip install -r requirements.txt"
        ) from exc

    if not GOOGLE_SHEET_ID:
        raise RuntimeError(
            "GOOGLE_SHEET_ID is not set. Add it to .env (the long id in your "
            "sheet's URL between /d/ and /edit)."
        )
    if not os.path.exists(GOOGLE_SERVICE_ACCOUNT_FILE):
        raise RuntimeError(
            f"Service-account key not found at '{GOOGLE_SERVICE_ACCOUNT_FILE}'. "
            "Download it from the Google Cloud console and save it there (or "
            "set GOOGLE_SERVICE_ACCOUNT_FILE in .env)."
        )

    try:
        client = gspread.service_account(filename=GOOGLE_SERVICE_ACCOUNT_FILE)
        return client.open_by_key(GOOGLE_SHEET_ID)
    except Exception as exc:  # gspread raises various API errors
        raise RuntimeError(
            f"Could not open the Google Sheet ({exc}). Check that the sheet id "
            "is correct and that the sheet is shared (Editor) with the "
            "service account's client_email."
        ) from exc


class SheetsBackend:
    """Catalog/orders backend backed by a live Google Sheet."""

    def __init__(self) -> None:
        # Connection is opened lazily on first use so merely selecting this
        # backend (e.g. importing the app) never requires Google connectivity.
        self._ss = None

    @property
    def ss(self):
        if self._ss is None:
            self._ss = _open_spreadsheet()
        return self._ss

    def _products_ws(self):
        return self.ss.worksheet(GOOGLE_PRODUCTS_WORKSHEET)

    def _orders_ws(self):
        return self.ss.worksheet(GOOGLE_ORDERS_WORKSHEET)

    # --- reads ---------------------------------------------------------------
    def get_products(self) -> list[dict]:
        """Read the catalog live from the Products tab."""
        products: list[dict] = []
        for row in self._products_ws().get_all_records():
            sku = str(row.get("sku", "")).strip()
            if not sku:
                continue  # skip blank/spacer rows
            products.append(
                {
                    "sku": sku,
                    "name": str(row.get("name", "")).strip(),
                    "category": str(row.get("category", "")).strip(),
                    "specs": str(row.get("specs", "")).strip(),
                    "price": _to_float(row.get("price")),
                    "stock": _to_int(row.get("stock")),
                }
            )
        return products

    def get_order(self, order_id: int) -> dict | None:
        """Find a single order by id in the Orders tab."""
        target = str(order_id).strip()
        for row in self._orders_ws().get_all_records():
            if str(row.get("order_id", "")).strip() == target:
                return {
                    "order_id": _to_int(row.get("order_id")),
                    "customer_name": str(row.get("customer_name", "")),
                    "customer_email": str(row.get("customer_email", "")),
                    "product": str(row.get("product_name", "")),
                    "quantity": _to_int(row.get("quantity")),
                    "unit_price": _to_float(row.get("unit_price")),
                    "status": str(row.get("status", "")),
                    "created_at": str(row.get("created_at", "")),
                    "return_reason": str(row.get("return_reason", "")),
                }
        return None

    # --- writes --------------------------------------------------------------
    def persist_order(
        self,
        product: dict,
        quantity: int,
        customer_name: str,
        customer_email: str,
        status: str,
        created_at: str,
    ) -> int:
        """Append the order row and decrement the product's stock, live.

        The row is written to match the sheet's ACTUAL header order, so it stays
        correct even if the Orders tab predates the customer_email column (that
        value is simply dropped until the sheet is re-pushed with the new header).
        """
        orders_ws = self._orders_ws()

        # Next order id = highest existing id + 1.
        max_id = 0
        for row in orders_ws.get_all_records():
            max_id = max(max_id, _to_int(row.get("order_id")))
        order_id = max_id + 1

        values = {
            "order_id": order_id,
            "customer_name": customer_name,
            "customer_email": customer_email,
            "product_sku": product["sku"],
            "product_name": product["name"],
            "quantity": quantity,
            "unit_price": product["price"],
            "status": status,
            "created_at": created_at,
            "return_reason": "",
        }
        headers = orders_ws.row_values(1) or ORDER_HEADERS
        orders_ws.append_row(
            [values.get(h, "") for h in headers],
            value_input_option="USER_ENTERED",
        )
        self._decrement_stock(product["sku"], quantity)
        return order_id

    def update_order_status(
        self, order_id: int, status: str, return_reason: str = ""
    ) -> bool:
        """Update the status (and return reason) of an order row, live.

        Header-aware: only writes the return_reason column if the sheet has one.
        Returns True if the order row was found and updated.
        """
        ws = self._orders_ws()
        headers = ws.row_values(1)
        try:
            id_col = headers.index("order_id") + 1
        except ValueError:
            return False

        target = str(order_id)
        for row_idx, value in enumerate(ws.col_values(id_col)[1:], start=2):
            if str(value).strip() == target:
                ws.update_cell(row_idx, headers.index("status") + 1, status)
                if return_reason and "return_reason" in headers:
                    ws.update_cell(
                        row_idx, headers.index("return_reason") + 1, return_reason
                    )
                return True
        return False

    def _decrement_stock(self, sku: str, quantity: int) -> None:
        """Subtract `quantity` from the stock cell of the matching product."""
        ws = self._products_ws()
        headers = ws.row_values(1)
        try:
            sku_col = headers.index("sku") + 1
            stock_col = headers.index("stock") + 1
        except ValueError:
            return  # malformed sheet - leave it alone rather than corrupt it

        skus = ws.col_values(sku_col)
        # Data rows start at row 2 (row 1 is the header).
        for row_idx, value in enumerate(skus[1:], start=2):
            if str(value).strip() == sku:
                current = _to_int(ws.cell(row_idx, stock_col).value)
                ws.update_cell(row_idx, stock_col, max(current - quantity, 0))
                return


# --- small coercion helpers (sheet cells arrive as strings) ------------------
def _to_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _to_int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


# --- setup / inspection CLI --------------------------------------------------
def _ensure_ws(ss, title: str):
    """Return the named worksheet, creating it if it does not exist."""
    try:
        return ss.worksheet(title)
    except Exception:
        return ss.add_worksheet(title=title, rows=100, cols=20)


def _seed_rows():
    """Build Products and Orders rows from the demo seed data (single source)."""
    from app.seed import PRODUCTS, SAMPLE_ORDERS

    product_rows = [list(p) for p in PRODUCTS]  # sku,name,category,specs,price,stock

    price_by_sku = {p[0]: p[4] for p in PRODUCTS}
    name_by_sku = {p[0]: p[1] for p in PRODUCTS}
    order_rows = []
    for i, (customer, sku, qty, status, created_at) in enumerate(
        SAMPLE_ORDERS, start=1
    ):
        # Seeded orders have no collected email and no return reason -> blanks.
        order_rows.append(
            [i, customer, "", sku, name_by_sku[sku], qty, price_by_sku[sku],
             status, created_at, ""]
        )
    return product_rows, order_rows


def push() -> None:
    """(Re)populate the Google Sheet with the demo catalog and sample orders."""
    backend = SheetsBackend()
    ss = backend.ss

    product_rows, order_rows = _seed_rows()

    prod_ws = _ensure_ws(ss, GOOGLE_PRODUCTS_WORKSHEET)
    prod_ws.clear()
    prod_ws.update(
        values=[PRODUCT_HEADERS] + product_rows,
        range_name="A1",
        value_input_option="USER_ENTERED",
    )

    ord_ws = _ensure_ws(ss, GOOGLE_ORDERS_WORKSHEET)
    ord_ws.clear()
    ord_ws.update(
        values=[ORDER_HEADERS] + order_rows,
        range_name="A1",
        value_input_option="USER_ENTERED",
    )

    print(f"Pushed to Google Sheet '{ss.title}':")
    print(f"  Products: {len(product_rows)} rows -> '{GOOGLE_PRODUCTS_WORKSHEET}'")
    print(f"  Orders:   {len(order_rows)} rows -> '{GOOGLE_ORDERS_WORKSHEET}'")


def check() -> None:
    """Connect and print the live catalog, proving the integration works."""
    backend = SheetsBackend()
    products = backend.get_products()
    print(f"Connected to Google Sheet '{backend.ss.title}'.")
    print(f"Products read live: {len(products)}")
    for p in products[:5]:
        print(
            f"  {p['sku']:12} {p['name'][:34]:34} "
            f"${p['price']:>8.2f}  stock={p['stock']}"
        )
    if len(products) > 5:
        print(f"  ... and {len(products) - 5} more")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "check"
    if command == "push":
        push()
    elif command == "check":
        check()
    else:
        print("Usage: python -m app.sheets [check|push]")
        sys.exit(1)
