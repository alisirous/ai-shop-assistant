"""Tools layer: the real actions the agent can take.

These three functions are what turn the demo from a FAQ bot into an agent. Each
one reads or writes the live catalog through the configured backend (SQLite or
a Google Sheet - see app/catalog.py) and returns a plain dict that is easy to
serialize back to Claude as a tool result.

  check_stock(product_name)                  -> current stock for a product
  get_order(order_id)                         -> status + details of an order
  create_order(product_name, quantity, name)  -> places an order, adjusts stock

Design choices that matter for a believable demo:
  - Product lookup is forgiving: customers type "x100" or "run earbuds", not
    the exact catalog name. We match case-insensitively, fall back to a partial
    match, and report ambiguity instead of guessing when several products fit.
  - Every function returns {"ok": True/False, ...}. On failure it includes a
    human-readable "error" and a machine-readable "reason" so the agent can
    explain the problem accurately without inventing details.
  - The matching/validation logic lives here and works on plain product dicts,
    so it is identical no matter which backend supplies the catalog.

Run a standalone test of all three (against the active backend):
    python -m app.tools
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.catalog import get_backend

# Return window in days. Mirrors the published policy in
# data/policies/returns.txt ("within 30 days"). Kept here so the eligibility
# decision is deterministic; the agent still cites the policy text to explain.
RETURN_WINDOW_DAYS = 30


def _days_since(iso_timestamp: str) -> int | None:
    """Whole days between an ISO-8601 timestamp and now (UTC), or None if unparseable."""
    try:
        text = (iso_timestamp or "").strip().replace("Z", "+00:00")
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - moment).days
    except (ValueError, TypeError):
        return None


def _looks_like_email(value: str) -> bool:
    """Lightweight sanity check for an email address (not full RFC validation)."""
    value = value.strip()
    if " " in value or value.count("@") != 1:
        return False
    local, _, domain = value.partition("@")
    return bool(local) and "." in domain and not domain.endswith(".")


def _match_product(products: list[dict], product_name: str) -> dict:
    """Resolve a free-text product name to a single catalog entry.

    Operates on a list of product dicts (from any backend). Returns one of:
      {"status": "found", "product": <product dict>}
      {"status": "not_found"}
      {"status": "ambiguous", "candidates": [<name>, ...]}
    """
    query = (product_name or "").strip().lower()
    if not query:
        return {"status": "not_found"}

    # 1) Exact match (case-insensitive) on the display name.
    for product in products:
        if product["name"].lower() == query:
            return {"status": "found", "product": product}

    # 2) Partial match anywhere in the name (also tries the SKU).
    matches = [
        product
        for product in products
        if query in product["name"].lower()
        or query in str(product["sku"]).lower()
    ]

    if not matches:
        return {"status": "not_found"}
    if len(matches) == 1:
        return {"status": "found", "product": matches[0]}
    candidates = sorted(product["name"] for product in matches)
    return {"status": "ambiguous", "candidates": candidates}


def check_stock(product_name: str) -> dict:
    """Return the current stock level for a product.

    On success: {"ok": True, "product": ..., "price": ..., "stock": ...,
                 "in_stock": bool}
    """
    products = get_backend().get_products()
    match = _match_product(products, product_name)

    if match["status"] == "not_found":
        return {
            "ok": False,
            "reason": "product_not_found",
            "error": f"No product matches '{product_name}'.",
        }
    if match["status"] == "ambiguous":
        return {
            "ok": False,
            "reason": "ambiguous_product",
            "error": (
                f"'{product_name}' matches several products. "
                "Please pick one."
            ),
            "candidates": match["candidates"],
        }

    product = match["product"]
    return {
        "ok": True,
        "product": product["name"],
        "sku": product["sku"],
        "price": product["price"],
        "stock": product["stock"],
        "in_stock": product["stock"] > 0,
    }


def get_order(order_id: int) -> dict:
    """Return the status and details of an order by its id."""
    try:
        order_id = int(order_id)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "reason": "invalid_order_id",
            "error": f"'{order_id}' is not a valid order number.",
        }

    row = get_backend().get_order(order_id)

    if row is None:
        return {
            "ok": False,
            "reason": "order_not_found",
            "error": f"No order found with number {order_id}.",
        }

    return {
        "ok": True,
        "order_id": row["order_id"],
        "customer_name": row["customer_name"],
        "customer_email": row.get("customer_email", ""),
        "product": row["product"],
        "quantity": row["quantity"],
        "unit_price": row["unit_price"],
        "total_price": round(row["unit_price"] * row["quantity"], 2),
        "status": row["status"],
        "created_at": row["created_at"],
        "return_reason": row.get("return_reason", ""),
    }


def create_order(
    product_name: str,
    quantity: int,
    customer_name: str,
    customer_email: str = "",
) -> dict:
    """Create an order, decrementing stock. Returns a confirmation or an error.

    Validates the product, the quantity, the customer's name and email, and
    available stock before writing. The email is stored on the order and is
    where the confirmation is sent.
    """
    # Validate the quantity up front.
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "reason": "invalid_quantity",
            "error": f"'{quantity}' is not a valid quantity.",
        }
    if quantity < 1:
        return {
            "ok": False,
            "reason": "invalid_quantity",
            "error": "Quantity must be at least 1.",
        }

    if not (customer_name or "").strip():
        return {
            "ok": False,
            "reason": "missing_customer_name",
            "error": "A customer name is required to place an order.",
        }

    email = (customer_email or "").strip()
    if not email:
        return {
            "ok": False,
            "reason": "missing_customer_email",
            "error": "A customer email is required to send the confirmation.",
        }
    if not _looks_like_email(email):
        return {
            "ok": False,
            "reason": "invalid_customer_email",
            "error": f"'{email}' does not look like a valid email address.",
        }

    backend = get_backend()
    products = backend.get_products()
    match = _match_product(products, product_name)

    if match["status"] == "not_found":
        return {
            "ok": False,
            "reason": "product_not_found",
            "error": f"No product matches '{product_name}'.",
        }
    if match["status"] == "ambiguous":
        return {
            "ok": False,
            "reason": "ambiguous_product",
            "error": (
                f"'{product_name}' matches several products. "
                "Please pick one."
            ),
            "candidates": match["candidates"],
        }

    product = match["product"]
    if product["stock"] < quantity:
        return {
            "ok": False,
            "reason": "insufficient_stock",
            "error": (
                f"Only {product['stock']} unit(s) of "
                f"{product['name']} are in stock; "
                f"{quantity} were requested."
            ),
            "product": product["name"],
            "available": product["stock"],
        }

    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Append the order and reduce stock (atomically per backend).
    order_id = backend.persist_order(
        product, quantity, customer_name.strip(), email, "Processing", created_at
    )

    unit_price = product["price"]
    return {
        "ok": True,
        "order_id": order_id,
        "customer_name": customer_name.strip(),
        "customer_email": email,
        "product": product["name"],
        "quantity": quantity,
        "unit_price": unit_price,
        "total_price": round(unit_price * quantity, 2),
        "status": "Processing",
        "created_at": created_at,
    }


def get_receipt(order_id: int) -> dict:
    """Build a structured receipt for an existing order.

    Reuses get_order (so it works in both backends) and reshapes it into a
    tidy invoice the UI renders as a receipt block. On a bad/missing id it
    returns the same error shape get_order does.
    """
    order = get_order(order_id)
    if not order.get("ok"):
        return order

    receipt = {
        "store": "VoltShop",
        "order_id": order["order_id"],
        "date": order["created_at"],
        "customer_name": order["customer_name"],
        "status": order["status"],
        "items": [
            {
                "product": order["product"],
                "quantity": order["quantity"],
                "unit_price": order["unit_price"],
                "line_total": round(order["unit_price"] * order["quantity"], 2),
            }
        ],
        "total": order["total_price"],
    }
    return {"ok": True, "receipt": receipt}


def create_return(order_id: int, reason: str = "") -> dict:
    """Request a return for an order, enforcing the return-window policy.

    Flow: confirm the order exists -> require a reason -> check it against the
    return window (RETURN_WINDOW_DAYS, which mirrors the published policy). If
    eligible, persist the return (status -> "Return requested" + the reason) and
    confirm; if not, decline with the day count and window so the agent can
    explain, citing the policy. Never changes the order when ineligible.
    """
    order = get_order(order_id)
    if not order.get("ok"):
        return order  # invalid id / not found - same error shape

    reason = (reason or "").strip()
    if not reason:
        return {
            "ok": False,
            "reason": "missing_reason",
            "error": "A reason is needed to start a return.",
            "order_id": order["order_id"],
        }

    days = _days_since(order["created_at"])
    eligible = days is None or days <= RETURN_WINDOW_DAYS

    if not eligible:
        # Outside the window: review only, do NOT change the order.
        return {
            "ok": True,
            "eligible": False,
            "order_id": order["order_id"],
            "product": order["product"],
            "days_since_order": days,
            "window_days": RETURN_WINDOW_DAYS,
            "status": order["status"],
        }

    updated = get_backend().update_order_status(
        order["order_id"], "Return requested", reason
    )
    if not updated:
        return {
            "ok": False,
            "reason": "update_failed",
            "error": f"Could not update order #{order['order_id']}.",
        }

    return {
        "ok": True,
        "eligible": True,
        "order_id": order["order_id"],
        "product": order["product"],
        "reason": reason,
        "status": "Return requested",
        "days_since_order": days,
        "window_days": RETURN_WINDOW_DAYS,
    }


def _run_demo() -> None:
    """Exercise each tool, including the edge cases that matter for a demo."""
    import json

    def show(label: str, result: dict) -> None:
        print(f"{label}\n  {json.dumps(result, ensure_ascii=True)}\n")

    print("=== check_stock ===")
    show("In stock (exact name):",
         check_stock("VoltSound X100 Wireless Headphones"))
    show("In stock (partial 'x100'):", check_stock("x100"))
    show("Out of stock (Home Smart Speaker):",
         check_stock("Home Smart Speaker"))
    show("Unknown product:", check_stock("flux capacitor"))
    show("Ambiguous ('voltsound'):", check_stock("voltsound"))

    print("=== get_order ===")
    show("Existing order #1:", get_order(1))
    show("Missing order #999:", get_order(999))

    print("=== create_order ===")
    show("Valid order (1x Run20):",
         create_order("Run20", 1, "Test Customer", "test@example.com"))
    show("Missing email:",
         create_order("Run20", 1, "Test Customer"))
    show("Out-of-stock order (Home Smart Speaker):",
         create_order("Home Smart Speaker", 1, "Test Customer", "test@example.com"))
    show("Too many requested (9999x X100):",
         create_order("x100", 9999, "Test Customer", "test@example.com"))
    show("Unknown product:",
         create_order("flux capacitor", 1, "Test Customer", "test@example.com"))


if __name__ == "__main__":
    _run_demo()
