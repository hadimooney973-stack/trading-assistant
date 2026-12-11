"""Rule-based chart pattern detection.

Six long-side patterns are detected on bars that have been run through
:func:`trading_assistant.indicators.compute_indicators`:

=========================  =====================  ===========================
Pattern                    Timeframes             Structural stop
=========================  =====================  ===========================
Breakout above resistance  daily, intraday        broken resistance level
Bull flag                  daily, intraday        flag low
Opening range breakout     intraday only          opening-range low
Moving average crossover   daily, intraday        lowest low of recent bars
Volume spike               daily, intraday        spike bar low
VWAP reclaim               intraday only          low of the below-VWAP run
=========================  =====================  ===========================

Every detector scans the **whole** history and reports each bar where the
pattern fires, using only information available at that bar's close. The same
code therefore serves live candidate detection (keep the latest results) and
backtesting (use them all).

Trade levels (identical rule for every pattern, so they are comparable):

* ``entry``: close of the signal bar. The signal is only known once that bar
  has closed; a real or simulated fill happens later (next bar open), and the
  backtester models the difference.
* ``stop_loss``: the structural level minus ``stop_buffer_atr`` x ATR, moved
  further down if needed so the stop is at least ``min_stop_atr`` x ATR below
  entry (this avoids unrealistically tight stops). Setups whose stop would be
  more than ``max_stop_atr`` x ATR away are discarded as too wide.
* ``target``: ``entry + reward_multiple x (entry - stop_loss)``.

``confidence_inputs`` are raw, explainable measurements (for example "relative
volume 2.3x"). They are **not** probabilities and are not statistically
validated. Turning them into a ranking is the job of :mod:`scoring`.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from datetime import datetime, time
from enum import StrEnum

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_assistant.data_provider import BarSize
from trading_assistant.indicators import (
    IndicatorConfig,
    compute_indicators,
    ema,
    relative_volume_time_of_day,
    sma,
)

logger = logging.getLogger(__name__)

MARKET_OPEN = time(9, 30)


class PatternName(StrEnum):
    """Supported patterns."""

    BREAKOUT = "breakout"
    BULL_FLAG = "bull_flag"
    OPENING_RANGE_BREAKOUT = "opening_range_breakout"
    MA_CROSSOVER = "ma_crossover"
    VOLUME_SPIKE = "volume_spike"
    VWAP_RECLAIM = "vwap_reclaim"


INTRADAY_ONLY: frozenset[PatternName] = frozenset(
    {PatternName.OPENING_RANGE_BREAKOUT, PatternName.VWAP_RECLAIM}
)


class Direction(StrEnum):
    """Trade direction. Only long setups are implemented."""

    LONG = "long"


class PatternResult(BaseModel):
    """One detected pattern occurrence with suggested trade levels."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    pattern: PatternName
    timeframe: BarSize
    direction: Direction = Direction.LONG
    detected_at: datetime = Field(
        description="Timestamp of the signal bar (bar start for intraday). "
        "The signal is actionable only after this bar closes."
    )
    trigger_price: float = Field(gt=0, description="Level whose break triggered the signal.")
    entry: float = Field(gt=0, description="Suggested entry: close of the signal bar.")
    stop_loss: float = Field(gt=0)
    target: float = Field(gt=0)
    indicators: dict[str, float] = Field(default_factory=dict)
    evidence: tuple[str, ...] = ()
    confidence_inputs: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _levels_consistent(self) -> PatternResult:
        if not self.stop_loss < self.entry < self.target:
            raise ValueError("long setup requires stop_loss < entry < target")
        for name, values in (
            ("indicators", self.indicators),
            ("confidence_inputs", self.confidence_inputs),
        ):
            if any(not math.isfinite(v) for v in values.values()):
                raise ValueError(f"{name} must contain only finite numbers")
        return self

    @property
    def risk_per_share(self) -> float:
        """Entry minus stop."""
        return self.entry - self.stop_loss

    @property
    def reward_per_share(self) -> float:
        """Target minus entry."""
        return self.target - self.entry

    @property
    def risk_reward(self) -> float:
        """Reward-to-risk ratio of the suggested levels."""
        return self.reward_per_share / self.risk_per_share


