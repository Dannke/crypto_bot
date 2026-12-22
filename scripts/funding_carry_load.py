"""Load the linear carry archive and verify independent funding evidence."""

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
from scripts.funding_carry_b3 import audit_b3
from scripts.funding_carry_evidence import read_evidence

HOUR = base.HOUR
START, END = base.START, base.END
OUTPUT = base.ROOT / "data" / "funding_carry.db"
MANIFEST_VERSION = 1
MANIFEST = OUTPUT.with_suffix(".b3.json")
MAX_GAP = 8 * HOUR


def research_windows() -> dict[str, tuple[int, int]]:
    return {
        "train": (base.TRAIN_START, base.TRAIN_END),
        "validation": (base.TRAIN_END, base.VALIDATION_END),
        "test": (base.VALIDATION_END, END),
    }


def candidates() -> tuple[str, ...]:
    cache = InstrumentCache.from_snapshot(base.SNAPSHOT, base.SNAPSHOT_SHA256)
    print(f"snapshot sha256={base.SNAPSHOT_SHA256}")
    result = []
    for symbol in MARKET_QUOTE_VOLUME:
        spec = cache.get_spec(symbol, "linear")
        if spec is None or spec.launch_time_ms is None:
            raise DataFeedError(f"{symbol}: missing launch or specification")
        if spec.launch_time_ms > START:
            print(
                f"{symbol}: excluded, launch {base.utc_label(spec.launch_time_ms)} after warmup start"
            )
        elif not cache.is_tradable(symbol, "linear", at_ms=START):
            print(f"{symbol}: excluded, {spec.contract_type} {spec.status}")
        else:
            print(f"{symbol}: eligible by snapshot, external evidence required")
            result.append(symbol)
    if len(result) < 6:
        raise DataFeedError("not testable: fewer than six eligible instruments")
    return tuple(result)


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise DataFeedError("duplicate key in B3 manifest")
        result[key] = value
    return result


def _json_bytes(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def read_manifest(path: Path, digest: str, symbols: tuple[str, ...]) -> dict:
    raw = path.read_bytes()
    if not digest or hashlib.sha256(raw).hexdigest() != digest:
        raise DataFeedError("B3 manifest SHA-256 mismatch")
    doc = json.loads(raw, object_pairs_hook=_unique_keys)
    if not isinstance(doc, dict) or type(doc.get("version")) is not int:
        raise DataFeedError("invalid B3 manifest")
    expected = manifest_identity(symbols)
    if any(doc.get(key) != value for key, value in expected.items()):
        raise DataFeedError("B3 manifest identity or admission mismatch")
    evidence_hash = doc.get("evidence_sha256")
    reports = doc.get("reports")
    passes = doc.get("passes_sha256")
    if (
        not isinstance(evidence_hash, str)
        or not re.fullmatch(r"[a-f0-9]{64}", evidence_hash)
        or not isinstance(reports, dict)
        or set(reports) != set(symbols)
        or not isinstance(passes, dict)
        or set(passes) != set(symbols)
    ):
        raise DataFeedError("B3 manifest malformed")
    for symbol in symbols:
        pair = passes[symbol]
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                for value in pair
            )
            or pair[0] != pair[1]
        ):
            raise DataFeedError(f"{symbol}: invalid hashes for compared funding passes")
    return doc


def manifest_identity(symbols: tuple[str, ...]) -> dict:
    return {
        "version": MANIFEST_VERSION,
        "status": "G1_PASS",
        "exchange": "Bybit",
        "market": "linear",
        "instrument_sha256": base.SNAPSHOT_SHA256,
        "symbols": list(symbols),
        "warmup_start_ms": START,
        "windows": {name: list(bounds) for name, bounds in research_windows().items()},
    }


def _page_bounds(start: int, end: int, shift: int):
    width = base.FUNDING_WINDOW
    if end < start or not 0 <= shift < width - MAX_GAP:
        raise ValueError("invalid funding page grid")
    left = start
    right = min(start + width - 1 - shift, end)
    while True:
        yield left, right
        if right == end:
            break
        left = right - MAX_GAP + 1
        right = min(end, left + width - 1)


