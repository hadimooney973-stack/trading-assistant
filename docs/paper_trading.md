# Simulated paper trading

**NO REAL TRADING.** There is no brokerage connection of any kind: no broker
SDK, no network code, no real money. Paper trading is simulated inside the
program by `SimulatedBroker` (`src/trading_assistant/sim_broker.py`), which
fills orders against the historical bars of the configured data source
(synthetic or local CSV). A test parses the imports of every source module
and fails if any of them imports a broker SDK or a networking library. The
only network access in the project is the optional Claude analysis.

## How the simulation moves forward

There is no live feed. The simulated account advances only through the data
you have:

- When you **place** an order, it is evaluated against the latest available bar.
- When you open **menu 8** (or 10), or choose **A = advance simulation to the
  latest data** in menu 8, every open simulated order is evaluated against the
  bars that are newer than the ones it has already seen.
- After every evaluation the menu prints a line such as
  `Simulation evaluated through bars up to 2026-12-04 (1d).`

The synthetic dataset is fixed, so advancing finds no new bars. With CSV
data, append new bars to your files and advance to evaluate them.

## Fill rules

| Situation | Rule |
|-----------|------|
| **Market entry at placement** | Fills at the **latest available bar's close plus slippage**. |
| **Limit entry at placement** | Fills there only if the latest close is at or below the limit, at the lower of the limit and the close plus slippage. Otherwise it stays **working** until a later bar reaches the limit. |
| **Working limit on a later bar** | If the bar opens at or below the limit: fills at the open plus slippage, capped at the limit. Else if the bar's low reaches the limit: fills at the limit. |
| **Unfilled market remainder** | Fills at the next bar's open plus slippage. |
| **Bar opens at or below the stop before any share is filled** | The entry is cancelled. |
| **Partial fills** | A bar can fill at most 10% of its volume (`participation_rate`). The rest stays working for later bars. |
| **Stop and target** | Checked **only on bars after the bar of a fill**. A bar that produces an entry fill is never used to test the stop or target. |
| **Gap through the stop** | Exit at the (worse) open minus slippage. |
| **Gap through the target** | Exit at the (better) open. |
| **Stop touched** | Exit at the stop minus slippage. |
| **Target touched** | Exit at the target (a resting limit order: no slippage). |
| **Stop and target in the same bar** | **The stop is assumed to have been hit first.** Bar data cannot show the order, so the simulation assumes the worse outcome. |
| **Exit size** | The whole filled quantity exits; any unfilled remainder of the entry is cancelled. |
| **Costs** | The backtester's cost model on every fill: $0.005/share commission with a $1 minimum, plus 0.5 bps fees; slippage 5 bps. |
| **Whole cents** | Order levels (entry, stop, target) are rounded to whole cents when the order is drafted, before the risk check. Every fill price is a whole cent rounded against the trader: buys up to the next cent, sells down; a limit buy never fills above its limit. |

### These fills are optimistic

Filling at the **latest available bar** is optimistic. In reality, an order
placed after that bar closed would fill at a later price that the data does
not contain. A market entry is filled at the close it was decided on, plus
slippage. Treat simulated results as an upper bound on what the same orders
would have achieved, not a prediction.

Other simplifications: the volume cap is the only liquidity model (no queue
position or market impact), there are no halts, no short selling, no margin,
no dividends or corporate actions, and positions are held until the stop or
target (no time exit).

## Accounting

- **Cash** = starting cash − purchases − commissions + sales.
- **Equity** = cash + the market value of open positions at their latest close.
- **Realized P&L** is net of commissions on both sides. **Unrealized P&L** is
  the open quantity × (latest close − average entry).
- **Today's P&L** covers the session of the most recent bar the simulation has
  evaluated: exits on that day, plus today's change on open positions (from the
  previous close, or from the entry price if the position was opened that day).
- Starting cash is `ACCOUNT_EQUITY` when the account is first created. It is
  stored, so changing `ACCOUNT_EQUITY` later does not silently rewrite it;
  **reset** uses the current value.
- Every evaluation stores an equity snapshot (`sim_account_history`).

## Safety rules (enforced in `orders.OrderManager`, not just the UI)

| # | Rule | If violated |
|---|------|-------------|
| 1 | Simulated order entry is enabled. It is off by default (`PAPER_ORDERS_ENABLED=false`); switch it on with **ENABLE** in Settings (menu 11). | Not placed; saved as a draft |
| 2 | The broker reports `is_simulated() == True`. Any other broker is refused before you are asked to confirm. | Refused |
| 3 | The risk re-check against the **simulated account** (positions, exposure, today's P&L) still approves the drafted quantity. | Refused |
| 4 | You type exactly `YES` (case-sensitive). | Nothing placed |
| 5 | Immediately before placing, the broker is checked again: available and simulated. | Refused |
| 6 | The simulated broker accepts the order: data exists, the latest close is not beyond the stop (or the target, for market entries), and there is enough simulated cash. | Recorded as `rejected` |

Claude cannot reach any of this: the analyst module does not import the order
or broker modules, and Claude receives no tools.

## Menus

- **8, View Simulated Paper Account**: evaluates the simulation, then shows
  cash, equity, realized, unrealized and today's P&L, exposure, open risk, open
  positions and working entries. Actions: **A** advances the simulation to the
  latest data. **R** resets the account, after you type `RESET`; this erases all
  simulated orders, fills and history and restarts with `ACCOUNT_EQUITY` in cash.
- **9, Draft Paper Order (simulated)**: choose a stored candidate and an entry
  type (limit at the planned entry, or market). All risk figures and the order
  summary are shown, the draft is saved, and the order is placed only after the
  checks above and a typed `YES`.
- **10, View Trade History**: evaluates, then lists simulated orders with their
  status history and every simulated fill.
- **11, Settings**: type `ENABLE` or `DISABLE` to switch simulated order entry
  on or off. The choice is stored in the database.

Statuses: `draft` → `submitted` (working) → `partially_filled` → `filled`
(position open, stop and target working) → `closed` (exited); or `cancelled`
or `rejected`.
