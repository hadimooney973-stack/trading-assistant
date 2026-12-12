"""Smoke tests for configuration loading and the Stage 1 menu.

Every test passes an explicit environment mapping, so results never depend on
the developer's real environment or ``.env`` file, and no credentials are needed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from trading_assistant.app import MENU_ITEMS, handle_choice, render_menu, run
from trading_assistant.config import (
    ConfigError,
    DataSource,
    Settings,
    load_settings,
)

FAKE_KEY = "sk-test-not-a-real-key-123456"


def test_defaults_are_safe() -> None:
    settings = load_settings({})
    assert settings.data_source is DataSource.SYNTHETIC
    assert settings.paper.orders_enabled is False  # simulated order entry off by default
    assert settings.anthropic.is_configured is False


def test_reads_values_from_env() -> None:
    settings = load_settings(
        {
            "DATA_SOURCE": "CSV",
            "CSV_DATA_DIR": "my/csv",
            "PAPER_ORDERS_ENABLED": "true",
            "ANTHROPIC_API_KEY": FAKE_KEY,
            "ANTHROPIC_MODEL": "some-model-id",
            "ACCOUNT_EQUITY": "25000",
            "RISK_PER_TRADE_PCT": "0.5",
            "LOG_LEVEL": "debug",
        }
    )
    assert settings.data_source is DataSource.CSV
    assert settings.csv_data_dir == Path("my/csv")
    assert settings.paper.orders_enabled is True
    assert settings.anthropic.is_configured is True
    assert settings.risk.account_equity == 25_000
    assert settings.risk.risk_per_trade_pct == 0.5
    assert settings.log_level == "DEBUG"


def test_invalid_data_source_rejected() -> None:
    with pytest.raises(ConfigError, match="DATA_SOURCE"):
        load_settings({"DATA_SOURCE": "yahoo"})


@pytest.mark.parametrize("value", ["ibkr", "broker", "live"])
def test_only_local_data_sources_exist(value: str) -> None:
    # There is no brokerage data source; anything but synthetic or csv is an error.
    with pytest.raises(ConfigError, match="DATA_SOURCE"):
        load_settings({"DATA_SOURCE": value})


def test_former_broker_variables_are_ignored() -> None:
    settings = load_settings({"IBKR_PORT": "7496", "IBKR_ENABLE_ORDERS": "true"})
    assert settings.paper.orders_enabled is False
    assert not hasattr(settings, "ibkr")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ACCOUNT_EQUITY", "-5"),
        ("RISK_PER_TRADE_PCT", "50"),
        ("MAX_OPEN_POSITIONS", "0"),
        ("MAX_DAILY_LOSS_PCT", "0"),
        ("MAX_POSITION_EXPOSURE_PCT", "150"),
        ("SYNTHETIC_SEED", "not-a-number"),
        ("LOG_LEVEL", "LOUD"),
    ],
)
def test_invalid_values_name_the_variable(name: str, value: str) -> None:
    with pytest.raises(ConfigError, match=name):
        load_settings({name: value})


def test_invalid_boolean_rejected() -> None:
    with pytest.raises(ConfigError, match="PAPER_ORDERS_ENABLED"):
        load_settings({"PAPER_ORDERS_ENABLED": "maybe"})


def test_placeholders_and_blanks_are_treated_as_unset() -> None:
    settings = load_settings(
        {
            "ANTHROPIC_API_KEY": "your-anthropic-api-key-here",
            "ANTHROPIC_MODEL": "   ",
        }
    )
    assert settings.anthropic.api_key is None
    assert settings.anthropic.model is None


def test_api_key_never_appears_in_output() -> None:
    settings = load_settings({"ANTHROPIC_API_KEY": FAKE_KEY})
    assert FAKE_KEY not in repr(settings)
    assert FAKE_KEY not in str(settings)
    assert FAKE_KEY not in str(settings.safe_summary())
    assert settings.safe_summary()["Anthropic API key"] == "set"


def test_error_messages_do_not_echo_values() -> None:
    secret_like = "sk-oops-secret-value"
    with pytest.raises(ConfigError) as info:
        load_settings({"ANTHROPIC_API_KEY": FAKE_KEY, "SYNTHETIC_SEED": secret_like})
    assert secret_like not in str(info.value)
    assert FAKE_KEY not in str(info.value)


def test_env_example_contains_only_placeholders() -> None:
    example = Path(__file__).resolve().parents[1] / ".env.example"
    values = dict(
        line.split("=", 1)
        for line in example.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    )
    assert values["ANTHROPIC_API_KEY"].startswith("your-")
    assert values["PAPER_ORDERS_ENABLED"] == "false"
    assert not any(key.startswith("IBKR") for key in values)
    # The example file must itself be a valid, safe configuration.
    settings = load_settings(values)
    assert settings.paper.orders_enabled is False
    assert settings.anthropic.api_key is None


# --- Stage 1 menu smoke tests -------------------------------------------------


def test_menu_lists_all_twelve_items() -> None:
    assert [item.key for item in MENU_ITEMS] == [str(n) for n in range(1, 13)]
    text = render_menu()
    assert "Scan Markets" in text
    assert "Quit" in text


def test_quit_and_invalid_choice() -> None:
    out: list[str] = []
    settings = Settings()
    assert handle_choice("12", settings, out.append) is False
    assert handle_choice("99", settings, out.append) is True
    assert "Invalid choice" in out[-1]


def test_account_item_shows_simulated_account() -> None:
    out: list[str] = []
    assert handle_choice("8", Settings(), out.append, lambda _p: "") is True
    assert any("SIMULATED PAPER ACCOUNT" in line for line in out)


def test_settings_view_masks_secret() -> None:
    out: list[str] = []
    settings = load_settings({"ANTHROPIC_API_KEY": FAKE_KEY})
    handle_choice("11", settings, out.append, lambda _p: "")
    assert FAKE_KEY not in out[-1]
    assert "Anthropic API key" in out[-1]


def test_run_loop_until_quit() -> None:
    inputs = iter(["1", "11", "", "12"])  # "" answers the Settings toggle prompt
    out: list[str] = []
    run(Settings(), input_fn=lambda _prompt: next(inputs), output=out.append)
    assert out[-1] == "Goodbye."


def test_run_loop_handles_end_of_input() -> None:
    def no_input(_prompt: str) -> str:
        raise EOFError

    out: list[str] = []
    run(Settings(), input_fn=no_input, output=out.append)
    assert "SIMULATED TRADING ONLY" in out[0]


# --- Stage 2A settings --------------------------------------------------------


def test_watchlist_parsed_and_normalized() -> None:
    settings = load_settings({"WATCHLIST": " aapl, msft  brk.b,AAPL "})
    assert settings.watchlist == ("AAPL", "MSFT", "BRK.B")
    assert load_settings({}).watchlist == ()


def test_invalid_watchlist_rejected() -> None:
    with pytest.raises(ConfigError, match="WATCHLIST"):
        load_settings({"WATCHLIST": "AAPL,../etc"})


def test_synthetic_seed() -> None:
    assert load_settings({"SYNTHETIC_SEED": "123"}).synthetic_seed == 123
    with pytest.raises(ConfigError, match="SYNTHETIC_SEED"):
        load_settings({"SYNTHETIC_SEED": "abc"})
