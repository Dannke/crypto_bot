"""Collect an immutable, time-only inventory before any primary series is requested."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import islice
from pathlib import Path
from urllib.parse import urlencode

import requests

from crypto_bot.core.exceptions import DataFeedError
from scripts import load_funding_basis as base
from scripts.funding_carry_b3 import Observation
from scripts.funding_carry_tickers import (
    parse_cryptohft_parquet,
    parse_tardis_csv,
    parse_tardis_replay,
)

DEFAULT = base.ROOT / "data" / "funding_carry_evidence.jsonl"
HFT_START = datetime(2025, 6, 28, tzinfo=UTC)
VERSION = 1


@dataclass(frozen=True)
class Partition:
    source: str
    symbol: str
    at: datetime

    @property
    def url(self) -> str:
        name = self.symbol.replace("/", "")
        if self.source == "csv":
            return f"https://datasets.tardis.dev/v1/bybit/derivative_ticker/{self.at:%Y/%m/%d}/{name}.csv.gz"
        if self.source == "replay":
            query = urlencode(
                {
                    "filters": json.dumps(
                        [{"channel": "tickers", "symbols": [name]}], separators=(",", ":")
                    ),
                    "from": self.at.strftime("%Y-%m-%dT%H:%M:00.000Z"),
                    "offset": 0,
                }
            )
            return "https://api.tardis.dev/v1/data-feeds/bybit?" + query
        return f"https://api.cryptohftdata.com/v1/download?file=bybit/{self.at:%Y-%m-%d/%H}/{name}_mark_price.parquet"


def inventory(symbols: tuple[str, ...]) -> Iterator[Partition]:
    start = datetime.fromtimestamp((base.START - base.MAX_FUNDING_GAP) // 1000, UTC)
    end = datetime.fromtimestamp((base.END + base.MAX_FUNDING_GAP) // 1000, UTC)
    day = start.replace(hour=0)
    while day <= end:
        if day.day == 1:
            for symbol in symbols:
                yield Partition("csv", symbol, day)
                if day.date().isoformat() in ("2024-01-01", "2025-06-01", "2026-04-01"):
                    yield Partition("replay", symbol, day.replace(hour=8))
        day += timedelta(days=1)
    hour = max(start, HFT_START)
    while hour <= end:
        for symbol in symbols:
            yield Partition("hft", symbol, hour)
        hour += timedelta(hours=1)


def encode(value: object) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    )


def header(symbols: tuple[str, ...]) -> bytes:
    return encode(
        {
            "version": VERSION,
            "symbols": symbols,
            "snapshot": base.SNAPSHOT_SHA256,
            "start_ms": base.START,
            "end_ms": base.END,
            "before_hft_catalog": HFT_START.isoformat(),
        }
    )


def download(session: requests.Session, part: Partition) -> bytes:
    for retry in range(4):
        try:
            response = session.get(part.url, timeout=(15, 60))
        except requests.RequestException:
            if retry == 3:
                raise DataFeedError(f"archive connection failed: {part.url}") from None
            time.sleep(2**retry)
            continue
        if response.status_code == 404 and part.source == "hft":
            try:
                error = response.json()
            except ValueError:
                error = None
            if isinstance(error, dict) and "not found" in str(error.get("error", "")).lower():
                return encode([part.url, 404])
        if response.status_code == 200:
            break
        if response.status_code not in (408, 429, 500, 502, 503, 504) or retry == 3:
            raise DataFeedError(f"archive HTTP {response.status_code}: {part.url}")
        delay = response.headers.get("Retry-After", "")
        time.sleep(
            max(
                2**retry,
                int(delay) if delay.isdigit() else 60 if response.status_code == 429 else 0,
            )
        )
    data = response.content
    digest = hashlib.sha256(data).hexdigest()
    try:
        if part.source == "csv":
            parsed = parse_tardis_csv(data, part.symbol, part.at.date())
        elif part.source == "replay":
            parsed = parse_tardis_replay(data, part.symbol, part.at)
        else:
            parsed = parse_cryptohft_parquet(data, part.symbol, part.at)
    except Exception as exc:
        raise DataFeedError(
            f"archive parse {type(exc).__name__}: {part.url} sha256={digest}"
        ) from None
    return encode(
        [
            part.url,
            200,
            digest,
            parsed.rows,
            parsed.empty,
            parsed.late,
            [[o.exchange_ms, o.received_ns, o.next_ms, True] for o in parsed.observations]
            + [
                [o.exchange_ms, o.received_ns, o.next_ms, False]
                for o in parsed.states
                if o not in parsed.observations
            ],
        ]
    )


def validate(part: Partition, line: bytes) -> list[Observation]:
    try:
        row = json.loads(line)
        if part.source == "hft" and row == [part.url, 404]:
            return []
        url, status, digest, rows, empty, late, values = row
        if (
            url != part.url
            or status != 200
            or not re.fullmatch("[0-9a-f]{64}", digest)
            or not all(type(x) is int and x >= 0 for x in (rows, empty, late))
            or not rows
            or not isinstance(values, list)
            or len(values) > rows - empty - late
            or bool(values) != bool(rows - empty - late)
        ):
            raise ValueError
        start = int(part.at.timestamp()) * 10**9
        stop = start + {"csv": 86400, "hft": 3600, "replay": 60}[part.source] * 10**9
        result = []
        for u, v, t, explicit in values:
            if (
                type(explicit) is not bool
                or (not explicit and part.source != "csv")
                or not all(type(x) is int for x in (u, v, t))
                or not start <= v < stop
                or u >= t
                or v >= t * 10**6
                or abs(u * 10**6 - v) >= 86400 * 10**9
            ):
                raise ValueError
            result.append(Observation(u, v, t, explicit))
        return result
    except (ValueError, TypeError, UnicodeError) as exc:
        raise DataFeedError(f"B3: invalid partition {part.url}") from exc


def read_evidence(
    path: Path, digest: str, symbols: tuple[str, ...]
) -> dict[str, list[Observation]]:
    if not path.is_file() or not re.fullmatch("[a-f0-9]{64}", digest):
        raise DataFeedError("B3: missing evidence or SHA-256")
    result = {s: [] for s in symbols}
    sha = hashlib.sha256()
    with path.open("rb") as src:
        first = src.readline()
        if first != header(symbols):
            raise DataFeedError("B3: evidence universe, version or snapshot mismatch")
        sha.update(first)
        for part in inventory(symbols):
            line = src.readline()
            sha.update(line)
            result[part.symbol].extend(validate(part, line))
        if src.read(1) or sha.hexdigest() != digest:
            raise DataFeedError("B3: extra partitions or evidence SHA-256 mismatch")
    for symbol, items in result.items():
        for a, b in (
            (base.TRAIN_START, base.TRAIN_END),
            (base.TRAIN_END, base.VALIDATION_END),
            (base.VALIDATION_END, base.END),
        ):
            if not any(o.explicit and a < o.next_ms <= b for o in items):
                raise DataFeedError(f"B3: no timely evidence for {symbol} in ({a}, {b}]")
    return result


def token(key: str) -> str:
    try:
        response = requests.post(
            "https://api.cryptohftdata.com/v1/jwt-token",
            headers={"X-API-Key": key, "Content-Type": "application/json"},
            timeout=30,
            allow_redirects=False,
        )
        if response.status_code == 200:
            value = response.json().get("jwt_token")
            if isinstance(value, str) and value:
                return value
    except (requests.RequestException, ValueError, AttributeError):
        pass
    raise DataFeedError("CryptoHFTData token exchange failed")


def fetch_pending(parts, key):
    """Keep credentials isolated from other providers and bound in-flight requests."""
    if not key:
        last = 0.0
        with requests.Session() as session:
            for n, part in parts:
                if part.source == "hft":
                    time.sleep(max(0, last + 1.02 - time.monotonic()))
                    last = time.monotonic()
                yield n, part, download(session, part)
        return
    local = threading.local()
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=8) as pool:

        def fetch(item):
            n, part = item
            if not hasattr(local, "session"):
                local.session = stack.enter_context(requests.Session())
            session = local.session
            if part.source == "hft":
                session.headers["Authorization"] = "Bearer " + access
            else:
                session.headers.pop("Authorization", None)
            return n, part, download(session, part)

        access = None
        refresh = 0.0
        while batch := list(islice(parts, 64)):
            if any(part.source == "hft" for _, part in batch) and time.monotonic() >= refresh:
                access = token(key)
                refresh = time.monotonic() + 3 * 3600
            yield from pool.map(fetch, batch)


def pending(db, symbols):
    for n, part in enumerate(inventory(symbols), 1):
        saved = db.execute("SELECT payload,sha FROM files WHERE url=?", (part.url,)).fetchone()
        if not saved:
            yield n, part
        elif hashlib.sha256(saved[0]).hexdigest() != saved[1]:
            raise DataFeedError(f"B3: corrupt cache at {part.url}")


def collect(path: Path, symbols: tuple[str, ...], key: str | None = None) -> str:
    if path.exists():
        raise DataFeedError(f"refusing to overwrite {path}")
    cache = path.with_suffix(".partial.sqlite")
    with closing(sqlite3.connect(cache)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS files (url TEXT PRIMARY KEY, payload BLOB NOT NULL, sha TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, header BLOB NOT NULL)"
        )
        db.execute("INSERT OR IGNORE INTO config VALUES (1,?)", (header(symbols),))
        db.commit()
        if db.execute("SELECT header FROM config WHERE id=1").fetchone()[0] != header(symbols):
            raise DataFeedError("B3: incompatible checkpoint")
        total = sum(1 for _ in inventory(symbols))
        print(f"inventory={total} cache={cache}", flush=True)
        for n, part, line in fetch_pending(pending(db, symbols), key):
            validate(part, line)
            with db:
                db.execute(
                    "INSERT INTO files VALUES (?,?,?)",
                    (part.url, line, hashlib.sha256(line).hexdigest()),
                )
            if n % 50 == 0 or n == 1:
                print(f"{n}/{total} {part.source} {part.at.isoformat()}", flush=True)
        sha = hashlib.sha256()
        with path.open("xb") as out:
            out.write(header(symbols))
            sha.update(header(symbols))
            for part in inventory(symbols):
                line = db.execute("SELECT payload FROM files WHERE url=?", (part.url,)).fetchone()[
                    0
                ]
                out.write(line)
                sha.update(line)
    digest = sha.hexdigest()
    read_evidence(path, digest, symbols)
    return digest


def main() -> int:
    from scripts.funding_carry_load import candidates

    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT)
    args = parser.parse_args()
    try:
        digest = collect(args.output, candidates(), os.environ.get("CRYPTOHFTDATA_API_KEY"))
    except (DataFeedError, sqlite3.Error, OSError) as exc:
        print(f"G1 BLOCKED: {exc}", flush=True)
        return 1
    print(f"evidence sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
