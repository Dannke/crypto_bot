"""Synthetic-only tests for cross-sectional carry data admission."""

import hashlib
import json
from contextlib import closing

import pytest

from crypto_bot.core.exceptions import DataFeedError
from crypto_bot.data.funding import FundingRepository
from crypto_bot.storage.db import CandleRepository, Database
from scripts import funding_carry_g2 as g2
from scripts import funding_carry_load as loader

H = loader.HOUR
SYMBOL = "BTC/USDT"


def regime(start, until, first, hours):
    return {"from_ms": start * H, "until_ms": until * H, "first_ms": first * H, "hours": hours}


def test_schedule_change_and_boundaries():
    regimes = [regime(0, 12, 0, 4), regime(12, 25, 16, 8)]
    assert loader.expand_schedule(regimes, 0, 24 * H) == {4 * H, 8 * H, 16 * H, 24 * H}
    assert loader.expand_schedule(regimes, 4 * H, 23 * H) == {8 * H, 16 * H}


@pytest.mark.parametrize("regimes", [
    [], [regime(1, 25, 1, 4)], [regime(0, 24, 0, 8)], [regime(0, 25, 8, 8)],
    [regime(0, 25, 0, 0)], [regime(0, 12, 0, 4), regime(13, 25, 16, 8)],
    [regime(0, 13, 0, 4), regime(12, 25, 16, 8)],
])
def test_unconfirmed_schedule_is_rejected(regimes):
    with pytest.raises(DataFeedError):
        loader.expand_schedule(regimes, 0, 24 * H)


@pytest.mark.parametrize("value", ["1e-9", "0.0001000000000000000000000000000000001", "NaN", 1e-8, "", "1e999"])
def test_precision_is_checked_before_float(value):
    with pytest.raises(DataFeedError):
        loader.rate_units(value)


def test_decimal_units():
    assert loader.rate_units("-0.000000010") == -1
    assert loader.rate_units("1e-4") == 10000


def event(ts):
    return dict(symbol="BTCUSDT", fundingRateTimestamp=str(ts), fundingRate="-0.00000001")


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [(4,), (8,), (8, 12), (24,)])
async def test_missing_settlements_in_four_hour_schedule(monkeypatch, missing):
    expected = set(range(4 * H, 25 * H, 4 * H))

    async def get_result(*args, **kwargs):
        return dict(category="linear", list=[event(ts) for ts in sorted(expected) if ts // H not in missing])

    monkeypatch.setattr(loader.base, "get_result", get_result)
    with pytest.raises(DataFeedError, match="gap"):
        await loader.funding_rows(None, SYMBOL, expected, 0, 24 * H)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["wrong_market", "wrong_symbol", "duplicate", "limit", "unordered", "extra"])
async def test_invalid_funding_page(monkeypatch, fault):
    expected = {4 * H, 8 * H, 12 * H}

    async def get_result(*args, **kwargs):
        rows = [event(t) for t in sorted(expected)]
        if fault == "wrong_symbol":
            rows[0]["symbol"] = "ETHUSDT"
        if fault == "duplicate":
            rows.append(rows[-1])
        if fault == "limit":
            rows = [rows[0]] * 200
        if fault == "unordered":
            rows[1], rows[2] = rows[2], rows[1]
        if fault == "extra":
            rows.insert(0, event(0))
        return dict(category="spot" if fault == "wrong_market" else "linear", list=rows)

    monkeypatch.setattr(loader.base, "get_result", get_result)
    with pytest.raises(DataFeedError):
        await loader.funding_rows(None, SYMBOL, expected, 0, 12 * H)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "funding", "candle", "network", "precision"])
async def test_staged_dataset(tmp_path, monkeypatch, fault):
    symbols = loader.candidates()
    assert "POL/USDT" not in symbols and len(symbols) == 8
    origin = loader.START
    monkeypatch.setattr(loader, "END", origin + 200 * H)
    monkeypatch.setattr(loader.base, "KLINE_LIMIT", 60)
    observed = []
    monkeypatch.setattr(loader.base, "audit_split", lambda bars: observed.append(len(bars)))
    path = tmp_path / "schedule.json"
    output = tmp_path / "data.db"
    path.write_text(json.dumps({
        "market": "linear", "exchange": "Bybit", "source": "synthetic",
        "symbols": {s: [regime(origin // H, origin // H + 201, origin // H, 4)] for s in symbols},
    }))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    async def get_result(session, endpoint, **params):
        assert params["category"] == "linear"
        symbol = params["symbol"]
        if fault == "network":
            raise DataFeedError("network")
        if endpoint == "/v5/market/kline":
            left, right = params["start"], params["end"] + 1
            rows = [[str(ts), "1", "1", "1", "1", "0"] for ts in range(left, right, H)]
            if fault == "candle" and left > origin:
                rows[0][-1] = "0.0"
            return dict(category="linear", symbol=symbol, list=rows[::-1])
        assert endpoint == "/v5/market/funding/history"
        left, right = params["startTime"], params["endTime"]
        rows = [dict(event(ts), symbol=symbol) for ts in range(origin, origin + 201 * H, 4 * H) if left <= ts <= right]
        if fault == "funding" and left > origin + 1:
            rows[0]["fundingRate"] = "0"
        if fault == "precision" and right == loader.END:
            rows[-1]["fundingRate"] = "1e-9"
        return dict(category="linear", list=rows[::-1])

    monkeypatch.setattr(loader.base, "get_result", get_result)
    with pytest.raises(DataFeedError, match="SHA-256"):
        await loader.load(output, path, "0" * 64)
    assert not observed
    if fault:
        with pytest.raises(DataFeedError, match={"funding": "overlap", "candle": "overlap",
                                                "network": "network", "precision": "precision"}[fault]):
            await loader.load(output, path, digest)
        assert not output.exists()
        return
    await loader.load(output, path, digest)
    assert observed == [200]
    before = output.read_bytes()
    with pytest.raises(FileExistsError):
        await loader.load(output, path, digest)
    assert output.read_bytes() == before
    monkeypatch.setattr(loader.base, "TRAIN_START", origin + 168 * H)
    monkeypatch.setattr(loader.base, "TRAIN_END", origin + 192 * H)
    with pytest.raises(DataFeedError, match="SHA-256"):
        g2.from_archive(output, "0" * 64, path, digest)
    reports = g2.from_archive(output, hashlib.sha256(before).hexdigest(), path, digest)
    assert all(r.flat == 1 and not r.passes_g2 for r in reports)
    assert output.read_bytes() == before
    with closing(Database(output, read_only=True)) as db:
        for symbol in symbols:
            bars = CandleRepository(db).fetch_since(symbol, "1h", 0, market="linear")
            assert [b.timestamp for b in bars] == list(range(origin, origin + 200 * H, H))
            assert CandleRepository(db).fetch_since(symbol, "1h", 0, market="spot") == []
            events = FundingRepository(db).get_events(symbol, origin, origin + 201 * H)
            assert [e.funding_time_ms for e in events] == list(range(origin + 4 * H, origin + 201 * H, 4 * H))
            assert all(e.funding_rate == -1e-8 for e in events)
