# VoltShop — AI Shop Assistant

An AI customer-support + sales agent for a fictional online electronics store,
**VoltShop**. It combines:

- **RAG** - grounded answers from the store's catalog and policy documents.
- **Tool calling** - real actions (check stock, look up an order, create an
  order).
- **Pluggable catalog backend** - the same agent runs on a local **SQLite**
  database *or* a live **Google Sheet** (a real external integration), switchable
  with one env var. See [Google Sheets integration](#google-sheets-integration).

All data is invented. This is a standalone portfolio demo, not connected to any
real business.

> Build status: **Complete (7 of 7) + Google Sheets integration.** Scaffold,
> data, RAG, tools, agent core, web chat UI, and the polish pass are done and
> verified end-to-end. The catalog backend is now pluggable: the same agent runs
> on local SQLite or a live Google Sheet.

## Tech stack

| Layer        | Choice                                            |
|--------------|---------------------------------------------------|
| Language     | Python 3.11                                       |
| Backend/API  | FastAPI + Uvicorn                                 |
| Reasoning    | Claude API (`claude-sonnet-4-6`)                  |
| RAG          | ChromaDB (local) + built-in MiniLM embeddings     |
| Data/actions | SQLite *or* Google Sheets (live, switchable)      |
| Frontend     | Single HTML/CSS/JS page (no framework)            |

## Setup

```powershell
# 1. From the project root, create and activate a virtual environment
python -m venv venv
.\venv\Scripts\Activate.ps1        # Windows PowerShell
# source venv/bin/activate          # macOS / Linux

# 2. Install dependencies
pip install -r requirements.txt

# 3. Add your Anthropic API key
Copy-Item .env.example .env         # then edit .env and paste your key
# get a key at https://console.anthropic.com/

# 4. Seed the database and build the RAG index (first run only)
.\venv\Scripts\python.exe -m app.seed
.\venv\Scripts\python.exe -m app.rag

# 5. Run the server, then open the chat UI
.\venv\Scripts\python.exe -m uvicorn app.main:app --reload
# open http://127.0.0.1:8000/
```

> Tip: after renaming the project folder, launch uvicorn through the venv's
> python (`.\venv\Scripts\python.exe -m uvicorn ...`) rather than the bare
> `uvicorn` command, whose launcher hardcodes the old path.

## Project layout

```
ai-shop-assistant/
├─ app/
│  ├─ config.py     # paths, model name, API key loading
│  ├─ db.py         # SQLite connection helper
│  ├─ seed.py       # seeds products, orders, and policy docs
│  ├─ rag.py        # ChromaDB index + retrieval
│  ├─ tools.py      # check_stock / get_order / create_order (backend-agnostic)
│  ├─ catalog.py    # pluggable catalog backend (SQLite | Google Sheets)
│  ├─ sheets.py     # live Google Sheets backend + setup CLI (push/check)
│  ├─ agent.py      # Claude tool-use loop (RAG + actions)
│  └─ main.py       # FastAPI app: serves the chat UI and /chat endpoint
├─ data/            # SQLite DB + ChromaDB index (generated, gitignored)
├─ static/
│  └─ index.html    # single-page chat UI
├─ requirements.txt
├─ .env.example
└─ README.md
```

## Example questions

These show off both RAG (grounded answers) and actions (tool calls):

- "Which headphones are good for running?" — *RAG recommendation*
- "Does the X100 have noise cancelling?" — *RAG specs*
- "Is the X100 in stock?" — *check_stock action*
- "What's the status of order 1?" — *get_order action*
- "What is your return policy?" — *RAG policy lookup*

## Suggested demo flow (for a walkthrough / Loom)

A 2–3 minute sequence that lands the "agent, not FAQ bot" message:

1. **Grounded answer:** "Does the X100 have noise cancelling and how much is
   it?" → grounded specs + price from the catalog.
2. **Recommendation:** "Which headphones are good for running?" → recommends the
   Run20 from the catalog, with reasons.
3. **Refuses to hallucinate:** "Do you sell the Quantum Laptop X9000?" → says it
   doesn't carry that, and offers real alternatives.
4. **Action — place an order:** "Order 1 VoltSound X100 for John Carter" → it
   asks for anything missing, then creates a real order and returns an order id.
5. **Action — track it:** "What's the status of order 1?" → live order lookup.

Re-run `python -m app.seed` afterward to reset stock and orders to a clean
state.

## Google Sheets integration

The agent can read its catalog **live from a Google Sheet** and write new orders
back to it, instead of using the local SQLite database. This demonstrates a real
external integration: a non-technical store owner edits products, prices, and
stock in a spreadsheet they already know, and the agent reflects those edits on
the next question — no redeploy.

It's the *same* agent and tools; only the data source changes, controlled by
`CATALOG_BACKEND` in `.env` (`sqlite` or `sheets`). The implementation lives in
[app/catalog.py](app/catalog.py) (backend selection) and
[app/sheets.py](app/sheets.py) (the live Google Sheets backend).

### One-time setup (~15 min)

1. **Create a Google Cloud project** and enable the **Google Sheets API** and
   **Google Drive API** (console.cloud.google.com → APIs & Services).
2. **Create a service account** (IAM & Admin → Service Accounts), then add a
   **JSON key** and download it. Save it as `service_account.json` in the
   project root. (It's gitignored.)
3. **Create a Google Sheet** (any blank one). Copy its id from the URL — the
   long token between `/d/` and `/edit`.
4. **Share the sheet** with the service account's `client_email` (found in the
   JSON), giving it **Editor** access.
5. **Configure `.env`:**
   ```
   CATALOG_BACKEND=sheets
   GOOGLE_SHEET_ID=<the id from step 3>
   GOOGLE_SERVICE_ACCOUNT_FILE=service_account.json
   ```

### Fill the sheet and verify

```powershell
# Populate the sheet's Products + Orders tabs from the demo catalog
.\venv\Scripts\python.exe -m app.sheets push

# Connect and print the live catalog (proves the integration works)
.\venv\Scripts\python.exe -m app.sheets check

# Rebuild the RAG index from the sheet, then run the agent on it
.\venv\Scripts\python.exe -m app.rag
.\venv\Scripts\python.exe -m app.agent "Is the X100 in stock?"
```

The **live demo moment**: edit a **price** or **stock** number in the Google
Sheet, then ask the agent about it — the new value appears immediately, because
prices and stock are always read live via `check_stock` (they are deliberately
kept out of the RAG index so it can never serve a stale number). Place an order
in chat and a new row appears in the **Orders** tab with the stock decremented
in **Products**.

> Note: product **descriptions/specs** (and brand-new products) live in the RAG
> index, which is a snapshot. After editing those — or adding a product — re-run
> `python -m app.rag` to re-index. Price and stock never need a re-index.

Switch back to the self-contained demo anytime by setting
`CATALOG_BACKEND=sqlite`.
