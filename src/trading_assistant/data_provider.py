"""Market-data providers behind one interface.

Every module that needs prices reads them through :class:`MarketDataProvider`,
which returns pandas DataFrames in one canonical bar format:

* Index: tz-aware ``DatetimeIndex`` named ``timestamp`` in exchange time
  (``America/New_York``), sorted ascending and unique. Intraday timestamps mark
  the **start** of the bar (the IBKR convention). Daily bars are stamped at
  midnight of the session date.
* Columns: ``open``, ``high``, ``low``, ``close``, ``volume`` (float64).

Providers:

* :class:`SyntheticDataProvider`: reproducible fake bars for tests and demos.
* :class:`CSVDataProvider`: bars from user-supplied CSV files (see ``docs/data.md``).
* IBKR: added in Stage 2B behind the same interface.

:meth:`MarketDataProvider.get_bars` validates and cleans the output of every
provider in one place (:func:`validate_bars`), so downstream code can rely on the
format whatever the source.
"""

from __future__ import annotations

import logging
import zlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from trading_assistant.config import DataSource, Settings
from trading_assistant.symbols import InvalidSymbolError, normalize_symbol

logger = logging.getLogger(__name__)

MARKET_TZ = "America/New_York"
BAR_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close", "volume")
PRICE_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close")
SESSION_MINUTES = 390  # 09:30-16:00 regular trading hours
_TIMESTAMP_ALIASES = ("timestamp", "datetime", "date", "time")

TimeLike = str | date | datetime | pd.Timestamp


# --- Errors -------------------------------------------------------------------


class DataError(Exception):
    """Base class for market-data errors."""


class DataUnavailableError(DataError):
    """The requested symbol, bar size or date range has no data."""


class DataValidationError(DataError):
    """Source data is malformed and cannot be used."""


class DataSourceUnavailableError(DataError):
    """The configured data source cannot be used (for example IBKR before Stage 2B)."""


# --- Bar sizes ----------------------------------------------------------------


class BarSize(StrEnum):
    """Supported bar sizes. Values are also used in CSV file names."""

    MIN_1 = "1min"
    MIN_5 = "5min"
    MIN_15 = "15min"
    MIN_30 = "30min"
    DAY_1 = "1d"

    @property
    def is_intraday(self) -> bool:
        """True for every bar size shorter than one day."""
        return self is not BarSize.DAY_1


# --- Validation and aggregation ----------------------------------------------


def to_market_timestamp(value: TimeLike) -> pd.Timestamp:
    """Convert a time-like value to a tz-aware timestamp in exchange time.

    Naive values are interpreted as exchange (New York) time.
    """
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.tz_localize(MARKET_TZ)
    return ts.tz_convert(MARKET_TZ)


def validate_bars(bars: pd.DataFrame, source: str = "data") -> pd.DataFrame:
    """Return a cleaned copy of ``bars`` in the canonical format.

    Cleaning steps, each logged with the number of affected rows:

    1. Require a ``DatetimeIndex`` and all of :data:`BAR_COLUMNS`.
    2. Coerce columns to float64; unparseable values become missing.
    3. Convert the index to exchange time and sort it.
    4. Drop duplicate timestamps, keeping the last occurrence (a later row is
       treated as a correction of an earlier one).
    5. Drop rows with any missing value. No forward-filling: inventing prices
       would bias indicators and backtests.
    6. Drop rows that violate OHLC consistency (``low <= open, close <= high``),
       have non-positive prices or negative volume.

    Raises:
        DataValidationError: If the structure is wrong (missing columns, bad index).
    """
    if not isinstance(bars.index, pd.DatetimeIndex):
        raise DataValidationError(f"{source}: index must be a DatetimeIndex")
    missing = [col for col in BAR_COLUMNS if col not in bars.columns]
    if missing:
        raise DataValidationError(f"{source}: missing columns {missing}")

    clean: pd.DataFrame = bars.loc[:, list(BAR_COLUMNS)].apply(pd.to_numeric, errors="coerce")
    clean = clean.astype("float64")
    index = clean.index
    if not isinstance(index, pd.DatetimeIndex):  # pragma: no cover - checked above
        raise DataValidationError(f"{source}: index must be a DatetimeIndex")
    clean.index = index.tz_localize(MARKET_TZ) if index.tz is None else index.tz_convert(MARKET_TZ)
    clean.index.name = "timestamp"
    clean = clean.sort_index(kind="stable")

    duplicated = clean.index.duplicated(keep="last")
    if duplicated.any():
        logger.warning("bars_duplicates_dropped source=%s rows=%d", source, duplicated.sum())
        clean = clean.loc[~duplicated]

    has_missing = clean.isna().any(axis=1)
    if has_missing.any():
        logger.warning("bars_missing_dropped source=%s rows=%d", source, has_missing.sum())
        clean = clean.loc[~has_missing]

    body_high = clean[["open", "close"]].max(axis=1)
    body_low = clean[["open", "close"]].min(axis=1)
    invalid = (
        (clean["high"] < body_high)
        | (clean["low"] > body_low)
        | (clean[list(PRICE_COLUMNS)] <= 0).any(axis=1)
        | (clean["volume"] < 0)
    )
    if invalid.any():
        logger.warning("bars_invalid_dropped source=%s rows=%d", source, invalid.sum())
        clean = clean.loc[~invalid]

    return clean


