"""Run funding/basis G0–G4 on the frozen cycle-1 train window."""
from __future__ import annotations

import logging
import re
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass
from math import fsum, isclose, isfinite
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from typing import Literal

import yaml

from crypto_bot.config.env import Config, EnvConfig
from crypto_bot.config.schemas import Settings
from crypto_bot.core.enums import Side, StrategyType
from crypto_bot.core.types import Candle
from crypto_bot.data.funding import FundingEvent, HistoricalFundingSource
from crypto_bot.data.instruments import InstrumentCache
from crypto_bot.simulation.backtester import Backtester
from crypto_bot.simulation.historical_source import HistoricalCandleSource
from crypto_bot.simulation.portfolio_executor import PAIR_FEES, pair_taker_price
from crypto_bot.storage.db import Database
from scripts.carry_data_gates import PROFILE, ROUND_TRIP, run_data_gates
from scripts.load_funding_basis import (
    HOUR,
    MARKETS,
    OUTPUT,
    ROOT,
    SNAPSHOT,
    SNAPSHOT_SHA256,
    START,
    SYMBOLS,
    TRAIN_END,
    TRAIN_START,
    utc_label,
)

Variant = Literal["V0", "V1"]
HOURS_PER_DAY = 24
DAYS_PER_YEAR = 365
MIN_ANNUAL_CARRY = 0.08
MIN_HOLDING_MULTIPLE = 3
G0_REGRESSION = ROOT / "logs/g0-regression.txt"
G0_REPLAY = ROOT / "logs/g0-replay.txt"


class GateError(ValueError):
    """Report a safe technical failure without leaking replay inputs."""


@dataclass(frozen=True)
class RoundTrip:
    symbol: str
    opened_at: int
    ended_at: int
    terminal: bool

    @property
    def hours(self) -> float:
        return (self.ended_at - self.opened_at) / HOUR


@dataclass(frozen=True)
class Economics:
    annual_carry: float
    margin_min: float | None
    quote_min: float | None
    funding: float
    commissions: float
    slippage: float
    booked_funding: int
    rounds: tuple[RoundTrip, ...]
    train_days: float
    daily_funding: float
    halted: bool = False

    @property
    def mean_holding_hours(self) -> float:
        return mean(trip.hours for trip in self.rounds) if self.rounds else 0.0

    @property
    def passes_g3(self) -> bool:
        return (
            not self.halted and self.annual_carry >= MIN_ANNUAL_CARRY
            and self.margin_min is not None and self.margin_min > 0
            and self.quote_min is not None and self.quote_min >= 0
        )


def pytest_counts(text: str) -> dict[str, int]:
    summaries = re.findall(
        r"^=*\s*((?:\d+ [a-z]+)(?:, \d+ [a-z]+)*) in [^\r\n]+$", text, flags=re.MULTILINE,
    )
    if not summaries:
        raise GateError("G0: missing pytest summary")
    return {name: int(n) for n, name in re.findall(r"(\d+) ([a-z]+)", summaries[-1])}


def check_g0(regression: Path, replay: Path) -> None:
    raw_regression = regression.read_text(encoding="utf-8-sig")
    raw_replay = replay.read_text(encoding="utf-8-sig")
    for label, raw in (("regression", raw_regression), ("MR replay", raw_replay)):
        counts = pytest_counts(raw)
        allowed = {"passed", "warnings"} | ({"skipped", "xfailed"} if label == "regression" else set())
        if not counts.get("passed") or set(counts) - allowed:
            raise GateError(f"G0: unsuccessful {label}")
    if not {"pytest exit: 0", "ruff exit: 0", "All checks passed!"} <= set(raw_regression.splitlines()):
        raise GateError("G0: missing full regression and Ruff success")
    replay_lines = [line.strip() for line in raw_replay.splitlines()]
    if (
        "VERDICT: REPRODUCED" not in replay_lines
        or not any(re.match(
            r"PASSED tests[/\\]test_reproduce_mr_cycle2\.py::test_mr_cycle2_reproduces_number_for_number\b",
            line,
        ) for line in replay_lines)
    ):
        raise GateError("G0: successful archive test 8 reproduction not found")


def read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def load_train(path: Path) -> tuple[HistoricalCandleSource, HistoricalFundingSource]:
    return load_history(path, TRAIN_END)


