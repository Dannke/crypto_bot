"""Evaluate the frozen funding/basis cycle 1 decision using completed window databases."""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from crypto_bot.simulation.metrics import SegmentMetrics, segment_metrics

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.carry_run import read_manifest
from scripts.carry_terminal import read_terminal
from scripts.load_funding_basis import END, HOUR, TRAIN_END, VALIDATION_END


@dataclass(frozen=True)
class Window:
    metrics: SegmentMetrics
    margin: float
    cash: float
    fees: float
    slippage: float
    stops: int
    halted: bool
    terminal_sha256: str = ""

    @property
    def carry(self) -> float:
        m = self.metrics
        return (m.funding_received - self.fees - self.slippage) / m.initial_equity * 365 / m.days

    @property
    def risk_ok(self) -> bool:
        return self.metrics.max_drawdown <= 0.10 and self.margin > 0 and self.cash >= 0


def load_window(path: Path, label: str, start: int, end: int) -> Window:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        info = read_manifest(db, label, start, end)
        count, first, last = db.execute("SELECT COUNT(*), MIN(ts_ms), MAX(ts_ms) FROM equity").fetchone()
        if (count, first, last) != ((end - start) // HOUR + 1, start, end):
            raise ValueError(f"{path.name}: incomplete or mixed hourly windows")
        initial = db.execute("SELECT equity FROM equity WHERE ts_ms=?", (start,)).fetchone()[0]
        if initial != info["initial_equity"] or initial != 10_000:
            raise ValueError(f"{path.name}: incorrect starting capital")
        if any(not math.isfinite(value) for value, in db.execute("SELECT equity FROM equity")):
            raise ValueError(f"{path.name}: non-finite equity")
    m = segment_metrics(path, start, end, initial)
    if m.mtm_step_ms != HOUR or not math.isclose(
        m.funding_received, info["funding"], rel_tol=1e-10, abs_tol=1e-8,
    ):
        raise ValueError(f"{path.name}: invalid grid or funding mismatch")
    if not all(map(math.isfinite, (m.r_ann, m.max_drawdown, m.hac_t, *m.subwindow_returns))):
        raise ValueError(f"{path.name}: non-finite metrics")
    return Window(m, info["margin"], info["cash"], info["commissions"], info["slippage"],
                  info["stops"], info["halted"], info["terminal_sha256"])


def conditions(validation: Window, test: Window) -> dict[str, bool]:
    m = test.metrics
    return {
        "C1": validation.metrics.r_ann >= 0.08,
        "C2": m.r_ann >= 0.08,
        "C3": validation.risk_ok and test.risk_ok,
        "C4": test.carry >= 0.08,
        "C5": sum(r > 0 for r in m.subwindow_returns) >= 2,
        "C6": m.hac_t >= 2,
        "C7": m.open_days >= 149,
    }


def report(label: str, validation: Window, test: Window) -> int:
    print(f"Profile: {label}")
    for name, window in (("validation", validation), ("test", test)):
        m = window.metrics
        print(f"{name} ({m.days} days, 1h): R_ann={m.r_ann:.10%}, MaxDD={m.max_drawdown:.10%}, "
              f"min margin buffer={window.margin:.10f} USDT, min cash={window.cash:.10f} USDT, "
              f"group stops={window.stops}, halted={window.halted}")
    m = test.metrics
    print(f"test: funding={m.funding_received:.10f}, fees={test.fees:.10f}, "
          f"slippage={test.slippage:.10f} USDT, annual carry={test.carry:.10%}")
    print("test subwindows:", ", ".join(f"{r:.10%}" for r in m.subwindow_returns))
    print(f"test: HAC-t={m.hac_t:.10f}, lag={m.hac_lag} days, open days={m.open_days}/{m.days}")
    checks = conditions(validation, test)
    for code, passed in checks.items():
        print(f"{code}: {'PASS' if passed else 'FAIL'}")
    if label == "diagnostic_widened":
        print("DIAGNOSTIC ONLY: excluded from production verdict")
        return 0
    accepted = all(checks.values())
    print(f"VERDICT: {'ACCEPT' if accepted else 'REJECT'}")
    return 0 if accepted else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-dir", type=Path, required=True)
    parser.add_argument("--label", choices=("production", "diagnostic_widened"), required=True)
    parser.add_argument("--terminal-funding", type=Path, required=True)
    args = parser.parse_args()
    try:
        validation = load_window(args.db_dir / "validation.db", args.label, TRAIN_END, VALIDATION_END)
        test = load_window(args.db_dir / "test.db", args.label, VALIDATION_END, END)
        _, expected = read_terminal(args.terminal_funding)
        if validation.terminal_sha256 != expected or test.terminal_sha256 != expected:
            raise ValueError("terminal settlement checksum mismatch")
        if not math.isfinite(test.carry):
            raise ValueError("non-finite carry")
        return report(args.label, validation, test)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, ArithmeticError) as exc:
        print(f"INVALID RUN: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
