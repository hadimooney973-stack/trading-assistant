"""The in-program simulated paper broker. NO REAL TRADING.

There is no live feed and no brokerage connection. The simulated account fills
orders against the historical bars of the configured data provider (synthetic
or CSV) and advances only when the user asks it to evaluate newer bars.

Fill rules (documented in ``docs/paper_trading.md``):

* **At placement**, orders are evaluated against the **latest available bar**.
  A market entry fills at that bar's close plus slippage; a limit entry fills
  there only if the close is at or below the limit (at the lower of the limit
  and the close plus slippage). Filling at the latest close is **optimistic**: a
  real order placed after that bar would fill at a later, unknown price.
* **On later bars** (each "advance"), a working limit entry fills at the bar's
  open if the open is at or below the limit (plus slippage, capped at the
  limit), otherwise at the limit if the bar's low reaches it. An unfilled market
  remainder fills at the open plus slippage. If a bar opens at or below the
  stop before any share is filled, the entry is cancelled.
* **Partial fills**: one bar can fill at most ``participation_rate`` (default
  10%) of its volume; the rest of the entry stays working for later bars.
* **Exits** are evaluated **only on bars after the bar of a fill**. Gap through
  the stop: exit at the (worse) open minus slippage; gap through the target:
  exit at the (better) open; stop touched: exit at the stop minus slippage;
  target touched: exit at the target. If one bar touches both, **the stop is
  assumed to have been hit first** (the conservative reading). An exit closes
  the whole filled quantity and cancels any unfilled remainder.
* **Costs**: the backtester's cost model (per-share commission with a minimum,
  plus fees) on every fill.
* **Cents**: every fill price is a whole cent, rounded against the trader:
  buys up to the next cent, sells down. Order levels are already whole cents.

Everything (orders, fills, account settings, equity snapshots) is stored in
SQLite, so the account survives restarts and can be reset.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict

from trading_assistant.backtesting import CostModel
from trading_assistant.data_provider import BarSize, DataError, MarketDataProvider
from trading_assistant.orders import (
    AccountSnapshot,
    Broker,
    BrokerOrderIds,
    EntryType,
    OrderDraft,
    OrderSafetyError,
    OrderStatus,
    OrderUpdate,
    cent_down,
    cent_up,
)
from trading_assistant.risk_management import Position
from trading_assistant.storage import Storage

logger = logging.getLogger(__name__)

ACCOUNT_ID = "SIMULATED"
ACTIVE_STATUSES = ("working", "partially_filled", "open")
_ENTRY_STATUSES = ("working", "partially_filled")


class SimulatedRejectionError(Exception):
    """The simulated broker rejected an order. The message says why."""


@dataclass(frozen=True)
class SimConfig:
    """Fill-model parameters."""

    costs: CostModel = field(default_factory=CostModel)
    participation_rate: float = 0.10

    def __post_init__(self) -> None:
        if not 0 < self.participation_rate <= 1:
            raise ValueError("participation_rate must be in (0, 1]")


class SimulationReport(BaseModel):
    """What one evaluation did."""

    model_config = ConfigDict(frozen=True)

    through: dict[str, str]
    events: tuple[str, ...]
    bars_processed: int
    orders_evaluated: int

    def line(self) -> str:
        """The one-line summary shown after every evaluation."""
        if not self.through:
            return "Simulation evaluated: no market data or open simulated orders to evaluate."
        parts = ", ".join(f"{_short(ts, tf)} ({tf})" for tf, ts in sorted(self.through.items()))
        return f"Simulation evaluated through bars up to {parts}."


def _short(iso: str, timeframe: str) -> str:
    ts = pd.Timestamp(iso)
    return (
        ts.strftime("%Y-%m-%d")
        if timeframe == BarSize.DAY_1.value
        else ts.strftime("%Y-%m-%d %H:%M")
    )


def _iso(ts: Any) -> str:
    return str(pd.Timestamp(ts).isoformat())


def _parse_id(ids: BrokerOrderIds) -> int:
    prefix = "SIM-"
    if not ids.parent_id.startswith(prefix):
        raise OrderSafetyError(f"not a simulated order id: {ids.parent_id!r}")
    return int(ids.parent_id[len(prefix) :])


class SimulatedBroker(Broker):
    """A local simulated broker over historical bars, persisted in SQLite."""

    name = "simulated broker"

    def __init__(
        self,
        provider: MarketDataProvider,
        storage: Storage,
        starting_cash: float,
        config: SimConfig | None = None,
    ) -> None:
        if starting_cash <= 0:
            raise ValueError("starting_cash must be positive")
        self.provider = provider
        self.storage = storage
        self.config = config or SimConfig()
        self._bar_cache: dict[tuple[str, str], pd.DataFrame] = {}
        if storage.sim_get_state("starting_cash") is None:
            storage.sim_set_state("starting_cash", repr(float(starting_cash)))

    # --- Broker interface: identity ---------------------------------------------------

    def is_connected(self) -> bool:
        """The simulation is always available."""
        return True

    def is_simulated(self) -> bool:
        """Always ``True``: this broker never touches a real account."""
        return True

    def account_id(self) -> str:
        """The simulated account's identifier."""
        return ACCOUNT_ID

    # --- Data -------------------------------------------------------------------------

    def _bars(self, symbol: str, timeframe: str) -> pd.DataFrame:
        key = (symbol, timeframe)
        if key not in self._bar_cache:
            self._bar_cache[key] = self.provider.get_bars(symbol, BarSize(timeframe))
        return self._bar_cache[key]

    def _last_close(self, order: dict[str, Any]) -> float | None:
        try:
            bars = self._bars(order["symbol"], order["timeframe"])
        except DataError:
            return None
        return float(bars["close"].iloc[-1])

    # --- Account ----------------------------------------------------------------------

    @property
    def starting_cash(self) -> float:
        """Cash the account started with (set at creation or reset)."""
        return float(self.storage.sim_get_state("starting_cash") or 0.0)

    def cash(self) -> float:
        """Starting cash, minus purchases and commissions, plus sales."""
        cash = self.starting_cash
        for fill in self.storage.sim_fills():
            notional = fill["quantity"] * fill["price"]
            if fill["side"] == "buy":
                cash -= notional + fill["commission"]
            else:
                cash += notional - fill["commission"]
        return cash

    def open_positions(self) -> list[dict[str, Any]]:
        """Filled, not yet exited simulated positions with their marks."""
        rows = []
        for order in self.storage.sim_orders(ACTIVE_STATUSES):
            if order["filled_quantity"] <= 0:
                continue
            last = self._last_close(order)
            mark = last if last is not None else float(order["avg_entry_price"])
            rows.append(
                {
                    **order,
                    "last_price": mark,
                    "market_value": order["filled_quantity"] * mark,
                    "unrealized_pnl": order["filled_quantity"]
                    * (mark - float(order["avg_entry_price"])),
                }
            )
        return rows

    def realized_pnl(self) -> float:
        """Net realized P&L of closed simulated trades (after commissions)."""
        return float(sum(o["realized_pnl"] for o in self.storage.sim_orders(["closed"])))

    def current_date(self) -> pd.Timestamp | None:
        """Session date of the most recent bar the simulation has evaluated."""
        stamps = [pd.Timestamp(o["last_evaluated_bar"]) for o in self.storage.sim_orders()]
        return max(stamps).normalize() if stamps else None

    def daily_pnl(self) -> float:
        """P&L of the current simulated session: exits that day plus today's mark changes."""
        today = self.current_date()
        if today is None:
            return 0.0
        total = 0.0
        for order in self.storage.sim_orders(["closed"]):
            if order["exit_bar"] and pd.Timestamp(order["exit_bar"]).normalize() == today:
                total += order["realized_pnl"]
        for pos in self.open_positions():
            bars = self._bars(pos["symbol"], pos["timeframe"])
            index = pd.DatetimeIndex(bars.index)
            if index[-1].normalize() != today:
                continue  # no bar for this position today
            first_fill = pd.Timestamp(pos["last_fill_bar"] or pos["placed_bar"])
            if first_fill.normalize() == today:
                reference = float(pos["avg_entry_price"])
            else:
                earlier = bars[index.normalize() < today]
                reference = (
                    float(earlier["close"].iloc[-1])
                    if not earlier.empty
                    else float(pos["avg_entry_price"])
                )
            total += pos["filled_quantity"] * (pos["last_price"] - reference)
        return total

    def account_snapshot(self) -> AccountSnapshot:
        """Equity, positions and today's P&L for the risk checks."""
        positions = self.open_positions()
        equity = self.cash() + sum(p["market_value"] for p in positions)
        return AccountSnapshot(
            account_id=ACCOUNT_ID,
            equity=max(equity, 0.01),
            positions=tuple(
                Position(
                    symbol=p["symbol"],
                    quantity=p["filled_quantity"],
                    entry_price=float(p["avg_entry_price"]),
                    stop_loss=float(p["stop_loss"]),
                    last_price=p["last_price"],
                )
                for p in positions
            ),
            daily_pnl=self.daily_pnl(),
        )

    def reset(self, starting_cash: float) -> None:
        """Erase all simulated orders, fills and history and start again with cash."""
        if starting_cash <= 0:
            raise ValueError("starting_cash must be positive")
        self.storage.sim_reset()
        self.storage.sim_set_state("starting_cash", repr(float(starting_cash)))
        self._bar_cache.clear()
        logger.info("sim_account_reset starting_cash=%s", starting_cash)

    # --- Placement --------------------------------------------------------------------

    def place_bracket(self, draft: OrderDraft) -> BrokerOrderIds:
        """Record a simulated bracket and evaluate it against the latest available bar.

        Raises:
            SimulatedRejectionError: No data, price already beyond the stop or target,
                or not enough simulated cash.
        """
        timeframe = draft.timeframe.value
        try:
            bars = self._bars(draft.symbol, timeframe)
        except DataError as exc:
            raise SimulatedRejectionError(
                f"no {timeframe} data for {draft.symbol}: {exc}"
            ) from None
        last_ts = pd.Timestamp(bars.index[-1])
        last = bars.iloc[-1]
        close = float(last["close"])
        if close <= draft.stop_loss:
            raise SimulatedRejectionError(
                f"latest close {close:,.2f} is at or below the stop {draft.stop_loss:,.2f}"
            )
        if draft.entry_type is EntryType.MARKET and close >= draft.target:
            raise SimulatedRejectionError(
                f"latest close {close:,.2f} is at or above the target {draft.target:,.2f}"
            )
        expected = cent_up(close * (1 + self.config.costs.slippage_bps / 1e4))
        if draft.entry_type is EntryType.LIMIT:
            expected = min(expected, draft.entry_price)
        needed = draft.quantity * expected + self.config.costs.side_cost(draft.quantity, expected)
        cash = self.cash()
        if needed > cash:
            raise SimulatedRejectionError(
                f"insufficient simulated cash: needs {needed:,.2f}, available {cash:,.2f}"
            )
        sim_id = self.storage.sim_insert_order(
            {
                "symbol": draft.symbol,
                "timeframe": timeframe,
                "entry_type": draft.entry_type.value,
                "limit_price": draft.entry_price if draft.entry_type is EntryType.LIMIT else None,
                "stop_loss": draft.stop_loss,
                "target": draft.target,
                "quantity": draft.quantity,
                "status": "working",
                "placed_bar": _iso(last_ts),
                "last_evaluated_bar": _iso(last_ts),
                "message": "placed",
            }
        )
        order = self.storage.sim_get_order(sim_id)
        if order is not None:
            price = self._placement_price(order, close)
            if price is not None:
                self._entry_fill(order, last_ts, float(last["volume"]), price, "entry at placement")
        logger.info("sim_order_placed id=%s symbol=%s", sim_id, draft.symbol)
        return BrokerOrderIds(
            parent_id=f"SIM-{sim_id}",
            stop_id=f"SIM-{sim_id}-STOP",
            target_id=f"SIM-{sim_id}-TARGET",
        )

    def _placement_price(self, order: dict[str, Any], close: float) -> float | None:
        slipped = cent_up(close * (1 + self.config.costs.slippage_bps / 1e4))
        if order["entry_type"] == EntryType.MARKET.value:
            return slipped
        limit = float(order["limit_price"])
        return min(limit, slipped) if close <= limit else None

    # --- Fills ------------------------------------------------------------------------

    def _fillable(self, remaining: int, volume: float) -> int:
        cap = math.floor(self.config.participation_rate * max(volume, 0.0))
        return max(0, min(remaining, cap))

    def _entry_fill(
        self, order: dict[str, Any], bar_ts: pd.Timestamp, volume: float, price: float, why: str
    ) -> bool:
        """Fill as much of the remaining entry as the bar's volume allows."""
        remaining = order["quantity"] - order["filled_quantity"]
        qty = self._fillable(remaining, volume)
        if qty <= 0:
            return False
        commission = self.config.costs.side_cost(qty, price)
        self.storage.sim_add_fill(order["id"], _iso(bar_ts), "buy", qty, price, commission, why)
        filled = order["filled_quantity"] + qty
        previous = (order["avg_entry_price"] or 0.0) * order["filled_quantity"]
        avg = (previous + qty * price) / filled
        status = "open" if filled >= order["quantity"] else "partially_filled"
        message = (
            f"filled {filled}/{order['quantity']} at avg {avg:,.2f}"
            if status == "partially_filled"
            else f"entry filled at avg {avg:,.2f}; stop and target working"
        )
        self.storage.sim_update_order(
            order["id"],
            filled_quantity=filled,
            avg_entry_price=avg,
            status=status,
            last_fill_bar=_iso(bar_ts),
            message=message,
        )
        order.update(
            filled_quantity=filled, avg_entry_price=avg, status=status, last_fill_bar=_iso(bar_ts)
        )
        return True

    def _exit(self, order: dict[str, Any], bar_ts: pd.Timestamp, price: float, reason: str) -> str:
        qty = order["filled_quantity"]
        commission = self.config.costs.side_cost(qty, price)
        self.storage.sim_add_fill(order["id"], _iso(bar_ts), "sell", qty, price, commission, reason)
        fills = self.storage.sim_fills(order["id"])
        bought = sum(
            f["quantity"] * f["price"] + f["commission"] for f in fills if f["side"] == "buy"
        )
        sold = sum(
            f["quantity"] * f["price"] - f["commission"] for f in fills if f["side"] == "sell"
        )
        realized = sold - bought
        message = f"closed at {reason} {price:,.2f}; realized P&L {realized:+,.2f}"
        self.storage.sim_update_order(
            order["id"],
            status="closed",
            exit_bar=_iso(bar_ts),
            exit_price=price,
            exit_reason=reason,
            realized_pnl=realized,
            message=message,
        )
        order.update(status="closed")
        return f"{order['symbol']} #{order['id']}: {message}"

    def _cancel(self, order: dict[str, Any], message: str) -> str:
        status = "open" if order["filled_quantity"] > 0 else "cancelled"
        self.storage.sim_update_order(order["id"], status=status, message=message)
        order.update(status=status)
        return f"{order['symbol']} #{order['id']}: {message}"

    # --- Evaluation -------------------------------------------------------------------

    def _evaluate_bar(self, order: dict[str, Any], ts: pd.Timestamp, bar: pd.Series) -> list[str]:
        events: list[str] = []
        slip = self.config.costs.slippage_bps / 1e4
        o, h, lo = float(bar["open"]), float(bar["high"]), float(bar["low"])
        stop, target = float(order["stop_loss"]), float(order["target"])
        filled_this_bar = False

        if order["status"] in _ENTRY_STATUSES:
            if o <= stop:
                if order["filled_quantity"] == 0:
                    return [
                        self._cancel(
                            order,
                            f"cancelled: bar opened at {o:,.2f}, at or below "
                            f"the stop, before the entry filled",
                        )
                    ]
                events.append(
                    self._cancel(order, "unfilled remainder cancelled: price reached the stop")
                )
            else:
                price: float | None = None
                if order["entry_type"] == EntryType.MARKET.value:
                    price = cent_up(o * (1 + slip))
                else:
                    limit = float(order["limit_price"])
                    if o <= limit:
                        price = min(limit, cent_up(o * (1 + slip)))
                    elif lo <= limit:
                        price = limit
                if price is not None:
                    before = order["filled_quantity"]
                    if self._entry_fill(order, ts, float(bar["volume"]), price, "entry"):
                        filled_this_bar = True
                        events.append(
                            f"{order['symbol']} #{order['id']}: bought "
                            f"{order['filled_quantity'] - before} at {price:,.2f} "
                            f"({order['filled_quantity']}/{order['quantity']} filled)"
                        )

        # Stops and targets only on bars after the bar of a fill.
        if order["filled_quantity"] > 0 and order["status"] != "closed" and not filled_this_bar:
            exit_price: float | None = None
            reason = ""
            if o <= stop:
                exit_price, reason = cent_down(o * (1 - slip)), "gap through stop"
            elif o >= target:
                exit_price, reason = cent_down(o), "gap through target"
            elif lo <= stop:
                exit_price, reason = cent_down(stop * (1 - slip)), "stop"
            elif h >= target:
                exit_price, reason = target, "target"
            if exit_price is not None:
                events.append(self._exit(order, ts, exit_price, reason))
        return events

    def advance(self, reference_symbol: str | None = None) -> SimulationReport:
        """Evaluate every active simulated order against bars newer than it has seen.

        ``reference_symbol`` supplies the "evaluated through" date when no
        order is active. An equity snapshot is stored after every evaluation.
        """
        self._bar_cache.clear()  # pick up new CSV bars on every evaluation
        through: dict[str, str] = {}
        events: list[str] = []
        processed = 0
        active = self.storage.sim_orders(ACTIVE_STATUSES)
        for order in active:
            try:
                bars = self._bars(order["symbol"], order["timeframe"])
            except DataError as exc:
                events.append(f"{order['symbol']} #{order['id']}: not evaluated ({exc})")
                continue
            index = pd.DatetimeIndex(bars.index)
            newer = bars[index > pd.Timestamp(order["last_evaluated_bar"])]
            for ts, bar in newer.iterrows():
                stamp = pd.Timestamp(ts)
                events += self._evaluate_bar(order, stamp, bar)
                self.storage.sim_update_order(order["id"], last_evaluated_bar=_iso(stamp))
                processed += 1
                if order["status"] not in ACTIVE_STATUSES:
                    break
            last = _iso(index[-1])
            if order["timeframe"] not in through or last > through[order["timeframe"]]:
                through[order["timeframe"]] = last
        if not active and reference_symbol is not None:
            try:
                ref = self._bars(reference_symbol, BarSize.DAY_1.value)
                through[BarSize.DAY_1.value] = _iso(ref.index[-1])
            except DataError:
                pass
        report = SimulationReport(
            through=through,
            events=tuple(events),
            bars_processed=processed,
            orders_evaluated=len(active),
        )
        positions = self.open_positions()
        self.storage.sim_add_history(
            through=report.line(),
            cash=self.cash(),
            equity=self.cash() + sum(p["market_value"] for p in positions),
            realized_pnl=self.realized_pnl(),
            unrealized_pnl=sum(p["unrealized_pnl"] for p in positions),
            open_positions=len(positions),
        )
        logger.info("sim_advanced orders=%d bars=%d events=%d", len(active), processed, len(events))
        return report

    # --- Status and cancel ------------------------------------------------------------

    def order_status(self, ids: BrokerOrderIds) -> OrderUpdate:
        """Map the simulated bracket's state to an :class:`OrderUpdate`."""
        order = self.storage.sim_get_order(_parse_id(ids))
        if order is None:
            return OrderUpdate(status=OrderStatus.CANCELLED, message="simulated account was reset")
        status = {
            "working": OrderStatus.SUBMITTED,
            "partially_filled": OrderStatus.PARTIALLY_FILLED,
            "open": OrderStatus.FILLED,
            "closed": OrderStatus.CLOSED,
            "cancelled": OrderStatus.CANCELLED,
        }[order["status"]]
        message = order["message"]
        if order["status"] == "working":
            message = (
                f"working: limit {order['limit_price']:,.2f} not reached yet"
                if order["entry_type"] == EntryType.LIMIT.value
                else "working: waiting for volume"
            )
        return OrderUpdate(
            status=status,
            filled_quantity=order["filled_quantity"],
            avg_fill_price=order["avg_entry_price"],
            message=message,
        )

    def cancel(self, ids: BrokerOrderIds) -> None:
        """Cancel the unfilled part of the entry. A filled position keeps its bracket."""
        order = self.storage.sim_get_order(_parse_id(ids))
        if order is None:
            raise OrderSafetyError("unknown simulated order")
        if order["status"] not in _ENTRY_STATUSES:
            raise OrderSafetyError(
                "nothing to cancel: the entry is no longer working (an open position "
                "closes at its stop or target)"
            )
        self._cancel(order, "unfilled entry cancelled by the user")
