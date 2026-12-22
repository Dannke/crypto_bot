"""Synthetic tests for the funding settlement evidence gate."""

import pytest

from crypto_bot.core.exceptions import DataFeedError
from scripts.funding_carry_b3 import HOUR_MS, NS_PER_MS, Observation, audit_b3

SYMBOL = "BTC/USDT"
H = HOUR_MS
TIMES = tuple(range(0, 29, 4))
COVERAGE = (8, 16, 24)
WINDOWS = {"train": (4 * H, 8 * H), "validation": (8 * H, 16 * H), "test": (16 * H, 24 * H)}


def ticker(at_h, next_h, *, receive_ns=None):
    exchange_ms = at_h * H + 1
    return Observation(
        exchange_ms,
        exchange_ms * NS_PER_MS if receive_ns is None else receive_ns,
        None if next_h is None else next_h * H,
    )


def audit(times=TIMES, evidence=None):
    if evidence is None:
        evidence = (ticker(ts - 4, ts) for ts in COVERAGE)
    return audit_b3((SYMBOL,), {SYMBOL: (ts * H for ts in times)}, {SYMBOL: evidence}, 0, WINDOWS)[
        SYMBOL
    ]


def test_coverage_counts_unique_actual_settlements_and_excludes_edges():
    report = audit(evidence=[ticker(ts - 4, ts) for ts in (*COVERAGE, 8, 28)])
    assert report["left_ms"] == 0
    assert report["right_ms"] == 28 * H
    assert report["observed_ms"] == [ts * H for ts in TIMES[1:-1]]
    assert report["confirmed_ms"] == [ts * H for ts in COVERAGE]
    assert report["windows"]["train"] == {
        "observed_count": 1,
        "confirmed_count": 1,
        "confirmed_fraction": 1.0,
        "max_uncovered_h": 4.0,
    }
    assert report["windows"]["validation"]["confirmed_fraction"] == 0.5
    assert report["windows"]["validation"]["max_uncovered_h"] == 8.0
    assert report["observations"]["timely"] == 5


@pytest.mark.parametrize("times", [TIMES[1:], TIMES[:-1]])
def test_both_service_edges_are_required(times):
    with pytest.raises(DataFeedError, match="service settlement"):
        audit(times)


@pytest.mark.parametrize("times", [(0, 12, 16, 20, 24, 28), (*TIMES, 8)])
def test_invalid_gap_and_duplicate_settlement(times):
    with pytest.raises(DataFeedError, match="settlement gap"):
        audit(times)


def test_settlement_must_be_on_hourly_grid():
    with pytest.raises(DataFeedError, match="1h UTC grid"):
        audit((0, 3.5, 8, 12, 16, 20, 24, 28))


def test_missing_first_settlement_requires_early_confirmation():
    with pytest.raises(DataFeedError, match=r"unconfirmed step change 8h -> 4h"):
        audit(TIMES[:1] + TIMES[2:])


def test_gap_of_eight_hours_in_four_hour_schedule_needs_proof_before_potential_miss():
    times = (0, 4, 8, 16, 20, 24, 28)
    with pytest.raises(DataFeedError, match=r"unconfirmed step change 4h -> 8h"):
        audit(times, [ticker(4, 8), ticker(12, 16), ticker(16, 20), ticker(20, 24)])


def test_confirmed_step_change_preserves_earliest_evidence():
    times = (0, 4, 8, 16, 24, 32)
    evidence = [ticker(14, 16), ticker(8, 16), ticker(16, 24), ticker(4, 8)]
    report = audit(times, iter(evidence))
    assert report["changes"] == [
        {
            "junction_ms": 8 * H,
            "before_h": 4,
            "after_h": 8,
            "proofs": [
                {
                    "next_ms": 8 * H,
                    "exchange_ms": 4 * H + 1,
                    "received_ns": (4 * H + 1) * NS_PER_MS,
                },
                {
                    "next_ms": 16 * H,
                    "exchange_ms": 8 * H + 1,
                    "received_ns": (8 * H + 1) * NS_PER_MS,
                },
            ],
        }
    ]


def test_change_at_end_requires_evidence_between_end_and_service_event():
    times = (*TIMES[:-1], 32)
    evidence = [ticker(4, 8), ticker(12, 16), ticker(20, 24)]
    with pytest.raises(DataFeedError, match=r"unconfirmed step change 4h -> 8h"):
        audit(times, evidence)
    report = audit(times, [*evidence, ticker(24, 32)])
    assert report["changes"][0]["proofs"][-1]["next_ms"] == 32 * H
    assert 32 * H not in report["confirmed_ms"]


def test_checks_every_timely_observation_for_conflict():
    evidence = [ticker(4, 8), ticker(12, 16), ticker(20, 24), ticker(4, 12)]
    with pytest.raises(DataFeedError, match="ticker mismatch"):
        audit(evidence=iter(evidence))


def test_next_settlement_is_strictly_after_exchange_timestamp():
    observation = Observation(8 * H, 8 * H * NS_PER_MS, 12 * H)
    report = audit(evidence=[ticker(4, 8), observation, ticker(20, 24)])
    assert report["confirmed_ms"] == [8 * H, 12 * H, 24 * H]


def test_late_and_empty_fields_do_not_count_toward_window_coverage():
    evidence = [
        ticker(4, 8),
        ticker(12, 16, receive_ns=16 * H * NS_PER_MS),
        ticker(12, None),
        ticker(20, 24),
    ]
    with pytest.raises(DataFeedError, match="no external confirmation in validation"):
        audit(evidence=evidence)
    evidence.append(ticker(12, 16, receive_ns=16 * H * NS_PER_MS - 1))
    report = audit(evidence=evidence)
    assert report["observations"]["empty"] == 1
    assert report["observations"]["late"] == 1


def test_each_symbol_has_its_own_coverage_gate():
    times = [ts * H for ts in TIMES]
    observations = [ticker(ts - 4, ts) for ts in COVERAGE]
    with pytest.raises(DataFeedError, match=r"ETH/USDT: no external confirmation in test"):
        audit_b3(
            (SYMBOL, "ETH/USDT"),
            {SYMBOL: times, "ETH/USDT": times},
            {SYMBOL: observations, "ETH/USDT": observations[:2]},
            0,
            WINDOWS,
        )


def test_materialized_state_checks_conflicts_without_proving_a_settlement():
    first = Observation(5 * H, 5 * H * NS_PER_MS, 8 * H, explicit=False)
    with pytest.raises(DataFeedError, match="no external confirmation"):
        audit(evidence=[first, ticker(12, 16), ticker(20, 24)])
    with pytest.raises(DataFeedError, match="ticker mismatch"):
        audit(evidence=[Observation(5 * H, 5 * H * NS_PER_MS, 12 * H, explicit=False)])