_AGGREGATION = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}


def aggregate_bars(bars: pd.DataFrame, bar_size: BarSize) -> pd.DataFrame:
    """Aggregate finer intraday bars into ``bar_size`` bars.

    Intraday bins are left-labelled and left-closed (``[09:30, 09:35)`` is the
    09:30 bar). Daily bars group by session date. Empty bins (outside the
    session) are dropped, never filled.
    """
    if bar_size is BarSize.DAY_1:
        index = bars.index
        if not isinstance(index, pd.DatetimeIndex):
            raise DataValidationError("aggregate_bars requires a DatetimeIndex")
        grouped = bars.groupby(index.normalize()).agg(_AGGREGATION)
    else:
        grouped = bars.resample(bar_size.value, label="left", closed="left").agg(_AGGREGATION)
    grouped = grouped.dropna(subset=["open"])
    grouped.index.name = "timestamp"
    return grouped


# --- Provider interface -------------------------------------------------------


class MarketDataProvider(ABC):
    """Interface for every source of historical bars."""

    #: Short name used in logs and messages.
    name: str = "provider"

    @abstractmethod
    def list_symbols(self) -> list[str]:
        """Return the symbols this provider can serve (the default watchlist)."""

    @abstractmethod
    def _load_bars(self, symbol: str, bar_size: BarSize) -> pd.DataFrame:
        """Return raw bars for a normalized symbol. Validation happens in get_bars."""

    def get_bars(
        self,
        symbol: str,
        bar_size: BarSize,
        start: TimeLike | None = None,
        end: TimeLike | None = None,
    ) -> pd.DataFrame:
        """Return validated bars for ``symbol``, optionally limited to ``[start, end]``.

        Both bounds are inclusive. Naive bounds are interpreted as exchange time.

        Raises:
            DataUnavailableError: Unknown symbol, or no bars in the requested range.
            DataValidationError: The source data is malformed.
        """
        try:
            normalized = normalize_symbol(symbol)
        except InvalidSymbolError as exc:
            raise DataUnavailableError(str(exc)) from None
        bars = validate_bars(
            self._load_bars(normalized, bar_size), source=f"{self.name}:{normalized}"
        )
        if start is not None:
            bars = bars[bars.index >= to_market_timestamp(start)]
        if end is not None:
            bars = bars[bars.index <= to_market_timestamp(end)]
        if bars.empty:
            raise DataUnavailableError(
                f"no {bar_size.value} bars for {normalized} in the requested range"
            )
        return bars

    def get_daily_bars(
        self, symbol: str, start: TimeLike | None = None, end: TimeLike | None = None
    ) -> pd.DataFrame:
        """Shortcut for ``get_bars(symbol, BarSize.DAY_1, start, end)``."""
        return self.get_bars(symbol, BarSize.DAY_1, start, end)

    def get_intraday_bars(
        self,
        symbol: str,
        bar_size: BarSize = BarSize.MIN_5,
        start: TimeLike | None = None,
        end: TimeLike | None = None,
    ) -> pd.DataFrame:
        """Return intraday bars; rejects the daily bar size."""
        if not bar_size.is_intraday:
            raise ValueError("get_intraday_bars requires an intraday bar size")
        return self.get_bars(symbol, bar_size, start, end)


