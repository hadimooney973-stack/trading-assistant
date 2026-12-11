"""Shared test fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test in a temporary directory.

    Relative default paths (database, logs, output) then land in ``tmp_path``,
    never in the project tree.
    """
    monkeypatch.chdir(tmp_path)
