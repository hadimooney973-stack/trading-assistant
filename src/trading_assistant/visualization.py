"""matplotlib charts saved as PNG files. No trading calculations happen here.

Every function takes data that other modules already computed and writes one
PNG under ``<OUTPUT_DIR>/charts`` (git-ignored). Charts are built with the
object API (``matplotlib.figure.Figure``), so no global ``pyplot`` state or GUI
backend is involved and they render headless (CI, SSH).

Design rules (light theme):

* Categorical colors come from a fixed, colour-blind-validated order (slots 1-3:
  blue, orange, aqua), and a series keeps its color everywhere. Status colors
  carry meaning only (stop and losses red, targets and wins green), always paired
  with a text label and a distinct marker shape.
* One y-axis per panel. Different measures (price, volume, RSI; equity,
  drawdown) get stacked panels on a shared x-axis, never a second y-scale.
* 2 px lines, markers at least 8 px with a white ring, solid hairline grids,
  recessive axes, text in neutral inks (never the series color).
* Titles state what is plotted; caveats (synthetic data, past results) are
  printed on the chart itself.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter

from trading_assistant.backtesting import BacktestResult, Trade
from trading_assistant.data_provider import BarSize
from trading_assistant.indicators import IndicatorConfig, compute_indicators
from trading_assistant.patterns import PatternName, PatternResult

# --- Palette (validated with the data-viz palette checker, light mode) ----------

SURFACE = "#ffffff"
INK = "#191919"
INK_SECONDARY = "#666666"
GRID = "#e7e7e7"
AXIS = "#c2c2c2"
SERIES = ("#257de0", "#f47230", "#00b894")  # slots 1-3: blue, orange, aqua
NEUTRAL_FILL = "#c2c2c2"
GOOD = "#0aac23"
CRITICAL = "#dc3c3d"

#: Fixed marker per pattern (shape is the secondary encoding; color is ink).
PATTERN_MARKERS: dict[PatternName, str] = {
    PatternName.BREAKOUT: "^",
    PatternName.BULL_FLAG: "P",
    PatternName.OPENING_RANGE_BREAKOUT: "s",
    PatternName.MA_CROSSOVER: "D",
    PatternName.VOLUME_SPIKE: "v",
    PatternName.VWAP_RECLAIM: "o",
}

#: matplotlib types rcParams keys as a Literal union; Any keeps this readable.
_RC: Any = {
    "font.family": "sans-serif",
    "font.size": 9,
    "axes.edgecolor": AXIS,
    "axes.labelcolor": INK_SECONDARY,
    "axes.titlecolor": INK,
    "xtick.color": INK_SECONDARY,
    "ytick.color": INK_SECONDARY,
    "legend.frameon": False,
    "legend.labelcolor": INK_SECONDARY,
}

DEFAULT_DPI = 150


def charts_dir(output_dir: Path) -> Path:
    """``<output_dir>/charts``, created if needed."""
    path = Path(output_dir) / "charts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")


def _figure(height_ratios: Sequence[float], size: tuple[float, float]) -> tuple[Figure, list[Axes]]:
    import matplotlib as mpl

    with mpl.rc_context(_RC):
        fig = Figure(figsize=size, facecolor=SURFACE, layout="constrained")
        axes = fig.subplots(
            len(height_ratios), 1, sharex=True, gridspec_kw={"height_ratios": list(height_ratios)}
        )
    axes_list = list(np.atleast_1d(axes))
    for ax in axes_list:
        _style_axes(ax)
    return fig, axes_list


def _style_axes(ax: Axes) -> None:
    ax.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(AXIS)
        ax.spines[side].set_linewidth(0.8)
    ax.grid(True, axis="y", color=GRID, linewidth=0.8, linestyle="-")
    ax.set_axisbelow(True)
    ax.tick_params(colors=INK_SECONDARY, labelsize=8, length=3)


def _title(fig: Figure, title: str, subtitle: str) -> None:
    fig.suptitle(title, x=0.01, ha="left", fontsize=11, color=INK, fontweight="bold")
    fig.axes[0].set_title(subtitle, loc="left", fontsize=8.5, color=INK_SECONDARY, pad=6)


def _save(fig: Figure, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=DEFAULT_DPI, facecolor=SURFACE)
    return path


def _position_axis(ax: Axes, index: pd.DatetimeIndex, intraday: bool, ticks: int = 7) -> None:
    """Label integer bar positions with dates, so nights and weekends leave no gaps."""
    n = len(index)
    if n == 0:
        return
    positions = np.linspace(0, n - 1, min(ticks, n)).round().astype(int)
    fmt = "%m-%d %H:%M" if intraday else "%Y-%m-%d"
    ax.set_xticks(positions)
    ax.set_xticklabels([index[p].strftime(fmt) for p in positions], rotation=0)
    ax.set_xlim(-1, n)


def _end_label(ax: Axes, x: float, y: float, text: str) -> None:
    ax.annotate(
        text,
        (x, y),
        xytext=(6, 0),
        textcoords="offset points",
        va="center",
        fontsize=7.5,
        color=INK_SECONDARY,
        annotation_clip=False,
    )


# --- Price, volume, RSI ---------------------------------------------------------------


def plot_price_chart(
    bars: pd.DataFrame,
    symbol: str,
    timeframe: BarSize,
    output_dir: Path,
    *,
    patterns: Sequence[PatternResult] = (),
    levels: PatternResult | None = None,
    trades: Sequence[Trade] = (),
    last_n: int | None = None,
    caveat: str = "",
) -> Path:
    """Price with moving averages (and VWAP intraday), volume, and RSI panels.

    ``patterns`` are marked where they fired; ``levels`` draws one setup's entry,
    stop and target; ``trades`` marks backtest entries and exits. Only the last
    ``last_n`` bars are shown (indicators are computed on the full history first,
    so the window does not change their values).
    """
    if bars.empty:
        raise ValueError("no bars to plot")
    frame = compute_indicators(bars, IndicatorConfig())
    if last_n is None:
        last_n = 156 if timeframe.is_intraday else 160
    view = frame.iloc[-last_n:]
    index = pd.DatetimeIndex(view.index)
    x = np.arange(len(view))
    pos = {ts: i for i, ts in enumerate(index)}

    fig, (ax_p, ax_v, ax_r) = _figure((3.2, 1.0, 1.1), (10, 6.6))
    ax_p.plot(x, view["close"], color=INK, linewidth=1.4, label="Close", solid_capstyle="round")
    overlays = [("sma_20", "SMA 20"), ("sma_50", "SMA 50")]
    if timeframe.is_intraday and "vwap" in view:
        overlays.append(("vwap", "Session VWAP"))
    for (column, label), color in zip(overlays, SERIES, strict=False):
        if column not in view or not view[column].notna().any():
            continue
        # Session VWAP resets every session: draw each session separately so the
        # line does not bridge the overnight gap.
        sessions = pd.DatetimeIndex(view.index).normalize() if column == "vwap" else None
        segments = (
            [np.flatnonzero(sessions == day) for day in sessions.unique()]
            if sessions is not None
            else [x]
        )
        for k, seg in enumerate(segments):
            ax_p.plot(
                seg,
                view[column].to_numpy()[seg],
                color=color,
                linewidth=2,
                label=label if k == 0 else "_nolegend_",
                solid_capstyle="round",
                solid_joinstyle="round",
            )

    for p in patterns:
        i = pos.get(pd.Timestamp(p.detected_at))
        if i is None:
            continue
        ax_p.scatter(
            [i],
            [p.entry],
            marker=PATTERN_MARKERS[p.pattern],
            s=70,
            color=INK,
            edgecolors=SURFACE,
            linewidths=1.5,
            zorder=5,
            label=p.pattern.value.replace("_", " "),
        )

    if levels is not None:
        # Span at least the last 20 bars so short-lived levels stay visible.
        start = min(pos.get(pd.Timestamp(levels.detected_at), 0), max(len(view) - 20, 0))
        for value, color, name in (
            (levels.target, GOOD, "target"),
            (levels.entry, INK_SECONDARY, "entry"),
            (levels.stop_loss, CRITICAL, "stop"),
        ):
            ax_p.hlines(
                value,
                start,
                len(view) - 1,
                colors=color,
                linewidth=1.2,
                linestyles=(0, (4, 3)),
                zorder=3,
            )
            _end_label(ax_p, len(view) - 1, value, f"{name} {value:,.2f}")

    for t in trades:
        i_in = pos.get(pd.Timestamp(t.entry_time))
        i_out = pos.get(pd.Timestamp(t.exit_time))
        if i_in is not None:
            ax_p.scatter(
                [i_in],
                [t.entry_price],
                marker="^",
                s=64,
                color=INK,
                edgecolors=SURFACE,
                linewidths=1.5,
                zorder=6,
                label="trade entry",
            )
        if i_out is not None:
            won = t.net_pnl > 0
            ax_p.scatter(
                [i_out],
                [t.exit_price],
                marker="o" if won else "X",
                s=64,
                color=GOOD if won else CRITICAL,
                edgecolors=SURFACE,
                linewidths=1.5,
                zorder=6,
                label="exit (win)" if won else "exit (loss)",
            )

    handles, labels = ax_p.get_legend_handles_labels()
    unique = dict(zip(labels, handles, strict=True))
    ax_p.legend(unique.values(), unique.keys(), loc="upper left", fontsize=7.5, ncol=4)
    ax_p.set_ylabel("Price")
    low, high = ax_p.get_ylim()
    ax_p.set_ylim(low, high + (high - low) * 0.22)  # headroom so the legend never covers data

    ax_v.bar(x, view["volume"], width=0.8, color=NEUTRAL_FILL, linewidth=0)
    ax_v.set_ylabel("Volume")
    ax_v.yaxis.set_major_formatter(_compact)

    ax_r.plot(x, view["rsi_14"], color=SERIES[0], linewidth=2)
    for level in (30, 70):
        ax_r.axhline(level, color=AXIS, linewidth=0.8)
        _end_label(ax_r, len(view) - 1, level, str(level))
    ax_r.set_ylim(0, 100)
    ax_r.set_yticks([0, 50, 100])
    ax_r.set_ylabel("RSI 14")
    _position_axis(ax_r, index, timeframe.is_intraday)

    first, last = index[0], index[-1]
    span = f"{first:%Y-%m-%d} to {last:%Y-%m-%d}"
    _title(
        fig,
        f"{symbol} {timeframe.value}: close, moving averages, volume and RSI",
        f"{span}, {len(view)} bars" + (f". {caveat}" if caveat else ""),
    )
    name = f"{symbol}_{timeframe.value}_price_{_stamp()}.png"
    return _save(fig, charts_dir(output_dir) / name)


def _compact_format(value: float, _pos: int) -> str:
    magnitude = abs(value)
    if magnitude >= 1e9:
        return f"{value / 1e9:.0f}B"
    if magnitude >= 1e6:
        return f"{value / 1e6:.0f}M"
    if magnitude >= 1e3:
        return f"{value / 1e3:.0f}K"
    return f"{value:.0f}"


_compact = FuncFormatter(_compact_format)


# --- Equity and drawdown --------------------------------------------------------------


def drawdown_series(equity: pd.Series) -> pd.Series:
    """Percentage below the running peak (0 at new highs, negative below)."""
    peak = equity.cummax()
    return (equity / peak - 1.0) * 100.0


def plot_equity_curve(result: BacktestResult, output_dir: Path, caveat: str = "") -> Path:
    """Equity curve with buy-and-hold context in the title, and a drawdown panel."""
    equity = result.equity
    if equity.empty:
        raise ValueError("no equity curve to plot")
    daily = equity.groupby(pd.DatetimeIndex(equity.index).normalize()).last()
    x = np.arange(len(daily))
    dd = drawdown_series(daily)
    fig, (ax_e, ax_d) = _figure((3, 1.2), (10, 5.4))
    ax_e.plot(x, daily.to_numpy(), color=SERIES[0], linewidth=2, solid_capstyle="round")
    start_capital = result.config.starting_capital
    ax_e.axhline(start_capital, color=AXIS, linewidth=0.8)
    _end_label(ax_e, len(daily) - 1, float(daily.iloc[-1]), f"{daily.iloc[-1]:,.0f}")
    ax_e.scatter(
        [len(daily) - 1],
        [daily.iloc[-1]],
        s=40,
        color=SERIES[0],
        edgecolors=SURFACE,
        linewidths=1.5,
        zorder=5,
    )
    ax_e.set_ylabel("Equity")
    ax_e.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:,.0f}"))

    ax_d.fill_between(x, dd.to_numpy(), 0, color=CRITICAL, alpha=0.25, linewidth=0)
    ax_d.plot(x, dd.to_numpy(), color=CRITICAL, linewidth=1.2)
    worst = int(np.argmin(dd.to_numpy())) if len(dd) else 0
    if len(dd) and dd.iloc[worst] < 0:
        ax_d.annotate(
            f"max drawdown {dd.iloc[worst]:.2f}%",
            (worst, float(dd.iloc[worst])),
            xytext=(8, 4),
            textcoords="offset points",
            fontsize=7.5,
            color=INK_SECONDARY,
        )
    ax_d.set_ylabel("Drawdown %")
    _position_axis(ax_d, pd.DatetimeIndex(daily.index), intraday=False)

    m = result.metrics
    cfg = result.config
    bh = m.buy_and_hold_return_pct
    subtitle = (
        f"{len(result.symbols)} symbols, {m.total_trades} trades, return "
        f"{m.cumulative_return_pct:+.2f}% vs buy & hold "
        + (f"{bh:+.2f}%" if bh is not None else "n/a")
    )
    if m.expectancy_r is not None:
        subtitle += f", expectancy {m.expectancy_r:+.3f}R"
    _title(
        fig,
        f"Backtest equity and drawdown: {cfg.strategy.value} on {cfg.timeframe.value} bars",
        subtitle + (f". {caveat}" if caveat else ""),
    )
    name = f"equity_{cfg.strategy.value}_{cfg.timeframe.value}_{_stamp()}.png"
    return _save(fig, charts_dir(output_dir) / name)


# --- Strategy comparison ---------------------------------------------------------------

PERIODS = ("train", "validation", "test")


def plot_strategy_comparison(
    by_period: Mapping[str, Sequence[BacktestResult]],
    output_dir: Path,
    caveat: str = "",
) -> Path:
    """Grouped bars: expectancy (R) per strategy for train / validation / test, with ±1 SE.

    ``by_period`` maps each period name to results in the same strategy order.
    """
    names = [r.config.strategy.value for r in by_period[PERIODS[0]]]
    if not names:
        raise ValueError("no strategies to compare")
    timeframe = by_period[PERIODS[0]][0].config.timeframe.value
    fig, (ax,) = _figure((1,), (10, 4.8))
    width = 0.26
    base = np.arange(len(names))
    for k, (period, color) in enumerate(zip(PERIODS, SERIES, strict=True)):
        results = by_period[period]
        values = np.array(
            [
                r.metrics.expectancy_r if r.metrics.expectancy_r is not None else np.nan
                for r in results
            ]
        )
        errors = np.array(
            [
                r.metrics.expectancy_r_stderr if r.metrics.expectancy_r_stderr is not None else 0.0
                for r in results
            ]
        )
        xs = base + (k - 1) * width
        ax.bar(
            xs,
            np.nan_to_num(values),
            width=width * 0.92,
            color=color,
            linewidth=0,
            label=period,
            zorder=3,
        )
        ax.errorbar(
            xs,
            np.nan_to_num(values),
            yerr=errors,
            fmt="none",
            ecolor=INK_SECONDARY,
            elinewidth=1,
            capsize=2.5,
            zorder=4,
        )
    ax.axhline(0, color=INK_SECONDARY, linewidth=0.9, zorder=2)
    counts = [
        " / ".join(str(by_period[p][i].metrics.total_trades) for p in PERIODS)
        for i in range(len(names))
    ]
    ax.set_xticks(base)
    labels = [f"{n.replace('_', ' ')}\nn = {c}" for n, c in zip(names, counts, strict=True)]
    ax.set_xticklabels(labels)
    ax.set_ylabel("Expectancy (R per trade)")
    ax.legend(loc="upper left", ncol=3, fontsize=8)
    _title(
        fig,
        f"Expectancy by strategy and period ({timeframe} bars), error bars = ±1 standard error",
        "Chronological train / validation / test periods; n = trades per period"
        + (f". {caveat}" if caveat else ""),
    )
    name = f"strategy_comparison_{timeframe}_{_stamp()}.png"
    return _save(fig, charts_dir(output_dir) / name)
