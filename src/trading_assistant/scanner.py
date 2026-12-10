"""Watchlist-based scanning for day-trading candidates.

Before IBKR is connected (Stage 2B) the scanner works on a watchlist: for each
symbol it reads daily bars from the configured :class:`MarketDataProvider`,
computes simple liquidity and activity metrics, applies filters, and ranks the
survivors. Passing the scan only makes a symbol a *candidate* for further
analysis. It says nothing about tradability or expected profit.

Methodology (end-of-day scan):

* ``as_of`` selects the most recent **completed** daily bar on or before that
  date. Bars after ``as_of`` are discarded before any calculation, so the scan
  never uses future data.
* ``pct_change``: close of the scan bar vs the previous close, in percent.
* ``avg_volume`` / ``avg_dollar_volume``: means over the ``lookback_days`` bars
  **before** the scan bar. The scan bar is excluded so that a volume spike
  doesn't inflate its own baseline.
* ``relative_volume``: scan-bar volume divided by ``avg_volume``.

All metrics come from :mod:`trading_assistant.indicators`, the single
implementation of each formula.

Ranking: relative volume (descending), then absolute percentage change
(descending), then symbol, so the order is deterministic.

Not yet covered (needs live quotes, Stage 2B): bid-ask spread, and intraday
relative volume adjusted for time of day.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_assistant.data_provider import (
    DataError,
    MarketDataProvider,
    TimeLike,
    to_market_timestamp,
)
from trading_assistant.indicators import average_volume, pct_change, relative_volume
from trading_assistant.symbols import InvalidSymbolError, normalize_symbol

logger = logging.getLogger(__name__)


class ScanCriteria(BaseModel):
    """Filters a symbol must pass to become a candidate. All bounds inclusive."""

    model_config = ConfigDict(frozen=True)

    min_price: float = Field(default=5.0, ge=0)
    max_price: float = Field(default=1_000.0, gt=0)
    min_avg_volume: float = Field(default=500_000, ge=0)
    min_avg_dollar_volume: float = Field(default=5_000_000, ge=0)
    min_relative_volume: float = Field(default=1.0, ge=0)
    min_abs_pct_change: float = Field(default=0.0, ge=0)
    lookback_days: int = Field(default=20, ge=5, le=250)

    @model_validator(mode="after")
    def _price_range_valid(self) -> ScanCriteria:
        if self.min_price > self.max_price:
            raise ValueError("min_price must not exceed max_price")
        return self


class ScanMetrics(BaseModel):
    """Metrics for one symbol and the filter outcome."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    bar_date: date
    close: float
    prev_close: float
    pct_change: float
    volume: float
    avg_volume: float
    relative_volume: float
    avg_dollar_volume: float
    rejection_reasons: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        """True when no filter rejected the symbol."""
        return not self.rejection_reasons


class ScanResult(BaseModel):
    """Outcome of a scan: ranked candidates, rejected symbols, and data errors."""

    model_config = ConfigDict(frozen=True)

    provider: str
    as_of: date | None
    criteria: ScanCriteria
    candidates: tuple[ScanMetrics, ...]
    rejected: tuple[ScanMetrics, ...]
    errors: dict[str, str]


def compute_scan_metrics(symbol: str, daily_bars: pd.DataFrame, lookback_days: int) -> ScanMetrics:
    """Compute scan metrics from daily bars, using the **last** bar as the scan bar.

    The caller is responsible for truncating ``daily_bars`` at the scan date.

    Raises:
        DataError: If there are fewer than ``lookback_days + 1`` bars, or the
            baseline volume is zero.
    """
    needed = lookback_days + 1
    if len(daily_bars) < needed:
        raise DataError(f"need {needed} daily bars, have {len(daily_bars)}")
    window = daily_bars.iloc[-needed:]
    close = window["close"]
    volume = window["volume"]

    avg_volume = float(average_volume(volume, lookback_days).iloc[-1])
    if not avg_volume > 0:
        raise DataError("zero average volume in lookback window")
    timestamp = pd.Timestamp(window.index[-1])
    return ScanMetrics(
        symbol=symbol,
        bar_date=timestamp.date(),
        close=float(close.iloc[-1]),
        prev_close=float(close.iloc[-2]),
        pct_change=float(pct_change(close).iloc[-1]),
        volume=float(volume.iloc[-1]),
        avg_volume=avg_volume,
        relative_volume=float(relative_volume(volume, lookback_days).iloc[-1]),
        avg_dollar_volume=float(average_volume(close * volume, lookback_days).iloc[-1]),
    )


