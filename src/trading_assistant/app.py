"""Terminal menu for the trading assistant.

The menu is deliberately thin: it reads a choice, calls core logic, and prints
the result. Input and output functions are injected so the menu can be tested
without a terminal, and so a different UI (for example Streamlit) can reuse the
same core modules later.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from trading_assistant import __version__
from trading_assistant.config import ConfigError, DataSource, Settings, load_settings
from trading_assistant.logging_setup import configure_logging

logger = logging.getLogger(__name__)

InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]

BANNER = f"""\
==============================================================
  TRADING ASSISTANT v{__version__}  |  PAPER TRADING ONLY
  Educational research tool. Not financial advice.
=============================================================="""

QUIT_KEY = "12"


@dataclass(frozen=True)
class MenuItem:
    """One menu entry and the stage that implements it."""

    key: str
    label: str
    planned_stage: str
    needs_broker: bool = False


MENU_ITEMS: tuple[MenuItem, ...] = (
    MenuItem("1", "Scan Markets", "Stage 2A"),
    MenuItem("2", "View Trading Candidates", "Stage 8"),
    MenuItem("3", "Analyze Individual Stock", "Stage 8"),
    MenuItem("4", "View Technical Indicators", "Stage 3"),
    MenuItem("5", "Run Backtests", "Stage 7"),
    MenuItem("6", "Compare Strategies", "Stage 7"),
    MenuItem("7", "View Strategy Performance", "Stage 8"),
    MenuItem("8", "View Paper Trading Account", "Stage 2B", needs_broker=True),
    MenuItem("9", "Draft Paper Order", "Stage 8", needs_broker=True),
    MenuItem("10", "View Trade History", "Stage 8"),
    MenuItem("11", "Settings", "Stage 1"),
    MenuItem(QUIT_KEY, "Quit", "Stage 1"),
)

_ITEMS_BY_KEY = {item.key: item for item in MENU_ITEMS}


def render_menu() -> str:
    """Return the main menu as text."""
    lines = ["", "MAIN MENU"]
    lines += [f"  {item.key:>2}. {item.label}" for item in MENU_ITEMS]
    return "\n".join(lines)


def render_settings(settings: Settings) -> str:
    """Return a table of current settings with secrets masked."""
    summary = settings.safe_summary()
    width = max(len(name) for name in summary)
    lines = ["", "SETTINGS (read-only; edit .env to change)"]
    lines += [f"  {name:<{width}}  {value}" for name, value in summary.items()]
    return "\n".join(lines)


def handle_choice(choice: str, settings: Settings, output: OutputFn) -> bool:
    """Run one menu action.

    Returns:
        ``False`` when the user chose to quit, ``True`` otherwise.
    """
    item = _ITEMS_BY_KEY.get(choice.strip())
    if item is None:
        output(f"Invalid choice {choice.strip()!r}. Enter a number from 1 to {QUIT_KEY}.")
        return True
    if item.key == QUIT_KEY:
        output("Goodbye.")
        return False
    if item.key == "11":
        output(render_settings(settings))
        return True
    if item.needs_broker:
        output(
            f"{item.label}: IBKR not connected. Broker features arrive in Stage 2B "
            "(paper accounts only)."
        )
        return True
    output(f"{item.label}: not implemented yet (planned for {item.planned_stage}).")
    return True


def run(settings: Settings, input_fn: InputFn = input, output: OutputFn = print) -> None:
    """Run the interactive menu loop until the user quits or input ends."""
    output(BANNER)
    if settings.data_source is DataSource.IBKR:
        output(
            "Note: DATA_SOURCE=ibkr is not available yet (Stage 2B). "
            "Use DATA_SOURCE=synthetic or csv for now."
        )
    keep_going = True
    while keep_going:
        output(render_menu())
        try:
            choice = input_fn("Select an option: ")
        except EOFError:
            output("")
            break
        keep_going = handle_choice(choice, settings, output)


def main() -> int:
    """Console entry point: ``trading-assistant`` or ``python -m trading_assistant``."""
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(exc)
        return 1
    configure_logging(settings.log_level)
    logger.info("app_start version=%s data_source=%s", __version__, settings.data_source.value)
    try:
        run(settings)
    except KeyboardInterrupt:
        print("\nInterrupted. Goodbye.")
    return 0
