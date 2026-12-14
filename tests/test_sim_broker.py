"""Simulated paper broker: fills, stops, targets, rejections, partial fills and accounting.

Bars are hand-built and can be extended mid-test to model new data arriving, so
every fill price, commission and P&L below has an exact expected value.
"""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd
import pytest

from trading_assistant.backtesting import CostModel
from trading_assistant.config import RiskSettings
from trading_assistant.data_provider import (
    MARKET_TZ,
    BarSize,
    DataUnavailableError,
    MarketDataProvider,
)
from trading_assistant.orders import (
    BrokerOrderIds,
    EntryType,
    OrderDraft,
    OrderManager,
    OrderSafetyError,
    OrderStatus,
)
from trading_assistant.sim_broker import (
    ACCOUNT_ID,
    SimConfig,
    SimulatedBroker,
    SimulatedRejectionError,
)
from trading_assistant.storage import Storage

COSTS = CostModel(commission_per_share=0.01, min_commission=1.0, slippage_bps=10, other_cost_bps=0)
SLIP = 0.001
Row = tuple[float, float, float, float, float]  # open, high, low, close, volume


class FakeProvider(MarketDataProvider):
    """Serves hand-built daily bars that tests can extend ("new data arrives")."""

    name = "fake"

    def __init__(self, rows: dict[str, Sequence[Row]]) -> None:
        self.frames = {symbol: self._frame(list(r)) for symbol, r in rows.items()}

    @staticmethod
    def _frame(rows: list[Row], start: str = "2026-01-05") -> pd.DataFrame:
        index = pd.bdate_range(start, periods=len(rows), tz=MARKET_TZ, name="timestamp")
        return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=index)

    def add_bars(self, symbol: str, rows: Sequence[Row]) -> None:
        frame = self.frames[symbol]
        start = (frame.index[-1] + pd.offsets.BDay(1)).strftime("%Y-%m-%d")
        self.frames[symbol] = pd.concat([frame, self._frame(list(rows), start)])

    def list_symbols(self) -> list[str]:
        return list(self.frames)

    def _load_bars(self, symbol: str, bar_size: BarSize) -> pd.DataFrame:
        if symbol not in self.frames or bar_size is not BarSize.DAY_1:
            raise DataUnavailableError(f"no data for {symbol}")
        return self.frames[symbol].copy()


FLAT: Row = (100.0, 101.0, 99.0, 100.0, 1_000_000.0)


def make(
    rows: Sequence[Row] = (FLAT, FLAT), cash: float = 100_000.0, participation: float = 0.10
) -> tuple[SimulatedBroker, FakeProvider, Storage]:
    provider = FakeProvider({"AAA": rows})
    storage = Storage(":memory:")
    broker = SimulatedBroker(
        provider, storage, cash, SimConfig(costs=COSTS, participation_rate=participation)
    )
    return broker, provider, storage


def draft(
    entry: float = 100.0,
    stop: float = 95.0,
    target: float = 110.0,
    qty: int = 100,
    kind: EntryType = EntryType.MARKET,
    symbol: str = "AAA",
) -> OrderDraft:
    return OrderDraft(
        symbol=symbol,
        quantity=qty,
        entry_type=kind,
        entry_price=entry,
        stop_loss=stop,
        target=target,
        max_loss=qty * (entry - stop),
        potential_profit=qty * (target - entry),
        risk_reward=(target - entry) / (entry - stop),
    )


def commission(qty: int) -> float:
    return COSTS.side_cost(qty, 0.0)  # other_cost_bps is 0, so price does not matter


# --- Identity ------------------------------------------------------------------------------


def test_identity_is_simulated() -> None:
    broker, _, _ = make()
    assert broker.is_simulated() and broker.is_connected()
    assert broker.account_id() == ACCOUNT_ID


# --- Placement fills -----------------------------------------------------------------------


def test_market_entry_fills_at_latest_close_plus_slippage() -> None:
    broker, _, storage = make()
    ids = broker.place_bracket(draft())
    update = broker.order_status(ids)
    assert update.status is OrderStatus.FILLED and update.filled_quantity == 100
    assert update.avg_fill_price == pytest.approx(100 * (1 + SLIP))
    [fill] = storage.sim_fills()
    assert fill["side"] == "buy" and fill["commission"] == pytest.approx(commission(100))
    assert broker.cash() == pytest.approx(100_000 - 100 * 100.1 - commission(100))
    snap = broker.account_snapshot()
    assert snap.equity == pytest.approx(broker.cash() + 100 * 100.0)  # marked at last close
    assert snap.positions[0].quantity == 100


