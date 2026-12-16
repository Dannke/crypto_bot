"""Audit cycle-1 timestamps and estimate the group stop strictly on train."""
from __future__ import annotations

import hashlib
import math
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np
import yaml

from crypto_bot.config.schemas import Settings
from crypto_bot.core.types import Candle
from crypto_bot.data.funding import FundingEvent
from crypto_bot.simulation.portfolio_executor import PAIR_FEES, PAIR_SLIPPAGE
from scripts.load_funding_basis import (
    END,
    HOUR,
    MARKETS,
    OUTPUT,
    ROOT,
    SNAPSHOT_SHA256,
    START,
    SYMBOLS,
    TRAIN_END,
    TRAIN_START,
    audit_candles,
    audit_funding,
    audit_instruments,
    audit_split,
    utc_label,
)

PROFILE = ROOT / "config/funding_basis.yaml"
DATA_SHA256 = "aca93b4615752afdce6647bc4e01c64abec7dc009f9c088b410c0295e611f95c"
ROUND_TRIP = 0.0039


def check_costs() -> None:
    rates = {market: fee.taker_fee_pct / 100 for market, fee in PAIR_FEES.items()}
    if rates != {"spot": 0.001, "linear": 0.00055} or PAIR_SLIPPAGE != 0.0002:
        raise ValueError("execution costs differ from section 6")
    cost = 2 * math.fsum(fee + PAIR_SLIPPAGE for fee in rates.values())
    if not math.isclose(cost, ROUND_TRIP, rel_tol=1e-14):
        raise ValueError("round trip mismatch")
    print(f"taker spot={rates['spot']*1e4:g}, linear={rates['linear']*1e4:g}, "
          f"slippage={PAIR_SLIPPAGE*1e4:g} bps/side/leg, round trip={cost*1e4:g} bps")


def audit_data(db: sqlite3.Connection, settings: Settings) -> None:
    audit_instruments()
    meta = dict(db.execute("SELECT key, value FROM schema_meta"))
    if meta["schema_version"] != "12" or meta["funding_basis_instrument_snapshot_sha256"] != SNAPSHOT_SHA256:
        raise ValueError("schema or instrument snapshot mismatch")
    if settings.portfolio.strategy_name != "cash_and_carry_v0" or settings.universe.auto_discover.enabled:
        raise ValueError("expected the fixed carry profile")
    if tuple(settings.universe.symbols) != SYMBOLS or set(settings.risk.pair_margin) != set(SYMBOLS):
        raise ValueError("unexpected universe")
    print(f"schema={meta['schema_version']}, instrument sha256={SNAPSHOT_SHA256}")
    for sym in SYMBOLS:
        margin = settings.risk.pair_margin[sym]
        when, ratio, mm = db.execute(
            "SELECT fetched_at_ms, collateral_ratio, maintenance_margin "
            "FROM funding_basis_margin_snapshot WHERE symbol=?", (sym,),
        ).fetchone()
        if (ratio, mm) != (margin.collateral_ratio, margin.maintenance_margin):
            raise ValueError(f"{sym}: margin mismatch")
        print(f"{sym}: {utc_label(when)} collateral={ratio}, maintenance={mm}")
        for market in MARKETS:
            # Для G1 проверяются только метки. Цены загружаются отдельно и только за train.
            times = db.execute(
                "SELECT ts_ms FROM candles WHERE symbol=? AND market=? AND timeframe='1h' ORDER BY ts_ms",
                (sym, market),
            )
            bars = [Candle(ts, 0, 0, 0, 0, 0) for ts, in times]
            audit_candles(sym, market, bars, START, END)
            if sym == SYMBOLS[0] and market == "linear":
                audit_split(bars)
        events = db.execute(
            "SELECT funding_time_ms, mark_price IS NOT NULL FROM funding_rates "
            "WHERE symbol=? ORDER BY funding_time_ms", (sym,),
        )
        audit_funding(sym, [FundingEvent(sym, ts, 0, 1 if present else None)
                            for ts, present in events], START, END)
    print("G1 PASS")


def train_basis(db: sqlite3.Connection, symbol: str) -> np.ndarray:
    rows = db.execute("""
        SELECT s.ts_ms, s.close, p.close FROM candles AS s
        JOIN candles AS p USING (symbol, timeframe, ts_ms)
        WHERE s.symbol=? AND s.market='spot' AND p.market='linear' AND s.timeframe='1h'
        AND s.ts_ms >= ? AND s.ts_ms < ? ORDER BY s.ts_ms
    """, (symbol, TRAIN_START, TRAIN_END))
    values = []
    for expected, (ts, spot, perp) in zip(range(TRAIN_START, TRAIN_END, HOUR), rows, strict=True):
        if ts != expected or not all(math.isfinite(x) and x > 0 for x in (spot, perp)):
            raise ValueError(f"{symbol}: invalid 1h close at {ts}")
        values.append(abs(perp / spot - 1))
    return np.asarray(values)


def estimate_stop(values: np.ndarray) -> float:
    if not values.size or not np.isfinite(values).all() or np.any(values < 0):
        raise ValueError("invalid absolute basis series")
    q = float(np.quantile(values, 0.9999, method="linear"))
    print(f"pooled observations={len(values)}, q99.99={q:.10%}, max={max(values):.10%}")
    if q >= 0.02:
        raise ValueError("G2 FAIL: q99.99 >= 2%")
    return 2 * q + ROUND_TRIP


def run_data_gates(path: Path = OUTPUT) -> float:
    if Path(f"{path}-wal").exists():
        raise ValueError("G1: expected a standalone SQLite snapshot without a WAL")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != DATA_SHA256:
        raise ValueError("G1: unexpected data SHA-256")
    print(f"data sha256={digest}")
    settings = Settings.model_validate(yaml.safe_load(PROFILE.read_text(encoding="utf-8")))
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        audit_data(db, settings)
        check_costs()
        series = []
        for symbol in SYMBOLS:
            values = train_basis(db, symbol)
            print(f"{symbol} train: {len(values)} h at 1h, "
                  f"q99.99={np.quantile(values, 0.9999, method='linear'):.10%}, max={max(values):.10%}")
            series.append(values)
        stop = estimate_stop(np.concatenate(series))
    print(f"G2 PASS: production group_stop_fraction={stop!r}")
    return stop


if __name__ == "__main__":
    run_data_gates()
