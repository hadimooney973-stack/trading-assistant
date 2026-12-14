"""Stooq snapshot importer. Uses small fake snapshot files only; no real data, no network."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pandas as pd
import pytest

from trading_assistant.app import handle_choice, run
from trading_assistant.config import load_settings
from trading_assistant.data_provider import CSVDataProvider
from trading_assistant.stooq_import import (
    APP_HEADER,
    CAVEAT,
    METADATA_FILE,
    STOOQ_HEADER,
    app_symbol,
    import_symbols,
    main,
    parse_symbol_text,
    render_report,
    snapshot_caveat,
)

REPO = Path(__file__).resolve().parents[1]
US = Path("data/daily/us")


def stooq_rows(stem: str, n: int, start: str = "2000-01-03", base: float = 50.0) -> list[str]:
    """Daily rows in Stooq format with 7-decimal prices and fractional volumes."""
    rows = []
    for i, day in enumerate(pd.bdate_range(start, periods=n)):
        close = base + (i % 7) * 0.1234567
        o, h, lo = close - 0.05, close + 0.1111111, close - 0.2222222
        vol = 1_000_000 + i * 1.37996171
        rows.append(
            f"{stem.upper()}.US,D,{day:%Y%m%d},000000,{o:.7f},{h:.7f},{lo:.7f},{close:.7f},"
            f"{vol:.8f},0"
        )
    return rows


def write_file(
    root: Path, folder: str, stem: str, rows: Sequence[str], header: str = STOOQ_HEADER
) -> Path:
    path = root / US / folder / f"{stem}.us.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([header, *rows]) + "\n" if header else "")
    return path


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    root = tmp_path / "stooq-data" / "daily"
    write_file(root, "nasdaq stocks/1", "aapl", stooq_rows("aapl", 30))
    write_file(root, "nyse stocks/2", "ko", stooq_rows("ko", 25))
    write_file(root, "nasdaq stocks/3", "tiny", stooq_rows("tiny", 4))
    write_file(root, "nyse stocks/1", "fitb_k", stooq_rows("fitb_k", 20))
    write_file(root, "nasdaq etfs", "qqq", stooq_rows("qqq", 22))
    # The same ETF in two folders; the longer history must win.
    write_file(root, "nyse etfs/1", "iqel", stooq_rows("iqel", 12))
    write_file(root, "nysemkt etfs", "iqel", stooq_rows("iqel", 18))
    (root / US / "nasdaq stocks/3" / "empt.us.txt").write_text("")
    return root


def files_and_hashes(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# --- Symbols --------------------------------------------------------------------------------


def test_symbol_conversion() -> None:
    assert app_symbol("fitb_k.us.txt") == "FITB.K"
    assert app_symbol("FITB_K") == app_symbol("fitb.k") == "FITB.K"
    assert app_symbol("bio-b") == "BIO-B" and app_symbol("AAPL.US") == "AAPL"
    assert parse_symbol_text("aapl, msft\n# comment\nko  # inline\n") == ["aapl", "msft", "ko"]


# --- Import ---------------------------------------------------------------------------------


def test_import_preserves_values_exactly(snapshot: Path, tmp_path: Path) -> None:
    dest = tmp_path / "out"
    report = import_symbols(["AAPL", "ko"], source=snapshot, dest=dest, min_bars=10)
    assert [i.symbol for i in report.imported] == ["AAPL", "KO"]
    text = (dest / "AAPL_1d.csv").read_text().splitlines()
    assert text[0] == APP_HEADER
    source_rows = (snapshot / US / "nasdaq stocks/1/aapl.us.txt").read_text().splitlines()[1:]
    for written, original in zip(text[1:], source_rows, strict=True):
        parts = original.split(",")
        date = parts[2]
        # Only the date is reformatted; every price and volume is the original text.
        assert written == f"{date[:4]}-{date[4:6]}-{date[6:]}," + ",".join(parts[4:9])
    loaded = CSVDataProvider(dest).get_daily_bars("AAPL")
    assert len(loaded) == 30
    first = source_rows[0].split(",")
    assert loaded["volume"].iloc[0] == float(first[8])  # fractional volume kept
    assert loaded["close"].iloc[0] == float(first[7])  # 7-decimal price kept
    assert (dest / "watchlist.csv").read_text() == "symbol\nAAPL\nKO\n"


def test_metadata_records_source_and_caveats(snapshot: Path, tmp_path: Path) -> None:
    dest = tmp_path / "out"
    report = import_symbols(["AAPL", "KO"], source=snapshot, dest=dest, min_bars=10)
    meta = json.loads((dest / METADATA_FILE).read_text())
    last_aapl = pd.bdate_range("2000-01-03", periods=30)[-1].strftime("%Y-%m-%d")
    assert meta["snapshot_date"] == report.snapshot_date == last_aapl
    assert "inferred" in meta["price_adjustment"] and "dividend" in meta["price_adjustment"]
    assert (
        "survivorship" in meta["survivorship_warning"].lower()
        or "delisted" in meta["survivorship_warning"]
    )
    assert meta["network_access"] == "none" and "non-commercial" in meta["license_note"]
    assert meta["caveat"] == CAVEAT.format(date=last_aapl)
    assert "append" in meta["append_warning"].lower()
    entry = meta["symbols"]["AAPL"]
    assert entry["bars"] == 30 and entry["source_file"].endswith("aapl.us.txt")
    assert len(entry["source_sha256"]) == 64
    assert snapshot_caveat(dest) == (
        f"static adjusted snapshot to {last_aapl}; survivorship bias; not expected performance"
    )


def test_min_bars_skips_and_lists_short_histories(snapshot: Path, tmp_path: Path) -> None:
    report = import_symbols(
        ["AAPL", "TINY", "KO"], source=snapshot, dest=tmp_path / "o", min_bars=26
    )
    assert [i.symbol for i in report.imported] == ["AAPL"]
    assert report.skipped_short == [("TINY", 4), ("KO", 25)]
    text = render_report(report, 26)
    assert "fewer than 26 daily bars" in text and "TINY" in text and "4 bars" in text


def test_default_min_bars_is_ten_years(snapshot: Path, tmp_path: Path) -> None:
    report = import_symbols(["AAPL"], source=snapshot, dest=tmp_path / "o")
    assert report.imported == [] and report.skipped_short == [("AAPL", 30)]


def test_underscore_symbols_and_duplicates(snapshot: Path, tmp_path: Path) -> None:
    dest = tmp_path / "o"
    report = import_symbols(["FITB_K", "iqel"], source=snapshot, dest=dest, min_bars=10)
    assert {i.symbol for i in report.imported} == {"FITB.K", "IQEL"}
    assert (dest / "FITB.K_1d.csv").is_file()
    assert CSVDataProvider(dest).get_daily_bars("FITB.K").shape[0] == 20
    iqel = next(i for i in report.imported if i.symbol == "IQEL")
    assert iqel.bars == 18 and iqel.source_file.startswith("data/daily/us/nysemkt etfs")
    assert len(report.duplicates) == 1 and "12 bars" in report.duplicates[0]


def test_stocks_only_excludes_etfs(snapshot: Path, tmp_path: Path) -> None:
    report = import_symbols(
        ["QQQ", "AAPL"], source=snapshot, dest=tmp_path / "o", min_bars=10, stocks_only=True
    )
    assert [i.symbol for i in report.imported] == ["AAPL"]
    assert report.excluded_etfs == ["QQQ"]


def test_not_found_invalid_names_and_empty_files(snapshot: Path, tmp_path: Path) -> None:
    report = import_symbols(
        ["NOPE", "../etc", "EMPT"], source=snapshot, dest=tmp_path / "o", min_bars=1
    )
    assert report.not_found == ["NOPE"] and report.invalid_symbols == ["../etc"]
    assert report.empty == ["EMPT"] and report.imported == []


@pytest.mark.parametrize(
    ("mutate", "problem"),
    [
        (lambda rows: rows, "unexpected header"),
        (lambda rows: [rows[0].replace(",D,", ",W,"), *rows[1:]], "not a daily bar"),
        (lambda rows: [rows[0].replace(",000000,", ",153000,"), *rows[1:]], "unexpected time"),
        (lambda rows: [rows[0], rows[0], *rows[1:]], "is not after the previous date"),
        (lambda rows: [rows[0].replace(",000000,", ",000000,-"), *rows[1:]], "non-positive"),
        (lambda rows: [rows[0].replace(",0\n", ",0"), "BAD.US,D,2,3", *rows[1:]], "10 fields"),
    ],
)
def test_invalid_data_is_never_imported_or_repaired(
    tmp_path: Path, mutate: object, problem: str
) -> None:
    root = tmp_path / "snap"
    rows = stooq_rows("bad", 15)
    header = "DATE,OPEN" if problem == "unexpected header" else STOOQ_HEADER
    write_file(root, "nasdaq stocks", "bad", mutate(rows), header=header)  # type: ignore[operator]
    dest = tmp_path / "o"
    report = import_symbols(["BAD"], source=root, dest=dest, min_bars=1)
    assert report.imported == [] and not (dest / "BAD_1d.csv").exists()
    assert any(problem in p for p in report.invalid["BAD"]), report.invalid


def test_inconsistent_ohlc_is_reported_not_dropped(tmp_path: Path) -> None:
    root = tmp_path / "snap"
    rows = stooq_rows("bad", 15)
    parts = rows[3].split(",")
    parts[5] = "1.0"  # high below the close
    rows[3] = ",".join(parts)
    write_file(root, "nasdaq stocks", "bad", rows)
    report = import_symbols(["BAD"], source=root, dest=tmp_path / "o", min_bars=1)
    assert "inconsistent OHLC" in report.invalid["BAD"][0] and "line 5" in report.invalid["BAD"][0]


def test_existing_files_are_not_overwritten_without_permission(
    snapshot: Path, tmp_path: Path
) -> None:
    dest = tmp_path / "o"
    import_symbols(["AAPL"], source=snapshot, dest=dest, min_bars=10)
    again = import_symbols(["AAPL"], source=snapshot, dest=dest, min_bars=10)
    assert again.imported[0].status == "unchanged"
    (dest / "AAPL_1d.csv").write_text(APP_HEADER + "\n2000-01-03,1,1,1,1,1\n")
    blocked = import_symbols(["AAPL"], source=snapshot, dest=dest, min_bars=10)
    assert blocked.not_overwritten == ["AAPL"] and blocked.imported == []
    assert (dest / "AAPL_1d.csv").read_text().count("\n") == 2  # untouched
    forced = import_symbols(["AAPL"], source=snapshot, dest=dest, min_bars=10, overwrite=True)
    assert forced.imported[0].status == "overwritten"


def test_snapshot_is_never_modified(snapshot: Path, tmp_path: Path) -> None:
    before = files_and_hashes(snapshot)
    import_symbols(
        ["AAPL", "KO", "IQEL", "EMPT", "TINY"], source=snapshot, dest=tmp_path / "o", min_bars=10
    )
    assert files_and_hashes(snapshot) == before


def test_bad_arguments(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        import_symbols(["AAPL"], source=tmp_path / "missing", dest=tmp_path / "o")
    (tmp_path / "s").mkdir()
    with pytest.raises(ValueError, match="at least one symbol"):
        import_symbols([], source=tmp_path / "s", dest=tmp_path / "o")


# --- Command line -------------------------------------------------------------------------------


def test_cli_imports_and_reports(
    snapshot: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listing = tmp_path / "list.txt"
    listing.write_text("# my symbols\nKO\ntiny\n")
    code = main(
        [
            "--symbols",
            "AAPL",
            "--symbols-file",
            str(listing),
            "--source",
            str(snapshot),
            "--dest",
            str(tmp_path / "o"),
            "--min-bars",
            "20",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "Imported 2 symbol(s)" in out and "TINY" in out and "4 bars" in out
    assert "Caveat: static adjusted snapshot to" in out
    assert "never commit or redistribute" in out
    assert "DATA_SOURCE=csv CSV_DATA_DIR=" in out


def test_cli_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--source", str(tmp_path)]) == 2
    assert "List the symbols" in capsys.readouterr().out
    assert main(["--symbols", "AAPL", "--source", str(tmp_path / "missing")]) == 2
    assert "snapshot folder not found" in capsys.readouterr().out
    assert main(["--symbols-file", str(tmp_path / "none.txt"), "--source", str(tmp_path)]) == 2


def test_script_wrapper_runs(snapshot: Path, tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts" / "import_stooq.py"),
            "--symbols",
            "KO",
            "--source",
            str(snapshot),
            "--dest",
            str(tmp_path / "o"),
            "--min-bars",
            "5",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0 and "Imported 1 symbol(s)" in result.stdout


# --- The app on imported data -------------------------------------------------------------------


def test_app_prints_caveat_at_startup_and_in_backtests(tmp_path: Path) -> None:
    root = tmp_path / "snap"
    write_file(root, "nasdaq stocks", "aaa", stooq_rows("aaa", 300, base=40.0))
    write_file(root, "nyse stocks", "bbb", stooq_rows("bbb", 300, base=60.0))
    dest = tmp_path / "stooq"
    report = import_symbols(["AAA", "BBB"], source=root, dest=dest, min_bars=250)
    caveat = (
        f"Data: static adjusted snapshot to {report.snapshot_date}; survivorship bias; "
        "not expected performance."
    )
    settings = load_settings({"DATA_SOURCE": "csv", "CSV_DATA_DIR": str(dest)})
    out: list[str] = []
    run(settings, input_fn=lambda _p: "12", output=out.append)
    assert out[1] == caveat
    answers = iter(["1d", "ma_crossover"])
    handle_choice("5", settings, out.append, lambda _p: next(answers))
    assert caveat in out[-1] and "BACKTEST: ma_crossover" in out[-1]


def test_no_caveat_without_import_metadata(tmp_path: Path) -> None:
    assert snapshot_caveat(tmp_path) is None
    out: list[str] = []
    run(load_settings({}), input_fn=lambda _p: "12", output=out.append)
    assert not any(line.startswith("Data: static adjusted") for line in out)


# --- Never commit market data -------------------------------------------------------------

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@needs_git
@pytest.mark.parametrize(
    "path",
    [
        "data/stooq/AAPL_1d.csv",
        "data/stooq/IMPORT_METADATA.json",
        "data/stooq/watchlist.csv",
        "aapl.us.txt",
        "notes/IMPORT_METADATA.json",
        "data/other/x.csv",
    ],
)
def test_market_data_is_git_ignored(path: str) -> None:
    result = subprocess.run(["git", "-C", str(REPO), "check-ignore", "-q", path], check=False)
    assert result.returncode == 0, f"{path} is not git-ignored"


@needs_git
def test_synthetic_samples_stay_tracked() -> None:
    result = subprocess.run(
        ["git", "-C", str(REPO), "check-ignore", "-q", "data/sample/ALPHA_1d.csv"], check=False
    )
    assert result.returncode == 1


@needs_git
def test_secret_scan_blocks_committed_market_data(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "data" / "stooq").mkdir(parents=True)
    (repo / "data" / "sample").mkdir(parents=True)
    (repo / "data" / "stooq" / "AAPL_1d.csv").write_text("timestamp,open\n")
    (repo / "aapl.us.txt").write_text("x\n")
    (repo / "data" / "sample" / "ALPHA_1d.csv").write_text("fine\n")

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-q")
    git("add", "-f", ".")
    result = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "scan_secrets.py")],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "data/stooq/AAPL_1d.csv: market data must not be committed" in result.stdout
    assert "aapl.us.txt: market data must not be committed" in result.stdout
    assert "data/sample/ALPHA_1d.csv" not in result.stdout