def test_limit_at_or_above_latest_close_fills_at_placement_capped_at_limit() -> None:
    broker, _, _ = make()
    ids = broker.place_bracket(draft(entry=100.05, kind=EntryType.LIMIT))
    update = broker.order_status(ids)
    assert update.status is OrderStatus.FILLED
    assert update.avg_fill_price == pytest.approx(100.05)  # min(limit, 100 * 1.001)


def test_limit_below_market_waits_then_fills_on_a_later_bar() -> None:
    broker, provider, _ = make()
    ids = broker.place_bracket(draft(entry=98.0, stop=94.0, kind=EntryType.LIMIT))
    update = broker.order_status(ids)
    assert update.status is OrderStatus.SUBMITTED and "98.00 not reached" in update.message
    report = broker.advance()
    assert report.bars_processed == 0  # no new bars yet
    provider.add_bars("AAA", [(99.5, 100.0, 97.5, 98.5, 1_000_000.0)])  # low reaches 98
    report = broker.advance()
    assert report.bars_processed == 1
    update = broker.order_status(ids)
    assert update.status is OrderStatus.FILLED and update.avg_fill_price == pytest.approx(98.0)
    assert report.line() == "Simulation evaluated through bars up to 2026-01-07 (1d)."


def test_limit_fills_at_better_open_when_bar_gaps_below_it() -> None:
    broker, provider, _ = make()
    ids = broker.place_bracket(draft(entry=98.0, stop=94.0, kind=EntryType.LIMIT))
    provider.add_bars("AAA", [(96.0, 97.0, 95.5, 96.5, 1_000_000.0)])
    broker.advance()
    # 96.0 * 1.001 = 96.096 -> rounded up to the next cent for a buy.
    assert broker.order_status(ids).avg_fill_price == pytest.approx(96.10)


def test_working_entry_cancelled_if_bar_opens_at_or_below_stop() -> None:
    broker, provider, _ = make()
    ids = broker.place_bracket(draft(entry=98.0, stop=97.0, kind=EntryType.LIMIT))
    provider.add_bars("AAA", [(96.0, 99.0, 95.0, 98.0, 1_000_000.0)])
    report = broker.advance()
    update = broker.order_status(ids)
    assert update.status is OrderStatus.CANCELLED and update.filled_quantity == 0
    assert any("before the entry filled" in e for e in report.events)


# --- Exits -------------------------------------------------------------------------------


def test_exits_only_on_bars_after_the_fill_and_target_has_no_slippage() -> None:
    # The placement bar's low (90) is below the stop, but it is the fill bar.
    broker, provider, storage = make(rows=[FLAT, (100.0, 101.0, 90.0, 100.0, 1_000_000.0)])
    ids = broker.place_bracket(draft())
    broker.advance()
    assert broker.order_status(ids).status is OrderStatus.FILLED  # not stopped out
    provider.add_bars("AAA", [(101.0, 111.0, 100.5, 109.0, 1_000_000.0)])
    broker.advance()
    update = broker.order_status(ids)
    assert update.status is OrderStatus.CLOSED and "target 110.00" in update.message
    expected = 100 * 110.0 - commission(100) - (100 * 100.1 + commission(100))
    assert broker.realized_pnl() == pytest.approx(expected)
    assert broker.cash() == pytest.approx(100_000 + expected)
    assert [f["side"] for f in storage.sim_fills()] == ["buy", "sell"]


@pytest.mark.parametrize(
    ("bar", "reason", "price"),
    [
        # Sells round down to the cent: 95 * 0.999 = 94.905 -> 94.90.
        ((99.0, 100.0, 94.0, 96.0, 1e6), "stop", 94.90),
        ((100.0, 112.0, 90.0, 100.0, 1e6), "stop", 94.90),  # both: stop first
        ((93.0, 94.0, 92.0, 93.5, 1e6), "gap through stop", 92.90),  # 92.907 -> 92.90
        ((112.0, 113.0, 111.0, 112.5, 1e6), "gap through target", 112.0),
    ],
)
def test_exit_rules(bar: Row, reason: str, price: float) -> None:
    broker, provider, storage = make()
    ids = broker.place_bracket(draft())
    provider.add_bars("AAA", [bar])
    broker.advance()
    assert broker.order_status(ids).status is OrderStatus.CLOSED
    order = storage.sim_orders()[0]
    assert order["exit_reason"] == reason and order["exit_price"] == pytest.approx(price)


