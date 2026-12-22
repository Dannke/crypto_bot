"""Audit Bybit funding settlements against independently captured announcements."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from crypto_bot.core.exceptions import DataFeedError

HOUR_MS = 3_600_000
NS_PER_MS = 1_000_000


@dataclass(frozen=True, slots=True)
class Observation:
    exchange_ms: int
    received_ns: int
    next_ms: int | None
    explicit: bool = True


def audit_b3(
    symbols: tuple[str, ...],
    settled: Mapping[str, Iterable[int]],
    observations: Mapping[str, Iterable[Observation]],
    start: int,
    windows: Mapping[str, tuple[int, int]],
) -> dict[str, dict[str, Any]]:
    """Audit the fixed universe, streaming evidence once per symbol."""
    if not symbols or len(set(symbols)) != len(symbols):
        raise DataFeedError("B3: empty or duplicate candidate universe")
    if set(symbols) != set(settled) or set(observations) - set(symbols):
        raise DataFeedError("B3: settlement or evidence universe mismatch")
    if type(start) is not int or start % HOUR_MS or not windows:
        raise DataFeedError("B3: invalid audit start or missing windows")
    ordered_windows = dict(sorted(windows.items(), key=lambda item: item[1][0]))
    previous_end = None
    for name, (left, right) in ordered_windows.items():
        if (
            type(left) is not int
            or type(right) is not int
            or left < start
            or right <= left
            or left % HOUR_MS
            or right % HOUR_MS
            or (previous_end is not None and left != previous_end)
        ):
            raise DataFeedError(f"B3: invalid or noncontiguous window {name}")
        previous_end = right
    end = next(reversed(ordered_windows.values()))[1]
    return {
        symbol: audit_symbol(
            symbol, settled[symbol], observations.get(symbol, ()), start, end, ordered_windows
        )
        for symbol in symbols
    }


def audit_symbol(
    symbol: str,
    settled: Iterable[int],
    evidence: Iterable[Observation],
    start: int,
    end: int,
    windows: Mapping[str, tuple[int, int]],
) -> dict[str, Any]:
    """Check settlement gaps, timestamp evidence, and coverage for one symbol."""
    label = f"B3: {symbol}"
    times = list(settled)
    if any(type(ts) is not int or ts % HOUR_MS for ts in times):
        raise DataFeedError(f"{label}: settlement is off the 1h UTC grid")
    times.sort()
    if not (len(times) >= 3 and times[0] <= start < times[1] and times[-2] <= end < times[-1]):
        raise DataFeedError(f"{label}: expected one service settlement on either edge")
    intervals = list(pairwise(times))
    gap_hours = [(right - left) // HOUR_MS for left, right in intervals]
    for (left, right), hours in zip(intervals, gap_hours, strict=True):
        if not 1 <= hours <= 8:
            raise DataFeedError(f"{label}: settlement gap {hours}h at ({left}, {right}] UTC ms")

    earliest: dict[int, tuple[int, int]] = {}
    counts = dict(timely=0, empty=0, late=0, outside=0)
    for observation in evidence:
        if not isinstance(observation, Observation):
            raise DataFeedError(f"{label}: invalid observation")
        u, received, tau = observation.exchange_ms, observation.received_ns, observation.next_ms
        if (
            type(u) is not int
            or type(received) is not int
            or (tau is not None and type(tau) is not int)
        ):
            raise DataFeedError(f"{label}: invalid observation timestamp")
        if not times[0] <= u < times[-1]:
            counts["outside"] += 1
        elif tau is None:
            counts["empty"] += 1
        elif u >= tau or received >= tau * NS_PER_MS:
            counts["late"] += 1
        else:
            expected = times[bisect_right(times, u)]
            if tau != expected:
                raise DataFeedError(
                    f"{label}: ticker mismatch at {u} UTC ms, "
                    f"announced {tau}, first settlement {expected}"
                )
            if not observation.explicit:
                continue
            counts["timely"] += 1
            timing = (u, received)
            previous = earliest.get(tau)
            if previous is None or timing < previous:
                earliest[tau] = timing

    changes = []
    for index, (before_h, after_h) in enumerate(pairwise(gap_hours)):
        if before_h == after_h:
            continue
        shortest_ms = min(before_h, after_h) * HOUR_MS
        proofs = []
        for left, right in intervals[index : index + 2]:
            proof = earliest.get(right)
            if proof is None or proof[0] >= left + shortest_ms:
                raise DataFeedError(
                    f"{label}: unconfirmed step change {before_h}h -> {after_h}h at "
                    f"{times[index + 1]} UTC ms, interval ({left}, {right}] UTC ms"
                )
            proofs.append({"next_ms": right, "exchange_ms": proof[0], "received_ns": proof[1]})
        changes.append(
            {
                "junction_ms": times[index + 1],
                "before_h": before_h,
                "after_h": after_h,
                "proofs": proofs,
            }
        )

    observed_ms = times[1:-1]
    confirmed_ms = [ts for ts in observed_ms if ts in earliest]
    coverage = {}
    for name, (left, right) in windows.items():
        observed_count = bisect_right(observed_ms, right) - bisect_right(observed_ms, left)
        confirmed = confirmed_ms[
            bisect_right(confirmed_ms, left) : bisect_right(confirmed_ms, right)
        ]
        if not confirmed:
            raise DataFeedError(f"{label}: no external confirmation in {name}")
        coverage[name] = {
            "observed_count": observed_count,
            "confirmed_count": len(confirmed),
            "confirmed_fraction": len(confirmed) / observed_count,
            "max_uncovered_h": max(b - a for a, b in pairwise([left, *confirmed, right])) / HOUR_MS,
        }

    return {
        "left_ms": times[0],
        "right_ms": times[-1],
        "observed_ms": observed_ms,
        "confirmed_ms": confirmed_ms,
        "changes": changes,
        "windows": coverage,
        "observations": counts,
    }
