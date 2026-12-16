"""Synthetic checks of two-market execution and K1 accounting."""

from pathlib import Path

import pytest

from crypto_bot.config.env import Config, EnvConfig
from crypto_bot.config.schemas import Settings
from crypto_bot.core.enums import Side, StrategyType
from crypto_bot.core.types import Candle
from crypto_bot.data.funding import FundingEvent, HistoricalFundingSource
from crypto_bot.data.instruments import InstrumentCache
from crypto_bot.simulation.backtester import Backtester
from crypto_bot.simulation.historical_source import HistoricalCandleSource
from crypto_bot.storage.db import Database

SYMBOL = "BTC/USDT"
HOUR = 3_600_000
START = 1_704_067_200_000
ENTER = START + HOUR
SETTLE = START + 8 * HOUR
SNAPSHOT = Path(__file__).resolve().parents[2] / "data/instruments/bybit_instruments_2026-10-06T0742Z.json"


@pytest.fixture
def backtester(tmp_path):
    config = Settings().model_dump()
    config["portfolio"]["strategy_name"] = "cross_sectional_momentum_v0"
    source = HistoricalCandleSource()
    for market, prices in (("spot", (1000.0, 1050.0)), ("linear", (1100.0, 1140.0))):
        candles = [
            Candle(ts, price, price, price, price, 1.0)
            for ts, price in zip((ENTER - HOUR, SETTLE - HOUR), prices, strict=True)
        ]
        source.load_all(SYMBOL, "1h", candles, market=market)
    funding = HistoricalFundingSource()
    funding.load_events(SYMBOL, [FundingEvent(SYMBOL, SETTLE, 0.0002, None)])
    db = Database(tmp_path / "pair.db")
    try:
        yield Backtester(
            Config(settings=Settings.model_validate(config), env=EnvConfig()),
            symbols=[SYMBOL], timeframes=["1h"], start_ms=ENTER, end_ms=SETTLE,
            source=source, db=db, strategy_mode=StrategyType.PORTFOLIO,
            instrument_cache=InstrumentCache.from_snapshot(SNAPSHOT), funding_source=funding,
        )
    finally:
        db.close()


def rows(db: Database, query: str) -> list[tuple]:
    return [tuple(row) for row in db.conn.execute(query).fetchall()]


