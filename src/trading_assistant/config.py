"""Application configuration loaded from environment variables.

Configuration is read from the process environment, optionally populated from a
local ``.env`` file via ``python-dotenv``. Nothing secret is hardcoded, and the
Anthropic API key is held as a :class:`pydantic.SecretStr` so it is never shown
by ``repr``, ``str`` or log output.

Safety rules enforced here (see CLAUDE.md, section 3):

* Only paper-trading ports are accepted. Known live ports (TWS 7496, IB Gateway
  4001) are always rejected, whatever other variables say.
* A non-default *paper* port needs an explicit opt-in
  (``IBKR_ALLOW_CUSTOM_PAPER_PORT=true``). The opt-in never enables live trading
  and never bypasses the ``DU`` paper-account check performed before an order.
* Order entry is disabled unless ``IBKR_ENABLE_ORDERS=true``. Even then, every
  order still requires a verified paper account and a typed ``YES``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

from trading_assistant.symbols import InvalidSymbolError, parse_symbol_list

#: Default paper-trading ports: TWS and IB Gateway.
PAPER_PORTS: frozenset[int] = frozenset({7497, 4002})
#: Default live-trading ports. Always refused.
LIVE_PORTS: frozenset[int] = frozenset({7496, 4001})

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})
_PLACEHOLDER_PREFIX = "your-"


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid.

    Messages name the offending variable but never include its value, so a
    misconfigured secret cannot leak into logs or the terminal.
    """


class DataSource(StrEnum):
    """Where market data comes from."""

    SYNTHETIC = "synthetic"
    CSV = "csv"
    IBKR = "ibkr"


class IBKRSettings(BaseModel):
    """Connection settings for Interactive Brokers (paper trading only)."""

    model_config = ConfigDict(frozen=True)

    host: str = "127.0.0.1"
    port: int = Field(default=7497, ge=1, le=65535)
    client_id: int = Field(default=1, ge=0)
    allow_custom_paper_port: bool = False
    enable_orders: bool = False

    @field_validator("port")
    @classmethod
    def _reject_live_ports(cls, port: int) -> int:
        if port in LIVE_PORTS:
            raise ValueError(
                f"port {port} is a live-trading port; only paper trading is supported "
                f"(paper ports: {sorted(PAPER_PORTS)})"
            )
        return port

    @model_validator(mode="after")
    def _require_opt_in_for_custom_port(self) -> IBKRSettings:
        """Require an explicit opt-in for non-default paper ports."""
        if self.port not in PAPER_PORTS and not self.allow_custom_paper_port:
            raise ValueError(
                f"port {self.port} is not a default paper port {sorted(PAPER_PORTS)}; "
                "set IBKR_ALLOW_CUSTOM_PAPER_PORT=true if your paper session uses it"
            )
        return self


class AnthropicSettings(BaseModel):
    """Settings for the Claude analyst. Both values are optional until Stage 5."""

    model_config = ConfigDict(frozen=True)

    api_key: SecretStr | None = None
    model: str | None = None

    @property
    def is_configured(self) -> bool:
        """True when both an API key and a model name are present.

        The analyst itself only requires a model: without a key, the SDK resolves
        credentials from its default chain (for example an `ant auth login` profile).
        """
        return self.api_key is not None and self.model is not None


class RiskSettings(BaseModel):
    """User-configurable risk limits. Percentages are expressed as 0-100."""

    model_config = ConfigDict(frozen=True)

    account_equity: float = Field(default=100_000.0, gt=0)
    risk_per_trade_pct: float = Field(default=1.0, gt=0, le=10)
    max_open_positions: int = Field(default=3, ge=1, le=50)
    max_daily_loss_pct: float = Field(default=3.0, gt=0, le=100)
    max_position_exposure_pct: float = Field(default=20.0, gt=0, le=100)
    #: Total market value of all positions; 100% means no leverage.
    max_total_exposure_pct: float = Field(default=100.0, gt=0, le=100)
    min_risk_reward: float = Field(default=1.5, gt=0, le=20)