def _index_page(rows: list, symbol: str, left: int, right: int) -> dict[int, dict]:
    page = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("symbol") != symbol.replace("/", ""):
            raise DataFeedError(f"{symbol}: response symbol mismatch")
        raw_ts = row.get("fundingRateTimestamp")
        if not isinstance(raw_ts, str) or not re.fullmatch(r"[0-9]{1,16}", raw_ts):
            raise DataFeedError(f"{symbol}: invalid funding timestamp")
        ts = int(raw_ts)
        if ts in page or not left <= ts <= right or ts % HOUR:
            raise DataFeedError(f"{symbol}: duplicate or unexpected event at {base.utc_label(ts)}")
        page[ts] = row
    if list(page) not in (sorted(page), sorted(page, reverse=True)):
        raise DataFeedError(f"{symbol}: unordered funding page")
    return page


async def _funding_pass(session, symbol: str, start: int, end: int, shift: int) -> dict[int, dict]:
    combined = {}
    previous_right = None
    previous_page = {}
    for left, right in _page_bounds(start, end, shift):
        rows = await base.get_funding_page(session, symbol, left, right)
        page = _index_page(rows, symbol, left, right)
        if previous_right is not None:
            earlier = {ts: row for ts, row in previous_page.items() if ts >= left}
            overlap = {ts: row for ts, row in page.items() if ts <= previous_right}
            if _json_bytes(earlier) != _json_bytes(overlap):
                raise DataFeedError(f"{symbol}: conflicting overlap at {base.utc_label(left)}")
        combined.update(page)
        previous_right, previous_page = right, page
    return dict(sorted(combined.items()))


