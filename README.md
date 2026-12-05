# Ill Fortune Trader

A personal trading platform for MetaTrader 5 (MT5), built end to end with AI coding agents. It has a Python bridge that talks to the MT5 terminal and enforces trading rules on the server, and a Next.js web app (installable PWA) with a live chart, order ticket, journal, an AI assistant with voice, and automated trading agents that are tested before they go live.

The main idea: **the rules cannot be bypassed from the UI, and they cannot be bypassed by the AI either.** Every order, whether it comes from a button, the AI chat or an agent, goes through one gate (`TradeGate`) in the bridge. Rule values live only in the server's `.env` (manual trading) or in each agent's own limits, never in the browser.

> Not financial advice. This is a hobby project. It refuses to trade on a real account unless you explicitly set `ALLOW_REAL_ACCOUNT=true`. Use a demo account first and test everything yourself. The user interface and the AI prompts are in Swedish.

## What is in it

- **Trading workspace** with movable panels: chart (draw tools saved per symbol, indicators such as MA/EMA, Bollinger, RSI, MACD, sessions and fair value gaps), draggable SL/TP lines and partial take-profits (TP1-TP3) directly on the chart, order ticket (market, limit, stop; SL always required), positions and orders, news panel.
- **Multiple MT5 accounts** (demo and real) that can be switched in the sidebar.
- **Journal** with a calendar of results per day, statistics, charts and notes per trade.
- **AI assistant** that drives the Claude Code or Codex CLIs headless over an MCP server (`bridge/app/mcp_server.py`). The AI gets tools for account overview, prices, candles, journal, rule events, order preview and, only if you switch it on, placing and closing orders. The CLIs get no shell, file or web tools and never see the bridge's secrets. There is a voice mode (speech in and out) as well.
- **Strategies and agents.** Strategy templates, custom rule expressions (`bridge/app/expr.py`) and AI-driven strategies with a knowledge base. Each agent runs on its own account with its own limits (max lot, max positions, max loss per day and in total) and an event log.
- **Lab.** Backtests of rule strategies, and *blind tests* of AI strategies: instrument, dates and price levels are hidden so the AI only sees closed bars, the first part of the period is used for trading and learning, the lessons are condensed into principles and frozen, and only the out-of-sample part says whether the strategy holds. Each test gets an AI summary, and tests can be compared. A research mode searches for strategy candidates.
- **News filter** based on an economic calendar, notifications (web push) and usage tracking for the AI subscriptions.

## Architecture

```
 Browser / phone (PWA)             Next.js server                    Windows server
┌──────────────────┐  HTTPS   ┌──────────────────────────┐  HTTP   ┌─────────────────────────────┐
│ Next.js frontend │────────▶│ server routes             │────────▶│ FastAPI bridge              │
│ chart, ticket,   │          │ • app login (password)    │ API key │  • rule engine (TradeGate)  │
│ journal, AI,     │          │ • proxy adds BRIDGE_API_KEY│        │  • agent host + AI + MCP    │
│ agents, lab      │◀═══ WSS (short-lived ticket) ═════════════════│  • SQLite: day state, log   │
└──────────────────┘          │ • Supabase (journal, opt.)│         │  • MetaTrader5 Python API   │
                              └──────────────────────────┘         └─────────────────────────────┘
```

- **No secrets in the browser.** The bridge API key and the Supabase key stay on the Next.js server. The browser only gets a one-time ticket (60 s) for the WebSocket.
- **One write path.** `TradeGate` is the only route to broker writes. Agents trade on closed bars through the same gate.
- **Real accounts are blocked** until `ALLOW_REAL_ACCOUNT=true` is set in the bridge's `.env`.
- A mock broker (`bridge/app/mock_client.py`) makes it possible to develop and test everything without MT5.

## Rules (tested in `bridge/tests/test_rules.py`)

| Rule | Rejection code |
|---|---|
| A stop loss is required on every new order, on the correct side of the price | `SL_REQUIRED`, `SL_WRONG_SIDE` |
| Max lot size (`RULE_MAX_LOT`, optionally per symbol) | `MAX_LOT` |
| Max open positions including pending orders (`RULE_MAX_OPEN_POSITIONS`) | `MAX_POSITIONS` |
| Daily loss limit (equity vs. start of day): trading is locked for the rest of the day, and the lock does not release if equity recovers | `DAY_LOCKED` |
| The loss at stop loss may not exceed what is left of the daily limit | `RISK_EXCEEDS_DAILY_LIMIT` |
| Daily profit target reached: "done for today" (optional lock with `RULE_LOCK_ON_PROFIT_TARGET`) | none |
| A stop loss cannot be removed or moved further away | `SL_REQUIRED`, `SL_WIDENING` |
| Closing a position is always allowed, even when the day is locked | none |

