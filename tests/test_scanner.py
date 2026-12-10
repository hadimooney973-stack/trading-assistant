"""Tests for the watchlist scanner, using hand-built bars with known answers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from trading_assistant.data_provider import (
    MARKET_TZ,
    BarSize,
    DataError,
    DataUnavailableError,
    MarketDataProvider,
    SyntheticDataProvider,
)
from trading_assistant.scanner import (
    ScanCriteria,
    apply_filters,
    compute_scan_metrics,
    scan_watchlist,
)

LOOKBACK = 5


def daily_frame(
    closes: Sequence[float], volumes: Sequence[float], start: str = "2026-01-05"
) -> pd.DataFrame:
    """Daily bars with open=close and a 1% range around the close."""
    index = pd.bdate_range(start, periods=len(closes), tz=MARKET_TZ, name="timestamp")
    close = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": np.asarray(volumes, dtype=float),
        },
        index=index,
    )


class FakeProvider(MarketDataProvider):
    """Serves fixed daily bars; symbols not in the dict are unavailable."""

    name = "fake"

    def __init__(self, bars: dict[str, pd.DataFrame]) -> None:
        self.bars = bars

    def list_symbols(self) -> list[str]:
        return list(self.bars)

    def _load_bars(self, symbol: str, bar_size: BarSize) -> pd.DataFrame:
        if symbol not in self.bars:
            raise DataUnavailableError(f"no data for {symbol}")
        return self.bars[symbol].copy()


def test_metrics_known_values() -> None:
    # Baseline: 5 bars at 1M volume; scan bar volume 3M, close 110 vs 100.
    bars = daily_frame([100] * 5 + [110], [1e6] * 5 + [3e6])
    m = compute_scan_metrics("AAA", bars, LOOKBACK)
    assert m.bar_date == date(2026, 1, 12)
    assert m.pct_change == pytest.approx(10.0)
    assert m.avg_volume == pytest.approx(1e6)
    assert m.relative_volume == pytest.approx(3.0)
    assert m.avg_dollar_volume == pytest.approx(100e6)


def test_scan_bar_excluded_from_its_own_baseline() -> None:
    bars = daily_frame([100] * 6, [1e6] * 5 + [10e6])
    m = compute_scan_metrics("AAA", bars, LOOKBACK)
    # Including the spike in the baseline would give 10 / 2.5 = 4.
    assert m.relative_volume == pytest.approx(10.0)


def test_only_lookback_window_is_used() -> None:
    old_noise = [5e6] * 10
    bars = daily_frame([100] * 16, old_noise + [1e6] * 5 + [2e6])
    assert compute_scan_metrics("AAA", bars, LOOKBACK).avg_volume == pytest.approx(1e6)


def test_insufficient_history_and_zero_volume() -> None:
    with pytest.raises(DataError, match="need 6 daily bars"):
        compute_scan_metrics("AAA", daily_frame([100] * 5, [1e6] * 5), LOOKBACK)
    with pytest.raises(DataError, match="zero average volume"):
        compute_scan_metrics("AAA", daily_frame([100] * 6, [0] * 5 + [1e6]), LOOKBACK)


def test_filters_report_every_failed_reason() -> None:
    bars = daily_frame([2.0] * 5 + [2.01], [1_000] * 6)
    criteria = ScanCriteria(lookback_days=LOOKBACK, min_abs_pct_change=1.0, min_relative_volume=1.5)
    metrics = apply_filters(compute_scan_metrics("PENNY", bars, LOOKBACK), criteria)
    assert not metrics.passed
    joined = " | ".join(metrics.rejection_reasons)
    for fragment in ("price", "avg volume", "avg $ volume", "rel volume", "|change|"):
        assert fragment in joined


def test_filter_bounds_are_inclusive() -> None:
    bars = daily_frame([100] * 6, [1e6] * 6)
    criteria = ScanCriteria(
        lookback_days=LOOKBACK,
        min_price=100,
        max_price=100,
        min_avg_volume=1e6,
        min_avg_dollar_volume=100e6,
        min_relative_volume=1.0,
    )
    assert apply_filters(compute_scan_metrics("AAA", bars, LOOKBACK), criteria).passed


def test_criteria_validation() -> None:
    with pytest.raises(ValidationError):
        ScanCriteria(min_price=50, max_price=10)
    with pytest.raises(ValidationError):
        ScanCriteria(lookback_days=2)


def test_scan_ranks_and_separates_results() -> None:
    provider = FakeProvider(
        {
            "LOW": daily_frame([100] * 5 + [101], [1e6] * 5 + [1.2e6]),
            "HIGH": daily_frame([100] * 5 + [99], [1e6] * 5 + [4e6]),
            "TIE": daily_frame([100] * 5 + [105], [1e6] * 5 + [1.2e6]),
            "QUIET": daily_frame([100] * 6, [1e6] * 5 + [0.5e6]),
            "SHORT": daily_frame([100] * 3, [1e6] * 3),
        }
    )
    criteria = ScanCriteria(lookback_days=LOOKBACK)
    result = scan_watchlist(provider, [*provider.list_symbols(), "MISSING"], criteria)
    # Ties on relative volume are broken by the larger absolute move.
    assert [m.symbol for m in result.candidates] == ["HIGH", "TIE", "LOW"]
    assert [m.symbol for m in result.rejected] == ["QUIET"]
    assert set(result.errors) == {"SHORT", "MISSING"}
    assert result.provider == "fake"


def test_scan_as_of_never_uses_later_bars() -> None:
    # The spike happens on the 7th bar (2026-01-13); a scan as of 2026-01-12
    # must not see it.
    bars = daily_frame([100] * 6 + [130], [1e6] * 6 + [9e6])
    provider = FakeProvider({"AAA": bars})
    criteria = ScanCriteria(lookback_days=LOOKBACK, min_relative_volume=0)
    before = scan_watchlist(provider, ["AAA"], criteria, as_of="2026-01-12")
    after = scan_watchlist(provider, ["AAA"], criteria, as_of=date(2026, 1, 13))
    assert before.as_of == date(2026, 1, 12)
    assert before.candidates[0].bar_date == date(2026, 1, 12)
    assert before.candidates[0].relative_volume == pytest.approx(1.0)
    assert after.candidates[0].relative_volume == pytest.approx(9.0)


def test_scan_as_of_with_intraday_time_still_uses_that_session() -> None:
    bars = daily_frame([100] * 7, [1e6] * 7)
    result = scan_watchlist(
        FakeProvider({"AAA": bars}),
        ["AAA"],
        ScanCriteria(lookback_days=LOOKBACK),
        as_of="2026-01-12 15:30",
    )
    assert result.candidates[0].bar_date == date(2026, 1, 12)


def test_scan_on_synthetic_data_end_to_end() -> None:
    provider = SyntheticDataProvider()
    result = scan_watchlist(provider, provider.list_symbols())
    assert not result.errors
    assert len(result.candidates) + len(result.rejected) == len(provider.list_symbols())
    rel_vols = [m.relative_volume for m in result.candidates]
    assert rel_vols == sorted(rel_vols, reverse=True)
    # Reproducible: identical inputs give identical results.
    assert scan_watchlist(provider, provider.list_symbols()) == result


def test_scan_normalizes_symbols_and_reports_invalid_ones() -> None:
    bars = daily_frame([100] * 5 + [110], [1e6] * 5 + [3e6])
    provider = FakeProvider({"AAA": bars})
    result = scan_watchlist(provider, ["aaa", "../bad"], ScanCriteria(lookback_days=LOOKBACK))
    assert [m.symbol for m in result.candidates] == ["AAA"]
    assert "../bad" in result.errors
