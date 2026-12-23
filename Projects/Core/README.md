# Conlon Hub Core

Conlon Hub Core is a modular FastAPI application containing the Core service, AI Assistant module, and a safety-restricted TradingBot.

## Current capabilities

- Core health and module-status endpoints
- AI Assistant module status
- Authenticated AI response endpoint with local Ollama and optional OpenAI providers
- Paper-only TradingBot
- Validated SQLite-backed paper orders
- Local paper-order API
- Automated TradingBot safety tests
- Configurable paper-order value limit
- Simulated paper cash balance and positions
- Caller-priced simulated paper portfolio valuation

## Safety restrictions

- Live trading is disabled in code.
- No exchange connections or API credentials are supported.
- Paper orders are stored locally in SQLite and remain simulated.
- SQLite database files are excluded from Git.
- The `.env` file and virtual environment are excluded from Git.
- A single paper order is limited to `1000.00` by default.
- Rejected orders are not stored.
- Paper accounts start with `10000.00` of virtual cash by default.
- Paper buys cannot exceed available virtual cash.
- Paper sells cannot exceed held simulated positions.
- Portfolio values use caller-supplied simulated prices only.
- No live pricing or market-data connection is used.

## Setup

From the Conlon Hub repository:

```powershell
cd Projects\Core
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Run with local Ollama

Install Ollama, download the local model, and start MARVIS:

```powershell
ollama pull qwen3.5:9b
.\scripts\start_marvis.ps1 -Reload
```

The launcher uses `qwen3.5:9b` through Ollama at
`http://127.0.0.1:11434/api/chat`. No cloud account or AI API key is required.
The local provider gives the model MARVIS's identity and preserves the
paper-trading-only boundary in every conversation.
Choose another installed local model with:

```powershell
.\scripts\start_marvis.ps1 -Model "your-model-name"
```

Set `AI_PROVIDER=ollama`, `OLLAMA_MODEL`, and optionally `OLLAMA_ENDPOINT` when
starting the server without the launcher.

## Run with OpenAI

```powershell
python -m uvicorn app.main:app --reload
```

On Windows, after storing the OpenAI key with
`scripts\store_openai_key.ps1`, start MARVIS without placing the key in a
plaintext environment variable or repository file:

```powershell
.\scripts\start_marvis.ps1 -Provider openai -Reload
```

The launcher decrypts `%LOCALAPPDATA%\ConlonHub\openai_api_key.dpapi` only into
the MARVIS process environment and removes it when the server exits.

With MARVIS running, open a second PowerShell window in `Projects\Core` and
create its encrypted local access credential once:

```powershell
.\scripts\setup_marvis_access.ps1
```

The helper creates the local principal and encrypts the one-time bearer
credential with Windows DPAPI without displaying the credential. Then start a
private authenticated conversation:

```powershell
.\scripts\chat_marvis.ps1
```

Type `exit` to finish. The helper decrypts the local MARVIS bearer credential
in memory and automatically keeps the conversation ID for follow-up messages.

## Private phone access

MARVIS includes a mobile web chat at `/phone`. For access away from home, keep
the application bound to `127.0.0.1` and publish it only inside a private
Tailscale network with Tailscale Serve:

```powershell
tailscale serve --bg 8000
```

Install Tailscale on the phone and sign in to the same private network, then
open the HTTPS address printed by Tailscale and add `/phone`. Tailscale Serve
adds the signed-in user's identity headers to proxied requests. Do not use
Tailscale Funnel for MARVIS because Funnel makes a service public.

### Pair the phone

The Tailscale identity header alone is not proof: any program on the PC can
call `127.0.0.1:8000` directly and set it. So each phone browser is paired
once. On the PC, from `Projects\Core`:

```powershell
.\scripts\pair_phone.ps1
```

It shows a 6-digit code that works once and expires in 5 minutes (five wrong
attempts cancel it). Open `/phone` on the phone, enter the code, and the
browser receives a device cookie (`HttpOnly`, `Secure`, `SameSite=Strict`).
Every `/phone/api/*` route then requires both the Tailscale header and that
cookie. Only a SHA-256 digest of the cookie is stored, in `core_auth.db`.

```powershell
.\scripts\pair_phone.ps1 -List
.\scripts\pair_phone.ps1 -Revoke "<device-id>"
```

Threat model: pairing stops other programs and other Windows users on the PC
from acting as the phone. It does not stop malware running as your own Windows
user, which could read the browser or the databases directly.

## Create the first API credential

Run the local bootstrap command from `Projects/Core`:

```powershell
python -m app.core.auth.bootstrap --name "MARVIS Owner"
```

