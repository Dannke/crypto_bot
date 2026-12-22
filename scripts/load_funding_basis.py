#!/usr/bin/env python3
"""Load and validate the registered funding/basis dataset from Bybit mainnet."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from itertools import pairwise
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import aiohttp

from crypto_bot.core.exceptions import DataFeedError, StorageError
from crypto_bot.core.types import Candle
from crypto_bot.data.funding import BybitFundingClient, FundingEvent, FundingRepository
from crypto_bot.data.instruments import MAINNET_URL, InstrumentCache
from crypto_bot.simulation.walk_forward import calendar_split, pin_candles
from crypto_bot.storage.db import CandleRepository, Database

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "funding_basis.db"
SNAPSHOT = ROOT / "data" / "instruments" / "bybit_instruments_2026-10-06T0742Z.json"
SNAPSHOT_SHA256 = "dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c"
SYMBOLS = ("BTC/USDT", "ETH/USDT")
MARKETS = ("spot", "linear")
HOUR = 3_600_000
MAX_FUNDING_GAP = 8 * HOUR
FUNDING_WINDOW = 8 * 24 * HOUR
KLINE_LIMIT = 1000


def utc_ms(value: str) -> int:
    return int(datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp() * 1000)


def utc_label(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


TRAIN_START, TRAIN_END, VALIDATION_END, END = map(
    utc_ms, ("2024-01-01", "2025-05-10", "2025-11-24", "2026-09-17")
)
START = TRAIN_START - 168 * HOUR


async def get_result(
    session: aiohttp.ClientSession, endpoint: str, **params: str | int,
) -> dict[str, Any]:
    """Retry transient failures and report API status without dumping payloads."""
    label = f"{endpoint} {params.get('symbol', params.get('currency', ''))}".rstrip()
    for delay in (1, 2, 0):
        try:
            async with session.get(MAINNET_URL + endpoint, params=params) as response:
                response.raise_for_status()
                body = await response.json()
        except aiohttp.ClientResponseError as exc:
            problem = f"HTTP {exc.status}"
            if exc.status not in (408, 429) and exc.status < 500:
                raise DataFeedError(f"{label}: {problem}") from None
        except (aiohttp.ClientConnectionError, TimeoutError) as exc:
            problem = str(exc) or type(exc).__name__
        except (aiohttp.ClientError, ValueError):
            raise DataFeedError(f"{label}: invalid response") from None
        else:
            if not isinstance(body, dict):
                raise DataFeedError(f"{label}: expected a JSON object")
            code, result = body.get("retCode"), body.get("result")
            if code == 0 and isinstance(result, dict):
                return result
            problem = f"invalid result (retCode {code if isinstance(code, int) else 'missing'})"
            if code not in (10000, 10006, 10016):
                raise DataFeedError(f"{label}: {problem}")
        if delay:
            await asyncio.sleep(delay)
    raise DataFeedError(f"{label}: {problem}")


def audit_candles(symbol: str, market: str, candles: list[Candle], start: int, end: int) -> None:
    expected_count = (end - start) // HOUR
    timestamps = {c.timestamp for c in candles}
    missing = sum(ts not in timestamps for ts in range(start, end, HOUR))
    duplicates = len(candles) - len(timestamps)
    off_grid = sum(ts < start or ts >= end or ts % HOUR != 0 for ts in timestamps)
    print(f"{symbol} {market} 1h: {len(candles)}/{expected_count}; "
          f"missing {missing}; duplicates {duplicates}; off-grid {off_grid}", flush=True)
    if missing or duplicates or off_grid:
        raise DataFeedError(f"{symbol} {market}: candle coverage check failed")


async def fetch_candles(
    session: aiohttp.ClientSession, symbol: str, market: str, start: int, end: int,
    *, verify_overlap: bool = False,
) -> list[Candle]:
    api_symbol = symbol.replace("/", "")
    candles: list[Candle] = []
    previous = None
    stride = (KLINE_LIMIT - int(verify_overlap)) * HOUR
    for cursor in range(start, end, stride):
        left = cursor - HOUR if verify_overlap and cursor != start else cursor
        right = min(cursor + stride, end)
        result = await get_result(
            session, "/v5/market/kline", category=market, symbol=api_symbol,
            interval="60", start=left, end=right - 1, limit=KLINE_LIMIT,
        )
        rows = result.get("list")
        if (
            result.get("category") != market
            or result.get("symbol") != api_symbol
            or not isinstance(rows, list)
        ):
            raise DataFeedError(f"{symbol} {market}: unexpected kline series")
        if verify_overlap:
            if len(rows) != (right - left) // HOUR or not all(
                isinstance(row, list) and row and isinstance(row[0], str)
                and row[0].isascii() and row[0].isdigit() and len(row[0]) <= 16 for row in rows
            ):
                raise DataFeedError(f"{symbol}: invalid or incomplete candle page at {left}")
            times = [int(row[0]) for row in rows]
            grid = list(range(left, right, HOUR))
            if times == grid[::-1]:
                rows = rows[::-1]
            elif times != grid:
                raise DataFeedError(f"{symbol}: unexpected candle grid or order at {left}")
            if previous is not None:
                if rows[0] != previous:
                    raise DataFeedError(f"{symbol}: conflicting candle overlap at {left}")
                rows = rows[1:]
            previous = rows[-1]
        for row in rows:
            try:
                ts, op, hi, lo, cl, vol, *_ = row
                candle = Candle(int(ts), float(op), float(hi), float(lo), float(cl), float(vol))
            except (TypeError, ValueError, OverflowError):
                raise DataFeedError(f"{symbol} {market}: invalid kline record") from None
            if not left <= candle.timestamp < right:
                raise DataFeedError(f"{symbol} {market}: kline outside the requested page")
            values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
            if not all(map(isfinite, values)) or not (
                0 < candle.low <= min(candle.open, candle.close)
                <= max(candle.open, candle.close) <= candle.high and candle.volume >= 0
            ):
                raise DataFeedError(f"{symbol} {market}: invalid OHLCV at {utc_label(candle.timestamp)}")
            candles.append(candle)
    candles.sort(key=lambda c: c.timestamp)
    audit_candles(symbol, market, candles, start, end)
    return candles


def audit_funding(symbol: str, events: list[FundingEvent], start: int, end: int) -> None:
    times = [event.funding_time_ms for event in events]
    gaps = [b - a for a, b in pairwise(times)]
    interior = sum(
        max(before, after) < gap <= MAX_FUNDING_GAP
        for before, gap, after in zip(gaps, gaps[1:], gaps[2:], strict=False)
    )
    long_gaps = sum(gap > MAX_FUNDING_GAP for gap in gaps)
    duplicates = gaps.count(0)
    off_grid = sum(ts % HOUR != 0 or not start <= ts < end for ts in times)
    edge_gap = not times or times[0] - start >= MAX_FUNDING_GAP or end - times[-1] > MAX_FUNDING_GAP
    missing_mark = sum(event.mark_price is None for event in events)
    mark_fraction = f"{missing_mark / len(events):.1%}" if events else "n/a"
    coverage = f"{utc_label(times[0])} to {utc_label(times[-1])}" if times else "empty"
    print(f"{symbol} linear funding: {len(events)}; {coverage}; gaps {interior + long_gaps}; "
          f"edge gap {int(edge_gap)}; duplicates {duplicates}; off-grid {off_grid}; "
          f"missing markPrice {missing_mark}/{len(events)} ({mark_fraction})", flush=True)
    if interior or long_gaps or duplicates or off_grid or edge_gap:
        raise DataFeedError(f"{symbol}: funding coverage check failed")


async def get_funding_page(session, symbol: str, left: int, right: int) -> list:
    """Fetch a bounded, inclusive range and reject possible truncation."""
    limit = BybitFundingClient.MAX_RECORDS_PER_CALL
    result = await get_result(
        session, BybitFundingClient.ENDPOINT, category="linear", symbol=symbol.replace("/", ""),
        startTime=left, endTime=right, limit=limit,
    )
    rows = result.get("list")
    if result.get("category") != "linear" or not isinstance(rows, list) or len(rows) >= limit:
        raise DataFeedError(f"{symbol}: invalid or truncated funding page at {left}")
    return rows


async def fetch_funding(
    session: aiohttp.ClientSession, symbol: str, start: int, end: int,
) -> list[FundingEvent]:
    api_symbol = symbol.replace("/", "")
    events: list[FundingEvent] = []
    for left in range(start, end, FUNDING_WINDOW):
        right = min(left + FUNDING_WINDOW, end)
        rows = await get_funding_page(session, symbol, left, right - 1)
        for row in rows:
            try:
                ts = int(row["fundingRateTimestamp"])
                rate = float(row["fundingRate"])
                raw_mark = row.get("markPrice")
                mark = None if raw_mark in (None, "") else float(raw_mark)
                matching_symbol = row["symbol"] == api_symbol
            except (KeyError, TypeError, ValueError, OverflowError):
                raise DataFeedError(f"{symbol}: invalid funding event") from None
            if not matching_symbol or not left <= ts < right or not isfinite(rate) or (
                mark is not None and (not isfinite(mark) or mark <= 0)
            ):
                raise DataFeedError(f"{symbol}: invalid funding event or market mismatch")
            events.append(FundingEvent(symbol, ts, rate, mark))
    events.sort(key=lambda event: event.funding_time_ms)
    audit_funding(symbol, events, start, end)
    return events


async def fetch_margin_snapshot(session: aiohttp.ClientSession, symbol: str) -> tuple[float, float, str, str]:
    coin = symbol.split("/")[0]
    api_symbol = symbol.replace("/", "")
    collateral = await get_result(session, "/v5/spot-margin-trade/collateral", currency=coin)
    risk = await get_result(session, "/v5/market/risk-limit", category="linear", symbol=api_symbol)
    try:
        [coin_info] = [row for row in collateral["list"] if row["currency"] == coin]
        [first_collateral] = [row for row in coin_info["collateralRatioList"] if float(row["minQty"]) == 0]
        [first_risk] = [row for row in risk["list"] if row["symbol"] == api_symbol and row["isLowestRisk"] == 1]
        ratio = float(first_collateral["collateralRatio"])
        maintenance = float(first_risk["maintenanceMargin"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise DataFeedError(f"{symbol}: missing or invalid first margin tier") from None
    if risk.get("category") != "linear" or not (0 < ratio <= 1 and 0 < maintenance < 1):
        raise DataFeedError(f"{symbol}: invalid margin snapshot")
    return ratio, maintenance, json.dumps(first_collateral, sort_keys=True), json.dumps(first_risk, sort_keys=True)


def audit_instruments() -> None:
    specs = InstrumentCache.from_snapshot(SNAPSHOT, SNAPSHOT_SHA256)
    for symbol in SYMBOLS:
        for market in MARKETS:
            spec = specs.get_spec(symbol, market)
            if not specs.is_tradable(symbol, market, at_ms=START) or spec is None:
                raise DataFeedError(f"{symbol} {market}: instrument is ineligible at window start")
            launch = spec.launch_time_ms
            print(f"{symbol} {market}: launchTime {utc_label(launch) if launch is not None else 'absent'}")
            if market == "linear" and launch is None:
                raise DataFeedError(f"{symbol} {market}: launchTime required")


def audit_split(candles: list[Candle]) -> None:
    split = calendar_split(pin_candles(candles, TRAIN_START, END), HOUR, 0.5, True, 0.2)
    for i, label in enumerate(("train", "validation", "test")):
        left, right = split[2 * i:2 * i + 2]
        print(f"{label}: [{utc_label(left)}, {utc_label(right)}); {(right - left) // HOUR} hourly bars")
    if split != (TRAIN_START, TRAIN_END, TRAIN_END, VALIDATION_END, VALIDATION_END, END):
        raise DataFeedError("BTC linear split differs from the registered window")


async def load(output: Path) -> None:
    if output.exists():
        raise FileExistsError(f"output already exists: {output}")
    audit_instruments()
    print(f"Bybit mainnet: [{utc_label(START)}, {utc_label(END)})", flush=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".funding-basis-") as temp_dir:
        staged = Path(temp_dir) / output.name
        with closing(Database(staged)) as db:
            schema = db.schema_version()
            if int(schema) < 12:
                raise StorageError(f"expected market-aware schema v12 or newer, got {schema}")
            candles, funding = CandleRepository(db), FundingRepository(db)
            connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                for symbol in SYMBOLS:
                    for market in MARKETS:
                        print(f"Fetching {symbol} {market} 1h...", flush=True)
                        bars = await fetch_candles(session, symbol, market, START, END)
                        if symbol == "BTC/USDT" and market == "linear":
                            audit_split(bars)
                        if candles.upsert_many(symbol, "1h", bars, market=market) != len(bars):
                            raise StorageError(f"{symbol} {market}: incomplete candle insert")
                    print(f"Fetching {symbol} linear funding...", flush=True)
                    funding.upsert_many(await fetch_funding(session, symbol, START, END))
                snapshot_ms = int(datetime.now(UTC).timestamp() * 1000)
                margins = [
                    (symbol, snapshot_ms, MAINNET_URL, *await fetch_margin_snapshot(session, symbol))
                    for symbol in SYMBOLS
                ]
            with db.transaction() as conn:
                conn.execute("""CREATE TABLE funding_basis_margin_snapshot (
                    symbol TEXT PRIMARY KEY NOT NULL,
                    fetched_at_ms INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    collateral_ratio REAL NOT NULL,
                    maintenance_margin REAL NOT NULL,
                    collateral_tier_json TEXT NOT NULL,
                    risk_tier_json TEXT NOT NULL
                )""")
                conn.executemany("INSERT INTO funding_basis_margin_snapshot VALUES (?, ?, ?, ?, ?, ?, ?)", margins)
                conn.execute("INSERT INTO schema_meta (key, value) VALUES (?, ?)",
                             ("funding_basis_instrument_snapshot_sha256", SNAPSHOT_SHA256))
            if db.conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise StorageError("SQLite integrity check failed")
            # Publish one self-contained file; the staging database is disposable.
            if db.conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0] != "delete":
                raise StorageError("could not close the staging WAL")
        # Both operations fail if another run already published the database.
        if os.name == "nt":
            staged.rename(output)
        else:
            os.link(staged, output)
    print(f"Margin snapshot: {len(margins)} symbols at {utc_label(snapshot_ms)}")
    print(f"G1 passed: {output} (schema v{schema})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        asyncio.run(load(OUTPUT))
    except (DataFeedError, StorageError, OSError, sqlite3.Error) as exc:
        print(f"Task 4 failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
