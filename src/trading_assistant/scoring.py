"""Transparent quantitative scoring and ranking of detected setups.

Each candidate (a :class:`PatternResult` plus market context) is scored on ten
components. Each component:

1. takes a documented raw input (for example relative volume = 2.4x),
2. maps it to a 0-100 sub-score with a piecewise-linear curve (``CURVES``:
   ``np.interp`` between the listed points, flat beyond the ends), and
3. carries a configurable weight.

The total is the weighted mean over the **available** components. A component
whose input does not exist (no VWAP on daily bars, no bid-ask spread before
IBKR, fewer than 30 backtest trades) is marked unavailable and excluded,
and the remaining weights are renormalized. Missing data is never replaced by
a guessed value, and every component, available or not, is kept so the ranking
can be audited.

The score is an **ordering heuristic**, not a probability of success, and the
curves are judgement-based defaults, not fitted parameters. Python computes and
ranks; Claude only explains the results (Stage 5).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_assistant.patterns import PatternResult

#: (raw value, score) points per component. Values between points are linearly
#: interpolated; values beyond the ends take the end score.
CURVES: dict[str, tuple[tuple[float, float], ...]] = {
    # Relative volume (x normal): 1x is ordinary, 3x is strong participation.
    "relative_volume": ((1.0, 0.0), (2.0, 60.0), (3.0, 100.0)),
    # Mean of (SMA20 - SMA50) / ATR and (close - SMA50) / ATR.
    "trend_strength": ((-1.0, 0.0), (0.0, 40.0), (2.0, 100.0)),
    # RSI: rewards 55-70 for long setups, penalizes weakness and overextension.
    "momentum": (
        (30.0, 0.0),
        (50.0, 40.0),
        (60.0, 90.0),
        (70.0, 100.0),
        (80.0, 60.0),
        (90.0, 20.0),
    ),
    # Annualized historical volatility (decimal): too quiet or too wild scores low.
    "volatility": (
        (0.10, 0.0),
        (0.25, 80.0),
        (0.35, 100.0),
        (0.80, 100.0),
        (1.20, 40.0),
        (2.00, 0.0),
    ),
    # (close - VWAP) / ATR: just above VWAP is best; extended or below is worse.
    "vwap_distance": ((-1.0, 0.0), (0.0, 70.0), (0.25, 100.0), (1.0, 100.0), (3.0, 0.0)),
    # Room to the nearest overhead level, in ATR.
    "support_resistance": ((0.0, 0.0), (1.0, 40.0), (3.0, 100.0)),
    # Effective reward/risk (target capped at overhead resistance).
    "risk_reward": ((0.5, 0.0), (1.0, 30.0), (2.0, 100.0)),
    # log10 of average daily dollar volume: $1M -> 0, $100M -> 100.
    "liquidity": ((6.0, 0.0), (7.0, 50.0), (8.0, 100.0)),
    # Bid-ask spread as % of price.
    "spread": ((0.02, 100.0), (0.10, 70.0), (0.50, 0.0)),
    # Backtest expectancy in R per trade.
    "historical_performance": ((-0.25, 0.0), (0.0, 40.0), (0.25, 80.0), (0.5, 100.0)),
}


class ScoringWeights(BaseModel):
    """Relative component weights. They need not sum to 1; they are normalized."""

    model_config = ConfigDict(frozen=True)

    relative_volume: float = Field(default=0.15, ge=0)
    trend_strength: float = Field(default=0.15, ge=0)
    momentum: float = Field(default=0.10, ge=0)
    volatility: float = Field(default=0.05, ge=0)
    vwap_distance: float = Field(default=0.10, ge=0)
    support_resistance: float = Field(default=0.10, ge=0)
    risk_reward: float = Field(default=0.15, ge=0)
    liquidity: float = Field(default=0.10, ge=0)
    spread: float = Field(default=0.05, ge=0)
    historical_performance: float = Field(default=0.05, ge=0)

    @model_validator(mode="after")
    def _some_weight(self) -> ScoringWeights:
        if sum(self.model_dump().values()) <= 0:
            raise ValueError("at least one weight must be positive")
        return self


class ScoringConfig(BaseModel):
    """Scoring parameters."""

    model_config = ConfigDict(frozen=True)

    weights: ScoringWeights = ScoringWeights()
    #: Backtest results with fewer trades are treated as unavailable.
    min_backtest_trades: int = Field(default=30, ge=1)


class HistoricalPerformance(BaseModel):
    """Backtest summary for the pattern/timeframe (from ``candidates.strategy_history``)."""

    model_config = ConfigDict(frozen=True)

    trades: int = Field(ge=0)
    expectancy_r: float
    win_rate: float = Field(ge=0, le=1)


class ScoringInput(BaseModel):
    """Everything the scorer needs about one setup."""

    model_config = ConfigDict(frozen=True)

    pattern: PatternResult
    avg_dollar_volume: float | None = Field(default=None, ge=0)
    spread_pct: float | None = Field(default=None, ge=0)
    historical: HistoricalPerformance | None = None


class ScoreComponent(BaseModel):
    """One audited component of a score."""

    model_config = ConfigDict(frozen=True)

    name: str
    available: bool
    raw_value: float | None
    score: float | None = Field(default=None, ge=0, le=100)
    weight: float
    explanation: str


class ScoredCandidate(BaseModel):
    """A setup with its total score and every component."""

    model_config = ConfigDict(frozen=True)

    pattern: PatternResult
    total_score: float = Field(ge=0, le=100)
    components: tuple[ScoreComponent, ...]
    effective_risk_reward: float
    rank: int | None = None

    @property
    def symbol(self) -> str:
        """Ticker of the underlying setup."""
        return self.pattern.symbol

    def component(self, name: str) -> ScoreComponent:
        """Return a component by name."""
        for comp in self.components:
            if comp.name == name:
                return comp
        raise KeyError(name)


def curve_score(name: str, value: float) -> float:
    """Map a raw value to 0-100 with the named piecewise-linear curve."""
    points = CURVES[name]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return float(np.interp(value, xs, ys))


def _get(values: dict[str, float], key: str) -> float | None:
    value = values.get(key)
    return value if value is not None and math.isfinite(value) else None


def overhead_level(pattern: PatternResult) -> float | None:
    """Nearest resistance or confirmed swing high strictly above entry, if any."""
    levels = [
        v
        for v in (_get(pattern.indicators, "resistance"), _get(pattern.indicators, "swing_high"))
        if v is not None and v > pattern.entry
    ]
    return min(levels) if levels else None


def effective_risk_reward(pattern: PatternResult) -> float:
    """Reward/risk with the target capped at the nearest overhead level.

    A 2R target is worth less if resistance sits at 0.5R: price must first get
    through that level. Using the capped target is the conservative choice.
    """
    level = overhead_level(pattern)
    reward_to = min(pattern.target, level) if level is not None else pattern.target
    return (reward_to - pattern.entry) / pattern.risk_per_share


def _component(name: str, raw: float | None, weight: float, explanation: str) -> ScoreComponent:
    if raw is None:
        return ScoreComponent(
            name=name, available=False, raw_value=None, weight=weight, explanation=explanation
        )
    return ScoreComponent(
        name=name,
        available=True,
        raw_value=round(raw, 6),
        score=round(curve_score(name, raw), 4),
        weight=weight,
        explanation=explanation,
    )


def score_candidate(item: ScoringInput, config: ScoringConfig | None = None) -> ScoredCandidate:
    """Score one setup. See the module docstring and ``docs/patterns_and_scoring.md``."""
    cfg = config or ScoringConfig()
    w = cfg.weights
    p = item.pattern
    ind = p.indicators
    close = _get(ind, "close") or p.entry
    atr = _get(ind, "atr")

    rvol = _get(ind, "relative_volume")

    trend: float | None = None
    sma20, sma50 = _get(ind, "sma_20"), _get(ind, "sma_50")
    if atr and sma20 is not None and sma50 is not None:
        trend = ((sma20 - sma50) / atr + (close - sma50) / atr) / 2.0

    vwap_dist: float | None = None
    vwap = _get(ind, "vwap")
    if atr and vwap is not None:
        vwap_dist = (close - vwap) / atr

    room: float | None = None
    room_note = (
        "no resistance or swing high above entry within the lookback; "
        "treated as 3 ATR of room (full score)"
    )
    level = overhead_level(p)
    if atr:
        if level is None:
            room = 3.0
        else:
            room = (level - p.entry) / atr
            room_note = f"nearest overhead level {level:.2f} is {room:.2f} ATR above entry"

    rr = effective_risk_reward(p)
    liquidity = (
        math.log10(item.avg_dollar_volume)
        if item.avg_dollar_volume is not None and item.avg_dollar_volume > 0
        else None
    )
    hist = item.historical
    hist_value = (
        hist.expectancy_r if hist is not None and hist.trades >= cfg.min_backtest_trades else None
    )

    components = (
        _component(
            "relative_volume",
            rvol,
            w.relative_volume,
            "volume vs normal (time-of-day adjusted for intraday bars)",
        ),
        _component(
            "trend_strength",
            trend,
            w.trend_strength,
            "mean of (SMA20 - SMA50)/ATR and (close - SMA50)/ATR",
        ),
        _component(
            "momentum",
            _get(ind, "rsi"),
            w.momentum,
            "RSI 14; best 60-70, penalized when weak or overextended",
        ),
        _component(
            "volatility",
            _get(ind, "hist_vol"),
            w.volatility,
            "annualized historical volatility; moderate is preferred",
        ),
        _component(
            "vwap_distance",
            vwap_dist,
            w.vwap_distance,
            "(close - session VWAP)/ATR"
            if vwap is not None
            else "unavailable: VWAP applies to intraday bars only",
        ),
        _component("support_resistance", room, w.support_resistance, room_note),
        _component(
            "risk_reward",
            rr,
            w.risk_reward,
            f"reward/risk with target capped at overhead resistance ({rr:.2f})",
        ),
        _component(
            "liquidity",
            liquidity,
            w.liquidity,
            "log10 of average daily dollar volume"
            if liquidity is not None
            else "unavailable: no average dollar volume supplied",
        ),
        _component(
            "spread",
            item.spread_pct,
            w.spread,
            "bid-ask spread as % of price"
            if item.spread_pct is not None
            else "unavailable: needs live quotes (IBKR, Stage 2B)",
        ),
        _component(
            "historical_performance",
            hist_value,
            w.historical_performance,
            f"backtest expectancy in R over {hist.trades} trades (past data, not a forecast)"
            if hist_value is not None and hist is not None
            else f"unavailable: needs a backtest with >= {cfg.min_backtest_trades} trades",
        ),
    )

    used = [c for c in components if c.available and c.weight > 0 and c.score is not None]
    weight_sum = sum(c.weight for c in used)
    total = sum(c.weight * (c.score or 0.0) for c in used) / weight_sum if weight_sum else 0.0
    return ScoredCandidate(
        pattern=p,
        total_score=round(total, 4),
        components=components,
        effective_risk_reward=round(rr, 6),
    )


def rank_candidates(
    items: Sequence[ScoringInput], config: ScoringConfig | None = None
) -> list[ScoredCandidate]:
    """Score and rank setups: total score desc, then effective R/R desc, then symbol."""
    scored = [score_candidate(item, config) for item in items]
    scored.sort(
        key=lambda c: (-c.total_score, -c.effective_risk_reward, c.symbol, c.pattern.pattern.value)
    )
    return [c.model_copy(update={"rank": i}) for i, c in enumerate(scored, start=1)]
