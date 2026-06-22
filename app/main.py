"""FastAPI application entry point.

STEP 6 (web chat UI): this serves the single-page chat at "/" and exposes a
"/chat" endpoint that drives the VoltShop agent. The agent runs its RAG +
tool-calling loop server-side; the browser only ever sees the final reply.

The conversation is kept stateless on the server: the browser holds the
history and sends it with each turn, which keeps the demo simple to deploy and
easy to reason about.

Run locally (use the venv's python so the path is correct after the rename):
    .\\venv\\Scripts\\python.exe -m uvicorn app.main:app --reload
Then open http://127.0.0.1:8000/
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import ANTHROPIC_MODEL, STATIC_DIR
from app.catalog import active_backend_name
from app.agent import VoltShopAgent

app = FastAPI(title="VoltShop — AI Shop Assistant", version="1.0.0")

# The agent is created lazily on the first chat request. This keeps the app
# importable (and /health usable) even before an API key is configured, and
# means the RAG index loads only once, on first use, then is reused.
_agent: VoltShopAgent | None = None


def get_agent() -> VoltShopAgent:
    """Return the shared agent instance, creating it on first use."""
    global _agent
    if _agent is None:
        _agent = VoltShopAgent()
    return _agent


class Turn(BaseModel):
    """One prior message in the conversation (text only)."""

    role: str  # "user" or "assistant"
    content: str


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1)
    history: list[Turn] = Field(default_factory=list)


class Activity(BaseModel):
    """A single tool the agent ran during a turn, surfaced to the UI."""

    tool: str
    title: str
    detail: str
    ok: bool
    source: str


class ChatResponse(BaseModel):
    reply: str
    activities: list[Activity] = Field(default_factory=list)
    # Structured invoice data when the agent generated a receipt this turn;
    # the UI renders it as a formatted receipt block.
    receipt: dict | None = None


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest) -> ChatResponse:
    """Run one user turn through the agent and return its reply.

    The browser sends the full prior history with each turn, so the server
    holds no per-user state.
    """
    history = [{"role": t.role, "content": t.content} for t in req.history]
    try:
        result = get_agent().respond(history, req.message)
    except RuntimeError as exc:
        # Most likely a missing API key — surface a clean message to the UI.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ChatResponse(
        reply=result["reply"],
        activities=result["activities"],
        receipt=result.get("receipt"),
    )


@app.get("/health")
def health() -> dict:
    """Liveness check - confirms the server and config import correctly."""
    return {
        "status": "ok",
        "model": ANTHROPIC_MODEL,
        "catalog_backend": active_backend_name(),
    }


@app.get("/")
def index() -> FileResponse:
    """Serve the single-page chat UI."""
    return FileResponse(STATIC_DIR / "index.html")


# Serve everything else in static/ (css, js, assets) under /static.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