# --- Synthetic provider -------------------------------------------------------

DEFAULT_SYNTHETIC_SYMBOLS: tuple[str, ...] = (
    "ALPHA",
    "BRAVO",
    "CHARLIE",
    "DELTA",
    "ECHO",
    "FOXTROT",
    "GOLF",
    "HOTEL",
)


@dataclass(frozen=True)
class SyntheticConfig:
    """Parameters of the synthetic market.

    ``end_date`` is fixed (not "today") so the same seed always gives the same
    bars, on any day. The last ``intraday_sessions`` business days have 1-minute
    bars; their daily bars are aggregated from those minutes, so daily and
    intraday data agree exactly.
    """

    seed: int = 42
    end_date: date = date(2026, 12, 4)
    daily_history_days: int = 504
    intraday_sessions: int = 20
    symbols: tuple[str, ...] = DEFAULT_SYNTHETIC_SYMBOLS


@dataclass(frozen=True)
class _SymbolBars:
    daily: pd.DataFrame
    minute: pd.DataFrame


def _intraday_volume_profile() -> np.ndarray:
    """U-shaped share of daily volume per minute: heavy at the open and close."""
    x = np.linspace(-1.0, 1.0, SESSION_MINUTES)
    weights = 1.0 + 2.5 * x**2
    weights[:15] *= 1.8  # opening auction rush
    weights[-10:] *= 1.6  # closing imbalance
    result: np.ndarray = weights / weights.sum()
    return result


