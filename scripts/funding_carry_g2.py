"""Train-only funding persistence diagnostics, independent of price returns."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from crypto_bot.core.exceptions import DataFeedError, StorageError
from crypto_bot.data.funding import FundingRepository, HistoricalFundingSource
from crypto_bot.storage.db import Database
from crypto_bot.strategy.funding_carry import DAY, HOUR, LOOKBACKS, funding_scores, select_book
from scripts import funding_carry_load as loader


def _centered_ranks(values: Mapping[str, int]) -> list[int]:
    """Twice the centered midrank avoids rounding at ties."""
    ordered = sorted(values.values())
    return [ordered.index(values[s]) - ordered[::-1].index(values[s]) for s in sorted(values)]


def spearman(past: Mapping[str, int], future: Mapping[str, int]) -> float | None:
    if past.keys() != future.keys() or not past:
        raise ValueError("mismatched or empty cross section")
    x, y = _centered_ranks(past), _centered_ranks(future)
    norm = math.sqrt(sum(a * a for a in x) * sum(b * b for b in y))
    return sum(a * b for a, b in zip(x, y, strict=True)) / norm if norm else None


@dataclass(frozen=True, slots=True)
class TrainDiagnostic:
    hours: int
    decisions: int
    flat: int
    expanded: int
    excluded_constant: int
    usable: int
    mean_ic: float | None
    positive_fraction: float | None

    @property
    def passes_g2(self) -> bool:
        return self.mean_ic is not None and self.mean_ic > 0


def diagnose_train(
    source: HistoricalFundingSource,
    schedule: Mapping[str, set[int]],
    symbols: Sequence[str],
    start: int,
    end: int,
) -> list[TrainDiagnostic]:
    """Count ties on every train decision, IC only where the full next day fits."""
    if start % DAY or end % DAY or end <= start:
        raise ValueError("expected a nonempty UTC day range")
    reports = []
    decisions = range(start + HOUR, end, DAY)
    k = len(symbols) // 3
    for hours in LOOKBACKS:
        flat = expanded = excluded = 0
        correlations = []
        for t in decisions:
            scores = funding_scores(source, schedule, symbols, t, hours)
            book = select_book(scores)
            flat += not book.longs
            expanded += len(book.longs) > k or len(book.shorts) > k
            if t + DAY > end:
                continue
            future = funding_scores(source, schedule, symbols, t + DAY, 24)
            ic = spearman(scores, future)
            if ic is None:
                excluded += 1
            else:
                correlations.append(ic)
        n = len(correlations)
        reports.append(
            TrainDiagnostic(
                hours,
                len(decisions),
                flat,
                expanded,
                excluded,
                n,
                math.fsum(correlations) / n if n else None,
                sum(x > 0 for x in correlations) / n if n else None,
            )
        )
    return reports


def from_archive(
    db_path: Path,
    db_hash: str,
    manifest_path: Path,
    manifest_hash: str,
    evidence_path: Path,
) -> list[TrainDiagnostic]:
    """Verify admission and read funding rates only for warmup and train."""
    if any(Path(str(db_path) + suffix).exists() for suffix in ("-wal", "-journal", "-shm")):
        raise DataFeedError("unexpected SQLite sidecar")
    with db_path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != db_hash:
            raise DataFeedError("database SHA-256 mismatch")
    symbols = loader.candidates()
    manifest = loader.read_manifest(manifest_path, manifest_hash, symbols)
    start, end = loader.research_windows()["train"]
    with closing(Database(db_path, read_only=True)) as db, db.transaction() as conn:
        conn.execute("BEGIN")
        meta = dict(conn.execute("SELECT key, value FROM schema_meta"))
        required = {
            "manifest_sha256": manifest_hash,
            "manifest_version": str(loader.MANIFEST_VERSION),
            "instrument_sha256": loader.base.SNAPSHOT_SHA256,
            "market": "linear",
            "rate_unit": "1e-8",
            "symbols": json.dumps(symbols),
            "origin": loader.MAINNET_URL,
        }
        if any(meta.get(f"funding_carry_{key}") != val for key, val in required.items()):
            raise DataFeedError("G1 metadata mismatch")
        observations = loader.read_evidence(evidence_path, manifest["evidence_sha256"], symbols)
        schedule = {symbol: [] for symbol in symbols}
        for symbol, ts in conn.execute(
            "SELECT symbol, funding_time_ms FROM funding_rates ORDER BY symbol, funding_time_ms"
        ):
            if symbol not in schedule:
                raise DataFeedError("G1 database universe mismatch")
            schedule[symbol].append(ts)
        settled = {}
        for symbol, times in schedule.items():
            report = manifest["reports"][symbol]
            if not isinstance(report, dict) or report.get("observed_ms") != times:
                raise DataFeedError(f"{symbol}: G1 timestamp inventory mismatch")
            settled[symbol] = [report.get("left_ms"), *times, report.get("right_ms")]
        if (
            loader.audit_b3(symbols, settled, observations, loader.START, loader.research_windows())
            != manifest["reports"]
        ):
            raise DataFeedError("G1 evidence and manifest reports disagree")

        source = HistoricalFundingSource(FundingRepository(db))
        expected = {}
        for symbol, times in schedule.items():
            expected[symbol] = {ts for ts in times if loader.START < ts <= end}
            source.load_from_repo(symbol, loader.START + 1, end)
            actual = [e.funding_time_ms for e in source.events_up_to(end, symbol)]
            if actual != sorted(expected[symbol]):
                raise DataFeedError(f"{symbol}: incomplete train schedule")
    return diagnose_train(source, expected, symbols, start, end)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-sha256", required=True)
    parser.add_argument("--db", type=Path, default=loader.OUTPUT)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    try:
        manifest_path = args.manifest or args.db.with_suffix(".b3.json")
        reports = from_archive(
            args.db, args.db_sha256, manifest_path, args.manifest_sha256, args.evidence
        )
    except (OSError, sqlite3.Error, ValueError, DataFeedError, StorageError) as exc:
        print(f"G2 BLOCKED: {exc}")
        return 1
    for r in reports:
        print(
            f"train 1h L={r.hours}h decisions={r.decisions} flat={r.flat / r.decisions:.6%} "
            f"expanded={r.expanded / r.decisions:.6%} usable={r.usable} constant={r.excluded_constant} "
            f"IC={r.mean_ic} positive_fraction={r.positive_fraction} passes_g2={r.passes_g2}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
