# Market data layer

All market data flows through one interface, `MarketDataProvider`
(`src/trading_assistant/data_provider.py`). Indicators, patterns, scoring, risk
and backtesting code receive pandas DataFrames and never import a broker.

Select the provider with `DATA_SOURCE` in `.env`:

| Value       | Provider                | Notes                                            |
|-------------|-------------------------|--------------------------------------------------|
| `synthetic` | `SyntheticDataProvider` | Default. Reproducible fake data, no setup.       |
| `csv`       | `CSVDataProvider`       | Your own files in `CSV_DATA_DIR`.                |

## Canonical bar format

Every provider returns the same shape, enforced by `validate_bars`:

- **Index**: `DatetimeIndex` named `timestamp`, tz-aware, `America/New_York`,
  sorted ascending, unique.
  - Intraday bars are stamped at the bar **start** (`09:30` covers
    `[09:30, 09:35)` for 5-minute bars), the common data-vendor convention.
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
for example `ALPHA_1d.csv` and `ALPHA_5min.csv` (the rows below are from the
synthetic sample in `data/sample/`).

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

## Importing the Stooq daily snapshot

Stooq is ending its free data service on 2027-01-01, so the project does **not**
download anything. Instead, `scripts/import_stooq.py` imports symbols you list
from a bulk **daily** snapshot that you downloaded and unzipped yourself
(default `~/stooq-data/daily`). It never modifies the snapshot and makes no
network requests. Intraday and hourly data are out of scope.

```bash
python scripts/import_stooq.py --symbols AAPL,MSFT,KO,SPY
python scripts/import_stooq.py --symbols-file my_symbols.txt   # one per line, # comments
DATA_SOURCE=csv CSV_DATA_DIR=data/stooq python -m trading_assistant
```

| Option | Default | Meaning |
|--------|---------|---------|
| `--symbols`, `--symbols-file` | (required) | Only these symbols are imported |
| `--source` | `~/stooq-data/daily` | The unzipped snapshot (read-only) |
| `--dest` | `data/stooq` | Output folder (git-ignored) |
| `--min-bars` | 2500 (~10 years) | Shorter histories are skipped and listed with their bar counts |
| `--stocks-only` | off | Skip ETFs |
| `--overwrite` | off | Replace existing files that differ (never done silently) |

**Snapshot format** (inspected 2026-12-14):

- **Files:** `data/daily/us/<exchange> <stocks|etfs>/[1|2|3/]<symbol>.us.txt`, with 13,507
  files and 13,505 unique symbols.
- **Header:** `<TICKER>,<PER>,<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<VOL>,<OPENINT>`.
- **Fields:** `PER` is always `D` and `TIME` always `000000`, so the files hold dates
  only, with no time zone. Dates are US session dates, stamped at midnight New
  York time by the app.
- **Symbols:** `_` marks preferred shares; the app uses `.` instead
  (`FITB_K` → `FITB.K`). `-` share classes are kept (`BIO-B`).
- **History:** from 1962 to 2026-12-11. Most symbols start after 2000.

**What the importer guarantees**

- Prices and volumes are copied as their **original text**. There's no
  rounding and no float round trip; only the date is reformatted
  (`20261211` → `2026-12-11`).
- A file with any problem (unexpected header, non-daily rows, unparseable or
  impossible values, duplicate or unsorted dates) is **not imported**. It's
  reported with line numbers, and nothing is repaired or dropped. Empty files,
  unknown symbols and resolved duplicates are listed in the summary.
- It writes `watchlist.csv` (the imported symbols) and `IMPORT_METADATA.json`
  (source, snapshot date, adjustment note, survivorship warning, and each file's
  bar count, date range, source path and SHA-256).

**Caveats you must keep in mind**

- **Adjusted prices.** Prices appear split- and dividend-adjusted (inferred
  from the data; the source does not document it), and volumes are fractional
  because they are adjusted too. Old prices will **not** match historical
  quotes: for a stock with several splits, adjusted prices from the 1980s can
  be a small fraction of the quoted price at the time. Returns are
  total-return-like, which is appropriate for backtests.
- **Do not append new bars** to imported files. The snapshot is static and
  adjusted as of 2026-12-11; new raw bars would not share its adjustment, and
  the next dividend or split would make the series inconsistent.
- **Survivorship bias.** Every file's last bar is between 2026-07-01 and
  2026-12-11, so companies delisted earlier are missing. Combined with a
  hand-picked watchlist (you tend to pick names you know did well), this biases
  backtest results **upward**. When the app runs on this data it prints
  "static adjusted snapshot to 2026-12-11; survivorship bias; not expected
  performance" at startup and on backtest results.
- **Licence.** Stooq data is provided for non-commercial use. Never commit,
  publish or redistribute it. `data/stooq/`, `*.us.txt` and
  `IMPORT_METADATA.json` are git-ignored, and the secret scan fails if any
  market data is tracked.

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

## Scanner

`scanner.scan_watchlist` runs an **end-of-day** scan over the watchlist using
daily bars. The methodology, including look-ahead protection and why the scan
bar is excluded from its own volume baseline, is in the `scanner.py` module
docstring. Bid-ask spread is not available (bar data has no quotes), and intraday
relative volume is not adjusted for time of day in the scan.

## Known data limitations

- **Survivorship bias:** a watchlist of symbols that exist today excludes
  delisted names. Backtests on such lists overstate performance.
- **Corporate actions:** the CSV loader trusts the file's split and dividend
  adjustments.
- **No holiday calendar:** synthetic sessions include exchange holidays.
- **CSV data quality:** dropped rows are logged but not reported in the menu.
