"""Core engine for the AutoTrade webapp.

Provides:
- a simulated market (random-walk ticks),
- an SMA-crossing strategy,
- a paper-trading order manager (LIMIT/MARKET, BUY/SELL),
- position / cash accounting,
- an event queue that WebSocket clients consume.

Plain Python 3.11 compatible code.
"""
from __future__ import annotations

import asyncio
import random
import uuid
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Tuple

SYMBOLS = ["AAPL", "MSFT", "GOOGL", "AMZN", "TSLA", "NVDA"]
DEFAULT_BASES = {
    "AAPL": 190.0,
    "MSFT": 420.0,
    "GOOGL": 140.0,
    "AMZN": 150.0,
    "TSLA": 250.0,
    "NVDA": 480.0,
}
ORDER_SIDES = ("BUY", "SELL")
ORDER_TYPES = ("LIMIT", "MARKET")

ORDER_STATUS_NEW = "NEW"
ORDER_STATUS_FILLED = "FILLED"
ORDER_STATUS_CANCELLED = "CANCELLED"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sma(values: List[float], period: int) -> Optional[float]:
    """Simple moving average of the last `period` values."""
    if period <= 0 or len(values) < period:
        return None
    window = values[-period:]
    return sum(window) / len(window)


def ema(values: List[float], period: int) -> Optional[float]:
    """Exponential moving average of the last `period` values."""
    if period <= 0 or len(values) < period:
        return None
    if len(values) < 2:
        return None
    alpha = 2.0 / (period + 1.0)
    result = values[0]
    for price in values[1:]:
        result = alpha * price + (1 - alpha) * result
    return result


class Order:
    """A paper-trading order."""

    def __init__(self, symbol: str, side: str, order_type: str,
                 quantity: int, limit_price: Optional[float] = None):
        self.id: str = uuid.uuid4().hex
        self.symbol: str = symbol
        self.side: str = side
        self.order_type: str = order_type
        self.quantity: int = quantity
        self.limit_price: Optional[float] = limit_price
        self.status: str = ORDER_STATUS_NEW
        self.fill_price: Optional[float] = None
        self.created_at: datetime = utcnow()
        self.updated_at: datetime = utcnow()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "side": self.side,
            "order_type": self.order_type,
            "quantity": self.quantity,
            "limit_price": self.limit_price,
            "status": self.status,
            "fill_price": self.fill_price,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


class MarketData:
    """Market data: live Webull snapshots or fallback prices, with a short bar history per symbol.

    If `price_source` is given (callable taking a list of symbols and returning
    a dict symbol -> latest price), prices are refreshed from it each tick.
    If no price_source is available, the last known prices are retained (no random walk).
    """

    def __init__(self, symbols: Optional[List[str]] = None, bases: Optional[Dict[str, float]] = None,
                 seed: int = 42,
                 price_source: Optional[Callable[[List[str]], Dict[str, float]]] = None):
        self.symbols: List[str] = list(symbols) if symbols else list(SYMBOLS)
        self.bases: Dict[str, float] = dict(bases) if bases else dict(DEFAULT_BASES)
        self.price_source: Optional[Callable[[List[str]], Dict[str, float]]] = price_source
        self.prices: Dict[str, float] = {}
        # symbol -> list of (timestamp, price)
        self.history: Dict[str, List[Tuple[datetime, float]]] = {s: [] for s in self.symbols}

    def start(self) -> None:
        if self.price_source is not None:
            try:
                prices = self.price_source(list(self.symbols))
            except Exception:
                prices = {}
            for s in self.symbols:
                price = prices.get(s, self.bases.get(s, 100.0))
                self.prices[s] = float(price)
                self.history[s].append((utcnow(), self.prices[s]))
        else:
            # No price source: keep last known prices, do not generate random walk
            for s in self.symbols:
                if s not in self.prices:
                    price = self.bases.get(s, 100.0)
                    self.prices[s] = price
                self.history[s].append((utcnow(), self.prices.get(s, 100.0)))

    def update_symbols(self, symbols: List[str]) -> None:
        """Replace the watchlist of symbols and reset prices from the price_source."""
        self.symbols = list(symbols)
        self.prices = {s: self.prices.get(s, 100.0) for s in self.symbols}
        self.history = {s: [] for s in self.symbols}
        # Initialize history from current prices
        for s in self.symbols:
            self.history[s].append((utcnow(), self.prices[s]))
        # Keep history size manageable
        for s in self.symbols:
            if len(self.history[s]) > 300:
                self.history[s] = self.history[s][-300:]

    def tick(self) -> None:
        if self.price_source is not None:
            try:
                prices = self.price_source(list(self.symbols))
            except Exception:
                prices = {}
            for s in self.symbols:
                if s in prices:
                    self.prices[s] = float(prices[s])
        # If no price_source, retain last known prices (no random walk)
        for s in self.symbols:
            self.history[s].append((utcnow(), self.prices[s]))
            if len(self.history[s]) > 300:
                self.history[s].pop(0)

    def last_price(self, symbol: str) -> float:
        return self.prices[symbol]

    def get_history(self, symbol: str, points: int = 100) -> List[Tuple[datetime, float]]:
        hist = self.history[symbol]
        return hist[-points:]


