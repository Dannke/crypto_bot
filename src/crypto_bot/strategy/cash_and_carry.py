"""Funding settlement signals for a spot/linear carry pair."""
from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal, localcontext
from typing import Literal

from ..data.funding import FundingEvent
from ..portfolio.models import CrossSectionalFeatureSnapshot, PortfolioIntent, PortfolioState
from .base import PortfolioStrategy, StrategyContext

CASH_AND_CARRY_V0_STRATEGY_NAME = "cash_and_carry_v0"
HOUR_MS = 3_600_000


class CashAndCarryStrategy(PortfolioStrategy):
    """Select whole pairs from settled funding on a fixed UTC decision clock."""

    timeframe = "1h"
    funding_lookback_hours = 168

    def __init__(
        self,
        context: StrategyContext,
        primary_timeframes: list[str],
        *,
        variant: Literal["V0", "V1"] = "V0",
        rebalance_hours: int = 24,
    ) -> None:
        self.variant = variant
        self.rebalance_hours = rebalance_hours

    def evaluate(
        self, features: CrossSectionalFeatureSnapshot, state: PortfolioState,
    ) -> PortfolioIntent:
        raise NotImplementedError("cash-and-carry requires the paired funding replay")

    def decision_due(self, as_of_ms: int) -> bool:
        """Return whether this instant is the 01:00 UTC daily decision."""
        return as_of_ms % (self.rebalance_hours * HOUR_MS) == HOUR_MS

    def should_hold(self, as_of_ms: int, events: Iterable[FundingEvent]) -> bool:
        """Return the target for one symbol using settlements in (t - L, t]."""
        if self.variant == "V0":
            return True
        window_start_ms = as_of_ms - self.funding_lookback_hours * HOUR_MS
        rates = []
        for event in events:
            if window_start_ms < event.funding_time_ms <= as_of_ms:
                rate = Decimal(str(event.funding_rate))
                if not rate.is_finite():
                    raise ValueError(f"non-finite funding rate at {event.funding_time_ms}: {event.funding_rate}")
                rates.append(rate)
        if not rates:
            raise ValueError(f"missing settled funding in the 168h V1 window at {as_of_ms}")

        # Сохраняем все десятичные разряды ставки и возможный перенос при сложении.
        highest = max(rate.adjusted() for rate in rates)
        lowest = min(rate.as_tuple().exponent for rate in rates)
        with localcontext() as context:
            context.prec = highest - lowest + len(str(len(rates))) + 1
            return sum(rates) >= 0