It creates a principal in `Databases/core_auth.db` and prints one bearer token.
Store that token securely when it is shown; only its verifier is retained and the
token cannot be recovered later. The bootstrap operation is local-only and is not
exposed as an HTTP endpoint.

List non-secret credential metadata or revoke one key without deleting other
principals and credentials:

```powershell
python -m app.core.auth.revoke --list
python -m app.core.auth.revoke --key-id "key-id-before-the-dot"
```

Only the key ID, principal ID, and creation time are listed. Full tokens, secrets,
salts, and verifier digests are never returned.

To enable OpenAI-backed AI responses without the Windows secure launcher, set
the API key in the process environment. The key is never stored by the
application:

```powershell
$env:OPENAI_API_KEY = "your-api-key"
```

The default model is `gpt-5.6-luna`. Select a different available model with:

```powershell
$env:OPENAI_MODEL = "your-model-id"
```

By default, only the most recent 40 stored messages are sent as context with a
new prompt. Configure an even value from 2 through 200 with:

```powershell
$env:AI_HISTORY_MESSAGE_LIMIT = "40"
```

Prompts are limited to 16,000 characters. The context cap affects only outbound
OpenAI requests; the complete local history remains available for viewing.

Authenticated principals are limited to 10 AI requests per rolling minute by
default. The quota is persisted in SQLite and enforced before any conversation
content is sent externally. Configure a value from 1 through 120 with:

```powershell
$env:AI_REQUESTS_PER_MINUTE = "10"
```

Exceeded requests return HTTP `429` with `Retry-After: 60`.

Without a configured provider, `/ai/status` reports `configuration-required`
and authenticated calls to `POST /ai/respond` return HTTP `503`.
The status response includes the selected provider and model, but never returns
the API key.

## AI conversations

`POST /ai/respond` requires the Core bearer credential. The first request can
omit `conversation_id`; the response returns a generated ID. Include that ID in
later requests to continue the same conversation:

```json
{
  "conversation_id": "returned-conversation-id",
  "prompt": "Continue from our previous exchange."
}
```

Conversation messages are stored locally in `Databases/core_ai.db`, isolated by
authenticated principal. When an OpenAI provider is configured, the stored
history for that conversation is sent to the Responses API with the next prompt.

Authenticated users can inspect or permanently delete their stored conversation:

```http
GET /ai/conversations?limit=20&offset=0
GET /ai/conversations/{conversation_id}
DELETE /ai/conversations/{conversation_id}
```

The conversation index returns creation timestamps and message counts without
including message contents. Pagination is bounded to at most 100 conversations.
Deletion removes both the conversation record and all of its stored messages.

Open:

```text
http://127.0.0.1:8000/
http://127.0.0.1:8000/loaded-modules
http://127.0.0.1:8000/ai/status
http://127.0.0.1:8000/tradingbot/paper-orders
http://127.0.0.1:8000/docs
http://127.0.0.1:8000/tradingbot/paper-account
```

The `/tradingbot/*` and `/ai/conversations` routes require the Core bearer
credential and return HTTP `401` when opened directly in a browser. Use the
**Authorize** button on `/docs` to call them interactively.

## Tests

```powershell
python -m unittest discover -s tests -v
```

The suite covers TradingBot safety behaviour, the Core module registry and loader, the AI Assistant router, and ASGI-level smoke tests exercising the assembled application end to end.
The local paper-order database is created at `Databases/paper_orders.db` from the repository root. It is generated automatically, survives application restarts, and is excluded from Git.

## Hub home page

With MARVIS running, open `http://127.0.0.1:8000/hub` on the PC. It shows the
module map, MARVIS status, the paper account and recent paper orders, how many
actions are waiting for approval, and the last backup. It is read-only,
refreshes every 15 seconds, and refuses requests from the phone proxy.

## XAU/USD paper strategy

A simple, testable gold strategy that runs only on prices you export
yourself; nothing is fetched from the internet and nothing is traded. Export
daily XAU/USD bars as CSV from your charting or broker platform (TradingView
and MT5 exports both work), then from `Projects\Core`:

```powershell
.\scripts\xau.ps1 -Import "C:\path\to\XAUUSD_D1.csv" -Timeframe D1
.\scripts\xau.ps1 -Signal
.\scripts\xau.ps1 -Backtest
```

Rules: buy when the 20-day average crosses above the 50-day, exit when it
crosses back, stop 2×ATR, target 3×ATR, 1% risk per trade. The hub page shows
the latest signal, the backtest and its equity curve. MARVIS can read both;
to act on a signal, ask MARVIS for the paper order and approve it on the
phone. Past backtest results do not predict future returns.

