"""Seed historical OHLCV from exchange into the local SQLite DB.

Forces mainnet by default (testnet has sparse historical data).
Override with ``--network testnet`` or ``--network auto`` (follows config).

Usage::

    python -m crypto_bot.simulation.seed_history BTC/USDT 1h --start 2025-01-01 --end 2025-02-01
    python -m crypto_bot.simulation.seed_history ETH/USDT 1h --network auto
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
from dataclasses import replace as dataclass_replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config.settings import Config, load_settings
from ..core.exceptions import DataFeedError
from ..core.types import Candle
from ..data.exchange import MarketDataClient
from ..storage.db import CandleRepository, Database
from .time_window import resolve_utc_window


def parse_seed_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed historical OHLCV data from exchange")
    parser.add_argument("symbol", help="Trading pair (e.g. BTC/USDT)")
    parser.add_argument("timeframe", help="Timeframe (e.g. 1h, 4h, 1d)")
    parser.add_argument("--start", default=None, help="Start datetime (ISO format, e.g. 2025-01-01)")
    parser.add_argument("--end", default=None, help="End datetime (ISO format)")
    parser.add_argument("--network", default="mainnet", choices=["mainnet", "testnet", "auto"],
                        help="Exchange network (default: mainnet)")
    parser.add_argument("--config", default="config/settings.yaml", help="Path to settings YAML")
    return parser.parse_args()


def seed_config(config_path: str, network: str) -> Config:
    config = load_settings(yaml_path=Path(config_path))
    if network == "auto":
        return config
    env = config.env.model_copy(update={"exchange_sandbox": network == "testnet"})
    return dataclass_replace(config, env=env)


def store_page(
    repo: CandleRepository, symbol: str, timeframe: str, rows: list[list[Any]],
    since_ms: int, end_ms: int,
) -> tuple[int, int]:
    """Store in-window rows. Return the next cursor and actual number inserted."""
    if not rows:
        return end_ms + 1, 0
    candles = []
    last_ts = int(rows[0][0])
    for row in rows:
        ts = int(row[0])
        last_ts = max(last_ts, ts)
        if since_ms <= ts <= end_ms:
            candles.append(Candle(
                timestamp=ts, open=float(row[1]), high=float(row[2]),
                low=float(row[3]), close=float(row[4]), volume=float(row[5]),
            ))
    if last_ts < since_ms:
        raise DataFeedError(f"{symbol} {timeframe}: OHLCV page made no progress at {since_ms}")
    # Public ccxt loaders have no verified market provenance (backlog item 10).
    inserted = repo.upsert_many(symbol, timeframe, candles, market="unverified")
    if candles:
        latest = datetime.fromtimestamp(max(c.timestamp for c in candles) / 1000, tz=UTC)
        print(f"  {len(candles):>3} candles, {inserted} inserted, up to {latest}")
    return last_ts + 1, inserted


async def _run(
    symbol: str = "",
    timeframe: str = "",
    start: str | None = None,
    end: str | None = None,
    network: str = "mainnet",
    config_path: str = "config/settings.yaml",
) -> None:
    since, end_ms = resolve_utc_window(start, end, default_days=30)
    config = seed_config(config_path, network)
    total = 0
    with closing(Database(config.settings.storage.db_path)) as db:
        repo = CandleRepository(db)
        async with MarketDataClient(config) as client:
            while since <= end_ms:
                raw = await client.fetch_ohlcv(symbol, timeframe, limit=200, since=since)
                since, inserted = store_page(repo, symbol, timeframe, raw, since, end_ms)
                total += inserted
    print(f"Done: {total} candles seeded for {symbol} {timeframe}")


def main() -> None:
    args = parse_seed_args()
    asyncio.run(_run(
        symbol=args.symbol,
        timeframe=args.timeframe,
        start=args.start,
        end=args.end,
        network=args.network,
        config_path=args.config,
    ))


if __name__ == "__main__":
    main()