class PatternConfig(BaseModel):
    """Detection parameters. Defaults are conventional, not optimized."""

    model_config = ConfigDict(frozen=True)

    indicators: IndicatorConfig = IndicatorConfig()
    # Common trade-level rules
    reward_multiple: float = Field(default=2.0, gt=0)
    stop_buffer_atr: float = Field(default=0.1, ge=0)
    min_stop_atr: float = Field(default=0.5, gt=0)
    max_stop_atr: float = Field(default=4.0, gt=0)
    # Optional RSI entry filters (off by default), e.g. skip overbought entries.
    min_entry_rsi: float | None = Field(default=None, ge=0, le=100)
    max_entry_rsi: float | None = Field(default=None, ge=0, le=100)
    # Intraday relative volume is measured against the same time of day.
    time_of_day_sessions: int = Field(default=5, ge=1)
    # Breakout above resistance
    breakout_min_margin_pct: float = Field(default=0.0, ge=0)
    breakout_min_relative_volume: float = Field(default=1.5, ge=0)
    # Bull flag
    flag_pole_bars: int = Field(default=5, ge=2)
    flag_min_bars: int = Field(default=3, ge=2)
    flag_max_bars: int = Field(default=6, ge=2)
    flag_pole_min_atr: float = Field(default=3.0, gt=0)
    flag_max_retrace: float = Field(default=0.5, gt=0, le=1)
    # Opening range breakout
    orb_minutes: int = Field(default=15, ge=1, le=120)
    orb_cutoff: time = time(11, 30)
    # Moving average crossover
    ma_fast: int = Field(default=9, ge=1)
    ma_slow: int = Field(default=21, ge=2)
    ma_stop_lookback: int = Field(default=10, ge=1)
    # Volume spike
    spike_min_close_position: float = Field(default=0.5, ge=0, le=1)
    # VWAP reclaim
    vwap_min_bars_below: int = Field(default=3, ge=1)
    vwap_earliest: time = time(10, 0)

    @model_validator(mode="after")
    def _consistent(self) -> PatternConfig:
        if self.flag_min_bars > self.flag_max_bars:
            raise ValueError("flag_min_bars must not exceed flag_max_bars")
        if self.ma_fast >= self.ma_slow:
            raise ValueError("ma_fast must be shorter than ma_slow")
        if self.min_stop_atr > self.max_stop_atr:
            raise ValueError("min_stop_atr must not exceed max_stop_atr")
        if (
            self.min_entry_rsi is not None
            and self.max_entry_rsi is not None
            and self.min_entry_rsi > self.max_entry_rsi
        ):
            raise ValueError("min_entry_rsi must not exceed max_entry_rsi")
        return self


# --- Frame preparation --------------------------------------------------------


def prepare_frame(bars: pd.DataFrame, timeframe: BarSize, config: PatternConfig) -> pd.DataFrame:
    """Add indicators plus the standardized columns detectors rely on.

    Standard columns: ``atr``, ``rsi``, ``rvol`` (time-of-day relative volume
    for intraday bars when available, otherwise plain relative volume),
    ``hist_vol``, ``momentum``, and ``session`` (session date).
    """
    ic = config.indicators
    frame = compute_indicators(bars, ic)
    frame["atr"] = frame[f"atr_{ic.atr_window}"]
    frame["rsi"] = frame[f"rsi_{ic.rsi_window}"]
    frame["hist_vol"] = frame[f"hist_vol_{ic.volatility_window}"]
    frame["momentum"] = frame[f"momentum_{ic.momentum_periods}"]
    frame["sma_fast"] = sma(frame["close"], 20)
    frame["sma_slow"] = sma(frame["close"], 50)
    frame["ema_fast"] = ema(frame["close"], config.ma_fast)
    frame["ema_slow"] = ema(frame["close"], config.ma_slow)
    rvol = frame["relative_volume"]
    if timeframe.is_intraday:
        tod = relative_volume_time_of_day(frame["volume"], config.time_of_day_sessions)
        rvol = tod.fillna(rvol)
    frame["rvol"] = rvol
    frame["session"] = pd.DatetimeIndex(frame.index).normalize()
    return frame