def apply_filters(metrics: ScanMetrics, criteria: ScanCriteria) -> ScanMetrics:
    """Return ``metrics`` with the reasons it fails ``criteria`` (empty if it passes)."""
    reasons = []
    if metrics.close < criteria.min_price:
        reasons.append(f"price {metrics.close:.2f} < {criteria.min_price:g}")
    if metrics.close > criteria.max_price:
        reasons.append(f"price {metrics.close:.2f} > {criteria.max_price:g}")
    if metrics.avg_volume < criteria.min_avg_volume:
        reasons.append(f"avg volume {metrics.avg_volume:,.0f} < {criteria.min_avg_volume:,.0f}")
    if metrics.avg_dollar_volume < criteria.min_avg_dollar_volume:
        reasons.append(
            f"avg $ volume {metrics.avg_dollar_volume:,.0f} < {criteria.min_avg_dollar_volume:,.0f}"
        )
    if metrics.relative_volume < criteria.min_relative_volume:
        reasons.append(
            f"rel volume {metrics.relative_volume:.2f} < {criteria.min_relative_volume:g}"
        )
    if abs(metrics.pct_change) < criteria.min_abs_pct_change:
        reasons.append(
            f"|change| {abs(metrics.pct_change):.2f}% < {criteria.min_abs_pct_change:g}%"
        )
    return metrics.model_copy(update={"rejection_reasons": tuple(reasons)})


def _rank_key(metrics: ScanMetrics) -> tuple[float, float, str]:
    return (-metrics.relative_volume, -abs(metrics.pct_change), metrics.symbol)


def scan_watchlist(
    provider: MarketDataProvider,
    symbols: Iterable[str],
    criteria: ScanCriteria | None = None,
    as_of: TimeLike | None = None,
) -> ScanResult:
    """Scan ``symbols`` and return ranked candidates.

    A symbol with missing or malformed data is recorded in ``errors`` and the
    scan continues; one bad file never aborts the whole scan.

    Args:
        provider: Source of daily bars.
        symbols: Watchlist to scan.
        criteria: Filters; defaults to :class:`ScanCriteria()`.
        as_of: Scan date. Only bars on or before this date are used. ``None``
            uses each symbol's latest available bar.
    """
    criteria = criteria or ScanCriteria()
    end = None
    if as_of is not None:
        # Include the whole as_of session; daily bars are stamped at midnight.
        end = to_market_timestamp(as_of).normalize()
    candidates: list[ScanMetrics] = []
    rejected: list[ScanMetrics] = []
    errors: dict[str, str] = {}

    for raw_symbol in symbols:
        try:
            symbol = normalize_symbol(raw_symbol)
        except InvalidSymbolError as exc:
            errors[raw_symbol] = str(exc)
            continue
        try:
            bars = provider.get_daily_bars(symbol, end=end)
            metrics = apply_filters(
                compute_scan_metrics(symbol, bars, criteria.lookback_days), criteria
            )
        except DataError as exc:
            logger.warning("scan_symbol_skipped symbol=%s reason=%s", symbol, exc)
            errors[symbol] = str(exc)
            continue
        (candidates if metrics.passed else rejected).append(metrics)

    candidates.sort(key=_rank_key)
    rejected.sort(key=_rank_key)
    logger.info(
        "scan_complete provider=%s symbols=%d candidates=%d rejected=%d errors=%d",
        provider.name,
        len(candidates) + len(rejected) + len(errors),
        len(candidates),
        len(rejected),
        len(errors),
    )
    return ScanResult(
        provider=provider.name,
        as_of=end.date() if end is not None else None,
        criteria=criteria,
        candidates=tuple(candidates),
        rejected=tuple(rejected),
        errors=errors,
    )
