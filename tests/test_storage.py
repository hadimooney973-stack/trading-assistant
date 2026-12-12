"""SQLite storage round trips, using real in-memory or temporary databases."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from trading_assistant.backtesting import BacktestConfig, run_backtest
from trading_assistant.candidates import find_candidates
from trading_assistant.claude_analyst import ClaudeAnalysis
from trading_assistant.data_provider import SyntheticConfig, SyntheticDataProvider
from trading_assistant.orders import BrokerOrderIds, OrderDraft, OrderStatus
from trading_assistant.patterns import PatternName
from trading_assistant.research import chronological_split, parameter_experiment
from trading_assistant.scanner import scan_watchlist
from trading_assistant.storage import SCHEMA_VERSION, Storage

PROVIDER = SyntheticDataProvider(SyntheticConfig(daily_history_days=200, intraday_sessions=6))
SYMBOLS = ["ALPHA", "BRAVO", "CHARLIE"]


@pytest.fixture
def storage() -> Storage:
    return Storage(":memory:")


def draft() -> OrderDraft:
    return OrderDraft(
        symbol="AAA",
        quantity=10,
        entry_price=50,
        stop_loss=48,
        target=54,
        max_loss=20,
        potential_profit=40,
        risk_reward=2,
    )


def test_schema_and_file_persistence(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "db.sqlite"
    first = Storage(path)
    assert first.schema_version() == SCHEMA_VERSION
    first.save_order(draft(), OrderStatus.DRAFT, "draft created")
    first.close()
    reopened = Storage(path)  # schema creation is idempotent
    assert len(reopened.list_orders()) == 1


def test_scan_round_trip(storage: Storage) -> None:
    result = scan_watchlist(PROVIDER, [*SYMBOLS, "ZZ_BAD"])
    scan_id = storage.save_scan(result)
    rows = storage.query("SELECT * FROM scan_results WHERE scan_id = ?", (scan_id,))
    assert {r["symbol"] for r in rows} == set(SYMBOLS)
    run = storage.query("SELECT * FROM scan_runs WHERE id = ?", (scan_id,))[0]
    assert run["provider"] == "synthetic" and "ZZ_BAD" in run["errors_json"]
    assert run["created_at"].endswith("+00:00")  # UTC timestamps


def test_candidates_with_indicators_and_components(storage: Storage) -> None:
    full = SyntheticDataProvider()  # the default dataset has recent setups
    report = find_candidates(full, full.list_symbols())
    scan_id, ids = storage.save_candidate_report(report)
    assert len(ids) == len(report.candidates) > 0
    latest = storage.latest_candidates()
    assert [r["id"] for r in latest] == ids  # ranked order
    first = report.candidates[0]
    assert latest[0]["symbol"] == first.symbol and latest[0]["scan_id"] == scan_id
    components = storage.candidate_components(ids[0])
    assert len(components) == 9
    stored = {c["name"]: c for c in components}
    original = {c.name: c for c in first.components}
    for name, comp in original.items():
        assert stored[name]["available"] == int(comp.available)
        assert stored[name]["score"] == comp.score
    values = storage.query("SELECT * FROM indicator_values WHERE candidate_id = ?", (ids[0],))
    assert {v["name"]: v["value"] for v in values} == first.pattern.indicators


def test_claude_analysis_saved(storage: Storage) -> None:
    analysis = ClaudeAnalysis(
        status="rejected", model="m", attempts=2, issues=("bad number",), payload={"candidates": []}
    )
    aid = storage.save_claude_analysis(analysis)
    row = storage.query("SELECT * FROM claude_analyses WHERE id = ?", (aid,))[0]
    assert row["status"] == "rejected" and "bad number" in row["issues_json"]
    assert row["response_json"] is None


def test_backtests_comparable_and_config_deduplicated(storage: Storage) -> None:
    cfg = BacktestConfig(strategy=PatternName.MA_CROSSOVER)
    result = run_backtest(PROVIDER, SYMBOLS, cfg)
    first = storage.save_backtest(result)
    second = storage.save_backtest(result, "again")
    runs = storage.list_backtests(strategy="ma_crossover")
    assert [r["id"] for r in runs] == [second, first]
    assert runs[0]["config_id"] == runs[1]["config_id"]  # same configuration stored once
    assert runs[0]["total_trades"] == result.metrics.total_trades
    trades = storage.backtest_trades(first)
    assert len(trades) == len(result.trades)
    assert sum(t["net_pnl"] for t in trades) == pytest.approx(result.metrics.net_pnl)
    other = run_backtest(PROVIDER, SYMBOLS, cfg.model_copy(update={"max_holding_bars": 5}))
    storage.save_backtest(other)
    assert len({r["config_id"] for r in storage.list_backtests()}) == 2


def test_experiment_saved(storage: Storage) -> None:
    periods = chronological_split(PROVIDER.get_daily_bars("ALPHA").index)
    report = parameter_experiment(
        PROVIDER,
        SYMBOLS,
        BacktestConfig(strategy=PatternName.BREAKOUT),
        {"patterns.reward_multiple": [2.0]},
        periods,
        min_trades=1,
    )
    eid = storage.save_experiment(report)
    row = storage.query("SELECT * FROM experiments WHERE id = ?", (eid,))[0]
    assert row["strategy"] == "breakout" and row["combinations"] == 1


def test_order_lifecycle_and_event_log(storage: Storage) -> None:
    oid = storage.save_order(draft(), OrderStatus.DRAFT, "draft created")
    storage.set_order_broker_ids(
        oid, BrokerOrderIds(parent_id="1", stop_id="2", target_id="3"), "SIM-1"
    )
    storage.update_order_status(oid, OrderStatus.PARTIALLY_FILLED, "partial", 4, 50.01)
    storage.update_order_status(oid, OrderStatus.FILLED, "filled", 10, 50.02)
    order = storage.get_order(oid)
    assert order is not None
    assert (order["status"], order["filled_quantity"], order["avg_fill_price"]) == (
        "filled",
        10,
        50.02,
    )
    assert order["account_id"] == "SIM-1"
    events = storage.order_events(oid)
    assert [(e["status"], e["filled_quantity"]) for e in events] == [
        ("draft", 0),
        ("partially_filled", 4),
        ("filled", 10),
    ]
    with pytest.raises(KeyError):
        storage.update_order_status(999, OrderStatus.FILLED, "x")


def test_foreign_keys_cascade(storage: Storage) -> None:
    oid = storage.save_order(draft(), OrderStatus.DRAFT, "draft created")
    storage._conn.execute("DELETE FROM orders WHERE id = ?", (oid,))
    assert storage.order_events(oid) == []
    with pytest.raises(sqlite3.IntegrityError):
        storage._conn.execute(
            "INSERT INTO order_events(order_id, created_at, status, message) "
            "VALUES (12345, 'x', 'draft', 'orphan')"
        )


def test_empty_database_queries(storage: Storage) -> None:
    assert storage.latest_candidates() == []
    assert storage.list_backtests() == [] and storage.list_orders() == []
    assert storage.get_order(1) is None
