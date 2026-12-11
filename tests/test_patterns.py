"""Tests for rule-based pattern detection.

Hand-built bars exercise each pattern's rule (positive and negative cases);
property tests check the shared stop/target rules on every synthetic
detection; truncation tests check that detections never use future bars.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from trading_assistant.data_provider import (
    MARKET_TZ,
    BarSize,
    SyntheticConfig,
    SyntheticDataProvider,
)
from trading_assistant.patterns import (
    PatternConfig,
    PatternName,
    PatternResult,
    bars_ago,
    detect_patterns,
    prepare_frame,
    recent_results,
)

PROVIDER = SyntheticDataProvider(SyntheticConfig(daily_history_days=200, intraday_sessions=6))
CFG = PatternConfig()


def daily_bars(
    closes: Sequence[float],
    volumes: Sequence[float] | None = None,
    opens: Sequence[float] | None = None,
    wick: float = 0.25,
) -> pd.DataFrame:
    """Daily bars: open = previous close (unless given), wicks of ``wick`` around the body."""
    close = np.asarray(closes, dtype=float)
    open_ = np.asarray(opens, dtype=float) if opens is not None else np.r_[close[0], close[:-1]]
    vol = np.asarray(volumes if volumes is not None else [1000.0] * len(close), dtype=float)
    index = pd.bdate_range("2026-01-05", periods=len(close), tz=MARKET_TZ, name="timestamp")
    return pd.DataFrame(
        {
            "open": open_,
            "high": np.maximum(open_, close) + wick,
            "low": np.minimum(open_, close) - wick,
            "close": close,
            "volume": vol,
        },
        index=index,
    )


def intraday_bars(
    sessions: Sequence[tuple[str, Sequence[float]]], start: str = "09:30"
) -> pd.DataFrame:
    """5-minute bars for (date, closes) sessions; open = previous close, 0.1 wicks."""
    frames = []
    prev = sessions[0][1][0]
    for day, closes in sessions:
        close = np.asarray(closes, dtype=float)
        open_ = np.r_[prev, close[:-1]]
        prev = close[-1]
        index = pd.date_range(f"{day} {start}", periods=len(close), freq="5min", tz=MARKET_TZ)
        frames.append(
            pd.DataFrame(
                {
                    "open": open_,
                    "high": np.maximum(open_, close) + 0.1,
                    "low": np.minimum(open_, close) - 0.1,
                    "close": close,
                    "volume": np.full(len(close), 1000.0),
                },
                index=index,
            )
        )
    out = pd.concat(frames)
    out.index.name = "timestamp"
    return out


def zigzag(n: int, level: float = 100.0, amplitude: float = 1.0) -> list[float]:
    return [level + (amplitude if i % 2 else -amplitude) for i in range(n)]


def only(
    bars: pd.DataFrame, pattern: PatternName, timeframe: BarSize = BarSize.DAY_1
) -> list[PatternResult]:
    return detect_patterns(bars, "TEST", timeframe, CFG, patterns=[pattern])


# --- PatternResult ------------------------------------------------------------


def make_result(**overrides: object) -> PatternResult:
    fields: dict[str, object] = {
        "symbol": "TEST",
        "pattern": PatternName.BREAKOUT,
        "timeframe": BarSize.DAY_1,
        "detected_at": datetime(2026, 1, 5),
        "trigger_price": 100.0,
        "entry": 101.0,
        "stop_loss": 99.0,
        "target": 105.0,
    }
    fields.update(overrides)
    return PatternResult.model_validate(fields)


def test_result_levels_and_ratios() -> None:
    r = make_result()
    assert (r.risk_per_share, r.reward_per_share, r.risk_reward) == (2.0, 4.0, 2.0)


@pytest.mark.parametrize(
    "overrides",
    [
        {"stop_loss": 102.0},
        {"target": 100.0},
        {"entry": -1.0},
        {"indicators": {"rsi": float("nan")}},
        {"confidence_inputs": {"x": float("inf")}},
    ],
)
def test_result_rejects_inconsistent_levels(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_result(**overrides)


def test_config_validation() -> None:
    with pytest.raises(ValidationError):
        PatternConfig(ma_fast=21, ma_slow=9)
    with pytest.raises(ValidationError):
        PatternConfig(flag_min_bars=5, flag_max_bars=3)
    with pytest.raises(ValidationError):
        PatternConfig(min_stop_atr=5, max_stop_atr=4)


# --- Breakout -----------------------------------------------------------------


def breakout_bars(volume: float, extra: Sequence[float] = ()) -> pd.DataFrame:
    closes = [*zigzag(30), 103.0, *extra]
    volumes = [1000.0] * 30 + [volume] + [volume] * len(extra)
    return daily_bars(closes, volumes)


def test_breakout_detected_with_levels() -> None:
    bars = breakout_bars(3000)
    results = only(bars, PatternName.BREAKOUT)
    assert len(results) == 1
    r = results[0]
    assert pd.Timestamp(r.detected_at) == bars.index[30]
    assert r.trigger_price == pytest.approx(101.25)  # prior 20-bar high
    assert r.entry == 103.0
    atr = prepare_frame(bars, BarSize.DAY_1, CFG)["atr"].iloc[30]
    expected_stop = min(101.25 - 0.1 * atr, 103.0 - 0.5 * atr)
    assert r.stop_loss == pytest.approx(expected_stop)
    assert r.target == pytest.approx(103.0 + 2 * (103.0 - expected_stop))
    assert r.confidence_inputs["relative_volume"] == pytest.approx(3.0)
    assert any("Relative volume 3.00x" in line for line in r.evidence)


def test_breakout_requires_volume() -> None:
    assert only(breakout_bars(1000), PatternName.BREAKOUT) == []


def test_breakout_only_on_first_close_above() -> None:
    results = only(breakout_bars(3000, extra=[104.0, 105.0]), PatternName.BREAKOUT)
    assert len(results) == 1


def test_breakout_with_stop_too_wide_is_discarded() -> None:
    # Resistance far below a huge breakout bar: stop would exceed 4 ATR.
    cfg = PatternConfig(max_stop_atr=0.6)
    bars = breakout_bars(3000)
    assert detect_patterns(bars, "TEST", BarSize.DAY_1, cfg, [PatternName.BREAKOUT]) == []


# --- Bull flag ----------------------------------------------------------------


def flag_bars(flag: Sequence[float], flag_volume: float = 1000.0) -> pd.DataFrame:
    base = [100.0 + (0.2 if i % 2 else -0.2) for i in range(30)]
    pole = [101.5, 103.0, 104.5, 106.0, 107.5]
    closes = [*base, *pole, *flag, 108.5]
    volumes = [1000.0] * 30 + [3000.0] * 5 + [flag_volume] * len(flag) + [2000.0]
    return daily_bars(closes, volumes)


def test_bull_flag_detected() -> None:
    bars = flag_bars([107.0, 106.8, 106.9, 106.7])
    results = only(bars, PatternName.BULL_FLAG)
    assert [pd.Timestamp(r.detected_at) for r in results] == [bars.index[-1]]
    r = results[0]
    assert r.trigger_price <= 107.75  # flag high never above the pole top
    assert r.stop_loss < bars["low"].iloc[-5:-1].min()
    assert 0 < r.confidence_inputs["flag_retrace"] <= 0.5
    assert r.confidence_inputs["flag_volume_ratio"] < 1


def test_bull_flag_rejects_deep_retrace() -> None:
    assert only(flag_bars([105.0, 103.0, 102.5, 103.0]), PatternName.BULL_FLAG) == []


def test_bull_flag_rejects_heavy_flag_volume() -> None:
    bars = flag_bars([107.0, 106.8, 106.9, 106.7], flag_volume=5000.0)
    assert only(bars, PatternName.BULL_FLAG) == []


# --- Opening range breakout ---------------------------------------------------

WARMUP_SESSION = ("2026-01-05", zigzag(78, 100.5, 0.3))


def test_orb_first_close_above_range() -> None:
    session = [100.5, 100.8, 100.6, 100.7, 100.8, 101.2, 101.4, 101.0]
    bars = intraday_bars([WARMUP_SESSION, ("2026-01-06", session)])
    results = only(bars, PatternName.OPENING_RANGE_BREAKOUT, BarSize.MIN_5)
    assert len(results) == 1
    r = results[0]
    assert pd.Timestamp(r.detected_at) == pd.Timestamp("2026-01-06 09:55", tz=MARKET_TZ)
    assert r.trigger_price == pytest.approx(100.9)  # opening-range high
    assert r.confidence_inputs["minutes_after_open"] == 25


def test_orb_ignores_breaks_after_cutoff_and_incomplete_sessions() -> None:
    late = [100.5, 100.8, 100.6] + [100.7] * 24 + [101.5]  # break at 11:45
    bars = intraday_bars([WARMUP_SESSION, ("2026-01-06", late)])
    assert only(bars, PatternName.OPENING_RANGE_BREAKOUT, BarSize.MIN_5) == []
    partial = intraday_bars([WARMUP_SESSION]).iloc[:-1]
    late_start = intraday_bars([("2026-01-06", [100.5, 100.8, 100.6, 102.0])], start="09:45")
    combined = pd.concat([partial, late_start])
    assert only(combined, PatternName.OPENING_RANGE_BREAKOUT, BarSize.MIN_5) == []


def test_intraday_only_patterns_skipped_on_daily_bars() -> None:
    bars = PROVIDER.get_daily_bars("ALPHA")
    kinds = {r.pattern for r in detect_patterns(bars, "ALPHA", BarSize.DAY_1)}
    assert not kinds & {PatternName.OPENING_RANGE_BREAKOUT, PatternName.VWAP_RECLAIM}


# --- MA crossover -------------------------------------------------------------


def test_ma_crossover_detected_once() -> None:
    # Wicks of 2.0 give a realistic ATR relative to the swing, so the stop
    # (recent low) stays within 4 ATR and the setup is not discarded.
    closes = list(np.linspace(120, 100, 40)) + list(np.linspace(101, 120, 20))
    bars = daily_bars(closes, wick=2.0)
    results = only(bars, PatternName.MA_CROSSOVER)
    assert len(results) == 1
    frame = prepare_frame(bars, BarSize.DAY_1, CFG)
    t = frame.index.get_loc(pd.Timestamp(results[0].detected_at))
    assert isinstance(t, int)
    assert frame["ema_fast"].iloc[t] > frame["ema_slow"].iloc[t]
    assert frame["ema_fast"].iloc[t - 1] <= frame["ema_slow"].iloc[t - 1]


# --- Volume spike -------------------------------------------------------------


def spike_bars(
    open_: float, close: float, high: float, low: float, extra_spike: bool = False
) -> pd.DataFrame:
    bars = daily_bars(zigzag(30, amplitude=0.2), wick=0.2)
    spike = pd.DataFrame(
        {"open": [open_], "high": [high], "low": [low], "close": [close], "volume": [5000.0]},
        index=[bars.index[-1] + pd.offsets.BDay(1)],
    )
    out = pd.concat([bars, spike])
    if extra_spike:
        again = spike.copy()
        again.index = [out.index[-1] + pd.offsets.BDay(1)]
        out = pd.concat([out, again])
    out.index.name = "timestamp"
    return out


def test_volume_spike_bullish_detected_once() -> None:
    results = only(spike_bars(100, 101.8, 102, 99.9, extra_spike=True), PatternName.VOLUME_SPIKE)
    assert len(results) == 1  # the second consecutive spike bar is not a new signal
    assert results[0].confidence_inputs["relative_volume"] == pytest.approx(5.0)


@pytest.mark.parametrize(
    ("open_", "close", "high", "low"),
    [
        (101.8, 100.0, 102.0, 99.9),  # bearish
        (100.0, 100.5, 102.0, 99.9),  # bullish but closed in the lower part of the range
    ],
)
def test_volume_spike_rejects_weak_bars(
    open_: float, close: float, high: float, low: float
) -> None:
    assert only(spike_bars(open_, close, high, low), PatternName.VOLUME_SPIKE) == []


# --- VWAP reclaim -------------------------------------------------------------


def test_vwap_reclaim_after_run_below() -> None:
    session = [101.0, 101.2, 101.4, 101.3, 101.2, 101.0, 100.5, 100.3, 100.4, 101.6]
    bars = intraday_bars([WARMUP_SESSION, ("2026-01-06", session)])
    results = only(bars, PatternName.VWAP_RECLAIM, BarSize.MIN_5)
    assert [pd.Timestamp(r.detected_at) for r in results] == [
        pd.Timestamp("2026-01-06 10:15", tz=MARKET_TZ)
    ]
    assert results[0].entry > results[0].indicators["vwap"]


def test_vwap_reclaim_not_before_earliest_time() -> None:
    session = [101.0, 100.4, 100.3, 100.2, 101.5]  # reclaim at 09:50
    bars = intraday_bars([WARMUP_SESSION, ("2026-01-06", session)])
    assert only(bars, PatternName.VWAP_RECLAIM, BarSize.MIN_5) == []


# --- Shared rules on real-looking data ----------------------------------------


@pytest.mark.parametrize("bar_size", [BarSize.DAY_1, BarSize.MIN_5])
def test_shared_level_rules_hold_for_every_detection(bar_size: BarSize) -> None:
    for symbol in PROVIDER.list_symbols():
        for r in detect_patterns(PROVIDER.get_bars(symbol, bar_size), symbol, bar_size):
            atr = r.indicators["atr"]
            assert r.stop_loss < r.entry < r.target
            assert r.entry - r.stop_loss >= CFG.min_stop_atr * atr - 1e-6
            assert r.entry - r.stop_loss <= CFG.max_stop_atr * atr + 1e-6
            assert r.risk_reward == pytest.approx(CFG.reward_multiple, rel=1e-5)
            assert r.entry == pytest.approx(r.indicators["close"])
            assert r.evidence


@pytest.mark.parametrize("bar_size", [BarSize.DAY_1, BarSize.MIN_5])
def test_detections_never_use_future_bars(bar_size: BarSize) -> None:
    bars = PROVIDER.get_bars("ECHO", bar_size)
    full = detect_patterns(bars, "ECHO", bar_size)
    assert full, "expected some detections to compare"
    for cut in (len(bars) // 3, len(bars) // 2, len(bars) - 7):
        last_seen = pd.Timestamp(bars.index[cut - 1])
        partial = detect_patterns(bars.iloc[:cut], "ECHO", bar_size)
        expected = [r for r in full if pd.Timestamp(r.detected_at) <= last_seen]
        assert partial == expected


def test_recent_results_and_bars_ago() -> None:
    bars = PROVIDER.get_daily_bars("FOXTROT")
    results = detect_patterns(bars, "FOXTROT", BarSize.DAY_1)
    assert len(results) > 1
    window = bars_ago(results[-1], bars) + 1  # just wide enough to include the last signal
    recent = recent_results(results, bars, window)
    assert results[-1] in recent
    assert all(bars_ago(r, bars) < window for r in recent)
    assert results[0] not in recent
    assert recent_results(results, bars, 0) == []


def test_rsi_entry_filters() -> None:
    bars = PROVIDER.get_daily_bars("ALPHA")
    base = detect_patterns(bars, "ALPHA", BarSize.DAY_1)
    capped = detect_patterns(bars, "ALPHA", BarSize.DAY_1, PatternConfig(max_entry_rsi=60))
    floored = detect_patterns(bars, "ALPHA", BarSize.DAY_1, PatternConfig(min_entry_rsi=60))
    assert capped == [r for r in base if r.indicators.get("rsi", 101) <= 60]
    assert floored == [r for r in base if r.indicators.get("rsi", -1) >= 60]
    with pytest.raises(ValidationError):
        PatternConfig(min_entry_rsi=70, max_entry_rsi=30)
