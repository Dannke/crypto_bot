"""Portfolio-intent execution: weight-based simulated positions.

Sister of :class:`SignalExecutor` for the portfolio decision layer: it takes
an already risk-adjusted :class:`PositionIntent` and opens a simulated
position sized by ``weight * equity / entry_price`` instead of score-based
risk sizing.  It keeps the same DB-first discipline (position written to
SQLite before the in-memory tracker is updated) and the same SL/TP and
emergency-close semantics, so backtests of both decision layers share one
equity regime.

R0.4: Integrates instrument specs for qty rounding (qtyStep) and minNotionalValue checks.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from math import isclose, isfinite
from typing import Any

from ..config.env import Config
from ..core.enums import Mode, OrderType, Side, TradeStatus
from ..core.logging_setup import get_logger
from ..core.types import DecisionRecord, Position
from ..data.funding import HistoricalFundingSource
from ..data.instruments import InstrumentCache
from ..execution.costs import CompositeCostModel, CostResult, ExecutionCostModel
from ..portfolio import PositionIntent
from ..portfolio.models import PAIR_CASH_RESERVE, PAIR_LEG_WEIGHT
from ..simulation.executor import _resolve_tf_tp
from ..simulation.fees import FeeSchedule
from ..simulation.funding_accrual import PriceAt, credit_funding
from ..simulation.paper_position import PaperPosition
from ..simulation.pnl import PnLTracker
from ..simulation.sl_tp import SLTPCalculator
from ..storage.db import Repositories

logger = get_logger(__name__)

# Non-VIP fees as verified on 2026-09-26, funding/basis registration §6 and Appendix B.
PAIR_FEES = {"spot": FeeSchedule(), "linear": FeeSchedule(maker_fee_pct=0.02, taker_fee_pct=0.055)}
PAIR_SLIPPAGE = 2 / 10_000
PAIR_FUNDING_COSTS = CompositeCostModel.bybit_perp_default()


def pair_taker_price(mark: float, side: Side) -> float:
    return mark * (1 + PAIR_SLIPPAGE if side == Side.LONG else 1 - PAIR_SLIPPAGE)


def pair_exit_cost(position: PaperPosition, mark: float) -> tuple[float, float]:
    side = Side.SHORT if position.side == Side.LONG else Side.LONG
    price = pair_taker_price(mark, side)
    return price, position.size * price * PAIR_FEES[position.market].taker_fee_pct / 100


@dataclass(frozen=True, slots=True)
class PortfolioExecutionResult:
    """Outcome of executing one portfolio position intent."""

    handled: bool
    message: str
    symbol: str
    size: float = 0.0
    entry_price: float = 0.0
    leg_group: str | None = None


@dataclass(frozen=True, slots=True)
class PairAccountState:
    """Quote balance, equity and margin for the marked two-market book."""

    quote_balance: float
    equity: float
    collateral: float
    maintenance_margin: float
    gross_exposure: float
    net_exposure: float

    @property
    def margin_buffer(self) -> float:
        return self.collateral - self.maintenance_margin


class PortfolioExecutor:
    """Opens and manages simulated positions from portfolio intents."""

    def __init__(
        self,
        config: Config,
        repos: Repositories,
        tracker: PnLTracker | None = None,
        cost_model: ExecutionCostModel | None = None,
        instrument_cache: InstrumentCache | None = None,
    ) -> None:
        self._config = config
        self._settings = config.settings
        self._repos = repos
        self._tracker = tracker or PnLTracker()
        self._sltp = SLTPCalculator(
            max_stop_distance_pct=self._settings.risk.max_stop_distance_pct,
        )
        self._take_profit_risk_multiple = self._settings.risk.take_profit_risk_multiple
        # Defaults to the legacy-equivalent fee + slippage model (TASK 5).
        self._costs: ExecutionCostModel = cost_model or CompositeCostModel.legacy_default()
        self._emergency_halt = False
        self._group_stopped_at: dict[str, int] = {}
        self._instrument_cache = instrument_cache
        # Track rejected intents for renormalization
        self._rejected_intents: list[PositionIntent] = []
        
        # Post-only execution config (MR v3).
        # entry_execution/exit_execution принадлежат блоку mean_reversion, поэтому
        # применяются только когда активна именно эта стратегия. Без этого условия
        # MR-настройка протекает в CSM/momentum/baselines и уводит их в ветку
        # post-only, которая не исполняет заявки (см. walk_forward.py:217 — там
        # такой же гейт по strategy_name).
        mr = getattr(self._settings.portfolio, 'mean_reversion', None)
        mr_is_active = (
            getattr(self._settings.portfolio, 'strategy_name', None) == 'mean_reversion_v0'
        )
        self._post_only_entry = mr_is_active and getattr(mr, 'entry_execution', None) == 'post_only'
        self._post_only_exit = mr_is_active and getattr(mr, 'exit_execution', None) == 'post_only'
        # Зарегистрированная модель исполнения mean_reversion_v0 знает только три
        # выхода: реверсия (|z| <= exit_threshold), time-stop (max_holding_bars) и
        # рыночный fallback по таймауту. ATR-стопы навешивались общим портфельным
        # слоем и перехватывали 97% выходов (47 stop_loss + 21 take_profit из 70
        # сделок на реальных данных), подменяя maker-экономику на taker: 43.8%/год
        # против 131.4%/год. Уровни продолжают храниться — колонки positions.stop
        # и positions.take объявлены NOT NULL, — но для MR не проверяются.
        self._sltp_exits_enabled = not mr_is_active
        self._post_only_entry_timeout_hours = 1
        self._post_only_exit_timeout_hours = 4
        self._pending_post_only_entries: dict[str, dict] = {}  # symbol -> {limit_price, side, timestamp, intent}

    @property
    def tracker(self) -> PnLTracker:
        return self._tracker

    @property
    def emergency_halt(self) -> bool:
        return self._emergency_halt

    @emergency_halt.setter
    def emergency_halt(self, value: bool) -> None:
        self._emergency_halt = value

    @property
    def rejected_intents(self) -> list[PositionIntent]:
        """Get intents rejected during this rebalance cycle."""
        return self._rejected_intents

    def clear_rejected_intents(self) -> None:
        """Clear rejected intents for the next rebalance cycle."""
        self._rejected_intents.clear()

    def open_pair(
        self, symbol: str, timeframe: str, prices: Mapping[str, float], *, timestamp_ms: int,
        equity: float | None = None,
    ) -> PortfolioExecutionResult:
        """Buy spot and short the perpetual in one transaction at closed-bar prices."""
        at = datetime.fromtimestamp(timestamp_ms / 1000, UTC)

        def reject(message: str) -> PortfolioExecutionResult:
            self._repos.decisions.insert(DecisionRecord(
                timestamp=at, symbol=symbol, timeframe=timeframe, accepted=False,
                reason=None, detail=message, outcome="no_position",
            ))
            return PortfolioExecutionResult(False, message, symbol)

        if self._emergency_halt:
            return reject("pair: emergency drawdown halt active")
        stopped_at = self._group_stopped_at.get(symbol)
        if stopped_at is not None and (
            timestamp_ms <= stopped_at or timestamp_ms % 86_400_000 != 3_600_000
        ):
            return reject("pair: wait for the next 01:00 UTC decision after group stop")
        opened = [p for p in self._tracker.positions if p.is_open]
        if len(opened) + 2 > self._settings.risk.max_open_positions:
            return reject("pair: max open positions reached")
        if self._repos.positions.open_exists(symbol):
            return reject("pair: symbol already has an open position")

        group = f"{symbol}:{timeframe}:{timestamp_ms}"
        if any(p.leg_group == group for p in self._tracker.positions):
            return reject("pair: already executed on this tick")
        cache = self._instrument_cache
        if cache is None:
            return reject("pair: instrument specifications required")
        for market in ("spot", "linear"):
            price = prices.get(market)
            if price is None or not isfinite(price) or price <= 0:
                return reject(f"pair: missing or invalid {market} price")
            if not cache.is_tradable(symbol, market, at_ms=timestamp_ms):
                return reject(f"pair: {market} instrument unavailable")

        spot = cache.get_spec(symbol, "spot")
        if spot is None or spot.qty_step <= 0:
            return reject("pair: spot quantity step required")
        perp = cache.get_spec(symbol, "linear")
        if perp is None or perp.qty_step <= 0:
            return reject("pair: linear quantity step required")
        spot_entry = pair_taker_price(prices["spot"], Side.LONG)
        linear_entry = pair_taker_price(prices["linear"], Side.SHORT)
        equity = self._tracker.current_equity if equity is None else equity
        spot_rate = Decimal(str(PAIR_FEES["spot"].taker_fee_pct)) / 100
        linear_rate = PAIR_FEES["linear"].taker_fee_pct / 100
        cash = self._tracker.quote_balance - equity * PAIR_CASH_RESERVE
        cost_per_coin = spot_entry / float(1 - spot_rate) + linear_entry * linear_rate
        qty = cache.round_qty_down(symbol, min(equity * PAIR_LEG_WEIGHT / spot_entry, cash / cost_per_coin))
        if qty <= 0 or not cache.check_min_notional(symbol, qty, linear_entry, "linear"):
            return reject("pair: linear quantity below minimum or insufficient USDT reserve")
        step = Decimal(str(spot.qty_step))
        purchased = (Decimal(str(qty)) / ((1 - spot_rate) * step)).to_integral_value(rounding=ROUND_CEILING) * step
        inventory = float(purchased * (1 - spot_rate))
        spot_fee = float(purchased * spot_rate) * spot_entry
        linear_fee = qty * linear_entry * linear_rate
        if not cache.check_min_notional(symbol, float(purchased), spot_entry, "spot"):
            return reject("pair: spot quantity below minimum")
        if float(purchased) * spot_entry + linear_fee > cash + 1e-9:
            return reject("pair: insufficient USDT reserve after rounding")

        legs = [
            PaperPosition(symbol, timeframe, Side.LONG, inventory, spot_entry, 0.0, 0.0,
                          entry_time=at, entry_fee_abs=spot_fee, market="spot", leg_group=group),
            PaperPosition(symbol, timeframe, Side.SHORT, qty, linear_entry, 0.0, 0.0,
                          entry_time=at, entry_fee_abs=linear_fee, market="linear", leg_group=group),
        ]
        try:
            with self._repos.db.transaction() as conn:
                for leg, filled in zip(legs, (float(purchased), qty), strict=True):
                    leg.position_id = self._repos.positions.insert(
                        symbol=symbol, timeframe=timeframe, side=leg.side, size=leg.size,
                        entry_price=leg.entry_price, stop=0.0, take=0.0, mode=Mode.PAPER,
                        opened_at_ms=timestamp_ms, market=leg.market, leg_group=group, conn=conn,
                    )
                    self._repos.trades.insert(
                        position_id=leg.position_id, symbol=symbol, side=leg.side,
                        order_type=OrderType.MARKET, size=filled, price=leg.entry_price,
                        mode=Mode.PAPER, market=leg.market, conn=conn, ts_ms=timestamp_ms,
                    )
                self._repos.decisions.insert(DecisionRecord(
                    timestamp=at, symbol=symbol, timeframe=timeframe, accepted=True,
                    reason=None, detail=f"pair opened {group}", outcome="position_opened",
                ), conn=conn)
        except sqlite3.IntegrityError:
            return reject("pair: a leg failed persistence; both legs rolled back")
        self._tracker.add_positions(legs)
        return PortfolioExecutionResult(True, "pair opened", symbol, qty, linear_entry, group)

    def close_pair(
        self, leg_group: str, prices: Mapping[str, float], *, closed_at_ms: int,
        reason: str = "rebalance",
    ) -> dict[str, Any]:
        """Close both legs or roll back the transaction and keep the open book."""
        legs = [p for p in self._tracker.positions if p.is_open and p.leg_group == leg_group]
        if not legs:
            return {"closed": 0, "closed_pnl": 0.0}
        if len(legs) != 2 or {p.market for p in legs} != {"spot", "linear"}:
            raise ValueError(f"incomplete pair {leg_group}")
        at = datetime.fromtimestamp(closed_at_ms / 1000, UTC)

        def reject(message: str) -> ValueError:
            self._repos.decisions.insert(DecisionRecord(
                timestamp=at, symbol=legs[0].symbol, timeframe=legs[0].timeframe,
                accepted=False, reason=None, detail=message,
            ))
            return ValueError(message)

        closed = []
        for leg in legs:
            mark = prices.get(leg.market)
            if mark is None or not isfinite(mark) or mark <= 0 or leg.position_id is None:
                raise reject(f"missing {leg.market} fill or position for pair {leg_group}")
            exit_price, fee = pair_exit_cost(leg, mark)
            result = replace(leg)
            result.close(exit_price, at, closed_by=reason, exit_fee_abs=fee)
            closed.append(result)

        try:
            with self._repos.db.transaction() as conn:
                for leg in closed:
                    assert leg.position_id is not None and leg.exit_price is not None
                    if not self._repos.positions.close(
                        leg.position_id, closed_by=reason, exit_price=leg.exit_price,
                        pnl_pct=leg.pnl_pct, closed_at_ms=closed_at_ms, conn=conn,
                    ):
                        raise ValueError(f"position {leg.position_id} is not open in the journal")
                    self._repos.trades.insert(
                        position_id=leg.position_id, symbol=leg.symbol,
                        side=Side.SHORT if leg.side == Side.LONG else Side.LONG,
                        order_type=OrderType.MARKET, size=leg.size, price=leg.exit_price,
                        mode=Mode.PAPER, market=leg.market, conn=conn, ts_ms=closed_at_ms,
                    )
        except (sqlite3.IntegrityError, ValueError) as exc:
            raise reject(f"pair close rolled back: {exc}") from exc
        self._tracker.replace_positions(legs, closed)
        if reason == "group_stop":
            self._group_stopped_at[legs[0].symbol] = closed_at_ms
        return {"closed": len(closed), "closed_pnl": sum(leg.pnl_abs or 0.0 for leg in closed)}

    def stop_losing_pairs(
        self, prices: Mapping[tuple[str, str, str], float], as_of: int,
    ) -> int:
        """Stop groups at the close, relative to their opening spot notional."""
        threshold = self._settings.risk.group_stop_fraction
        if threshold is None:
            return 0
        groups: dict[str, list[PaperPosition]] = {}
        for leg in self._tracker.positions:
            if leg.is_open and leg.leg_group is not None:
                groups.setdefault(leg.leg_group, []).append(leg)
        stopped = 0
        for group, legs in groups.items():
            spot = next(leg for leg in legs if leg.market == "spot")
            limit = threshold * spot.size * spot.entry_price
            pnl = sum(
                leg.unrealized_pnl_abs(prices[leg.price_key]) + leg.funding_abs - leg.entry_fee_abs
                for leg in legs
            )
            if -pnl >= limit or isclose(-pnl, limit, rel_tol=1e-12, abs_tol=1e-12):
                self.close_pair(
                    group, {leg.market: prices[leg.price_key] for leg in legs},
                    closed_at_ms=as_of, reason="group_stop",
                )
                stopped += 1
        return stopped

    def pair_account(
        self, prices: Mapping[tuple[str, str, str], float],
        margin: Mapping[str, tuple[float, float]],
    ) -> PairAccountState:
        """Mark K1 at the supplied prices, including intrabar extremes if supplied."""
        cash = self._tracker.quote_balance
        equity = collateral = cash
        maintenance = gross = net = 0.0
        for leg in self._tracker.positions:
            if not leg.is_open:
                continue
            mark = prices[leg.price_key]
            collateral_ratio, maintenance_rate = margin[leg.symbol]
            notional = leg.size * mark
            gross += notional
            net += notional if leg.side == Side.LONG else -notional
            if leg.market == "spot":
                equity += notional
                collateral += notional * collateral_ratio
            else:
                pnl = leg.unrealized_pnl_abs(mark)
                equity += pnl
                collateral += pnl
                maintenance += notional * maintenance_rate
        return PairAccountState(cash, equity, collateral, maintenance, gross, net)

    def _market_exit(self, position: PaperPosition, mark: float) -> CostResult:
        """Price the offsetting order once for live inventory or an actual exit."""
        side = Side.SHORT if position.side == Side.LONG else Side.LONG
        return self._costs.calculate(position.size, mark, side, is_maker=False, spread_pct=0.0)

    def liquidation_cost(self, position: PaperPosition, mark: float) -> float:
        if position.leg_group is not None:
            exit_price, fee = pair_exit_cost(position, mark)
            return abs(mark - exit_price) * position.size + fee
        fill = self._market_exit(position, mark)
        return fill.slippage_abs + fill.fee_abs

    def handle_selected(self, report, *, current_prices: dict | None = None):
        """Compatibility stub for candidate-mode interface (not used in portfolio mode)."""
        pass

    def handle_rejected_many(self, reports: list) -> None:
        """Compatibility stub for candidate-mode interface (not used in portfolio mode)."""
        pass

    def open_position(
        self,
        intent: PositionIntent,
        *,
        entry_price: float,
        atr_pct: float,
        spread_pct: float = 0.0,
        timestamp_ms: int,
    ) -> PortfolioExecutionResult:
        """Open one simulated position for an accepted intent (DB first).

        Supports post-only entry: if configured, places a post-only limit order
        instead of immediate market execution.
        """
        if not isinstance(intent, PositionIntent):
            raise ValueError("intent must be a PositionIntent")
        if entry_price <= 0:
            return PortfolioExecutionResult(False, "invalid entry price", intent.symbol)
        if atr_pct <= 0:
            atr_pct = self._settings.risk.max_stop_distance_pct

        if self._emergency_halt:
            return PortfolioExecutionResult(
                False, "emergency drawdown halt active - no new positions", intent.symbol
            )

        open_positions = [p for p in self._tracker.positions if p.is_open]
        if len(open_positions) >= self._settings.risk.max_open_positions:
            return PortfolioExecutionResult(
                False,
                f"max positions reached ({len(open_positions)} >= "
                f"{self._settings.risk.max_open_positions})",
                intent.symbol,
            )

        tf = intent.timeframe or "1h"
        if self._repos.positions.open_exists(intent.symbol, timeframe=tf):
            return PortfolioExecutionResult(
                False, f"position already open for {intent.symbol} {tf}", intent.symbol
            )

        # R0.4: Fail closed for symbols without instrument specs, and before an
        # instrument's launch: a spec is today's, the tick may be years earlier
        if self._instrument_cache is not None and not self._instrument_cache.is_tradable_linear_perpetual(
            intent.symbol, at_ms=timestamp_ms,
        ):
            self._rejected_intents.append(intent)
            return PortfolioExecutionResult(
                False, f"symbol {intent.symbol} not tradable or missing instrument spec", intent.symbol
            )

        # Post-only entry: place limit order at entry_price, track for future fill
        if self._post_only_entry:
            key = f"{intent.symbol}:{tf}"
            self._pending_post_only_entries[key] = {
                'intent': intent,
                'limit_price': entry_price,
                'side': intent.side,
                'size': None,  # Will be calculated on fill
                'atr_pct': atr_pct,
                'spread_pct': spread_pct,
                'timestamp_ms': timestamp_ms,
            }
            logger.info(
                "portfolio: placed post-only %s %s %s limit=%.4f",
                intent.side.value, intent.symbol, tf, entry_price
            )
            return PortfolioExecutionResult(
                True,
                f"placed post-only {intent.side.value} {intent.symbol} {tf} limit={entry_price:.4f}",
                intent.symbol,
            )

        # Immediate market execution (legacy path)
        costs = self._costs.calculate(
            1.0, entry_price, intent.side, is_maker=False, spread_pct=spread_pct
        )
        entry = costs.adjusted_price

        equity = self._tracker.current_equity
        size = intent.target_weight * equity / entry
        if size <= 0:
            return PortfolioExecutionResult(False, "invalid size", intent.symbol)

        # R0.4: Round quantity DOWN to qtyStep
        if self._instrument_cache is not None:
            size = self._instrument_cache.round_qty_down(intent.symbol, size)
            if size <= 0:
                self._rejected_intents.append(intent)
                return PortfolioExecutionResult(
                    False, f"qty rounded to zero by qtyStep for {intent.symbol}", intent.symbol
                )

            # Check minNotionalValue
            if not self._instrument_cache.check_min_notional(intent.symbol, size, entry):
                self._rejected_intents.append(intent)
                return PortfolioExecutionResult(
                    False,
                    f"notional {size * entry:.2f} below minNotionalValue for {intent.symbol}",
                    intent.symbol,
                )

        tp_multiple = _resolve_tf_tp(self._take_profit_risk_multiple, tf)
        levels = self._sltp.calculate(entry, intent.side, atr_pct, reward_risk_ratio=tp_multiple)
        entry_fee_abs = self._costs.calculate(
            size, entry_price, intent.side, is_maker=False, spread_pct=spread_pct
        ).fee_abs

        position_id = self._repos.positions.insert(
            symbol=intent.symbol,
            timeframe=tf,
            side=intent.side,
            size=size,
            entry_price=entry,
            stop=levels.stop_loss,
            take=levels.take_profit,
            mode=Mode.PAPER,
            opened_at_ms=timestamp_ms,
            status=TradeStatus.OPEN,
        )
        self._repos.trades.insert(
            position_id=position_id,
            symbol=intent.symbol,
            side=intent.side,
            order_type=OrderType.MARKET,
            size=size,
            price=entry,
            mode=Mode.PAPER,
        )

        position = PaperPosition(
            symbol=intent.symbol,
            timeframe=tf,
            side=intent.side,
            size=size,
            entry_price=entry,
            stop_loss=levels.stop_loss,
            take_profit=levels.take_profit,
            entry_time=datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC),
            entry_fee_abs=entry_fee_abs,
            position_id=position_id,
        )
        self._tracker.add_position(position)

        logger.info(
            "portfolio: opened %s %s %s entry=%.4f size=%.6f weight=%.4f fee=%.4f",
            intent.side.value, intent.symbol, tf, entry, size, intent.target_weight,
            entry_fee_abs,
        )
        return PortfolioExecutionResult(
            True,
            f"opened {intent.side.value} {intent.symbol} {tf}",
            intent.symbol,
            size=size,
            entry_price=entry,
        )

    @property
    def open_positions(self) -> tuple[Position, ...]:
        """Открытая книга как ``core.types.Position`` — для ``PortfolioState``.

        ``MeanReversionStrategy`` читает ``PortfolioState.positions``: по ним она
        решает, держать ли инкумбента, сработала ли реверсия (|z| <= exit_threshold)
        и не пора ли выйти по time-stop (``opened_at`` против ``max_holding_bars``).
        Ни бэктестер, ни живой оркестратор эти позиции не передавали, поэтому
        стратегия на каждом тике видела пустую книгу: выходы ``reversion`` и
        ``time_stop`` не могли сработать ни разу, удержание инкумбентов не
        работало, и состав набирался заново на каждом ребалансе.
        """
        return tuple(
            Position(
                symbol=paper_pos.symbol,
                timeframe=paper_pos.timeframe,
                side=paper_pos.side,
                size=paper_pos.size,
                entry_price=paper_pos.entry_price,
                stop=paper_pos.stop_loss,
                take=paper_pos.take_profit,
                opened_at=paper_pos.entry_time,
                status=paper_pos.status,
                market=paper_pos.market,
                leg_group=paper_pos.leg_group,
            )
            for paper_pos in self._tracker.positions
            if paper_pos.is_open
        )

    @property
    def pending_post_only(self) -> tuple[tuple[str, str], ...]:
        """(symbol, timeframe) pairs that still have an unfilled post-only order.

        The backtester needs this to know which bars to feed back in, without
        reaching into the executor's private pending dicts.
        """
        keys = set(self._pending_post_only_entries) | set(
            getattr(self, "_pending_post_only_exits", {})
        )
        return tuple(
            (sym, tf) for sym, _, tf in (k.partition(":") for k in sorted(keys))
        )

    def process_post_only_entries(
        self,
        symbol: str,
        timeframe: str,
        low: float,
        high: float,
        timestamp_ms: int,
    ) -> list[PortfolioExecutionResult]:
        """Check and fill pending post-only entry orders.

        Fill logic: for LONG, fill if bar's low <= limit_price.
        For SHORT, fill if bar's high >= limit_price.
        Timeout: cancel if not filled within post_only_entry_timeout_hours.
        """
        results = []
        key = f"{symbol}:{timeframe}"
        pending = self._pending_post_only_entries.get(key)
        if not pending:
            return results

        # Halt обязан блокировать и исполнение уже размещённых заявок, а не
        # только новые вызовы open_position. Иначе заявка, висевшая с прошлого
        # бара, открывает позицию ПОСЛЕ объявления аварийной остановки:
        # _process_post_only в цикле бэктестера стоит до гейта
        # `if not self._emergency_halt_triggered`.
        if self._emergency_halt:
            logger.info(
                "portfolio: cancelled post-only %s %s %s — emergency halt active",
                pending['side'].value, symbol, timeframe,
            )
            del self._pending_post_only_entries[key]
            return results

        intent = pending['intent']
        limit_price = pending['limit_price']
        side = pending['side']
        # Время размещения заявки. Раньше оно записывалось в timestamp_ms и
        # затирало параметр функции, из-за чего проверка таймаута сравнивала
        # число с самим собой и не срабатывала никогда.
        order_timestamp_ms = pending['timestamp_ms']

        # Check timeout
        timeout_ms = self._post_only_entry_timeout_hours * 3600 * 1000
        if timestamp_ms - order_timestamp_ms > timeout_ms:
            # Timeout - cancel post-only order
            logger.info(
                "portfolio: cancelled post-only %s %s %s (timeout)",
                side.value, symbol, timeframe
            )
            del self._pending_post_only_entries[key]
            return results

        # Check fill condition
        filled = side == Side.LONG and low <= limit_price or side == Side.SHORT and high >= limit_price

        if not filled:
            return results

        # open_position() выходит для post-only до проверки лимита позиций,
        # поэтому к моменту фактического исполнения книга может быть уже полна —
        # проверяем ещё раз здесь, иначе post-only обходит max_open_positions.
        open_positions = [p for p in self._tracker.positions if p.is_open]
        if len(open_positions) >= self._settings.risk.max_open_positions:
            logger.info(
                "portfolio: cancelled post-only %s %s %s — max positions reached (%d >= %d)",
                side.value, symbol, timeframe,
                len(open_positions), self._settings.risk.max_open_positions,
            )
            del self._pending_post_only_entries[key]
            return results

        # Fill the order - execute at limit price (maker)
        logger.info(
            "portfolio: filled post-only %s %s %s limit=%.4f",
            side.value, symbol, timeframe, limit_price
        )

        # Remove from pending
        del self._pending_post_only_entries[key]

        # Execute with maker fees (post-only filled)
        costs = self._costs.calculate(
            1.0, limit_price, side, is_maker=True, spread_pct=pending['spread_pct']
        )
        entry = costs.adjusted_price

        equity = self._tracker.current_equity
        size = pending['intent'].target_weight * equity / entry
        if size <= 0:
            return results

        # R0.4: Round quantity DOWN to qtyStep
        if self._instrument_cache is not None:
            size = self._instrument_cache.round_qty_down(symbol, size)
            if size <= 0:
                return results

            if not self._instrument_cache.check_min_notional(symbol, size, entry):
                return results

        intent = pending['intent']
        atr_pct = pending['atr_pct']
        tf = timeframe

        tp_multiple = _resolve_tf_tp(self._take_profit_risk_multiple, tf)
        levels = self._sltp.calculate(entry, side, atr_pct, reward_risk_ratio=tp_multiple)
        entry_fee_abs = self._costs.calculate(
            size, entry, side, is_maker=True, spread_pct=0.0
        ).fee_abs

        position_id = self._repos.positions.insert(
            symbol=symbol,
            timeframe=tf,
            side=side,
            size=size,
            entry_price=entry,
            stop=levels.stop_loss,
            take=levels.take_profit,
            mode=Mode.PAPER,
            opened_at_ms=timestamp_ms,
            status=TradeStatus.OPEN,
        )
        self._repos.trades.insert(
            position_id=position_id,
            symbol=symbol,
            side=side,
            order_type=OrderType.LIMIT,
            size=size,
            price=entry,
            mode=Mode.PAPER,
        )

        position = PaperPosition(
            symbol=symbol,
            timeframe=tf,
            side=side,
            size=size,
            entry_price=entry,
            stop_loss=levels.stop_loss,
            take_profit=levels.take_profit,
            entry_time=datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC),
            entry_fee_abs=entry_fee_abs,
            position_id=position_id,
        )
        self._tracker.add_position(position)

        logger.info(
            "portfolio: filled post-only %s %s %s entry=%.4f size=%.6f weight=%.4f fee=%.4f",
            side.value, symbol, tf, entry, size, intent.target_weight,
            entry_fee_abs,
        )
        results.append(PortfolioExecutionResult(
            True,
            f"filled post-only {side.value} {symbol} {tf}",
            symbol,
            size=size,
            entry_price=entry,
        ))
        return results

    def check_positions_range(
        self,
        symbol: str,
        timeframe: str,
        low: float,
        high: float,
        *,
        open_price: float | None = None,
        conflict_resolution: str = "pessimistic",
        bar_timestamp_ms: int | None = None,
    ) -> dict[str, Any]:
        """Close open positions whose SL/TP lies inside an OHLC bar's range.

        Не применяется к стратегиям, которые не регистрируют SL/TP как способ
        выхода (см. ``_sltp_exits_enabled``).
        """
        stats: dict[str, Any] = {
            "closed_by_sl": 0,
            "closed_by_tp": 0,
            "closed_by_sl_pnl": 0.0,
            "closed_by_tp_pnl": 0.0,
        }
        if not self._sltp_exits_enabled:
            return stats

        for paper_pos in list(self._tracker.positions):
            if not paper_pos.is_open or paper_pos.leg_group is not None:
                continue
            if paper_pos.symbol != symbol or paper_pos.timeframe != timeframe:
                continue

            in_range_sl = low <= paper_pos.stop_loss <= high
            in_range_tp = low <= paper_pos.take_profit <= high
            if not in_range_sl and not in_range_tp:
                continue

            if in_range_sl and in_range_tp:
                if conflict_resolution == "open_proximity" and open_price is not None:
                    dist_sl = abs(paper_pos.stop_loss - open_price)
                    dist_tp = abs(paper_pos.take_profit - open_price)
                    if dist_tp < dist_sl:
                        in_range_sl = False
                    else:
                        in_range_tp = False
                else:
                    in_range_tp = False

            if in_range_sl:
                exit_price, closed_by = paper_pos.stop_loss, "stop_loss"
            elif in_range_tp:
                exit_price, closed_by = paper_pos.take_profit, "take_profit"
            else:
                continue

            fill = self._market_exit(paper_pos, exit_price)
            exit_price, exit_fee_abs = fill.adjusted_price, fill.fee_abs

            self._tracker.close_position(
                paper_pos, exit_price, closed_by=closed_by, exit_fee_abs=exit_fee_abs
            )

            for db_pos in self._repos.positions.list_open():
                if (
                    db_pos.symbol == symbol
                    and db_pos.timeframe == timeframe
                    and db_pos.side == paper_pos.side
                ):
                    self._repos.positions.close(
                        position_id=db_pos.id,
                        exit_price=exit_price,
                        pnl_pct=paper_pos.pnl_pct or 0.0,
                        closed_by=closed_by,
                        closed_at_ms=bar_timestamp_ms,
                    )
                    break

            pnl = paper_pos.pnl_abs or 0.0
            if closed_by == "stop_loss":
                stats["closed_by_sl"] += 1
                stats["closed_by_sl_pnl"] += pnl
            else:
                stats["closed_by_tp"] += 1
                stats["closed_by_tp_pnl"] += pnl

        return stats

    def close_position_for_symbol(
        self,
        symbol: str,
        timeframe: str,
        *,
        reason: str = "rebalance",
        exit_price: float | None = None,
        closed_at_ms: int | None = None,
    ) -> dict[str, Any]:
        """Close the single open position for (symbol, timeframe).

        Used by the portfolio backtester on rebalance ticks to drop
        positions that are no longer part of the target book.  Mirrors
        ``close_all_positions`` (DB first, fees charged) for one position.

        If post_only_exit is configured, places a post-only limit order
        at the current price (or provided exit_price) instead of immediate
        market execution.
        """
        stats: dict[str, Any] = {"closed": 0, "closed_pnl": 0.0}
        paper_pos = next(
            (
                p for p in self._tracker.positions
                if p.is_open and p.leg_group is None and p.symbol == symbol and p.timeframe == timeframe
            ),
            None,
        )
        if paper_pos is None:
            return stats

        # Post-only exit: place limit order instead of immediate market execution
        if self._post_only_exit:
            key = f"{symbol}:{timeframe}"
            limit_price = exit_price if exit_price is not None and exit_price > 0 else paper_pos.entry_price
            self._pending_post_only_exits = getattr(self, '_pending_post_only_exits', {})
            self._pending_post_only_exits[key] = {
                'paper_pos': paper_pos,
                'limit_price': limit_price,
                'side': paper_pos.side,
                'reason': reason,
                'timestamp_ms': closed_at_ms or 0,
            }
            logger.info(
                "portfolio: placed post-only exit %s %s %s limit=%.4f reason=%s",
                paper_pos.side.value, symbol, timeframe, limit_price, reason
            )
            return stats

        exit_price = exit_price if exit_price is not None and exit_price > 0 else paper_pos.entry_price

        fill = self._market_exit(paper_pos, exit_price)
        exit_price, exit_fee_abs = fill.adjusted_price, fill.fee_abs
        self._tracker.close_position(
            paper_pos, exit_price, closed_by=reason, exit_fee_abs=exit_fee_abs
        )

        for db_pos in self._repos.positions.list_open():
            if (
                db_pos.symbol == symbol
                and db_pos.timeframe == timeframe
                and db_pos.side == paper_pos.side
            ):
                self._repos.positions.close(
                    position_id=db_pos.id,
                    exit_price=exit_price,
                    pnl_pct=paper_pos.pnl_pct or 0.0,
                    closed_by=reason,
                    closed_at_ms=closed_at_ms,
                )
                break

        stats["closed"] = 1
        stats["closed_pnl"] = paper_pos.pnl_abs or 0.0
        return stats

    def process_post_only_exits(
        self,
        symbol: str,
        timeframe: str,
        low: float,
        high: float,
        timestamp_ms: int,
        *,
        close: float,
    ) -> list[PortfolioExecutionResult]:
        """Check and fill pending post-only exit orders.

        Fill logic: for LONG, fill if bar's high >= limit_price.
        For SHORT, fill if bar's low <= limit_price.
        Timeout: fall back to a market exit at ``close`` (the bar's close), which
        is why the caller must supply it — closing at the entry price instead
        would force every timed-out trade to report exactly zero gross PnL.
        """
        results = []
        key = f"{symbol}:{timeframe}"
        pending_exits = getattr(self, '_pending_post_only_exits', {})
        pending = pending_exits.get(key)
        if not pending:
            return results

        paper_pos = pending['paper_pos']
        limit_price = pending['limit_price']
        side = pending['side']
        reason = pending['reason']
        order_timestamp_ms = pending['timestamp_ms']

        # Check timeout
        timeout_ms = self._post_only_exit_timeout_hours * 3600 * 1000
        if timestamp_ms - order_timestamp_ms > timeout_ms:
            # Timeout - fallback to market execution
            logger.info(
                "portfolio: post-only exit %s %s %s timeout, fallback to market",
                side.value, symbol, timeframe
            )
            del pending_exits[key]
            # Execute fallback at market price (taker). Рыночный выход исполняется
            # по цене бара, на котором обнаружен таймаут, а не по цене входа.
            fill = self._market_exit(paper_pos, close)
            close, fallback_fee_abs = fill.adjusted_price, fill.fee_abs
            self._tracker.close_position(
                paper_pos, close, closed_by="timeout_fallback", exit_fee_abs=fallback_fee_abs
            )
            for db_pos in self._repos.positions.list_open():
                if (
                    db_pos.symbol == symbol
                    and db_pos.timeframe == timeframe
                    and db_pos.side == paper_pos.side
                ):
                    self._repos.positions.close(
                        position_id=db_pos.id,
                        exit_price=close,
                        pnl_pct=paper_pos.pnl_pct or 0.0,
                        closed_by="timeout_fallback",
                        closed_at_ms=timestamp_ms,
                    )
                    break
            return [PortfolioExecutionResult(
                True,
                f"filled post-only exit {side.value} {symbol} {timeframe} (timeout fallback)",
                symbol,
                size=paper_pos.size,
                entry_price=close,
            )]

        # Check fill condition
        filled = side == Side.LONG and high >= limit_price or side == Side.SHORT and low <= limit_price

        if not filled:
            return results

        # Fill the order - execute at limit price (maker)
        logger.info(
            "portfolio: filled post-only exit %s %s %s limit=%.4f",
            side.value, symbol, timeframe, limit_price
        )

        # Remove from pending
        del pending_exits[key]

        # Execute with maker fees (post-only filled)
        exit_fee_abs = self._costs.calculate(
            paper_pos.size, limit_price, side, is_maker=True, spread_pct=0.0
        ).fee_abs
        self._tracker.close_position(
            paper_pos, limit_price, closed_by=reason, exit_fee_abs=exit_fee_abs
        )

        for db_pos in self._repos.positions.list_open():
            if (
                db_pos.symbol == symbol
                and db_pos.timeframe == timeframe
                and db_pos.side == paper_pos.side
            ):
                self._repos.positions.close(
                    position_id=db_pos.id,
                    exit_price=limit_price,
                    pnl_pct=paper_pos.pnl_pct or 0.0,
                    closed_by=reason,
                    closed_at_ms=timestamp_ms,
                )
                break

        logger.info(
            "portfolio: filled post-only exit %s %s %s exit=%.4f pnl=%.2f",
            side.value, symbol, timeframe, limit_price, paper_pos.pnl_abs or 0.0
        )
        result = PortfolioExecutionResult(
            True,
            f"filled post-only exit {side.value} {symbol} {timeframe}",
            symbol,
            size=paper_pos.size,
            entry_price=limit_price,
        )
        results.append(result)
        return results

    def close_all_positions(
        self,
        reason: str,
        current_prices: dict[str, dict[str, float]] | None = None,
        closed_at_ms: int | None = None,
        *,
        market_prices: Mapping[tuple[str, str, str], float] | None = None,
    ) -> dict[str, Any]:
        """Emergency-close every open position.

        Снимает и висящие post-only заявки: вход после аварийного закрытия
        недопустим, а выход держит ссылку на уже закрытую позицию и на
        следующем баре упал бы с "Position is already closed".
        """
        cancelled = len(self._pending_post_only_entries) + len(
            getattr(self, "_pending_post_only_exits", {})
        )
        if cancelled:
            logger.info("portfolio: cancelled %d pending post-only order(s) on %s", cancelled, reason)
        self._pending_post_only_entries.clear()
        if hasattr(self, "_pending_post_only_exits"):
            self._pending_post_only_exits.clear()
        stats: dict[str, Any] = {"closed": 0, "closed_pnl": 0.0}

        groups: dict[str, dict[str, float]] = {}
        for leg in self._tracker.positions:
            if leg.is_open and leg.leg_group is not None:
                if market_prices is None or leg.price_key not in market_prices or closed_at_ms is None:
                    raise ValueError(f"missing price or timestamp for pair {leg.leg_group}")
                groups.setdefault(leg.leg_group, {})[leg.market] = market_prices[leg.price_key]
        for group, prices in groups.items():
            assert closed_at_ms is not None
            result = self.close_pair(group, prices, closed_at_ms=closed_at_ms, reason=reason)
            stats["closed"] += result["closed"]
            stats["closed_pnl"] += result["closed_pnl"]

        for paper_pos in list(self._tracker.positions):
            if not paper_pos.is_open:
                continue
            exit_price = paper_pos.entry_price
            if current_prices:
                exit_price = current_prices.get(paper_pos.symbol, {}).get(paper_pos.timeframe)
            if exit_price is None or exit_price <= 0:
                exit_price = paper_pos.entry_price

            fill = self._market_exit(paper_pos, exit_price)
            exit_price, exit_fee_abs = fill.adjusted_price, fill.fee_abs

            self._tracker.close_position(
                paper_pos, exit_price, closed_by=reason, exit_fee_abs=exit_fee_abs
            )

            for db_pos in self._repos.positions.list_open():
                if (
                    db_pos.symbol == paper_pos.symbol
                    and db_pos.timeframe == paper_pos.timeframe
                    and db_pos.side == paper_pos.side
                ):
                    self._repos.positions.close(
                        position_id=db_pos.id,
                        exit_price=exit_price,
                        pnl_pct=paper_pos.pnl_pct or 0.0,
                        closed_by=reason,
                        closed_at_ms=closed_at_ms,
                    )
                    break

            pnl = paper_pos.pnl_abs or 0.0
            stats["closed"] += 1
            stats["closed_pnl"] += pnl
            logger.warning(
                "portfolio: EMERGENCY CLOSE %s %s @ %.4f by %s pnl=%.2f",
                paper_pos.symbol, paper_pos.timeframe, exit_price, reason, pnl,
            )

        return stats

    def accrue_funding(
        self,
        funding_source: HistoricalFundingSource,
        bar_timestamp_ms: int,
        price_at: PriceAt,
    ) -> dict[str, Any]:
        """Credit open positions with every funding settlement up to the bar.

        The rule is ``simulation.funding_accrual.credit_funding``: each settlement
        once per position, notional ``quantity × price at the settlement``.
        Every credit is journaled in ``funding_payments`` as the payment the
        position made — positive paid, negative received, the table's sign since
        v6 — so the journal sums to minus the funding inside equity. The table
        allows one row per position and settlement (schema v11), so a repeated
        credit fails loudly.

        Args:
            funding_source: HistoricalFundingSource with loaded funding events
            bar_timestamp_ms: Current bar close timestamp (ms epoch)
            price_at: Price of (symbol, timeframe) at a settlement time, used
                when an event has no mark price.

        Returns:
            Dict with funding stats per symbol and total; amounts as received.
        """
        # Checked before any credit: a position credited in memory but missing
        # from the journal would make the two disagree without a trace.
        for position in self._tracker.positions:
            if position.is_open and position.market == "linear" and position.position_id is None:
                raise ValueError(
                    f"open position {position.symbol} {position.timeframe} has no row in positions"
                )
        credits = credit_funding(
            (p for p in self._tracker.positions if p.leg_group is None),
            funding_source, bar_timestamp_ms, self._costs, price_at,
        )
        credits += credit_funding(
            (p for p in self._tracker.positions if p.leg_group is not None),
            funding_source, bar_timestamp_ms, PAIR_FUNDING_COSTS, price_at,
        )
        stats: dict[str, Any] = {
            "accrued_count": len(credits),
            "total_funding": sum(credit.amount for credit in credits),
            "by_symbol": {},
        }
        for credit in credits:
            position = credit.position
            stats["by_symbol"][position.symbol] = (
                stats["by_symbol"].get(position.symbol, 0.0) + credit.amount
            )
            self._repos.db.conn.execute(
                "INSERT INTO funding_payments (position_id, funding_time_ms, amount) VALUES (?, ?, ?)",
                (position.position_id, credit.event.funding_time_ms, -credit.amount),
            )
        if credits:
            self._repos.db.conn.commit()
        return stats


__all__ = ["PortfolioExecutionResult", "PortfolioExecutor"]