def _generate_symbol(symbol: str, config: SyntheticConfig) -> _SymbolBars:
    """Generate reproducible daily and 1-minute bars for one symbol.

    Model: daily log-returns follow a Student-t (df=4, fat tails) scaled to a
    per-symbol annual volatility, with a per-symbol drift. About 3% of days are
    "event" days with higher volume (3-6x) and a larger directional move, which
    gives pattern detectors and the scanner something to find. It is a toy
    model for testing code paths, not a realistic market simulation.
    """
    rng = np.random.default_rng([config.seed, zlib.crc32(symbol.encode())])
    total_days = config.daily_history_days + config.intraday_sessions
    sessions = pd.bdate_range(end=config.end_date, periods=total_days, tz=MARKET_TZ)

    start_price = rng.uniform(15.0, 300.0)
    annual_vol = rng.uniform(0.20, 0.70)
    annual_drift = rng.normal(0.05, 0.15)
    base_volume = float(np.exp(rng.uniform(np.log(4e5), np.log(2e7))))
    daily_vol = annual_vol / np.sqrt(252)
    drift = annual_drift / 252 - 0.5 * daily_vol**2

    t_scale = np.sqrt(2.0)  # a Student-t with df=4 has variance 2
    shocks = rng.standard_t(4, size=total_days) / t_scale
    events = rng.random(total_days) < 0.03
    event_push = np.where(events, rng.choice([-1.0, 1.0], total_days) * 2.0 * daily_vol, 0.0)
    gaps = rng.normal(0.0, 0.3 * daily_vol, total_days)
    session_returns = drift + daily_vol * shocks + event_push - gaps
    volume_mult = np.exp(rng.normal(0.0, 0.3, total_days)) * np.where(
        events, rng.uniform(3.0, 6.0, total_days), 1.0
    )

    n_hist = config.daily_history_days
    opens = np.empty(n_hist)
    closes = np.empty(n_hist)
    prev_close = start_price
    for i in range(n_hist):
        opens[i] = prev_close * np.exp(gaps[i])
        closes[i] = opens[i] * np.exp(session_returns[i])
        prev_close = closes[i]
    wick_up = np.exp(np.abs(rng.normal(0.0, 0.5 * daily_vol, n_hist)))
    wick_down = np.exp(-np.abs(rng.normal(0.0, 0.5 * daily_vol, n_hist)))
    hist = pd.DataFrame(
        {
            "open": opens,
            "high": np.maximum(opens, closes) * wick_up,
            "low": np.minimum(opens, closes) * wick_down,
            "close": closes,
            "volume": np.round(base_volume * volume_mult[:n_hist]),
        },
        index=sessions[:n_hist],
    )

    # Intraday sessions: 1-minute random walk whose session return matches the
    # daily model, with a U-shaped volatility and volume profile.
    profile = _intraday_volume_profile()
    # Per-minute variances sum to the daily variance (profile sums to 1).
    minute_vol = daily_vol * np.sqrt(profile)
    offsets = pd.to_timedelta(np.arange(SESSION_MINUTES), unit="min") + pd.Timedelta(
        hours=9, minutes=30
    )
    minute_frames = []
    for j in range(config.intraday_sessions):
        day = n_hist + j
        session_open = prev_close * np.exp(gaps[day])
        steps = minute_vol * rng.standard_t(4, size=SESSION_MINUTES) / t_scale
        steps += (session_returns[day] - steps.sum()) / SESSION_MINUTES
        path = session_open * np.exp(np.cumsum(steps))
        m_open = np.concatenate(([session_open], path[:-1]))
        m_close = path
        noise_up = np.exp(np.abs(rng.normal(0.0, 0.4, SESSION_MINUTES)) * minute_vol)
        noise_down = np.exp(-np.abs(rng.normal(0.0, 0.4, SESSION_MINUTES)) * minute_vol)
        session_volume = base_volume * volume_mult[day]
        m_volume = np.round(
            session_volume * profile * np.exp(rng.normal(0.0, 0.25, SESSION_MINUTES))
        )
        minute_frames.append(
            pd.DataFrame(
                {
                    "open": m_open,
                    "high": np.maximum(m_open, m_close) * noise_up,
                    "low": np.minimum(m_open, m_close) * noise_down,
                    "close": m_close,
                    "volume": m_volume,
                },
                index=sessions[day] + offsets,
            )
        )
        prev_close = float(path[-1])

    minute = pd.concat(minute_frames).round({col: 2 for col in PRICE_COLUMNS})
    # Rounding to cents can make a wick equal the body but never cross it, since
    # rounding preserves order; re-assert the invariant anyway.
    minute["high"] = minute[["open", "high", "close"]].max(axis=1)
    minute["low"] = minute[["open", "low", "close"]].min(axis=1)
    minute.index.name = "timestamp"

    hist = hist.round({col: 2 for col in PRICE_COLUMNS})
    hist["high"] = hist[["open", "high", "close"]].max(axis=1)
    hist["low"] = hist[["open", "low", "close"]].min(axis=1)
    daily = pd.concat([hist, aggregate_bars(minute, BarSize.DAY_1)])
    daily.index.name = "timestamp"
    return _SymbolBars(daily=daily, minute=minute)


class SyntheticDataProvider(MarketDataProvider):
    """Reproducible fake market data. Same seed and config, same bars, every time."""

    name = "synthetic"

    def __init__(self, config: SyntheticConfig | None = None) -> None:
        self.config = config or SyntheticConfig()
        self._cache = lru_cache(maxsize=64)(self._generate)

    def _generate(self, symbol: str) -> _SymbolBars:
        return _generate_symbol(symbol, self.config)

    def list_symbols(self) -> list[str]:
        return list(self.config.symbols)

    def _load_bars(self, symbol: str, bar_size: BarSize) -> pd.DataFrame:
        # Any valid symbol works (its seed comes from the name), so an explicit
        # watchlist can include symbols outside the default list.
        bars = self._cache(symbol)
        if bar_size is BarSize.DAY_1:
            return bars.daily.copy()
        if bar_size is BarSize.MIN_1:
            return bars.minute.copy()
        return aggregate_bars(bars.minute, bar_size)


# --- CSV provider -------------------------------------------------------------


