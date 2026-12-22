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
from scripts.funding_carry_b3 import Observation

H = loader.HOUR
SYMBOL = "BTC/USDT"


@pytest.mark.parametrize(
    "value", ["1e-9", "0.0001000000000000000000000000000000001", "NaN", 1e-8, "", "1e999"]
)
def test_precision_is_checked_before_float(value):
    with pytest.raises(DataFeedError):
        loader.rate_units(value)


def test_decimal_units():
    assert loader.rate_units("-0.000000010") == -1
    assert loader.rate_units("1e-4") == 10000


def event(ts):
    return dict(symbol="BTCUSDT", fundingRateTimestamp=str(ts), fundingRate="-0.00000001")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", ["wrong_market", "wrong_symbol", "duplicate", "limit", "unordered", "extra"]
)
async def test_invalid_funding_page(monkeypatch, fault):
    async def get_result(*args, **kwargs):
        rows = [event(t * H) for t in (0, 4, 8, 12, 16)]
        if fault == "wrong_symbol":
            rows[0]["symbol"] = "ETHUSDT"
        if fault == "duplicate":
            rows.append(rows[-1])
        if fault == "limit":
            rows = [rows[0]] * 200
        if fault == "unordered":
            rows[1], rows[2] = rows[2], rows[1]
        if fault == "extra":
            rows.insert(0, event(-9 * H))
        return dict(category="spot" if fault == "wrong_market" else "linear", list=rows)

    monkeypatch.setattr(loader.base, "get_result", get_result)
    with pytest.raises(DataFeedError):
        await loader.repeat_funding_rows(None, SYMBOL, 0, 12 * H)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "left", "right", "omit", "conflict", "overlap"])
