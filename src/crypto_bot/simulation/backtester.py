"""Replay-based backtester.

Walks historical candle data bar-by-bar through the *same* decision pipeline
that the live orchestrator uses — no copied logic, no shortcuts.

Supports multi-symbol multi-timeframe backtesting with a unified clock that
ticks on *every* bar close across *all* configured timeframes — the same
shared-capital regime as the live SignalExecutor.

Two decision layers run through the SAME replay loop, selected with the
``strategy_mode`` argument::

    Backtester
        ├── candidate  (default) — DecisionPipeline + SignalExecutor
        └── portfolio  — PortfolioDecisionPipeline + risk engine + PortfolioExecutor

Usage (from CLI)::

    crypto-bot backtest BTC/USDT 1h --start 2025-01-01 --end 2025-02-01
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite, ulp

from ..config.env import Config
from ..config.schemas import RegimeConfig
from ..core.enums import Mode, Side, Signal, StrategyType
from ..core.logging_setup import get_logger
from ..core.policy import timeframe_to_seconds
from ..core.types import Candle, DecisionRecord, FeatureSet
from ..data.funding import FundingRepository, HistoricalFundingSource
from ..data.instruments import InstrumentCache, build_instrument_cache
from ..features.batch import aligned_correlation, closes_by_timestamp
from ..features.builder import FeatureBuilder, builder_from_settings
from ..features.context import SymbolMarketContext
from ..pipeline.factory import (
    build_decision_pipeline,
    build_portfolio_decision_pipeline,
    build_portfolio_risk_engine,
    build_portfolio_strategy,
    build_strategy_manager,
    get_active_strategy,
    resolve_rebalance_hours,
)
from ..portfolio import (
    CrossSectionalFeatureSnapshot,
    MarketSnapshot,
    PortfolioRiskEngine,
    PortfolioRiskLimits,
    PortfolioRiskReport,
    PortfolioState,
    UniverseSnapshot,
    VolatilitySizingParams,
)
from ..simulation.executor import SignalExecutor
from ..simulation.pnl import PnLSummary, PnLTracker
from ..simulation.portfolio_executor import PortfolioExecutionResult, PortfolioExecutor
from ..storage.db import Database, Repositories
from ..strategy.base import PortfolioStrategy
from ..strategy.cash_and_carry import CASH_AND_CARRY_V0_STRATEGY_NAME, CashAndCarryStrategy
from .historical_source import HistoricalCandleSource

logger = get_logger(__name__)


@dataclass(slots=True)
class BacktestManifest:
    """Provenance metadata emitted alongside every backtest run."""

    symbols: list[str]
    timeframes: list[str]
    start_ms: int
    end_ms: int
    conflict_resolution: str
    strategy_mode: str = StrategyType.CANDIDATE.value
    intrabar_note: str = "Intrabar SL/TP resolution: pessimistic (default: SL wins on conflict)"


class Backtester:
    """Replay backtester — drives the decision pipeline over historical data.

    Supports multiple symbols and timeframes simultaneously, with real
    cross-asset correlation features for BTC and ETH.

    Design principle: every component (``FeatureBuilder``, decision pipeline,
    executor) is the *exact same instance* used in the live loop.  The only
    difference is the data source and the clock.  ``strategy_mode`` selects
    which decision layer is replayed; the loop, clock, SL/TP resolution and
    equity recording are shared between both modes.
    """

    # Funding history loaded before the window: the longest signal window over
    # settlements in this project, 168 h (21 settlements at an 8 h interval).
    FUNDING_LOOKBACK_MS = 168 * 3_600_000

    def __init__(
        self,
        config: Config,
        symbols: str | list[str],
        timeframes: str | list[str],
        start_ms: int,
        end_ms: int,
        *,
        conflict_resolution: str = "pessimistic",
        db: Database | None = None,
        source: HistoricalCandleSource | None = None,
        last_trade_time: dict[str, datetime] | None = None,
        market_map: dict[str, SymbolMarketContext] | None = None,
        strategy_mode: StrategyType | str = StrategyType.CANDIDATE,
        portfolio_limits: PortfolioRiskLimits | None = None,
        regime_config: RegimeConfig | None = None,
        funding_source: HistoricalFundingSource | None = None,
        instrument_cache: InstrumentCache | None = None,
    ) -> None:
        self._config = config
        self._symbols = [symbols] if isinstance(symbols, str) else symbols
        self._timeframes = [timeframes] if isinstance(timeframes, str) else timeframes
        self._start_ms = start_ms
        self._end_ms = end_ms
        self._conflict = conflict_resolution
        self._market_map = market_map or {}
        try:
            self._mode = StrategyType(strategy_mode)
        except ValueError as exc:
            raise ValueError(
                f"strategy_mode must be {StrategyType.CANDIDATE.value!r} or "
                f"{StrategyType.PORTFOLIO.value!r}, got {strategy_mode!r}"
            ) from exc
        self._manifest = BacktestManifest(
            symbols=self._symbols,
            timeframes=self._timeframes,
            start_ms=start_ms,
            end_ms=end_ms,
            conflict_resolution=conflict_resolution,
            strategy_mode=self._mode.value,
            intrabar_note=(
                "Intrabar SL/TP resolution: pessimistic"
                if conflict_resolution == "pessimistic"
                else f"Intrabar SL/TP resolution: open_proximity ({conflict_resolution})"
            ),
        )

        # Emergency drawdown halt flag (sticky - once triggered, never re-triggers)
        self._emergency_halt_triggered = False
        self.min_margin_buffer: float | None = None
        self.min_quote_balance: float | None = None
        self.group_stop_count = 0
        self._pair_margin = {
            symbol: (rates.collateral_ratio, rates.maintenance_margin)
            for symbol, rates in config.settings.risk.pair_margin.items()
        }

        settings = config.settings
        self._carry_strategy: CashAndCarryStrategy | None = None
        if (
            self._mode == StrategyType.PORTFOLIO
            and settings.portfolio.strategy_name == CASH_AND_CARRY_V0_STRATEGY_NAME
        ):
            if not self._pair_margin or self._timeframes != [CashAndCarryStrategy.timeframe]:
                raise ValueError("cash-and-carry requires pair margin settings and 1h candles")
            if instrument_cache is None or instrument_cache.snapshot_sha256 is None:
                raise ValueError("cash-and-carry requires an instrument snapshot")
        quote = settings.universe.quote.upper()

        # Build the full symbol set: test symbols + reference assets for correlations
        self._all_symbols = list(self._symbols)
        btc_sym = f"BTC/{quote}"
        eth_sym = f"ETH/{quote}"
        for ref_sym in [btc_sym, eth_sym]:
            if ref_sym not in self._all_symbols:
                self._all_symbols.append(ref_sym)
        self._btc_sym = btc_sym
        self._eth_sym = eth_sym
        self._quote = quote

        if db is None:
            raise ValueError(
                "Backtester requires an explicit db= argument. "
                "Refusing to silently fall back to settings.storage.db_path "
                "(the live bot's database). Pass e.g. "
                "db=Database(tmp_path / 'backtest_run.db')."
            )
        self._db = db
        self._repos = Repositories(self._db)
        self._builder: FeatureBuilder = builder_from_settings(settings)
        self._source = source or HistoricalCandleSource(self._repos.candles)
        # Фандинг — из переданного источника, как свечи из source: walk-forward
        # строит его по БД данных. Без источника — БД прогона. Раньше вариант был
        # один, БД прогона, а walk-forward создаёт её пустой: в окнах не было ни
        # одного события фандинга (F0).
        self._funding_given = funding_source is not None
        self._funding_source = (
            funding_source
            if funding_source is not None
            else HistoricalFundingSource(FundingRepository(self._db))
        )
        # R0.4: Instrument cache for qty rounding, minNotional and launch checks.
        # A research run passes a snapshot (InstrumentCache.from_snapshot); without
        # one the live 24-hour cache is built on run, and the admitted universe
        # depends on the day of the run (backlog item 3).
        self._instrument_cache: InstrumentCache | None = instrument_cache
        # R4: Regime config for portfolio fusion
        self._regime_config = regime_config

        if self._mode == StrategyType.CANDIDATE:
            self._pipeline = build_decision_pipeline(settings, last_trade_time=last_trade_time)
            self._strategy_mgr = build_strategy_manager(settings, strategy_name="per_timeframe")
            self._strategy = get_active_strategy(self._strategy_mgr)
            self._executor = SignalExecutor(
                config, self._repos, PnLTracker(),
            )
        else:
            self._portfolio_pipeline = build_portfolio_decision_pipeline(settings, regime_config=regime_config)
            self._portfolio_strategy = build_portfolio_strategy(settings)
            if isinstance(self._portfolio_strategy, CashAndCarryStrategy):
                self._carry_strategy = self._portfolio_strategy
            self._risk_engine: PortfolioRiskEngine = (
                build_portfolio_risk_engine(settings)
                if portfolio_limits is None
                else PortfolioRiskEngine(portfolio_limits)
            )
            self._volatility_sizing = (
                VolatilitySizingParams() if settings.portfolio.volatility_sizing else None
            )
            # Instrument cache will be set in run_async before use
            self._executor = PortfolioExecutor(
                config, self._repos, PnLTracker(), instrument_cache=instrument_cache,
            )
            # Market-snapshot strategies (e.g. cross_sectional_momentum_v0)
            # evaluate closed bars via ``evaluate_market`` and rebalance on a
            # cadence; feature strategies keep the tick-by-tick evaluation.
            self._market_strategy = (
                type(self._portfolio_strategy).evaluate_market
                is not PortfolioStrategy.evaluate_market
            )
            csm = getattr(settings.portfolio, "csm", None)
            self._rebalance_ms = (
                resolve_rebalance_hours(settings) * 3_600_000
                if self._market_strategy
                else 0
            )
            self._last_rebalance_ms: int | None = None

            # Validate timeframe consistency for market-snapshot strategies
            if self._market_strategy and csm is not None and csm.timeframe not in self._timeframes:
                raise ValueError(
                    f"csm.timeframe ({csm.timeframe!r}) must be one of the "
                    f"backtest timeframes {self._timeframes!r}"
                )

    @property
    def strategy_mode(self) -> StrategyType:
        """The decision layer this backtest replays."""
        return self._mode

    def _build_unified_clock(
        self,
        reference_symbol: str,
        timeframes: list[str],
        start_ms: int,
        end_ms: int,
    ) -> list[tuple[int, list[str]]]:
        """Build a single clock from close timestamps of ALL timeframes.

        Each tick corresponds to the moment when at least one timeframe's bar
        closes.  The returned list contains ``(as_of_ms, [fired_timeframes])``
        pairs sorted by time, so the caller can build features only for those
        timeframes that actually produced a new bar on each tick.

        Bar boundaries are calendar-based and symbol-independent — a 1h bar
        closes at ``:00`` for every symbol.  A single reference symbol with
        continuous history is sufficient to compute the tick grid for all
        symbols.
        """
        ts_to_tfs: dict[int, set[str]] = {}
        for tf in timeframes:
            period_ms = timeframe_to_seconds(tf) * 1000
            candles = self._source.slice_between(start_ms, end_ms, reference_symbol, tf)
            for c in candles:
                close_ts = c.timestamp + period_ms
                ts_to_tfs.setdefault(close_ts, set()).add(tf)
        return sorted(
            (ts, sorted(tfs)) for ts, tfs in ts_to_tfs.items()
            if start_ms <= ts <= end_ms
        )

    def _open_position_prices(self, as_of: int) -> dict[tuple[str, str, str], float]:
        """Last closed bar of each open position's market."""
        prices: dict[tuple[str, str, str], float] = {}
        for pos in self._executor.tracker.positions:
            if not pos.is_open:
                continue
            chk = self._source.slice(as_of, pos.symbol, pos.timeframe, market=pos.market)
            if chk:
                prices[pos.price_key] = chk[-1].close
            elif pos.leg_group is not None:
                raise ValueError(f"no closed {pos.market} bar for pair {pos.leg_group}")
        return prices

    def _mark_to_market_equity(self, as_of: int, *, terminal: bool = False) -> float:
        """Equity at ``as_of``: open positions at the last closed bar, funding included."""
        marks = self._open_position_prices(as_of)
        tracker = self._executor.tracker
        equity = tracker.mark_to_market(marks)
        if terminal:
            equity -= sum(
                self._executor.liquidation_cost(p, marks.get(p.price_key, p.entry_price))
                for p in tracker.positions if p.is_open
            )
        return equity

    def _record_equity(self, as_of: int, *, terminal: bool = False) -> None:
        equity_now = self._mark_to_market_equity(as_of, terminal=terminal)
        self._executor.tracker.record_equity(
            datetime.fromtimestamp(as_of / 1000, tz=UTC), equity_now,
        )
        self._repos.equity.insert(
            currency=self._quote, equity=equity_now,
            drawdown_pct=self._drawdown_pct(equity_now) if self._pair_margin else 0.0,
            mode=Mode.PAPER, ts_ms=as_of,
        )

    def _pair_prices(self, symbol: str, timeframe: str, as_of: int) -> dict[str, float]:
        prices = {}
        for market in ("spot", "linear"):
            bars = self._source.slice(as_of, symbol, timeframe, limit=1, market=market)
            if bars and bars[-1].timestamp + timeframe_to_seconds(timeframe) * 1000 == as_of:
                prices[market] = bars[-1].close
        return prices

    def open_pair(
        self, symbol: str, timeframe: str, as_of: int, *, equity: float | None = None,
    ) -> PortfolioExecutionResult:
        """Execute a two-market entry at this tick's closed prices."""
        if not isinstance(self._executor, PortfolioExecutor):
            raise ValueError("pair execution requires portfolio mode")
        if self._pair_margin and (symbol not in self._pair_margin or timeframe != "1h"):
            raise ValueError(f"missing 1h pair margin settings for {symbol} {timeframe}")
        return self._executor.open_pair(
            symbol, timeframe, self._pair_prices(symbol, timeframe, as_of),
            timestamp_ms=as_of,
            equity=self._mark_to_market_equity(as_of) if equity is None else equity,
        )

    def close_pair(self, leg_group: str, as_of: int, *, reason: str = "rebalance") -> dict[str, float | int]:
        """Execute both exits together at the close of this tick."""
        if not isinstance(self._executor, PortfolioExecutor):
            raise ValueError("pair execution requires portfolio mode")
        leg = next((p for p in self._executor.tracker.positions if p.is_open and p.leg_group == leg_group), None)
        if leg is None:
            return {"closed": 0, "closed_pnl": 0.0}
        return self._executor.close_pair(
            leg_group, self._pair_prices(leg.symbol, leg.timeframe, as_of),
            closed_at_ms=as_of, reason=reason,
        )

    def _drawdown_pct(self, equity: float) -> float:
        peak = self._executor.tracker.peak_equity
        return 100.0 * ((peak - equity) / peak) if peak > 0 and equity < peak else 0.0

    def _halt_account(
        self, reason: str, as_of: int, marks: dict[tuple[str, str, str], float],
    ) -> None:
        current_prices: dict[str, dict[str, float]] = {}
        for (symbol, tf, market), price in marks.items():
            if market == "linear":
                current_prices.setdefault(symbol, {})[tf] = price
        if isinstance(self._executor, PortfolioExecutor):
            self._executor.close_all_positions(
                reason, current_prices, closed_at_ms=as_of, market_prices=marks,
            )
        else:
            self._executor.close_all_positions(reason, current_prices, closed_at_ms=as_of)
        self._emergency_halt_triggered = True
        self._executor.emergency_halt = True
        logger.warning("bt: account halted at %d: %s", as_of, reason)

    def _check_drawdown(self, as_of: int, marks: dict[tuple[str, str, str], float]) -> None:
        if self._emergency_halt_triggered:
            return
        current = self._executor.tracker.mark_to_market(marks)
        if self._drawdown_pct(current) >= self._config.settings.risk.emergency_drawdown_pct:
            self._halt_account("emergency_drawdown", as_of, marks)

    def _check_pair_risk(self, as_of: int, *, intrabar: bool) -> None:
        """Check K1 before decisions and evaluate new fills only at their close."""
        if self._emergency_halt_triggered or not isinstance(self._executor, PortfolioExecutor):
            return
        marks: dict[tuple[str, str, str], float] = {}
        stress: dict[tuple[str, str, str], float] = {}
        for leg in self._executor.tracker.positions:
            if not leg.is_open:
                continue
            bars = self._source.slice(as_of, leg.symbol, leg.timeframe, limit=1, market=leg.market)
            if not bars or bars[-1].timestamp + 3_600_000 != as_of:
                raise ValueError(f"missing {leg.market} 1h bar for {leg.symbol} at {as_of}")
            bar = bars[-1]
            if not (0 < bar.low <= bar.close <= bar.high and isfinite(bar.high)):
                raise ValueError(f"invalid {leg.market} 1h bar for {leg.symbol} at {as_of}")
            marks[leg.price_key] = bar.close
            extreme = bar.low if leg.side == Side.LONG else bar.high
            stress[leg.price_key] = extreme if intrabar else bar.close

        if stress:
            account = self._executor.pair_account(stress, self._pair_margin)
            cash = account.quote_balance
            buffer = account.margin_buffer
            if self.min_quote_balance is None or cash < self.min_quote_balance:
                self.min_quote_balance = cash
            # При взаимном погашении крупных сумм на границе возможна ошибка округления.
            if abs(buffer) <= 8 * ulp(max(abs(cash), account.gross_exposure)):
                buffer = 0.0
            if self.min_margin_buffer is None or buffer < self.min_margin_buffer:
                self.min_margin_buffer = buffer
            if buffer <= 0:
                self._halt_account("liquidation", as_of, stress)
                return
        self._check_drawdown(as_of, marks)
        if not self._emergency_halt_triggered:
            stopped = self._executor.stop_losing_pairs(marks, as_of)
            self.group_stop_count += stopped
            if stopped:
                # Комиссии и проскальзывание выхода тоже могут пересечь порог счёта.
                self._check_drawdown(as_of, marks)

    def _load_funding(self) -> None:
        """Load the run DB's funding events, ``FUNDING_LOOKBACK_MS`` before the window.

        A source handed in by the caller is already loaded and is left as is.
        """
        if self._funding_given:
            return
        for sym in self._symbols:
            try:
                self._funding_source.load_from_repo(
                    sym, self._start_ms - self.FUNDING_LOOKBACK_MS, self._end_ms,
                )
            except Exception as exc:
                if self._carry_strategy is not None:
                    raise ValueError(f"cannot load funding for cash-and-carry: {sym}") from exc
                logger.info("bt: cannot load funding for %s — %s", sym, exc)

    def _price_at(self, symbol: str, timeframe: str, ts_ms: int) -> float:
        """Close of the bar ending at or before ``ts_ms`` — the price at a funding settlement."""
        bars = self._source.slice(ts_ms, symbol, timeframe, limit=1)
        if not bars:
            raise ValueError(
                f"no {symbol} {timeframe} bar closed by {ts_ms} to price a funding settlement"
            )
        return bars[-1].close

    def _accrue_funding(self, as_of: int) -> None:
        """Credit open positions with the settlements up to ``as_of``.

        The first step of a tick, before the drawdown stop and any decision: a
        position closed on the tick ``τ`` still receives the settlement ``τ``,
        one opened on it does not, and the stop sees the funding.
        """
        self._executor.accrue_funding(self._funding_source, as_of, self._price_at)

    def _run_carry_tick(self, strategy: CashAndCarryStrategy, as_of: int) -> None:
        if self._emergency_halt_triggered or not strategy.decision_due(as_of):
            return
        equity = self._mark_to_market_equity(as_of)
        groups = {
            leg.symbol: leg.leg_group
            for leg in self._executor.tracker.positions if leg.is_open and leg.leg_group is not None
        }
        wanted = []
        for symbol in self._symbols:
            events = (
                self._funding_source.events_between(
                    as_of - strategy.funding_lookback_hours * 3_600_000 + 1, as_of, symbol,
                ) if strategy.variant == "V1" else ()
            )
            try:
                hold = strategy.should_hold(as_of, events)
            except ValueError as exc:
                raise ValueError(f"cash-and-carry signal unavailable for {symbol}: {exc}") from exc
            if hold:
                wanted.append(symbol)
        for symbol, group in groups.items():
            if symbol not in wanted:
                self.close_pair(group, as_of)

        at = datetime.fromtimestamp(as_of / 1000, tz=UTC)
        stopped = {
            leg.symbol for leg in self._executor.tracker.positions
            if leg.leg_group is not None and leg.closed_by == "group_stop" and leg.exit_time == at
        }
        target = [symbol for symbol in wanted if symbol not in stopped]
        entries = [symbol for symbol in target if symbol not in groups]
        if not entries:
            return
        max_positions = self._config.settings.risk.max_open_positions
        if 2 * len(target) > max_positions:
            raise ValueError(f"cash-and-carry book rejected at {as_of}: risk.max_open_positions={max_positions}")
        if not self._risk_engine.accepts_pair_book(target, as_of, equity):
            raise ValueError(f"cash-and-carry book rejected at {as_of}: portfolio risk limits")
        for symbol in entries:
            result = self.open_pair(symbol, strategy.timeframe, as_of, equity=equity)
            if not result.handled:
                raise ValueError(f"cash-and-carry entry rejected for {symbol} at {as_of}: {result.message}")

    async def run_async(self) -> PnLSummary:
        """Execute the replay loop asynchronously."""
        try:
            logger.info(
                "bt: start symbols=%s timeframes=%s [%d .. %d] conflict=%s",
                self._symbols, self._timeframes,
                self._start_ms, self._end_ms, self._conflict,
            )

            # Clean stale positions for test symbols (not reference assets)
            for sym in self._symbols:
                self._repos.positions.delete_for_symbol(sym)

            # R0.4: Instrument cache for portfolio mode — the one passed in, else the live one
            if self._mode == StrategyType.PORTFOLIO:
                if self._instrument_cache is None:
                    logger.warning(
                        "bt: instrument specs from the live 24 h cache — the admitted "
                        "universe depends on the day of the run; pass a snapshot"
                    )
                    self._instrument_cache = await build_instrument_cache(self._config)
                # Set it on the executor
                self._executor._instrument_cache = self._instrument_cache

            # Load all required candle data. Reference symbols (BTC/ETH) may
            # not be available — that's fine, correlations default to 0.
            for sym in self._all_symbols:
                for tf in self._timeframes:
                    if not self._source.is_loaded(sym, tf):
                        try:
                            await self._source.load_all_async(sym, tf)
                        except (AssertionError, Exception) as exc:
                            logger.info("bt: cannot load %s %s — %s", sym, tf, exc)

            if self._pair_margin:
                if self._mode != StrategyType.PORTFOLIO or self._timeframes != ["1h"]:
                    raise ValueError("pair margin requires portfolio replay on 1h candles")
                for symbol in self._symbols:
                    if symbol not in self._pair_margin:
                        raise ValueError(f"missing pair margin settings for {symbol}")
                    if not self._source.is_loaded(symbol, "1h", market="spot"):
                        await self._source.load_all_async(symbol, "1h", market="spot")
            self._load_funding()
            if self._carry_strategy is not None:
                for symbol in self._symbols:
                    if not self._funding_source.events_between(
                        self._start_ms - self.FUNDING_LOOKBACK_MS, self._end_ms, symbol,
                    ):
                        raise ValueError(f"missing funding history for cash-and-carry: {symbol}")
                    if self._carry_strategy.variant == "V1" and not self._funding_source.events_between(
                        self._start_ms - self.FUNDING_LOOKBACK_MS, self._start_ms - 1, symbol,
                    ):
                        raise ValueError(f"missing funding warmup for cash-and-carry V1: {symbol}")

            # Unified clock: ticks on every bar close across ALL timeframes
            unified_clock = self._build_unified_clock(
                self._symbols[0], self._timeframes,
                self._start_ms, self._end_ms,
            )
            if self._pair_margin:
                hour = 3_600_000
                first = self._start_ms + (-self._start_ms % hour)
                expected = range(first, self._end_ms + 1, hour)
                if [ts for ts, _ in unified_clock] != list(expected):
                    raise ValueError(f"missing linear 1h bar in replay clock for {self._symbols[0]}")
            fastest_tf = min(self._timeframes, key=lambda tf: timeframe_to_seconds(tf))
            terminal_tick = unified_clock[-1][0] if unified_clock else None

            bar_count = 0
            for as_of, fired_tfs in unified_clock:
                # 0. Funding settlements up to this tick, before anything decides
                self._accrue_funding(as_of)
                if self._pair_margin:
                    self._check_pair_risk(as_of, intrabar=True)
                if self._carry_strategy is not None:
                    self._run_carry_tick(self._carry_strategy, as_of)
                else:
                    try:
                        # 1. Build features for ALL symbols (needed for correlation),
                        #    but only pass fired TFs into the pipeline
                        features_map: dict[str, dict[str, FeatureSet]] = {}
                        symbol_candles: dict[str, dict[str, list]] = {}

                        for sym in self._all_symbols:
                            sym_tf_candles: dict[str, list] = {}
                            for tf in self._timeframes:
                                candles = self._source.slice(as_of, sym, tf)
                                if len(candles) >= 2:
                                    sym_tf_candles[tf] = candles
                            if sym_tf_candles:
                                symbol_candles[sym] = sym_tf_candles

                        # Correlation reference timeframe — use fastest loaded
                        tf_for_corr = fastest_tf
                        btc_closes = closes_by_timestamp(symbol_candles, self._btc_sym, tf_for_corr) if self._btc_sym in symbol_candles else {}
                        eth_closes = closes_by_timestamp(symbol_candles, self._eth_sym, tf_for_corr) if self._eth_sym in symbol_candles else {}

                        for sym in self._symbols:
                            if sym not in symbol_candles:
                                continue
                            # Only include timeframes that actually fired on this tick
                            fired_features = {
                                tf: symbol_candles[sym][tf]
                                for tf in fired_tfs if tf in symbol_candles[sym]
                            }
                            if not fired_features:
                                continue

                            sym_closes = closes_by_timestamp(symbol_candles, sym, tf_for_corr)
                            corr_btc = 1.0 if sym == self._btc_sym else aligned_correlation(sym_closes, btc_closes)
                            corr_eth = 1.0 if sym == self._eth_sym else aligned_correlation(sym_closes, eth_closes)
                            market = self._market_map.get(sym)

                            try:
                                features_map[sym] = self._builder.build_all(
                                    sym,
                                    fired_features,
                                    market=market,
                                    correlation_btc=corr_btc,
                                    correlation_eth=corr_eth,
                                )
                            except Exception as exc:
                                logger.info("bt: skip sym=%s ts=%d — %s", sym, as_of, exc)

                        if not features_map:
                            if self._mode == StrategyType.PORTFOLIO and self._market_strategy:
                                pass  # market strategies rebalance without features
                            else:
                                self._record_equity(as_of, terminal=as_of == terminal_tick)
                                bar_count += 1
                                continue
                    except Exception as exc:
                        logger.info("bt: skip ts=%d — %s", as_of, exc)
                        bar_count += 1
                        continue

                    if not self._pair_margin:
                        self._check_drawdown(as_of, self._open_position_prices(as_of))

                    # Post-only: заявки, размещённые на прошлых барах, получают шанс
                    # исполниться на текущем — до того, как будет принято новое
                    # решение. Без этого вызова они висят вечно, и стратегия с
                    # entry_execution=post_only не совершает ни одной сделки.
                    self._process_post_only(as_of)

                    # Pipeline — skip entirely if halted (flag already set)
                    if not self._emergency_halt_triggered:
                        try:
                            if self._mode == StrategyType.CANDIDATE:
                                self._run_candidate_tick(features_map, as_of)
                            else:
                                self._run_portfolio_tick(features_map, symbol_candles, as_of)
                        except Exception as exc:
                            logger.exception("bt: pipeline failed at ts=%d: %s", as_of, exc)

                if self._pair_margin:
                    self._check_pair_risk(as_of, intrabar=False)

                # SL/TP for ALL open positions
                for pos in list(self._executor.tracker.positions):
                    if not pos.is_open or pos.leg_group is not None:
                        continue
                    price_tf = fastest_tf if fastest_tf in self._timeframes else pos.timeframe
                    if not self._source.is_loaded(pos.symbol, price_tf):
                        price_tf = pos.timeframe
                    bar = self._source.slice(as_of, pos.symbol, price_tf)
                    if bar:
                        self._executor.check_positions_range(
                            pos.symbol, pos.timeframe,
                            bar[-1].low, bar[-1].high,
                            open_price=bar[-1].open,
                            conflict_resolution=self._conflict,
                            bar_timestamp_ms=as_of,
                        )

                # Record equity on every tick (funding was credited at step 0)
                self._record_equity(as_of, terminal=as_of == terminal_tick)
                bar_count += 1

            if self._pair_margin:
                logger.info(
                    "bt: group stops=%d min margin buffer=%s USDT min cash=%s USDT",
                    self.group_stop_count, self.min_margin_buffer, self.min_quote_balance,
                )
            summary = self._executor.tracker.get_summary()
            closed_positions = [p for p in self._executor.tracker.positions if p.is_closed]
            logger.info(
                "bt: done — %d bars, %d trades (closed=%d open=%d), equity=%.2f",
                bar_count, summary.total_trades,
                len(closed_positions),
                sum(1 for p in self._executor.tracker.positions if p.is_open),
                self._executor.tracker.current_equity,
            )
            for pos in closed_positions:
                logger.info(
                    "  closed %s %s entry=%.2f exit=%.2f pnl_abs=%.2f closed_by=%s",
                    pos.symbol, pos.timeframe,
                    pos.entry_price, pos.exit_price or 0,
                    pos.pnl_abs or 0, pos.closed_by or "?",
                )
            return summary
        finally:
            self._db.close()

    def run(self) -> PnLSummary:
        """Synchronous convenience wrapper."""
        return asyncio.run(self.run_async())

    def _run_candidate_tick(self, features_map: dict[str, dict[str, FeatureSet]], as_of: int) -> None:
        """Replay one tick through the candidate decision pipeline (unchanged)."""
        result = self._pipeline.process(
            features_map,
            self._strategy,
            per_timeframe=True,
            as_of_ms=as_of,
        )

        selected = result.get("selected", [])
        rejected = result.get("rejected", [])
        processed = result.get("total_processed", 0)
        reject_reasons = [
            (r.reject_reason.value if r.reject_reason else "none",
             r.rejected_by or "?",
             r.explanation[:80] if r.explanation else "")
            for r in rejected[:3]
        ]
        logger.info(
            "bt: pipeline ts=%d processed=%d selected=%d rejected=%d reasons=%s",
            as_of, processed, len(selected), len(rejected),
            reject_reasons,
        )

        # current prices for unrealized P&L gate in executor
        current_prices: dict[tuple[str, str], float] = {}
        for pos in self._executor.tracker.positions:
            if not pos.is_open:
                continue
            chk = self._source.slice(as_of, pos.symbol, pos.timeframe)
            if chk:
                current_prices[(pos.symbol, pos.timeframe)] = chk[-1].close

        for report in selected:
            self._executor.handle_selected(report, current_prices=current_prices)
        self._executor.handle_rejected_many(rejected)

    def _run_portfolio_tick(
        self,
        features_map: dict[str, dict[str, FeatureSet]],
        symbol_candles: dict[str, dict[str, list]],
        as_of: int,
    ) -> None:
        """Replay one tick through the portfolio decision layer.

        Flow per tick: UniverseSnapshot -> PortfolioDecisionPipeline (features
        + strategy intent) -> PortfolioRiskEngine (limits + optional volatility
        sizing) -> PortfolioExecutor (weight-sized positions, DB first).

        Market-snapshot strategies (``evaluate_market``) run on a rebalance
        cadence over a closed-bar MarketSnapshot instead of features; on
        non-rebalance ticks their pipeline is skipped entirely and positions
        are only held, SL/TP-checked and marked to market.  On rebalance
        ticks positions that left the target book (or flipped side) are
        closed before the new intents are opened.
        """
        fastest_tf = min(self._timeframes, key=lambda tf: timeframe_to_seconds(tf))
        tracker = self._executor.tracker
        equity = tracker.current_equity
        universe = UniverseSnapshot(
            as_of_ms=as_of,
            symbols=tuple(self._symbols),
            quote_currency=self._quote,
        )
        state = PortfolioState(
            as_of_ms=as_of,
            mode=Mode.PAPER,
            equity=equity,
            cash=equity,
            positions=self._executor.open_positions,
        )

        if self._market_strategy:
            if not self._rebalance_due(as_of):
                return
            snapshot = self._market_snapshot(symbol_candles, fastest_tf, as_of)
            if snapshot is None:
                return
            intent = self._portfolio_pipeline.process_market(
                snapshot, state, self._portfolio_strategy,
                historical_candles=symbol_candles,
            )
            cross_section = None
        else:
            intent = self._portfolio_pipeline.process(
                universe,
                symbol_candles,
                self._market_map,
                state,
                self._portfolio_strategy,
                trigger_tf=fastest_tf,
            )
            cross_section = None
            primary_tf = fastest_tf if fastest_tf in self._timeframes else self._timeframes[0]
            if features_map:
                snapshot_features = {
                    sym: by_tf[primary_tf]
                    for sym, by_tf in features_map.items()
                    if primary_tf in by_tf
                }
                if snapshot_features:
                    cross_section = CrossSectionalFeatureSnapshot(
                        as_of_ms=as_of,
                        universe=universe,
                        features_by_symbol=snapshot_features,
                    )

        report = self._risk_engine.evaluate(
            intent, state, cross_section, sizing=self._volatility_sizing
        )

        self._journal_portfolio_report(report, as_of, fastest_tf)

        if self._market_strategy:
            self._rebalance_positions(report, as_of)

        for position_intent in report.adjusted_intent.intents:
            tf = position_intent.timeframe or fastest_tf
            feature = features_map.get(position_intent.symbol, {}).get(tf)
            if self._market_strategy:
                bars = symbol_candles.get(position_intent.symbol, {}).get(tf)
                if not bars:
                    logger.info(
                        "bt: portfolio skip %s ts=%d — no bars on %s",
                        position_intent.symbol, as_of, tf,
                    )
                    continue
                bar = bars[-1]
                entry = bar.close
                if entry <= 0:
                    continue
                atr_pct = (bar.high - bar.low) / bar.low * 100.0 if bar.low > 0 else 1.0
                spread_pct = 0.0
            elif feature is not None:
                entry = feature.close if feature.close > 0 else feature.ema_fast
                atr_pct = feature.atr_pct
                spread_pct = feature.spread_pct
            else:
                logger.info(
                    "bt: portfolio skip %s ts=%d — no features on %s",
                    position_intent.symbol, as_of, tf,
                )
                continue
            self._executor.open_position(
                position_intent,
                entry_price=entry,
                atr_pct=atr_pct,
                spread_pct=spread_pct,
                timestamp_ms=as_of,
            )

        logger.info(
            "bt: portfolio ts=%d intents=%d accepted=%d rejected=%d gross=%.4f net=%.4f",
            as_of,
            len(intent.intents),
            sum(1 for r in report.position_results if r.accepted),
            sum(1 for r in report.position_results if not r.accepted),
            report.gross_exposure,
            report.net_exposure,
        )

    def _process_post_only(self, as_of: int) -> None:
        """Дать висящим post-only заявкам шанс исполниться на текущем баре.

        Заявка выставляется по цене закрытия своего бара, поэтому исполниться
        она может только на следующем. Входы исполняются по лимиту (maker),
        выходы по истечении таймаута уходят в рынок по цене закрытия бара.
        """
        if self._mode != StrategyType.PORTFOLIO:
            return
        for symbol, tf in self._executor.pending_post_only:
            if not self._source.is_loaded(symbol, tf):
                continue
            bar = self._source.slice(as_of, symbol, tf)
            if not bar:
                continue
            last = bar[-1]
            self._executor.process_post_only_entries(
                symbol, tf, last.low, last.high, as_of,
            )
            self._executor.process_post_only_exits(
                symbol, tf, last.low, last.high, as_of, close=last.close,
            )

    def _rebalance_due(self, as_of: int) -> bool:
        """True when the market strategy must re-evaluate at ``as_of``."""
        if self._last_rebalance_ms is None or as_of - self._last_rebalance_ms >= self._rebalance_ms:
            self._last_rebalance_ms = as_of
            return True
        return False

    def _market_snapshot(
        self,
        symbol_candles: dict[str, dict[str, list]],
        fastest_tf: str,
        as_of: int,
    ) -> MarketSnapshot | None:
        """Closed-bar cross-sectional snapshot for symbols with bars at ``as_of``."""
        candles_by_symbol: dict[str, tuple[Candle, ...]] = {}
        for sym in self._symbols:
            bars = symbol_candles.get(sym, {}).get(fastest_tf)
            if bars:
                candles_by_symbol[sym] = tuple(bars)
        if not candles_by_symbol:
            return None
        return MarketSnapshot(
            as_of_ms=as_of,
            timeframe=fastest_tf,
            candles_by_symbol=candles_by_symbol,
        )

    def _rebalance_positions(self, report: PortfolioRiskReport, as_of: int) -> None:
        """Close open positions that left the target book (dropped or flipped).

        Positions whose (symbol, side) is still in the risk-adjusted intent
        are held untouched; everything else is closed at the latest close
        with fees, and the new intents are opened right after.
        
        Exit reasons are taken from the strategy's PortfolioIntent.closes field.
        """
        desired = {
            (pi.symbol, pi.side) for pi in report.adjusted_intent.intents
        }
        
        # Build exit reason map from strategy's closes
        exit_reasons: dict[tuple[str, str], str] = {}
        for symbol, timeframe, reason in report.adjusted_intent.closes:
            exit_reasons[(symbol, timeframe)] = reason

        for paper_pos in list(self._executor.tracker.positions):
            if not paper_pos.is_open or paper_pos.leg_group is not None:
                continue
            if (paper_pos.symbol, paper_pos.side) in desired:
                continue
            bar = self._source.slice(as_of, paper_pos.symbol, paper_pos.timeframe)
            exit_price = bar[-1].close if bar else paper_pos.entry_price
            # Use strategy-provided exit reason, fallback to "rebalance"
            reason = exit_reasons.get((paper_pos.symbol, paper_pos.timeframe), "rebalance")
            stats = self._executor.close_position_for_symbol(
                paper_pos.symbol,
                paper_pos.timeframe,
                reason=reason,
                exit_price=exit_price,
                closed_at_ms=as_of,
            )
            if stats["closed"]:
                logger.info(
                    "bt: close %s %s (%s) @ %.4f pnl=%.4f",
                    paper_pos.symbol, paper_pos.timeframe, reason, exit_price, stats["closed_pnl"],
                )

    def _journal_portfolio_report(
        self,
        report: PortfolioRiskReport,
        as_of: int,
        fallback_tf: str,
    ) -> None:
        """Journal accepted/rejected portfolio positions with their reasons."""
        records: list[DecisionRecord] = []
        for result in report.position_results:
            signal = (
                Signal.BUY if result.side == Side.LONG else Signal.SELL
            ) if result.accepted else None
            detail = (
                "portfolio position accepted"
                if result.accepted
                else f"portfolio:{result.reason.value if result.reason else 'rejected'}"
            )
            records.append(
                DecisionRecord(
                    timestamp=datetime.fromtimestamp(as_of / 1000, tz=UTC),
                    symbol=result.symbol,
                    timeframe=result.timeframe or fallback_tf,
                    accepted=result.accepted,
                    reason=None,
                    detail=detail,
                    signal=signal,
                    outcome="position_opened" if result.accepted else "no_position",
                )
            )
        if records:
            self._repos.decisions.insert_many(records)

    @property
    def manifest(self) -> BacktestManifest:
        return self._manifest

    @property
    def emergency_halt_triggered(self) -> bool:
        return self._emergency_halt_triggered
