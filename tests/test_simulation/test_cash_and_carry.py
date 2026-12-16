"""Synthetic funding decisions and paired fills through the ordinary replay."""
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from crypto_bot.config.env import Config, EnvConfig
from crypto_bot.config.schemas import Settings
from crypto_bot.core.enums import StrategyType
from crypto_bot.core.types import Candle
from crypto_bot.data.funding import FundingEvent, HistoricalFundingSource
from crypto_bot.data.instruments import InstrumentCache
from crypto_bot.pipeline.factory import (
    build_portfolio_strategy,
    build_strategy_registry,
    resolve_rebalance_hours,
)
from crypto_bot.simulation.backtester import Backtester
from crypto_bot.simulation.historical_source import HistoricalCandleSource
from crypto_bot.storage.db import Database
from crypto_bot.strategy.cash_and_carry import CASH_AND_CARRY_V0_STRATEGY_NAME, CashAndCarryStrategy

ROOT = Path(__file__).resolve().parents[2]
SYMBOLS = ["BTC/USDT", "ETH/USDT"]
HOUR = 3_600_000
DAY = 24 * HOUR
START = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp() * 1000)
FIRST = START + HOUR
SECOND = FIRST + DAY
THIRD = SECOND + DAY


def settings_for(variant: str) -> Settings:
    settings = yaml.safe_load((ROOT / "config/funding_basis.yaml").read_text(encoding="utf-8"))
    settings["portfolio"]["cash_and_carry"].update(variant=variant, v0_g3_failed=variant == "V1")
    return Settings.from_dict(settings)


def test_registered_strategy_uses_fixed_utc_phase_and_funding_boundaries():
    settings = settings_for("V1")
    assert build_strategy_registry().get_type(CASH_AND_CARRY_V0_STRATEGY_NAME) == StrategyType.PORTFOLIO
    assert resolve_rebalance_hours(settings) == 24
    strategy = build_portfolio_strategy(settings)
    assert isinstance(strategy, CashAndCarryStrategy)
    assert strategy.variant == "V1"
    assert not strategy.decision_due(START)
    assert strategy.decision_due(FIRST)
    assert not strategy.decision_due(FIRST + 1)
    assert not strategy.decision_due(FIRST + HOUR)
    assert strategy.decision_due(SECOND)

    sym = SYMBOLS[0]
    outdated = FundingEvent(sym, FIRST - 168 * HOUR, -0.02, None)
    settled = FundingEvent(sym, FIRST, 0.0001, None)
    future = FundingEvent(sym, SECOND, -0.0002, None)
    assert strategy.should_hold(FIRST, [outdated, settled, future])
    assert not strategy.should_hold(SECOND, [outdated, settled, future])
    assert strategy.should_hold(FIRST, [FundingEvent(sym, FIRST, 0.0, None)])
    with pytest.raises(ValueError, match="missing settled funding"):
        strategy.should_hold(FIRST, [outdated, future])


@pytest.mark.parametrize(("rates", "holds"), [
    ([-0.0001, -0.0002, 0.0003], True),
    ([-0.0001, -0.0002, 0.0002999999999999999], False),
    ([-1e-40, -0.0001, -0.0002, 0.0003], False),
])
def test_v1_uses_exact_decimal_sign_for_settled_funding(rates, holds):
    strategy = build_portfolio_strategy(settings_for("V1"))
    events = [FundingEvent(SYMBOLS[0], FIRST - i * HOUR, rate, None) for i, rate in enumerate(rates)]
    assert strategy.should_hold(FIRST, events) is holds


@pytest.mark.parametrize("rate", [float("nan"), float("inf"), float("-inf")])
def test_v1_rejects_non_finite_settled_funding(rate):
    strategy = build_portfolio_strategy(settings_for("V1"))
    settled = FundingEvent(SYMBOLS[0], FIRST, rate, None)
    with pytest.raises(ValueError, match="non-finite funding rate"):
        strategy.should_hold(FIRST, [settled])


