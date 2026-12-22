"""Fetch the two right-boundary settlements once, without modifying frozen SQLite data."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp

from crypto_bot.data.funding import BybitFundingClient, FundingEvent, HistoricalFundingSource
from crypto_bot.data.instruments import MAINNET_URL
from scripts.load_funding_basis import END, SYMBOLS, fetch_funding, utc_label

SOURCE = MAINNET_URL + BybitFundingClient.ENDPOINT


def _validate(events: list[FundingEvent]) -> None:
    if sorted(x.symbol for x in events) != sorted(SYMBOLS):
        raise ValueError("expected exactly one BTC and one ETH settlement")
    for e in events:
        if type(e.funding_time_ms) is not int or e.funding_time_ms != END:
            raise ValueError("settlement outside the registered boundary")
        if type(e.funding_rate) not in (int, float) or not math.isfinite(e.funding_rate):
            raise ValueError("invalid funding rate")
        if e.mark_price is not None and (
            type(e.mark_price) not in (int, float) or not math.isfinite(e.mark_price) or e.mark_price <= 0
        ):
            raise ValueError("invalid mark price")


def save_terminal(path: Path, events: list[FundingEvent]) -> str:
    """Publish a validated, complete file without replacing an earlier snapshot."""
    _validate(events)
    payload = {"source": SOURCE, "events": [asdict(e) for e in sorted(events, key=lambda e: e.symbol)]}
    raw = (json.dumps(payload, sort_keys=True, allow_nan=False) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "settlements.json"
        staged.write_bytes(raw)
        # На Windows rename запрещает замену существующего файла, на POSIX — нет.
        if os.name == "nt":
            os.rename(staged, path)
        else:
            os.link(staged, path)
    return hashlib.sha256(raw).hexdigest()


def read_terminal(path: Path) -> tuple[list[FundingEvent], str]:
    raw = path.read_bytes()
    obj = json.loads(raw)
    if not isinstance(obj, dict) or set(obj) != {"source", "events"} or obj["source"] != SOURCE:
        raise ValueError("unexpected settlement source")
    rows = obj["events"]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("invalid settlement list")
    events = [FundingEvent(**row) for row in rows]
    _validate(events)
    return events, hashlib.sha256(raw).hexdigest()


def apply_terminal(funding: HistoricalFundingSource, path: Path) -> str:
    events, digest = read_terminal(path)
    updates = {}
    for event in events:
        history = funding.events_up_to(2**63 - 1, event.symbol)
        if not history or history[-1].funding_time_ms >= END:
            raise ValueError("missing history or duplicate terminal settlement")
        updates[event.symbol] = [*history, event]
    for symbol, rows in updates.items():
        funding.load_events(symbol, rows)
    return digest


async def download(path: Path) -> str:
    if path.exists():
        raise FileExistsError(f"refusing to overwrite {path}")
    events = []
    connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
    async with aiohttp.ClientSession(connector=connector) as session:
        for symbol in SYMBOLS:
            # API включает обе границы. Последняя миллисекунда до END не является часовым расчётом.
            events.extend(await fetch_funding(session, symbol, END - 1, END + 1))
    return save_terminal(path, events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    target = parser.parse_args().output
    sha = asyncio.run(download(target))
    print(f"{utc_label(END)}: {len(SYMBOLS)} settlements, sha256={sha}")