async def test_repeated_funding_with_two_page_grids(monkeypatch, fault):
    origin, end = 16 * H, 480 * H
    bounds = []
    pass_number = 0

    async def get_result(*args, **kwargs):
        nonlocal pass_number
        left, right = kwargs["startTime"], kwargs["endTime"]
        if left == origin - 8 * H:
            pass_number += 1
        bounds.append((pass_number, left, right))
        rows = []
        for t in range(8 * H, end + 8 * H + 1, 4 * H):
            if not left <= t <= right:
                continue
            if (fault == "left" and t <= origin) or (fault == "right" and t > end):
                continue
            if fault == "omit" and pass_number == 2 and t == 52 * H:
                continue
            row = event(t)
            if fault == "conflict" and pass_number == 2 and t == 52 * H:
                row["fundingRate"] = "-0.000000010"
            if fault == "overlap" and t == 192 * H and left > origin - 8 * H:
                continue
            rows.append(row)
        return dict(category="linear", list=rows[::-1] if pass_number == 2 else rows)

    monkeypatch.setattr(loader.base, "get_result", get_result)
    if fault:
        with pytest.raises(
            DataFeedError,
            match={
                "left": "edge",
                "right": "edge",
                "omit": "disagree",
                "conflict": "disagree",
                "overlap": "overlap",
            }[fault],
        ):
            await loader.repeat_funding_rows(None, SYMBOL, origin, end)
        return
    rows, hashes = await loader.repeat_funding_rows(None, SYMBOL, origin, end)
    assert list(rows) == list(range(origin, end + 4 * H + 1, 4 * H))
    assert hashes[0] == hashes[1] and len(hashes[0]) == 64
    first_grid = [(left, right) for n, left, right in bounds if n == 1]
    second_grid = [(left, right) for n, left, right in bounds if n == 2]
    assert (len(first_grid), len(second_grid)) == (3, 4)
    assert first_grid[0][1] - second_grid[0][1] == loader.base.FUNDING_WINDOW // 2
    for grid in (first_grid, second_grid):
        assert grid[0][0] == origin - 8 * H
        assert grid[-1][1] == end + 8 * H
        assert grid[0][1] - grid[1][0] + 1 == 8 * H


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "funding", "candle", "network", "precision", "evidence"])
async def test_staged_dataset(tmp_path, monkeypatch, fault):
    symbols = loader.candidates()
    assert "POL/USDT" not in symbols and len(symbols) == 8
    origin = loader.START
    monkeypatch.setattr(loader, "END", origin + 240 * H)
    monkeypatch.setattr(loader.base, "KLINE_LIMIT", 60)
    observed = []
    monkeypatch.setattr(loader.base, "audit_split", lambda bars: observed.append(len(bars)))
    monkeypatch.setattr(loader.base, "TRAIN_START", origin + 168 * H)
    monkeypatch.setattr(loader.base, "TRAIN_END", origin + 192 * H)
    monkeypatch.setattr(loader.base, "VALIDATION_END", origin + 216 * H)
    path = tmp_path / "evidence.json"
    output = tmp_path / "data.db"
    manifest = output.with_suffix(".b3.json")
    path.write_bytes(b"synthetic evidence")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    def read_evidence(evidence, actual, universe):
        assert evidence == path and universe == symbols
        if hashlib.sha256(evidence.read_bytes()).hexdigest() != actual:
            raise DataFeedError("B3 evidence SHA-256 mismatch")
        times = (origin + 172 * H, origin + 196 * H, origin + 220 * H)
        return {
            s: [
                Observation(t - 1, t * 1_000_000 - 1, t)
                for t in times
                if not (fault == "evidence" and s == symbols[-1] and t == times[-1])
            ]
            for s in symbols
        }

    monkeypatch.setattr(loader, "read_evidence", read_evidence)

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
        rows = [
            dict(event(ts), symbol=symbol)
            for ts in range(origin - 8 * H, origin + 249 * H, 4 * H)
            if left <= ts <= right
        ]
        if fault == "funding" and left > origin and rows:
            rows[0]["fundingRate"] = "0"
        if fault == "precision":
            for row in rows:
                if int(row["fundingRateTimestamp"]) == loader.END:
                    row["fundingRate"] = "1e-9"
        return dict(category="linear", list=rows[::-1])

    monkeypatch.setattr(loader.base, "get_result", get_result)
    with pytest.raises(DataFeedError, match="SHA-256"):
        await loader.load(output, path, "0" * 64)
    assert not observed
    if fault:
        with pytest.raises(
            DataFeedError,
            match={
                "funding": "overlap",
                "candle": "overlap",
                "network": "network",
                "precision": "precision",
                "evidence": "confirmation",
            }[fault],
        ):
            await loader.load(output, path, digest)
        assert not output.exists() and not manifest.exists()
        return
    await loader.load(output, path, digest)
    assert observed == [240]
    before = output.read_bytes()
    with pytest.raises(FileExistsError):
        await loader.load(output, path, digest)
    assert output.read_bytes() == before
    db_hash = hashlib.sha256(before).hexdigest()
    manifest_hash = hashlib.sha256(manifest.read_bytes()).hexdigest()

    def fail_if_rates_read(*args, **kwargs):
        pytest.fail("G2 read rates before validating admission")

    with monkeypatch.context() as blocked:
        blocked.setattr(FundingRepository, "get_events", fail_if_rates_read)
        with pytest.raises(DataFeedError, match="SHA-256"):
            g2.from_archive(output, "0" * 64, manifest, manifest_hash, path)
        other = tmp_path / "tampered.json"
        doc = json.loads(manifest.read_bytes())
        doc["reports"][symbols[0]]["confirmed_ms"] = []
        other.write_text(json.dumps(doc))
        with pytest.raises(DataFeedError, match="SHA-256"):
            g2.from_archive(output, db_hash, other, manifest_hash, path)
        with pytest.raises(DataFeedError, match="metadata"):
            g2.from_archive(
                output, db_hash, other, hashlib.sha256(other.read_bytes()).hexdigest(), path
            )
        original = path.read_bytes()
        path.write_bytes(original + b" altered")
        with pytest.raises(DataFeedError, match="SHA-256"):
            g2.from_archive(output, db_hash, manifest, manifest_hash, path)
        path.write_bytes(original)
    reports = g2.from_archive(output, db_hash, manifest, manifest_hash, path)
    assert all(r.flat == 1 and not r.passes_g2 for r in reports)
    assert output.read_bytes() == before
    with closing(Database(output, read_only=True)) as db:
        for symbol in symbols:
            bars = CandleRepository(db).fetch_since(symbol, "1h", 0, market="linear")
            assert [b.timestamp for b in bars] == list(range(origin, origin + 240 * H, H))
            assert CandleRepository(db).fetch_since(symbol, "1h", 0, market="spot") == []
            events = FundingRepository(db).get_events(symbol, origin, origin + 241 * H)
            assert [e.funding_time_ms for e in events] == list(
                range(origin + 4 * H, origin + 241 * H, 4 * H)
            )
            assert all(e.funding_rate == -1e-8 for e in events)
