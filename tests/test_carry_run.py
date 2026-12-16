"""Exercise registered two-market wiring with an isolated synthetic archive."""

import hashlib
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest

from crypto_bot.data.funding import FundingEvent
from crypto_bot.storage.db import Database
from scripts import carry_decision_rule, carry_economics, carry_run, carry_terminal, walk_forward
from scripts.load_funding_basis import HOUR


@pytest.fixture
def synthetic_cli(tmp_path, monkeypatch):
    day = 24 * HOUR
    start = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp()) * 1_000
    train_end, validation_end, end = [start + n * day for n in (15, 21, 30)]
    warmup = start - 168 * HOUR
    windows = {
        "train": (start, train_end), "validation": (train_end, validation_end), "test": (validation_end, end),
    }
    monkeypatch.setattr(carry_run, "WINDOWS", set(windows.values()))
    monkeypatch.setattr(carry_run, "TRAIN_START", start)
    monkeypatch.setattr(carry_run, "END", end)
    monkeypatch.setattr(carry_terminal, "END", end)
    monkeypatch.setattr(carry_economics, "START", warmup)
    # The fixture has its own calendar and no exchange metadata table.
    monkeypatch.setattr(carry_run, "audit_data", lambda *_: None)
    data = tmp_path / "source.db"
    with closing(Database(data)) as db:
        for i, (symbol, price) in enumerate(zip(carry_run.SYMBOLS, (40000.0, 2000.0), strict=True)):
            for market in ("spot", "linear"):
                for ts in range(warmup, end, HOUR):
                    close = price
                    if i == 0 and market == "linear" and ts == start + 26 * HOUR:
                        close = 1.04 * price
                    db.conn.execute(
                        "INSERT INTO candles (symbol,market,timeframe,ts_ms,open,high,low,close,volume) "
                        "VALUES (?,?,'1h',?,?,?,?,?,1)", (symbol, market, ts, price, max(price, close), price, close),
                    )
            db.conn.executemany(
                "INSERT INTO funding_rates (symbol,funding_time_ms,funding_rate) VALUES (?,?,?)",
                [(symbol, ts, 0.00005 * (1 + j % 3)) for j, ts in enumerate(range(warmup, end, 8 * HOUR))],
            )
        db.conn.commit()
        db.conn.execute("PRAGMA journal_mode = DELETE")
    data_hash = hashlib.sha256(data.read_bytes()).hexdigest()
    monkeypatch.setattr(carry_run, "DATA_SHA256", data_hash)
    terminal = tmp_path / "terminal.json"
    terminal_sha256 = carry_terminal.save_terminal(
        terminal, [FundingEvent(symbol, end, 0.0005, None) for symbol in carry_run.SYMBOLS],
    )
    out = tmp_path / "wf"
    argv = [
        "walk_forward", "--mode", "portfolio", "--symbols", *carry_run.SYMBOLS, "--timeframe", "1h",
        "--split", "0.5", "--validation-split", "0.2", "--three-way", "--enable-funding",
        "--start", "2024-01-01", "--end", "2024-01-31", "--db", str(data), "--db-dir", str(out),
        "--instrument-snapshot", str(carry_run.SNAPSHOT),
        "--instrument-snapshot-sha256", carry_run.SNAPSHOT_SHA256,
        "--config", str(carry_run.PROFILE), "--terminal-funding", str(terminal), "--carry-profile",
    ]
    return argv, out, windows, terminal_sha256, data, data_hash


@pytest.mark.parametrize("label", ["production", "diagnostic_widened"])
def test_wf_cli_persists_paired_window_evidence(synthetic_cli, monkeypatch, capsys, label):
    argv, out, windows, terminal_sha256, data, data_hash = synthetic_cli
    monkeypatch.setattr("sys.argv", [*argv, label])
    walk_forward.main()
    assert hashlib.sha256(data.read_bytes()).hexdigest() == data_hash
    for name, (start, end) in windows.items():
        path = out / (name + ".db")
        with closing(sqlite3.connect(path)) as db:
            manifest = carry_run.read_manifest(db, label, start, end)
            assert manifest["terminal_sha256"] == terminal_sha256
            assert manifest["initial_equity"] == 10_000
            assert manifest["margin"] > 0
            assert manifest["cash"] > 0
            assert manifest["commissions"] > manifest["slippage"] > 0
            assert manifest["stops"] == int(label == "production" and name == "train")
            assert db.execute("SELECT COUNT(*) FROM funding_payments WHERE funding_time_ms = ?", (end,)).fetchone() == (2,)
            with pytest.raises(ValueError, match="provenance"):
                other = "production" if label == "diagnostic_widened" else "diagnostic_widened"
                carry_run.read_manifest(db, other, start, end)
        window = carry_decision_rule.load_window(path, label, start, end)
        assert window.metrics.funding_received == pytest.approx(manifest["funding"])
        assert window.stops == manifest["stops"]
    with pytest.raises(SystemExit) as exc:
        walk_forward.main()
    assert exc.value.code == 2
    assert "new output directory" in capsys.readouterr().err
    test_start, test_end = windows["test"]
    with closing(sqlite3.connect(out / "test.db")) as db, db:
        db.execute("UPDATE funding_payments SET amount = amount + 1 WHERE id = 1")
        with pytest.raises(ValueError, match="journal checksum mismatch"):
            carry_run.read_manifest(db, label, test_start, test_end)


def test_cli_rejects_overrides_and_missing_terminal_before_opening_input(synthetic_cli, monkeypatch, capsys):
    argv, out, *_ = synthetic_cli
    monkeypatch.setattr("sys.argv", [*argv, "production", "--override", "risk__emergency_drawdown_pct=99"])
    with pytest.raises(SystemExit) as exc:
        walk_forward.main()
    assert exc.value.code == 2
    assert "requires the registered" in capsys.readouterr().err
    idx = argv.index("--terminal-funding")
    monkeypatch.setattr("sys.argv", [*argv[:idx], *argv[idx + 2:], "production"])
    with pytest.raises(SystemExit) as exc:
        walk_forward.main()
    assert exc.value.code == 2
    assert not out.exists()
