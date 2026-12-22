# src/crypto_bot/cli.py

import asyncio
import sys
from pathlib import Path

import click

from crypto_bot.config.settings import load_settings
from crypto_bot.core.exceptions import ConfigError
from crypto_bot.orchestrator import run_orchestrator
from crypto_bot.orchestrator_portfolio import run_portfolio_orchestrator
from crypto_bot.storage.db import Database, Repositories

# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

def _load(config_path: str):
    config_obj = load_settings(yaml_path=Path(config_path))
    settings = config_obj.settings
    click.echo(f"🚀 crypto_bot started in {settings.runtime.mode} mode")
    click.echo(f"Exchange: {settings.exchange.name} (sandbox: {settings.exchange.sandbox})")
    return config_obj


def _run(config_path: str):
    config_obj = _load(config_path)
    from crypto_bot.core.validators import validate_runtime_safety
    validate_runtime_safety(config_obj)
    asyncio.run(run_orchestrator(config_obj))


# --------------------------------------------------------------------------- #
# CLI group
# --------------------------------------------------------------------------- #

@click.group(invoke_without_command=True)
@click.option("--config", default="config/settings.yaml", help="Path to settings YAML file")
@click.pass_context
def cli(ctx, config):
    """crypto_bot — крипто-трейдинговый бот."""
    ctx.ensure_object(dict)
    ctx.obj["config"] = config
    if ctx.invoked_subcommand is None:
        # no subcommand → legacy behaviour: run scan
        try:
            _run(config)
        except ConfigError as e:
            click.echo(f"❌ Configuration error: {e}", err=True)
            sys.exit(1)
        except Exception as e:  # noqa: BLE001
            click.echo(f"💥 Fatal error: {e}", err=True)
            sys.exit(1)


# --------------------------------------------------------------------------- #
# Subcommands
# --------------------------------------------------------------------------- #

@cli.command()
@click.option("--config", default=None, help="Path to settings YAML file (overrides group default)")
@click.pass_context
def run(ctx, config):
    """Запуск основного цикла сканирования (эквивалент ``crypto-bot --config ...``)."""
    config = config or ctx.obj.get("config", "config/settings.yaml")
    try:
        _run(config)
    except ConfigError as e:
        click.echo(f"❌ Configuration error: {e}", err=True)
        sys.exit(1)
    except Exception as e:  # noqa: BLE001
        click.echo(f"💥 Fatal error: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--config", default=None, help="Path to settings YAML file")
@click.option(
    "--format", "output_format",
    type=click.Choice(["table", "csv", "json"]), default="table",
    help="Output format",
)
@click.option(
    "--status", default=None, type=click.Choice(["open", "closed"]),
    help="Filter by position status",
)
@click.option(
    "--out", "out_path", default=None, type=click.Path(),
    help="Write to file instead of stdout",
)
@click.option("--offline", is_flag=True, help="Use cached prices, without contacting the exchange")
@click.pass_context
def positions(ctx, config, output_format, status, out_path, offline):
    """View and export positions from the database."""
    from crypto_bot.cli_reports import show_positions

    config_path = config or ctx.obj.get("config", "config/settings.yaml")
    show_positions(config_path, output_format, status, out_path, offline=offline)


@cli.command()
@click.argument("symbol", type=str)
@click.argument("timeframe", type=str)
@click.option("--start", default=None, help="First bar close (ISO, default 7 days before end).")
@click.option("--end", default=None, help="Last bar close (ISO, default now).")
@click.option("--conflict", default="pessimistic", type=click.Choice(["pessimistic", "open_proximity"]))
@click.option("--market", type=click.Choice(["spot", "linear", "unverified"]),
              help="Candle series to use when multiple markets are stored.")
@click.option("--config", default=None, help="Path to settings YAML file")
@click.pass_context
def backtest(ctx, symbol, timeframe, start, end, conflict, market, config):
    """Run an offline candidate simulation in paper mode using local candles.

    Dates without an offset are UTC. The candle database is opened read-only
    and each run gets a separate results database. The config file is preserved.
    """
    import sqlite3

    from crypto_bot.cli_backtest import run_candidate_backtest
    from crypto_bot.core.exceptions import StorageError
    from crypto_bot.core.policy import ALLOWED_TIMEFRAMES
    from crypto_bot.simulation.time_window import resolve_utc_window

    if timeframe not in ALLOWED_TIMEFRAMES:
        raise click.BadParameter(f"choose from {', '.join(ALLOWED_TIMEFRAMES)}", param_hint="TIMEFRAME")
    symbol = symbol.strip().upper()
    config_path = config or ctx.obj.get("config", "config/settings.yaml")

    try:
        start_ms, end_ms = resolve_utc_window(start, end, default_days=7)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    try:
        config_obj = load_settings(yaml_path=Path(config_path))
        summary = run_candidate_backtest(
            config_obj, symbol, timeframe, start_ms, end_ms, conflict, market,
        )
    except (ConfigError, StorageError, OSError, sqlite3.Error) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"\n{'='*60}")
    click.echo(f"  BACKTEST RESULTS — {symbol} {timeframe}")
    click.echo(f"{'='*60}")
    click.echo(f"  Total trades:   {summary.total_trades}")
    click.echo(f"  Win rate:       {summary.win_rate*100:.1f}%")
    click.echo(f"  Closed P&L:     {summary.total_pnl_pct:+.2f}%")
    click.echo(f"  Account:        {summary.account_report()}")
    click.echo(f"  Closed by SL:   {summary.closed_by_sl}")
    click.echo(f"  Closed by TP:   {summary.closed_by_tp}")

    if summary.total_trades:
        click.echo(f"  Sharpe (simpl): {summary.sharpe_ratio:.2f}")
    click.echo(f"{'='*60}\n")


