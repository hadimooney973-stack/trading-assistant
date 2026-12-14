"""Tests for the market-data layer: validation, synthetic and CSV providers, factory."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from trading_assistant.config import load_settings
from trading_assistant.data_provider import (
    BAR_COLUMNS,
    MARKET_TZ,
    BarSize,
    CSVDataProvider,
    DataSourceUnavailableError,
    DataUnavailableError,
    DataValidationError,
    SyntheticConfig,
    SyntheticDataProvider,
    aggregate_bars,
    create_provider,
    validate_bars,
)

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample"
SMALL = SyntheticConfig(daily_history_days=60, intraday_sessions=3)


def make_bars(rows: list[tuple[str, float, float, float, float, float]]) -> pd.DataFrame:
    """Build a bar frame from (timestamp, open, high, low, close, volume) tuples."""
    frame = pd.DataFrame(rows, columns=["timestamp", *BAR_COLUMNS])
    return frame.set_index(pd.DatetimeIndex(frame.pop("timestamp")))


def assert_canonical(bars: pd.DataFrame) -> None:
    """Assert the canonical bar format and OHLC invariants."""
    assert list(bars.columns) == list(BAR_COLUMNS)
    assert isinstance(bars.index, pd.DatetimeIndex)
    assert str(bars.index.tz) == MARKET_TZ
    assert bars.index.is_monotonic_increasing and bars.index.is_unique
    assert (bars.dtypes == "float64").all()
    assert not bars.isna().any().any()
    assert (bars["high"] >= bars[["open", "close"]].max(axis=1)).all()
    assert (bars["low"] <= bars[["open", "close"]].min(axis=1)).all()
    assert (bars[["open", "high", "low", "close"]] > 0).all().all()
    assert (bars["volume"] >= 0).all()


# --- validate_bars ------------------------------------------------------------


def test_validate_sorts_localizes_and_casts() -> None:
    bars = make_bars(
        [
            ("2026-01-06", 10, 11, 9, 10.5, 100),
            ("2026-01-05", 10, 11, 9, 10.0, 200),
        ]
    )
    clean = validate_bars(bars)
    assert_canonical(clean)
    assert clean.index[0] == pd.Timestamp("2026-01-05", tz=MARKET_TZ)


def test_validate_converts_other_timezones() -> None:
    bars = make_bars([("2026-01-05 14:30:00", 10, 11, 9, 10, 1)])
    bars.index = pd.DatetimeIndex(bars.index).tz_localize("UTC")
    clean = validate_bars(bars)
    assert clean.index[0] == pd.Timestamp("2026-01-05 09:30:00", tz=MARKET_TZ)


def test_validate_drops_missing_values_without_filling() -> None:
    bars = pd.DataFrame(
        {
            "open": [10, 10, "bad"],
            "high": [11, 11, 11],
            "low": [9, 9, 9],
            "close": [10, np.nan, 10],
            "volume": [100, 100, 100],
        },
        index=pd.DatetimeIndex(["2026-01-05", "2026-01-06", "2026-01-07"]),
    )
    clean = validate_bars(bars)
    assert len(clean) == 1
    assert clean.index[0].date() == date(2026, 1, 5)


def test_validate_keeps_last_duplicate() -> None:
    bars = make_bars(
        [
            ("2026-01-05", 10, 11, 9, 10, 100),
            ("2026-01-05", 10, 12, 9, 11, 150),
        ]
    )
    clean = validate_bars(bars)
    assert len(clean) == 1
    assert clean["close"].iloc[0] == 11


@pytest.mark.parametrize(
    "row",
    [
        ("2026-01-05", 10, 9.5, 9, 10, 100),  # high below open
        ("2026-01-05", 10, 11, 10.5, 10, 100),  # low above close
        ("2026-01-05", 0, 11, 0, 10, 100),  # non-positive price
        ("2026-01-05", 10, 11, 9, 10, -1),  # negative volume
    ],
)
def test_validate_drops_inconsistent_rows(
    row: tuple[str, float, float, float, float, float],
) -> None:
    good = ("2026-01-06", 10, 11, 9, 10, 100)
    assert len(validate_bars(make_bars([row, good]))) == 1


def test_validate_rejects_bad_structure() -> None:
    with pytest.raises(DataValidationError, match="missing columns"):
        validate_bars(make_bars([("2026-01-05", 10, 11, 9, 10, 1)]).drop(columns="volume"))
    with pytest.raises(DataValidationError, match="DatetimeIndex"):
        validate_bars(pd.DataFrame({c: [1.0] for c in BAR_COLUMNS}))


def test_aggregate_intraday_and_daily() -> None:
    minutes = pd.date_range("2026-01-05 09:30", periods=10, freq="1min", tz=MARKET_TZ)
    bars = pd.DataFrame(
        {
            "open": np.arange(10.0) + 100,
            "high": np.arange(10.0) + 101,
            "low": np.arange(10.0) + 99,
            "close": np.arange(10.0) + 100.5,
            "volume": np.full(10, 10.0),
        },
        index=minutes,
    )
    five = aggregate_bars(bars, BarSize.MIN_5)
    assert list(pd.DatetimeIndex(five.index).strftime("%H:%M")) == ["09:30", "09:35"]
    first = five.iloc[0]
    assert (first["open"], first["high"], first["low"], first["close"]) == (100, 105, 99, 104.5)
    assert first["volume"] == 50
    daily = aggregate_bars(bars, BarSize.DAY_1)
    assert len(daily) == 1
    assert daily["volume"].iloc[0] == 100


# --- Synthetic provider -------------------------------------------------------


def test_synthetic_is_reproducible() -> None:
    a = SyntheticDataProvider(SMALL).get_daily_bars("ALPHA")
    b = SyntheticDataProvider(SMALL).get_daily_bars("ALPHA")
    pd.testing.assert_frame_equal(a, b)


def test_synthetic_seed_and_symbol_change_data() -> None:
    base = SyntheticDataProvider(SMALL)
    other_seed = SyntheticDataProvider(
        SyntheticConfig(seed=7, daily_history_days=60, intraday_sessions=3)
    )
    alpha = base.get_daily_bars("ALPHA")
    assert not alpha.equals(base.get_daily_bars("BRAVO"))
    assert not alpha.equals(other_seed.get_daily_bars("ALPHA"))


@pytest.mark.parametrize("bar_size", list(BarSize))
def test_synthetic_bars_are_canonical(bar_size: BarSize) -> None:
    assert_canonical(SyntheticDataProvider(SMALL).get_bars("ALPHA", bar_size))


def test_synthetic_shapes_and_session_hours() -> None:
    provider = SyntheticDataProvider(SMALL)
    daily = provider.get_daily_bars("ECHO")
    assert len(daily) == 63
    assert daily.index[-1].date() == SMALL.end_date
    assert (pd.DatetimeIndex(daily.index).day_of_week < 5).all()
    minute = provider.get_intraday_bars("ECHO", BarSize.MIN_1)
    assert len(minute) == 3 * 390
    times = pd.DatetimeIndex(minute.index).strftime("%H:%M")
    assert times.min() == "09:30" and times.max() == "15:59"
    assert len(provider.get_intraday_bars("ECHO", BarSize.MIN_5)) == 3 * 78


def test_synthetic_daily_matches_aggregated_intraday() -> None:
    provider = SyntheticDataProvider(SMALL)
    daily = provider.get_daily_bars("DELTA")
    aggregated = aggregate_bars(provider.get_intraday_bars("DELTA", BarSize.MIN_1), BarSize.DAY_1)
    pd.testing.assert_frame_equal(daily.iloc[-3:], aggregated, check_freq=False)


def test_synthetic_volatility_is_plausible() -> None:
    daily = SyntheticDataProvider().get_daily_bars("ALPHA")
    annual_vol = np.log(daily["close"]).diff().std() * np.sqrt(252)
    assert 0.1 < annual_vol < 1.2


def test_get_bars_filters_inclusive_range() -> None:
    provider = SyntheticDataProvider(SMALL)
    bars = provider.get_daily_bars("ALPHA", start="2026-12-01", end="2026-12-03")
    assert [ts.date() for ts in bars.index] == [
        date(2026, 12, 1),
        date(2026, 12, 2),
        date(2026, 12, 3),
    ]


def test_get_bars_empty_range_and_bad_symbol() -> None:
    provider = SyntheticDataProvider(SMALL)
    with pytest.raises(DataUnavailableError, match="requested range"):
        provider.get_daily_bars("ALPHA", start="2030-01-01")
    with pytest.raises(DataUnavailableError, match="invalid ticker"):
        provider.get_daily_bars("../etc/passwd")


def test_get_intraday_rejects_daily_bar_size() -> None:
    with pytest.raises(ValueError, match="intraday"):
        SyntheticDataProvider(SMALL).get_intraday_bars("ALPHA", BarSize.DAY_1)


# --- CSV provider -------------------------------------------------------------


def write_csv(directory: Path, name: str, text: str) -> None:
    (directory / name).write_text(text)


DAILY_CSV = """Date,Open,High,Low,Close,Volume,Adj Close
2026-01-05,10,11,9,10.5,1000,10.5
2026-01-06,10.5,12,10,11.5,2000,11.5
"""


def test_csv_loads_case_insensitive_with_alias(tmp_path: Path) -> None:
    write_csv(tmp_path, "TEST_1d.csv", DAILY_CSV)
    bars = CSVDataProvider(tmp_path).get_daily_bars("test")
    assert_canonical(bars)
    assert len(bars) == 2
    assert bars.index[0] == pd.Timestamp("2026-01-05", tz=MARKET_TZ)


def test_csv_converts_offsets_to_new_york(tmp_path: Path) -> None:
    write_csv(
        tmp_path,
        "TEST_5min.csv",
        "timestamp,open,high,low,close,volume\n2026-01-05T14:30:00Z,10,11,9,10,5\n",
    )
    bars = CSVDataProvider(tmp_path).get_intraday_bars("TEST", BarSize.MIN_5)
    assert bars.index[0] == pd.Timestamp("2026-01-05 09:30", tz=MARKET_TZ)


def test_csv_missing_file(tmp_path: Path) -> None:
    with pytest.raises(DataUnavailableError, match="no CSV file"):
        CSVDataProvider(tmp_path).get_daily_bars("NOPE")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("open,high,low,close,volume\n1,2,0.5,1,1\n", "missing timestamp"),
        ("timestamp,open,high,low,close\n2026-01-05,1,2,0.5,1\n", "missing columns"),
        ("timestamp,open,high,low,close,volume\nnot-a-date,1,2,0.5,1,1\n", "unparseable"),
        (
            "timestamp,open,high,low,close,volume\n"
            "2026-01-05T09:30:00-05:00,1,2,0.5,1,1\n2026-01-05T09:35:00+01:00,1,2,0.5,1,1\n",
            "unparseable",
        ),
        ("", "unreadable"),
    ],
)
def test_csv_malformed_files(tmp_path: Path, text: str, message: str) -> None:
    write_csv(tmp_path, "BAD_1d.csv", text)
    with pytest.raises(DataValidationError, match=message):
        CSVDataProvider(tmp_path).get_daily_bars("BAD")


def test_csv_cleans_bad_rows(tmp_path: Path) -> None:
    write_csv(
        tmp_path,
        "DIRTY_1d.csv",
        "timestamp,open,high,low,close,volume\n"
        "2026-01-07,10,11,9,10,100\n"  # out of order
        "2026-01-05,10,11,9,10,100\n"
        "2026-01-06,10,,9,10,100\n",  # missing high
    )
    bars = CSVDataProvider(tmp_path).get_daily_bars("DIRTY")
    assert [ts.day for ts in bars.index] == [5, 7]


def test_csv_symbols_from_files_or_watchlist(tmp_path: Path) -> None:
    for name in ("BBB_1d.csv", "AAA_5min.csv", "AAA_1d.csv", "notes_draft.csv", "x_2h.csv"):
        write_csv(tmp_path, name, DAILY_CSV)
    provider = CSVDataProvider(tmp_path)
    assert provider.list_symbols() == ["AAA", "BBB"]
    write_csv(tmp_path, "watchlist.csv", "Symbol\nbbb\nccc\nbbb\n../evil\n")
    assert provider.list_symbols() == ["BBB", "CCC"]


def test_csv_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(DataSourceUnavailableError, match="CSV_DATA_DIR"):
        CSVDataProvider(tmp_path / "missing").list_symbols()


def test_bundled_sample_matches_synthetic_source() -> None:
    """data/sample was exported from the synthetic provider (seed 42).

    If this fails after changing the synthetic model, regenerate the sample with
    ``python scripts/generate_sample_data.py``.
    """
    csv = CSVDataProvider(SAMPLE_DIR)
    synthetic = SyntheticDataProvider()
    assert csv.list_symbols() == ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO"]
    for symbol in csv.list_symbols():
        pd.testing.assert_frame_equal(
            csv.get_daily_bars(symbol), synthetic.get_daily_bars(symbol), check_freq=False
        )
        csv_5min = csv.get_intraday_bars(symbol, BarSize.MIN_5)
        assert_canonical(csv_5min)
        pd.testing.assert_frame_equal(
            csv_5min,
            synthetic.get_intraday_bars(symbol, BarSize.MIN_5, start=csv_5min.index[0]),
            check_freq=False,
        )


# --- Factory ------------------------------------------------------------------


def test_factory_selects_provider() -> None:
    assert isinstance(create_provider(load_settings({})), SyntheticDataProvider)
    provider = create_provider(load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": "x"}))
    assert isinstance(provider, CSVDataProvider)
    assert provider.directory == Path("x")
    seeded = create_provider(load_settings({"SYNTHETIC_SEED": "7"}))
    assert isinstance(seeded, SyntheticDataProvider)
    assert seeded.config.seed == 7


def test_csv_keeps_fractional_volume_and_many_decimals_exactly(tmp_path: Path) -> None:
    """Adjusted data (e.g. the Stooq snapshot) must load without any rounding."""
    write_csv(
        tmp_path,
        "ADJ_1d.csv",
        "timestamp,open,high,low,close,volume\n"
        "1984-09-07,0.0879482,0.0890278,0.0868865,0.0879482,111908300.37996171\n"
        "2026-12-11,341.42,342.3525,338.15,338.65,41328814.25\n",
    )
    bars = CSVDataProvider(tmp_path).get_daily_bars("ADJ")
    assert len(bars) == 2  # nothing dropped
    assert bars["open"].iloc[0] == 0.0879482
    assert bars["high"].iloc[1] == 342.3525
    assert bars["volume"].iloc[0] == 111908300.37996171
    assert bars["volume"].iloc[1] == 41328814.25
