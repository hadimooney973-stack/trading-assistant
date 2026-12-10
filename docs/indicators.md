# Indicator formulas

All indicators live in `src/trading_assistant/indicators.py` and use only pandas
and NumPy. Claude never calculates indicators.

Notation: $C_t, H_t, L_t, V_t$ are the close, high, low and volume of bar $t$;
$n$ is the window length.

## Conventions

| Topic | Rule |
|-------|------|
| **Look-ahead** | The value at bar $t$ uses only bars $\le t$. A bar is complete at its close, so a value stamped $t$ is known at the close of bar $t$; trades act on it at the earliest at the open of bar $t+1$. |
| **Warm-up** | `NaN` until a full window exists; partial windows are never reported. |
| **Missing inputs** | Rolling indicators: a window containing `NaN` yields `NaN`. Recursive indicators (EMA, RSI, ATR): the missing bar is skipped (`NaN` output at that bar) and the recursion continues from the last valid value. |
| **Baselines exclude the current bar** | Average volume, support and resistance use bars $t-n \ldots t-1$, so a bar is never compared against a baseline that already contains it. |

Look-ahead safety is tested directly: for every indicator,
`tests/test_indicators.py` checks that values up to bar $t$ are identical
whether or not later bars exist (truncation invariance), and that multiplying
all future prices by 10 changes no past value.

## Trend

**Simple moving average (SMA)**
$$\text{SMA}_t = \frac{1}{n}\sum_{i=0}^{n-1} C_{t-i}$$

**Exponential moving average (EMA)**, with $\alpha = \frac{2}{n+1}$:
$$\text{EMA}_{n-1} = \text{SMA}_{n-1}, \qquad \text{EMA}_t = \alpha C_t + (1-\alpha)\,\text{EMA}_{t-1}$$
Seeding with the SMA of the first $n$ values (rather than with $C_0$) is the
common charting convention.

## Momentum

**Percentage change** over $k$ bars:
$$\Delta\%_t = \left(\frac{C_t}{C_{t-k}} - 1\right)\times 100$$
`NaN` if $C_{t-k} = 0$.

**Momentum (rate of change)**: the same formula with $k$ = 10 by default.

**Relative Strength Index (RSI, Wilder)**. Price change $d_t = C_t - C_{t-1}$,
gain $G_t = \max(d_t, 0)$, loss $D_t = \max(-d_t, 0)$. The averages use
Wilder smoothing ($\alpha = 1/n$), seeded with the simple mean of the first
$n$ changes:
$$\bar G_t = \tfrac{1}{n} G_t + \left(1 - \tfrac{1}{n}\right)\bar G_{t-1}, \quad \text{and likewise } \bar D_t$$
$$\text{RSI}_t = 100 - \frac{100}{1 + \bar G_t / \bar D_t}$$
Edge cases: $\bar D_t = 0, \bar G_t > 0 \Rightarrow 100$; $\bar D_t = \bar G_t = 0
\Rightarrow 50$. The first value needs $n+1$ closes.

## Volatility

**True range**
$$\text{TR}_t = \max\left(H_t - L_t,\ |H_t - C_{t-1}|,\ |L_t - C_{t-1}|\right)$$
For the first bar (no previous close), $\text{TR}_0 = H_0 - L_0$.

**Average true range (ATR)**: Wilder smoothing of TR ($\alpha = 1/n$), seeded
with the mean of the first $n$ true ranges.

**Historical volatility** (annualized, decimal). With $r_t = \ln(C_t / C_{t-1})$:
$$\sigma_t = \text{stdev}_{\text{ddof}=1}(r_{t-n+1}, \ldots, r_t)\times\sqrt{P}$$
$P$ is the number of bars per year: 252 for daily bars, and $252 \times$ bars
per session for intraday bars (for example $252 \times 78$ for 5-minute bars).
Intraday returns include the overnight gap at each session open.

## Volume

**Average volume** (previous $n$ bars, current bar excluded):
$$\bar V_t = \frac{1}{n}\sum_{i=1}^{n} V_{t-i}$$

**Relative volume**: $\text{RVOL}_t = V_t / \bar V_t$ (`NaN` if $\bar V_t = 0$).

**Time-of-day relative volume** (intraday): the 09:35 bar is divided by the
mean volume of the 09:35 bars in the previous $m$ sessions. This removes the
U-shaped intraday volume profile, which would otherwise make every opening bar
look like a spike.

**Volume spike**: $\text{RVOL}_t \ge$ threshold (default 2.0). `False` during
warm-up, meaning no evidence of a spike.

**VWAP** (session-anchored, intraday only). Typical price
$TP_t = (H_t + L_t + C_t)/3$; sums run over bars of the current session up to
and including $t$:
$$\text{VWAP}_t = \frac{\sum TP_i V_i}{\sum V_i}$$
It resets every session (calendar date in New York time). `NaN` until the
session has traded volume. Bars carry only OHLC, not every trade, so the typical
price approximates each bar's average traded price; a trade-level VWAP would
differ slightly.

## Support and resistance

**Rolling levels** (Donchian channel lagged one bar):
$$\text{Resistance}_t = \max(H_{t-n}, \ldots, H_{t-1}), \qquad
\text{Support}_t = \min(L_{t-n}, \ldots, L_{t-1})$$
$C_t > \text{Resistance}_t$ means "closed above the prior $n$-bar range".

**Swing levels.** A swing high at bar $p$ is a high strictly greater than the
$k$ highs on each side (default $k = 3$); ties do not count. It can only be
**confirmed at bar $p + k$**, once the right-hand bars have closed, so the
level appears from bar $p + k$ onward and is forward-filled until the next
confirmed swing. Using a swing at bar $p$ itself would be look-ahead bias, a
common error in pattern backtests. Swing lows are symmetric.

## Default parameters

| Indicator | Default |
|-----------|---------|
| SMA | 20, 50 |
| EMA | 9, 21 |
| RSI | 14 |
| ATR | 14 |
| Volume average / relative volume | 20 bars |
| Volume spike threshold | 2.0 × |
| Historical volatility | 20 bars |
| Momentum | 10 bars |
| Support/resistance | 20 bars |
| Swing strength | 3 bars each side |

All are configurable through `IndicatorConfig`.

## Limitations

- Indicators describe past prices. None of them predicts returns, and the
  conventional thresholds (RSI 70/30, 2× volume) are conventions, not
  validated edges.
- Values depend on data quality: unadjusted splits, bad prints and missing
  bars distort every indicator (see `docs/data.md`).
- No holiday calendar: annualization assumes 252 sessions a year.
