"""Task 4 regression checks with locally generated exchange responses."""

from contextlib import closing

import pytest

from crypto_bot.core.exceptions import DataFeedError
from crypto_bot.data.funding import FundingEvent, FundingRepository
from crypto_bot.storage.db import CandleRepository, Database
from scripts import load_funding_basis as loader


@pytest.mark.asyncio
async def test_registered_load_stores_both_markets_and_funding(monkeypatch, tmp_path):
    funding_period = 8 * loader.HOUR
    output = tmp_path / "funding_basis.db"

    async def get_result(_session, endpoint, **params):
        if endpoint == "/v5/market/kline":
            start, end = params["start"], params["end"] + 1
            assert params["interval"] == "60"
            assert end - start <= 1000 * loader.HOUR
            price = "100" if params["category"] == "spot" else "101"
            return dict(category=params["category"], symbol=params["symbol"], list=[
                [str(ts), price, price, price, price, "2", "0"]
                for ts in reversed(range(start, end, loader.HOUR))
            ])
        if endpoint == "/v5/market/funding/history":
            start, end = params["startTime"], params["endTime"] + 1
            assert params["category"] == "linear"
            assert end - start <= 8 * 24 * loader.HOUR
            first = start + (-start % funding_period)
            return dict(category="linear", list=[
                dict(symbol=params["symbol"], fundingRateTimestamp=str(ts), fundingRate="0.0001")
                for ts in reversed(range(first, end, funding_period))
            ])
        if endpoint == "/v5/spot-margin-trade/collateral":
            return {"list": [{"currency": params["currency"], "collateralRatioList": [
                {"minQty": "2000", "collateralRatio": "0.9"},
                {"minQty": "0", "collateralRatio": "0.98"},
            ]}]}
        assert endpoint == "/v5/market/risk-limit"
        return {"category": "linear", "list": [
            {"symbol": params["symbol"], "isLowestRisk": 0, "maintenanceMargin": "0.005"},
            {"symbol": params["symbol"], "isLowestRisk": 1, "maintenanceMargin": "0.0033"},
        ]}

    monkeypatch.setattr(loader, "get_result", get_result)
    await loader.load(output)

    with closing(Database(output, read_only=True)) as db:
        assert db.schema_version() == "12"
        candles, funding = CandleRepository(db), FundingRepository(db)
        for symbol in loader.SYMBOLS:
            assert candles.available_markets(symbol, "1h") == ["linear", "spot"]
            for market, expected_close in (("spot", 100), ("linear", 101)):
                bars = candles.fetch_since(symbol, "1h", 0, market=market)
                assert len(bars) == (loader.END - loader.START) // loader.HOUR
                assert (bars[0].timestamp, bars[-1].timestamp) == (loader.START, loader.END - loader.HOUR)
                assert bars[-1].close == expected_close
            events = funding.get_events(symbol, 0, loader.END)
            assert len(events) == (loader.END - loader.START) // funding_period
            assert events[0] == FundingEvent(symbol, loader.START, 0.0001, None)
            assert events[-1].funding_time_ms == loader.END - funding_period
        margins = db.conn.execute("""SELECT symbol, collateral_ratio, maintenance_margin
                                    FROM funding_basis_margin_snapshot ORDER BY symbol""").fetchall()
        assert [tuple(row) for row in margins] == [(symbol, 0.98, 0.0033) for symbol in loader.SYMBOLS]
    with pytest.raises(FileExistsError):
        await loader.load(output)


@pytest.mark.asyncio
async def test_failed_load_does_not_publish_staging_db(monkeypatch, tmp_path):
    async def get_result(*_args, **_params):
        raise DataFeedError("simulated network error")

    monkeypatch.setattr(loader, "get_result", get_result)
    with pytest.raises(DataFeedError, match="simulated network error"):
        await loader.load(tmp_path / "funding_basis.db")
    assert list(tmp_path.iterdir()) == []


def test_funding_cadence_can_change_but_a_missing_event_fails():
    symbol = "ETH/USDT"
    hours = (0, 4, 8, 12, 20, 28, 36)
    events = [FundingEvent(symbol, h * loader.HOUR, 0.0, None) for h in hours]
    loader.audit_funding(symbol, events, 0, 44 * loader.HOUR)

    # Removing a settlement produces an isolated eight-hour gap in the 4h series.
    hours = (0, 4, 8, 16, 20, 24)
    events = [FundingEvent(symbol, h * loader.HOUR, 0.0, None) for h in hours]
    with pytest.raises(DataFeedError, match="funding coverage"):
        loader.audit_funding(symbol, events, 0, 28 * loader.HOUR)
