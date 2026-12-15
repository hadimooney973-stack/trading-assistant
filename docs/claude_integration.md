# Claude integration

> **Status: implemented, not verified.** Every test mocks the Claude API. No
> real API call has been made in this project, so it is not known whether the
> live service accepts the request and returns answers that pass the
> cross-check.

Code: `src/trading_assistant/claude_analyst.py`. Claude is an **advisory
analyst**: it explains and critiques setups that Python has already detected,
measured, scored and ranked.

## What Claude can and cannot do

| Claude can | Claude cannot |
|------------|---------------|
| Explain each setup in plain language | Calculate indicators, levels, sizes or scores |
| Point out weaknesses, risks, conflicting indicators | Change entry, stop-loss, target, score or Python rank |
| Explain why a candidate may be unsuitable | Submit, modify or cancel orders (it receives no tools) |
| Give its own subjective order and a confidence label | Affect position size: its confidence is never used in any calculation |

## Flow

```
ranked candidates (Python)
   -> build_payload: compact, rounded JSON (top 5 by default)
   -> messages.create with output_config.format = JSON schema, no tools
   -> Pydantic validation (AnalysisResponse, extra fields forbidden)
   -> structural checks (each candidate_id once, symbols match, ranks 1..N)
   -> numeric cross-check
   -> pass: "verified" | fail: retry once with the problem list | fail again: "rejected"
```

Only a `verified` analysis is shown. A `rejected` one shows its validation
issues and the Python results alone. API failures (authentication, permission,
unknown model, rate limit after retries, timeouts, network errors, server
errors) and refusals produce `unavailable` with a safe message. Messages never
include credentials.

## Payload

Per candidate: Python rank, symbol, pattern, timeframe, signal bar, bars ago;
levels (trigger, entry, stop, target, risk, reward, R/R, effective R/R); total
score and every component (raw value, sub-score, weight, availability);
indicator snapshot; **derived values precomputed in Python** (stop and target
distance %, close vs SMA/VWAP %, distance to overhead resistance, ATR % of
price); confidence inputs; evidence lines; and a short price/volume summary
(1/5/20-day change, 20-day high/low, volume vs 20-day average). No raw bar
history is sent.

Numbers are rounded for display: 0 dp at 1000 and above, 2 dp at 1 and above,
4 dp below 1.

## Numeric cross-check

Claude must copy numbers from the payload and list each in `cited_numbers`
with its dotted path (for example `levels.entry` or `indicators.rsi`).

- **Citations**: the path must exist in that candidate's payload, and the value
  must match at the precision Claude wrote.
- **Free text**: every number in every text field is extracted (handling `$`,
  thousands separators, `%`, `K`/`M`/`B` suffixes; dates, times and candidate IDs
  are ignored). Each must match, at the precision written, one of the following:
  - a value in that candidate's payload, including numbers inside its evidence lines;
  - a context value;
  - a documented parameter (indicator windows, pattern thresholds, scoring curve
    points, RSI 30/70 bands);
  - a small count (0–10) or a year.

  "66.6" matches 66.62 and "20M" matches 20,158,834, but "21" does not match 20.1.
- Any mismatch fails the response. The retry message lists the problems.

**Limitations of the check**

- It verifies that numbers come from the data, not that the prose is sound. A
  number can be quoted correctly but described wrongly; that is why the analysis
  is labelled subjective.
- A number matching a *different* field (for example a coincidentally equal
  value) passes the free-text check. The cited-number check is per-field.

## Configuration

| Variable | Purpose |
|----------|---------|
| `ANTHROPIC_MODEL` | Model ID (required to enable analysis; `.env.example` suggests `claude-opus-5-5`). |
| `ANTHROPIC_API_KEY` | Optional. Without it, the SDK uses its default credential chain, for example a sign-in made with Anthropic's CLI (`ant auth login`). |

Client settings: 180 s timeout, the SDK's built-in retries (2) for transient
errors, `max_tokens` 16,000. Calls are made only when the user answers `y` in
menu 2 or 3, because each call is billed.

## Verification status

**Implemented, not verified.** All behaviour is covered by mocked tests (`tests/test_claude_analyst.py`,
`tests/test_app.py`); automated tests never call the API.
`scripts/check_claude_analysis.py` makes **one** real, billed call to confirm
the live integration end to end once credentials are configured; it has not
been run yet.
