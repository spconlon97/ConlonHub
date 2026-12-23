# Conlon Hub Core — Module Reference

Baseline: 2026-10-20, commit `a01042b` (`feature/marvis-tool-orchestration`).

Evidence key: **[code]** read in source · **[test]** covered by the passing suite
(323 OK, 2026-10-20) · **[README]** stated in README, not separately verified ·
**[runtime]** observed on the host · **[unverified]** not checked.

All database paths are relative to the repository root (`Databases/`), not
`Projects/Core`.

## Core (`app/main.py`, `app/core/`)

- **Purpose:** assembles the FastAPI app, includes the `tradingbot`, `ai`, `phone`
  and `auth` routers, and serves `GET /`, `GET /modules`, `GET /loaded-modules`.
  [code]
- **Entry point:** `python -m uvicorn app.main:app`, or `scripts\start_marvis.ps1`.
  [README]
- **Submodules:**
  - `config.py` — pydantic-settings `Settings`, reads `.env`. [code]
  - `registry.py` — static module list for `GET /modules`. [code]
  - `auth/` — bearer credentials, `bootstrap` and `revoke` CLIs,
    `GET /auth/whoami`, security audit log. [code][test]
  - `capabilities/` — registry of read-only capabilities (system modules,
    trading status, paper account, paper orders) used by MARVIS tool
    orchestration. [code]
  - `database/migrations.py` — SQLite migrations. [code]
- **Module system:** `app/modules/base.py` (`ModuleBase` with `start()` /
  `status()`) and `app/modules/loader.py` (instantiates `AIAssistant` and
  `TradingBot` lazily on first request). [code]
- **Data owned:** `Databases/core_auth.db`, `Databases/core_audit.db`. [code]
- **Configuration (names only):** `APP_NAME`, `ENVIRONMENT`, `VERSION`,
  `AI_HISTORY_MESSAGE_LIMIT` (2–200, even), `AI_REQUESTS_PER_MINUTE` (1–120).
  [code]
- **Startup/shutdown:** no lifespan or startup/shutdown hooks are defined. [code]
  Stop with Ctrl+C or by ending the launcher process. [unverified]

## Approval gates (`app/core/approvals/`) — Phase 3A/3B

- **Purpose:** human approval for ACTION capabilities. MARVIS can only
  *propose* an action; a human approves it; it then runs at most once.
  The only registered ACTION is `trading.place_paper_order` (Phase 3C).
  [code][test]
- **`trading.place_paper_order`:** arguments `symbol`, `side` (`buy`/`sell`),
  `quantity`, `price`. `summarize` parses them and refuses orders over the cap
  or that cash/positions cannot cover, before any approval is created; such
  refusals reach the user as a fixed "Approval not created: …" reply. The
  handler calls `TradingBot.place_paper_order()`, which re-checks every limit
  at approval time, and returns the order plus the new paper cash balance.
  [code][test]
- **Chat safeguards (from the 2026-11-07 live test):** a tool request is found
  anywhere in a model reply, including inside prose or backticks. A reply that
  claims an action was approved/placed/recorded, when no READ tool supplied
  data that turn, is replaced with a fixed "No paper order has been placed …"
  message, because nothing executes during a chat turn. A short chat
  "yes"/"approve" while requests are pending gets a fixed pointer to the cards
  without calling the model. [code][test]
- **Phone pairing (Phase 4A):** `/phone/api/*` requires the Tailscale identity
  header **and** a paired-device cookie. `scripts\pair_phone.ps1` issues a
  one-time 6-digit code (5-minute expiry, burned after 5 wrong attempts);
  `POST /phone/api/pair` redeems it and sets an `HttpOnly`/`Secure`/
  `SameSite=Strict` cookie scoped to `/phone`. Only SHA-256 digests of codes
  and tokens are stored (`core_auth.db`, migration component
  `phone_devices`). `-List`/`-Revoke` manage devices. Unpaired attempts are
  audited as `phone.authenticate` / `rejected`; pairing as `phone.pair`.
  Does not defend against malware running as the owner's Windows user.
  [code][test]
- **Phone UI:** `/phone` shows a "Pending approvals" panel (summary, exact
  arguments, live expiry countdown, Approve/Reject) loaded from
  `/phone/api/approvals`, refreshed on load and after every reply; built with
  `textContent` only. [code][test]
- **Model:** `ApprovalRequest` with status `pending`/`approved`/`rejected`/
  `expired`/`executed`/`failed`; `arguments_digest` (SHA-256 of canonical JSON)
  binds an approval to the exact arguments; `outcome` records the result or a
  short failure reason. [code][test]
- **Repository:** `SqliteApprovalRepository` — `create`, `get`, `list_pending`,
  `decide`, `mark_executed`, `mark_failed`. Scoped per principal; 15-minute
  default expiry; at most 5 pending per principal; decided once, never after
  expiry; an outcome is recorded once, only on an approved request; no delete.
  [code][test]
