"""Scan tracked and staged files (and optionally Git history) for secrets.

Usage (from the project root):

    python scripts/scan_secrets.py            # tracked + staged files
    python scripts/scan_secrets.py --history  # also every commit in history

Exits with status 1 if anything suspicious is found. Matches are reported by
file and line number only; the matched text is never printed.
Dependency-free on purpose so it runs anywhere, including CI.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

PATTERNS: dict[str, re.Pattern[str]] = {
    "Anthropic API key": re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    "OpenAI-style key": re.compile(r"\bsk-[A-Za-z0-9]{32,}\b"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "Private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "Assigned secret": re.compile(
        r"(?i)\b(api_key|apikey|secret|password|passwd|token)\b\s*[:=]\s*['\"]?"
        r"(?!your-|<|\$|os\.|env|none|null|false|true|\"\"|'')[A-Za-z0-9_\-/+]{16,}"
    ),
}

FORBIDDEN_FILES = re.compile(r"(^|/)\.env($|\.(?!example$))")
# Market data must never be committed: raw Stooq files, import metadata, and
# anything under data/ except the placeholder and the synthetic samples.
MARKET_DATA = re.compile(r"(\.us\.txt$)|((^|/)IMPORT_METADATA\.json$)")
ALLOWED_DATA = re.compile(r"^data/(\.gitkeep|sample/.+)$")


def is_market_data(path: str) -> bool:
    """True for files that look like imported or downloaded market data."""
    if MARKET_DATA.search(path):
        return True
    return path.startswith("data/") and not ALLOWED_DATA.match(path)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, errors="replace"
    ).stdout


def _scan_text(label: str, text: str) -> list[str]:
    findings = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for name, pattern in PATTERNS.items():
            if pattern.search(line):
                findings.append(f"{label}:{lineno}: possible {name}")
    return findings


def scan_working_files() -> list[str]:
    """Scan every tracked file plus staged changes."""
    findings: list[str] = []
    paths = set(_git("ls-files", "-z").split("\0")) | set(
        _git("diff", "--cached", "--name-only", "-z").split("\0")
    )
    for path in sorted(p for p in paths if p):
        if FORBIDDEN_FILES.search(path):
            findings.append(f"{path}: environment file must not be tracked")
            continue
        if is_market_data(path):
            findings.append(f"{path}: market data must not be committed")
            continue
        if path == "scripts/scan_secrets.py":
            continue  # contains the patterns themselves
        try:
            staged = _git("show", f":{path}")
        except subprocess.CalledProcessError:
            continue  # staged deletion
        findings += _scan_text(path, staged)
    return findings


def scan_history() -> list[str]:
    """Scan the patch of every commit reachable from any ref."""
    findings: list[str] = []
    try:
        log = _git("log", "--all", "-p", "--no-color", "--", ".", ":!scripts/scan_secrets.py")
    except subprocess.CalledProcessError:
        return findings  # no commits yet
    added = "\n".join(line for line in log.splitlines() if line.startswith("+"))
    findings += _scan_text("history", added)
    names = _git("log", "--all", "--name-only", "--pretty=format:")
    findings += [
        f"history: {name}: environment file was committed"
        for name in set(names.splitlines())
        if name and FORBIDDEN_FILES.search(name)
    ]
    findings += [
        f"history: {name}: market data was committed"
        for name in set(names.splitlines())
        if name and is_market_data(name)
    ]
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--history", action="store_true", help="also scan full Git history")
    args = parser.parse_args()

    findings = scan_working_files()
    if args.history:
        findings += scan_history()
    if findings:
        print("SECRET SCAN FAILED:")
        for finding in findings:
            print(f"  {finding}")
        return 1
    scope = "tracked files and staged changes"
    if args.history:
        scope += " and Git history"
    print(f"Secret scan passed: no secrets found in {scope}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
