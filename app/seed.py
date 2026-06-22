"""Seed the VoltShop database with realistic (but invented) demo data.

Running this script:
  1. (re)creates the SQLite schema,
  2. clears any existing rows so re-running is safe and idempotent,
  3. inserts ~15 products and 3 sample orders,
  4. writes 4 short policy documents to `data/policies/` for the RAG step.

All products, prices, and policies are fictional. Nothing here is connected to
a real business.

Run with:
    python -m app.seed
"""

from datetime import datetime, timezone

from app.config import DATA_DIR
from app.db import get_connection, init_db

# --- Catalog -----------------------------------------------------------------
# Each tuple: (sku, name, category, specs, price, stock).
# "specs" is written as natural, readable text because the RAG layer (step 3)
# embeds it directly - so phrasing it the way a customer would think helps
# retrieval ("good for running", "noise cancelling", "long battery life").
PRODUCTS = [
    (
        "VS-HP-X100",
        "VoltSound X100 Wireless Headphones",
        "Headphones",
        "Over-ear wireless headphones with active noise cancelling (ANC), "
        "40-hour battery life, Bluetooth 5.3, USB-C fast charging, and a "
        "foldable design. Great for travel, commuting, and focused work.",
        199.99,
        24,
    ),
    (
        "VS-HP-RUN20",
        "VoltSound Run20 Sport Earbuds",
        "Headphones",
        "Sweat-proof IPX7 wireless earbuds built for running and the gym. "
        "Secure ear-hook fit, 8-hour battery (32 hours with the charging "
        "case), and a quick-charge mode. No active noise cancelling - they "
        "stay aware of your surroundings outdoors.",
        89.99,
        50,
    ),
    (
        "VS-HP-STUDIO",
        "VoltSound Studio Pro Headphones",
        "Headphones",
        "Wired over-ear studio headphones with a flat, neutral sound profile "
        "for music production and mixing. Detachable cable, replaceable velour "
        "ear pads, 250-ohm impedance.",
        149.99,
        12,
    ),
    (
        "VS-SPK-BOOM",
        "VoltSound Boom Portable Speaker",
        "Speakers",
        "Rugged portable Bluetooth speaker with 360-degree sound, IP67 "
        "waterproof and dustproof rating, 20-hour battery, and stereo pairing. "
        "Ideal for the beach, camping, and pool parties.",
        119.99,
        33,
    ),
    (
        "VS-SPK-HOME",
        "VoltSound Home Smart Speaker",
        "Speakers",
        "Wi-Fi smart speaker with built-in voice assistant, multi-room audio, "
        "and warm room-filling sound. Controls smart-home devices and streams "
        "from all major music services.",
        99.99,
        0,
    ),
    (
        "VS-LP-AIR13",
        "VoltBook Air 13 Laptop",
        "Laptops",
        "Ultra-light 13-inch laptop, 1.1 kg, with a fanless ARM processor, "
        "16 GB RAM, 512 GB SSD, and up to 18 hours of battery. Great for "
        "students, writing, and travel.",
        899.00,
        15,
    ),
    (
        "VS-LP-PRO15",
        "VoltBook Pro 15 Laptop",
        "Laptops",
        "15-inch performance laptop with an 8-core CPU, dedicated GPU, 32 GB "
        "RAM, 1 TB SSD, and a high-brightness display. Built for video "
        "editing, 3D work, and gaming.",
        1799.00,
        7,
    ),
    (
        "VS-TB-SLATE",
        "VoltSlate 11 Tablet",
        "Tablets",
        "11-inch tablet with a 120 Hz display, stylus support, 8 GB RAM, "
        "128 GB storage, and all-day battery. Comes with an optional magnetic "
        "keyboard cover (sold separately).",
        449.00,
        20,
    ),
    (
        "VS-PH-NOVA",
        "VoltPhone Nova 5G",
        "Phones",
        "6.5-inch 5G smartphone with a triple camera system, 256 GB storage, "
        "8 GB RAM, 5000 mAh battery, and 65 W fast charging. Water resistant "
        "(IP68).",
        699.00,
        28,
    ),
    (
        "VS-PH-MINI",
        "VoltPhone Mini",
        "Phones",
        "Compact 5.4-inch 5G smartphone that fits one-handed. 128 GB storage, "
        "dual camera, 4000 mAh battery, and wireless charging.",
        499.00,
        18,
    ),
    (
        "VS-WT-PULSE",
        "VoltWatch Pulse Smartwatch",
        "Wearables",
        "Fitness smartwatch with heart-rate and SpO2 sensors, built-in GPS, "
        "sleep tracking, 7-day battery, and 5 ATM water resistance. Tracks "
        "running, cycling, and swimming.",
        179.00,
        40,
    ),
    (
        "VS-WT-BAND",
        "VoltBand Fitness Tracker",
        "Wearables",
        "Slim fitness band with step, heart-rate, and sleep tracking, a "
        "14-day battery, and a bright AMOLED display. Lightweight and "
        "comfortable for all-day and overnight wear.",
        59.99,
        65,
    ),
    (
        "VS-AC-CHG65",
        "VoltCharge 65W GaN Charger",
        "Accessories",
        "Compact 65 W USB-C GaN wall charger with two USB-C ports and one "
        "USB-A port. Fast-charges laptops, phones, and tablets. Foldable "
        "prongs for travel.",
        39.99,
        80,
    ),
    (
        "VS-AC-PWR10",
        "VoltCharge 10000 Power Bank",
        "Accessories",
        "10,000 mAh portable power bank with 20 W USB-C fast charging, dual "
        "outputs, and a slim aluminium body. Recharges a phone about twice on "
        "a single charge.",
        34.99,
        0,
    ),
    (
        "VS-AC-HUB7",
        "VoltHub 7-in-1 USB-C Hub",
        "Accessories",
        "USB-C hub adding HDMI 4K output, three USB-A ports, an SD/microSD "
        "card reader, and 100 W pass-through charging. Plug-and-play, no "
        "drivers needed.",
        49.99,
        45,
    ),
]