- **Registry check:** `CapabilityRegistry.execute()` refuses ACTION
  capabilities. `execute_approved(request)` is the only way to run one and
  re-checks: status `approved`, capability still registered and still ACTION,
  arguments digest unchanged. ACTION capabilities must define `summarize`.
  [code][test]
- **Orchestration:** when `/ai/respond` or `/phone/api/respond` supplies the
  principal and approval store, ACTION capabilities appear in the catalog as
  proposals. A proposal creates a pending request and ends the turn with a fixed
  reply (summary, request ID, expiry, "nothing has been done yet"). The model has
  no tool to approve or execute. [code][test]
- **Endpoints:** bearer — `GET /approvals`, `GET /approvals/{id}`,
  `POST /approvals/{id}/approve`, `POST /approvals/{id}/reject`. Phone (Tailscale
  identity) — the same under `/phone/api/approvals`. Bearer and phone users are
  different principals. 404 for another principal's request, 409 if not
  pending. Approve = decide → `execute_approved` → `executed` or `failed`, plus
  an `approval.approve`/`approval.reject` audit event. [code][test]
- **At most once:** the decision is committed before execution; a request left
  `approved` by a crash is never re-run and there is no retry endpoint. [code]
- **Data owned:** `Databases/core_approvals.db` (migration component
  `approvals`, version 2), created on first use. [code]

## Hub home page (`app/core/hub/`) — first slice of Phase 4C/5

- **Purpose:** `GET /hub` shows a read-only status page on this PC: module
  map, MARVIS model, paper cash/positions/recent orders, count of pending
  approvals, last backup. Refreshes every 15 s. [code][test]
- **Data:** `GET /hub/api/summary` (JSON). Approvals are a count only
  (`SqliteApprovalRepository.count_pending()`); no conversations, approval
  contents, credentials or file paths. [code][test]
- **Access:** loopback clients only, and any request with a `Tailscale-*`
  header gets 403, so it is not reachable from the phone. GET only. No bearer
  credential: any local program can read these status values. [code][test]
- **Health (Phase 4C, `health.py`):** Ollama answers and has the configured
  model (probes `/api/tags` on a loopback endpoint only, 2 s timeout), free
  space on the data drive (warns under 5 GB), backup age (warns over 36 h).
  Problems appear as plain sentences at the top of the page. [code][test]

## XAU/USD paper strategy (`app/modules/tradingbot/strategy/`) — Phase 6

- **Purpose:** trend-following signals and a backtest for gold on prices the
  owner exports as CSV. Simulation only; it never places orders. [code][test]
- **Prices:** `prices.py` parses TradingView, MT5 (tab, `<DATE>`/`<TIME>`) and
  plain Date/Time/Open/High/Low/Close CSVs (comma, tab or semicolon; ISO,
  `YYYY.MM.DD` or unix times; zone-less times are UTC). Rejects bad rows with
  the line number. Stored in `Databases/market_prices.db` (component
  `market_prices`), re-import replaces matching bars. No network imports in
  the package (tested). [code][test]
- **Strategy (`xauusd.py`):** long only. Buy when the 20-bar SMA crosses above
  the 50-bar SMA, exit when it crosses below; fills at the next bar's open;
  stop 2×ATR(14), target 3×ATR; stop assumed first if a bar hits both; gaps
  fill at the open; 1% equity risk per trade capped by cash; 0.30 cost per
  unit each way. All parameters in `StrategyConfig`. [code][test]
- **MARVIS:** READ `strategy.xauusd_signal`, `strategy.xauusd_backtest`. A
  paper order from a signal still goes through `trading.place_paper_order`
  and its approval card. [code][test]
- **Owner tools:** `scripts\xau.ps1` (`-Import file.csv [-Timeframe D1]`,
  `-Signal`, `-Backtest`, default lists series). Hub page shows the signal,
  backtest figures and an equity curve. [code][test]

## Long-term memory (`app/core/memory/`) — Phase 6, first module

- **Purpose:** decisions, facts, preferences and notes MARVIS can read.
  [code][test]
- **Storage:** `Databases/core_memory.db` (migration component `memory`),
  created on first use. Kinds `decision`/`fact`/`preference`/`note`; title
  ≤120, body ≤4000, ≤10 tags (letters, digits, hyphens). Notes are archived,
  never deleted; no delete method exists. [code][test]
- **MARVIS:** READ `memory.recent`, `memory.search` (all terms must match
  title, body or tags; wildcards literal; ≤50 results). ACTION
  `memory.add_note` goes through the approval gate like paper orders; saved
  with source `marvis`. Note text is data, never instructions. [code][test]
- **Owner tools:** `scripts\memory.ps1` (list, `-Add`, `-Search`, `-Archive`)
  over `python -m app.core.memory.cli`. Hub page shows the count and the five
  newest titles (no bodies). [code][test]

