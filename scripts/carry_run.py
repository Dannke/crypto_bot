"""Inputs and persisted journal evidence for the frozen funding/basis replay."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

import yaml

from crypto_bot.config.env import Config, EnvConfig
from crypto_bot.config.schemas import Settings
from crypto_bot.core.enums import Mode
from crypto_bot.data.funding import HistoricalFundingSource
from crypto_bot.data.instruments import InstrumentCache
from crypto_bot.simulation.backtester import Backtester
from crypto_bot.simulation.historical_source import HistoricalCandleSource
from crypto_bot.simulation.walk_forward import WindowCompleted, calendar_split, pin_candles
from scripts.carry_data_gates import DATA_SHA256, PROFILE, audit_data, check_costs
from scripts.carry_economics import journal_economics, load_history, read_only
from scripts.carry_terminal import apply_terminal
from scripts.check_config_snapshot import _extract_snapshot
from scripts.load_funding_basis import (
    END,
    HOUR,
    ROOT,
    SNAPSHOT,
    SNAPSHOT_SHA256,
    SYMBOLS,
    TRAIN_END,
    TRAIN_START,
    VALIDATION_END,
)

Label = Literal["production", "diagnostic_widened"]
REGISTRATION = ROOT / "docs/research/funding-basis/cycle-1/3-preregistration.md"
STOP = 0.010570022702678636
MANIFEST_KEY = "funding_basis.cycle1.completed"
TABLES = ("equity", "positions", "trades", "funding_payments")
WINDOWS = {(TRAIN_START, TRAIN_END), (TRAIN_END, VALIDATION_END), (VALIDATION_END, END)}


def digest(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def production_settings(config_path: Path = PROFILE) -> Settings:
    settings = Settings.model_validate(yaml.safe_load(config_path.read_text(encoding="utf-8")))
    expected = Settings.model_validate(_extract_snapshot(REGISTRATION))
    if settings != expected:
        raise ValueError("the carry configuration differs from the frozen Config Snapshot")
    if (
        settings.portfolio.strategy_name != "cash_and_carry_v0"
        or settings.portfolio.cash_and_carry.variant != "V0"
        or settings.risk.emergency_drawdown_pct != 15
        or settings.risk.group_stop_fraction != STOP
        or tuple(settings.universe.symbols) != SYMBOLS
        or settings.timeframes.primary != ["1h"]
        or settings.runtime.mode != Mode.SIGNAL_ONLY
    ):
        raise ValueError("the carry Config Snapshot does not match the registered production profile")
    return settings


def effective_settings(label: str) -> Settings:
    if label not in ("production", "diagnostic_widened"):
        raise ValueError("unknown carry profile")
    settings = production_settings()
    raw = settings.model_dump(mode="json", by_alias=True)
    raw["runtime"]["mode"] = Mode.PAPER
    if label == "diagnostic_widened":
        raw["risk"].update(emergency_drawdown_pct=100.0, group_stop_fraction=None)
    return Settings.model_validate(raw)


def provenance(label: str, start: int, end: int) -> dict[str, Any]:
    if (start, end) not in WINDOWS:
        raise ValueError("unregistered carry window")
    config_hash = digest(effective_settings(label).model_dump(mode="json"))
    return {
        "version": 1, "profile": label, "start_ms": start, "end_ms": end,
        "data_sha256": DATA_SHA256, "instrument_sha256": SNAPSHOT_SHA256, "config_sha256": config_hash,
    }


def fingerprints(db: sqlite3.Connection) -> dict[str, str]:
    result = {}
    for table in TABLES:
        rows = db.execute(f"SELECT * FROM {table} ORDER BY id")
        result[table] = digest(([column[0] for column in rows.description], [tuple(row) for row in rows]))
    return result


def read_manifest(db: sqlite3.Connection, label: str, start: int, end: int) -> dict[str, Any]:
    rows = db.execute("SELECT value FROM state WHERE key=?", (MANIFEST_KEY,)).fetchall()
    if len(rows) != 1:
        raise ValueError("missing completed carry journal")
    payload = json.loads(rows[0][0])
    if not isinstance(payload, dict) or set(payload) != {"metadata", "tables", "metrics", "sha256"}:
        raise ValueError("malformed carry manifest")
    claimed = payload.pop("sha256")
    if claimed != digest(payload):
        raise ValueError("carry manifest checksum mismatch")
    metadata = payload["metadata"]
    if not isinstance(metadata, dict):
        raise ValueError("malformed carry provenance")
    terminal_sha256 = metadata.get("terminal_sha256")
    if not isinstance(terminal_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", terminal_sha256):
        raise ValueError("missing SHA-256 of terminal funding")
    expected = {**provenance(label, start, end), "terminal_sha256": terminal_sha256}
    if metadata != expected:
        raise ValueError("carry manifest provenance mismatch")
    if payload["tables"] != fingerprints(db):
        raise ValueError("carry journal checksum mismatch")
    metrics = payload["metrics"]
    keys = {"initial_equity", "margin", "cash", "funding", "commissions", "slippage", "stops", "halted"}
    if not isinstance(metrics, dict) or set(metrics) != keys:
        raise ValueError("missing carry metrics")
    for key in keys - {"stops", "halted"}:
        value = metrics[key]
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError(f"invalid carry metric {key}")
    if (
        metrics["initial_equity"] <= 0 or min(metrics["commissions"], metrics["slippage"]) < 0
        or type(metrics["stops"]) is not int or metrics["stops"] < 0
        or type(metrics["halted"]) is not bool
        or (label == "diagnostic_widened" and metrics["stops"] != 0)
    ):
        raise ValueError("invalid carry account summary")
    if not db.execute("SELECT 1 FROM funding_payments LIMIT 1").fetchone():
        raise ValueError("missing carry funding settlements")
    return {**metrics, "terminal_sha256": terminal_sha256}


def save_manifest(
    path: Path, label: str, replay: Backtester, start: int, end: int,
    source: HistoricalCandleSource, funding: HistoricalFundingSource, terminal_sha256: str,
) -> None:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        _, commissions, slippage, received, booked = journal_economics(
            db, source, funding, start=start, end=end, allow_group_stop=(label == "production"),
        )
        if not booked:
            raise ValueError("carry window recorded no funding settlements")
        metrics = {
            "initial_equity": replay._executor.tracker.initial_equity,
            "margin": replay.min_margin_buffer,
            "cash": replay.min_quote_balance,
            "funding": received,
            "commissions": commissions,
            "slippage": slippage,
            "stops": replay.group_stop_count,
            "halted": replay.emergency_halt_triggered,
        }
        metadata = {**provenance(label, start, end), "terminal_sha256": terminal_sha256}
        if metadata["config_sha256"] != digest(replay._config.settings.model_dump(mode="json")):
            raise ValueError("the effective carry configuration changed during replay")
        payload = {"metadata": metadata, "tables": fingerprints(db), "metrics": metrics}
        value = json.dumps({**payload, "sha256": digest(payload)}, allow_nan=False)
        db.execute(
            "INSERT INTO state (key, value, updated_at) VALUES (?, ?, ?)", (MANIFEST_KEY, value, end),
        )
        read_manifest(db, label, start, end)


def prepare(
    args: argparse.Namespace, start: int | None, end: int | None,
) -> tuple[Config, HistoricalCandleSource, HistoricalFundingSource, InstrumentCache, WindowCompleted]:
    """Match the registered CLI arguments, then open the two-market input read-only."""
    if (
        not args.db_dir or not args.terminal_funding or args.mode != "portfolio" or tuple(args.symbols or ()) != SYMBOLS
        or args.timeframe != "1h" or not args.three_way or (args.split, args.validation_split) != (0.5, 0.2)
        or (start, end) != (TRAIN_START, END) or args.override or args.live_instruments
        or not args.enable_funding or args.disable_funding
        or (args.max_leverage, args.maintenance_margin_buffer) != (10.0, 0.1)
    ):
        raise ValueError("carry requires the registered window, symbols, options and a fresh --db-dir")
    if Path(args.config).resolve() != PROFILE.resolve():
        raise ValueError("carry requires config/funding_basis.yaml")
    if (
        not args.instrument_snapshot or Path(args.instrument_snapshot).resolve() != SNAPSHOT.resolve()
        or args.instrument_snapshot_sha256 != SNAPSHOT_SHA256
    ):
        raise ValueError("carry requires the registered instrument snapshot and SHA-256")
    settings = effective_settings(args.carry_profile)
    output = Path(args.db_dir)
    if output.exists():
        raise ValueError(f"carry requires a new output directory: {output}")
    path = Path(args.db)
    if Path(f"{path}-wal").exists():
        raise ValueError("carry requires a standalone data snapshot without a WAL")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != DATA_SHA256:
        raise ValueError("carry input data SHA-256 differs from the registered snapshot")
    with closing(read_only(path)) as db:
        audit_data(db, settings)
    check_costs()
    source, funding = load_history(path, END)
    candles = pin_candles(source.slice_between(TRAIN_START, END, SYMBOLS[0], "1h"), TRAIN_START, END)
    boundaries = calendar_split(candles, HOUR, 0.5, True, 0.2)
    if set(zip(boundaries[::2], boundaries[1::2], strict=True)) != WINDOWS:
        raise ValueError("carry input does not match the registered split")
    terminal_sha256 = apply_terminal(funding, Path(args.terminal_funding))
    instruments = InstrumentCache.from_snapshot(SNAPSHOT, expected_sha256=SNAPSHOT_SHA256)
    output.mkdir(parents=True, exist_ok=False)
    config = Config(settings=settings, env=EnvConfig())

    def completed(db_path: Path, replay: Backtester, left: int, right: int) -> None:
        save_manifest(db_path, args.carry_profile, replay, left, right, source, funding, terminal_sha256)

    return config, source, funding, instruments, completed
