"""Telegram channel for the VoltShop agent (long polling).

This is a SECOND front-end over the exact same agent brain as the web app
(`app.agent.VoltShopAgent`) and the same tools (RAG, stock, orders, receipt,
policy-aware returns, and the order-confirmation email). The web UI and Telegram
are two faces of one agent - the logic is not forked.

Why long polling (getUpdates) and httpx:
  - Long polling needs no public webhook/HTTPS, so it just works on a laptop -
    ideal for a local demo.
  - httpx already ships with the Anthropic SDK, so there's no new dependency.

Telegram is text-only, so the web "cards" become tidy plain text here (e.g. a
receipt is sent as a clean text block). The confirmation email still fires on
create_order exactly as in the web flow, because both go through the same agent.

Run it as its own process (the FastAPI web server keeps running independently):

    python -m app.telegram_bot

Disabled-safe: with TELEGRAM_ENABLED=false or no token, it prints why and exits.
"""

from __future__ import annotations

import logging
import re
import time

import httpx

from app.agent import VoltShopAgent
from app.config import TELEGRAM_BOT_TOKEN, TELEGRAM_ENABLED

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s")
# Quiet the per-request HTTP logs from httpx (agent + Telegram calls) so the
# bot console only shows meaningful lines.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("voltshop.telegram")

_API = "https://api.telegram.org/bot{token}/{method}"

GREETING = (
    "Hi 👋 I'm the VoltShop assistant. I can help you find a product, check "
    "stock, place an order, track it, send a receipt, or start a return. "
    "What are you looking for today?"
)


# --- Telegram API helpers ----------------------------------------------------
def _post(token: str, method: str, payload: dict, timeout: float) -> dict | None:
    """POST to a Bot API method; return the 'result', or None on any failure."""
    try:
        resp = httpx.post(
            _API.format(token=token, method=method), json=payload, timeout=timeout
        )
        data = resp.json()
        if not data.get("ok"):
            logger.warning("Telegram %s error: %s", method, data.get("description"))
            return None
        return data.get("result")
    except Exception as exc:  # network hiccup, JSON error, etc.
        logger.warning("Telegram %s call failed: %s", method, exc)
        return None


def _send_message(token: str, chat_id: int, text: str) -> None:
    # Plain text (no parse_mode) so stray markdown never breaks the message.
    _post(token, "sendMessage", {"chat_id": chat_id, "text": text}, timeout=20.0)


