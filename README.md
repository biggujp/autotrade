# AutoTrade Web — automation trading webapp (mobile / tablet)

A responsive web app for a stock automation trading system, built with **Python 3.11 + FastAPI** (backend) and a mobile-first web UI (works on phones and tablets).

The app is based on the Webull Trading API docs (https://developer.webull.co.th/apis/docs/trade-api/getting-started):
account list → place stock order (limit/market) → modify/replace → cancel → order status events.
For development it uses a **simulated market** (random-walk ticks) and **paper trading** (no real orders). To go live, use the Webull OpenAPI client included in `app/webull_client.py` — see "Going live" in README.

If Webull credentials are configured, the market simulation switches to real data: `MarketData` accepts a `price_source` (backed by the Webull snapshot endpoint) and the engine refreshes symbol prices from Webull on every tick (same 6 symbols: AAPL, MSFT, GOOGL, AMZN, TSLA, NVDA).

## Structure

```
trading-webapp/
├── app/
│   ├── engine.py      # market simulator, SMA-crossing strategy, order manager, positions/cash
│   ├── main.py       # FastAPI app: REST + WebSocket + static UI mount + Webull endpoints
│   └── webull_client.py  # Webull OpenAPI client (signed HTTP + token bootstrap)
├── static/
│   ├── index.html    # mobile-first single page (Dashboard / Markets / Automation / Orders)
│   ├── style.css
│   └── app.js
├── requirements.txt
├── run.sh
├── webull_credentials.json  # local only (gitignored): app_key, app_secret, token
└── README.md
```

## Run

Python 3.11 is required (code is 3.11-compatible).

```bash
cd trading-webapp
./run.sh          # starts uvicorn on http://0.0.0.0:8000
```

Or manually:

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 in a mobile or tablet browser.

## Features

- **Simulated market**: random-walk ticks for AAPL, MSFT, GOOGL, AMZN, TSLA, NVDA (1s tick, configurable).
- **Strategy**: SMA cross (fast SMA vs slow SMA). Golden cross (fast > slow) → BUY signal; death cross → SELL (exit) signal.
- **Paper trading**: LIMIT/MARKET orders, BUY/SELL, quantity, limit price; order lifecycle NEW → FILLED/CANCELLED; positions and cash accounting; P&L per position.
- **Automation**: start/stop, pause/resume; when enabled the engine places MARKET orders on signals (buy `order_quantity` shares on golden cross when flat; sell the whole position on death cross).
- **Live feed**: WebSocket `/ws` pushes ticks, order events and position events; initial snapshot on connect.
- **REST API**: see below.

## REST API

| Method | Path | Description |
|---|---|---|
| GET | `/health` | service status |
| GET | `/api/market/quotes` | latest quotes for all symbols |
| GET | `/api/market/history/{symbol}?points=N` | recent price history |
| GET | `/api/portfolio` | cash, positions, total value |
| GET | `/api/positions` | position list with avg cost, market value, pnl |
| GET | `/api/orders` | all orders |
| GET | `/api/orders/{id}` | one order |
| POST | `/api/orders` | place order `{symbol, side, order_type, quantity, limit_price?}` |
| POST | `/api/orders/{id}/cancel` | cancel a NEW order |
| GET | `/api/config` | current strategy config |
| POST | `/api/config` | update `{fast_period, slow_period, order_quantity, tick_interval}` |
| POST | `/api/automation` | `{action: start \| stop \| pause \| resume}` |
| WS | `/ws` | live events (snapshot first) |

WebSocket events: `tick` (prices), `order` (order state change), `positions` (position change).

## Going live (Webull)

A raw-HTTP Webull client (`app/webull_client.py`) is included: every request is signed (HMAC-SHA256, see https://developer.webull.co.th/apis/docs/authentication/signature.md) and the first token is created via `POST /auth/tokens/create`. The token must then be verified in the Webull app (Menu > Messages > OpenAPI Notifications > Check Now > Authorize); afterwards it is reused via the `x-access-token` header.

Credentials are read from `webull_credentials.json` (gitignored; create it with `app_key`, `app_secret`, and optionally `token`) or from env vars `WEBULL_APP_KEY`, `WEBULL_APP_SECRET`, `WEBULL_ACCESS_TOKEN`.

Webull endpoints (defined in `app/main.py`):

| Method | Path | Description |
|---|---|---|
| GET | `/api/webull/status` | token status |
| GET | `/api/webull/accounts` | account list |
| GET | `/api/webull/positions` | positions (optional `?account_id=`) |
| POST | `/api/webull/orders` | place order `{symbol, side, order_type, quantity, limit_price?}` |
| POST | `/api/webull/orders/cancel` | cancel `{account_id, client_order_id}` |

Notes: order placement maps the webapp order fields to the Webull v3 order payload (`build_new_order` in `app/webull_client.py`); until the token is verified in the Webull app these endpoints return 409. The simulated/paper version (no credentials) is unchanged.

## Notes

- Strategy parameters: `fast_period < slow_period` (default 5 < 20).
- SELL orders require an existing position (sell quantity ≤ position qty).
- LIMIT orders fill at the limit price when the market crosses it.
