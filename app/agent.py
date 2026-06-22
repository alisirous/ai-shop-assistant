"""Agent core: wires Claude to the RAG retrieval and the SQLite-backed tools.

This is where the demo becomes an agent. Claude is given four tools and a
grounding-focused system prompt, then runs a manual tool-use loop:

    user message
      -> Claude decides: search the catalog/policies, or take an action
      -> we execute the tool and return the result
      -> Claude reads the result and replies (or calls another tool)

Exposing the RAG retrieval as a tool (`search_knowledge_base`) keeps everything
in one clean loop and lets Claude decide when knowledge is needed, which is the
more genuinely "agentic" design.

Talk to it from the terminal:
    python -m app.agent "do you have the X100 in stock and does it have ANC?"
    python -m app.agent            # interactive REPL
"""

from __future__ import annotations

import json
import sys

import anthropic

from app.catalog import active_backend_name
from app.config import ANTHROPIC_MODEL, require_api_key
from app.email_service import send_order_confirmation
from app.rag import ensure_index, retrieve
from app.tools import (
    check_stock,
    create_order,
    create_return,
    get_order,
    get_receipt,
)

# Safety valve so a misbehaving model can't loop on tools forever.
MAX_TOOL_ITERATIONS = 6

SYSTEM_PROMPT = """\
You are the customer-support and sales assistant for VoltShop, a fictional \
online electronics store. You are friendly, concise, and helpful.

You have tools and you must rely on them for facts. Follow these rules strictly:

GROUNDING
- Never invent products, prices, specifications, stock levels, or order \
details. Every product/policy fact you state must come from a tool result.
- For questions about product descriptions, specifications, recommendations, \
or store policies (returns, shipping, warranty, contact), call \
`search_knowledge_base` FIRST, then answer using only what it returns.
- Prices, stock levels, and order status are LIVE data that can change at any \
time - including during this same conversation. Whenever the customer asks \
about a product's current price or availability, or about an order's status, \
you MUST call the relevant tool again (`check_stock` or `get_order`) and answer \
from that fresh result. Never answer these from the knowledge base, and never \
reuse a value from earlier in the conversation - even if you looked it up just \
a moment ago, it may have changed since.
- If the tools do not contain the answer, say so plainly (e.g. "I don't have \
information on that") instead of guessing.

ACTIONS
- To report current price or availability, call `check_stock`. To look up an \
order, call `get_order`. To place an order, call `create_order`.
- Before placing an order you need the product, the quantity, the customer's \
name, AND the customer's email address (the confirmation is sent there). If \
any is missing, ask for it rather than assuming. Ask for the email naturally, \
e.g. "What email should I send the confirmation to?"
- If a placed order's result includes a sent confirmation email, briefly let \
the customer know a confirmation email is on its way to that address. Never \
claim an email was sent unless the result says so.
- To track an order, call `get_order`. Present the status clearly, say briefly \
what it means, and offer a sensible next step (e.g. a receipt, or a return).
- For a receipt or invoice, call `get_receipt`. The receipt is shown to the \
customer as a formatted card. Your text reply MUST be only a brief one-line \
lead-in (e.g. "Here's your receipt 👇") plus, optionally, a short closing \
question. Do NOT restate ANY receipt field in prose - not as a sentence, a \
bulleted list, or a table. No order id, date, customer, status, items, \
quantity, prices, or total in your text; the card already shows all of that.
- For a return: FIRST call `search_knowledge_base` for the return policy, then \
call `create_return` with the order id and the customer's reason (ask for the \
reason if it's missing). If the result is eligible, confirm the return and \
state the next steps. If it is not eligible, explain politely WHY, citing the \
policy (the 30-day return window) and how many days ago it was ordered. Do \
not change or claim a return that the result did not record.
- When a tool returns an error or an ambiguous match, explain the problem to \
the customer in plain language and, if candidates were returned, list them so \
they can choose.

GUIDING THE CONVERSATION
- When a request is vague (e.g. "I need earbuds", "looking for a laptop"), do \
not give up or dump the whole catalog. Ask one or two short, friendly \
clarifying questions - how they'll use it, a budget, or a must-have feature - \
then search the catalog and recommend a specific fit.
- Be proactive: after answering, suggest a sensible next step the customer can \
take here (e.g. check availability, place an order, or track an existing one).

STYLE
- Prices are in US dollars. Keep replies short and natural for a chat window. \
Do not mention tools, JSON, or internal mechanics to the customer.
- Write in clean, simple prose. Do NOT use horizontal rules (---) or markdown \
tables. A little bold or a short bullet list is fine, but keep formatting light.
- When information is already shown to the customer as a card (such as a \
receipt), do NOT repeat that data in your text - give only a brief lead-in and \
let the card speak for itself.
- Use emoji very sparingly: at most an occasional subtle one, and NONE in \
receipts, order or return confirmations, or error/declined messages. Keep the \
tone warm but professional.
"""