class Strategy:
    """Strategy: SMA cross, EMA cross, RS rating, or Smart Money Concepts."""

    STRATEGY_SMA = "sma"
    STRATEGY_EMA = "ema"
    STRATEGY_RS = "rs"
    STRATEGY_SMC = "smc"

    def __init__(self, strategy_type: str = STRATEGY_SMA,
                 fast_period: int = 5, slow_period: int = 20):
        self.strategy_type = strategy_type
        if strategy_type == self.STRATEGY_SMA:
            if not isinstance(fast_period, int) or fast_period <= 0:
                raise ValueError("fast_period must be a positive integer")
            if not isinstance(slow_period, int) or slow_period <= 0:
                raise ValueError("slow_period must be a positive integer")
            if fast_period >= slow_period:
                raise ValueError("fast_period must be smaller than slow_period")
            self.fast_period = fast_period
            self.slow_period = slow_period
        elif strategy_type == self.STRATEGY_EMA:
            if not isinstance(fast_period, int) or fast_period <= 0:
                raise ValueError("fast_period must be a positive integer")
            if not isinstance(slow_period, int) or slow_period <= 0:
                raise ValueError("slow_period must be a positive integer")
            if fast_period >= slow_period:
                raise ValueError("fast_period must be smaller than slow_period")
            self.fast_period = fast_period
            self.slow_period = slow_period
        elif strategy_type == self.STRATEGY_RS:
            # RS rating uses a single period for relative strength
            if not isinstance(fast_period, int) or fast_period <= 0:
                raise ValueError("fast_period must be a positive integer")
            self.fast_period = fast_period
            self.slow_period = None
        elif strategy_type == self.STRATEGY_SMC:
            # Smart Money Concepts uses a different approach
            self.fast_period = fast_period
            self.slow_period = slow_period
        else:
            raise ValueError(f"unknown strategy type: {strategy_type}")
        self._prev_values: Dict[str, Optional[float]] = {}

    def evaluate(self, symbol: str, history: List[Tuple[datetime, float]]) -> Tuple[bool, bool]:
        """Returns (cross_up, cross_down) for the symbol."""
        closes = [p for _, p in history]
        cross_up = False
        cross_down = False

        if self.strategy_type == self.STRATEGY_SMA:
            fast = sma(closes, self.fast_period)
            slow = sma(closes, self.slow_period)
            prev_fast = self._prev_values.get(f"{symbol}_fast")
            prev_slow = self._prev_values.get(f"{symbol}_slow")
            if fast is not None and slow is not None and prev_fast is not None and prev_slow is not None:
                if prev_fast <= prev_slow and fast > slow:
                    cross_up = True
                elif prev_fast >= prev_slow and fast < slow:
                    cross_down = True
            if fast is not None:
                self._prev_values[f"{symbol}_fast"] = fast
            if slow is not None:
                self._prev_values[f"{symbol}_slow"] = slow

        elif self.strategy_type == self.STRATEGY_EMA:
            fast = ema(closes, self.fast_period)
            slow = ema(closes, self.slow_period)
            prev_fast = self._prev_values.get(f"{symbol}_fast")
            prev_slow = self._prev_values.get(f"{symbol}_slow")
            if fast is not None and slow is not None and prev_fast is not None and prev_slow is not None:
                if prev_fast <= prev_slow and fast > slow:
                    cross_up = True
                elif prev_fast >= prev_slow and fast < slow:
                    cross_down = True
            if fast is not None:
                self._prev_values[f"{symbol}_fast"] = fast
            if slow is not None:
                self._prev_values[f"{symbol}_slow"] = slow

        elif self.strategy_type == self.STRATEGY_RS:
            # RS rating: compare recent performance to a benchmark
            # Simple implementation: if price changed significantly up or down
            if len(closes) < self.fast_period:
                return cross_up, cross_down
            recent_closes = closes[-self.fast_period:]
            price_change = (recent_closes[-1] - recent_closes[0]) / recent_closes[0] * 100.0
            # Threshold for signal: 2% move
            if price_change > 2.0:
                cross_up = True
            elif price_change < -2.0:
                cross_down = True

        elif self.strategy_type == self.STRATEGY_SMC:
            # Smart Money Concepts: basic implementation with trend detection
            if len(closes) < 2:
                return cross_up, cross_down
            # Compare last two closes for basic trend
            if closes[-1] > closes[-2]:
                cross_up = True
            elif closes[-1] < closes[-2]:
                cross_down = True

        # Store current values for next evaluation
        if self.strategy_type in (self.STRATEGY_SMA, self.STRATEGY_EMA):
            if 'fast' in locals():
                pass  # already stored above
            if 'slow' in locals():
                pass  # already stored above

        return cross_up, cross_down