class Settings(BaseModel):
    """Top-level application settings."""

    model_config = ConfigDict(frozen=True)

    data_source: DataSource = DataSource.SYNTHETIC
    csv_data_dir: Path = Path("data/sample")
    watchlist: tuple[str, ...] = ()
    synthetic_seed: int = 42
    ibkr: IBKRSettings = IBKRSettings()
    anthropic: AnthropicSettings = AnthropicSettings()
    risk: RiskSettings = RiskSettings()
    database_path: Path = Path("data/trading_assistant.db")
    output_dir: Path = Path("output")
    log_level: str = "INFO"
    log_file: Path = Path("logs/trading_assistant.log")

    @field_validator("log_level")
    @classmethod
    def _valid_log_level(cls, level: str) -> str:
        normalized = level.upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL")
        return normalized

    def safe_summary(self) -> dict[str, str]:
        """Return displayable settings with every secret masked."""
        return {
            "Data source": self.data_source.value,
            "CSV data directory": str(self.csv_data_dir),
            "Watchlist": ", ".join(self.watchlist) or "provider default",
            "Synthetic seed": str(self.synthetic_seed),
            "IBKR host": self.ibkr.host,
            "IBKR port": str(self.ibkr.port),
            "IBKR client ID": str(self.ibkr.client_id),
            "Custom paper port allowed": str(self.ibkr.allow_custom_paper_port),
            "Order entry enabled": str(self.ibkr.enable_orders),
            "Anthropic API key": "set"
            if self.anthropic.api_key
            else "not set (SDK default credentials, e.g. `ant auth login`)",
            "Anthropic model": self.anthropic.model or "not set",
            "Account equity": f"{self.risk.account_equity:,.2f}",
            "Risk per trade (%)": f"{self.risk.risk_per_trade_pct:g}",
            "Max open positions": str(self.risk.max_open_positions),
            "Max daily loss (%)": f"{self.risk.max_daily_loss_pct:g}",
            "Max exposure per stock (%)": f"{self.risk.max_position_exposure_pct:g}",
            "Max total exposure (%)": f"{self.risk.max_total_exposure_pct:g}",
            "Min reward/risk": f"{self.risk.min_risk_reward:g}",
            "Database path": str(self.database_path),
            "Output directory": str(self.output_dir),
            "Log level": self.log_level,
            "Log file": str(self.log_file),
        }


def _get(env: Mapping[str, str], name: str) -> str | None:
    """Return a stripped value, treating empty strings and placeholders as unset."""
    raw = env.get(name)
    if raw is None:
        return None
    value = raw.strip()
    if not value or value.lower().startswith(_PLACEHOLDER_PREFIX):
        return None
    return value


def _parse_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    value = _get(env, name)
    if value is None:
        return default
    lowered = value.lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    raise ConfigError(f"{name} must be a boolean (true/false)")


def _put(target: dict[str, Any], key: str, env: Mapping[str, str], name: str) -> None:
    """Copy an environment value into ``target`` if it is set."""
    value = _get(env, name)
    if value is not None:
        target[key] = value


# Maps pydantic field locations back to environment variable names for errors.
_ENV_NAMES: dict[tuple[str, ...], str] = {
    ("data_source",): "DATA_SOURCE",
    ("csv_data_dir",): "CSV_DATA_DIR",
    ("synthetic_seed",): "SYNTHETIC_SEED",
    ("database_path",): "DATABASE_PATH",
    ("output_dir",): "OUTPUT_DIR",
    ("log_level",): "LOG_LEVEL",
    ("log_file",): "LOG_FILE",
    ("ibkr", "host"): "IBKR_HOST",
    ("ibkr", "port"): "IBKR_PORT",
    ("ibkr", "client_id"): "IBKR_CLIENT_ID",
    ("ibkr",): "IBKR_PORT",
    ("anthropic", "api_key"): "ANTHROPIC_API_KEY",
    ("anthropic", "model"): "ANTHROPIC_MODEL",
    ("risk", "account_equity"): "ACCOUNT_EQUITY",
    ("risk", "risk_per_trade_pct"): "RISK_PER_TRADE_PCT",
    ("risk", "max_open_positions"): "MAX_OPEN_POSITIONS",
    ("risk", "max_daily_loss_pct"): "MAX_DAILY_LOSS_PCT",
    ("risk", "max_position_exposure_pct"): "MAX_POSITION_EXPOSURE_PCT",
    ("risk", "max_total_exposure_pct"): "MAX_TOTAL_EXPOSURE_PCT",
    ("risk", "min_risk_reward"): "MIN_RISK_REWARD",
}