## Long-term memory

MARVIS can read notes you keep about decisions, facts and preferences. From
`Projects\Core`:

```powershell
.\scripts\memory.ps1                                   # recent notes
.\scripts\memory.ps1 -Add -Kind decision -Title "Paper only" -Body "No live trading."
.\scripts\memory.ps1 -Search "backup"
.\scripts\memory.ps1 -Archive "<note-id>"
```

You can also ask MARVIS to remember something: it proposes a note and you
approve it on the phone, like a paper order. Notes are stored in
`Databases/core_memory.db`, included in backups, and archived rather than
deleted.

## Backups

From `Projects\Core`:

```powershell
.\scripts\backup.ps1                  # back up now
.\scripts\backup.ps1 -Verify          # restore-test the newest backup
.\scripts\backup.ps1 -CopyTo E:\      # copy the newest verified backup to a drive
.\scripts\setup_backup_task.ps1       # daily at 03:00 (-Remove to undo)
```

Backups go to `%LOCALAPPDATA%\ConlonHub\backups\YYYYMMDD-HHMMSS\`, outside
the repository. Each holds a consistent copy of every database in
`Databases/` (SQLite online backup, safe while MARVIS runs), integrity-checked,
with a `manifest.json` of SHA-256 digests, row counts and schema versions. The
newest 30 are kept; folders the tool did not create are never touched.
`last_backup.json` records the latest result. `-Verify` copies a backup into a
temporary folder and checks it against the manifest without touching live data.

Backups contain conversations and the audit log; keep any drive used with
`-CopyTo` private. The DPAPI key files in `%LOCALAPPDATA%\ConlonHub` are not
backed up because they only decrypt for this Windows account; after a disk
loss, re-run `store_openai_key.ps1` and `setup_marvis_access.ps1`.

To restore, stop MARVIS, then:

```powershell
Stop-ScheduledTask -TaskName "ConlonHub MARVIS"
.\scripts\backup.ps1 -Restore "$env:LOCALAPPDATA\ConlonHub\backups\<folder>"
Start-ScheduledTask -TaskName "ConlonHub MARVIS"
```

Restore verifies the backup, refuses while MARVIS answers on port 8000, saves
a `pre-restore-…` safety copy of the current databases, and asks you to type
`RESTORE`. Databases not in the backup are left in place.

## Approval gates

MARVIS can only *propose* an ACTION; nothing runs until you approve it. A
proposal replies with the summary, a request ID and an expiry (15 minutes).
At most 5 requests may be pending per user. An approved request runs at most
once.

```http
GET  /approvals
GET  /approvals/{request_id}
POST /approvals/{request_id}/approve
POST /approvals/{request_id}/reject
```

These require the Core bearer credential. The phone chat uses the same routes
under `/phone/api/approvals`. Requests made through the phone can only be
decided through the phone, and bearer requests only with the bearer credential.

The first ACTION is `trading.place_paper_order`. Ask MARVIS on the phone for a
paper order (for example "place a paper buy of 0.01 BTC-GBP at 50000"); a
**Pending approvals** card appears above the chat with Approve and Reject
buttons. Orders over the limit, or that paper cash cannot cover, are refused
before any approval is created. Everything stays simulated.

## Paper-order API

Every `/tradingbot` endpoint requires the Core bearer credential
(`Authorization: Bearer <token>`); unauthenticated requests return HTTP `401`
and never reach the paper broker.

Create a simulated order:

```http
POST /tradingbot/paper-orders
Content-Type: application/json
```

Example request:

```json
{
  "symbol": "BTC-GBP",
  "side": "buy",
  "quantity": "0.01",
  "price": "50000"
}
```

List simulated orders:

```http
GET /tradingbot/paper-orders
```
Orders exceeding the configured value limit return HTTP `400` and are not stored.

View the simulated paper account:

```http
GET /tradingbot/paper-account
```
Value the portfolio with caller-supplied simulated prices:

```http
POST /tradingbot/paper-portfolio
Content-Type: application/json
```

Example request:

```json
{
  "prices": {
    "ETH-GBP": "2600"
  }
}
```

This calculation does not retrieve live prices or place orders.

Calculate realized and unrealized profit and loss with caller-supplied simulated prices:

```http
POST /tradingbot/paper-pnl
Content-Type: application/json
```

Example request:

```json
{
  "prices": {
    "ETH-GBP": "2600"
  }
}
```

This calculation does not retrieve live prices or place orders.

These endpoints never place real orders.
