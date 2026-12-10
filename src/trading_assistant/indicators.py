"""Technical indicators implemented with pandas and NumPy only.

Formulas are documented in ``docs/indicators.md``.

Conventions shared by every function:

* **No look-ahead.** The value at bar ``t`` uses only bars at or before ``t``.
  All windows are trailing. Because a bar is only complete at its close, a value
  stamped at ``t`` becomes known when bar ``t`` closes. A trade acting on it can
  fill at the earliest at the next bar's open. (The backtester enforces this.)
* **Warm-up.** Values are ``NaN`` until a full window of data exists. Partial
  windows are never reported as if they were complete.
* **Missing values.** For rolling-window indicators, a window containing a
  missing input yields ``NaN`` (never computed on fewer points than stated).
  Recursive indicators (EMA, RSI, ATR) skip missing inputs: the output is
  ``NaN`` at that timestamp and the recursion continues from the last valid value.
* **Index alignment.** Outputs share the input's index, so they can be added as
  columns of the bar DataFrame.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

TRADING_DAYS_PER_YEAR = 252


def _check_window(window: int, name: str = "window") -> None:
    if window < 1:
        raise ValueError(f"{name} must be >= 1, got {window}")


def _seeded_recursive_average(values: pd.Series, window: int, alpha: float) -> pd.Series:
    """Exponential recursion seeded with the simple mean of the first ``window`` values.

    ``out[seed] = mean(first window valid values)``;
    ``out[t] = alpha * x[t] + (1 - alpha) * out[t-1]`` afterwards.

    This is the standard seeding for EMA, and with ``alpha = 1/window`` it is
    Wilder's smoothing used by RSI and ATR. Missing inputs are skipped.
    """
    valid = values.dropna()
    result = pd.Series(np.nan, index=values.index, dtype="float64")
    if len(valid) < window:
        return result
    arr = valid.to_numpy(dtype="float64")
    out = np.full(len(arr), np.nan)
    out[window - 1] = arr[:window].mean()
    for i in range(window, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    result.loc[valid.index] = out
    return result


# --- Trend --------------------------------------------------------------------


def sma(series: pd.Series, window: int) -> pd.Series:
    """Simple moving average over the last ``window`` values (inclusive of t)."""
    _check_window(window)
    return series.rolling(window, min_periods=window).mean()


def ema(series: pd.Series, span: int) -> pd.Series:
    """Exponential moving average, ``alpha = 2 / (span + 1)``, seeded with an SMA."""
    _check_window(span, "span")
    return _seeded_recursive_average(series, span, 2.0 / (span + 1.0))


# --- Momentum -----------------------------------------------------------------


def pct_change(series: pd.Series, periods: int = 1) -> pd.Series:
    """Percentage change over ``periods`` bars: ``(x[t] / x[t-periods] - 1) * 100``."""
    _check_window(periods, "periods")
    previous = series.shift(periods)
    return (series / previous.where(previous != 0) - 1.0) * 100.0


def momentum(close: pd.Series, periods: int = 10) -> pd.Series:
    """Price momentum as the ``periods``-bar rate of change, in percent."""
    return pct_change(close, periods)


def rsi(close: pd.Series, window: int = 14) -> pd.Series:
    """Wilder's Relative Strength Index (0-100).

    Average gain and loss use Wilder smoothing (``alpha = 1/window``), seeded
    with the simple mean of the first ``window`` price changes. If the average
    loss is zero, RSI is 100; if both averages are zero (flat prices), RSI is 50.
    """
    _check_window(window)
    delta = close.diff()
    gains = delta.clip(lower=0.0)
    losses = (-delta).clip(lower=0.0)
    avg_gain = _seeded_recursive_average(gains, window, 1.0 / window)
    avg_loss = _seeded_recursive_average(losses, window, 1.0 / window)
    rs = avg_gain / avg_loss.where(avg_loss != 0)
    result = 100.0 - 100.0 / (1.0 + rs)
    result = result.mask((avg_loss == 0) & (avg_gain > 0), 100.0)
    result = result.mask((avg_loss == 0) & (avg_gain == 0), 50.0)
    return result


# --- Volatility ---------------------------------------------------------------


def true_range(bars: pd.DataFrame) -> pd.Series:
    """True range: ``max(high - low, |high - prev_close|, |low - prev_close|)``.

    The first bar has no previous close, so its true range is ``high - low``.
    """
    prev_close = bars["close"].shift(1)
    ranges = pd.concat(
        [
            bars["high"] - bars["low"],
            (bars["high"] - prev_close).abs(),
            (bars["low"] - prev_close).abs(),
        ],
        axis=1,
    )
    result = ranges.max(axis=1, skipna=True)
    # A missing high or low makes the whole bar's range unknown.
    return result.where(bars["high"].notna() & bars["low"].notna())


def atr(bars: pd.DataFrame, window: int = 14) -> pd.Series:
    """Average True Range with Wilder smoothing, seeded with the mean of the first TRs."""
    _check_window(window)
    return _seeded_recursive_average(true_range(bars), window, 1.0 / window)


def historical_volatility(
    close: pd.Series, window: int = 20, periods_per_year: int = TRADING_DAYS_PER_YEAR
) -> pd.Series:
    """Annualized close-to-close volatility, as a decimal (0.25 = 25%).

    Sample standard deviation (ddof=1) of the last ``window`` log returns,
    multiplied by ``sqrt(periods_per_year)``. For intraday bars, pass the number
    of bars per year (for example ``78 * 252`` for 5-minute bars).
    """
    _check_window(window)
    log_returns = pd.Series(np.log(close / close.shift(1)), index=close.index)
    stdev = log_returns.rolling(window, min_periods=window).std(ddof=1)
    result: pd.Series = stdev * math.sqrt(periods_per_year)
    return result


# --- Volume -------------------------------------------------------------------


def average_volume(volume: pd.Series, window: int = 20, include_current: bool = False) -> pd.Series:
    """Mean volume over the previous ``window`` bars.

    By default the current bar is **excluded**: a baseline for comparing today's
    volume must not contain today's volume, or a spike would dampen its own
    measurement.
    """
    _check_window(window)
    source = volume if include_current else volume.shift(1)
    return source.rolling(window, min_periods=window).mean()


def relative_volume(volume: pd.Series, window: int = 20) -> pd.Series:
    """Current volume divided by the average of the previous ``window`` bars.

    ``NaN`` when the baseline is zero or not yet available.
    """
    baseline = average_volume(volume, window)
    return volume / baseline.where(baseline > 0)


def relative_volume_time_of_day(volume: pd.Series, sessions: int = 10) -> pd.Series:
    """Intraday relative volume against the same bar time in previous sessions.

    The 09:35 bar is compared with the mean of the 09:35 bars of the previous
    ``sessions`` sessions. This removes the U-shaped intraday volume profile,
    which would otherwise make every opening bar look like a spike.
    """
    _check_window(sessions, "sessions")
    index = pd.DatetimeIndex(volume.index)
    time_of_day = index.time
    baseline = volume.groupby(time_of_day).transform(
        lambda s: s.shift(1).rolling(sessions, min_periods=sessions).mean()
    )
    return volume / baseline.where(baseline > 0)


def volume_spike(volume: pd.Series, window: int = 20, threshold: float = 2.0) -> pd.Series:
    """True where volume is at least ``threshold`` times the previous-``window`` average.

    Bars without a full baseline are ``False`` (no evidence of a spike).
    """
    if threshold <= 0:
        raise ValueError("threshold must be positive")
    return (relative_volume(volume, window) >= threshold).fillna(False).astype(bool)


def vwap(bars: pd.DataFrame) -> pd.Series:
    """Session-anchored Volume-Weighted Average Price for intraday bars.

    ``VWAP[t] = sum(typical_price * volume) / sum(volume)`` over the bars of the
    current session up to and including ``t``, where typical price is
    ``(high + low + close) / 3``. It resets at each session (calendar date in
    exchange time). ``NaN`` until the session has traded volume.
    """
    index = pd.DatetimeIndex(bars.index)
    session = index.normalize()
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    pv = (typical * bars["volume"]).groupby(session).cumsum()
    cum_volume = bars["volume"].groupby(session).cumsum()
    return pv / cum_volume.where(cum_volume > 0)


# --- Support and resistance ---------------------------------------------------


def support_resistance(bars: pd.DataFrame, window: int = 20) -> pd.DataFrame:
    """Rolling support and resistance from the previous ``window`` bars.

    ``resistance[t] = max(high[t-window .. t-1])`` and
    ``support[t] = min(low[t-window .. t-1])`` (a Donchian channel lagged one
    bar). The current bar is excluded, so ``close[t] > resistance[t]`` means
    "closed above the prior range": a breakout test with no look-ahead.
    """
    _check_window(window)
    return pd.DataFrame(
        {
            "support": bars["low"].shift(1).rolling(window, min_periods=window).min(),
            "resistance": bars["high"].shift(1).rolling(window, min_periods=window).max(),
        },
        index=bars.index,
    )


def swing_levels(bars: pd.DataFrame, strength: int = 3) -> pd.DataFrame:
    """Most recent *confirmed* swing high and swing low as of each bar.

    A swing high at bar ``p`` is a high that is the strict maximum of the
    ``strength`` bars on each side. It can only be confirmed once the
    ``strength`` bars to its right have closed, so it becomes visible at bar
    ``p + strength``, never at ``p`` itself. Using it at ``p`` would be
    look-ahead bias.

    Returns columns ``swing_high`` and ``swing_low``, forward-filled from their
    confirmation bar.
    """
    _check_window(strength, "strength")
    size = 2 * strength + 1

    def is_pivot(values: pd.Series, find_max: bool) -> pd.Series:
        def centre_is_extreme(window: np.ndarray) -> float:
            centre = window[strength]
            others = np.delete(window, strength)
            if np.isnan(window).any():
                return 0.0
            return float(centre > others.max() if find_max else centre < others.min())

        flags = values.rolling(size, min_periods=size).apply(centre_is_extreme, raw=True)
        return flags.fillna(0.0).astype(bool)

    # flags[t] refers to the bar t - strength, and is known at t.
    high_confirmed = is_pivot(bars["high"], find_max=True)
    low_confirmed = is_pivot(bars["low"], find_max=False)
    swing_high = bars["high"].shift(strength).where(high_confirmed).ffill()
    swing_low = bars["low"].shift(strength).where(low_confirmed).ffill()
    return pd.DataFrame({"swing_high": swing_high, "swing_low": swing_low}, index=bars.index)


# --- Convenience --------------------------------------------------------------


class IndicatorConfig(BaseModel):
    """Parameters for :func:`compute_indicators`."""

    model_config = ConfigDict(frozen=True)

    sma_windows: tuple[int, ...] = (20, 50)
    ema_spans: tuple[int, ...] = (9, 21)
    rsi_window: int = Field(default=14, ge=2)
    atr_window: int = Field(default=14, ge=1)
    volume_window: int = Field(default=20, ge=1)
    volume_spike_threshold: float = Field(default=2.0, gt=0)
    volatility_window: int = Field(default=20, ge=2)
    momentum_periods: int = Field(default=10, ge=1)
    support_resistance_window: int = Field(default=20, ge=1)
    swing_strength: int = Field(default=3, ge=1)


def is_intraday(bars: pd.DataFrame) -> bool:
    """True if any timestamp has a time component (daily bars are stamped at midnight)."""
    index = pd.DatetimeIndex(bars.index)
    return bool((index != index.normalize()).any())


def compute_indicators(
    bars: pd.DataFrame,
    config: IndicatorConfig | None = None,
    periods_per_year: int | None = None,
) -> pd.DataFrame:
    """Return ``bars`` with every indicator added as a column.

    VWAP is added only for intraday bars. ``periods_per_year`` annualizes
    historical volatility; it defaults to 252 for daily bars and is inferred
    from the median bar spacing (6.5-hour sessions) for intraday bars.
    """
    cfg = config or IndicatorConfig()
    out = bars.copy()
    close = bars["close"]
    for window in cfg.sma_windows:
        out[f"sma_{window}"] = sma(close, window)
    for span in cfg.ema_spans:
        out[f"ema_{span}"] = ema(close, span)
    out[f"rsi_{cfg.rsi_window}"] = rsi(close, cfg.rsi_window)
    out[f"atr_{cfg.atr_window}"] = atr(bars, cfg.atr_window)
    out["pct_change"] = pct_change(close)
    out[f"momentum_{cfg.momentum_periods}"] = momentum(close, cfg.momentum_periods)

    intraday = is_intraday(bars)
    if periods_per_year is None:
        periods_per_year = TRADING_DAYS_PER_YEAR
        if intraday and len(bars) > 1:
            spacing = pd.Series(pd.DatetimeIndex(bars.index)).diff().median()
            bars_per_session = max(1, round(pd.Timedelta(hours=6.5) / spacing))
            periods_per_year = TRADING_DAYS_PER_YEAR * bars_per_session
    out[f"hist_vol_{cfg.volatility_window}"] = historical_volatility(
        close, cfg.volatility_window, periods_per_year
    )

    volume = bars["volume"]
    out[f"avg_volume_{cfg.volume_window}"] = average_volume(volume, cfg.volume_window)
    out["relative_volume"] = relative_volume(volume, cfg.volume_window)
    out["volume_spike"] = volume_spike(volume, cfg.volume_window, cfg.volume_spike_threshold)
    levels = support_resistance(bars, cfg.support_resistance_window)
    out["support"] = levels["support"]
    out["resistance"] = levels["resistance"]
    swings = swing_levels(bars, cfg.swing_strength)
    out["swing_high"] = swings["swing_high"]
    out["swing_low"] = swings["swing_low"]
    if intraday:
        out["vwap"] = vwap(bars)
    return out