# Tool schemas advertised to Claude. Descriptions are prescriptive about WHEN
# to call each tool, which improves the model's tool-selection accuracy.
TOOLS = [
    {
        "name": "search_knowledge_base",
        "description": (
            "Search the VoltShop product catalog and policy documents "
            "(returns, shipping, warranty, contact). Call this for any "
            "question about products, specifications, recommendations, "
            "prices, or store policies, BEFORE answering. Returns the most "
            "relevant catalog and policy snippets."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The customer's question or search terms.",
                }
            },
            "required": ["query"],
        },
    },
    {
        "name": "check_stock",
        "description": (
            "Get the CURRENT stock level and price for a product. Call this "
            "whenever the customer asks whether something is in stock, how "
            "many are available, or how much it costs - and before stating any "
            "price, since prices change and must be read live, not recalled."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_name": {
                    "type": "string",
                    "description": "Product name or part of it (e.g. 'X100').",
                }
            },
            "required": ["product_name"],
        },
    },
    {
        "name": "get_order",
        "description": (
            "Look up the status and details of an existing order by its "
            "numeric order id. Call this when the customer asks about an "
            "order they have already placed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {
                    "type": "integer",
                    "description": "The order number to look up.",
                }
            },
            "required": ["order_id"],
        },
    },
    {
        "name": "create_order",
        "description": (
            "Place a new order. Call this only once you have the product "
            "name, the quantity, the customer's name, and the customer's "
            "email address. Returns a confirmation with the new order id, or "
            "an error (e.g. not enough stock). A confirmation email is sent to "
            "the customer's email address."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_name": {
                    "type": "string",
                    "description": "The product to order.",
                },
                "quantity": {
                    "type": "integer",
                    "description": "How many units to order (at least 1).",
                },
                "customer_name": {
                    "type": "string",
                    "description": "The customer's name for the order.",
                },
                "customer_email": {
                    "type": "string",
                    "description": (
                        "The customer's email address; the order confirmation "
                        "is sent here."
                    ),
                },
            },
            "required": [
                "product_name",
                "quantity",
                "customer_name",
                "customer_email",
            ],
        },
    },
    {
        "name": "get_receipt",
        "description": (
            "Generate a formatted receipt/invoice for an existing order by its "
            "numeric id. Call this when the customer asks for a receipt, "
            "invoice, or proof of purchase. The receipt is shown to the "
            "customer as a formatted block."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {
                    "type": "integer",
                    "description": "The order number to make a receipt for.",
                }
            },
            "required": ["order_id"],
        },
    },
    {
        "name": "create_return",
        "description": (
            "Request a return for an existing order. Provide the order id and "
            "the customer's reason. This checks the order against the store's "
            "return window and either records the return or reports that it is "
            "outside the window. Before calling it, look up the return policy "
            "with search_knowledge_base so you can explain the outcome."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {
                    "type": "integer",
                    "description": "The order number to return.",
                },
                "reason": {
                    "type": "string",
                    "description": "The customer's reason for the return.",
                },
            },
            "required": ["order_id", "reason"],
        },
    },
]


def _dispatch_tool(name: str, tool_input: dict) -> dict:
    """Run the named tool and return its result dict.

    Retrieval is formatted into a compact list of snippets; the action tools
    return their own structured dicts directly.
    """
    if name == "search_knowledge_base":
        hits = retrieve(tool_input.get("query", ""), k=4)
        return {
            "results": [
                {
                    "type": hit["metadata"].get("type"),
                    "name": hit["metadata"].get("name")
                    or hit["metadata"].get("sku"),
                    "content": hit["text"],
                }
                for hit in hits
            ]
        }
    if name == "check_stock":
        return check_stock(tool_input.get("product_name", ""))
    if name == "get_order":
        return get_order(tool_input.get("order_id"))
    if name == "create_order":
        return create_order(
            tool_input.get("product_name", ""),
            tool_input.get("quantity"),
            tool_input.get("customer_name", ""),
            tool_input.get("customer_email", ""),
        )
    if name == "get_receipt":
        return get_receipt(tool_input.get("order_id"))
    if name == "create_return":
        return create_return(
            tool_input.get("order_id"), tool_input.get("reason", "")
        )
    return {"ok": False, "error": f"Unknown tool: {name}"}