def test_no_exit_while_price_stays_between_stop_and_target() -> None:
    broker, provider, _ = make()
    ids = broker.place_bracket(draft())
    provider.add_bars("AAA", [(100.0, 105.0, 96.0, 104.0, 1e6)] * 3)
    report = broker.advance()
    assert report.bars_processed == 3
    assert broker.order_status(ids).status is OrderStatus.FILLED
    assert broker.open_positions()[0]["unrealized_pnl"] == pytest.approx(100 * (104 - 100.1))


# --- Partial fills -----------------------------------------------------------------------


def test_partial_fills_follow_volume_participation() -> None:
    # 10% of 500 shares of volume = 50 per bar.
    thin: Row = (100.0, 101.0, 99.0, 100.0, 500.0)
    broker, provider, _ = make(rows=[thin, thin])
    ids = broker.place_bracket(draft(qty=120))
    update = broker.order_status(ids)
    assert update.status is OrderStatus.PARTIALLY_FILLED and update.filled_quantity == 50
    provider.add_bars("AAA", [thin])
    broker.advance()
    assert broker.order_status(ids).filled_quantity == 100
    provider.add_bars("AAA", [thin])
    broker.advance()
    update = broker.order_status(ids)
    assert update.status is OrderStatus.FILLED and update.filled_quantity == 120


def test_cancel_remainder_keeps_filled_position_protected() -> None:
    thin: Row = (100.0, 101.0, 99.0, 100.0, 500.0)
    broker, provider, storage = make(rows=[thin, thin])
    ids = broker.place_bracket(draft(qty=120))
    broker.cancel(ids)
    update = broker.order_status(ids)
    assert update.status is OrderStatus.FILLED and update.filled_quantity == 50
    provider.add_bars("AAA", [(99.0, 100.0, 94.0, 96.0, 1e6)])
    broker.advance()
    assert broker.order_status(ids).status is OrderStatus.CLOSED
    sells = [f for f in storage.sim_fills() if f["side"] == "sell"]
    assert sells[0]["quantity"] == 50  # only the filled shares exit
    with pytest.raises(OrderSafetyError, match="nothing to cancel"):
        broker.cancel(ids)


def test_zero_volume_bar_fills_nothing() -> None:
    broker, _, _ = make(rows=[FLAT, (100.0, 101.0, 99.0, 100.0, 0.0)])
    ids = broker.place_bracket(draft())
    assert broker.order_status(ids).status is OrderStatus.SUBMITTED


# --- Rejections --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("order", "message"),
    [
        (draft(symbol="ZZZ"), "no 1d data"),
        (draft(stop=101.0, entry=102.0, target=110.0), "at or below the stop"),
        (draft(entry=95.0, stop=90.0, target=99.0), "at or above the target"),
        (draft(qty=5_000), "insufficient simulated cash"),
    ],
)
def test_rejections(order: OrderDraft, message: str) -> None:
    broker, _, storage = make(cash=100_000.0)
    with pytest.raises(SimulatedRejectionError, match=message):
        broker.place_bracket(order)
    assert storage.sim_orders() == [] and storage.sim_fills() == []


def test_broker_rejection_is_recorded_by_the_order_manager() -> None:
    # Passes the risk check (100 shares, 500 at risk), but there is no data for ZZZ,
    # so the simulated broker itself rejects it.
    broker, _, storage = make()
    manager = OrderManager(broker, True, RiskSettings(), storage)
    order = draft(symbol="ZZZ", qty=100)
    order_id = storage.save_order(order, OrderStatus.DRAFT, "draft created")
    result = manager.submit(order, lambda _p: "YES", order_id)
    assert result.status is OrderStatus.REJECTED and "no 1d data for ZZZ" in result.message
    row = storage.get_order(order_id)
    assert row is not None and row["status"] == "rejected"
    assert storage.sim_orders() == []


def test_oversized_order_is_refused_by_the_risk_check() -> None:
    broker, _, storage = make()
    manager = OrderManager(broker, True, RiskSettings(), storage)
    result = manager.submit(draft(qty=5_000), lambda _p: "YES")
    assert not result.submitted and "exceeds the" in result.message
    assert storage.sim_orders() == []


def test_risk_limits_use_the_simulated_account() -> None:
    broker, _, storage = make()
    manager = OrderManager(broker, True, RiskSettings(), storage)
    first = draft(qty=150)
    assert manager.submit(first, lambda _p: "YES").submitted
    second = manager.submit(draft(qty=10), lambda _p: "YES")
    assert not second.submitted and "already held" in second.message


