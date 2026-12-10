# Market data layer

All market data flows through one interface, `MarketDataProvider`
(`src/trading_assistant/data_provider.py`). Indicators, patterns, scoring, risk
and backtesting code receive pandas DataFrames and never import a broker.

Select the provider with `DATA_SOURCE` in `.env`:

| Value       | Provider                | Notes                                            |
|-------------|-------------------------|--------------------------------------------------|
| `synthetic` | `SyntheticDataProvider` | Default. Reproducible fake data, no setup.       |
| `csv`       | `CSVDataProvider`       | Your own files in `CSV_DATA_DIR`.                |
| `ibkr`      | (Stage 2B)              | Reports "not available yet" until implemented.   |

## Canonical bar format

Every provider returns the same shape, enforced by `validate_bars`:

- **Index**: `DatetimeIndex` named `timestamp`, tz-aware, `America/New_York`,
  sorted ascending, unique.
  - Intraday bars are stamped at the bar **start** (`09:30` covers
    `[09:30, 09:35)` for 5-minute bars), the same convention IBKR uses.
  - Daily bars are stamped at midnight of the session date.
- **Columns**: `open`, `high`, `low`, `close`, `volume`, all `float64`.

Supported bar sizes: `1min`, `5min`, `15min`, `30min`, `1d`.

### Cleaning rules

Applied to every provider's output, each logged with a row count:

1. Non-numeric values become missing.
2. Duplicate timestamps: the **last** row wins (treated as a correction).
3. Rows with any missing value are **dropped**. Prices are never forward-filled,
   because invented prices would bias indicators and backtests.
4. Rows with `high < max(open, close)`, `low > min(open, close)`,
   non-positive prices or negative volume are dropped.

## CSV format

One file per symbol and bar size: `<CSV_DATA_DIR>/<SYMBOL>_<bar size>.csv`,
for example `AAPL_1d.csv` and `AAPL_5min.csv`.

```csv
timestamp,open,high,low,close,volume
2026-11-23 09:30:00,557.16,559.94,554.95,556.49,279294
2026-11-23 09:35:00,556.49,557.87,553.45,556.16,293516
```

- Header names are case-insensitive. Extra columns are ignored.
- The time column may be called `timestamp`, `datetime`, `date` or `time`.
- Timestamps **without** a timezone are read as New York time. Timestamps with
  an offset (for example `2026-11-23T14:30:00Z`) are converted. One file must
  not mix timezones.
- Intraday timestamps must mark the bar start.
- Prices should be split-adjusted consistently within a file. The loader cannot
  detect unadjusted splits.

**Watchlist:** if `<CSV_DATA_DIR>/watchlist.csv` exists (one `symbol` column),
it defines the default symbols to scan. Otherwise every symbol with a correctly
named file is used. `WATCHLIST=AAA,BBB` in `.env` overrides both.

Symbols must match `^[A-Z0-9][A-Z0-9.-]{0,9}$` (case-insensitive). This also
prevents path traversal through file names.

`data/sample/` holds synthetic sample files in this format (5 symbols, about
2 years of daily bars and 10 sessions of 5-minute bars).

## Synthetic market model

`SyntheticDataProvider` generates bars deterministically from
`(seed, symbol)`, with a fixed end date (2026-12-04), so results are identical
on every run and every day.

- **Per-symbol parameters:** start price $15–300, annual volatility 20–70%,
  annual drift ~N(5%, 15%), and a typical daily volume between 0.4M and 20M
  shares.
- **Daily returns:** Student-t with 4 degrees of freedom, scaled to the target
  volatility (fat tails), plus overnight gaps.
- **Event days:** about 3% of days have 3–6× volume and an extra ±2σ move, so
  scanners and pattern detectors have something to find.
- **Recent sessions:** the last 20 sessions have 1-minute bars (09:30–15:59)
  with U-shaped intraday volume and volatility. The daily bars for those
  sessions are aggregated from the minutes, so daily and intraday data agree
  exactly. Coarser intraday bars are aggregated from the 1-minute bars.
- **Calendar:** business days only. Exchange holidays and half days are not
  modelled.

It is a toy model for exercising code paths. Results on synthetic data say
**nothing** about real-market performance.

## Scanner (before IBKR)

`scanner.scan_watchlist` runs an **end-of-day** scan over the watchlist using
daily bars. The methodology, including look-ahead protection and why the scan
bar is excluded from its own volume baseline, is in the `scanner.py` module
docstring. Bid-ask spread and time-of-day-adjusted intraday relative volume
need live quotes and arrive with IBKR in Stage 2B.

## Known data limitations

- **Survivorship bias:** a watchlist of symbols that exist today excludes
  delisted names. Backtests on such lists overstate performance.
- **Corporate actions:** the CSV loader trusts the file's split and dividend
  adjustments.
- **No holiday calendar:** synthetic sessions include exchange holidays.
- **CSV data quality:** dropped rows are logged but not reported in the menu.