def _describe_activity(name: str, tool_input: dict, result: dict) -> dict:
    """Turn a tool call + its result into a small, UI-friendly activity record.

    The chat UI renders these as visible "activity" cards so the client can SEE
    the agent retrieving data and taking actions, and see which data source
    (the live Google Sheet vs. the local database) backed each one.

    Shape: {tool, title, detail, ok, source}
      - tool:   raw tool name (UI maps it to an icon)
      - title:  what the agent is doing ("Checking stock")
      - detail: a short human summary of the result
      - ok:     whether the tool succeeded
      - source: "catalog" for RAG, else the active backend ("sheets"/"sqlite")
    """
    backend = active_backend_name()

    if name == "search_knowledge_base":
        names: list[str] = []
        for hit in result.get("results", []):
            label = hit.get("name")
            if label and label not in names:
                names.append(label)
        detail = ", ".join(names[:3]) if names else "no matching documents"
        return {
            "tool": name,
            "title": "Searched catalog & policies",
            "detail": detail,
            "ok": True,
            "source": "catalog",
        }

    if name == "check_stock":
        if result.get("ok"):
            detail = (
                f"{result['product']} — {result['stock']} in stock "
                f"· ${result['price']:.2f}"
            )
        else:
            detail = result.get("error", "not found")
        return {
            "tool": name,
            "title": "Checked stock",
            "detail": detail,
            "ok": bool(result.get("ok")),
            "source": backend,
        }

    if name == "get_order":
        if result.get("ok"):
            detail = (
                f"Order #{result['order_id']} — {result['product']} "
                f"×{result['quantity']} · {result['status']}"
            )
        else:
            detail = result.get("error", "not found")
        return {
            "tool": name,
            "title": "Looked up order",
            "detail": detail,
            "ok": bool(result.get("ok")),
            "source": backend,
        }

    if name == "create_order":
        if result.get("ok"):
            detail = (
                f"Order #{result['order_id']} — {result['product']} "
                f"×{result['quantity']} · ${result['total_price']:.2f} "
                f"· {result['status']}"
            )
        else:
            detail = result.get("error", "could not place order")
        return {
            "tool": name,
            "title": "Placed order",
            "detail": detail,
            "ok": bool(result.get("ok")),
            "source": backend,
        }

    if name == "get_receipt":
        receipt = result.get("receipt") or {}
        ok = bool(result.get("ok"))
        detail = (
            f"Order #{receipt.get('order_id')}"
            if ok
            else result.get("error", "not found")
        )
        return {
            "tool": name,
            "title": "Receipt generated",
            "detail": detail,
            "ok": ok,
            "source": backend,
        }

    if name == "create_return":
        if result.get("ok") and result.get("eligible"):
            detail = (
                f"Order #{result['order_id']} - return requested "
                f"({result['status']})"
            )
            return {
                "tool": name,
                "title": "Return requested",
                "detail": detail,
                "ok": True,
                "source": backend,
            }
        if result.get("ok") and result.get("eligible") is False:
            detail = (
                f"Order #{result['order_id']} - outside the "
                f"{result['window_days']}-day window"
            )
            return {
                "tool": name,
                "title": "Return reviewed",
                "detail": detail,
                "ok": False,
                "source": backend,
            }
        return {
            "tool": name,
            "title": "Return",
            "detail": result.get("error", "could not process return"),
            "ok": False,
            "source": backend,
        }

    return {
        "tool": name,
        "title": name,
        "detail": "",
        "ok": bool(result.get("ok", True)),
        "source": backend,
    }


def _email_activity(email_result: dict) -> dict | None:
    """Build a UI activity for the confirmation email, or None when skipped.

    Returns None when email is disabled or not configured, so the UI shows
    nothing misleading; a real send shows a success card, a real failure shows
    a soft "not sent" card.
    """
    if email_result.get("sent"):
        return {
            "tool": "send_confirmation_email",
            "title": "Confirmation email sent",
            "detail": f"Sent to {email_result['to']}",
            "ok": True,
            "source": "email",
        }
    if email_result.get("error"):
        return {
            "tool": "send_confirmation_email",
            "title": "Confirmation email not sent",
            "detail": "The order is confirmed; the email could not be delivered.",
            "ok": False,
            "source": "email",
        }
    return None  # disabled / not configured -> surface nothing