# --- Sample orders -----------------------------------------------------------
# Each tuple: (customer_name, product_sku, quantity, status, created_at).
# Referenced by SKU here for readability; resolved to product ids on insert.
SAMPLE_ORDERS = [
    ("Ava Thompson", "VS-HP-X100", 1, "Shipped", "2026-06-02T14:30:00Z"),
    ("Liam Garcia", "VS-LP-AIR13", 1, "Delivered", "2026-05-21T09:15:00Z"),
    ("Noah Patel", "VS-WT-PULSE", 2, "Processing", "2026-06-11T17:45:00Z"),
    # An old, delivered order - outside the 30-day window, so it's handy for
    # demoing a return the agent declines per policy.
    ("Emma Wilson", "VS-AC-HUB7", 1, "Delivered", "2026-03-28T10:00:00Z"),
]

# --- Policy documents --------------------------------------------------------
# Stored as text so the RAG layer can load and embed them alongside the
# catalog. Kept short and concrete - exactly the kind of thing customers ask.
POLICY_DOCS = {
    "returns": """VoltShop Return & Refund Policy

You can return most items within 30 days of delivery for a full refund.
Items must be in their original condition and packaging, with all included
accessories. To start a return, contact support with your order number and
we will email you a prepaid shipping label.

Refunds are issued to your original payment method within 5-7 business days
after we receive and inspect the returned item. Original shipping charges are
non-refundable unless the item arrived damaged or defective.

Opened headphones and earbuds can be returned within 30 days as long as they
are in clean, resellable condition. Software and digital gift cards are final
sale and cannot be returned.
""",
    "shipping": """VoltShop Shipping Policy

We ship across the United States and Canada. Standard shipping is free on all
orders over $50; orders under $50 have a flat $5.99 standard shipping fee.

Estimated delivery times after dispatch:
- Standard shipping: 3-5 business days
- Express shipping: 1-2 business days ($12.99 flat rate)

Orders placed before 2 PM ET on a business day are processed the same day.
Once your order ships, you will receive a tracking number by email. We do not
currently ship internationally outside the US and Canada.
""",
    "warranty": """VoltShop Warranty Policy

Every VoltShop-branded product comes with a 1-year limited warranty covering
manufacturing defects in materials and workmanship. Laptops and smartphones
include an extended 2-year limited warranty.

The warranty does not cover accidental damage, liquid damage beyond the
product's stated water-resistance rating, normal wear and tear, or damage from
unauthorized repairs. If a product fails under warranty, we will repair or
replace it at no charge. Keep your order confirmation as proof of purchase.

An optional VoltCare protection plan (sold separately) adds accidental-damage
coverage for two years.
""",
    "contact": """VoltShop Customer Support & Contact

Our support team is available:
- Email: support@voltshop.example
- Live chat: 9 AM - 9 PM ET, seven days a week
- Phone: 1-800-VOLT-SHOP (1-800-865-8746)

Typical email response time is within one business day. For order issues,
please have your order number ready so we can help you faster. Our head office
is in Toronto, and our warehouse ships from Buffalo, NY.
""",
}


