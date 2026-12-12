"""Sync seed historical OHLCV from exchange into local SQLite DB (uses ccxt sync, bypasses aiodns issue)."""
from __future__ import annotations

from contextlib import closing

from crypto_bot.data.exchange_sync import MarketDataClientSync
from crypto_bot.simulation.seed_history import parse_seed_args, seed_config, store_page
from crypto_bot.simulation.time_window import resolve_utc_window
from crypto_bot.storage.db import CandleRepository, Database


def _run(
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
        with MarketDataClientSync(config) as client:
            while since <= end_ms:
                raw = client.fetch_ohlcv(symbol, timeframe, limit=200, since=since)
                since, inserted = store_page(repo, symbol, timeframe, raw, since, end_ms)
                total += inserted
    print(f"Done: {total} candles seeded for {symbol} {timeframe}")


def main() -> None:
    args = parse_seed_args()
    _run(
        symbol=args.symbol,
        timeframe=args.timeframe,
        start=args.start,
        end=args.end,
        network=args.network,
        config_path=args.config,
    )


if __name__ == "__main__":
    main()