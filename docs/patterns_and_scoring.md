# Pattern detection and strategy scoring

Code: `patterns.py` (detection), `scoring.py` (scoring and ranking), and
`candidates.py` (scan → detect → score pipeline). Indicator formulas are in
[indicators.md](indicators.md).

Pattern detection and evaluation are deliberately separate:

- **Detection** answers "did this rule fire, and at what levels?"
- **Scoring** answers "how does this setup compare with the others?"
- **Backtesting** (Stage 7) answers "has this rule historically paid?"

## Timing

Every detector runs over the whole history and reports each bar where its rule
fires, using only bars up to and including that bar. A signal stamped at bar $t$
is known when bar $t$ **closes**, so the earliest realistic fill is the next
bar's open; the backtester models that gap.

Tests confirm that detections computed on data truncated at any bar are
identical to those from the full history (no look-ahead).

## Shared trade-level rules

All patterns use the same rules, so their levels are comparable:

| Level | Rule (defaults) |
|-------|-----------------|
| Entry | Close of the signal bar. |
| Stop | $\min(\text{structural level} - 0.1\,\text{ATR},\ \text{entry} - 0.5\,\text{ATR})$: the pattern's own invalidation level, but never closer than 0.5 ATR, so stops are not unrealistically tight. |
| Rejection | If entry − stop > 4 ATR, the setup is discarded as too wide. |
| Target | entry + 2 × (entry − stop), i.e. 2R. |

All values are configurable in `PatternConfig`. Only long setups are implemented.

## Patterns

| Pattern | Timeframes | Rule at bar $t$ | Structural stop |
|---------|-----------|-----------------|-----------------|
| **Breakout above resistance** | daily, intraday | First close above the prior 20-bar high (resistance excludes bar $t$), with relative volume ≥ 1.5×. | Broken resistance |
| **Bull flag** | daily, intraday | Pole: close rose ≥ 3 ATR over 5 bars. Flag: 3–6 bars whose high stays ≤ the pole top, retracing ≤ 50% of the pole's range, on lower average volume than the pole. Trigger: close above the flag high. Shortest matching flag wins; intraday flags stay within one session. | Flag low |
| **Opening range breakout** | intraday | First close above the high of the first 15 minutes, before 11:30. Sessions without a 09:30 bar are skipped. | Opening-range low |
| **Moving average crossover** | daily, intraday | EMA 9 crosses above EMA 21 (at or below on the previous bar). | Lowest low of the last 10 bars |
| **Volume spike** | daily, intraday | First bar with relative volume ≥ 2×, closing up (close > open) in the upper half of its range. | Spike bar low |
| **VWAP reclaim** | intraday | Close above session VWAP after ≥ 3 consecutive closes below it in the same session, not before 10:00. | Lowest low of the run below VWAP |

For intraday bars, relative volume is measured against the **same time of day**
in the previous 5 sessions, so the high volume at every open isn't mistaken for
a spike.

Each `PatternResult` carries: symbol, pattern, timeframe, direction, detection
timestamp, trigger price, entry, stop, target, an indicator snapshot,
human-readable **evidence**, and **confidence inputs** (raw measurements such as
breakout margin in ATR, flag retracement, or relative volume). Confidence inputs
are **not probabilities** and are not statistically validated.

## Scoring

Each setup is scored on ten components. Every component maps a raw input to
0–100 with a piecewise-linear curve: linear between the listed points, flat
beyond the ends.

| Component | Raw input | Curve points (raw → score) | Weight |
|-----------|-----------|----------------------------|--------|
| relative_volume | Volume ÷ normal (time-of-day adjusted intraday) | 1→0, 2→60, 3→100 | 0.15 |
| trend_strength | mean of (SMA20 − SMA50)/ATR and (close − SMA50)/ATR | −1→0, 0→40, 2→100 | 0.15 |
| momentum | RSI 14 | 30→0, 50→40, 60→90, 70→100, 80→60, 90→20 | 0.10 |
| volatility | Annualized historical volatility | 0.10→0, 0.25→80, 0.35–0.80→100, 1.2→40, 2.0→0 | 0.05 |
| vwap_distance | (close − VWAP)/ATR, intraday only | −1→0, 0→70, 0.25–1→100, 3→0 | 0.10 |
| support_resistance | Room to the nearest resistance or swing high above entry, in ATR (none within lookback: treated as 3) | 0→0, 1→40, 3→100 | 0.10 |
| risk_reward | Effective R/R: target capped at that overhead level | 0.5→0, 1→30, 2→100 | 0.15 |
| liquidity | log10(average daily dollar volume) | 6 ($1M)→0, 7→50, 8 ($100M)→100 | 0.10 |
| spread | Bid-ask spread, % of price | 0.02→100, 0.10→70, 0.50→0 | 0.05 |
| historical_performance | Backtest expectancy (R per trade), ≥ 30 trades | −0.25→0, 0→40, 0.25→80, 0.5→100 | 0.05 |

**Total** = weighted mean of the **available** components:

$$S = \frac{\sum_{i \in A} w_i s_i}{\sum_{i \in A} w_i}$$

where $A$ is the set of components whose input exists. Unavailable components
are excluded rather than assigned a guessed score. Every component (raw value,
score, weight, availability and explanation) is stored on the
`ScoredCandidate` for auditing:

- VWAP distance is unavailable on daily bars.
- Spread is unavailable until live quotes (IBKR, Stage 2B).
- Historical performance comes from backtesting the pattern on the watchlist
  (`candidates.strategy_history`); it is unavailable below 30 trades and is past,
  in-sample performance, not a forecast.

**Ranking** is by total score (descending), then effective R/R, then symbol, so
it is deterministic.

### Why "effective" risk/reward

Every pattern has a nominal 2R target. If a resistance level sits 0.5R above
entry, price has to get through it first, so the scorer caps the reward at the
nearest overhead level. This is the conservative reading, and it is what
differentiates setups on this component.

### What the score is not

- Not a probability of profit. The curves are judgement-based defaults, not
  fitted to data. Fitting them would invite overfitting (research and validation, Stage 7).
- Not a recommendation. Claude (Stage 5) explains and critiques the ranked
  output but cannot change scores, levels or ranks.

## Candidate pipeline

`find_candidates`:

1. Scans the watchlist with **liquidity filters only** (price range, average
   volume, dollar volume). Relative volume is a scoring component, so it is not
   also used as a hard filter.
2. Detects patterns on daily bars and 5-minute bars (if available) for each
   eligible symbol, keeping only signals from the last 3 daily or 6 intraday bars.
3. Scores and ranks all recent setups together.

## Known limitations

- Rule parameters are textbook defaults, not optimized or validated. Stage 7
  backtests and research measure whether any rule has an edge.
- The 4-ATR maximum stop still allows wide stops on very volatile symbols.
  Position sizing (Stage 6) keeps the money at risk constant anyway.
- Long setups only; no short patterns.
- Intraday patterns on synthetic data fire often (VWAP reclaims especially),
  because random-walk prices cross VWAP frequently. Frequency alone says
  nothing about quality.
