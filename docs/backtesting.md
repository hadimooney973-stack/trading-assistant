# Backtesting and research methodology

Code: `backtesting.py` (simulation and metrics), `research.py` (chronological
validation and parameter experiments). Menus: 5 (run one backtest) and 6
(compare strategies, or run a parameter experiment).

## Strategies

Each strategy is one pattern detector from `patterns.py`, traded with exactly
the levels and risk rules the live tool uses (`docs/patterns_and_scoring.md`,
`docs/risk_management.md`): breakout, bull flag, opening range breakout
(intraday), moving average crossover, volume spike, VWAP reclaim (intraday).

## Execution model

| Step | Rule |
|------|------|
| Signal | Detected using only bars up to the signal bar (truncation-tested) |
| Entry | **Next bar's open** + slippage. Skipped if that open has already gapped through the stop or target. Intraday: must be the same session. |
| Size | `risk_management.assess_trade` on the sleeve's equity at signal time (risk %, per-stock exposure, min reward/risk; estimated costs included). Rejected trades are counted as skipped. Never more shares than cash allows (no leverage). |
| Stop | Exit at the stop − slippage; a gap through it exits at the (worse) open − slippage |
| Target | Exit at the target with no slippage (resting limit); a gap through it exits at the (better) open |
| Same-bar ambiguity | If one bar touches both stop and target, **the stop is assumed first**. OHLC bars cannot show the order, so assume the worse outcome. |
| Time exit | Close of bar `max_holding_bars` (default 20) after entry |
| Intraday | Positions close at the session's last bar (day trading) |
| Period end | Positions close at the last bar of the requested period, so trades never span two research periods |
| Overlap | One position at a time per symbol; signals while in a position are skipped |

**Costs per fill**: `max(commission_per_share × qty, min_commission)` +
`other_cost_bps` × notional, with slippage of `slippage_bps` on market and stop
fills. Defaults: $0.005/share, $1 minimum, 5 bps slippage, 0.5 bps fees.

**Several symbols**: capital is split equally into one sleeve per symbol. Each
sleeve compounds on its own and the portfolio equity is their sum. A symbol
whose data fails to load keeps its cash.

## Metrics

| Metric | Definition |
|--------|-----------|
| Winners / losers | Net P&L > 0 / < 0 (after costs) |
| Win rate | winners ÷ trades |
| Average winner / loser | Mean net P&L of winners / losers |
| Average return per trade | Mean of net P&L ÷ entry notional |
| Expectancy | Mean net P&L per trade ($) and in R (net P&L ÷ planned risk at entry) |
| Expectancy SE | std(R, ddof=1) ÷ √n |
| Profit factor | Gross profit of winners ÷ gross loss of losers (undefined with no losers) |
| Max drawdown | Largest peak-to-trough fall of the marked-to-market equity curve |
| Sharpe | mean(daily r − rf) ÷ std(daily r) × √252 |
| Sortino | mean(daily r − rf) ÷ √mean(min(r − rf, 0)²) × √252 |
| Cumulative return, net P&L | Final vs starting equity |
| Time in market | Bars with an open position ÷ bars |
| Buy & hold | Equal-weight first-open to last-close return of the same symbols (context only) |

Daily returns come from the equity curve marked to market at each bar's close
(intraday curves are sampled at each session's last bar). The risk-free rate
defaults to 0.

## Validation and research

1. **Chronological split**: sessions are cut 60/20/20 into train, validation and
   test, in time order. Shuffling a time series would leak the future into the
   past. The sessions are the union of every watchlist symbol's bars, so the
   three periods together cover the full history of all symbols, even when
   they start in different years. (Before Stage 10 the split used the first
   symbol's dates only; on real data, earlier history of other symbols fell
   outside every period.) With staggered listings the train period holds fewer
   symbols than later periods.
2. **Separate period runs**: each period is its own backtest, and positions are
   closed at the period end. Indicators warm up on earlier bars, which uses
   only past data.
3. **Parameter experiment** (menu 6, option 2): every combination in a small
   grid runs on train and validation. The best **validation** score among
   combinations with enough trades is selected. Train figures are in-sample for
   every combination and shown only for context.
4. **Test once**: only the selected combination runs on the test period. That
   is the single estimate not used for any decision.
5. **Never auto-deploy**: the report changes nothing. Adopting parameters is a
   manual decision.

Research dimensions in the default grids: breakout volume confirmation,
reward/risk multiple, opening-range length, MA periods, RSI entry filter,
volume-spike threshold, stop distance, flag geometry and VWAP run length.

### Warnings the report raises

- **Multiple testing**: with N combinations, the best validation score is biased
  upward even if nothing works. The report states N and the median validation
  score.
- **Not positive**: if even the best validation result is ≤ 0, no combination
  showed an edge out of sample.
- **Small samples**: a test period with fewer than 30 trades is flagged.
- **No distinguishable edge**: a test expectancy within two standard errors of
  zero is flagged.
- **Test below validation**: consistent with selection bias or overfitting.

## How to read results honestly

A strategy did well on one dataset; that does **not** make it profitable.
Before trusting any result, require all of:

- an edge in every period, not just the full history;
- expectancy several standard errors above zero, on hundreds of trades;
- robustness to small parameter changes and higher costs;
- out-of-sample confirmation on data never used for any choice, including on
  other symbols and market regimes.

On the bundled **synthetic** data, prices are random walks with fat tails and
no exploitable pattern. Any apparent edge is noise. For example, the daily MA
crossover shows +0.30R overall, but its periods go +0.27R → −0.06R → +0.62R on
13–34 trades each, while buy-and-hold of the same symbols returns more. The
synthetic data is useful for showing what overfitting looks like.

## Data limitations

- **Adjusted price levels in dollars** (imported Stooq data, see `docs/data.md`):
  - **Ratio-based logic is unaffected.** Indicators, patterns, stops in ATR,
    position sizing as a percentage of equity, and slippage and fees in bps are
    all invariant to adjustment.
  - **Per-share commission is not.** The cost model's $0.005 per share with a $1
    minimum uses the dollar level. On deeply adjusted early history it
    overstates costs; at a hypothetical adjusted price of $0.10, $0.005 per share
    is 5% per side. Prefer recent periods for cost-sensitive comparisons.
  - **Buy-and-hold figures are adjusted total returns.** They are not price
    returns.

- **Survivorship bias**: a watchlist of current symbols omits delisted names,
  which overstates historical performance. Use point-in-time universes when
  available.
- **Bar data**: no tick or quote data. Intrabar order is unknown (hence
  stop-first), and spreads are approximated by slippage.
- **Fills**: no partial fills, queue position, market impact, borrow costs or
  halts. Real slippage on illiquid names and at the open can be much larger.
- **Corporate actions**: depend on the data source's adjustments.
- **Calendar**: synthetic data has no holidays or half-days.
- **History for scoring**: the `historical_performance` scoring component uses
  these backtests on the current watchlist. That is past, in-sample performance
  and is labelled as such.
