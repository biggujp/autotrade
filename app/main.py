"""FastAPI application for the AutoTrade webapp.

Serves:
- REST endpoints (quotes, history, portfolio, positions, orders, config, automation)
- a WebSocket endpoint that pushes ticks / signals / order / position events
- the mobile-first static web UI (index.html + style.css + app.js)
"""
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .engine import Engine


BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

engine = Engine()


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


# ---------- static UI ----------

app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