async def repeat_funding_rows(
    session, symbol: str, start: int, end: int
) -> tuple[dict[int, dict], list[str]]:
    """Compare two complete bounded passes before interpreting the original rates."""
    left, right = start - MAX_GAP, end + MAX_GAP
    first = await _funding_pass(session, symbol, left, right, 0)
    second = await _funding_pass(session, symbol, left, right, base.FUNDING_WINDOW // 2)
    hashes = [hashlib.sha256(_json_bytes(rows)).hexdigest() for rows in (first, second)]
    if hashes[0] != hashes[1]:
        mismatch = min(
            ts
            for ts in first.keys() | second.keys()
            if _json_bytes(first.get(ts)) != _json_bytes(second.get(ts))
        )
        raise DataFeedError(f"{symbol}: funding passes disagree at {base.utc_label(mismatch)}")
    prior = [ts for ts in first if ts <= start]
    following = [ts for ts in first if ts > end]
    if not prior or not following:
        raise DataFeedError(f"{symbol}: missing service edge")
    return {ts: row for ts, row in first.items() if prior[-1] <= ts <= following[0]}, hashes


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


def _publish(source: Path, destination: Path) -> None:
    if os.name == "nt":
        source.rename(destination)
    else:
        os.link(source, destination)


async def load(output: Path, evidence: Path, digest: str, manifest: Path | None = None) -> None:
    manifest = output.with_suffix(".b3.json") if manifest is None else manifest
    if (
        manifest.resolve() == output.resolve()
        or manifest.parent.resolve() != output.parent.resolve()
    ):
        raise ValueError("the archive and manifest need distinct names in the same directory")
    for destination in (output, manifest):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"refusing to overwrite {destination}")
    symbols = candidates()
    observations = read_evidence(evidence, digest, symbols)
    print(f"evidence sha256={digest}, interval=({base.utc_label(START)}, {base.utc_label(END)}]")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".funding-carry-") as tmp:
        staged = Path(tmp) / "archive.db"
        staged_manifest = Path(tmp) / "manifest.json"
        with closing(Database(staged)) as db:
            if int(db.schema_version()) < 12:
                raise StorageError("market-aware schema required")
            print(f"schema={db.schema_version()}, source={MAINNET_URL}, market=linear")
            candles, funding = CandleRepository(db), FundingRepository(db)
            raw = {}
            hashes = {}
            connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
            async with aiohttp.ClientSession(
                connector=connector, timeout=aiohttp.ClientTimeout(total=15)
            ) as session:
                for symbol in symbols:
                    raw[symbol], hashes[symbol] = await repeat_funding_rows(
                        session, symbol, START, END
                    )
                reports = audit_b3(symbols, raw, observations, START, research_windows())
                for symbol in symbols:
                    bars = await base.fetch_candles(
                        session, symbol, "linear", START, END, verify_overlap=True
                    )
                    if symbol == symbols[0]:
                        base.audit_split(bars)
                    if candles.upsert_many(symbol, "1h", bars, market="linear") != len(bars):
                        raise StorageError(f"{symbol}: incomplete candle insert")
                    stored = candles.fetch_since(
                        symbol, "1h", START, market="linear", until_ms=END - 1
                    )
                    if len(stored) != len(bars) or any(
                        (b.timestamp, b.open, b.high, b.low, b.close, b.volume)
                        != (c.timestamp, c.open, c.high, c.low, c.close, c.volume)
                        for b, c in zip(bars, stored, strict=True)
                    ):
                        raise StorageError(f"{symbol}: candle round-trip failed")
            print(f"fixed universe={symbols}, N={len(symbols)}, k={len(symbols) // 3}")
            for symbol, rows in raw.items():
                interior = {ts: row for ts, row in rows.items() if START < ts <= END}
                events = events_for(symbol, interior)
                if (
                    funding.upsert_many(events) != len(events)
                    or funding.get_events(symbol, START, END) != events
                ):
                    raise StorageError(f"{symbol}: funding round-trip failed")
                gaps = Counter((b - a) // HOUR for a, b in pairwise(interior))
                missing = sum(event.mark_price is None for event in events)
                print(
                    f"{symbol}: events={len(events)}, gaps_h={dict(sorted(gaps.items()))}, "
                    f"missing_mark={missing}/{len(events)} ({missing / len(events):.3%}), resolution=1e-8"
                )
            manifest_bytes = _json_bytes(
                {
                    **manifest_identity(symbols),
                    "evidence_sha256": digest,
                    "passes_sha256": hashes,
                    "reports": reports,
                }
            )
            manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
            staged_manifest.write_bytes(manifest_bytes)
            metadata = {
                "instrument_sha256": base.SNAPSHOT_SHA256,
                "manifest_sha256": manifest_hash,
                "manifest_version": str(MANIFEST_VERSION),
                "symbols": json.dumps(symbols),
                "origin": MAINNET_URL,
                "kline": "/v5/market/kline",
                "funding": BybitFundingClient.ENDPOINT,
                "market": "linear",
                "rate_unit": "1e-8",
                "loader_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            }
            with db.transaction() as conn:
                conn.executemany(
                    "INSERT INTO schema_meta (key,value) VALUES (?,?)",
                    [(f"funding_carry_{k}", v) for k, v in metadata.items()],
                )
            if db.conn.execute("PRAGMA quick_check").fetchall()[0][0] != "ok":
                raise StorageError("SQLite integrity check failed")
            if db.conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise StorageError("could not seal the database")
        _publish(staged_manifest, manifest)
        try:
            _publish(staged, output)
        except OSError:
            manifest.unlink()
            raise
    print(f"B3 manifest={manifest}, sha256={manifest_hash}")
    for symbol, report in reports.items():
        print(
            f"{symbol}: B3 {json.dumps({key: report[key] for key in ('windows', 'changes', 'observations')})}"
        )
    with output.open("rb") as stream:
        print(f"data sha256={hashlib.file_digest(stream, 'sha256').hexdigest()}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--evidence-sha256", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(load(args.output, args.evidence, args.evidence_sha256, args.manifest))
    except (OSError, sqlite3.Error, ValueError, DataFeedError, StorageError) as exc:
        print(f"G1 BLOCKED: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
