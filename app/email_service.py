"""Order-confirmation email via Gmail SMTP (standard library only).

When EMAIL_ENABLED=true and SMTP credentials are set, a successful create_order
triggers a real confirmation email. Everything here is best-effort:
`send_order_confirmation` NEVER raises, so a disabled, misconfigured, or failing
mailbox can never break the order or the chat turn - it just returns a result
the caller can choose to surface (or not).

Config (see .env.example): EMAIL_ENABLED, SMTP_HOST, SMTP_PORT, SMTP_USER,
SMTP_PASSWORD, ORDER_EMAIL_TO.

Result shape returned by send_order_confirmation(order):
  {"sent": True,  "to": <addr>}                         # delivered to SMTP
  {"sent": False, "skipped": True, "reason": <why>}     # disabled / not set up
  {"sent": False, "error": <message>}                   # tried but failed
"""

from __future__ import annotations

import html
import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import (
    EMAIL_ENABLED,
    ORDER_EMAIL_TO,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USER,
)

logger = logging.getLogger(__name__)


def _recipient(order: dict) -> str:
    """Where confirmations are sent.

    Primary: the email collected on the order at checkout. ORDER_EMAIL_TO and
    SMTP_USER are only fallbacks (e.g. for a quick demo without typing an email).
    """
    return (
        str(order.get("customer_email", "")).strip()
        or ORDER_EMAIL_TO
        or SMTP_USER
        or ""
    ).strip()


def send_order_confirmation(order: dict) -> dict:
    """Send a confirmation email for a successful order. Best-effort, never raises."""
    if not EMAIL_ENABLED:
        return {"sent": False, "skipped": True, "reason": "disabled"}

    to_addr = _recipient(order)
    if not (SMTP_USER and SMTP_PASSWORD and to_addr):
        logger.warning(
            "EMAIL_ENABLED is true but SMTP_USER/SMTP_PASSWORD/recipient are "
            "not fully configured; skipping email."
        )
        return {"sent": False, "skipped": True, "reason": "not_configured"}

    try:
        message = _build_message(order, to_addr)
        context = ssl.create_default_context()
        # STARTTLS upgrade on port 587 (Gmail's recommended submission port).
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.starttls(context=context)
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(message)
        logger.info("Order confirmation email sent to %s", to_addr)
        return {"sent": True, "to": to_addr}
    except Exception as exc:  # noqa: BLE001 - email must never break the order
        logger.warning("Order confirmation email failed: %s", exc)
        return {"sent": False, "error": str(exc)}


def _build_message(order: dict, to_addr: str) -> EmailMessage:
    """Compose a clean plain-text + HTML confirmation email."""
    order_id = order.get("order_id", "")
    customer = str(order.get("customer_name", ""))
    product = str(order.get("product", ""))
    qty = order.get("quantity", 0)
    unit = float(order.get("unit_price", 0) or 0)
    total = float(order.get("total_price", 0) or 0)
    status = str(order.get("status", ""))

    subject = f"VoltShop order confirmation - Order #{order_id}"

    text = (
        f"Hi {customer},\n\n"
        f"Thanks for your order with VoltShop! Here are the details:\n\n"
        f"  Order #:     {order_id}\n"
        f"  Product:     {product}\n"
        f"  Quantity:    {qty}\n"
        f"  Unit price:  ${unit:.2f}\n"
        f"  Total:       ${total:.2f}\n"
        f"  Status:      {status}\n\n"
        f"We'll email you again when your order ships.\n\n"
        f"- The VoltShop Team\n"
        f"(This is a demo store; no real purchase was made.)\n"
    )

    # Escape user-influenced fields before putting them in HTML.
    c, p, s = html.escape(customer), html.escape(product), html.escape(status)
    html_body = f"""\
<div style="font-family:Arial,Helvetica,sans-serif;max-width:520px;margin:0 auto;color:#1f2430">
  <h2 style="margin:0 0 2px">VoltShop</h2>
  <p style="color:#6b7280;margin:0 0 18px">Order confirmation</p>
  <p>Hi {c}, thanks for your order! Here are the details:</p>
  <table style="width:100%;border-collapse:collapse;font-size:14px">
    <tr><td style="padding:6px 0;color:#6b7280">Order #</td><td style="text-align:right;font-weight:600">{order_id}</td></tr>
    <tr><td style="padding:6px 0;color:#6b7280">Product</td><td style="text-align:right;font-weight:600">{p}</td></tr>
    <tr><td style="padding:6px 0;color:#6b7280">Quantity</td><td style="text-align:right">{qty}</td></tr>
    <tr><td style="padding:6px 0;color:#6b7280">Unit price</td><td style="text-align:right">${unit:.2f}</td></tr>
    <tr><td style="padding:8px 0;border-top:1px solid #e5e7eb;font-weight:700">Total</td><td style="text-align:right;border-top:1px solid #e5e7eb;font-weight:700">${total:.2f}</td></tr>
    <tr><td style="padding:6px 0;color:#6b7280">Status</td><td style="text-align:right">{s}</td></tr>
  </table>
  <p style="margin-top:18px">We'll email you again when your order ships.</p>
  <p style="color:#9ca3af;font-size:12px">This is a demo store; no real purchase was made.</p>
</div>
"""

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = SMTP_USER
    message["To"] = to_addr
    message.set_content(text)
    message.add_alternative(html_body, subtype="html")
    return message
