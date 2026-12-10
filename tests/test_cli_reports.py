from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from inspect import signature

import pytest
from click.testing import CliRunner

from crypto_bot.cli import cli
from crypto_bot.core.enums import Mode, Side
from crypto_bot.core.types import Candle
from crypto_bot.storage.db import Database, Repositories

T0 = 1_735_689_600_000


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DB_PATH", raising=False)
    cfg = tmp_path / "settings.yaml"
    cfg.write_text("storage: {db_path: journal.db}\nlogging: {file: ''}\n", encoding="utf-8")
    return tmp_path / "journal.db", cfg


def _insert_position(repos, *, market="linear", timeframe="1h", side=Side.LONG):
    return repos.positions.insert(
        symbol="BTC/USDT", timeframe=timeframe, side=side, size=1, entry_price=100, stop=90,
        take=110, mode=Mode.PAPER, opened_at_ms=T0, market=market,
    )


def _insert_close(repos, market, timeframe, price):
    repos.candles.upsert_many(
        "BTC/USDT", timeframe,
        [Candle(timestamp=T0, open=price, high=price, low=price, close=price, volume=1)],
        market=market,
    )


def _run(cfg, command, *args):
    # Click 8.1 opts in to separate streams, while later releases always capture both.
    runner = CliRunner(mix_stderr=False) if "mix_stderr" in signature(CliRunner).parameters else CliRunner()
    return runner.invoke(cli, ["--config", str(cfg), command, *args])


def test_offline_positions_use_market_and_timeframe_matching_candles(journal, monkeypatch):
    path, cfg = journal
    with closing(Database(path)) as db:
        repos = Repositories(db)
        linear = _insert_position(repos)
        spot = _insert_position(repos, market="spot", side=Side.SHORT)
        other_timeframe = _insert_position(repos, timeframe="4h")
        _insert_close(repos, "linear", "1h", 108)
        _insert_close(repos, "spot", "1h", 97)
        _insert_close(repos, "unverified", "4h", 115)
        assert repos.positions.list_open()[0].status.value == "open"

    def unexpected_network(_):
        pytest.fail("offline reports must not create an exchange client")

    monkeypatch.setattr("crypto_bot.data.exchange.MarketDataClient", unexpected_network)
    before = hashlib.sha256(path.read_bytes()).digest()
    result = _run(cfg, "positions", "--offline", "--format", "json", "--status", "open")
    assert result.exit_code == 0, result.output
    *rows, summary = json.loads(result.output)
    prices = {row["id"]: (row["current_price"], row["unrealized_pnl_pct"]) for row in rows}
    assert prices == {linear: (108, 8), spot: (97, 3), other_timeframe: (None, None)}
    assert summary["summary"]["total_closed"] == 0
    assert hashlib.sha256(path.read_bytes()).digest() == before


def test_positions_fetch_prices_for_each_market_with_cached_fallback(journal, monkeypatch):
    path, cfg = journal
    with closing(Database(path)) as db:
        repos = Repositories(db)
        linear = _insert_position(repos)
        spot = _insert_position(repos, market="spot")
        _insert_close(repos, "spot", "1h", 97)
    categories = []

    class FakeBybit:
        id = "bybit"

        def __init__(self, _options):
            pass

        def set_sandbox_mode(self, _sandbox):
            pass

        async def close(self):
            pass

        async def public_get_v5_market_tickers(self, params):
            category = params["category"]
            categories.append(category)
            if category == "spot":
                raise TimeoutError("test timeout")
            return {
                "result": {"category": category, "list": [{"symbol": "BTCUSDT", "lastPrice": "103"}]},
            }

    monkeypatch.setattr("crypto_bot.data.exchange.ccxt_async.bybit", FakeBybit)
    result = _run(cfg, "positions", "--format", "json")
    assert result.exit_code == 0, result.output
    *rows, _ = json.loads(result.stdout)
    assert {row["id"]: row["current_price"] for row in rows} == {linear: 103, spot: 97}
    assert sorted(categories) == ["linear", "spot"]


