"""One-off live check of the Claude integration (makes ONE real, billed API call).

Usage (from the project root, virtual environment active, credentials configured):

    python scripts/check_claude_analysis.py

It ranks synthetic candidates, sends the top two to Claude, and reports whether
the response passed schema validation and the numeric cross-check. It never
prints credentials. Automated tests never run this script.
"""

from __future__ import annotations

import sys

from trading_assistant.candidates import find_candidates
from trading_assistant.claude_analyst import ClaudeAnalyst, build_payload
from trading_assistant.config import load_settings
from trading_assistant.data_provider import SyntheticDataProvider


def main() -> int:
    settings = load_settings()
    analyst = ClaudeAnalyst(settings.anthropic)
    if not analyst.available:
        print("ANTHROPIC_MODEL is not set. See .env.example.")
        return 2
    provider = SyntheticDataProvider()
    report = find_candidates(provider, provider.list_symbols())
    payload = build_payload(
        report.candidates,
        data_source="synthetic",
        bars_ago=report.bars_ago,
        provider=provider,
        max_candidates=2,
    )
    print(f"Sending {len(payload['candidates'])} candidates to model {settings.anthropic.model}...")
    result = analyst.analyze(payload)
    print(f"Status: {result.status} (attempts: {result.attempts})")
    print(f"Request IDs: {', '.join(result.request_ids) or 'none'}")
    for issue in result.issues:
        print(f"  issue: {issue}")
    if result.response is not None and result.status == "verified":
        print(f"Overview: {result.response.overview}")
    return 0 if result.status == "verified" else 1


if __name__ == "__main__":
    sys.exit(main())