_SNAPSHOT_COLUMNS = {
    "close": "close",
    "atr": "atr",
    "rsi": "rsi",
    "relative_volume": "rvol",
    "hist_vol": "hist_vol",
    "momentum": "momentum",
    "sma_20": "sma_fast",
    "sma_50": "sma_slow",
    "ema_fast": "ema_fast",
    "ema_slow": "ema_slow",
    "vwap": "vwap",
    "support": "support",
    "resistance": "resistance",
    "swing_high": "swing_high",
    "swing_low": "swing_low",
}


def _snapshot(row: pd.Series) -> dict[str, float]:
    """Finite indicator values of one bar under stable key names."""
    out = {}
    for key, column in _SNAPSHOT_COLUMNS.items():
        if column in row.index:
            value = float(row[column])
            if math.isfinite(value):
                out[key] = round(value, 6)
    return out


def _finite(values: dict[str, float]) -> dict[str, float]:
    return {k: round(float(v), 6) for k, v in values.items() if math.isfinite(float(v))}


EvidenceFn = Callable[[pd.Series], list[str]]
InputsFn = Callable[[pd.Series], dict[str, float]]


def _build_results(
    frame: pd.DataFrame,
    mask: pd.Series,
    *,
    symbol: str,
    pattern: PatternName,
    timeframe: BarSize,
    trigger: pd.Series,
    structural_stop: pd.Series,
    config: PatternConfig,
    evidence: EvidenceFn,
    inputs: InputsFn,
) -> list[PatternResult]:
    """Turn a signal mask into results, applying the shared stop/target rules."""
    results = []
    hits = mask.fillna(False).astype(bool)
    for timestamp in frame.index[hits.to_numpy()]:
        row = frame.loc[timestamp]
        entry = float(row["close"])
        atr_value = float(row["atr"])
        level = float(structural_stop.loc[timestamp])
        trig = float(trigger.loc[timestamp])
        if not all(math.isfinite(v) and v > 0 for v in (entry, atr_value, level, trig)):
            continue
        rsi_value = float(row["rsi"])
        if config.max_entry_rsi is not None and not rsi_value <= config.max_entry_rsi:
            continue
        if config.min_entry_rsi is not None and not rsi_value >= config.min_entry_rsi:
            continue
        stop = min(
            level - config.stop_buffer_atr * atr_value, entry - config.min_stop_atr * atr_value
        )
        risk = entry - stop
        if risk > config.max_stop_atr * atr_value or stop <= 0:
            logger.debug(
                "pattern_skipped symbol=%s pattern=%s reason=stop_too_wide", symbol, pattern
            )
            continue
        target = entry + config.reward_multiple * risk
        common = [
            f"Entry {entry:.2f} (signal-bar close), stop {stop:.2f} "
            f"({risk / atr_value:.2f} ATR below entry), target {target:.2f} "
            f"({config.reward_multiple:g}R)",
        ]
        base_inputs = {
            "relative_volume": float(row["rvol"]),
            "rsi": float(row["rsi"]),
            "stop_distance_atr": risk / atr_value,
            "atr_pct_of_price": atr_value / entry * 100.0,
        }
        results.append(
            PatternResult(
                symbol=symbol,
                pattern=pattern,
                timeframe=timeframe,
                detected_at=pd.Timestamp(timestamp).to_pydatetime(),
                trigger_price=trig,
                entry=entry,
                stop_loss=stop,
                target=target,
                indicators=_snapshot(row),
                evidence=tuple(evidence(row) + common),
                confidence_inputs=_finite({**base_inputs, **inputs(row)}),
            )
        )
    return results