class CSVDataProvider(MarketDataProvider):
    """Bars loaded from CSV files in one directory.

    File layout: ``<directory>/<SYMBOL>_<bar size>.csv``, for example
    ``AAPL_1d.csv`` or ``AAPL_5min.csv`` (bar sizes: ``1min``, ``5min``,
    ``15min``, ``30min``, ``1d``).

    Columns (header names are case-insensitive, extra columns are ignored):
    ``timestamp`` (aliases: ``datetime``, ``date``, ``time``), ``open``,
    ``high``, ``low``, ``close``, ``volume``. Timestamps without a timezone are
    read as New York time; intraday timestamps mark the bar start.

    The watchlist is ``<directory>/watchlist.csv`` with a ``symbol`` column if
    present, otherwise every symbol that has a file in the directory.
    """

    name = "csv"

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self._cache: dict[tuple[str, BarSize], pd.DataFrame] = {}

    def list_symbols(self) -> list[str]:
        if not self.directory.is_dir():
            raise DataSourceUnavailableError(
                f"CSV data directory {self.directory} does not exist; "
                "set CSV_DATA_DIR in .env (see docs/data.md)"
            )
        watchlist = self.directory / "watchlist.csv"
        if watchlist.is_file():
            frame = pd.read_csv(watchlist)
            frame.columns = [str(col).strip().lower() for col in frame.columns]
            if "symbol" not in frame.columns:
                raise DataValidationError(f"{watchlist.name}: missing 'symbol' column")
            symbols = [str(s) for s in frame["symbol"].dropna()]
        else:
            valid_sizes = {size.value for size in BarSize}
            stems = [path.stem.rsplit("_", 1) for path in self.directory.glob("*_*.csv")]
            symbols = sorted({stem[0] for stem in stems if stem[1] in valid_sizes})
        result: dict[str, None] = {}
        for symbol in symbols:
            try:
                result.setdefault(normalize_symbol(symbol), None)
            except InvalidSymbolError:
                logger.warning("csv_watchlist_symbol_skipped reason=invalid")
        return list(result)

    def path_for(self, symbol: str, bar_size: BarSize) -> Path:
        """Return the expected CSV path for a normalized symbol."""
        return self.directory / f"{symbol}_{bar_size.value}.csv"

    def _load_bars(self, symbol: str, bar_size: BarSize) -> pd.DataFrame:
        key = (symbol, bar_size)
        if key not in self._cache:
            self._cache[key] = self._read(self.path_for(symbol, bar_size))
        return self._cache[key].copy()

    @staticmethod
    def _read(path: Path) -> pd.DataFrame:
        if not path.is_file():
            raise DataUnavailableError(f"no CSV file {path.name} in {path.parent}")
        try:
            frame = pd.read_csv(path)
        except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as exc:
            raise DataValidationError(f"{path.name}: unreadable CSV ({exc})") from None
        frame.columns = [str(col).strip().lower() for col in frame.columns]
        time_col = next((c for c in _TIMESTAMP_ALIASES if c in frame.columns), None)
        if time_col is None:
            raise DataValidationError(f"{path.name}: missing timestamp column")
        try:
            parsed = pd.to_datetime(frame[time_col], format="mixed")
        except (ValueError, TypeError) as exc:
            # Also raised by pandas for mixed timezones within one column.
            raise DataValidationError(f"{path.name}: unparseable timestamps ({exc})") from None
        frame.index = pd.DatetimeIndex(parsed)
        return frame.drop(columns=[time_col])


# --- Factory ------------------------------------------------------------------


def create_provider(settings: Settings) -> MarketDataProvider:
    """Build the provider selected by ``DATA_SOURCE``.

    Raises:
        DataSourceUnavailableError: For ``ibkr`` until Stage 2B is implemented.
    """
    if settings.data_source is DataSource.SYNTHETIC:
        return SyntheticDataProvider(SyntheticConfig(seed=settings.synthetic_seed))
    if settings.data_source is DataSource.CSV:
        return CSVDataProvider(settings.csv_data_dir)
    raise DataSourceUnavailableError(
        "The IBKR data source is not available yet (it arrives in Stage 2B). "
        "Set DATA_SOURCE=synthetic or DATA_SOURCE=csv in .env."
    )