def seed_products(conn) -> None:
    """Insert the catalog, replacing any existing rows.

    Orders are cleared first: they hold a foreign key into products, so the
    products rows cannot be deleted while orders still reference them. This is
    what makes re-running the seed safe.
    """
    conn.execute("DELETE FROM orders")
    conn.execute("DELETE FROM products")
    # Reset the AUTOINCREMENT counters so a re-seed always produces the same
    # ids (products 1..15, orders 1..3). Without this, ids keep climbing on
    # every re-seed and the sample "order #1" in the README would not exist.
    # sqlite_sequence only exists once an AUTOINCREMENT table has been written,
    # so on a brand-new database there is simply nothing to reset.
    has_sequence = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='sqlite_sequence'"
    ).fetchone()
    if has_sequence:
        conn.execute(
            "DELETE FROM sqlite_sequence WHERE name IN ('orders', 'products')"
        )
    conn.executemany(
        "INSERT INTO products (sku, name, category, specs, price, stock) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        PRODUCTS,
    )


def seed_orders(conn) -> None:
    """Insert the sample orders, resolving each SKU to its product id."""
    conn.execute("DELETE FROM orders")
    for customer_name, sku, qty, status, created_at in SAMPLE_ORDERS:
        row = conn.execute(
            "SELECT id FROM products WHERE sku = ?", (sku,)
        ).fetchone()
        if row is None:
            raise ValueError(f"Sample order references unknown SKU: {sku}")
        conn.execute(
            "INSERT INTO orders (customer_name, product_id, quantity, status, "
            "created_at) VALUES (?, ?, ?, ?, ?)",
            (customer_name, row["id"], qty, status, created_at),
        )


def write_policy_docs() -> list:
    """Write each policy document to data/policies/<name>.txt.

    Returns the list of file paths written (for the print summary).
    """
    policies_dir = DATA_DIR / "policies"
    policies_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in POLICY_DOCS.items():
        path = policies_dir / f"{name}.txt"
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


def main() -> None:
    init_db()
    with get_connection() as conn:
        seed_products(conn)
        seed_orders(conn)
        conn.commit()
        product_count = conn.execute(
            "SELECT COUNT(*) AS n FROM products"
        ).fetchone()["n"]
        order_count = conn.execute(
            "SELECT COUNT(*) AS n FROM orders"
        ).fetchone()["n"]

    policy_paths = write_policy_docs()

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print("VoltShop database seeded successfully.")
    print(f"  Products: {product_count}")
    print(f"  Orders:   {order_count}")
    print(f"  Policies: {len(policy_paths)} files in {DATA_DIR / 'policies'}")
    print(f"  Done at:  {stamp}")


if __name__ == "__main__":
    main()
