# Risk management

Code: `src/trading_assistant/risk_management.py`. Every number is computed in
Python. Claude's output is never an input: `assess_trade` has no confidence
parameter, and a test pins its signature.

## Limits (`.env`)

| Variable | Default | Meaning |
|----------|---------|---------|
| `ACCOUNT_EQUITY` | 100000 | Equity used for sizing (until IBKR provides the real value) |
| `RISK_PER_TRADE_PCT` | 1.0 | Maximum loss per trade if the stop is hit, % of equity |
| `MAX_OPEN_POSITIONS` | 3 | New trades are rejected at this many open positions |
| `MAX_DAILY_LOSS_PCT` | 3.0 | Daily loss limit, % of equity |
| `MAX_POSITION_EXPOSURE_PCT` | 20.0 | Maximum market value of one position, % of equity |
| `MAX_TOTAL_EXPOSURE_PCT` | 100.0 | Maximum market value of all positions (100 = no leverage) |
| `MIN_RISK_REWARD` | 1.5 | Minimum planned reward/risk |

## Position sizing (long trades)

$$\text{risk/share} = \text{entry} - \text{stop} + c$$

where $c$ is an optional estimated round-trip cost per share (commission plus
slippage), so costs can never push a loss over budget. The size is the smallest
of four caps, each rounded **down** to whole shares:

| Cap | Formula |
|-----|---------|
| `risk_per_trade` | ⌊ equity × risk% ÷ risk/share ⌋ |
| `max_exposure_per_stock` | ⌊ equity × max-position% ÷ entry ⌋ |
| `max_total_exposure` | ⌊ (equity × max-total% − current exposure) ÷ entry ⌋ |
| `max_daily_loss` | ⌊ remaining daily-loss room ÷ risk/share ⌋ |

The binding cap is reported; on a tie, the first in the table above is named.

**Remaining daily-loss room** is conservative:

$$\text{room} = \max\big(0,\ \text{equity} \times \text{daily\%} + \min(\text{P\&L}_{\text{today}}, 0) - \text{open risk}\big)$$

Open risk assumes every existing stop is hit: $\sum q_i \cdot \max(p_i - s_i, 0)$
using the last price $p_i$. Profits earlier in the day do **not** enlarge the
room.

## Hard rejections

A trade is rejected outright (approved quantity 0) if any check fails:

| Check | Fails when |
|-------|-----------|
| `daily_loss_limit` | Today's P&L is at or below −(daily limit) |
| `max_open_positions` | Open positions ≥ the maximum |
| `not_already_held` | The symbol is already held (no adding to positions) |
| `min_risk_reward` | Planned (target − entry) ÷ (entry − stop) < minimum |
| `positive_size` | The caps allow zero shares |

Invalid levels (stop ≥ entry or target ≤ entry) are refused when the
`TradeProposal` is created. A rejected assessment still shows its sizing figures
(`sized_quantity`, loss, profit) so the reason is visible.

## Output

For each trade the assessment reports: quantity (approved and sized), binding
cap and all caps, position value and % of equity, risk per share, risk budget,
maximum loss at the stop and % of equity, potential profit at the target,
reward/risk, remaining daily-loss room, and every check with its detail.
`portfolio_exposure` summarizes total and per-symbol exposure, open risk, and
today's P&L.

Menus 2 (`Qty` column) and 3 (full breakdown per setup) display this today.
Paper-order drafting (Stage 8) will show the same block before asking for `YES`.

## Notes and limitations

- Until IBKR (Stage 2B) or paper-order tracking (Stage 8) exists, sizing assumes
  a flat account with `ACCOUNT_EQUITY`.
- Stops are not guaranteed fills: gaps and fast markets can produce losses
  beyond the stop. The daily-loss room protects only against planned losses.
- Long trades only. Currency, margin and borrow constraints are not modelled.