def _pct(a: float, b: float) -> float:
    return (a / b - 1.0) * 100.0 if b else float("nan")


# --- Detectors ----------------------------------------------------------------


def detect_breakout(
    frame: pd.DataFrame, symbol: str, timeframe: BarSize, config: PatternConfig
) -> list[PatternResult]:
    """First close above the prior N-bar high, on above-average volume.

    Rule at bar t: ``close[t] > resistance[t] x (1 + margin)`` and
    ``close[t-1] <= resistance[t-1]`` (fresh breakout), and
    ``rvol[t] >= breakout_min_relative_volume``. Resistance is the highest high
    of the previous N bars, excluding bar t. Stop: the broken resistance.
    """
    level = frame["resistance"] * (1 + config.breakout_min_margin_pct / 100)
    mask = (
        (frame["close"] > level)
        & (frame["close"].shift(1) <= frame["resistance"].shift(1))
        & (frame["rvol"] >= config.breakout_min_relative_volume)
    )
    window = config.indicators.support_resistance_window
    return _build_results(
        frame,
        mask,
        symbol=symbol,
        pattern=PatternName.BREAKOUT,
        timeframe=timeframe,
        trigger=frame["resistance"],
        structural_stop=frame["resistance"],
        config=config,
        evidence=lambda r: [
            f"Close {r['close']:.2f} broke the {window}-bar resistance {r['resistance']:.2f} "
            f"(+{_pct(r['close'], r['resistance']):.2f}%, "
            f"{(r['close'] - r['resistance']) / r['atr']:.2f} ATR)",
            f"Relative volume {r['rvol']:.2f}x (minimum {config.breakout_min_relative_volume:g}x)",
        ],
        inputs=lambda r: {
            "breakout_margin_atr": (r["close"] - r["resistance"]) / r["atr"],
        },
    )


