"""Tests for technical indicators.

Three kinds of checks:

1. Hand-computed values on tiny inputs.
2. Comparison with deliberately naive, loop-based reference implementations
   written independently of the vectorized code.
3. A truncation-invariance test for look-ahead bias: every indicator value at
   bar ``t`` must be identical whether or not bars after ``t`` exist.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import pandas as pd
import pytest

from trading_assistant.data_provider import (
    MARKET_TZ,
    BarSize,
    SyntheticConfig,
    SyntheticDataProvider,
)
from trading_assistant.indicators import (
    IndicatorConfig,
    atr,
    average_volume,
    compute_indicators,
    ema,
    historical_volatility,
    is_intraday,
    momentum,
    pct_change,
    relative_volume,
    relative_volume_time_of_day,
    rsi,
    sma,
    support_resistance,
    swing_levels,
    true_range,
    volume_spike,
    vwap,
)

PROVIDER = SyntheticDataProvider(SyntheticConfig(daily_history_days=150, intraday_sessions=4))


def series(values: Sequence[float]) -> pd.Series:
    index = pd.bdate_range("2026-01-05", periods=len(values), tz=MARKET_TZ)
    return pd.Series(values, index=index, dtype="float64")


def bars_from(
    high: Sequence[float], low: Sequence[float], close: Sequence[float], volume: Sequence[float]
) -> pd.DataFrame:
    index = pd.bdate_range("2026-01-05", periods=len(close), tz=MARKET_TZ)
    return pd.DataFrame(
        {"open": close, "high": high, "low": low, "close": close, "volume": volume},
        index=index,
        dtype="float64",
    )


def assert_series_close(actual: pd.Series, expected: Sequence[float]) -> None:
    np.testing.assert_allclose(actual.to_numpy(), np.asarray(expected, dtype=float), rtol=1e-12)


# --- Naive reference implementations ------------------------------------------


def ref_wilder(values: list[float], n: int, alpha: float) -> list[float]:
    out = [math.nan] * len(values)
    if len(values) < n:
        return out
    out[n - 1] = sum(values[:n]) / n
    for i in range(n, len(values)):
        out[i] = alpha * values[i] + (1 - alpha) * out[i - 1]
    return out


def ref_rsi(closes: list[float], n: int) -> list[float]:
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = ref_wilder([max(c, 0.0) for c in changes], n, 1 / n)
    losses = ref_wilder([max(-c, 0.0) for c in changes], n, 1 / n)
    out = [math.nan]
    for g, lo in zip(gains, losses, strict=True):
        if math.isnan(g):
            out.append(math.nan)
        elif lo == 0:
            out.append(100.0 if g > 0 else 50.0)
        else:
            out.append(100 - 100 / (1 + g / lo))
    return out


def ref_atr(high: list[float], low: list[float], close: list[float], n: int) -> list[float]:
    trs = [high[0] - low[0]]
    for i in range(1, len(close)):
        trs.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))
    return ref_wilder(trs, n, 1 / n)


# --- Trend --------------------------------------------------------------------


def test_sma_values_warmup_and_missing() -> None:
    assert_series_close(sma(series([1, 2, 3, 4, 5]), 3), [np.nan, np.nan, 2, 3, 4])
    with_gap = sma(series([1, 2, np.nan, 4, 5, 6]), 2)
    assert_series_close(with_gap, [np.nan, 1.5, np.nan, np.nan, 4.5, 5.5])


def test_ema_hand_computed() -> None:
    # span 3 -> alpha 0.5; seed = mean(1, 2, 3) = 2; then 0.5*4 + 0.5*2 = 3, ...
    assert_series_close(ema(series([1, 2, 3, 4, 5]), 3), [np.nan, np.nan, 2, 3, 4])


def test_ema_skips_missing_values() -> None:
    result = ema(series([1, 2, 3, np.nan, 5]), 3)
    assert math.isnan(result.iloc[3])
    assert result.iloc[4] == pytest.approx(0.5 * 5 + 0.5 * 2)


def test_ema_matches_reference() -> None:
    close = PROVIDER.get_daily_bars("ALPHA")["close"]
    expected = ref_wilder(close.tolist(), 21, 2 / 22)
    np.testing.assert_allclose(ema(close, 21).to_numpy(), expected, rtol=1e-10)


def test_short_input_is_all_nan() -> None:
    short = series([1, 2])
    assert sma(short, 5).isna().all()
    assert ema(short, 5).isna().all()
    assert rsi(short, 5).isna().all()


@pytest.mark.parametrize("window", [0, -3])
def test_invalid_window_rejected(window: int) -> None:
    with pytest.raises(ValueError, match=">= 1"):
        sma(series([1, 2, 3]), window)


# --- Momentum -----------------------------------------------------------------


def test_pct_change_and_momentum() -> None:
    s = series([100, 110, 99, 0, 50])
    assert_series_close(pct_change(s), [np.nan, 10, -10, -100, np.nan])  # /0 -> NaN
    # 2-bar momentum: 99/100 - 1, 0/110 - 1, 50/99 - 1 (only a zero *base* is undefined).
    assert_series_close(momentum(s, 2), [np.nan, np.nan, -1, -100, (50 / 99 - 1) * 100])


def test_rsi_extremes() -> None:
    assert rsi(series(np.arange(1.0, 30.0).tolist()), 14).iloc[-1] == 100.0
    assert rsi(series(np.arange(30.0, 1.0, -1).tolist()), 14).iloc[-1] == 0.0
    assert rsi(series([10.0] * 30), 14).iloc[-1] == 50.0


def test_rsi_first_value_and_reference() -> None:
    close = PROVIDER.get_daily_bars("BRAVO")["close"]
    result = rsi(close, 14)
    # The first value needs 14 price changes, i.e. 15 closes.
    assert result.iloc[:14].isna().all()
    assert not math.isnan(result.iloc[14])
    np.testing.assert_allclose(result.to_numpy(), ref_rsi(close.tolist(), 14), rtol=1e-10)
    valid = result.dropna()
    assert ((valid >= 0) & (valid <= 100)).all()


# --- Volatility ---------------------------------------------------------------


def test_true_range_uses_previous_close() -> None:
    bars = bars_from(high=[11, 12, 10], low=[9, 11, 8], close=[10, 11.5, 9], volume=[1, 1, 1])
    # Bar 1: gap up; |12 - 10| = 2 beats 12 - 11 = 1. Bar 2: |8 - 11.5| = 3.5.
    assert_series_close(true_range(bars), [2, 2, 3.5])


def test_atr_matches_reference() -> None:
    bars = PROVIDER.get_daily_bars("CHARLIE")
    expected = ref_atr(bars["high"].tolist(), bars["low"].tolist(), bars["close"].tolist(), 14)
    np.testing.assert_allclose(atr(bars, 14).to_numpy(), expected, rtol=1e-10)
    assert (atr(bars, 14).dropna() > 0).all()


def test_historical_volatility() -> None:
    # Constant 1% growth has zero volatility.
    growth = series((100 * 1.01 ** np.arange(30)).tolist())
    assert historical_volatility(growth, 20).dropna().abs().max() < 1e-12
    close = series([100, 102, 99, 101, 103])
    log_returns = np.diff(np.log([100, 102, 99, 101, 103]))
    expected = np.std(log_returns, ddof=1) * np.sqrt(252)
    assert historical_volatility(close, 4).iloc[-1] == pytest.approx(expected)
    assert historical_volatility(close, 4).iloc[:4].isna().all()


# --- Volume -------------------------------------------------------------------


def test_average_volume_excludes_current_bar() -> None:
    v = series([100, 200, 300, 1000])
    assert_series_close(average_volume(v, 3), [np.nan, np.nan, np.nan, 200])
    assert_series_close(average_volume(v, 3, include_current=True), [np.nan, np.nan, 200, 500])


def test_relative_volume_and_zero_baseline() -> None:
    assert relative_volume(series([100, 200, 300, 1000]), 3).iloc[-1] == pytest.approx(5.0)
    assert math.isnan(relative_volume(series([0, 0, 0, 50]), 3).iloc[-1])


def test_volume_spike_threshold_and_warmup() -> None:
    v = series([100, 100, 100, 199, 200, 1000])
    spikes = volume_spike(v, 3, threshold=2.0)
    assert spikes.dtype == bool
    assert spikes.tolist() == [False, False, False, False, False, True]
    assert volume_spike(v, 3, threshold=1.5).iloc[3]
    with pytest.raises(ValueError, match="positive"):
        volume_spike(v, 3, threshold=0)


def test_relative_volume_time_of_day() -> None:
    times = [f"2026-01-0{day} {t}" for day in (5, 6, 7) for t in ("09:30", "09:35", "09:40")]
    volumes = [1000, 100, 100, 3000, 200, 100, 2000, 600, 50]
    v = pd.Series(volumes, index=pd.DatetimeIndex(times).tz_localize(MARKET_TZ), dtype="float64")
    result = relative_volume_time_of_day(v, sessions=2)
    # Day 3 vs the mean of days 1-2 at the same time of day.
    assert_series_close(result.iloc[6:], [2000 / 2000, 600 / 150, 50 / 100])
    assert result.iloc[:6].isna().all()


def test_vwap_hand_computed_and_resets_each_session() -> None:
    index = pd.DatetimeIndex(
        ["2026-01-05 09:30", "2026-01-05 09:35", "2026-01-06 09:30"]
    ).tz_localize(MARKET_TZ)
    bars = pd.DataFrame(
        {
            "open": [10.0, 11.0, 20.0],
            "high": [11.0, 12.0, 21.0],
            "low": [9.0, 10.0, 19.0],
            "close": [10.0, 11.0, 20.0],
            "volume": [100.0, 300.0, 50.0],
        },
        index=index,
    )
    # Typical prices: 10, 11, 20. Bar 2: (10*100 + 11*300) / 400 = 10.75.
    assert_series_close(vwap(bars), [10.0, 10.75, 20.0])


def test_vwap_zero_volume_is_nan_until_trading() -> None:
    index = pd.DatetimeIndex(["2026-01-05 09:30", "2026-01-05 09:35"]).tz_localize(MARKET_TZ)
    bars = pd.DataFrame(
        {
            "open": [10.0, 10],
            "high": [10.0, 12],
            "low": [10.0, 9],
            "close": [10.0, 12],
            "volume": [0.0, 10],
        },
        index=index,
    )
    result = vwap(bars)
    assert math.isnan(result.iloc[0])
    assert result.iloc[1] == pytest.approx(11.0)


# --- Support and resistance ---------------------------------------------------


def test_support_resistance_excludes_current_bar() -> None:
    bars = bars_from(
        high=[10, 12, 11, 15], low=[8, 9, 7, 14], close=[9, 11, 10, 14.5], volume=[1] * 4
    )
    levels = support_resistance(bars, 3)
    assert levels.iloc[:3].isna().all().all()
    # Bar 3 sees bars 0-2 only, not its own high of 15.
    assert levels["resistance"].iloc[3] == 12
    assert levels["support"].iloc[3] == 7


def test_swing_levels_confirmed_only_after_strength_bars() -> None:
    highs = [10, 11, 15, 12, 11, 10, 9]
    lows = [h - 2 for h in highs]
    lows[4] = 3  # swing low at bar 4
    bars = bars_from(high=highs, low=lows, close=[h - 1 for h in highs], volume=[1] * 7)
    levels = swing_levels(bars, strength=2)
    # The high of 15 at bar 2 is confirmed when bar 4 closes, not at bar 2.
    assert levels["swing_high"].iloc[:4].isna().all()
    assert levels["swing_high"].iloc[4:].tolist() == [15, 15, 15]
    # The low of 3 at bar 4 is confirmed at bar 6.
    assert levels["swing_low"].iloc[6] == 3
    assert levels["swing_low"].iloc[:6].isna().all()


def test_swing_levels_ignore_ties() -> None:
    bars = bars_from(high=[1, 5, 5, 1, 1], low=[0] * 5, close=[0.5] * 5, volume=[1] * 5)
    assert swing_levels(bars, strength=1)["swing_high"].isna().all()


# --- compute_indicators and look-ahead -------------------------------------------


def test_compute_indicators_daily_columns() -> None:
    bars = PROVIDER.get_daily_bars("DELTA")
    result = compute_indicators(bars)
    assert len(result) == len(bars)
    pd.testing.assert_frame_equal(result[list(bars.columns)], bars)
    for column in (
        "sma_20",
        "sma_50",
        "ema_9",
        "ema_21",
        "rsi_14",
        "atr_14",
        "hist_vol_20",
        "relative_volume",
        "volume_spike",
        "support",
        "resistance",
        "swing_high",
    ):
        assert column in result.columns
    assert "vwap" not in result.columns
    assert not is_intraday(bars)


def test_compute_indicators_intraday_adds_vwap_and_scales_volatility() -> None:
    bars = PROVIDER.get_intraday_bars("DELTA", BarSize.MIN_5)
    assert is_intraday(bars)
    result = compute_indicators(bars)
    assert "vwap" in result.columns
    # VWAP stays inside each session's price range.
    session = pd.DatetimeIndex(result.index).normalize()
    lows = result["low"].groupby(session).cummin()
    highs = result["high"].groupby(session).cummax()
    assert ((result["vwap"] >= lows) & (result["vwap"] <= highs)).all()
    manual = historical_volatility(bars["close"], 20, 252 * 78)
    pd.testing.assert_series_equal(result["hist_vol_20"], manual, check_names=False)


def test_custom_config() -> None:
    cfg = IndicatorConfig(sma_windows=(5,), ema_spans=(), rsi_window=7)
    result = compute_indicators(PROVIDER.get_daily_bars("ECHO"), cfg)
    assert "sma_5" in result.columns and "rsi_7" in result.columns
    assert "sma_20" not in result.columns and "ema_9" not in result.columns


@pytest.mark.parametrize("bar_size", [BarSize.DAY_1, BarSize.MIN_5])
def test_no_look_ahead_truncation_invariance(bar_size: BarSize) -> None:
    """Values up to bar t must not change when later bars are removed."""
    bars = PROVIDER.get_bars("FOXTROT", bar_size)
    full = compute_indicators(bars)
    for cut in (30, 60, 100, len(bars) // 2, len(bars) - 1):
        partial = compute_indicators(bars.iloc[:cut])
        pd.testing.assert_frame_equal(full.iloc[:cut], partial, rtol=1e-12, check_freq=False)


def test_no_look_ahead_future_shock_does_not_leak() -> None:
    """Replacing every future bar with extreme values leaves past values unchanged."""
    bars = PROVIDER.get_daily_bars("GOLF")
    cut = 80
    shocked = bars.copy()
    shocked.iloc[cut:, :4] = shocked.iloc[cut:, :4] * 10
    shocked.iloc[cut:, 4] = shocked.iloc[cut:, 4] * 100
    pd.testing.assert_frame_equal(
        compute_indicators(bars).iloc[:cut], compute_indicators(shocked).iloc[:cut]
    )
