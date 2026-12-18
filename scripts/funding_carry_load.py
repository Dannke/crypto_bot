"""Audit independent Bybit schedules before fetching the linear-only carry dataset."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp

from crypto_bot.core.exceptions import DataFeedError, StorageError
from crypto_bot.data.funding import BybitFundingClient, FundingEvent, FundingRepository, rate_units
from crypto_bot.data.instruments import MAINNET_URL, InstrumentCache
from crypto_bot.simulation.market_constants import MARKET_QUOTE_VOLUME
from crypto_bot.storage.db import CandleRepository, Database
from scripts import load_funding_basis as base

HOUR = base.HOUR
START, END = base.START, base.END
OUTPUT = base.ROOT / "data" / "funding_carry.db"
SCHEDULE = base.ROOT / "data" / "funding_carry_schedule.json"


def candidates() -> tuple[str, ...]:
    cache = InstrumentCache.from_snapshot(base.SNAPSHOT, base.SNAPSHOT_SHA256)
    print(f"snapshot sha256={base.SNAPSHOT_SHA256}")
    result = []
    for symbol in MARKET_QUOTE_VOLUME:
        spec = cache.get_spec(symbol, "linear")
        if spec is None or spec.launch_time_ms is None:
            raise DataFeedError(f"{symbol}: missing launch or specification")
        if spec.launch_time_ms > START:
            print(f"{symbol}: excluded, launch {base.utc_label(spec.launch_time_ms)} after warmup start")
        elif not cache.is_tradable(symbol, "linear", at_ms=START):
            print(f"{symbol}: excluded, {spec.contract_type} {spec.status}")
        else:
            print(f"{symbol}: eligible by snapshot, schedule required")
            result.append(symbol)
    if len(result) < 6:
        raise DataFeedError("not testable: fewer than six eligible instruments")
    return tuple(result)


def expand_schedule(regimes: list, start: int, end: int) -> set[int]:
    """Expand contiguous [from, until) regimes, keeping only (start, end] events."""
    if not isinstance(regimes, list) or not regimes or start >= end:
        raise DataFeedError("empty schedule or invalid window")
    expected = set()
    previous = None
    for row in regimes:
        if not isinstance(row, dict):
            raise DataFeedError("invalid regime")
        left, right, first, hours = (row.get(k) for k in ("from_ms", "until_ms", "first_ms", "hours"))
        if any(type(x) is not int for x in (left, right, first, hours)):
            raise DataFeedError("integer timestamps and hours required")
        if not 1 <= hours <= 8 or any(x % HOUR for x in (left, right, first)):
            raise DataFeedError("invalid interval or off-grid timestamp")
        step = hours * HOUR
        if not left <= first < min(right, left + step):
            raise DataFeedError("invalid first settlement in regime")
        if (previous is None and left > start) or (previous is not None and previous != left):
            raise DataFeedError("schedule gap or overlap")
        previous = right
        begin = first + max(0, (start - first) // step + 1) * step
        expected.update(range(begin, min(right, end + 1), step))
    if previous is None or previous <= end or not expected:
        raise DataFeedError("schedule does not cover the right boundary")
    return expected


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise DataFeedError("duplicate key in schedule")
        result[key] = value
    return result


def read_schedule(path: Path, digest: str, symbols: tuple[str, ...]) -> dict[str, set[int]]:
    if not path.is_file():
        raise DataFeedError(f"B3: independent schedule missing: {path}")
    raw = path.read_bytes()
    if not digest or hashlib.sha256(raw).hexdigest() != digest:
        raise DataFeedError("B3: missing or mismatched schedule SHA-256")
    doc = json.loads(raw, object_pairs_hook=_unique_keys)
    if not isinstance(doc, dict) or doc.get("market") != "linear" or doc.get("exchange") != "Bybit":
        raise DataFeedError("B3: wrong exchange or market")
    source = doc.get("source")
    if not isinstance(source, str) or not source.strip() or BybitFundingClient.ENDPOINT in source:
        raise DataFeedError("B3: independent source required")
    series = doc.get("symbols")
    if not isinstance(series, dict) or set(series) != set(symbols):
        raise DataFeedError("B3: schedule universe mismatch")
    result = {}
    for symbol in symbols:
        try:
            result[symbol] = expand_schedule(series[symbol], START, END)
        except DataFeedError as exc:
            raise DataFeedError(f"{symbol}: {exc}") from exc
    return result


async def funding_rows(session, symbol: str, expected: set[int], start: int, end: int) -> dict[int, dict]:
    """Request overlapping pages and reject incomplete or conflicting responses."""
    limit = BybitFundingClient.MAX_RECORDS_PER_CALL
    api_symbol = symbol.replace("/", "")
    combined = {}
    left = start + 1
    while left <= end:
        right = min(end, left - 1 + base.FUNDING_WINDOW)
        response = await base.get_result(
            session, BybitFundingClient.ENDPOINT, category="linear", symbol=api_symbol,
            startTime=left, endTime=right, limit=limit,
        )
        rows = response.get("list")
        if response.get("category") != "linear" or not isinstance(rows, list) or len(rows) >= limit:
            raise DataFeedError(f"{symbol}: invalid or saturated page at {left}")
        page = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("symbol") != api_symbol:
                raise DataFeedError(f"{symbol}: response symbol mismatch")
            raw_ts = row.get("fundingRateTimestamp")
            if not isinstance(raw_ts, str) or not re.fullmatch("[0-9]{1,16}", raw_ts):
                raise DataFeedError(f"{symbol}: invalid funding timestamp")
            ts = int(raw_ts)
            if ts in page or not left <= ts <= right or ts not in expected:
                raise DataFeedError(f"{symbol}: duplicate or unexpected event at {ts}")
            if ts in combined and combined[ts] != row:
                raise DataFeedError(f"{symbol}: conflicting overlap at {ts}")
            page[ts] = row
        if list(page) not in (sorted(page), sorted(page, reverse=True)):
            raise DataFeedError(f"{symbol}: unordered funding page")
        missing = {ts for ts in expected if left <= ts <= right} - page.keys()
        if missing:
            raise DataFeedError(f"{symbol}: unconfirmed gap at {min(missing)}, missing={len(missing)}")
        combined.update(page)
        if right == end:
            break
        left = right - 8 * HOUR + 1
    if combined.keys() != expected:
        raise DataFeedError(f"{symbol}: funding coverage mismatch")
    return dict(sorted(combined.items()))


def events_for(symbol: str, rows: dict[int, dict]) -> list[FundingEvent]:
    events = []
    for ts, row in rows.items():
        try:
            units = rate_units(row.get("fundingRate"))
            raw = row.get("markPrice")
            if raw is not None and not isinstance(raw, str):
                raise ValueError
            mark = None if raw in (None, "") else float(raw)
            if mark is not None and (not math.isfinite(mark) or mark <= 0):
                raise ValueError
        except (ValueError, DataFeedError) as exc:
            raise DataFeedError(f"{symbol}: invalid mark or rate precision at {ts}") from exc
        events.append(FundingEvent(symbol, ts, units / 100_000_000, mark))
    return events


async def load(output: Path, schedule: Path, digest: str) -> None:
    if output.exists():
        raise FileExistsError(f"refusing to overwrite {output}")
    symbols = candidates()
    expected = read_schedule(schedule, digest, symbols)
    print(f"schedule sha256={digest}, interval=({base.utc_label(START)}, {base.utc_label(END)}]")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".funding-carry-") as tmp:
        staged = Path(tmp) / output.name
        with closing(Database(staged)) as db:
            if int(db.schema_version()) < 12:
                raise StorageError("market-aware schema required")
            print(f"schema={db.schema_version()}, source={MAINNET_URL}, market=linear")
            candles, funding = CandleRepository(db), FundingRepository(db)
            raw = {}
            connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
            async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=15)) as session:
                for symbol in symbols:
                    bars = await base.fetch_candles(session, symbol, "linear", START, END, verify_overlap=True)
                    if symbol == symbols[0]:
                        base.audit_split(bars)
                    if candles.upsert_many(symbol, "1h", bars, market="linear") != len(bars):
                        raise StorageError(f"{symbol}: incomplete candle insert")
                    stored = candles.fetch_since(symbol, "1h", START, market="linear", until_ms=END - 1)
                    if len(stored) != len(bars) or any(
                        (b.timestamp, b.open, b.high, b.low, b.close, b.volume)
                        != (c.timestamp, c.open, c.high, c.low, c.close, c.volume)
                        for b, c in zip(bars, stored, strict=True)
                    ):
                        raise StorageError(f"{symbol}: candle round-trip failed")
                    raw[symbol] = await funding_rows(session, symbol, expected[symbol], START, END)
            print(f"fixed universe={symbols}, N={len(symbols)}, k={len(symbols) // 3}")
            for symbol, rows in raw.items():
                events = events_for(symbol, rows)
                if funding.upsert_many(events) != len(events) or funding.get_events(symbol, START, END) != events:
                    raise StorageError(f"{symbol}: funding round-trip failed")
                gaps = Counter((b - a) // HOUR for a, b in pairwise(rows))
                missing = sum(event.mark_price is None for event in events)
                print(f"{symbol}: events={len(events)}, gaps_h={dict(sorted(gaps.items()))}, "
                      f"missing_mark={missing}/{len(events)} ({missing / len(events):.3%}), resolution=1e-8")
            metadata = {
                "instrument_sha256": base.SNAPSHOT_SHA256, "schedule_sha256": digest,
                "symbols": json.dumps(symbols), "origin": MAINNET_URL,
                "kline": "/v5/market/kline", "funding": BybitFundingClient.ENDPOINT,
                "market": "linear", "rate_unit": "1e-8",
                "loader_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            }
            with db.transaction() as conn:
                conn.executemany("INSERT INTO schema_meta (key,value) VALUES (?,?)",
                                 [(f"funding_carry_{k}", v) for k, v in metadata.items()])
            if db.conn.execute("PRAGMA quick_check").fetchall()[0][0] != "ok":
                raise StorageError("SQLite integrity check failed")
            if db.conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise StorageError("could not seal the database")
        if os.name == "nt":
            staged.rename(output)
        else:
            os.link(staged, output)
    with output.open("rb") as stream:
        print(f"data sha256={hashlib.file_digest(stream, 'sha256').hexdigest()}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schedule", type=Path, default=SCHEDULE)
    parser.add_argument("--schedule-sha256", default="")
    args = parser.parse_args()
    try:
        asyncio.run(load(OUTPUT, args.schedule, args.schedule_sha256))
    except (OSError, sqlite3.Error, ValueError, DataFeedError, StorageError) as exc:
        print(f"G1 BLOCKED: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
