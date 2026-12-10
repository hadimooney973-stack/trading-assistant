"""Menu integration tests for features wired in so far (no broker, no API calls)."""

from __future__ import annotations

from pathlib import Path

from trading_assistant.app import format_table, handle_choice, scan_markets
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
