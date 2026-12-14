"""Import DAILY bars for listed symbols from a local Stooq bulk snapshot.

Read-only on the snapshot and no network access. Example (from the project
root, virtual environment active):

    python scripts/import_stooq.py --symbols AAPL,MSFT,SPY
    python scripts/import_stooq.py --symbols-file my_watchlist.txt --min-bars 2500

Files are written to data/stooq/ (git-ignored). See docs/data.md.
"""

from __future__ import annotations

import sys

from trading_assistant.stooq_import import main

if __name__ == "__main__":
    sys.exit(main())