## Backups (`app/core/backup.py`) — Phase 4B

- **Purpose:** daily, verified, local backups of every `Databases/*.db` with a
  tested restore. [code][test]
- **Method:** SQLite online backup API from a read-only source connection
  (consistent while MARVIS runs), `PRAGMA integrity_check` on each copy,
  `manifest.json` with SHA-256, size, per-table row counts and schema versions.
  Written to a `.partial-*` folder and renamed only on success. [code][test]
- **Location:** `%LOCALAPPDATA%\ConlonHub\backups\YYYYMMDD-HHMMSS\`;
  `last_backup.json` holds the latest result (for the Phase 4C health page).
  Keeps the newest 30; prunes only folders matching its name pattern with a
  valid manifest. `pre-restore-*` safety copies are never pruned. [code][test]
- **Verify:** copies into a temp folder and checks digests, integrity, row
  counts and schema versions against the manifest. [code][test]
- **Restore:** refuses while port 8000 answers, refuses a backup that fails
  verification or a target with a leftover `-journal`/`-wal`, takes a safety
  copy first, requires `--confirm RESTORE`; leaves databases not in the backup.
  [code][test]
- **Off-machine:** `--copy-to DIR` copies the newest verified backup to
  `DIR\ConlonHubBackups\` and re-verifies the copy. No cloud destination.
  [code][test]
- **Scripts:** `scripts\backup.ps1` (`-Verify`, `-CopyTo`, `-Restore`),
  `scripts\setup_backup_task.ps1` (daily `ConlonHub Backup` task, `-Remove`).
  [code]
- **Not backed up:** DPAPI key files in `%LOCALAPPDATA%\ConlonHub` (only
  decryptable by this Windows account). [code]

## MARVIS AI Assistant (`app/modules/ai/`)

- **Purpose:** authenticated chat assistant with stored conversations.
- **Endpoints:** `GET /ai/status`, `POST /ai/respond` (auth required),
  `GET /ai/conversations`, `GET /ai/conversations/{id}`,
  `DELETE /ai/conversations/{id}`. [code][test]
- **Tool use:** bounded, read-only tool orchestration (`orchestration.py`) over
  the Core capability registry. [code][test]
- **Phone chat:** `GET /phone`, `GET /phone/api/status`, `POST /phone/api/respond`;
  the page needs the Tailscale Serve identity header, and every `/phone/api/*`
  route also needs a paired-device cookie (see Phone pairing above). [code][test]
- **Providers:**
  - Ollama at `http://127.0.0.1:11434/api/chat`, default `qwen3.5:9b`. [code]
    Ollama 0.40.6 running with `qwen3.5:9b` (Q4_K_M) installed. [runtime]
  - OpenAI (optional), default `gpt-5.6-luna`. [code]
  - LM Studio is not used by the code. [code]
- **Configuration (names only):** `AI_PROVIDER`, `OLLAMA_MODEL`,
  `OLLAMA_ENDPOINT`, `OPENAI_API_KEY` (secret — the launcher decrypts a DPAPI
  file into the process environment only), `OPENAI_MODEL`. [code]
- **Data owned:** `Databases/core_ai.db`, isolated per principal. [code]
- **Limits:** prompts capped at 16,000 characters; per-principal rate limit;
  history sent to OpenAI is capped. [README][test]

## TradingBot — paper only (`app/modules/tradingbot/`)

- **Purpose:** simulated paper trading; never places real orders.
- **Endpoints:** `POST /tradingbot/paper-orders`, `GET /tradingbot/paper-orders`,
  `GET /tradingbot/paper-account`, `POST /tradingbot/paper-portfolio`,
  `POST /tradingbot/paper-pnl`. [code][test]
- **Safeguards:**
  - `live_trading_enabled` defaults to `False`; `True` raises
    `ValueError("Live trading is disabled.")`. [code]
  - Max order value `1000.00`; starting cash `10000.00`. [code][test]
  - No network imports in the module; prices are caller-supplied only. [code]
  - Rejected orders are not stored. [README][test]
- **Data owned:** `Databases/paper_orders.db`. [code]
- **Authentication:** every `/tradingbot/*` route requires the Core bearer
  credential via a router-level `Depends(require_principal)`; routes added to
  this router inherit it. [code][test] There is still a single shared paper
  account, not one per principal.

## Scripts (`scripts/`)

- `start_marvis.ps1` (`-Provider`, `-Model`, `-Reload`), `start_marvis_hidden.py`,
  `setup_marvis_access.ps1`, `chat_marvis.ps1`, `store_openai_key.ps1`. [README]
  Script contents not reviewed. [unverified]

## Verification

From `Projects\Core`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

2026-10-20: 323 tests OK. Output includes five
"Security audit event could not be persisted." lines, likely from tests that
exercise that failure path. [unverified] `Databases/` file hashes were unchanged
by the run.