# --- Persistence, reset, history -----------------------------------------------------------


def test_state_persists_across_broker_instances(tmp_path: object) -> None:
    provider = FakeProvider({"AAA": [FLAT, FLAT]})
    storage = Storage(":memory:")
    first = SimulatedBroker(provider, storage, 100_000.0, SimConfig(costs=COSTS))
    first.place_bracket(draft())
    cash = first.cash()
    # A new instance (e.g. the next menu action) sees the same account, and a
    # different ACCOUNT_EQUITY does not silently rewrite the starting cash.
    second = SimulatedBroker(provider, storage, 50_000.0, SimConfig(costs=COSTS))
    assert second.cash() == pytest.approx(cash) and second.starting_cash == 100_000.0
    assert len(second.open_positions()) == 1


def test_reset_erases_simulated_state_and_status_reports_it() -> None:
    broker, _, storage = make()
    ids = broker.place_bracket(draft())
    storage.sim_set_state("orders_enabled", "true")
    broker.reset(25_000.0)
    assert storage.sim_orders() == [] and storage.sim_fills() == []
    assert broker.cash() == pytest.approx(25_000.0)
    assert storage.sim_get_state("orders_enabled") == "true"  # the user's setting survives
    assert broker.order_status(ids).status is OrderStatus.CANCELLED
    with pytest.raises(ValueError):
        broker.reset(0)


def test_every_evaluation_records_an_equity_snapshot() -> None:
    broker, provider, storage = make()
    broker.place_bracket(draft())
    provider.add_bars("AAA", [(100.0, 104.0, 99.0, 103.0, 1e6)])
    broker.advance()
    broker.advance()
    history = storage.sim_history()
    assert len(history) == 2
    assert history[0]["equity"] == pytest.approx(broker.cash() + 100 * 103.0)
    assert history[0]["open_positions"] == 1


def test_report_line_without_orders_uses_reference_symbol() -> None:
    broker, _, _ = make()
    assert broker.advance("AAA").line() == (
        "Simulation evaluated through bars up to 2026-01-06 (1d)."
    )
    assert "no market data" in broker.advance().line()


def test_daily_pnl_counts_todays_moves() -> None:
    broker, provider, _ = make()
    broker.place_bracket(draft())  # filled on 2026-01-06 at 100.1
    provider.add_bars("AAA", [(100.0, 104.0, 99.0, 103.0, 1e6)])  # 2026-01-07
    broker.advance()
    # Today's move: from the previous close (100) to 103.
    assert broker.daily_pnl() == pytest.approx(100 * 3.0)


def test_unknown_order_ids_are_refused() -> None:
    broker, _, _ = make()
    with pytest.raises(OrderSafetyError, match="not a simulated order"):
        broker.order_status(BrokerOrderIds(parent_id="X-1", stop_id="s", target_id="t"))
    with pytest.raises(OrderSafetyError, match="unknown simulated order"):
        broker.cancel(BrokerOrderIds(parent_id="SIM-99", stop_id="s", target_id="t"))


def test_participation_rate_validated() -> None:
    with pytest.raises(ValueError):
        SimConfig(participation_rate=0)


# --- Whole cents -------------------------------------------------------------------------


def test_every_fill_is_in_whole_cents_even_on_adjusted_prices() -> None:
    # Adjusted data has 3+ decimals; fills must still be whole cents.
    odd: Row = (100.1234, 101.5678, 99.4321, 100.3333, 1e6)
    broker, provider, storage = make(rows=[odd, odd])
    broker.place_bracket(draft(entry=100.0, stop=95.0, target=110.0))
    provider.add_bars("AAA", [(96.7777, 97.0, 94.1111, 95.5555, 1e6)])
    broker.advance()
    for fill in storage.sim_fills():
        assert round(fill["price"], 2) == fill["price"], fill
    buy, sell = storage.sim_fills()
    assert buy["price"] == pytest.approx(100.44)  # 100.3333 * 1.001 = 100.4336 -> up
    assert sell["price"] == pytest.approx(94.90)  # stop 95 * 0.999 -> down


def test_limit_buy_never_exceeds_limit_after_rounding() -> None:
    # Close 99.995: 99.995 * 1.001 = 100.095 -> 100.10, capped at the 100.00 limit.
    near: Row = (99.995, 100.5, 99.5, 99.995, 1e6)
    broker, _, _ = make(rows=[near, near])
    ids = broker.place_bracket(draft(entry=100.0, kind=EntryType.LIMIT))
    assert broker.order_status(ids).avg_fill_price == pytest.approx(100.0)