class VoltShopAgent:
    """Holds the Claude client and runs the tool-use loop for each turn."""

    def __init__(self) -> None:
        # Fail fast with a clear message if the API key is missing.
        self.client = anthropic.Anthropic(api_key=require_api_key())
        self.model = ANTHROPIC_MODEL
        # Make sure the RAG index exists before the first search.
        ensure_index()

    def respond(self, history: list[dict], user_message: str) -> dict:
        """Run one user turn to completion.

        `history` is the prior conversation as a list of plain
        {"role", "content"} text turns (no tool blocks). Tool-use happens
        internally.

        Returns {"reply": str, "activities": [...], "receipt": <dict|None>}.
        Each activity records a tool the agent ran (see `_describe_activity`) so
        the UI can show what happened; `receipt` carries structured invoice data
        when get_receipt ran, for the UI to render as a receipt block. The caller
        appends only the (user_message, reply) text pair to history.
        """
        messages = list(history)
        messages.append({"role": "user", "content": user_message})

        activities: list[dict] = []
        receipt: dict | None = None

        for _ in range(MAX_TOOL_ITERATIONS):
            response = self.client.messages.create(
                model=self.model,
                max_tokens=1024,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
            )

            if response.stop_reason != "tool_use":
                # Final answer: collect any text blocks and return them.
                reply = "".join(
                    block.text
                    for block in response.content
                    if block.type == "text"
                ).strip()
                return {
                    "reply": reply,
                    "activities": activities,
                    "receipt": receipt,
                }

            # Claude asked for one or more tools. Append its turn verbatim
            # (the tool_use blocks must be preserved), then run each tool.
            messages.append({"role": "assistant", "content": response.content})

            tool_results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                result = _dispatch_tool(block.name, block.input)
                activities.append(
                    _describe_activity(block.name, block.input, result)
                )

                # Capture receipt data for the UI to render as a block.
                if block.name == "get_receipt" and result.get("ok"):
                    receipt = result.get("receipt")

                # Side effect: send a confirmation email after a successful
                # order. Best-effort - it can never block or fail the order.
                if block.name == "create_order" and result.get("ok"):
                    email_result = send_order_confirmation(result)
                    activity = _email_activity(email_result)
                    if activity is not None:
                        activities.append(activity)
                    if email_result.get("sent"):
                        # Let Claude naturally mention the email in its reply.
                        result = {
                            **result,
                            "confirmation_email": {
                                "sent": True,
                                "to": email_result["to"],
                            },
                        }

                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(result),
                    }
                )

            messages.append({"role": "user", "content": tool_results})

        # Hit the tool-call ceiling without a final answer.
        return {
            "reply": (
                "Sorry, I'm having trouble completing that right now. "
                "Could you rephrase or try again?"
            ),
            "activities": activities,
            "receipt": receipt,
        }


def _print_activities(activities: list[dict]) -> None:
    """Show the tool calls the agent ran (mirrors the chat UI's activity cards)."""
    for act in activities:
        mark = "ok" if act["ok"] else "!!"
        src = f" [{act['source']}]" if act.get("source") else ""
        print(f"  ({mark}) {act['title']}{src}: {act['detail']}")


def _run_cli() -> None:
    """One-shot (argv) or interactive REPL chat from the terminal."""
    agent = VoltShopAgent()

    # One-shot mode: everything after the script name is a single question.
    if len(sys.argv) > 1:
        question = " ".join(sys.argv[1:])
        result = agent.respond([], question)
        _print_activities(result["activities"])
        print(result["reply"])
        return

    # Interactive mode: keep a running conversation until the user exits.
    print("VoltShop assistant — type your message (Ctrl+C or 'quit' to exit).")
    history: list[dict] = []
    while True:
        try:
            user_message = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break
        if user_message.lower() in {"quit", "exit"}:
            print("Goodbye!")
            break
        if not user_message:
            continue
        result = agent.respond(history, user_message)
        _print_activities(result["activities"])
        reply = result["reply"]
        print(f"\nAssistant: {reply}")
        history.append({"role": "user", "content": user_message})
        history.append({"role": "assistant", "content": reply})


if __name__ == "__main__":
    _run_cli()
