"""Tests for position sizing and risk checks, with hand-calculated expectations.

Default limits: equity 100,000; risk 1% per trade (budget 1,000); max exposure
20% per stock (20,000) and 100% total; max daily loss 3% (3,000); max 3
positions; minimum reward/risk 1.5.
"""

from __future__ import annotations

import inspect
import random
from datetime import datetime

import pytest
from pydantic import ValidationError

from trading_assistant.config import RiskSettings, load_settings
from trading_assistant.data_provider import BarSize
from trading_assistant.patterns import PatternName, PatternResult
from trading_assistant.risk_management import (
    AccountState,
    Position,
    TradeProposal,
    TradeRiskAssessment,
    assess_patterns,
    assess_trade,
    portfolio_exposure,
    remaining_daily_loss,
)

LIMITS = RiskSettings()
FLAT = AccountState.flat(LIMITS)


def trade(
    entry: float = 50.0, stop: float = 48.0, target: float = 54.0, symbol: str = "AAA"
) -> TradeProposal:
    return TradeProposal(symbol=symbol, entry=entry, stop_loss=stop, target=target)


def check(result: TradeRiskAssessment, name: str) -> bool:
    return next(c.passed for c in result.checks if c.name == name)


# --- Sizing -------------------------------------------------------------------------


def test_exposure_cap_binds() -> None:
    # Risk 2/share -> 500 shares by risk; 20,000 / 50 -> 400 shares by exposure.
    r = assess_trade(trade(), FLAT, LIMITS)
    assert r.approved
    assert r.size_caps["risk_per_trade"] == 500
    assert r.size_caps["max_exposure_per_stock"] == 400
    assert r.quantity == 400 and r.binding_constraint == "max_exposure_per_stock"
    assert r.position_value == pytest.approx(20_000)
    assert r.position_pct_of_equity == pytest.approx(20.0)
    assert r.potential_loss == pytest.approx(800)
    assert r.potential_profit == pytest.approx(1_600)
    assert r.risk_reward == pytest.approx(2.0)


def test_risk_budget_binds_and_loss_equals_budget() -> None:
    r = assess_trade(trade(100, 90, 120), FLAT, LIMITS)
    assert r.quantity == 100 and r.binding_constraint == "risk_per_trade"
    assert r.potential_loss == pytest.approx(1_000)
    assert r.potential_loss_pct_of_equity == pytest.approx(1.0)


def test_tie_reports_first_cap_in_order() -> None:
    r = assess_trade(trade(10, 9.5, 11), FLAT, LIMITS)
    assert r.size_caps["risk_per_trade"] == r.size_caps["max_exposure_per_stock"] == 2000
    assert r.binding_constraint == "risk_per_trade"


def test_shares_are_floored_never_rounded_up() -> None:
    r = assess_trade(trade(30, 27, 36), FLAT, LIMITS)  # 1000 / 3 = 333.3; exposure cap 666
    assert r.quantity == 333 and r.binding_constraint == "risk_per_trade"
    assert r.potential_loss <= r.risk_budget


def test_costs_are_added_to_risk_per_share() -> None:
    r = assess_trade(trade(100, 90, 120), FLAT, LIMITS, est_cost_per_share=0.5)
    assert r.risk_per_share == pytest.approx(10.5)
    assert r.quantity == 95  # floor(1000 / 10.5)
    assert r.potential_loss <= 1_000
    assert r.reward_per_share == pytest.approx(19.5)
    with pytest.raises(ValueError, match="est_cost"):
        assess_trade(trade(), FLAT, LIMITS, est_cost_per_share=-1)


def test_total_exposure_cap() -> None:
    held = Position(symbol="BBB", quantity=900, entry_price=100, stop_loss=99.9)
    account = AccountState(equity=100_000, positions=(held,))
    r = assess_trade(trade(), account, LIMITS)  # 10,000 left / 50 = 200
    assert r.quantity == 200 and r.binding_constraint == "max_total_exposure"


# --- Daily loss -----------------------------------------------------------------------


def test_daily_loss_room_caps_size() -> None:
    account = AccountState(equity=100_000, daily_pnl=-2_500)  # 500 left
    r = assess_trade(trade(), account, LIMITS)
    assert r.remaining_daily_loss == pytest.approx(500)
    assert r.quantity == 250 and r.binding_constraint == "max_daily_loss"


def test_open_risk_reduces_daily_room() -> None:
    held = Position(symbol="BBB", quantity=100, entry_price=50, stop_loss=45, last_price=52)
    account = AccountState(equity=100_000, positions=(held,))
    assert held.open_risk == pytest.approx(700)  # (52 - 45) x 100
    assert remaining_daily_loss(account, LIMITS) == pytest.approx(2_300)


def test_daily_profit_does_not_increase_room() -> None:
    account = AccountState(equity=100_000, daily_pnl=5_000)
    assert remaining_daily_loss(account, LIMITS) == pytest.approx(3_000)


def test_daily_loss_limit_reached_rejects() -> None:
    account = AccountState(equity=100_000, daily_pnl=-3_000)
    r = assess_trade(trade(), account, LIMITS)
    assert not r.approved and r.quantity == 0
    assert not check(r, "daily_loss_limit")


# --- Hard rejections ------------------------------------------------------------------


