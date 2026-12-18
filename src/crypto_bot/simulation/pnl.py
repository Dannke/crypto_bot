"""P&L calculator: tracks and calculates profit and loss for paper trading.

Provides comprehensive P&L tracking including realized and unrealized
gains/losses, win rate, and performance metrics.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from ..core.enums import Side

if TYPE_CHECKING:
    from .paper_position import PaperPosition


def equity_returns(equities: Sequence[float]) -> list[float]:
    """Simple returns between consecutive equity records."""
    return [(equities[i] - equities[i - 1]) / equities[i - 1] for i in range(1, len(equities))]


def sharpe_from_returns(returns: Sequence[float]) -> float:
    """Sharpe as ``PnLSummary.sharpe_ratio`` defines it, before rounding.

    mean / std (ddof=1) of the per-record equity returns times sqrt(365);
    returns with |r| >= 0.5 are dropped as outliers; 0.0 with fewer than two
    returns left or zero variance.

    Units: sqrt(365) is the daily factor, while the backtester records equity
    every tick — hourly at 1h — so the value is not an annualized Sharpe ratio
    but roughly the annualized one divided by sqrt(24). The sign is unaffected.
    """
    kept = [r for r in returns if abs(r) < 0.5]
    if len(kept) < 2:
        return 0.0
    mean_ret = sum(kept) / len(kept)
    var_ret = sum((r - mean_ret) ** 2 for r in kept) / (len(kept) - 1)
    if var_ret <= 0:
        return 0.0
    return (mean_ret / math.sqrt(var_ret)) * math.sqrt(365)


def subwindow_sharpes(
    equity_points: Sequence[tuple[int, float]],
    start_ms: int,
    end_ms: int,
    *,
    n_windows: int = 3,
    period_ms: int = 3_600_000,
) -> list[float]:
    """Sharpe of each of ``n_windows`` consecutive equal calendar parts of a window.

    ``equity_points`` are ``(tick_ms, equity)`` sorted by time.  Inner
    boundaries are ``start + j * (end - start) / n`` floored to ``period_ms``
    from ``start``; the last part is closed on the right, since the backtester's
    clock includes the window end.  The return between two consecutive ticks
    belongs to the part holding the later tick, so the parts partition the
    returns of the whole window.
    """
    if n_windows < 1 or end_ms <= start_ms:
        raise ValueError("need n_windows >= 1 and end_ms > start_ms")
    span = end_ms - start_ms
    bounds = [start_ms + (span * j // n_windows) // period_ms * period_ms for j in range(n_windows)]
    bounds.append(end_ms)
    buckets: list[list[float]] = [[] for _ in range(n_windows)]
    for (_, prev_equity), (tick_ms, equity) in zip(equity_points, equity_points[1:], strict=False):
        if not start_ms <= tick_ms <= end_ms:
            continue
        j = next(i for i in range(n_windows) if tick_ms < bounds[i + 1] or i == n_windows - 1)
        buckets[j].append((equity - prev_equity) / prev_equity)
    return [sharpe_from_returns(bucket) for bucket in buckets]


@dataclass(frozen=True, slots=True)
class PnLSummary:
    """Summary of P&L performance over a period."""

    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate: float = 0.0
    total_pnl_abs: float = 0.0
    total_pnl_pct: float = 0.0
    avg_win_pct: float = 0.0
    avg_loss_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    max_profit_pct: float = 0.0
    sharpe_ratio: float = 0.0
    closed_by_sl: int = 0
    closed_by_tp: int = 0
    closed_by_other: int = 0
    pnl_from_sl: float = 0.0
    pnl_from_tp: float = 0.0
    open_positions: int = 0
    equity_ticks: int = 0
    account_pnl_abs: float | None = None
    account_pnl_pct: float | None = None
    account_max_drawdown_pct: float | None = None

    def account_report(self) -> str:
        """Describe only observed marks, independently of trade closures."""
        prefix = f"open={self.open_positions}, ticks={self.equity_ticks}"
        if self.account_pnl_pct is None or self.account_max_drawdown_pct is None:
            return f"{prefix}, account PnL=N/A, MaxDD=N/A"
        return (f"{prefix}, account PnL={self.account_pnl_pct:+.4f}%, "
                f"MaxDD={self.account_max_drawdown_pct:.4f}%")


@dataclass(slots=True)
class PnLTracker:
    """Tracks P&L across multiple positions for paper trading."""

    positions: list[PaperPosition] = field(default_factory=list)
    initial_equity: float = 10000.0
    current_equity: float = 10000.0
    peak_equity: float = 10000.0
    daily_peak_equity: float = 10000.0
    equity_history: list[tuple[datetime, float]] = field(default_factory=list)
    _last_reset_day: date | None = None
    _mark_count: int = 0
    _last_mark: float | None = None
    _mark_peak: float | None = None
    _mark_drawdown: float = 0.0

    def add_position(self, position: PaperPosition) -> None:
        """Add a position to the tracker."""
        self.add_positions([position])

    def add_positions(self, positions: list[PaperPosition]) -> None:
        """Apply a batch after its position and trade rows have been committed."""
        self.positions.extend(positions)
        if any(p.leg_group is not None for p in positions):
            self.current_equity = self.initial_equity + self.realized_pnl()
        else:
            self._update_equity()

    def replace_positions(
        self, before: list[PaperPosition], after: list[PaperPosition],
    ) -> None:
        """Apply settled snapshots for a group without marking a half-closed book."""
        replacements = {id(old): new for old, new in zip(before, after, strict=True)}
        self.positions[:] = [replacements.get(id(p), p) for p in self.positions]
        # Между закрытиями групп остаток счёта ещё не переоценён по рынку.
        self.current_equity = self.initial_equity + self.realized_pnl()

    def close_position(self, position: PaperPosition, exit_price: float, *,
                       closed_by: str | None = None, exit_fee_abs: float = 0.0) -> None:
        """Close a position and update P&L.

        Args:
            position: The position to close.
            exit_price: Price at which the position is closed.
            closed_by: Reason for closing.
            exit_fee_abs: Exit commission, subtracted from gross P&L.
        """
        position.close(exit_price, closed_by=closed_by, exit_fee_abs=exit_fee_abs)
        self._update_equity()
        self.equity_history.append((datetime.now(tz=UTC), self.current_equity))

    def _update_equity(self) -> None:
        """Update current equity from the realized P&L (see ``realized_pnl``)."""
        self.current_equity = self.initial_equity + self.realized_pnl()
        self.peak_equity = max(self.peak_equity, self.current_equity)

    def realized_pnl(self) -> float:
        """P&L of closed positions plus cash flows on open ones.

        Funding is cash exchanged at each settlement, so it is realized when it
        is credited, not when the position closes. Leaving it out made the
        equity of a funding strategy blind to its only income (F3).
        """
        closed = sum(p.pnl_abs or 0.0 for p in self.positions if p.is_closed)
        return closed + sum(p.funding_abs - p.entry_fee_abs for p in self.positions if p.is_open)

    @property
    def quote_balance(self) -> float:
        """Available quote currency after buying the spot inventory."""
        inventory_cost = sum(
            p.entry_price * p.size for p in self.positions if p.is_open and p.market == "spot"
        )
        return self.initial_equity + self.realized_pnl() - inventory_cost

    def mark_to_market(self, current_prices: dict) -> float:
        """Equity with open positions marked at ``current_prices``, funding included.

        Recomputed from ``initial_equity`` on every call. ``mark_to_market_equity``
        instead adds the unrealized P&L to ``current_equity``, which
        ``record_equity`` overwrites with an already marked value, so between
        closes it counts earlier price moves twice.
        """
        return self.initial_equity + self.realized_pnl() + self.unrealized_pnl(current_prices)

    def reset_daily_peak_if_day_changed(self, timestamp: datetime) -> None:
        """Reset daily_peak_equity at the start of a new trading day.

        Called before drawdown checks in _check_risk_limits.  Uses its own
        _last_reset_day so it is not masked by record_equity updating
        _last_tick_day on every tick.
        """
        tick_day: date = timestamp.date()
        if self._last_reset_day is not None and tick_day != self._last_reset_day:
            self.daily_peak_equity = self.current_equity
        self._last_reset_day = tick_day

    def get_summary(self) -> PnLSummary:
        """Calculate P&L summary statistics."""
        closed_positions = [p for p in self.positions if p.is_closed]

        # Исторические total_pnl_* описывают закрытые сделки. Счёт оцениваем по тикам.
        delta = self._last_mark - self.initial_equity if self._last_mark is not None else None

        total_trades = len(closed_positions)
        winning_trades = sum(1 for p in closed_positions if (p.pnl_pct or 0) > 0)
        losing_trades = total_trades - winning_trades

        win_rate = winning_trades / total_trades if total_trades > 0 else 0.0

        total_pnl_abs = sum(p.pnl_abs or 0.0 for p in closed_positions)
        total_pnl_pct = (total_pnl_abs / self.initial_equity) * 100.0

        wins = [p.pnl_pct or 0.0 for p in closed_positions if (p.pnl_pct or 0) > 0]
        losses = [p.pnl_pct or 0.0 for p in closed_positions if (p.pnl_pct or 0) < 0]

        avg_win_pct = sum(wins) / len(wins) if wins else 0.0
        avg_loss_pct = sum(losses) / len(losses) if losses else 0.0

        # Calculate closed-by breakdown
        closed_by_sl = sum(1 for p in closed_positions if p.closed_by == "stop_loss")
        closed_by_tp = sum(1 for p in closed_positions if p.closed_by == "take_profit")

        pnl_from_sl = sum(p.pnl_abs or 0.0 for p in closed_positions if p.closed_by == "stop_loss")
        pnl_from_tp = sum(p.pnl_abs or 0.0 for p in closed_positions if p.closed_by == "take_profit")

        closed_by_other = total_trades - closed_by_sl - closed_by_tp

        # Calculate max drawdown from equity curve with running peak
        max_drawdown_pct = 0.0
        if closed_positions and len(self.equity_history) > 1:
            peak = self.equity_history[0][1]
            for _, equity in self.equity_history:
                if equity > peak:
                    peak = equity
                drawdown = (peak - equity) / peak * 100.0
                max_drawdown_pct = max(max_drawdown_pct, drawdown)

        # Calculate max profit
        max_profit_pct = (self.peak_equity - self.initial_equity) / self.initial_equity * 100.0

        # Sharpe from per-record equity returns; see sharpe_from_returns for units.
        sharpe_ratio = (
            sharpe_from_returns(equity_returns([e for _, e in self.equity_history])) if closed_positions else 0.0
        )

        return PnLSummary(
            open_positions=sum(p.is_open for p in self.positions),
            equity_ticks=self._mark_count,
            account_pnl_abs=delta,
            account_pnl_pct=100 * delta / self.initial_equity if delta is not None else None,
            account_max_drawdown_pct=self._mark_drawdown if self._mark_count else None,
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
            win_rate=round(win_rate, 4),
            total_pnl_abs=round(total_pnl_abs, 2),
            total_pnl_pct=round(total_pnl_pct, 2),
            avg_win_pct=round(avg_win_pct, 2),
            avg_loss_pct=round(avg_loss_pct, 2),
            max_drawdown_pct=round(max_drawdown_pct, 2),
            max_profit_pct=round(max_profit_pct, 2),
            sharpe_ratio=round(sharpe_ratio, 2),
            closed_by_sl=closed_by_sl,
            closed_by_tp=closed_by_tp,
            closed_by_other=closed_by_other,
            pnl_from_sl=round(pnl_from_sl, 2),
            pnl_from_tp=round(pnl_from_tp, 2),
        )

    def open_symbols(self) -> set[str]:
        return {p.symbol for p in self.positions if p.is_open}

    def open_symbol_timeframes(self) -> dict[str, set[str]]:
        result: dict[str, set[str]] = {}
        for p in self.positions:
            if p.is_open:
                result.setdefault(p.symbol, set()).add(p.timeframe)
        return result

    def unrealized_pnl(self, current_prices: dict) -> float:
        total = 0.0
        for pos in self.positions:
            if not pos.is_open:
                continue
            price = current_prices.get(pos.price_key)
            if price is None and pos.market == "linear":
                price = current_prices.get((pos.symbol, pos.timeframe))
            if price is None:
                continue
            if pos.side == Side.LONG:
                total += (price - pos.entry_price) * pos.size
            else:
                total += (pos.entry_price - price) * pos.size
        return total

    def mark_to_market_equity(self, current_prices: dict) -> float:
        return self.current_equity + self.unrealized_pnl(current_prices)

    def record_equity(self, timestamp: datetime, equity: float) -> None:
        # Записи close_position по системному времени сюда не попадают.
        if not math.isfinite(equity) or not math.isfinite(self.initial_equity) or self.initial_equity <= 0:
            raise ValueError("invalid equity mark or starting capital")
        self._mark_count += 1
        self._last_mark = equity
        self._mark_peak = max(self._mark_peak or self.initial_equity, equity)
        self._mark_drawdown = max(self._mark_drawdown, 100 * (self._mark_peak - equity) / self._mark_peak)
        self.equity_history.append((timestamp, equity))
        self.current_equity = equity
        if equity > self.peak_equity:
            self.peak_equity = equity
        if equity > self.daily_peak_equity:
            self.daily_peak_equity = equity

    def get_open_positions_pnl(self, current_prices: dict[str, float]) -> dict[str, float]:
        """Get unrealized P&L for all open positions.

        Args:
            current_prices: Dictionary of symbol -> current price.

        Returns:
            Dictionary of symbol -> unrealized P&L percentage.
        """
        unrealized = {}
        for position in self.positions:
            if position.is_open and position.symbol in current_prices:
                current_price = current_prices[position.symbol]
                unrealized[position.symbol] = position.unrealized_pnl_pct(current_price)
        return unrealized
