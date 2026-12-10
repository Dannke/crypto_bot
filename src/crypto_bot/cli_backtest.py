"""Single-pair candidate backtests from the local candle archive."""

from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile

import click

from crypto_bot.config.env import Config
from crypto_bot.core.enums import Mode, StrategyType
from crypto_bot.core.exceptions import StorageError
from crypto_bot.core.policy import timeframe_to_seconds
from crypto_bot.features.context import SymbolMarketContext
from crypto_bot.simulation.backtester import Backtester
from crypto_bot.simulation.historical_source import HistoricalCandleSource
from crypto_bot.simulation.market_constants import MARKET_QUOTE_VOLUME
from crypto_bot.simulation.pnl import PnLSummary
from crypto_bot.storage.db import CandleRepository, Database


def _read_market(
    candles: CandleRepository, symbol: str, timeframe: str, market: str | None,
) -> str | None:
    markets = candles.available_markets(symbol, timeframe)
    if markets is None:
        if market is not None:
            raise StorageError("This candle archive has no market column. Omit --market.")
        return None
    if market is not None:
        return market
    if len(markets) > 1:
        raise StorageError(
            f"{symbol} {timeframe} has candles for {', '.join(markets)}. "
            "Select one series with --market."
        )
    return markets[0] if markets else None


def _load_history(
    config: Config,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    market: str | None,
) -> tuple[HistoricalCandleSource, str | None]:
    path = Path(config.settings.storage.db_path)
    source = HistoricalCandleSource()
    period_ms = timeframe_to_seconds(timeframe) * 1000
    first_open_ms = start_ms - period_ms
    last_open_ms = end_ms - period_ms
    quote = config.settings.universe.quote.upper()
    symbols = dict.fromkeys((symbol, f"BTC/{quote}", f"ETH/{quote}"))

    with closing(Database(path, read_only=True)) as db:
        db.conn.execute("BEGIN")
        repo = CandleRepository(db)
        market = _read_market(repo, symbol, timeframe, market)
        for series_symbol in symbols:
            window = repo.fetch_since(
                series_symbol, timeframe, first_open_ms, market=market, until_ms=last_open_ms,
            )
            if series_symbol == symbol and not window:
                raise StorageError(f"No closed candles for {symbol} {timeframe} in the window in {path}")
            warmup = repo.fetch(
                series_symbol, timeframe, since_ms=-(2**63),
                limit=HistoricalCandleSource.DEFAULT_SLICE_LIMIT,
                market=market, until_ms=first_open_ms - 1,
            )
            source.load_all(series_symbol, timeframe, warmup + window)
    return source, market


def run_candidate_backtest(
    config: Config,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    conflict: str,
    market: str | None,
) -> PnLSummary:
    """Replay closed bars and record the result in a fresh local database."""
    source, market = _load_history(config, symbol, timeframe, start_ms, end_ms, market)
    run_dir = Path("data/backtest").resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(prefix="candidate-", suffix=".db", dir=run_dir, delete=False) as file:
        run_path = Path(file.name)

    runtime = config.settings.runtime.model_copy(update={"mode": Mode.PAPER})
    simulation_config = replace(config, settings=config.settings.model_copy(update={"runtime": runtime}))
    market_context = {}
    if symbol in MARKET_QUOTE_VOLUME:
        market_context[symbol] = SymbolMarketContext(quote_volume_24h=MARKET_QUOTE_VOLUME[symbol])

    click.echo(f"Running candidate backtest (paper): {symbol} {timeframe} [{start_ms} .. {end_ms}]")
    click.echo(f"Candle market: {market or 'legacy archive'}")
    if market_context:
        click.echo("Liquidity uses a fixed quote-volume estimate from the backtest constants.")
    click.echo(f"Results DB: {run_path}")

    with closing(Database(run_path)) as db:
        backtester = Backtester(
            simulation_config, symbol, timeframe, start_ms, end_ms,
            conflict_resolution=conflict,
            db=db,
            source=source,
            market_map=market_context,
            strategy_mode=StrategyType.CANDIDATE,
        )
        return backtester.run()
