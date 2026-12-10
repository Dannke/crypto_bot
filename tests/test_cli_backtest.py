from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from test_backtest._shared import golden_config, uptrend_candles

from crypto_bot.cli import cli
from crypto_bot.core.enums import Mode
from crypto_bot.core.types import Candle
from crypto_bot.simulation import backtester
from crypto_bot.storage.db import Database, Repositories

SYMBOL = "BTC/USDT"
TIMEFRAME = "1h"
PERIOD_MS = 3_600_000
BASE_MS = 1_700_000_000_000
START_MS = BASE_MS + 12 * PERIOD_MS
END_MS = START_MS + 10 * PERIOD_MS
ARGS = ["backtest", SYMBOL, TIMEFRAME]


@pytest.fixture
def offline_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRYPTO_BOT_MODE", "signal_only")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "source.db"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "backtest.log"))

    async def forbid_instrument_fetch(*args, **kwargs):
        pytest.fail("the candidate backtest attempted to access instrument data over the network")

    monkeypatch.setattr(backtester, "build_instrument_cache", forbid_instrument_fetch)

    settings = golden_config().settings.model_dump(mode="json")
    settings["runtime"]["mode"] = Mode.SIGNAL_ONLY.value
    settings["storage"]["db_path"] = str(tmp_path / "source.db")
    settings["logging"]["file"] = str(tmp_path / "backtest.log")
    config_path = tmp_path / "settings.yaml"
    config_path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    return config_path, tmp_path / "source.db"


def _write_history(path: Path, candles: list[Candle], version: int) -> None:
    if version == 12:
        with closing(Database(path)) as db:
            Repositories(db).candles.upsert_many(SYMBOL, TIMEFRAME, candles, market="spot")
        return

    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(
            "CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "INSERT INTO schema_meta VALUES ('schema_version', '11');"
            "CREATE TABLE candles (symbol TEXT, timeframe TEXT, ts_ms INTEGER,"
            " open REAL, high REAL, low REAL, close REAL, volume REAL,"
            " PRIMARY KEY (symbol, timeframe, ts_ms));"
        )
        db.executemany(
            "INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (SYMBOL, TIMEFRAME, c.timestamp, c.open, c.high, c.low, c.close, c.volume)
                for c in candles
            ],
        )


def _iso(ts_ms: int, tz=UTC) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=tz).isoformat()


def _invoke(config_path, *, start=None, end=None, extra=()):
    return CliRunner().invoke(
        cli,
        [
            *ARGS, "--config", str(config_path),
            "--start", _iso(START_MS) if start is None else start,
            "--end", _iso(END_MS) if end is None else end,
            *extra,
        ],
    )


@pytest.mark.parametrize("version", [11, 12])
def test_backtest_replays_closed_bars_with_warmup_and_keeps_source_unchanged(
    offline_config, version,
):
    config, source_path = offline_config
    _write_history(source_path, uptrend_candles(), version)
    original = source_path.read_bytes()
    original_config = config.read_bytes()

    first = _invoke(config, start=_iso(START_MS).removesuffix("+00:00"))
    second = _invoke(config, start=_iso(START_MS, timezone(timedelta(hours=7))))

    assert first.exit_code == second.exit_code == 0, (first.output, second.output)
    assert source_path.read_bytes() == original
    assert config.read_bytes() == original_config
    outputs = list(Path("data/backtest").glob("*.db"))
    assert len(outputs) == 2
    resolved_outputs = {str(path.resolve()) for path in outputs}
    for result in (first, second):
        reported = next(line for line in result.output.splitlines() if line.startswith("Results DB: "))
        resolved_outputs.remove(reported.removeprefix("Results DB: "))
    for path in outputs:
        with closing(sqlite3.connect(path)) as db:
            closes = db.execute("SELECT ts_ms FROM equity ORDER BY ts_ms").fetchall()
            assert closes == [(ts,) for ts in range(START_MS, END_MS + 1, PERIOD_MS)]
            first_trade_open = db.execute("SELECT MIN(opened_at_ms) FROM positions").fetchone()[0]
            assert first_trade_open == START_MS - PERIOD_MS  # the engine stores the signal bar's open


def test_backtest_requires_a_market_if_pair_has_multiple_series(offline_config):
    config, source_path = offline_config
    _write_history(source_path, uptrend_candles(), 12)
    with closing(Database(source_path)) as db:
        Repositories(db).candles.upsert_many(
            SYMBOL, TIMEFRAME, uptrend_candles()[:1], market="linear",
        )

    ambiguous = _invoke(config)
    assert ambiguous.exit_code != 0
    assert "--market" in ambiguous.output
    assert "linear" in ambiguous.output and "spot" in ambiguous.output
    assert not Path("data/backtest").exists()

    empty = _invoke(config, extra=["--market", "linear"])
    assert empty.exit_code != 0
    assert "No closed candles" in empty.output
    assert not Path("data/backtest").exists()

    selected = _invoke(config, extra=["--market", "spot"])
    assert selected.exit_code == 0, selected.output


def test_backtest_missing_source_gives_error_without_creating_databases(offline_config):
    config, source_path = offline_config

    result = _invoke(config)

    assert result.exit_code != 0
    assert "source.db" in result.output
    assert not source_path.exists()
    assert not Path("data/backtest").exists()


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        ("bad date", _iso(END_MS), "--start"),
        (_iso(START_MS), "bad date", "--end"),
        (_iso(END_MS), _iso(START_MS), "--end must be later than --start"),
        (_iso(END_MS), _iso(END_MS), "--end must be later than --start"),
    ],
)
def test_backtest_rejects_invalid_window_before_opening_databases(
    offline_config, start, end, message,
):
    config, source_path = offline_config

    result = _invoke(config, start=start, end=end)

    assert result.exit_code != 0
    assert message in result.output
    assert not source_path.exists()
    assert not Path("data/backtest").exists()