def test_pair_matches_manual_cash_equity_margin_funding_and_liquidation(backtester):
    bt = backtester
    result = bt.open_pair(SYMBOL, "1h", ENTER)
    assert result.handled, result.message
    assert result.leg_group is not None
    assert result.size == 4.749
    spot, perp = bt._executor.tracker.positions
    assert (spot.market, spot.side, perp.market, perp.side) == ("spot", Side.LONG, "linear", Side.SHORT)
    assert spot.leg_group == perp.leg_group == result.leg_group

    # 4750 USDT / 1000.2 rounded down to the linear step 0.001.
    q, gross_spot = 4.749, 4.753754
    net_spot = gross_spot * 0.999
    short_entry = 1099.78
    short_entry_fee = q * short_entry * 0.00055
    cash_on_entry = 10_000 - gross_spot * 1000.2 - short_entry_fee
    assert spot.size == pytest.approx(net_spot)
    assert bt._executor.tracker.quote_balance == pytest.approx(cash_on_entry)
    assert bt._mark_to_market_equity(ENTER) == pytest.approx(
        cash_on_entry + net_spot * 1000 + q * (short_entry - 1100), abs=1e-8,
    )
    fills = rows(bt._db, "SELECT market, size, price, ts_ms FROM trades ORDER BY id")
    assert [(market, ts) for market, _, _, ts in fills] == [("spot", ENTER), ("linear", ENTER)]
    assert fills[0][1:3] == pytest.approx((gross_spot, 1000.2), rel=1e-12)
    assert fills[1][1:3] == pytest.approx((q, short_entry), rel=1e-12)

    bt._accrue_funding(SETTLE)
    bt._accrue_funding(SETTLE)
    funding = 1140 * q * 0.0002
    assert spot.funding_abs == 0
    assert perp.funding_abs == pytest.approx(funding)
    journal = rows(bt._db, "SELECT positions.market, amount FROM funding_payments JOIN positions ON positions.id = position_id")
    assert len(journal) == 1 and journal[0][0] == "linear"
    assert journal[0][1] == pytest.approx(-funding)

    spot_mark, perp_mark = 1050, 1140
    cash = cash_on_entry + funding
    perp_pnl = q * (short_entry - perp_mark)
    account = bt._executor.pair_account(bt._open_position_prices(SETTLE), {SYMBOL: (0.98, 0.0033)})
    assert account.quote_balance == pytest.approx(cash)
    assert account.equity == pytest.approx(cash + net_spot * spot_mark + perp_pnl)
    assert account.gross_exposure == pytest.approx(net_spot * spot_mark + q * perp_mark)
    assert account.net_exposure == pytest.approx(net_spot * spot_mark - q * perp_mark)
    assert account.margin_buffer == pytest.approx(cash + net_spot * spot_mark * 0.98 + perp_pnl - q * perp_mark * 0.0033)
    assert bt._executor.check_positions_range(SYMBOL, "1h", 0, 2000)["closed_by_sl"] == 0

    spot_sell, perp_buy = 1049.79, 1140.228
    liquidation = cash + net_spot * spot_sell * 0.999 + q * (short_entry - perp_buy) - q * perp_buy * 0.00055
    bt._record_equity(SETTLE, terminal=True)
    assert bt._executor.tracker.current_equity == pytest.approx(liquidation)
    assert all(leg.is_open for leg in bt._executor.tracker.positions)
    assert bt.close_pair(result.leg_group, SETTLE)["closed"] == 2
    assert bt._executor.tracker.current_equity == pytest.approx(liquidation)
    assert rows(bt._db, "SELECT status, closed_at_ms FROM positions ORDER BY id") == [("closed", SETTLE)] * 2


def test_rejected_second_leg_rolls_back_first_position_and_fill(backtester):
    db = backtester._db
    db.conn.execute("""CREATE TRIGGER reject_linear_fill BEFORE INSERT ON trades
                       WHEN NEW.market = 'linear' BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
    result = backtester.open_pair(SYMBOL, "1h", ENTER)
    assert not result.handled
    assert backtester._executor.tracker.positions == []
    assert rows(db, "SELECT COUNT(*) FROM positions") == [(0,)]
    assert rows(db, "SELECT COUNT(*) FROM trades") == [(0,)]
    assert rows(db, "SELECT accepted, outcome FROM decisions") == [(0, "no_position")]


def test_rejected_second_exit_keeps_the_pair_open(backtester):
    bt = backtester
    result = bt.open_pair(SYMBOL, "1h", ENTER)
    assert result.handled and result.leg_group is not None
    bt._db.conn.execute("""CREATE TRIGGER reject_linear_close BEFORE UPDATE ON positions
                          WHEN NEW.market = 'linear' BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
    with pytest.raises(ValueError, match="pair close rolled back"):
        bt.close_pair(result.leg_group, SETTLE)
    assert rows(bt._db, "SELECT status, closed_at_ms FROM positions ORDER BY id") == [("open", None)] * 2
    assert rows(bt._db, "SELECT COUNT(*) FROM trades") == [(2,)]
    assert all(leg.is_open for leg in bt._executor.tracker.positions)
    assert rows(bt._db, "SELECT accepted FROM decisions ORDER BY ts_ms") == [(1,), (0,)]


def test_pair_needs_two_global_slots(backtester):
    backtester._executor._settings.risk.max_open_positions = 1
    assert not backtester.open_pair(SYMBOL, "1h", ENTER).handled
    assert not backtester._executor.tracker.positions
    backtester._executor._settings.risk.max_open_positions = 2
    assert backtester.open_pair(SYMBOL, "1h", ENTER).handled
