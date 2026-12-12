"""Read and render the position journal."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

import click

from .config.env import Config
from .config.settings import load_settings
from .core.enums import Side, TradeStatus
from .core.exceptions import ConfigError, ExchangeError, StorageError
from .core.logging_setup import get_logger
from .storage.db import Database, Repositories
from .storage.models import Position

_log = get_logger("cli.reports")


@contextmanager
def open_journal(config_path: str) -> Iterator[tuple[Config, Database]]:
    try:
        config = load_settings(yaml_path=Path(config_path))
        with closing(Database(config.settings.storage.db_path, read_only=True)) as db:
            yield config, db
    except (ConfigError, StorageError, OSError, sqlite3.Error) as exc:
        raise click.ClickException(str(exc)) from exc


@dataclass(frozen=True)
class ClosedStats:
    total_closed: int
    wins: int
    losses: int
    total_pnl_pct: float
    closed_by_sl: int
    sl_pnl_pct: float
    closed_by_tp: int
    tp_pnl_pct: float

    @classmethod
    def from_positions(cls, positions: list[Position]) -> ClosedStats:
        closed = [row for row in positions if row.status == TradeStatus.CLOSED]
        pnls = [row.pnl_pct for row in closed if row.pnl_pct is not None]
        by_sl = [row for row in closed if row.closed_by == "stop_loss"]
        by_tp = [row for row in closed if row.closed_by == "take_profit"]
        return cls(
            total_closed=len(closed),
            wins=sum(pnl > 0 for pnl in pnls),
            losses=sum(pnl <= 0 for pnl in pnls),
            total_pnl_pct=sum(pnls),
            closed_by_sl=len(by_sl),
            sl_pnl_pct=sum(row.pnl_pct or 0.0 for row in by_sl),
            closed_by_tp=len(by_tp),
            tp_pnl_pct=sum(row.pnl_pct or 0.0 for row in by_tp),
        )

    @property
    def win_rate_pct(self) -> float:
        return self.wins / self.total_closed * 100 if self.total_closed else 0.0

    @property
    def closed_by_other(self) -> int:
        return self.total_closed - self.closed_by_sl - self.closed_by_tp


async def _fetch_prices(
    config: Config, symbols_by_market: dict[str, set[str]],
) -> dict[tuple[str, str], float]:
    from .data.exchange import MarketDataClient

    prices = {}
    try:
        async with MarketDataClient(config) as client:
            for market, symbols in symbols_by_market.items():
                market_prices = await client.fetch_last_prices(symbols, market)
                prices.update({(symbol, market): price for symbol, price in market_prices.items()})
    except ExchangeError as exc:
        _log.warning("could not load ticker prices: %s", exc)
    return prices


def _position_prices(
    config: Config, db: Database, repos: Repositories, positions: list[Position], *, offline: bool,
) -> dict[tuple[str, str, str], float]:
    keys = {
        (row.symbol, row.market, row.timeframe) for row in positions if row.status == TradeStatus.OPEN
    }
    # Legacy rows have neither position nor candle market metadata.
    # Their original market cannot be recovered from the journal.
    if not keys or int(db.schema_version()) < 12:
        return {}
    live = {}
    if not offline:
        symbols_by_market = defaultdict(set)
        for symbol, market, _ in keys:
            symbols_by_market[market].add(symbol)
        live = asyncio.run(_fetch_prices(config, symbols_by_market))

    prices = {}
    for symbol, market, timeframe in keys:
        price = live.get((symbol, market))
        if price is None:
            price = repos.candles.latest_close(symbol, timeframe, market=market)
        if price is not None and isfinite(price) and price > 0:
            prices[symbol, market, timeframe] = price
    return prices


@dataclass(frozen=True)
class PositionRow:
    position: Position
    current_price: float | None = None

    @property
    def unrealized_pct(self) -> float | None:
        price, entry = self.current_price, self.position.entry_price
        if price is None or not isfinite(entry) or entry <= 0:
            return None
        change = (price - entry) / entry * 100
        return change if self.position.side == Side.LONG else -change


def _render_json(rows: list[PositionRow], stats: ClosedStats) -> str:
    report = []
    for row in rows:
        p = row.position
        report.append({
            "id": p.id, "symbol": p.symbol, "timeframe": p.timeframe, "side": p.side.value,
            "size": p.size, "entry_price": p.entry_price, "current_price": row.current_price,
            "unrealized_pnl_pct": row.unrealized_pct, "stop": p.stop, "take": p.take,
            "status": p.status.value, "closed_by": p.closed_by, "exit_price": p.exit_price,
            "pnl_pct": p.pnl_pct, "opened_at": p.opened_at.isoformat() if p.opened_at else None,
            "closed_at": p.closed_at.isoformat() if p.closed_at else None,
        })
    report.append({"summary": {
        "total_closed": stats.total_closed, "win_rate_pct": round(stats.win_rate_pct, 1),
        "total_pnl_pct": round(stats.total_pnl_pct, 2), "closed_by_sl": stats.closed_by_sl,
        "sl_pnl_pct": round(stats.sl_pnl_pct, 2), "closed_by_tp": stats.closed_by_tp,
        "tp_pnl_pct": round(stats.tp_pnl_pct, 2),
    }})
    return json.dumps(report, indent=2, ensure_ascii=False)


def _render_csv(rows: list[PositionRow], stats: ClosedStats) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "id", "symbol", "timeframe", "side", "size", "entry", "current", "unr_pnl%",
        "stop", "take", "status", "closed_by", "exit", "pnl%", "opened_at", "closed_at",
    ])
    for row in rows:
        p = row.position
        unrealized = row.unrealized_pct
        writer.writerow([
            p.id, p.symbol, p.timeframe, p.side.value, round(p.size, 6), round(p.entry_price, 8),
            row.current_price, round(unrealized, 2) if unrealized is not None else None,
            round(p.stop, 8), round(p.take, 8), p.status.value, p.closed_by,
            round(p.exit_price, 8) if p.exit_price else None,
            round(p.pnl_pct, 2) if p.pnl_pct is not None else None,
            p.opened_at.isoformat() if p.opened_at else None,
            p.closed_at.isoformat() if p.closed_at else None,
        ])
    if stats.total_closed:
        writer.writerows([
            [], ["summary", *[""] * 15], ["total_closed", stats.total_closed],
            ["win_rate%", f"{stats.win_rate_pct:.1f}"], ["total_pnl%", f"{stats.total_pnl_pct:+.2f}"],
            ["closed_by_sl", stats.closed_by_sl, "pnl%", f"{stats.sl_pnl_pct:+.2f}"],
            ["closed_by_tp", stats.closed_by_tp, "pnl%", f"{stats.tp_pnl_pct:+.2f}"],
        ])
    return buffer.getvalue()


def _render_table(rows: list[PositionRow], stats: ClosedStats) -> str:
    header = (
        f"{'ID':>4} {'Symbol':<10} {'TF':<5} {'Side':<6} {'Size':>10} "
        f"{'Entry':>11} {'Cur':>11} {'Unr%':>7} {'Stop':>11} {'Take':>11} "
        f"{'Status':<8} {'Exit':>11} {'P&L%':>7} {'Opened':<16}"
    )
    separator = "-" * len(header)
    lines = [separator, header, separator]
    for row in rows:
        p = row.position
        unrealized = row.unrealized_pct
        current = f"{row.current_price:.6f}" if row.current_price is not None else ""
        unr = f"{unrealized:+.2f}%" if unrealized is not None else ""
        pnl = f"{p.pnl_pct:+.2f}%" if p.pnl_pct is not None else ""
        exit_price = f"{p.exit_price:.6f}" if p.exit_price else ""
        opened = p.opened_at.strftime("%m-%d %H:%M") if p.opened_at else ""
        lines.append(
            f"{p.id:>4} {p.symbol:<10} {p.timeframe:<5} {p.side.value:<6} {p.size:>10.4f} "
            f"{p.entry_price:>11.6f} {current:>11} {unr:>7} "
            f"{p.stop:>11.6f} {p.take:>11.6f} {p.status.value:<8} "
            f"{exit_price:>11} {pnl:>7} {opened:<16}"
        )
    lines.append(separator)
    if stats.total_closed:
        lines.extend([
            "",
            f"  Closed: {stats.total_closed}  Win rate: {stats.win_rate_pct:.1f}%  "
            f"Total P&L: {stats.total_pnl_pct:+.2f}%",
            f"  SL: {stats.closed_by_sl} ({stats.sl_pnl_pct:+.2f}%)  "
            f"TP: {stats.closed_by_tp} ({stats.tp_pnl_pct:+.2f}%)  Other: {stats.closed_by_other}",
        ])
    return "\n".join(lines)


def show_positions(
    config_path: str, output_format: str, status: str | None, out_path: str | None, *, offline: bool,
) -> None:
    with open_journal(config_path) as (config, db):
        destination = Path(out_path) if out_path else None
        if destination is not None:
            sqlite_files = [db.path, *(Path(f"{db.path}{suffix}") for suffix in ("-wal", "-shm", "-journal"))]
            for source in sqlite_files:
                if destination.resolve() == source.resolve() or (
                    destination.exists() and source.exists() and destination.samefile(source)
                ):
                    raise click.ClickException("export path points to the journal database")

        repos = Repositories(db)
        positions = repos.positions.list_open() if status != "closed" else []
        if status != "open":
            positions.extend(repos.positions.list_closed(limit=1000))
        if not positions and output_format == "table" and destination is None:
            click.echo("No positions found.")
            return
        prices = _position_prices(config, db, repos, positions, offline=offline)
    rows = [
        PositionRow(row, prices.get((row.symbol, row.market, row.timeframe)))
        if row.status == TradeStatus.OPEN else PositionRow(row)
        for row in positions
    ]
    render = {"json": _render_json, "csv": _render_csv, "table": _render_table}[output_format]
    output = render(rows, ClosedStats.from_positions(positions))
    if destination is None:
        click.echo(output)
        return
    try:
        destination.write_text(output, encoding="utf-8", newline="")
    except OSError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Written to {destination}")


def show_summary(config_path: str) -> None:
    with open_journal(config_path) as (_, db):
        closed = Repositories(db).positions.list_closed(limit=10000)
    if not closed:
        click.echo("No closed positions found.")
        return

    stats = ClosedStats.from_positions(closed)
    separator = "=" * 60
    click.echo(
        f"\n{separator}\n"
        f"  P&L SUMMARY — {stats.total_closed} closed positions\n"
        f"{separator}\n"
        f"  Win rate:       {stats.win_rate_pct:>6.1f}%  ({stats.wins}W / {stats.losses}L)\n"
        f"  Closed by SL:   {stats.closed_by_sl:>3}  P&L={stats.sl_pnl_pct:>+.2f}%\n"
        f"  Closed by TP:   {stats.closed_by_tp:>3}  P&L={stats.tp_pnl_pct:>+.2f}%\n"
        f"  Other:          {stats.closed_by_other:>3}\n"
        f"{separator}\n"
    )
