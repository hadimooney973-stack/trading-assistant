# Future Interactive Brokers integration (roadmap only)

> **NOT IMPLEMENTED. NOT TESTED.** Nothing in this repository connects to
> Interactive Brokers. This guide is a roadmap written from IBKR's public
> documentation. The author has not run any of it, and the steps may be wrong
> or out of date. Verify everything against IBKR's current documentation
> before relying on it.

The author does not have an IBKR account or an IBKR paper trading account and
has never connected to TWS or IB Gateway. Today the project is terminal-only:
market data comes from synthetic data and local CSV files, and every order goes
to an in-program simulated broker (see [paper_trading.md](paper_trading.md)).

## How to read this document

Every factual statement carries one of these labels:

| Label | Meaning |
|-------|---------|
| **[From IBKR docs, not tested]** | Read on an IBKR documentation page listed under [Sources](#sources). Nobody has tried it. |
| **[From IBKR docs, not tested] (excerpt)** | IBKR's own wording, but seen only as an excerpt in web-search results, because IBKR's site refused automated access to the page itself (HTTP 403). Weaker than the label above. |
| **[Design proposal for this project]** | A suggestion for how this repository could do it. Not built. |
| **UNVERIFIED** | Could not be confirmed from any IBKR page. Collected in [Section E](#e-risks-and-known-unknowns). |

## Sources

Checked on **2026-12-14**. Only one IBKR page could be read in full. The others
returned HTTP 403 to automated requests, so their content is known only from
search-result excerpts.

| Source | Result |
|--------|--------|
| https://interactivebrokers.github.io/tws-api/initial_setup.html | **Read in full.** It is marked "This documentation is now deprecated" and points to IBKR Campus. |
| https://www.interactivebrokers.com/campus/trading-lessons/installing-configuring-tws-for-the-api/ | HTTP 403; search excerpt only |
| https://www.interactivebrokers.com/support/faq/content/configure-tws-ib-gateway-api-28236629 | HTTP 403; search excerpt only |
| https://www.interactivebrokers.com/docs/tws-api/doc/tws-settings/tws-configuration-for-api-use/introduction | HTTP 403; not read |
| https://www.interactivebrokers.com/support/faq/content/market-data-considerations-paper-trading-1136176599 | HTTP 403; search excerpt only |
| https://www.interactivebrokers.com/docs/general/market-data-subscriptions/market-data-users/market-data-sharing | HTTP 403; search excerpt only |
| https://www.interactivebrokers.com/support/faq/content/live-paper-accounts-open-different-23298934 | HTTP 403; search excerpt only |
| https://www.interactivebrokers.com/campus/trading-lessons/request-paper-trading-account/ | HTTP 403; not read |
| https://www.interactivebrokers.com/docs/tws-api/doc/md/introduction.md | HTTP 403; search excerpt only |
| https://www.interactivebrokers.com/docs/tws-api/doc/market-data-delayed/introduction | HTTP 403; search excerpt only |
| https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-data-limitations/introduction | HTTP 403; search excerpt only |
| https://www.interactivebrokers.com/support/faq/content/26561453 | HTTP 403; not read |

Whoever implements this should open each page in a browser and replace every
"(excerpt)" and UNVERIFIED label with what the page actually says.

---

## A. Prerequisites

> **Roadmap only, not tested.** The author has no IBKR account and has not done
> any of these steps.

### A.1 An account and a paper account

- A paper trading account is attached to a live IBKR account, which must be
  opened (and, reportedly, funded) first. **UNVERIFIED**: the IBKR page on
  requesting a paper account could not be read.
- The paper account has its own username and password, separate from the live
  login. **UNVERIFIED.**
- Paper account IDs start with `DU`. **UNVERIFIED.**

### A.2 TWS or IB Gateway

- The API does not talk to IBKR's servers directly: a client program connects
  to a locally running Trader Workstation (TWS) or IB Gateway session, which
  must be logged in. [From IBKR docs, not tested]
- To trade on paper, that session would be logged in with the **paper**
  credentials. [Design proposal for this project; whether the login alone
  decides paper versus live is UNVERIFIED]
- By default TWS does not accept API connections when first installed; IB
  Gateway accepts socket connections by default. [From IBKR docs, not tested]

### A.3 Enabling the API

- **Menu path.** The deprecated guide says the settings are at
  **Edit → Global Configuration → API → Settings**. Newer TWS versions are
  said to use **File → Global Configuration → API → Settings**.
  [From IBKR docs, not tested] for the "Edit" path; the "File" path is
  **UNVERIFIED**.
- **"Enable ActiveX and Socket Clients"** is the checkbox that allows socket
  connections. [From IBKR docs, not tested]
- **Read-Only API.** When enabled, TWS does not accept API orders, and order
  information is not available to the API. The deprecated guide says it is
  **enabled by default** as a precaution. [From IBKR docs, not tested]
  [Design proposal for this project: leave it enabled until order entry is
  deliberately turned on; see C.5.]
- **Trusted IPs.** Restrict connections to the local machine (127.0.0.1, or
  "allow connections from localhost only"). **UNVERIFIED**: the readable page
  does not mention trusted IPs or a localhost-only setting.

### A.4 Ports

| Session | Default port | Label |
|---------|--------------|-------|
| TWS, paper | **7497** | [From IBKR docs, not tested] |
| IB Gateway, paper | **4002** | [From IBKR docs, not tested] (excerpt) |
| TWS, live | 7496: must be **refused** | [From IBKR docs, not tested] |
| IB Gateway, live | 4001: must be **refused** | [From IBKR docs, not tested] (excerpt) |

- These are defaults. They "can be changed to any open socket port" as long as
  the client and TWS settings match, and TWS settings are stored separately for
  the paper and live users. [From IBKR docs, not tested]
- So a port number alone **does not prove** a session is paper. [Design
  proposal for this project: the port check in C.5 is one of several checks,
  never the only one.]
- **Typo warning.** One IBKR quick-start page is reported to list different port
  numbers. The API Settings page that should be authoritative could not be
  opened (HTTP 403), so the table above has **not** been checked against it.
  **UNVERIFIED.**

---

## B. Live market data

> **Roadmap only, not tested.** Nothing here has been tried. Fees and
> eligibility rules change; check IBKR's current pages.

### B.1 Subscriptions and delayed data

- Live (streaming) market data requires market data subscriptions.
  [From IBKR docs, not tested] (excerpt)
- Without subscriptions, free delayed data is available for US exchanges,
  usually described as delayed by about 15 to 20 minutes. **UNVERIFIED**: the
  exact delay and which exchanges are covered could not be confirmed.
- Delayed data works only with `reqMktData` and `reqHistoricalData`, not with
  tick-by-tick data. [From IBKR docs, not tested] (excerpt)
- Paid subscriptions cost extra monthly fees and may have account balance or
  equity requirements. **UNVERIFIED**: amounts and requirements not confirmed.
- Data that is visible in TWS is not necessarily available through the API
  (some subscriptions or user types may not cover API use). **UNVERIFIED.**

### B.2 Market data types

The client chooses a type with `reqMarketDataType` before requesting data; TWS
confirms a switch to a non-live type through the `marketDataType` callback.
[From IBKR docs, not tested] (excerpt)

| Type | Name | Meaning | Label |
|------|------|---------|-------|
| 1 | Live | Streaming real-time data; needs subscriptions | [From IBKR docs, not tested] (excerpt) |
| 2 | Frozen | The last values recorded at market close | [From IBKR docs, not tested] (excerpt) |
| 3 | Delayed | Falls back to delayed data when there is no live subscription; ignored if live data is available | [From IBKR docs, not tested] (excerpt) |
| 4 | Delayed frozen | Delayed "frozen" data for users without subscriptions | [From IBKR docs, not tested] (excerpt) |

[Design proposal for this project: request type 3 by default and record which
type was actually delivered, so nothing labelled "live" is ever based on
delayed data.]

### B.3 Market data for a paper account

- A paper user has no subscriptions of its own; the live user's real-time
  subscriptions can be shared with it. [From IBKR docs, not tested] (excerpt)
- **Where:** in the Client Portal's account settings, under the paper trading
  account section, by choosing to share real-time market data subscriptions.
  [From IBKR docs, not tested] (excerpt); the exact current menu path is
  **UNVERIFIED**.
- If the live and paper sessions run **at the same time**, both must be on the
  **same machine** for the paper session to receive live data. On different
  machines, the live session gets the data and the paper session gets delayed
  data or none. [From IBKR docs, not tested] (excerpt)
- A paper user set not to share receives delayed data, where available.
  [From IBKR docs, not tested] (excerpt)
- Market data cannot be shared while using IBKR's Web API. [From IBKR docs, not
  tested] (excerpt)

### B.4 Historical data pacing

A "pacing violation" occurs if any of these limits is broken.
[From IBKR docs, not tested] (excerpt)

- **Identical requests:** making the same historical request within 15 seconds.
- **Same contract:** six or more requests for the same contract, exchange and
  tick type within two seconds.
- **Overall rate:** more than 60 requests in any ten-minute period.
- **BID_ASK:** these requests count twice.

A third-party article says some limits apply only to small bars (30 seconds or
less) and mentions a cap of 50 simultaneous open requests. Neither appears in
the IBKR excerpt. **UNVERIFIED.**

[Design proposal for this project: a client-side rate limiter that stays well
under these limits, and caching of downloaded bars, which must stay git-ignored
like all market data.]

---

## C. How it would plug into this project

> **Roadmap only, not tested.** Everything in this section is a design
> proposal. None of it is built. It describes the repository as it is today
> (tag `stage-2e`).

### C.0 This would require changing the project's rules first

The repository's rules (`CLAUDE.md` section 3) currently say there must be **no
code path that connects to a real brokerage**, and the only broker is the
in-program simulation. The code enforces this:

- `OrderManager` (`src/trading_assistant/orders.py`) refuses any broker whose
  `is_simulated()` is not `True`, both before the confirmation prompt and again
  immediately before placing.
- The test `test_no_broker_or_network_code_anywhere` (`tests/test_orders.py`)
  fails if any module imports broker or network libraries such as `ib_async`.

Implementing this roadmap would therefore need a deliberate, reviewed decision
by the project owner to change those rules and tests. **This document does not
authorise that change.** [Design proposal for this project]

### C.1 Market data: a new provider

[Design proposal for this project]

- **Interface.** `MarketDataProvider` in `src/trading_assistant/data_provider.py`
  defines `list_symbols()` and `_load_bars(symbol, bar_size)`. The shared
  `get_bars()` then applies the same validation every provider gets (sorted
  New York timestamps, no duplicates, sane prices).
- **New class.** An `IBKRDataProvider` would implement those two methods with
  historical bar requests, respecting the pacing limits in B.4. Indicators,
  patterns, scoring, risk and backtesting would need **no** changes, because
  none of them know where data comes from.
- **`DATA_SOURCE`.** Today `DATA_SOURCE` accepts `synthetic` or `csv` (the
  `DataSource` enum in `config.py`), and `ibkr` is rejected with an error.
  Adding a third value would mean a new enum member and a branch in
  `create_provider()`. A test currently asserts that `ibkr` is rejected; it
  would be changed only as part of the decision in C.0.
- **Settings.** Host, port and client ID would be read from new environment
  variables via `python-dotenv`, never hardcoded. None exist today.

### C.2 Orders: a new broker

[Design proposal for this project]

- **Interface.** `Broker` in `src/trading_assistant/orders.py` defines
  `is_connected`, `is_simulated`, `account_id`, `account_snapshot`,
  `place_bracket(draft)`, `order_status(ids)` and `cancel(ids)`.
- **New class.** An IBKR paper broker would implement the same methods. It
  would map a validated `OrderDraft` (whole-cent prices, whole shares, already
  risk-checked) to a bracket order, and translate IBKR's order states into the
  project's `OrderStatus` values.
- **The model to follow.** `SimulatedBroker` in `src/trading_assistant/sim_broker.py`
  shows the expected shape: every order and status change is persisted in
  SQLite, rejections are recorded rather than raised past the user, partial
  fills are tracked, and `account_snapshot()` feeds the risk checks with real
  positions and P&L.
- **Keep the simulation.** The simulated broker should stay the default and
  stay usable without any IBKR setup, so tests and demos never need an account.

### C.3 Restoring the spread score

[Design proposal for this project]

- **What was removed.** Stage 2B removed the bid-ask spread scoring component,
  because CSV and synthetic data have no quotes; scoring now has 9 components.
- **What would come back.** With live or delayed quotes, a spread component
  could be added back.
- **Data type.** It would have to record the market data type it used (B.2).
  It should score as "unavailable" (excluded, as the scoring already does for
  missing inputs), never guessed, when no quote exists.

### C.4 Intraday strategies

[Design proposal for this project]

- **Today.** Opening range breakout and VWAP reclaim need 5-minute bars, so
  they are skipped on daily-only data such as the Stooq snapshot.
- **With IBKR.** Intraday historical bars from IBKR (B.4 pacing permitting)
  would let both run on real symbols, through the same provider interface
  (`BarSize.MIN_5`).

### C.5 Safety rules a real integration must add before any order

[Design proposal for this project] Every rule below must exist, with tests,
before a single order can be sent:

1. **Paper accounts only.** Refuse any account whose ID does not start with
   `DU`. Check the ID reported by the connected session, not a configured
   value. (The `DU` prefix itself is **UNVERIFIED**; see A.1.)
2. **Paper ports only.** Refuse the live ports 7496 and 4001. Allow only the
   configured paper port, and remember that a port alone does not prove a
   paper session (A.4).
3. **Read-only by default.** The connection opens read-only. Market data and
   account viewing never require order permission.
4. **Order entry disabled by default.** Order entry must be explicitly enabled
   in Settings, like `PAPER_ORDERS_ENABLED` today.
5. **Typed `YES` for every order,** after the full preview of symbol,
   direction, entry, stop, target, quantity, maximum loss, potential profit
   and reward/risk.
6. **Re-verify immediately before sending.** Check again that the account is a
   paper account and the session is still connected to it, right before each
   order is transmitted.
7. **Risk limits still apply.** Every order passes the existing risk checks,
   using the broker's real positions and P&L.
8. **Claude never touches orders.** The Claude analyst stays advisory only: it
   gets no tools, and the module that talks to Claude must not import order or
   broker code (an existing test checks this).
9. **Live-account trading stays unsupported.** No setting, flag or environment
   variable may enable it.

---

## D. Verification checklist

> **Roadmap only, not tested.** This is a checklist for whoever implements the
> integration. None of it has been done.

[Design proposal for this project]

### D.1 Test with mocks (automated, in CI)

- **Safety rules.** Every rule in C.5 has a test:
  - a `U…` account ID is refused;
  - ports 7496 and 4001 are refused;
  - order entry is off by default;
  - anything other than exactly `YES` sends nothing;
  - an account or session that changes between the confirmation and sending is
    caught;
  - a risk-limit violation is rejected.
- **Data provider.** Canned bar responses map to the project's DataFrame layout.
  Bad responses (gaps, duplicates, wrong time zone) give clear errors.
  Pacing-violation messages trigger the rate limiter.
- **Broker.** IBKR order states map to `OrderStatus`, including partial fills,
  rejections, cancellations and disconnects.
- **Market data type.** Delayed or frozen data is never labelled live.

### D.2 What only a real paper account can prove

- That the connection, login and port behave as A.2–A.4 describe.
- That the reported account ID really has the `DU` prefix.
- That bracket orders are accepted, and how fills, partial fills and
  cancellations are reported.
- What market data a paper user actually receives with and without shared
  subscriptions, and on one machine versus two.
- Real pacing behaviour.

Each of these should be recorded in `PROGRESS.md` as **verified on a paper
account, with the date**, never inferred from mocked tests.

### D.3 Keep IBKR out of CI

- **No credentials or network in CI.** CI has no IBKR credentials, account IDs
  or network access to IBKR. Tests use fakes like the existing `tests/fakes.py`.
- **Optional dependency.** Any IBKR library would be optional (an extra, not a
  core dependency), and its absence must not break the app or the tests.
- **Opt-in live tests.** Tests that need a real paper session are skipped
  unless explicitly enabled on the developer's own machine, and they never run
  in GitHub Actions.
- **Secret scan.** It keeps rejecting `.env`, API keys and account identifiers
  in tracked files.

---

## E. Risks and known unknowns

> **Roadmap only, not tested.** These are open questions, not findings.

**Risks** [Design proposal for this project]

- **Real money by mistake.** A misconfigured port, the wrong login, or a bug in
  the account check could put orders on a live account. This is why C.5 has
  several independent checks and why live trading must stay unsupported.
- **Paper is not real.** Paper fills are simulated by IBKR and may be more
  favourable than real ones. Paper results are not evidence of live
  performance.
- **Delayed data mistaken for live.** Signals or spread scores computed on
  delayed data would be stale.
- **Costs.** Market data subscriptions and possible account minimums cost
  money.
- **Licensing.** Data from IBKR is for the account holder's use. It must stay
  git-ignored and never be committed or redistributed.
- **Maintenance.** IBKR's API, menus and pages change; this guide was
  already partly based on a page IBKR marks as deprecated.

**UNVERIFIED (could not be confirmed on 2026-12-14)**

1. That a paper account requires a funded live account, and how to request it.
2. That paper credentials are separate from the live login.
3. That paper account IDs start with `DU`.
4. The current TWS menu path (File versus Edit → Global Configuration).
5. The trusted-IP / localhost-only setting.
6. The IB Gateway ports (4002 paper, 4001 live): seen only in search excerpts.
7. Port numbers on IBKR's current API Settings page, and which quick-start page
   has a typo.
8. Whether the login alone, rather than the port, decides paper versus live.
9. The length of the free delay (about 15 to 20 minutes) and which exchanges
   are covered.
10. Subscription fees and any balance or equity requirements.
11. Whether data visible in TWS is always available through the API.
12. The exact Client Portal menu path for sharing data with the paper user.
13. The third-party pacing details (small-bar scope, 50 open requests).
