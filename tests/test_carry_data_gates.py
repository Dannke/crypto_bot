"""Synthetic coverage, arithmetic and train-only boundaries for cycle 1."""
import sqlite3

import numpy as np
import pytest

from scripts import carry_data_gates as gates


def test_quantile_is_interpolated_before_comparison():
    assert gates.estimate_stop(np.array([0.0, 0.02])) == pytest.approx(0.043896)
    with pytest.raises(ValueError, match="G2 FAIL"):
        gates.estimate_stop(np.array([0.02, 0.02]))


@pytest.mark.parametrize("values", [[], [-1], [float("inf")], [float("nan")]])
def test_invalid_absolute_basis(values):
    with pytest.raises(ValueError, match="invalid absolute"):
        gates.estimate_stop(np.array(values))


def test_basis_joins_by_open_timestamp_only_inside_train(monkeypatch):
    monkeypatch.setattr(gates, "TRAIN_START", 0)
    monkeypatch.setattr(gates, "TRAIN_END", 2 * gates.HOUR)
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE candles(symbol, timeframe, market, ts_ms, close)")
        for hour, price in [(-1, 0), (1, 99), (0, 102), (2, 0)]:
            db.executemany("INSERT INTO candles VALUES ('BTC/USDT', '1h', ?, ?, ?)", [
                ("linear", hour * gates.HOUR, price), ("spot", hour * gates.HOUR, 100),
            ])
        assert gates.train_basis(db, "BTC/USDT") == pytest.approx([0.02, 0.01])
        db.execute("UPDATE candles SET close=0 WHERE market='spot' AND ts_ms=0")
        with pytest.raises(ValueError, match="invalid 1h"):
            gates.train_basis(db, "BTC/USDT")
        db.execute("DELETE FROM candles WHERE market='spot' AND ts_ms=0")
        with pytest.raises(ValueError):
            gates.train_basis(db, "BTC/USDT")
    finally:
        db.close()


def test_execution_rates_are_pinned(monkeypatch):
    gates.check_costs()
    monkeypatch.setattr(gates, "PAIR_SLIPPAGE", 0)
    with pytest.raises(ValueError, match="execution costs"):
        gates.check_costs()


def test_stale_database_or_uncheckpointed_wal_stops_before_reading_prices(tmp_path):
    snapshot = tmp_path / "source.db"
    snapshot.write_bytes(b"not the frozen database")
    with pytest.raises(ValueError, match="SHA-256"):
        gates.run_data_gates(snapshot)
    (tmp_path / "source.db-wal").touch()
    with pytest.raises(ValueError, match="WAL"):
        gates.run_data_gates(snapshot)