def _send_typing(token: str, chat_id: int) -> None:
    _post(token, "sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=10.0)


# --- Formatting (cards -> clean Telegram text) -------------------------------
def _to_plain(md: str) -> str:
    """Flatten the agent's light markdown into clean plain text for Telegram.

    Drops horizontal rules and tables, turns bullets into "• ", and removes
    bold/italic/code markers so no raw **, ---, or | characters are sent.
    """
    out: list[str] = []
    for raw in md.split("\n"):
        s = raw.strip()
        if re.fullmatch(r"([-*_])\1{2,}", s):  # horizontal rule
            continue
        if "|" in s and (s.count("|") >= 2 or s.startswith("|") or s.endswith("|")):
            continue  # markdown table row/separator
        bullet = re.match(r"^[-*+]\s+(.*)$", s)
        out.append("• " + bullet.group(1) if bullet else raw)
    text = "\n".join(out)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"`([^`]+?)`", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _receipt_text(r: dict) -> str:
    """Render a receipt dict as a tidy plain-text block (no card in Telegram)."""
    lines = [
        f"🧾 {r.get('store', 'VoltShop')} — Receipt",
        f"Order #{r.get('order_id')} · {r.get('status', '')}",
    ]
    if r.get("customer_name"):
        lines.append(f"Customer: {r['customer_name']}")
    for item in r.get("items", []):
        lines.append(
            f"• {item['product']} ×{item['quantity']} — ${item['unit_price']:.2f}"
        )
    lines.append(f"Total: ${float(r.get('total', 0)):.2f}")
    return "\n".join(lines)


# Restated-receipt detection - mirrors stripReceiptBody() in static/index.html
# (kept in sync deliberately; the web copy is browser JS so it can't be shared
# directly). Matches "Field: value" restatements like "Order ID: 1", "Total: $…".
_RECEIPT_FIELD_RE = re.compile(
    r"^[-*•\s]*(order(\s*(id|#|number))?|date|customer|status|total|subtotal|"
    r"grand\s*total|product|items?|quantity|qty|unit\s*price|price)\b",
    re.IGNORECASE,
)


def _strip_receipt_body(reply: str) -> str:
    """Drop restated receipt lines from the prose, keeping lead-in + closing.

    Used only when a receipt is present, so the formatted receipt block (added
    separately) is the single source of the detail. Removes bullet lines and
    "Field: value" lines; mirrors the web stripReceiptBody().
    """
    kept = []
    for chunk in re.split(r"\n+", reply):
        s = chunk.strip()
        if not s:
            continue
        if re.match(r"^[-*•]\s", s) or _RECEIPT_FIELD_RE.match(s):
            continue
        kept.append(s)
    return "\n\n".join(kept) or "Here's your receipt 👇"


def _format_reply(result: dict) -> str:
    """Build the outgoing Telegram text from an agent result."""
    receipt = result.get("receipt")
    if not receipt:
        return _to_plain(result.get("reply", "")) or "…"

    # Receipt turn: strip any restated receipt fields from the prose, then place
    # the single formatted receipt block between the lead-in and the closing
    # line (so the receipt is shown exactly once, as clean text).
    prose = _strip_receipt_body(result.get("reply", ""))
    parts = [p.strip() for p in prose.split("\n\n") if p.strip()]
    lead = _to_plain(parts[0]) if parts else "Here's your receipt 👇"
    closing = _to_plain("\n\n".join(parts[1:])) if len(parts) > 1 else ""

    blocks = [lead, _receipt_text(receipt)]
    if closing:
        blocks.append(closing)
    return "\n\n".join(b for b in blocks if b).strip()


# --- Update handling ---------------------------------------------------------
def _handle_update(agent, token, histories, update) -> None:
    message = update.get("message") or update.get("edited_message")
    if not message:
        return
    chat_id = message["chat"]["id"]
    text = (message.get("text") or "").strip()
    if not text:
        return

    if text.startswith("/start"):
        histories[chat_id] = []
        _send_message(token, chat_id, GREETING)
        return
    if text.startswith("/reset"):
        histories[chat_id] = []
        _send_message(token, chat_id, "Conversation reset. What can I help you with?")
        return

    history = histories.setdefault(chat_id, [])
    _send_typing(token, chat_id)
    try:
        result = agent.respond(history, text)
    except Exception as exc:  # never crash the loop on one bad turn
        logger.warning("Agent error for chat %s: %s", chat_id, exc)
        _send_message(token, chat_id, "Sorry, something went wrong - please try again.")
        return

    _send_message(token, chat_id, _format_reply(result))
    # Mirror the web: store only the (user, reply) text pair for next turn.
    history.append({"role": "user", "content": text})
    history.append({"role": "assistant", "content": result["reply"]})


def run() -> None:
    """Start the long-polling loop. Disabled-safe."""
    if not TELEGRAM_ENABLED:
        print(
            "TELEGRAM_ENABLED is false - Telegram bot not started. "
            "Set TELEGRAM_ENABLED=true and TELEGRAM_BOT_TOKEN in .env to run it."
        )
        return
    if not TELEGRAM_BOT_TOKEN:
        print("TELEGRAM_BOT_TOKEN is not set in .env - cannot start the bot.")
        return

    token = TELEGRAM_BOT_TOKEN
    me = _post(token, "getMe", {}, timeout=15.0)
    if not me:
        print("Could not reach Telegram with this token. Check TELEGRAM_BOT_TOKEN.")
        return

    logger.info("Connected as @%s. Listening for messages (Ctrl+C to stop)…",
                me.get("username"))
    agent = VoltShopAgent()  # one shared brain for all chats
    histories: dict[int, list[dict]] = {}
    offset: int | None = None

    while True:
        try:
            payload = {"timeout": 25}
            if offset is not None:
                payload["offset"] = offset
            # Read timeout must exceed Telegram's long-poll timeout.
            updates = _post(token, "getUpdates", payload, timeout=40.0) or []
        except KeyboardInterrupt:
            print("\nStopped.")
            return
        except Exception as exc:
            logger.warning("getUpdates failed: %s; retrying shortly", exc)
            time.sleep(3)
            continue

        for update in updates:
            offset = update["update_id"] + 1
            try:
                _handle_update(agent, token, histories, update)
            except Exception as exc:
                logger.warning("Failed to handle update: %s", exc)


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        print("\nStopped.")