def load_history(path: Path, end: int) -> tuple[HistoricalCandleSource, HistoricalFundingSource]:
    """Load both markets and settled funding up to the requested replay boundary."""
    source = HistoricalCandleSource()
    funding = HistoricalFundingSource()
    with closing(read_only(path)) as db:
        for symbol in SYMBOLS:
            for market in MARKETS:
                rows = db.execute(
                    "SELECT ts_ms, open, high, low, close, volume FROM candles "
                    "WHERE symbol=? AND market=? AND timeframe='1h' AND ?<=ts_ms AND ts_ms<? ORDER BY ts_ms",
                    (symbol, market, START, end),
                )
                bars = []
                for expected, row in zip(range(START, end, HOUR), rows, strict=True):
                    ts, op, hi, lo, cl, volume = row
                    if (
                        ts != expected or not all(isfinite(x) for x in row[1:])
                        or not (0 < lo <= min(op, cl) <= max(op, cl) <= hi) or volume < 0
                    ):
                        raise GateError(f"G3: invalid {market} train candle for {symbol} at {utc_label(expected)}")
                    bars.append(Candle(*row))
                source.load_all(symbol, "1h", bars, market=market)
            rows = db.execute(
                "SELECT funding_time_ms, funding_rate, mark_price FROM funding_rates "
                "WHERE symbol=? AND ?<=funding_time_ms AND funding_time_ms<=? ORDER BY funding_time_ms",
                (symbol, START, end),
            )
            events = [FundingEvent(symbol, *row) for row in rows]
            if not events or any(
                not isfinite(e.funding_rate)
                or (e.mark_price is not None and (not isfinite(e.mark_price) or e.mark_price <= 0))
                for e in events
            ):
                raise GateError(f"G3: invalid train funding for {symbol}")
            funding.load_events(symbol, events)
    return source, funding


@contextmanager
def quiet_replay():
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        yield
    finally:
        logging.disable(previous)


def diagnostic_config(variant: Variant) -> Config:
    raw = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    settings = Settings.model_validate(raw)
    if settings.portfolio.cash_and_carry.variant != "V0":
        raise GateError("G3: expected the frozen V0 profile")
    raw["risk"].update(emergency_drawdown_pct=100.0, group_stop_fraction=None)
    raw["portfolio"]["cash_and_carry"].update(variant=variant, v0_g3_failed=variant == "V1")
    return Config(settings=Settings.model_validate(raw), env=EnvConfig())


def close_bar(source: HistoricalCandleSource, symbol: str, market: str, at: int) -> Candle:
    candles = source.slice(at, symbol, "1h", limit=1, market=market)
    if not candles or candles[0].timestamp + HOUR != at:
        raise GateError(f"G3: missing closed {market} bar for {symbol} at {utc_label(at)}")
    return candles[0]


def check_funding(
    payments: list[tuple[int, int, float]], expected: dict[tuple[int, int], float],
) -> tuple[float, int]:
    reported = {(pid, ts): amount for pid, ts, amount in payments}
    if len(reported) != len(payments) or reported.keys() != expected.keys():
        raise GateError("G3: funding journal event mismatch")
    if any(not isclose(reported[key], -amount, rel_tol=1e-12, abs_tol=1e-12)
           for key, amount in expected.items()):
        raise GateError("G3: funding journal amount mismatch")
    independent = fsum(expected.values())
    if not isclose(independent, -fsum(reported.values()), rel_tol=1e-12, abs_tol=1e-10):
        raise GateError("G3: funding journal total mismatch")
    return independent, len(reported)


def fill_cost(market: str, size: float, price: float, mark: float, side: Side) -> tuple[float, float]:
    if not all(isfinite(x) and x > 0 for x in (size, price, mark)):
        raise GateError("G3: invalid executed fill")
    if not isclose(price, pair_taker_price(mark, side), rel_tol=1e-12):
        raise GateError("G3: recorded market fill does not match the execution model")
    return size * price * PAIR_FEES[market].taker_fee_pct / 100, size * abs(price - mark)