@cli.command()
@click.argument("symbol", type=str)
@click.argument("timeframe", type=str)
@click.option("--start", default=None, help="Start datetime (ISO format, e.g. 2025-01-01)")
@click.option("--end", default=None, help="End datetime (ISO format)")
@click.option("--network", default="mainnet", type=click.Choice(["mainnet", "testnet", "auto"]),
              help="Exchange network (default: mainnet — testnet has sparse history)")
@click.option("--config", default=None, help="Path to settings YAML file")
@click.pass_context
def seed_history(ctx, symbol, timeframe, start, end, network, config):
    """Загрузка исторических OHLCV данных с биржи в локальную БД."""
    config_path = config or ctx.obj.get("config", "config/settings.yaml")
    from crypto_bot.core.exceptions import CryptoBotError
    from crypto_bot.simulation.seed_history import _run as seed_run
    try:
        asyncio.run(seed_run(
            symbol=symbol.upper(), timeframe=timeframe,
            start=start, end=end, network=network, config_path=config_path,
        ))
    except (CryptoBotError, ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command()
@click.option("--config", default=None, help="Path to settings YAML file")
@click.pass_context
def summary(ctx, config):
    """Сводка по P&L paper-торговли."""
    from crypto_bot.cli_reports import show_summary

    config_path = config or ctx.obj.get("config", "config/settings.yaml")
    show_summary(config_path)


@cli.command()
@click.option("--config", default=None, help="Path to settings YAML file")
@click.pass_context
def run_portfolio(ctx, config):
    """Запуск portfolio-режима (cross-sectional momentum и др.)."""
    config_path = config or ctx.obj.get("config", "config/settings.yaml")
    try:
        _run_portfolio(config_path)
    except Exception as e:  # noqa: BLE001
        click.echo(f"💥 Fatal error: {e}", err=True)
        sys.exit(1)


def _run_portfolio(config_path: str):
    config_obj = load_settings(yaml_path=Path(config_path))
    settings = config_obj.settings
    click.echo(f"🚀 crypto_bot portfolio started in {settings.runtime.mode} mode")
    click.echo(f"Exchange: {settings.exchange.name} (sandbox: {settings.exchange.sandbox})")
    click.echo(f"Portfolio strategy: {settings.portfolio.strategy_name}")
    from crypto_bot.core.validators import validate_runtime_safety
    validate_runtime_safety(config_obj)
    asyncio.run(run_portfolio_orchestrator(config_obj))


@cli.command()
@click.option("--config", default=None, help="Path to settings YAML file")
@click.option(
    "--price", default=None, type=float,
    help="Exit price (default: entry price = break-even)",
)
@click.option("--force", is_flag=True, help="Skip confirmation prompt")
@click.pass_context
def close_all(ctx, config, price, force):
    """Принудительно закрыть все открытые позиции."""
    config_path = config or ctx.obj.get("config", "config/settings.yaml")
    try:
        config_obj = load_settings(yaml_path=Path(config_path))
        db_path = config_obj.settings.storage.db_path
    except ConfigError as e:
        click.echo(f"Configuration error: {e}", err=True)
        sys.exit(1)

    db = Database(db_path)
    repos = Repositories(db)
    open_positions = repos.positions.list_open()

    if not open_positions:
        click.echo("No open positions to close.")
        db.close()
        return

    click.echo(f"Found {len(open_positions)} open positions:")
    for p in open_positions:
        click.echo(f"  {p.side.value} {p.symbol} {p.timeframe}  entry={p.entry_price} size={p.size:.4f}")

    if not force:
        click.confirm("Close all?", abort=True)

    exit_price = price if price is not None else open_positions[0].entry_price
    count = repos.positions.close_all_open(exit_price=exit_price, closed_by="manual")
    click.echo(f"Closed {count} position(s) at {exit_price}.")
    db.close()


@cli.command()
@click.option("--config", default=None, help="Path to settings YAML file")
@click.option("--force", is_flag=True, help="Skip confirmation prompt")
@click.pass_context
def clear_positions(ctx, config, force):
    """Очистить журнал позиций (удалить все открытые и закрытые)."""
    config_path = config or ctx.obj.get("config", "config/settings.yaml")
    try:
        config_obj = load_settings(yaml_path=Path(config_path))
        db_path = config_obj.settings.storage.db_path
    except ConfigError as e:
        click.echo(f"Configuration error: {e}", err=True)
        sys.exit(1)

    db = Database(db_path)
    repos = Repositories(db)
    open_count = len(repos.positions.list_open())
    closed_count = len(repos.positions.list_closed(limit=99999))

    click.echo(f"Open: {open_count}, Closed: {closed_count}")
    if not force:
        click.confirm("Delete ALL positions and trades? This cannot be undone.", abort=True)

    count = repos.positions.delete_all()
    click.echo(f"Deleted {count} position(s) and all related trades.")
    db.close()


if __name__ == "__main__":
    cli()

# console_scripts entry point (pyproject.toml: crypto-bot = "crypto_bot.cli:main")
main = cli