def _format_validation_error(exc: ValidationError) -> str:
    """Describe validation failures without echoing any input values."""
    lines = []
    for error in exc.errors(include_input=False, include_url=False):
        loc = tuple(str(part) for part in error["loc"])
        name = _ENV_NAMES.get(loc, ".".join(loc) or "configuration")
        message = str(error["msg"]).removeprefix("Value error, ")
        lines.append(f"{name}: {message}")
    return "Invalid configuration:\n  " + "\n  ".join(lines)


def load_settings(
    env: Mapping[str, str] | None = None,
    *,
    dotenv_path: Path | None = None,
) -> Settings:
    """Build :class:`Settings` from environment variables.

    Args:
        env: Variables to read. When ``None``, a ``.env`` file is loaded (without
            overriding variables already set) and ``os.environ`` is used. Tests
            pass an explicit mapping so they never depend on the real environment.
        dotenv_path: Optional explicit ``.env`` location; only used when ``env`` is
            ``None``.

    Raises:
        ConfigError: If any value is invalid. The message never contains values.
    """
    if env is None:
        load_dotenv(dotenv_path=dotenv_path, override=False)
        env = os.environ

    ibkr: dict[str, Any] = {
        "allow_custom_paper_port": _parse_bool(env, "IBKR_ALLOW_CUSTOM_PAPER_PORT", False),
        "enable_orders": _parse_bool(env, "IBKR_ENABLE_ORDERS", False),
    }
    _put(ibkr, "host", env, "IBKR_HOST")
    _put(ibkr, "port", env, "IBKR_PORT")
    _put(ibkr, "client_id", env, "IBKR_CLIENT_ID")

    anthropic: dict[str, Any] = {}
    _put(anthropic, "api_key", env, "ANTHROPIC_API_KEY")
    _put(anthropic, "model", env, "ANTHROPIC_MODEL")

    risk: dict[str, Any] = {}
    _put(risk, "account_equity", env, "ACCOUNT_EQUITY")
    _put(risk, "risk_per_trade_pct", env, "RISK_PER_TRADE_PCT")
    _put(risk, "max_open_positions", env, "MAX_OPEN_POSITIONS")
    _put(risk, "max_daily_loss_pct", env, "MAX_DAILY_LOSS_PCT")
    _put(risk, "max_position_exposure_pct", env, "MAX_POSITION_EXPOSURE_PCT")
    _put(risk, "max_total_exposure_pct", env, "MAX_TOTAL_EXPOSURE_PCT")
    _put(risk, "min_risk_reward", env, "MIN_RISK_REWARD")

    data: dict[str, Any] = {"ibkr": ibkr, "anthropic": anthropic, "risk": risk}
    data_source = _get(env, "DATA_SOURCE")
    if data_source is not None:
        data["data_source"] = data_source.lower()
    _put(data, "csv_data_dir", env, "CSV_DATA_DIR")
    _put(data, "synthetic_seed", env, "SYNTHETIC_SEED")
    watchlist = _get(env, "WATCHLIST")
    if watchlist is not None:
        try:
            data["watchlist"] = parse_symbol_list(watchlist)
        except InvalidSymbolError:
            raise ConfigError(
                "WATCHLIST must be comma-separated ticker symbols "
                "(letters, digits, '.' or '-', up to 10 characters)"
            ) from None
    _put(data, "database_path", env, "DATABASE_PATH")
    _put(data, "output_dir", env, "OUTPUT_DIR")
    _put(data, "log_level", env, "LOG_LEVEL")
    _put(data, "log_file", env, "LOG_FILE")

    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(exc)) from None
