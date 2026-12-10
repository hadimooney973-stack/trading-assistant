# Trading Assistant

> **PAPER TRADING ONLY. Educational research project. Not financial advice.**

A menu-driven quantitative trading research assistant in Python. It scans for
day-trading candidates, computes technical indicators and rule-based chart
patterns with its own implementations, scores setups with transparent metrics,
sizes positions under strict risk limits, and asks Anthropic Claude to explain
and critique the results. Interactive Brokers provides market data and paper
trading.

This README is a placeholder while the project is being built in stages; the
full documentation arrives in Stage 9. See [PROGRESS.md](PROGRESS.md) for status.

## Quick start

Requires Python 3.11 or newer.

```bash
git clone <your-repo-url> trading-assistant
cd trading-assistant
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # optional: the defaults run with synthetic data

python -m trading_assistant  # start the menu
# or
trading-assistant
```

## Development

```bash
pytest                          # tests (no IBKR or Anthropic credentials needed)
ruff check . && ruff format --check .
mypy
python scripts/scan_secrets.py  # secret scan of tracked and staged files
```

## License

MIT (license file added in Stage 9).