def make_replay(
    tmp_path, variant="V0", *, btc_events=None, stop_at=None, max_open_positions=4,
    portfolio_max_positions=4, missing_spot_at=None, with_snapshot=True,
):
    source = HistoricalCandleSource()
    for symbol, price in zip(SYMBOLS, [40_000.0, 2_000.0], strict=True):
        for market in ("spot", "linear"):
            candles = []
            for ts in range(START - HOUR, THIRD, HOUR):
                at = ts + HOUR
                if symbol == SYMBOLS[0] and market == "spot" and at == missing_spot_at:
                    continue
                mark = price * 1.04 if symbol == SYMBOLS[0] and market == "linear" and at == stop_at else price
                candles.append(Candle(ts, mark, mark, mark, mark, 1.0))
            source.load_all(symbol, "1h", candles, market=market)

    funding = HistoricalFundingSource()
    if btc_events is None:
        btc_events = [(START - HOUR, 0.00005), (FIRST, 0.0001), (SECOND, -0.0002), (THIRD, 0.0002)]
    funding.load_events(SYMBOLS[0], [FundingEvent(SYMBOLS[0], ts, rate, None) for ts, rate in btc_events])
    funding.load_events(SYMBOLS[1], [FundingEvent(SYMBOLS[1], START - HOUR, 0.0001, None)])

    raw = settings_for(variant).model_dump(by_alias=True)
    raw["risk"]["group_stop_fraction"] = 0.01 if stop_at else None
    raw["risk"]["max_open_positions"] = max_open_positions
    raw["portfolio"]["risk"]["max_positions"] = portfolio_max_positions
    cache = InstrumentCache.from_snapshot(
        ROOT / "data/instruments/bybit_instruments_2026-10-06T0742Z.json"
    ) if with_snapshot else InstrumentCache(None)
    db_path = tmp_path / "carry.db"
    db = Database(db_path)
    try:
        backtest = Backtester(
            Config(settings=Settings.from_dict(raw), env=EnvConfig()),
            symbols=SYMBOLS, timeframes="1h", start_ms=START, end_ms=THIRD,
            source=source, db=db, strategy_mode=StrategyType.PORTFOLIO,
            instrument_cache=cache, funding_source=funding,
        )
    except Exception:
        db.close()
        raise
    return backtest, db_path


@pytest.mark.parametrize("variant", ["V0", "V1"])
def test_carry_replay_enters_at_utc_phase_and_v1_exits_both_legs(tmp_path, variant):
    backtest, db_path = make_replay(tmp_path, variant)
    backtest.run()

    db = Database(db_path)
    try:
        positions = [
            tuple(row) for row in db.conn.execute("""
                SELECT symbol, market, opened_at_ms, closed_at_ms, closed_by
                FROM positions ORDER BY opened_at_ms, symbol, market
            """)
        ]
        first_exit = (None, None) if variant == "V0" else (SECOND, "rebalance")
        assert positions == [
            (SYMBOLS[0], "linear", FIRST, *first_exit),
            (SYMBOLS[0], "spot", FIRST, *first_exit),
            (SYMBOLS[1], "linear", FIRST, None, None),
            (SYMBOLS[1], "spot", FIRST, None, None),
            *([
                (SYMBOLS[0], "linear", THIRD, None, None),
                (SYMBOLS[0], "spot", THIRD, None, None),
            ] if variant == "V1" else []),
        ]
        funding_payments = db.conn.execute("SELECT COUNT(*) FROM funding_payments").fetchone()[0]
        assert funding_payments == (2 if variant == "V0" else 1)
    finally:
        db.close()


def test_carry_pair_stop_on_decision_tick_waits_until_next_day(tmp_path):
    backtest, db_path = make_replay(tmp_path, stop_at=SECOND)
    backtest.run()
    assert backtest.group_stop_count == 1

    db = Database(db_path)
    try:
        rows = db.conn.execute("""
            SELECT opened_at_ms, closed_at_ms, closed_by, COUNT(*)
            FROM positions WHERE symbol = ?
            GROUP BY opened_at_ms, closed_at_ms, closed_by ORDER BY opened_at_ms
        """, (SYMBOLS[0],))
        assert [tuple(row) for row in rows] == [(FIRST, SECOND, "group_stop", 2), (THIRD, None, None, 2)]
    finally:
        db.close()


@pytest.mark.parametrize(("options", "error"), [
    ({"btc_events": []}, "missing funding history"),
    ({"variant": "V1", "btc_events": [(SECOND, 0.001)]}, "missing funding warmup"),
    ({"variant": "V1", "btc_events": [(START - 168 * HOUR, 0.001), (SECOND, 0.001)]}, "missing settled funding"),
    ({"max_open_positions": 3}, "risk.max_open_positions=3"),
    ({"portfolio_max_positions": 3}, "portfolio risk limits"),
    ({"missing_spot_at": FIRST}, "missing or invalid spot price"),
])
def test_carry_replay_fails_explicitly_when_a_dependency_is_missing(tmp_path, options, error):
    backtest, db_path = make_replay(tmp_path, **options)
    with pytest.raises(ValueError, match=error):
        backtest.run()

    db = Database(db_path)
    try:
        assert db.conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 0
    finally:
        db.close()


def test_carry_replay_rejects_an_instrument_cache_without_snapshot(tmp_path):
    with pytest.raises(ValueError, match="requires an instrument snapshot"):
        make_replay(tmp_path, with_snapshot=False)