Agents have the same SL rules plus their own limits, set per agent. Every rejection, lock, order, modification and close is written to `rule_events`. "The day" starts at midnight in `TRADING_TZ`. The values in `bridge/.env.example` are neutral examples; choose your own.

## Stack

- **Bridge:** Python 3.12+, FastAPI, SQLite, the `MetaTrader5` package (Windows only), MCP server for the AI tools.
- **Web:** Next.js 15 (app router), React 19, TypeScript, KLineChart, react-grid-layout, recharts, optional Supabase journal.
- **AI:** Claude Code / Codex CLIs driven headless (your own subscription), optional OpenAI realtime/TTS for voice.
- **Deploy:** PowerShell scripts for a Windows server (scheduled tasks, watchdog, Caddy for HTTPS) in `deploy/`.

## How it was built with AI

The project was built by one person directing AI coding agents, mainly Claude Code, in a plan, implement, test, review loop:

- The owner wrote the requirements and the safety rules (the table above). The agent turned them into code and tests, and the rules are covered by automated tests that must stay green (see `CLAUDE.md`).
- `CLAUDE.md` holds the project context and the non-negotiable rules, so every new agent session starts with the same guardrails, for example "never add a way to skip the rules from the web app" and "the AI never gets shell or file tools".
- The AI features were designed to be honest about results: blind tests, out-of-sample reporting and a warning when there are too few trades.
- Everything was run and verified against a mock broker and an MT5 demo account before use. The bridge has 200+ automated tests.

## Run it locally (mock mode, no MT5 needed)

```bash
# 1. Bridge
cd bridge
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env        # set BRIDGE_API_KEY (min. 32 characters)
.venv/bin/uvicorn app.main:app --port 8000
.venv/bin/pytest -q         # tests

# 2. Web app (in another terminal)
cd web
cp .env.example .env.local  # same BRIDGE_API_KEY, plus APP_PASSWORD and SESSION_SECRET
npm install
npm run dev
```

Open http://localhost:3000 and sign in with your `APP_PASSWORD`. Generate keys with `python -c "import secrets;print(secrets.token_urlsafe(48))"`. The AI features need the Claude Code or Codex CLI installed and logged in on the machine that runs the bridge.

### Environment variables

| File | Variable | Purpose |
|---|---|---|
| `bridge/.env` | `BRIDGE_MODE` | `mock` or `mt5` |
| `bridge/.env` | `BRIDGE_API_KEY` | shared secret between web server and bridge |
| `bridge/.env` | `MT5_PATH`, `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER` | only for `BRIDGE_MODE=mt5`; leave empty if the terminal is already logged in |
| `bridge/.env` | `RULE_*`, `ALLOW_REAL_ACCOUNT` | the manual trading rules |
| `web/.env.local` | `BRIDGE_URL`, `BRIDGE_API_KEY` | where the web server reaches the bridge |
| `web/.env.local` | `APP_PASSWORD`, `SESSION_SECRET` | app login |
| `web/.env.local` | `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | optional journal in your own Supabase project; without it the journal is a local file |
| `web/.env.local` | `NEXT_PUBLIC_BRIDGE_WS_URL` | WebSocket URL, e.g. `wss://bridge.example.com/ws` |

See `bridge/.env.example` for the full list of bridge settings.

## Running it on a Windows server (outline)

1. Install MetaTrader 5 from your broker, log in to a **demo account**, enable algorithmic trading and note the exact symbol names (brokers may add suffixes such as `XAUUSD.s`).
2. Install Python, copy `bridge/` to the server, create a venv, install `requirements.txt`, create `.env` with `BRIDGE_MODE=mt5`.
3. The `MetaTrader5` package must run in the same user session as the terminal, so the bridge is started by a scheduled task at logon rather than as a Windows service. The scripts in `deploy/` set up the tasks, a watchdog and Caddy as the HTTPS reverse proxy. `deploy/mt5_autologin.ps1` takes `-Login` and `-Server` as parameters.
4. Replace the `*.example.com` hostnames in `deploy/Caddyfile`, `deploy/write_web_env.ps1` and `deploy/setup_web_once.ps1` with your own, and point your DNS at the server.
5. Deploy with `TRADER_SSH_HOST=<your ssh host> deploy/deploy.sh [bridge|web|all]`. Only committed code is sent, and the `.env` files on the server are left alone.

Only expose ports 80 and 443. The bridge listens on `127.0.0.1:8000` and its REST API is reached only by the Next.js server.

## Credits and license

Chart: [KLineChart](https://github.com/klinecharts/KLineChart) (Apache-2.0). MetaTrader 5 is a trademark of MetaQuotes Ltd.; this project is not affiliated with MetaQuotes or any broker.

Licensed under the [MIT License](LICENSE).