def test_max_open_positions_rejects() -> None:
    positions = tuple(
        Position(symbol=s, quantity=10, entry_price=10, stop_loss=9) for s in ("B", "C", "D")
    )
    r = assess_trade(trade(), AccountState(equity=100_000, positions=positions), LIMITS)
    assert not r.approved and not check(r, "max_open_positions")
    assert r.sized_quantity > 0  # numbers still shown for transparency


def test_already_held_rejects() -> None:
    held = Position(symbol="AAA", quantity=10, entry_price=50, stop_loss=48)
    r = assess_trade(trade(), AccountState(equity=100_000, positions=(held,)), LIMITS)
    assert not r.approved and not check(r, "not_already_held")


def test_min_risk_reward_rejects() -> None:
    r = assess_trade(trade(50, 48, 52.4), FLAT, LIMITS)  # R/R 1.2
    assert not r.approved and not check(r, "min_risk_reward")
    assert any("1.20" in reason for reason in r.rejection_reasons)
    assert assess_trade(trade(50, 48, 53), FLAT, LIMITS).approved  # exactly 1.5 passes


def test_size_rounding_to_zero_rejects() -> None:
    r = assess_trade(trade(5_000, 3_000, 10_000), FLAT, LIMITS)  # risk 2,000 > budget
    assert not r.approved and r.quantity == 0 and not check(r, "positive_size")


@pytest.mark.parametrize(("entry", "stop", "target"), [(50, 50, 55), (50, 52, 55), (50, 48, 50)])
def test_invalid_levels_rejected(entry: float, stop: float, target: float) -> None:
    with pytest.raises(ValidationError):
        trade(entry, stop, target)


def test_invalid_positions_and_accounts_rejected() -> None:
    with pytest.raises(ValidationError):
        Position(symbol="A", quantity=0, entry_price=10, stop_loss=9)
    with pytest.raises(ValidationError):
        AccountState(equity=0)


# --- Properties -----------------------------------------------------------------------


def test_limits_hold_for_random_trades() -> None:
    rng = random.Random(7)
    for _ in range(500):
        entry = rng.uniform(1, 2_000)
        stop = entry * rng.uniform(0.5, 0.999)
        target = entry + (entry - stop) * rng.uniform(0.5, 4)
        cost = rng.choice([0.0, 0.01, 0.1])
        account = AccountState(
            equity=rng.uniform(5_000, 1_000_000), daily_pnl=rng.uniform(-5_000, 2_000)
        )
        r = assess_trade(trade(entry, stop, target), account, LIMITS, cost)
        eq = account.equity
        assert r.quantity >= 0
        if r.approved:
            assert r.potential_loss <= eq * LIMITS.risk_per_trade_pct / 100 + 1e-6
            assert r.position_value <= eq * LIMITS.max_position_exposure_pct / 100 + 1e-6
            assert r.potential_loss <= r.remaining_daily_loss + 1e-6
            assert r.risk_reward >= LIMITS.min_risk_reward - 1e-9


def test_sizing_has_no_confidence_input() -> None:
    params = set(inspect.signature(assess_trade).parameters)
    assert params == {"proposal", "account", "limits", "est_cost_per_share"}


def test_from_pattern_and_batch() -> None:
    pattern = PatternResult(
        symbol="AAA",
        pattern=PatternName.BREAKOUT,
        timeframe=BarSize.DAY_1,
        detected_at=datetime(2026, 1, 5),
        trigger_price=99,
        entry=100,
        stop_loss=95,
        target=110,
    )
    [r] = assess_patterns([pattern], FLAT, LIMITS)
    assert r.proposal.entry == 100 and r.quantity == 200  # 1000/5 = 200 = 20000/100


# --- Portfolio ------------------------------------------------------------------------


def test_portfolio_exposure_summary() -> None:
    positions = (
        Position(symbol="AAA", quantity=100, entry_price=50, stop_loss=45, last_price=60),
        Position(symbol="BBB", quantity=200, entry_price=20, stop_loss=21),  # stop above
    )
    summary = portfolio_exposure(
        AccountState(equity=100_000, positions=positions, daily_pnl=-1_000), LIMITS
    )
    assert summary.total_exposure == pytest.approx(10_000)
    assert summary.total_exposure_pct == pytest.approx(10.0)
    assert summary.exposure_by_symbol_pct == {"AAA": pytest.approx(6.0), "BBB": pytest.approx(4.0)}
    assert summary.open_risk == pytest.approx(1_500)  # (60-45) x 100; BBB stop above price
    assert summary.daily_pnl_pct == pytest.approx(-1.0)
    assert summary.remaining_daily_loss == pytest.approx(500)  # 3000 - 1000 - 1500


# --- Configuration ----------------------------------------------------------------------


def test_new_limits_from_env() -> None:
    risk = load_settings({"MAX_TOTAL_EXPOSURE_PCT": "50", "MIN_RISK_REWARD": "2"}).risk
    assert risk.max_total_exposure_pct == 50 and risk.min_risk_reward == 2
    with pytest.raises(ValueError, match="MAX_TOTAL_EXPOSURE_PCT"):
        load_settings({"MAX_TOTAL_EXPOSURE_PCT": "150"})
    with pytest.raises(ValueError, match="MIN_RISK_REWARD"):
        load_settings({"MIN_RISK_REWARD": "0"})
