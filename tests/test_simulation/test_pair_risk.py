"""Synthetic hourly replays through the shared portfolio backtester."""
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from crypto_bot.config.env import Config, EnvConfig
from crypto_bot.config.schemas import Settings
from crypto_bot.config.settings import load_settings
from crypto_bot.core.types import Candle
from crypto_bot.data.funding import FundingEvent, HistoricalFundingSource
from crypto_bot.data.instruments import InstrumentCache
from crypto_bot.simulation.backtester import Backtester
from crypto_bot.simulation.historical_source import HistoricalCandleSource
from crypto_bot.storage.db import Database

BTC = "BTC/USDT"
HOUR = 3_600_000
START = 1_704_067_200_000
ENTER = START + HOUR
SNAPSHOT = Path(__file__).resolve().parents[2] / "data/instruments/bybit_instruments_2026-10-06T0742Z.json"


def replay(tmp_path, *, low=1000, high=1000, stop=None, funding=(), hours=3,
           retry=False, missing=None, symbols=(BTC,), perp_close=1000):
    source = HistoricalCandleSource()
    history = HistoricalFundingSource()
    settings = load_settings("config/funding_basis.yaml", env_path=tmp_path / ".env",
                             universe_path=tmp_path / "universe.yaml").settings
    settings.portfolio.strategy_name = "cross_sectional_momentum_v0"
    settings.risk.group_stop_fraction = stop
    for symbol in symbols:
        history.load_events(symbol, [
            FundingEvent(symbol, START + hour * HOUR, rate, None)
            for hour, rate in funding if symbol == BTC
        ])
        for market in ("spot", "linear"):
            bars = []
            for hour in range(hours):
                if (market, hour) == missing:
                    continue
                close = perp_close if market == "linear" and hour else 1000
                top = max(high, close) if market == "linear" and hour == 1 else max(1000, close)
                bottom = low if market == "spot" and hour == 1 else min(1000, close)
                bars.append(Candle(START + hour * HOUR, 1000, top, bottom, close, 1))
            source.load_all(symbol, "1h", bars, market=market)
    bt = Backtester(
        Config(settings=settings, env=EnvConfig()), list(symbols), ["1h"], ENTER, START + hours * HOUR,
        db=Database(tmp_path / "risk.db"), source=source, strategy_mode="portfolio",
        instrument_cache=InstrumentCache.from_snapshot(SNAPSHOT), funding_source=history,
    )
    entries = []

    def decide(features, candles, as_of):
        if as_of == ENTER or retry:
            for symbol in symbols:
                entries.append((as_of, bt.open_pair(symbol, "1h", as_of)))

    bt._run_portfolio_tick = decide
    bt.run()
    assert len(entries) >= len(symbols) and all(r.handled for _, r in entries[:len(symbols)])
    return bt, [ts for ts, r in entries if r.handled]


def exits(tmp_path):
    with closing(sqlite3.connect(tmp_path / "risk.db")) as db:
        return db.execute("SELECT closed_by, closed_at_ms FROM positions ORDER BY id").fetchall()


def test_intrabar_liquidation_despite_safe_close(tmp_path):
    bt, entries = replay(tmp_path, low=500, high=2700, retry=True)
    assert exits(tmp_path) == [("liquidation", ENTER + HOUR)] * 2
    assert bt.emergency_halt_triggered
    assert entries == [ENTER]
    spot, perp = bt._executor.tracker.positions
    assert spot.exit_price == pytest.approx(500 * 0.9998)
    assert perp.exit_price == pytest.approx(2700 * 1.0002)
    assert bt.min_margin_buffer < 0


@pytest.mark.parametrize(("low", "high"), [(500, 1000), (1000, 2700)])
def test_neither_extreme_alone_liquidates(tmp_path, low, high):
    bt, _ = replay(tmp_path, low=low, high=high)
    assert exits(tmp_path) == [(None, None)] * 2
    assert bt.min_margin_buffer > 0


def test_exact_zero_margin_is_a_liquidation(tmp_path):
    # Ручная сверка по исполнениям Task 5, включая комиссию спота в монете.
    q = 4.749
    spot = 4.753754 * 0.999
    cash = 10_000 - 4.753754 * 1000.2 - q * 999.8 * 0.00055
    high = (cash + spot * 500 * 0.98 + q * 999.8) / (q * 1.0033)
    bt, _ = replay(tmp_path, low=500, high=high)
    assert bt.min_margin_buffer == pytest.approx(0, abs=1e-9)
    assert exits(tmp_path) == [("liquidation", ENTER + HOUR)] * 2