def journal_economics(
    db: sqlite3.Connection, source: HistoricalCandleSource, funding: HistoricalFundingSource,
    *, start: int | None = None, end: int | None = None, allow_group_stop: bool = False,
) -> tuple[tuple[RoundTrip, ...], float, float, float, int]:
    start = TRAIN_START if start is None else start
    end = TRAIN_END if end is None else end
    exit_reasons = {"rebalance", "liquidation", "emergency_drawdown"}
    if allow_group_stop:
        exit_reasons.add("group_stop")
    groups: dict[str, dict[str, RoundTrip]] = defaultdict(dict)
    fills: dict[int, list[sqlite3.Row]] = defaultdict(list)
    commissions, slippage = [], []
    expected = {}
    db.row_factory = sqlite3.Row
    timestamps = [row[0] for row in db.execute("SELECT ts_ms FROM equity ORDER BY ts_ms")]
    if timestamps != list(range(start, end + HOUR, HOUR)):
        raise GateError("G3: hourly journal grid does not match train")
    for fill in db.execute("SELECT * FROM trades ORDER BY id"):
        fills[fill["position_id"]].append(fill)
    for position in db.execute("SELECT * FROM positions ORDER BY opened_at_ms, id"):
        pid, group, market, symbol = (position[k] for k in ("id", "leg_group", "market", "symbol"))
        if group is None or market not in MARKETS or symbol not in SYMBOLS or position["timeframe"] != "1h":
            raise GateError("G3: invalid pair leg in journal")
        entry_side = Side.LONG if market == "spot" else Side.SHORT
        exit_side = Side.SHORT if entry_side == Side.LONG else Side.LONG
        if position["side"] != entry_side:
            raise GateError("G3: unexpected position side")
        opened, closed = position["opened_at_ms"], position["closed_at_ms"]
        ended = end if closed is None else closed
        if position["status"] != ("open" if closed is None else "closed"):
            raise GateError("G3: inconsistent position status")
        if not (start < opened <= ended <= end) or opened % (HOUR * HOURS_PER_DAY) != HOUR:
            raise GateError("G3: invalid pair holding period")
        if closed is not None and position["closed_by"] not in exit_reasons:
            raise GateError("G3: unexpected exit reason in diagnostic replay")
        if market in groups[group]:
            raise GateError("G3: duplicate market in pair journal")
        groups[group][market] = RoundTrip(symbol, opened, ended, closed is None)

        trades = fills.pop(pid, [])
        timings = [(opened, entry_side)] if closed is None else [(opened, entry_side), (closed, exit_side)]
        if len(trades) != len(timings):
            raise GateError("G3: unexpected number of actual fills for pair leg")
        for index, (fill, (at, side)) in enumerate(zip(trades, timings, strict=True)):
            if (fill["symbol"], fill["market"], fill["ts_ms"], fill["side"], fill["order_type"], fill["status"]) != (
                symbol, market, at, side, "market", "filled",
            ):
                raise GateError("G3: unexpected fill metadata")
            delivered = fill["size"]
            if index == 0 and market == "spot":
                delivered *= 1 - PAIR_FEES["spot"].taker_fee_pct / 100
            if not isclose(delivered, position["size"], rel_tol=1e-12):
                raise GateError("G3: executed fill size does not match the position")
            bar = close_bar(source, symbol, market, at)
            mark = bar.close
            if index == 1 and position["closed_by"] == "liquidation":
                # Стресс маржи проверяется внутри часа и после исполнения на закрытии.
                stress = bar.low if entry_side == Side.LONG else bar.high
                if isclose(fill["price"], pair_taker_price(stress, side), rel_tol=1e-12):
                    mark = stress
            fee, slip = fill_cost(market, fill["size"], fill["price"], mark, side)
            commissions.append(fee)
            slippage.append(slip)

        if closed is None:
            mark = close_bar(source, symbol, market, ended).close
            fee, slip = fill_cost(market, position["size"], pair_taker_price(mark, exit_side), mark, exit_side)
            commissions.append(fee)
            slippage.append(slip)
        if market == "linear":
            for event in funding.events_between(opened + 1, ended, symbol):
                mark = event.mark_price
                if mark is None:
                    # Для расчёта внутри часа доступно последнее закрытие.
                    at = event.funding_time_ms - event.funding_time_ms % HOUR
                    mark = close_bar(source, symbol, market, at).close
                expected[pid, event.funding_time_ms] = position["size"] * mark * event.funding_rate
    if fills or any(set(legs) != set(MARKETS) or legs["spot"] != legs["linear"] for legs in groups.values()):
        raise GateError("G3: incomplete paired journal")
    payments = [tuple(row) for row in db.execute("SELECT position_id, funding_time_ms, amount FROM funding_payments")]
    received, booked = check_funding(payments, expected)
    return tuple(legs["spot"] for legs in groups.values()), fsum(commissions), fsum(slippage), received, booked