class OrderManager:
    """Creates orders; execution is driven by the Engine."""

    def __init__(self, market: MarketData):
        self.market = market
        self.orders: Dict[str, Order] = {}

    def create(self, symbol: str, side: str, order_type: str,
               quantity: int, limit_price: Optional[float] = None) -> Order:
        if symbol not in self.market.prices:
            raise ValueError(f"unknown symbol: {symbol}")
        if side not in ORDER_SIDES:
            raise ValueError(f"invalid side: {side}")
        if order_type not in ORDER_TYPES:
            raise ValueError(f"invalid order_type: {order_type}")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            raise ValueError("quantity must be a positive integer")
        if order_type == "LIMIT":
            if limit_price is None or not isinstance(limit_price, (int, float)) or limit_price <= 0:
                raise ValueError("limit_price is required for LIMIT orders")
        order = Order(symbol=symbol, side=side, order_type=order_type,
                      quantity=quantity, limit_price=limit_price)
        self.orders[order.id] = order
        return order

    def get(self, order_id: str) -> Optional[Order]:
        return self.orders.get(order_id)

    def cancel(self, order_id: str) -> Order:
        order = self.orders.get(order_id)
        if order is None:
            raise ValueError(f"order not found: {order_id}")
        if order.status != ORDER_STATUS_NEW:
            raise ValueError(f"order is not cancellable: {order_id}")
        order.status = ORDER_STATUS_CANCELLED
        order.updated_at = utcnow()
        return order

    def execute(self, order: Order, price: float) -> None:
        order.status = ORDER_STATUS_FILLED
        order.fill_price = price
        order.updated_at = utcnow()


