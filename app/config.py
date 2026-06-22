"""Central configuration: paths, model name, and API key loading.

Every other module imports from here so there is a single source of truth
for where the database lives, which Claude model to use, etc.
"""

from pathlib import Path
import os

from dotenv import load_dotenv

# Load variables from the .env file at the project root (if present).
load_dotenv()

# --- Filesystem layout -------------------------------------------------------
# BASE_DIR points at the project root (the folder that contains "app/").
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"

# SQLite database file (created in step 2 by the seed script).
DB_PATH = DATA_DIR / "voltshop.db"

# Directory where ChromaDB persists its vector index (created in step 3).
CHROMA_DIR = DATA_DIR / "chroma"

# Make sure the data directory exists so later steps can write to it.
DATA_DIR.mkdir(parents=True, exist_ok=True)

# --- Claude API --------------------------------------------------------------
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
# Default model: fast and strong at tool use (good fit for this agent).
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")

# --- Catalog backend ---------------------------------------------------------
# Which data source the agent's tools (and the RAG indexer) read the catalog
# and orders from:
#   "sqlite" (default) - the local SQLite database. Zero setup.
#   "sheets"           - a live Google Sheet (real external integration).
# The two are interchangeable, so you can flip this and re-run to demo both.
CATALOG_BACKEND = os.getenv("CATALOG_BACKEND", "sqlite").strip().lower()

# --- Google Sheets integration (only used when CATALOG_BACKEND=sheets) --------
# Path to the Google service-account JSON key file (downloaded from the Google
# Cloud console). Kept at the project root by default and gitignored.
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv(
    "GOOGLE_SERVICE_ACCOUNT_FILE", str(BASE_DIR / "service_account.json")
)
# The spreadsheet id - the long token in the sheet's URL between /d/ and /edit.
GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "").strip()
# Worksheet (tab) names inside that spreadsheet.
GOOGLE_PRODUCTS_WORKSHEET = os.getenv("GOOGLE_PRODUCTS_WORKSHEET", "Products")
GOOGLE_ORDERS_WORKSHEET = os.getenv("GOOGLE_ORDERS_WORKSHEET", "Orders")

# --- Order confirmation email (optional; Gmail SMTP) -------------------------
# All best-effort: if disabled or misconfigured, orders still succeed and the
# email is simply skipped (see app/email_service.py).
def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


EMAIL_ENABLED = _env_bool("EMAIL_ENABLED", "false")
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
try:
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587") or 587)
except ValueError:
    SMTP_PORT = 587
SMTP_USER = os.getenv("SMTP_USER", "").strip()
# Gmail shows app passwords as four space-separated groups; they work without
# the spaces, so strip all whitespace to be forgiving about how it was pasted.
SMTP_PASSWORD = "".join(os.getenv("SMTP_PASSWORD", "").split())
# Where confirmations go; falls back to the sender address if left blank.
ORDER_EMAIL_TO = os.getenv("ORDER_EMAIL_TO", "").strip()

# --- Telegram channel (optional; runs as its own process) --------------------
# When enabled with a bot token, `python -m app.telegram_bot` lets customers
# chat with the SAME agent through Telegram. Disabled-safe: off without a token.
TELEGRAM_ENABLED = _env_bool("TELEGRAM_ENABLED", "false")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def require_api_key() -> str:
    """Return the API key, or raise a clear error if it is missing.

    Called by the agent core (step 5) right before it talks to Claude, so the
    app can still be imported and partially tested without a key configured.
    """
    if not ANTHROPIC_API_KEY or ANTHROPIC_API_KEY == "your-key-here":
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Copy .env.example to .env and add "
            "your key from https://console.anthropic.com/"
        )
    return ANTHROPIC_API_KEY