def detect_bull_flag(
    frame: pd.DataFrame, symbol: str, timeframe: BarSize, config: PatternConfig
) -> list[PatternResult]:
    """A strong advance (pole), a shallow low-volume pause (flag), then a breakout.

    For each flag length F in ``[flag_min_bars, flag_max_bars]`` (shortest match
    wins), with pole length P, at bar t:

    * Pole = bars ``t-F-P .. t-F-1``: ``close[t-F-1] - close[t-F-P-1] >=
      flag_pole_min_atr x ATR[t-F-1]``.
    * Flag = bars ``t-F .. t-1``: its high does not exceed the pole top; its low
      retraces at most ``flag_max_retrace`` of the pole's range; its average
      volume is below the pole's.
    * Trigger: ``close[t] >`` flag high. Stop: flag low.

    Intraday flags must lie within one session.
    """
    p = config.flag_pole_bars
    high, low, close, vol = frame["high"], frame["low"], frame["close"], frame["volume"]
    matched = pd.Series(False, index=frame.index)
    flag_high_all = pd.Series(np.nan, index=frame.index)
    flag_low_all = pd.Series(np.nan, index=frame.index)
    details: dict[str, pd.Series] = {
        k: pd.Series(np.nan, index=frame.index)
        for k in ("pole_gain_atr", "retrace", "volume_ratio", "flag_bars")
    }
    for f in range(config.flag_min_bars, config.flag_max_bars + 1):
        flag_high = high.shift(1).rolling(f, min_periods=f).max()
        flag_low = low.shift(1).rolling(f, min_periods=f).min()
        flag_vol = vol.shift(1).rolling(f, min_periods=f).mean()
        pole_top = high.shift(f + 1).rolling(p, min_periods=p).max()
        pole_base = low.shift(f + 1).rolling(p, min_periods=p).min()
        pole_vol = vol.shift(f + 1).rolling(p, min_periods=p).mean()
        pole_gain = close.shift(f + 1) - close.shift(f + p + 1)
        pole_atr = frame["atr"].shift(f + 1)
        pole_range = pole_top - pole_base
        retrace = (pole_top - flag_low) / pole_range.where(pole_range > 0)
        cond = (
            (pole_gain >= config.flag_pole_min_atr * pole_atr)
            & (flag_high <= pole_top)
            & (retrace <= config.flag_max_retrace)
            & (flag_vol < pole_vol)
            & (close > flag_high)
        )
        if timeframe.is_intraday:
            cond &= frame["session"].shift(f + p + 1) == frame["session"]
        new = cond.fillna(False).astype(bool) & ~matched
        matched |= new
        flag_high_all = flag_high_all.mask(new, flag_high)
        flag_low_all = flag_low_all.mask(new, flag_low)
        details["pole_gain_atr"] = details["pole_gain_atr"].mask(new, pole_gain / pole_atr)
        details["retrace"] = details["retrace"].mask(new, retrace)
        details["volume_ratio"] = details["volume_ratio"].mask(new, flag_vol / pole_vol)
        details["flag_bars"] = details["flag_bars"].mask(new, float(f))
    extra = frame.assign(
        flag_high=flag_high_all,
        flag_low=flag_low_all,
        **{f"_{k}": v for k, v in details.items()},
    )
    return _build_results(
        extra,
        matched,
        symbol=symbol,
        pattern=PatternName.BULL_FLAG,
        timeframe=timeframe,
        trigger=flag_high_all,
        structural_stop=flag_low_all,
        config=config,
        evidence=lambda r: [
            f"Pole: +{r['_pole_gain_atr']:.2f} ATR over {p} bars "
            f"(minimum {config.flag_pole_min_atr:g} ATR)",
            f"Flag: {int(r['_flag_bars'])} bars, retraced {r['_retrace'] * 100:.0f}% of the pole "
            f"(maximum {config.flag_max_retrace * 100:.0f}%), volume {r['_volume_ratio']:.2f}x "
            "the pole's",
            f"Close {r['close']:.2f} broke the flag high {r['flag_high']:.2f}",
        ],
        inputs=lambda r: {
            "pole_gain_atr": r["_pole_gain_atr"],
            "flag_retrace": r["_retrace"],
            "flag_volume_ratio": r["_volume_ratio"],
        },
    )


def detect_opening_range_breakout(
    frame: pd.DataFrame, symbol: str, timeframe: BarSize, config: PatternConfig
) -> list[PatternResult]:
    """First close above the opening range high, before the cutoff time.

    The opening range is the high/low of bars starting in the first
    ``orb_minutes`` of the session. Sessions whose first bar is not at 09:30
    are skipped (incomplete range). The running high is used, so no bar ever
    sees a later bar's high. Stop: the opening-range low.
    """
    if not timeframe.is_intraday:
        return []
    index = pd.DatetimeIndex(frame.index)
    session = frame["session"]
    minutes = pd.Series(
        (index - index.normalize()) / pd.Timedelta(minutes=1) - (9 * 60 + 30),
        index=frame.index,
    )
    in_range = (minutes >= 0) & (minutes < config.orb_minutes)
    complete = (
        frame.groupby(session)["close"]
        .transform(lambda s: float(pd.DatetimeIndex(s.index).min().time() == MARKET_OPEN))
        .astype(bool)
    )
    or_high = frame["high"].where(in_range).groupby(session).cummax()
    or_high = or_high.groupby(session).ffill()
    or_low = frame["low"].where(in_range).groupby(session).cummin()
    or_low = or_low.groupby(session).ffill()
    after = (minutes >= config.orb_minutes) & pd.Series(
        index.time < config.orb_cutoff, index=frame.index
    )
    above = (frame["close"] > or_high) & after
    first_above = above & (above.astype(int).groupby(session).cumsum() == 1)
    mask = first_above & complete
    extra = frame.assign(or_high=or_high, or_low=or_low, _minutes=minutes)
    return _build_results(
        extra,
        mask,
        symbol=symbol,
        pattern=PatternName.OPENING_RANGE_BREAKOUT,
        timeframe=timeframe,
        trigger=or_high,
        structural_stop=or_low,
        config=config,
        evidence=lambda r: [
            f"Opening range ({config.orb_minutes} min): {r['or_low']:.2f}-{r['or_high']:.2f} "
            f"({(r['or_high'] - r['or_low']) / r['atr']:.2f} ATR wide)",
            f"First close above the range high: {r['close']:.2f}, "
            f"{int(r['_minutes'])} min after the open",
        ],
        inputs=lambda r: {
            "range_width_atr": (r["or_high"] - r["or_low"]) / r["atr"],
            "minutes_after_open": r["_minutes"],
        },
    )


