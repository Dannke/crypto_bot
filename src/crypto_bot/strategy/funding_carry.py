"""Cross-sectional funding carry. All timestamps denote UTC settlement or decision times."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..data.funding import HistoricalFundingSource, rate_units

HOUR = 3_600_000
LOOKBACKS = (168, 72, 24)
DAY = 24 * HOUR


@dataclass(frozen=True, slots=True)
class FundingBook:
    longs: tuple[str, ...]
    shorts: tuple[str, ...]

    def weights(self) -> dict[str, float]:
        """Signed target fractions, before quantity rounding and drift."""
        return {symbol: side * 0.5 / len(leg)
                for side, leg in ((1, self.longs), (-1, self.shorts)) for symbol in leg}


def select_book(scores: Mapping[str, int]) -> FundingBook:
    """Keep entire boundary ties; overlapping tails imply a flat target."""
    if len(scores) < 6 or any(type(score) is not int for score in scores.values()):
        raise ValueError("need at least six integer funding scores")
    k = len(scores) // 3
    ordered = sorted(scores.values())
    lo, hi = ordered[k - 1], ordered[-k]
    if lo >= hi:
        return FundingBook((), ())
    return FundingBook(
        tuple(sorted(symbol for symbol, score in scores.items() if score <= lo)),
        tuple(sorted(symbol for symbol, score in scores.items() if score >= hi)),
    )


def funding_scores(
    source: HistoricalFundingSource, schedule: Mapping[str, set[int]],
    symbols: Sequence[str], t: int, hours: int,
) -> dict[str, int]:
    """Sum exact units in (t - hours, t] against a previously audited schedule."""
    if hours not in LOOKBACKS or t % HOUR:
        raise ValueError("invalid signal window")
    if len(symbols) < 6 or set(symbols) != schedule.keys() or len(symbols) != len(schedule):
        raise ValueError("funding universe differs from schedule")
    left = t - hours * HOUR
    result = {}
    for symbol in sorted(symbols):
        expected = [ts for ts in range(left + HOUR, t + 1, HOUR) if ts in schedule[symbol]]
        events = source.events_between(left + 1, t, symbol)
        if (not expected or [e.funding_time_ms for e in events] != expected
                or any(e.symbol != symbol for e in events)):
            raise ValueError(f"{symbol}: incomplete or inconsistent funding history at {t}")
        result[symbol] = sum(rate_units(str(e.funding_rate)) for e in events)
    return result