def test_frozen_journal_supports_summary_and_csv_without_migration(journal, tmp_path, monkeypatch):
    path, cfg = journal
    with closing(Database(path)) as db:
        repos = Repositories(db)
        position = _insert_position(repos)
        repos.positions.close(position, reason="take_profit", exit_price=110, pnl_pct=10)
        _insert_position(repos, timeframe="4h")
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE candles")
        connection.execute(
            "CREATE TABLE candles (symbol TEXT, timeframe TEXT, ts_ms INTEGER, close REAL)"
        )
        connection.execute("INSERT INTO candles VALUES ('BTC/USDT', '4h', ?, 999)", (T0,))
        connection.execute("UPDATE schema_meta SET value='11' WHERE key='schema_version'")
        # A legacy table can omit both v12 columns.
        connection.execute(
            "CREATE TABLE positions_v11 AS SELECT id, symbol, timeframe, side, size, entry_price, "
            "stop, take, status, closed_by, opened_at_ms, closed_at_ms, exit_price, pnl_pct, "
            "mode, created_at, updated_at FROM positions"
        )
        connection.execute("DROP TABLE positions")
        connection.execute("ALTER TABLE positions_v11 RENAME TO positions")
    connection.close()

    before = hashlib.sha256(path.read_bytes()).digest()
    summary = _run(cfg, "summary")
    assert summary.exit_code == 0, summary.output
    assert "100.0%" in summary.output
    export = tmp_path / "report.csv"
    csv_result = _run(
        cfg, "positions", "--offline", "--format", "csv", "--status", "closed", "--out", str(export),
    )
    assert csv_result.exit_code == 0, csv_result.output
    with export.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        row = next(reader)
    assert (row["side"], row["status"], row["closed_by"], row["pnl%"]) == (
        "LONG", "closed", "take_profit", "10.0",
    )
    def unexpected_network(_):
        pytest.fail("the legacy position has no confirmed market")

    monkeypatch.setattr("crypto_bot.data.exchange.MarketDataClient", unexpected_network)
    legacy = _run(cfg, "positions", "--format", "json", "--status", "open")
    assert legacy.exit_code == 0, legacy.output
    assert json.loads(legacy.output)[0]["current_price"] is None
    assert hashlib.sha256(path.read_bytes()).digest() == before


def test_database_override_does_not_pollute_json_output(journal, monkeypatch):
    path, cfg = journal
    override = path.with_name("override.db")
    with closing(Database(override)) as db:
        _insert_position(Repositories(db))
    monkeypatch.setenv("DB_PATH", str(override))
    result = _run(cfg, "positions", "--offline", "--format", "json")
    assert result.exit_code == 0, result.output
    assert "overrides db_path" in result.stderr
    assert json.loads(result.stdout)[0]["symbol"] == "BTC/USDT"
    assert not path.exists()


@pytest.mark.parametrize("args", [("summary",), ("backtest", "BTC/USDT", "1h"), ("seed-history", "BTC/USDT", "1h")])
def test_invalid_environment_reports_the_field_without_echoing_its_value(journal, monkeypatch, args):
    _, cfg = journal
    invalid_value = "PRIVATE-VALUE-IN-WRONG-ENVIRONMENT-FIELD"
    monkeypatch.setenv("EXCHANGE_SANDBOX", invalid_value)
    result = _run(cfg, *args)
    assert result.exit_code == 1
    assert "exchange_sandbox" in result.stderr
    assert invalid_value not in result.stderr


@pytest.mark.parametrize("command", ["positions", "summary"])
def test_missing_journal_reports_an_error_without_creating_database(journal, command):
    path, cfg = journal
    result = _run(cfg, command)
    assert result.exit_code == 1
    assert "journal.db" in result.stderr
    assert not path.exists()


def test_export_cannot_overwrite_the_journal(journal):
    path, cfg = journal
    with closing(Database(path)) as db:
        _insert_position(Repositories(db))
    before = hashlib.sha256(path.read_bytes()).digest()
    result = _run(cfg, "positions", "--offline", "--out", str(path))
    assert result.exit_code != 0
    assert "journal database" in result.stderr
    assert hashlib.sha256(path.read_bytes()).digest() == before


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_empty_journal_export_creates_machine_readable_file(journal, tmp_path, fmt):
    path, cfg = journal
    with closing(Database(path)):
        pass
    out = tmp_path / f"report.{fmt}"
    result = _run(cfg, "positions", "--offline", "--format", fmt, "--out", str(out))
    assert result.exit_code == 0, result.output
    with out.open(encoding="utf-8", newline="") as stream:
        if fmt == "json":
            summary, = json.load(stream)
            assert summary["summary"]["total_closed"] == 0
        else:
            reader = csv.DictReader(stream)
            assert "id" in reader.fieldnames and list(reader) == []