def detect_ma_crossover(
    frame: pd.DataFrame, symbol: str, timeframe: BarSize, config: PatternConfig
) -> list[PatternResult]:
    """Fast EMA crosses above slow EMA at bar t (it was at or below at t-1).

    Stop: lowest low of the last ``ma_stop_lookback`` bars (including t).
    """
    fast, slow = frame["ema_fast"], frame["ema_slow"]
    mask = (fast > slow) & (fast.shift(1) <= slow.shift(1))
    recent_low = frame["low"].rolling(config.ma_stop_lookback, min_periods=1).min()
    return _build_results(
        frame,
        mask,
        symbol=symbol,
        pattern=PatternName.MA_CROSSOVER,
        timeframe=timeframe,
        trigger=fast,
        structural_stop=recent_low,
        config=config,
        evidence=lambda r: [
            f"EMA {config.ma_fast} ({r['ema_fast']:.2f}) crossed above "
            f"EMA {config.ma_slow} ({r['ema_slow']:.2f})",
            "Close is "
            + ("above" if r["close"] > r["sma_slow"] else "below")
            + f" the 50-bar SMA ({r['sma_slow']:.2f})"
            if math.isfinite(r["sma_slow"])
            else "50-bar SMA not yet available",
        ],
        inputs=lambda r: {
            "ema_spread_atr": (r["ema_fast"] - r["ema_slow"]) / r["atr"],
            "close_vs_sma50_pct": _pct(r["close"], r["sma_slow"]),
        },
    )


def detect_volume_spike(
    frame: pd.DataFrame, symbol: str, timeframe: BarSize, config: PatternConfig
) -> list[PatternResult]:
    """A bullish bar on volume at least ``threshold`` x normal.

    Rule: ``rvol[t] >= threshold``, ``rvol[t-1] < threshold`` (first spike bar),
    ``close > open``, and the close in the upper part of the bar's range
    (``(close - low) / (high - low) >= spike_min_close_position``).
    Stop: the spike bar's low.
    """
    threshold = config.indicators.volume_spike_threshold
    bar_range = frame["high"] - frame["low"]
    close_pos = (frame["close"] - frame["low"]) / bar_range.where(bar_range > 0)
    spike = frame["rvol"] >= threshold
    mask = (
        spike
        & ~spike.shift(1, fill_value=False).astype(bool)
        & (frame["close"] > frame["open"])
        & (close_pos >= config.spike_min_close_position)
    )
    extra = frame.assign(_close_pos=close_pos)
    return _build_results(
        extra,
        mask,
        symbol=symbol,
        pattern=PatternName.VOLUME_SPIKE,
        timeframe=timeframe,
        trigger=frame["close"],
        structural_stop=frame["low"],
        config=config,
        evidence=lambda r: [
            f"Volume {r['volume']:,.0f} = {r['rvol']:.2f}x normal (threshold {threshold:g}x)",
            f"Bullish bar: +{_pct(r['close'], r['open']):.2f}% open to close, closed at "
            f"{r['_close_pos'] * 100:.0f}% of its range",
        ],
        inputs=lambda r: {"close_position_in_range": r["_close_pos"]},
    )


