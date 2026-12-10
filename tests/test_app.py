"""Menu integration tests for features wired in so far (no broker, no API calls)."""

from __future__ import annotations

from pathlib import Path

from trading_assistant.app import (
    format_table,
    handle_choice,
    indicator_report,
    scan_markets,
    view_indicators,
)
from trading_assistant.config import load_settings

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
    ibkr = scan_markets(load_settings({"DATA_SOURCE": "ibkr"}))
    assert "not available yet" in ibkr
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