def run_variant(variant: Variant, source: HistoricalCandleSource, funding: HistoricalFundingSource) -> Economics:
    with TemporaryDirectory(prefix="carry-train-") as directory, quiet_replay():
        path = Path(directory) / "replay.db"
        cache = InstrumentCache.from_snapshot(SNAPSHOT, expected_sha256=SNAPSHOT_SHA256)
        with closing(Database(path)) as db:
            replay = Backtester(
                diagnostic_config(variant), list(SYMBOLS), "1h", TRAIN_START, TRAIN_END,
                source=source, db=db, strategy_mode=StrategyType.PORTFOLIO,
                funding_source=funding, instrument_cache=cache,
            )
            replay.run()
        with closing(read_only(path)) as journal:
            rounds, fees, slip, received, booked = journal_economics(journal, source, funding)
    if variant == "V0" and set(trip.symbol for trip in rounds) != set(SYMBOLS):
        raise GateError("G3: V0 did not record its pair entries")
    days = (TRAIN_END - TRAIN_START) / (HOUR * HOURS_PER_DAY)
    daily_funding = fsum(
        event.funding_rate
        for symbol in SYMBOLS for event in funding.events_between(TRAIN_START + 1, TRAIN_END, symbol)
    ) / len(SYMBOLS) / days
    margin, quote = replay.min_margin_buffer, replay.min_quote_balance
    if rounds and (margin is None or quote is None or not isfinite(margin) or not isfinite(quote)):
        raise GateError("G3: missing or invalid K1 risk measurements")
    initial_capital = replay._executor.tracker.initial_equity
    if not isfinite(initial_capital) or initial_capital <= 0:
        raise GateError("G3: invalid initial capital")
    annual = (received - fees - slip) / initial_capital * DAYS_PER_YEAR / days
    halted = replay._emergency_halt_triggered
    if variant == "V0" and not booked and not halted:
        raise GateError("G3: V0 did not record funding settlements")
    if not all(isfinite(x) for x in (annual, daily_funding)):
        raise GateError("G3: non-finite train economics")
    return Economics(annual, margin, quote, received, fees, slip, booked, rounds, days, daily_funding, halted)


def report_g3(variant: Variant, result: Economics) -> None:
    terminal = sum(trip.terminal for trip in result.rounds)
    print(f"G3 {variant} diagnostic_widened: train {utc_label(TRAIN_START)} .. {utc_label(TRAIN_END)}, "
          f"{result.train_days:g} days")
    print(f"funding={result.funding:.10g} USDT, settlements={result.booked_funding}, "
          f"commissions={result.commissions:.10g} USDT, slippage={result.slippage:.10g} USDT")
    print(f"annual carry={result.annual_carry:.10%}, minimum margin buffer={result.margin_min} USDT, "
          f"minimum quote balance={result.quote_min} USDT, halted={result.halted}")
    print(f"actual closes={len(result.rounds) - terminal}, terminal closes={terminal}, "
          f"economic round trips={len(result.rounds)}, mean holding={result.mean_holding_hours:g} h (1h)")
    print(f"G3 {variant} {'PASS' if result.passes_g3 else 'REJECT'}")


def report_g4(result: Economics) -> bool:
    for trip in result.rounds:
        kind = "terminal" if trip.terminal else "actual"
        print(f"{kind} {trip.symbol}: {utc_label(trip.opened_at)} .. {utc_label(trip.ended_at)}, {trip.hours:g} h (1h)")
    annualizer = DAYS_PER_YEAR / result.train_days / len(SYMBOLS)
    actual_turnover = sum(not trip.terminal for trip in result.rounds) * annualizer
    full_turnover = len(result.rounds) * annualizer
    holding = result.mean_holding_hours / HOURS_PER_DAY
    print(f"mean holding={result.mean_holding_hours:g} h (1h) = {holding:.10g} days")
    print(f"actual turnover={actual_turnover:.10g} round trips/year, annual cost={actual_turnover * ROUND_TRIP:.10%}")
    print(f"turnover with terminal exits={full_turnover:.10g} round trips/year, "
          f"annual cost={full_turnover * ROUND_TRIP:.10%}")
    print(f"round-trip cost={ROUND_TRIP:.10%} per unit pair notional, daily funding={result.daily_funding:.10%}")
    if result.daily_funding <= 0:
        print("G4 REJECT: no finite break-even holding")
        return False
    break_even = ROUND_TRIP / result.daily_funding
    minimum = MIN_HOLDING_MULTIPLE * break_even
    passed = holding >= minimum
    print(f"break-even holding={break_even:.10g} days, required mean={minimum:.10g} days")
    print(f"G4 {'PASS' if passed else 'REJECT'}")
    return passed


def run_economic_gates(source: HistoricalCandleSource, funding: HistoricalFundingSource) -> int:
    for variant in ("V0", "V1"):
        result = run_variant(variant, source, funding)
        report_g3(variant, result)
        if result.passes_g3:
            if report_g4(result):
                print(f"PASS G0–G4: {variant}")
                return 0
            print(f"REJECTED on G4: {variant}")
            return 1
    print("REJECTED on G3: V0 and V1")
    return 1


def main() -> int:
    stage = "G0"
    try:
        check_g0(G0_REGRESSION, G0_REPLAY)
        print("G0 PASS")
        stage = "G1/G2"
        run_data_gates(OUTPUT)
        stage = "G3/G4"
        return run_economic_gates(*load_train(OUTPUT))
    except GateError as exc:
        print(f"{stage} ERROR: {exc}")
    except Exception as exc:
        # Сообщения внутренних исключений могут содержать значения цен.
        print(f"{stage} ERROR: {type(exc).__name__}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