def detect_vwap_reclaim(
    frame: pd.DataFrame, symbol: str, timeframe: BarSize, config: PatternConfig
) -> list[PatternResult]:
    """Close back above session VWAP after at least K consecutive closes below it.

    Only within one session and not before ``vwap_earliest``.
    Stop: lowest low of the below-VWAP run and the signal bar.
    """
    if not timeframe.is_intraday or "vwap" not in frame.columns:
        return []
    k = config.vwap_min_bars_below
    below = (frame["close"] < frame["vwap"]).astype(float)
    run_below = below.shift(1).rolling(k, min_periods=k).sum() == k
    same_session = frame["session"].shift(k) == frame["session"]
    late_enough = pd.Series(
        pd.DatetimeIndex(frame.index).time >= config.vwap_earliest, index=frame.index
    )
    mask = run_below & same_session & late_enough & (frame["close"] > frame["vwap"])
    run_low = frame["low"].rolling(k + 1, min_periods=k + 1).min()
    return _build_results(
        frame,
        mask,
        symbol=symbol,
        pattern=PatternName.VWAP_RECLAIM,
        timeframe=timeframe,
        trigger=frame["vwap"],
        structural_stop=run_low,
        config=config,
        evidence=lambda r: [
            f"{k}+ consecutive closes below VWAP, then a close at {r['close']:.2f} above "
            f"VWAP {r['vwap']:.2f} (+{(r['close'] - r['vwap']) / r['atr']:.2f} ATR)",
        ],
        inputs=lambda r: {"reclaim_margin_atr": (r["close"] - r["vwap"]) / r["atr"]},
    )


Detector = Callable[[pd.DataFrame, str, BarSize, PatternConfig], list[PatternResult]]

DETECTORS: dict[PatternName, Detector] = {
    PatternName.BREAKOUT: detect_breakout,
    PatternName.BULL_FLAG: detect_bull_flag,
    PatternName.OPENING_RANGE_BREAKOUT: detect_opening_range_breakout,
    PatternName.MA_CROSSOVER: detect_ma_crossover,
    PatternName.VOLUME_SPIKE: detect_volume_spike,
    PatternName.VWAP_RECLAIM: detect_vwap_reclaim,
}


def detect_patterns(
    bars: pd.DataFrame,
    symbol: str,
    timeframe: BarSize,
    config: PatternConfig | None = None,
    patterns: Sequence[PatternName] | None = None,
) -> list[PatternResult]:
    """Run the selected detectors over the whole history of ``bars``.

    Intraday-only patterns are skipped for daily bars. Results are sorted by
    time, then pattern name.
    """
    cfg = config or PatternConfig()
    frame = prepare_frame(bars, timeframe, cfg)
    selected = list(patterns) if patterns is not None else list(DETECTORS)
    results: list[PatternResult] = []
    for name in selected:
        if name in INTRADAY_ONLY and not timeframe.is_intraday:
            continue
        results.extend(DETECTORS[name](frame, symbol, timeframe, cfg))
    results.sort(key=lambda r: (r.detected_at, r.pattern.value))
    return results


def recent_results(
    results: Sequence[PatternResult], bars: pd.DataFrame, last_n_bars: int
) -> list[PatternResult]:
    """Keep results whose signal bar is among the last ``last_n_bars`` bars."""
    if last_n_bars < 1 or bars.empty:
        return []
    cutoff = pd.Timestamp(bars.index[-min(last_n_bars, len(bars))])
    return [r for r in results if pd.Timestamp(r.detected_at) >= cutoff]


def bars_ago(result: PatternResult, bars: pd.DataFrame) -> int:
    """How many bars before the last bar the signal occurred (0 = last bar)."""
    position = pd.DatetimeIndex(bars.index).get_loc(pd.Timestamp(result.detected_at))
    if not isinstance(position, int):
        raise ValueError("signal timestamp is not unique in bars")
    return len(bars) - 1 - position
