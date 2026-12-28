"""FastAPI application for the AutoTrade webapp.

Serves:
- REST endpoints (quotes, history, portfolio, positions, orders, config, automation)
- a WebSocket endpoint that pushes ticks / signals / order / position events
- the mobile-first static web UI (index.html + style.css + app.js)
"""
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .engine import Engine
from .webull_client import (WebullAPIError, WebullConfigError,
                            WebullTokenPendingError, build_new_order,
                            get_webull_client)


BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

def _webull_price_source():
    """Return a price_source backed by the Webull market snapshots, or None."""
    try:
        client = get_webull_client()
    except WebullConfigError:
        return None

    def price_source(symbols):
        data = client.get_market_snapshots(symbols)
        return {item["symbol"]: float(item["price"])
                for item in data if isinstance(item, dict) and "price" in item}
    return price_source


engine = Engine(price_source=_webull_price_source())


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine.start()
    yield
    engine.stop()


app = FastAPI(title="AutoTrade Web", lifespan=lifespan)


# ---------- request models ----------

class PlaceOrderRequest(BaseModel):
    symbol: str
    side: str
    order_type: str
    quantity: int
    limit_price: Optional[float] = None


class ConfigUpdate(BaseModel):
    strategy_type: Optional[str] = None
    fast_period: Optional[int] = None
    slow_period: Optional[int] = None
    order_quantity: Optional[int] = None
    tick_interval: Optional[float] = None


class AutomationAction(BaseModel):
    action: str


# ---------- health ----------

@app.get("/health")
def health():
    return {"status": "ok", "running": engine.running}


# ---------- market data ----------

@app.get("/api/market/quotes")
def market_quotes():
    return {"quotes": engine.get_quotes()}


@app.get("/api/market/history/{symbol}")
def market_history(symbol: str, points: int = 100):
    if symbol not in engine.market.symbols:
        raise HTTPException(status_code=404, detail=f"unknown symbol: {symbol}")
    if not isinstance(points, int) or points <= 0:
        raise HTTPException(status_code=400, detail="points must be a positive integer")
    points = min(points, 300)
    data = engine.market.get_history(symbol, points)
    return {"symbol": symbol, "points": [[ts.isoformat(), round(p, 4)] for ts, p in data]}


# ---------- portfolio / positions ----------

@app.get("/api/portfolio")
def portfolio():
    return engine.portfolio_summary()


@app.get("/api/positions")
def positions():
    return {"positions": engine.positions_summary()}


# ---------- orders ----------

@app.get("/api/orders")
def list_orders():
    return {"orders": engine.all_orders()}


@app.get("/api/orders/{order_id}")
def get_order(order_id: str):
    order = engine._order_manager.get(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail=f"order not found: {order_id}")
    return order.to_dict()


@app.post("/api/orders")
def place_order(payload: PlaceOrderRequest):
    try:
        order = engine.create_order(symbol=payload.symbol,
                                    side=payload.side,
                                    order_type=payload.order_type,
                                    quantity=payload.quantity,
                                    limit_price=payload.limit_price)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return order.to_dict()


@app.post("/api/orders/{order_id}/cancel")
def cancel_order(order_id: str):
    if engine._order_manager.get(order_id) is None:
        raise HTTPException(status_code=404, detail=f"order not found: {order_id}")
    try:
        order = engine.cancel_order(order_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return order.to_dict()


# ---------- strategy config ----------

@app.get("/api/config")
def get_config():
    return engine.get_snapshot()["config"]


@app.get("/api/signals")
def get_signals():
    return {"signals": engine.get_signals()}


@app.post("/api/config")
def update_config(payload: ConfigUpdate):
    try:
        engine.set_config(strategy_type=payload.strategy_type,
                          fast_period=payload.fast_period,
                          slow_period=payload.slow_period,
                          order_quantity=payload.order_quantity,
                          tick_interval=payload.tick_interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return engine.get_snapshot()["config"]


# ---------- automation ----------

@app.get("/api/automation")
def automation_status():
    snap = engine.get_snapshot()
    return snap["automation"]


@app.post("/api/automation")
def set_automation_action(payload: AutomationAction):
    action = payload.action
    if action == "start":
        engine.set_automation(True)
    elif action == "stop":
        engine.set_automation(False)
    elif action == "pause":
        engine.pause()
    elif action == "resume":
        engine.resume()
    else:
        raise HTTPException(status_code=400, detail="action must be one of: start, stop, pause, resume")
    return engine.get_snapshot()["automation"]


# ---------- websocket ----------

@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    await websocket.accept()
    await websocket.send_text(json.dumps({"type": "snapshot", "data": engine.get_snapshot()}))
    try:
        async for event in engine.event_iterator():
            await websocket.send_text(json.dumps(event))
    except WebSocketDisconnect:
        pass


# ---------- webull api (real money) ----------

class WebullPlaceOrderRequest(BaseModel):
    symbol: str
    side: str
    order_type: str
    quantity: int
    limit_price: Optional[float] = None


class WebullCancelRequest(BaseModel):
    account_id: str
    client_order_id: str


def _webull_client_or_503():
    try:
        return get_webull_client()
    except WebullConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.get("/api/webull/status")
def webull_status():
    client = _webull_client_or_503()
    if client.token is None:
        return {"configured": True, "token": None, "status": "NO_TOKEN"}
    try:
        info = client.check_token()
    except WebullAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"configured": True, "status": info.get("status")}


@app.get("/api/webull/accounts")
def webull_accounts():
    client = _webull_client_or_503()
    try:
        client.ensure_token()
        accounts = client.list_accounts()
    except WebullTokenPendingError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except WebullAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"accounts": accounts}


@app.get("/api/webull/positions")
def webull_positions(account_id: Optional[str] = None):
    client = _webull_client_or_503()
    try:
        client.ensure_token()
        if account_id is None:
            accounts = client.list_accounts()
            if not accounts:
                return {"positions": []}
            account_id = accounts[0].get("account_id")
        positions = client.get_account_positions(account_id)
    except WebullTokenPendingError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except WebullAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"positions": positions}


@app.post("/api/webull/orders")
def webull_place_order(payload: WebullPlaceOrderRequest):
    client = _webull_client_or_503()
    try:
        client.ensure_token()
        accounts = client.list_accounts()
        if not accounts:
            raise HTTPException(status_code=404, detail="no accounts found")
        account_id = accounts[0].get("account_id")
        client_order_id = uuid.uuid4().hex[:32]
        new_orders = [build_new_order(client_order_id, payload.symbol, payload.side,
                                       payload.order_type, payload.quantity,
                                       payload.limit_price)]
        result = client.place_order(account_id, new_orders)
    except WebullTokenPendingError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except WebullAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"order": result}


@app.post("/api/webull/orders/cancel")
def webull_cancel_order(payload: WebullCancelRequest):
    client = _webull_client_or_503()
    try:
        client.ensure_token()
        result = client.cancel_order(payload.account_id, payload.client_order_id)
    except WebullTokenPendingError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except WebullAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"order": result}


# ---------- static UI ----------

app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