class Engine:
    """Wires the market, strategy, order manager, positions and automation."""

    def __init__(self, symbols: Optional[List[str]] = None,
                 tick_interval: float = 1.0,
                 strategy_type: str = Strategy.STRATEGY_SMA,
                 fast_period: int = 5,
                 slow_period: int = 20,
                 order_quantity: int = 1,
                 initial_cash: float = 100_000.0,
                 automation_enabled: bool = False,
                 market: Optional[MarketData] = None,
                 strategy: Optional[Strategy] = None,
                 price_source: Optional[Callable[[List[str]], Dict[str, float]]] = None):
        self.market: MarketData = market if market is not None else MarketData(symbols, price_source=price_source)
        self.market.start()
        if strategy is not None:
            self.strategy = strategy
        else:
            self.strategy = Strategy(
                strategy_type=strategy_type,
                fast_period=fast_period,
                slow_period=slow_period,
            )
        self.tick_interval: float = tick_interval
        self.order_quantity: int = order_quantity
        self.cash: float = initial_cash
        # symbol -> {"qty": int, "cost_sum": float}
        self.positions: Dict[str, Dict[str, float]] = {}
        self.automation_enabled: bool = automation_enabled
        self.paused: bool = False
        self.running: bool = False
        self._task: Optional[asyncio.Task] = None
        self._order_manager = OrderManager(self.market)
        self._event_queue: "asyncio.Queue" = asyncio.Queue()

    # ---------- lifecycle ----------

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self.running = True
        self._task = asyncio.create_task(self._run())

    def stop(self) -> None:
        self.running = False
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _run(self) -> None:
        while self.running:
            await self._step()
            await asyncio.sleep(self.tick_interval)

    async def _step(self) -> None:
        self.market.tick()
        self._drain_orders()
        self._evaluate_strategy()
        self._emit({"type": "tick",
                    "prices": {s: round(self.market.last_price(s), 4) for s in self.market.symbols}})

    # ---------- orders ----------

    def create_order(self, symbol: str, side: str, order_type: str,
                     quantity: int, limit_price: Optional[float] = None) -> Order:
        if side == "SELL":
            pos = self.positions.get(symbol)
            if pos is None or pos["qty"] < quantity:
                raise ValueError(f"insufficient position for SELL: {symbol}")
        order = self._order_manager.create(symbol=symbol, side=side,
                                            order_type=order_type,
                                            quantity=quantity,
                                            limit_price=limit_price)
        self._emit({"type": "order", "order": order.to_dict()})
        # A LIMIT order that already crosses executes immediately at the market price.
        if order.order_type == "LIMIT":
            price = self.market.last_price(symbol)
            if (order.side == "BUY" and price <= order.limit_price) or \
               (order.side == "SELL" and price >= order.limit_price):
                self._execute_order(order, price)
        return order

    def cancel_order(self, order_id: str) -> Order:
        order = self._order_manager.cancel(order_id)
        self._emit({"type": "order", "order": order.to_dict()})
        return order

    def _drain_orders(self) -> None:
        for order in list(self._order_manager.orders.values()):
            if order.status != ORDER_STATUS_NEW:
                continue
            price = self.market.last_price(order.symbol)
            if order.order_type == "LIMIT":
                if order.side == "BUY" and price <= order.limit_price:
                    self._execute_order(order, price)
                elif order.side == "SELL" and price >= order.limit_price:
                    self._execute_order(order, price)
            else:
                self._execute_order(order, price)

    def _execute_order(self, order: Order, price: float) -> None:
        self._order_manager.execute(order, price)
        if order.side == "BUY":
            cost = order.quantity * price
            self.cash -= cost
            pos = self.positions.setdefault(order.symbol, {"qty": 0, "cost_sum": 0.0})
            pos["qty"] += order.quantity
            pos["cost_sum"] += cost
        else:
            proceeds = order.quantity * price
            self.cash += proceeds
            pos = self.positions.get(order.symbol)
            if pos is None:
                raise RuntimeError(f"sell fill without position: {order.symbol}")
            pos["qty"] -= order.quantity
            pos["cost_sum"] -= order.quantity * price
            if pos["qty"] <= 0:
                del self.positions[order.symbol]
        self._emit({"type": "positions", "data": self.positions_summary()})
        self._emit({"type": "order", "order": order.to_dict()})

    # ---------- strategy / automation ----------

    def _evaluate_strategy(self) -> None:
        for symbol in self.market.symbols:
            history = self.market.history[symbol]
            cross_up, cross_down = self.strategy.evaluate(symbol, history)
            if cross_up:
                self._handle_cross(symbol, "BUY")
            elif cross_down:
                self._handle_cross(symbol, "SELL")

    def _handle_cross(self, symbol: str, direction: str) -> None:
        if direction == "BUY":
            if symbol in self.positions:
                return  # already long
            if not self.automation_enabled or self.paused:
                return
            qty = self.order_quantity
            price = self.market.last_price(symbol)
            if self.cash < qty * price:
                return
            self.create_order(symbol=symbol, side="BUY",
                              order_type="MARKET", quantity=qty)
        else:
            pos = self.positions.get(symbol)
            if not pos or pos["qty"] <= 0:
                return
            qty = int(pos["qty"])
            self.create_order(symbol=symbol, side="SELL",
                              order_type="MARKET", quantity=qty)

    # ---------- config / automation control ----------

    def set_config(self, strategy_type: Optional[str] = None,
                   fast_period: Optional[int] = None,
                   slow_period: Optional[int] = None,
                   order_quantity: Optional[int] = None,
                   tick_interval: Optional[float] = None) -> None:
        if strategy_type is not None:
            if strategy_type not in (Strategy.STRATEGY_SMA,
                                     Strategy.STRATEGY_EMA,
                                     Strategy.STRATEGY_RS,
                                     Strategy.STRATEGY_SMC):
                raise ValueError(f"unknown strategy type: {strategy_type}")
            self.strategy.strategy_type = strategy_type
        if fast_period is not None:
            if not isinstance(fast_period, int) or fast_period <= 0:
                raise ValueError("fast_period must be a positive integer")
            if fast_period >= self.strategy.slow_period:
                raise ValueError("fast_period must be smaller than slow_period")
            self.strategy.fast_period = fast_period
        if slow_period is not None:
            if not isinstance(slow_period, int) or slow_period <= 0:
                raise ValueError("slow_period must be a positive integer")
            if slow_period <= self.strategy.fast_period:
                raise ValueError("slow_period must be greater than fast_period")
            self.strategy.slow_period = slow_period
        if order_quantity is not None:
            if not isinstance(order_quantity, int) or order_quantity <= 0:
                raise ValueError("order_quantity must be a positive integer")
            self.order_quantity = order_quantity
        if tick_interval is not None:
            if not isinstance(tick_interval, (int, float)) or tick_interval <= 0:
                raise ValueError("tick_interval must be positive")
            self.tick_interval = float(tick_interval)

    def set_automation(self, enabled: bool) -> None:
        self.automation_enabled = enabled

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def is_paused(self) -> bool:
        return self.paused

    # ---------- queries / events ----------

    def positions_summary(self) -> List[dict]:
        out: List[dict] = []
        for symbol, pos in self.positions.items():
            qty = int(pos["qty"])
            if qty <= 0:
                continue
            price = self.market.last_price(symbol)
            avg_cost = pos["cost_sum"] / qty if qty else None
            market_value = qty * price
            pnl = (price - avg_cost) * qty if avg_cost is not None else 0.0
            out.append({
                "symbol": symbol,
                "qty": qty,
                "avg_cost": round(avg_cost, 4) if avg_cost is not None else None,
                "price": round(price, 4),
                "market_value": round(market_value, 4),
                "pnl": round(pnl, 4),
            })
        return out

    def portfolio_summary(self) -> dict:
        positions = self.positions_summary()
        total_value = sum(p["market_value"] for p in positions) + self.cash
        return {
            "cash": round(self.cash, 2),
            "positions": positions,
            "total_value": round(total_value, 2),
        }

    def all_orders(self) -> List[dict]:
        return [o.to_dict() for o in self._order_manager.orders.values()]

    def get_snapshot(self) -> dict:
        return {
            "cash": round(self.cash, 2),
            "positions": self.positions_summary(),
            "orders": self.all_orders(),
            "quotes": self.get_quotes(),
            "config": {
                "strategy_type": self.strategy.strategy_type,
                "fast_period": self.strategy.fast_period,
                "slow_period": self.strategy.slow_period,
                "order_quantity": self.order_quantity,
                "tick_interval": self.tick_interval,
            },
            "automation": {"enabled": self.automation_enabled,
                           "paused": self.paused,
                           "running": self.running},
        }

    def get_quotes(self) -> List[dict]:
        quotes: List[dict] = []
        for s in self.market.symbols:
            price = self.market.last_price(s)
            hist = self.market.history[s]
            prev = hist[-2][1] if len(hist) >= 2 else price
            change_pct = ((price - prev) / prev * 100.0) if prev else 0.0
            quotes.append({
                "symbol": s,
                "price": round(price, 4),
                "change_pct": round(change_pct, 4),
            })
        return quotes

    def get_signals(self) -> List[dict]:
        """Return list of symbols with strategy signals (cross_up/cross_down).
        
        Each entry contains:
        - symbol: the symbol
        - price: current price
        - signal: "buy", "sell", or "none"
        - strategy: the strategy type
        """
        signals: List[dict] = []
        for symbol in self.market.symbols:
            history = self.market.history[symbol]
            cross_up, cross_down = self.strategy.evaluate(symbol, history)
            price = self.market.last_price(symbol)
            if cross_up:
                signals.append({
                    "symbol": symbol,
                    "price": round(price, 4),
                    "signal": "buy",
                    "strategy": self.strategy.strategy_type,
                })
            elif cross_down:
                signals.append({
                    "symbol": symbol,
                    "price": round(price, 4),
                    "signal": "sell",
                    "strategy": self.strategy.strategy_type,
                })
        return signals

    # ---------- events ----------

    def _emit(self, event: dict) -> None:
        self._event_queue.put_nowait(event)

    async def event_iterator(self):
        """Yield queued events (used by the /ws endpoint)."""
        while True:
            event = await self._event_queue.get()
            yield event