def test_two_pairs_share_one_margin_balance(tmp_path):
    bt, _ = replay(tmp_path, low=600, high=1800, symbols=(BTC, "ETH/USDT"))
    assert exits(tmp_path) == [("liquidation", ENTER + HOUR)] * 4
    assert bt.min_margin_buffer < 0


@pytest.mark.parametrize("market", ["spot", "linear"])
def test_missing_bar_cannot_hide_intrabar_loss(tmp_path, market):
    with pytest.raises(ValueError, match="missing.*1h"):
        replay(tmp_path, missing=(market, 1))


def test_group_stop_exact_threshold_includes_fees_and_funding(tmp_path):
    q, gross = 4.749, 4.753754
    spot = gross * 0.999
    fees = gross * 0.001 * 1000.2 + q * 999.8 * 0.00055
    loss = (spot + q) * 0.2 + fees + q * 1000 * 0.01
    threshold = loss / (spot * 1000.2)
    bt, entries = replay(tmp_path, stop=threshold, funding=[(3, -0.01)], hours=25, retry=True)
    assert exits(tmp_path) == [("group_stop", START + 3 * HOUR)] * 2 + [(None, None)] * 2
    assert entries == [ENTER, START + 25 * HOUR]
    assert bt.group_stop_count == 1
    assert not bt.emergency_halt_triggered


def test_stop_at_decision_must_wait_until_tomorrow(tmp_path):
    bt, entries = replay(tmp_path, stop=0.01, funding=[(25, -0.02)], hours=49, retry=True)
    assert entries == [ENTER, START + 49 * HOUR]
    assert bt.group_stop_count == 1


def test_pair_below_threshold_stays_open(tmp_path):
    bt, _ = replay(tmp_path, stop=0.012, funding=[(2, -0.01)])
    assert exits(tmp_path) == [(None, None)] * 2
    assert bt.group_stop_count == 0


def test_basis_loss_stops_only_affected_group(tmp_path):
    bt, _ = replay(tmp_path, stop=0.01, perp_close=1008, symbols=(BTC, "ETH/USDT"),
                   funding=[(3, -0.001)])
    assert exits(tmp_path) == [("group_stop", START + 3 * HOUR)] * 2 + [(None, None)] * 2
    assert bt.group_stop_count == 1


def test_funding_crosses_emergency_threshold_from_mtm_peak(tmp_path):
    bt, entries = replay(tmp_path, funding=[(2, 0.20), (3, -0.35)], hours=25, retry=True)
    assert bt.emergency_halt_triggered
    assert exits(tmp_path) == [("emergency_drawdown", START + 3 * HOUR)] * 2
    assert entries == [ENTER]
    assert bt._config.settings.risk.emergency_drawdown_pct == 15
    with closing(sqlite3.connect(tmp_path / "risk.db")) as db:
        payments = db.execute("SELECT amount FROM funding_payments ORDER BY funding_time_ms").fetchall()
        equity = db.execute("SELECT equity FROM equity ORDER BY ts_ms").fetchall()
    assert [row[0] for row in payments] == pytest.approx([-949.8, 1662.15])
    assert equity[1][0] > 10_000
    assert 8500 < equity[2][0] < 0.85 * equity[1][0]


def test_stop_requires_margin_config():
    with pytest.raises(ValueError, match="pair_margin"):
        Settings.model_validate({"risk": {"group_stop_fraction": 0.02}})


def test_close_fees_can_halt_account_after_group_stop(tmp_path):
    # На закрытии потеря чуть меньше 15%, после двух исполнений — больше.
    bt, entries = replay(tmp_path, stop=0.1, funding=[(2, -0.313)], retry=True, hours=25)
    assert exits(tmp_path) == [("group_stop", ENTER + HOUR)] * 2
    assert bt.emergency_halt_triggered
    assert entries == [ENTER]


def test_account_stop_sees_entry_fees_and_open_loss(tmp_path):
    # Сдвиг цены на 314 и проскальзывание дают меньше 1500 USDT убытка.
    # Комиссии входа переводят результат через порог.
    bt, _ = replay(tmp_path, perp_close=1314, funding=[(2, -0.0005)])
    assert exits(tmp_path) == [("emergency_drawdown", ENTER + HOUR)] * 2
    assert bt.emergency_halt_triggered
