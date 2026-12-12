"""Menu integration tests for features wired in so far (no broker, no API calls)."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fakes import FakeBroker
from trading_assistant import app as app_module
from trading_assistant.app import (
    analyze_stock,
    format_table,
    handle_choice,
    indicator_report,
    scan_markets,
    view_candidates,
    view_indicators,
)
from trading_assistant.claude_analyst import AnalysisResponse, ClaudeAnalysis
from trading_assistant.config import Settings, load_settings
from trading_assistant.logging_setup import configure_logging
from trading_assistant.storage import Storage

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample"


def test_scan_markets_with_synthetic_data() -> None:
    report = scan_markets(load_settings({}))
    assert "SCAN RESULTS (source: synthetic" in report
    assert "not a trade signal" in report


def test_scan_markets_with_csv_sample_and_watchlist_override() -> None:
    settings = load_settings(
        {
            "DATA_SOURCE": "csv",
            "CSV_DATA_DIR": str(SAMPLE_DIR),
            "WATCHLIST": "ALPHA,BRAVO,ZULU",
        }
    )
    report = scan_markets(settings)
    assert "source: csv" in report
    assert "ZULU: no CSV file" in report
    assert "CHARLIE" not in report


def test_scan_markets_reports_unavailable_sources(tmp_path: Path) -> None:
    missing = scan_markets(
        load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": str(tmp_path / "nope")})
    )
    assert "does not exist" in missing


def test_scan_markets_empty_csv_directory(tmp_path: Path) -> None:
    report = scan_markets(load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": str(tmp_path)}))
    assert "watchlist is empty" in report


def test_menu_item_one_runs_scan() -> None:
    out: list[str] = []
    assert handle_choice("1", load_settings({}), out.append) is True
    assert "SCAN RESULTS" in out[-1]


def test_format_table_alignment() -> None:
    table = format_table(["A", "Long"], [["1", "x"], ["22", "yyyyy"]]).splitlines()
    assert table[0] == " A   Long"
    assert table[3] == "22  yyyyy"


# --- Stage 3: indicator view ---------------------------------------------------


def test_indicator_report_synthetic_daily_and_intraday() -> None:
    report = indicator_report(load_settings({}), "alpha")
    assert "TECHNICAL INDICATORS: ALPHA (source: synthetic)" in report
    assert "Daily, as of the 2026-12-04 close" in report
    assert "Session VWAP" in report
    assert "n/a" not in report  # enough history for every indicator


def test_indicator_report_csv_missing_intraday(tmp_path: Path) -> None:
    (tmp_path / "AAA_1d.csv").write_text(
        "timestamp,open,high,low,close,volume\n2026-01-05,10,11,9,10,100\n"
        "2026-01-06,10,11,9,10.5,200\n"
    )
    settings = load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": str(tmp_path)})
    report = indicator_report(settings, "AAA")
    assert "n/a (insufficient history)" in report
    assert "Intraday (5-min): not available" in report


def test_indicator_report_unknown_symbol() -> None:
    settings = load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": str(SAMPLE_DIR)})
    assert "no CSV file" in indicator_report(settings, "ZULU")


def test_menu_item_four_prompts_with_default_symbol() -> None:
    prompts: list[str] = []
    out: list[str] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return ""

    handle_choice("4", load_settings({}), out.append, answer)
    assert prompts == ["Symbol [ALPHA]: "]
    assert "TECHNICAL INDICATORS: ALPHA" in out[-1]


def test_menu_item_four_end_of_input() -> None:
    def no_input(_prompt: str) -> str:
        raise EOFError

    assert "cancelled" in view_indicators(load_settings({}), no_input)


def test_format_table_left_alignment() -> None:
    table = format_table(["Name", "N"], [["ab", "1"], ["c", "22"]], left=frozenset({0}))
    assert table.splitlines()[2:] == ["ab     1", "c     22"]


# --- Stage 4: candidates and single-stock analysis ------------------------------


def test_view_candidates_table() -> None:
    report = view_candidates(load_settings({}))
    assert "TRADING CANDIDATES (source: synthetic" in report
    assert "Score" in report and "R/R" in report
    assert "not a probability" in report


def test_view_candidates_unavailable_source(tmp_path: Path) -> None:
    settings = load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": str(tmp_path / "nope")})
    assert "does not exist" in view_candidates(settings)


def test_analyze_stock_shows_breakdown() -> None:
    out: list[str] = []
    handle_choice("3", load_settings({}), out.append, lambda _p: "delta")
    text = "\n".join(out)
    assert "ANALYSIS: DELTA" in text
    assert "Evidence:" in text
    for name in ("relative_volume", "risk_reward", "historical_performance"):
        assert name in text
    assert "spread" not in text  # no quote data, so no spread component


def test_analyze_stock_unknown_symbol_and_eof() -> None:
    settings = load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": str(SAMPLE_DIR)})
    assert "no CSV file" in analyze_stock(settings, lambda _p: "ZULU")

    def no_input(_prompt: str) -> str:
        raise EOFError

    assert "cancelled" in analyze_stock(settings, no_input)


def test_analyze_stock_without_recent_setups(tmp_path: Path) -> None:
    rows = "\n".join(f"2026-01-{day:02d},100,100.5,99.5,100,1000000" for day in range(1, 31))
    (tmp_path / "FLAT_1d.csv").write_text("timestamp,open,high,low,close,volume\n" + rows)
    settings = load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": str(tmp_path)})
    text = analyze_stock(settings, lambda _p: "FLAT")
    assert "No setups on the last" in text
    assert "intraday patterns skipped" in text


# --- Stage 5: Claude review in the menu ---------------------------------------


class FakeAnalyst:
    """Stands in for ClaudeAnalyst; records payloads and returns a canned result."""

    def __init__(self, result_factory: Callable[[dict[str, Any]], ClaudeAnalysis]) -> None:
        self.available = True
        self.payloads: list[dict[str, Any]] = []
        self.result_factory = result_factory

    def analyze(self, payload: dict[str, Any]) -> ClaudeAnalysis:
        self.payloads.append(payload)
        return self.result_factory(payload)


def verified(payload: dict[str, Any]) -> ClaudeAnalysis:
    assessments = [
        {
            "candidate_id": item["candidate_id"],
            "symbol": item["symbol"],
            "claude_rank": i,
            "summary": "Plain-language explanation.",
            "strengths": ["Volume confirmed."],
            "weaknesses": ["Resistance nearby."],
            "risks": ["Gap risk."],
            "conflicting_signals": ["Momentum fading."],
            "unsuitable_reasons": ["Stale signal."],
            "confidence": "low",
            "cited_numbers": [],
        }
        for i, item in enumerate(payload["candidates"], start=1)
    ]
    response = AnalysisResponse.model_validate(
        {
            "overview": "Overview text.",
            "assessments": assessments,
            "data_limitations": ["Synthetic data."],
        }
    )
    return ClaudeAnalysis(
        status="verified", model="fake", response=response, attempts=1, payload=payload
    )


def answers(*values: str) -> Callable[[str], str]:
    queue = list(values)
    return lambda _prompt: queue.pop(0)


def test_candidates_with_claude_review(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeAnalyst(verified)
    monkeypatch.setattr(app_module, "make_analyst", lambda _s: fake)
    out: list[str] = []
    handle_choice("2", load_settings({}), out.append, answers("y"))
    text = "\n".join(out)
    assert "TRADING CANDIDATES" in text
    assert "CLAUDE ANALYSIS (subjective" in text
    assert "Verified" in text and "Python rank 1" in text
    assert "Why it may be unsuitable" in text and "Data limitations" in text
    assert len(fake.payloads) == 1 and len(fake.payloads[0]["candidates"]) <= 5


def test_claude_review_declined_makes_no_call(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeAnalyst(verified)
    monkeypatch.setattr(app_module, "make_analyst", lambda _s: fake)
    out: list[str] = []
    handle_choice("2", load_settings({}), out.append, answers(""))
    assert fake.payloads == []
    assert "CLAUDE ANALYSIS" not in "\n".join(out)


def test_claude_rejected_shows_python_results_only(monkeypatch: pytest.MonkeyPatch) -> None:
    def rejected(payload: dict[str, Any]) -> ClaudeAnalysis:
        return ClaudeAnalysis(
            status="rejected",
            attempts=2,
            payload=payload,
            issues=("overview: number '37.5' does not appear",),
        )

    monkeypatch.setattr(app_module, "make_analyst", lambda _s: FakeAnalyst(rejected))
    out: list[str] = []
    handle_choice("3", load_settings({}), out.append, answers("delta", "yes"))
    text = "\n".join(out)
    assert "ANALYSIS: DELTA" in text
    assert "Rejected after 2 attempts" in text and "37.5" in text
    assert "Overview text." not in text


def test_claude_not_configured_note() -> None:
    out: list[str] = []
    handle_choice("2", load_settings({}), out.append, answers())
    assert "set ANTHROPIC_MODEL" in out[-1]


# --- Stage 6: risk display ------------------------------------------------------


def test_analysis_shows_every_risk_calculation() -> None:
    out: list[str] = []
    handle_choice("3", load_settings({}), out.append, answers("golf"))
    text = "\n".join(out)
    for fragment in (
        "Risk (APPROVED)",
        "binding cap",
        "Position value",
        "Max loss at stop",
        "potential profit at target",
        "[ok] daily_loss_limit",
        "[ok] min_risk_reward",
        "Sizing uses the SIMULATED paper account",
    ):
        assert fragment in text


def test_strict_limits_reject_in_table_and_analysis() -> None:
    settings = load_settings({"MIN_RISK_REWARD": "3"})
    table = view_candidates(settings)
    assert "Qty" in table and " rej " in table
    out: list[str] = []
    handle_choice("3", settings, out.append, answers("golf"))
    text = "\n".join(out)
    assert "Risk (REJECTED)" in text and "[FAIL] min_risk_reward" in text


# --- Stage 7: backtests and comparison ------------------------------------------


def test_menu_five_runs_a_backtest() -> None:
    out: list[str] = []
    handle_choice("5", load_settings({}), out.append, answers("1d", "ma_crossover"))
    text = out[-1]
    assert "BACKTEST: ma_crossover on 1d bars" in text
    for metric in (
        "Win rate",
        "Expectancy (R per trade)",
        "Profit factor",
        "Max drawdown",
        "Sharpe",
        "Sortino",
        "Total costs",
        "Buy & hold",
    ):
        assert metric in text
    assert "Exit reasons" in text and "do not predict future returns" in text


def test_menu_five_rejects_bad_input() -> None:
    out: list[str] = []
    handle_choice("5", load_settings({}), out.append, answers("2h"))
    assert "invalid timeframe" in out[-1]
    handle_choice("5", load_settings({}), out.append, answers("1d", "vwap_reclaim"))
    assert "invalid strategy" in out[-1]  # intraday-only strategy is not offered on 1d


def test_menu_six_comparison_and_experiment() -> None:
    out: list[str] = []
    handle_choice("6", load_settings({}), out.append, answers("1", "1d"))
    comparison = out[-1]
    assert "STRATEGY COMPARISON (1d bars" in comparison
    assert "Train R" in comparison and "Test R" in comparison
    assert "vwap_reclaim" not in comparison
    handle_choice("6", load_settings({}), out.append, answers("2", "1d", "breakout"))
    experiment = out[-1]
    assert "PARAMETER EXPERIMENT: breakout" in experiment
    assert "multiple testing" in experiment and "Nothing has been applied" in experiment


def test_analysis_uses_backtest_history() -> None:
    out: list[str] = []
    handle_choice("3", load_settings({}), out.append, answers("golf"))
    assert "past data, not a forecast" in "\n".join(out)


# --- Stage 8: storage, orders, history (mocked broker) -------------------------------


def run_menu(settings: Settings, *steps: tuple[str, tuple[str, ...]]) -> list[str]:
    """Run several menu actions in sequence, each with its own scripted answers."""
    out: list[str] = []
    for key, replies in steps:
        handle_choice(key, settings, out.append, answers(*replies))
    return out


ENABLED = {"PAPER_ORDERS_ENABLED": "true"}


def test_full_simulated_order_flow() -> None:
    """Menu 2 -> 9 (market) -> YES -> 10 -> 8 against the real simulated broker."""
    settings = load_settings(ENABLED)
    out = run_menu(settings, ("2", ()), ("9", ("1", "market", "YES")), ("10", ("1",)), ("8", ("",)))
    text = "\n".join(out)
    assert "SIMULATED ORDER PREVIEW: DELTA" in text and "Estimated maximum loss" in text
    assert "Market entries fill at the latest close plus slippage (optimistic)" in text
    assert "Order #1: filled" in text
    assert "Simulation evaluated through bars up to 2026-12-04 (1d)" in text
    assert "SIMULATED ORDERS" in text and "SIM-1" in text and "Simulated fills:" in text
    assert "SIMULATED PAPER ACCOUNT SIMULATED" in text and "Open SIMULATED positions" in text


def test_limit_entry_above_the_market_stays_working() -> None:
    out = run_menu(load_settings(ENABLED), ("2", ()), ("9", ("1", "limit", "YES")), ("8", ("",)))
    text = "\n".join(out)
    assert "Order #1: submitted" in text and "limit 9.99 not reached yet" in text
    assert "Working SIMULATED entries" in text


def test_orders_disabled_by_default_saves_draft_only() -> None:
    out = run_menu(load_settings({}), ("2", ()), ("9", ("1", "market")), ("10", ("",)))
    text = "\n".join(out)
    assert "Saved as draft order #1" in text
    assert "Not placed: simulated order entry is disabled (enable it in Settings" in text
    assert "draft" in out[-1]


def test_enable_in_settings_then_place() -> None:
    out = run_menu(
        load_settings({}),
        ("11", ("ENABLE",)),
        ("2", ()),
        ("9", ("1", "market", "YES")),
        ("11", ("DISABLE",)),
    )
    text = "\n".join(out)
    assert "Simulated order entry ENABLED" in text
    assert "Order #1: filled" in text
    assert "Simulated order entry disabled." in out[-1]


def test_order_not_confirmed_places_nothing() -> None:
    out = run_menu(load_settings(ENABLED), ("2", ()), ("9", ("1", "market", "yes")))
    assert "Order #1: draft: not confirmed; nothing was placed" in out[-1]
    storage = Storage(load_settings({}).database_path)
    assert storage.sim_orders() == [] and storage.sim_fills() == []


def test_non_simulated_broker_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = FakeBroker(simulated_sequence=[False])
    monkeypatch.setattr(app_module, "make_broker", lambda _s, _st: broker)
    out = run_menu(load_settings(ENABLED), ("2", ()), ("9", ("1", "market")), ("8", ()))
    assert "only the in-program simulated broker is allowed" in out[-2]
    assert "not the in-program simulation; refused" in out[-1]
    assert broker.placed == []


def test_advance_and_reset_simulated_account() -> None:
    settings = load_settings(ENABLED)
    run_menu(settings, ("2", ()), ("9", ("1", "market", "YES")))

    advanced = "\n".join(run_menu(settings, ("8", ("A",))))
    assert advanced.count("Simulation evaluated through bars up to") == 2  # on open + advance
    assert "DELTA" in advanced

    assert "Reset cancelled" in run_menu(settings, ("8", ("R", "no")))[-1]
    storage = Storage(settings.database_path)
    assert len(storage.sim_orders()) == 1  # nothing was erased

    reset = run_menu(settings, ("8", ("R", "RESET")))[-1]
    assert "Simulated account reset to 100,000.00 cash" in reset
    assert storage.sim_orders() == [] and storage.sim_fills() == []
    history = "\n".join(run_menu(settings, ("10", ("1",))))
    assert "simulated account was reset" in history


def test_draft_order_edge_cases() -> None:
    assert "no stored candidates" in run_menu(load_settings({}), ("9", ()))[-1]
    strict = load_settings({"MIN_RISK_REWARD": "3"})
    out = run_menu(strict, ("2", ()), ("9", ("1", "limit")))
    assert "Not drafted" in out[-1] and "[FAIL] min_risk_reward" in out[-1]
    assert "cancelled" in run_menu(load_settings({}), ("2", ()), ("9", ("99",)))[-1]
    assert (
        "must be limit or market"
        in run_menu(load_settings({}), ("2", ()), ("9", ("1", "stop")))[-1]
    )


def test_backtest_is_stored_and_listed() -> None:
    out = run_menu(load_settings({}), ("5", ("1d", "ma_crossover")), ("7", ("1",)))
    assert "Saved as backtest run #1" in out[0]
    assert "STORED BACKTESTS" in out[-1] and "ma_crossover" in out[-1]
    assert "Run #1: last" in out[-1]


def test_empty_history_views() -> None:
    assert "no stored backtests" in run_menu(load_settings({}), ("7", ()))[-1]
    assert "no orders yet" in run_menu(load_settings({}), ("10", ()))[-1]


def test_storage_failure_does_not_break_the_menu(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_settings: Settings) -> Storage:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(app_module, "make_storage", broken)
    out = run_menu(load_settings({}), ("1", ()))
    assert "SCAN RESULTS" in out[-1] and "Saved as scan" not in out[-1]


def test_logs_go_to_file_and_terminal_only_warns(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "app.log"
    configure_logging("INFO", log_file)
    logging.getLogger("trading_assistant.test").info("hello_file")
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert "hello_file" in log_file.read_text()
    console = [h for h in logging.getLogger().handlers if not isinstance(h, logging.FileHandler)]
    assert console and all(h.level == logging.WARNING for h in console)


# --- Stage 9: charts from the menu ------------------------------------------------


def test_menus_save_charts() -> None:
    out = run_menu(
        load_settings({}),
        ("4", ("delta",)),
        ("3", ("delta",)),
        ("5", ("1d", "ma_crossover")),
        ("6", ("1", "1d")),
    )
    text = "\n".join(out)
    assert text.count("Chart saved:") >= 5
    charts = list(Path("output/charts").glob("*.png"))  # relative to the test's temp dir
    assert any(p.name.startswith("DELTA_1d_price_") for p in charts)
    assert any(p.name.startswith("equity_ma_crossover_1d_") for p in charts)
    assert any(p.name.startswith("strategy_comparison_1d_") for p in charts)


def test_chart_failure_does_not_break_menu(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object, **_kwargs: object) -> Path:
        raise ValueError("no bars to plot")

    monkeypatch.setattr(app_module, "plot_price_chart", boom)
    out = run_menu(load_settings({}), ("4", ("delta",)))
    assert "TECHNICAL INDICATORS" in out[-1] and "could not be created" in out[-1]
