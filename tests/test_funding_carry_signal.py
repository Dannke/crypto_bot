"""Synthetic tests of the exact carry signal and train-only IC."""

import math

import pytest

from crypto_bot.data.funding import FundingEvent, HistoricalFundingSource
from crypto_bot.strategy.funding_carry import DAY, HOUR, FundingBook, funding_scores, select_book
from scripts.funding_carry_g2 import diagnose_train, spearman

SYMBOLS = tuple("ABCDEFGH")
T = 8 * DAY + HOUR


def history(*, constant=False, future=1):
    source = HistoricalFundingSource()
    schedule = {}
    for i, symbol in enumerate(SYMBOLS):
        step = 1 if i % 2 == 0 else 8
        times = list(range(T - 168 * HOUR, T + 3 * DAY + 1, step * HOUR))
        schedule[symbol] = set(times)
        events = []
        for ts in times:
            units = (1 if constant else i - 4) * step
            if ts > T:
                units *= future
            events.append(FundingEvent(symbol, ts, units / 100_000_000, None))
        source.load_events(symbol, events)
    return source, schedule


@pytest.mark.parametrize("hours", [168, 72, 24])
def test_exact_window_boundaries_and_no_future(hours):
    expected = {s: (i - 4) * hours for i, s in enumerate(SYMBOLS)}
    for future in (-1, 0, 100):
        source, schedule = history(future=future)
        scores = funding_scores(source, schedule, SYMBOLS[::-1], T, hours)
        assert scores == expected
        assert select_book(scores) == FundingBook(("A", "B"), ("G", "H"))
        for symbol in SYMBOLS:
            direct = [e for e in source.events_up_to(T + DAY, symbol) if T - hours * HOUR < e.funding_time_ms <= T]
            assert scores[symbol] == sum(round(e.funding_rate * 1e8) for e in direct)


def test_ties_expand_both_sides_and_preserve_total_target():
    scores = dict(zip(SYMBOLS, [-1, 0, 0, 1, 2, 3, 3, 4], strict=True))
    book = select_book(scores)
    assert book == FundingBook(("A", "B", "C"), ("F", "G", "H"))
    assert select_book(dict(reversed(scores.items()))) == book
    assert sum(book.weights().values()) == pytest.approx(0)
    assert sum(map(abs, book.weights().values())) == pytest.approx(1)


@pytest.mark.parametrize("values", [[1]*8, [-1, 0, 0, 0, 0, 0, 0, 1]])
def test_intersecting_tails_are_flat(values):
    assert select_book(dict(zip(SYMBOLS, values, strict=True))).weights() == {}


def test_missing_event_and_wrong_universe_are_fatal():
    source, schedule = history()
    source.load_events("A", source.events_up_to(T - HOUR, "A"))
    with pytest.raises(ValueError, match="history"):
        funding_scores(source, schedule, SYMBOLS, T, 24)
    with pytest.raises(ValueError, match="universe"):
        funding_scores(source, schedule, SYMBOLS[:-1], T, 24)


def test_spearman_uses_average_ranks():
    x = {"A": 1, "B": 1, "C": 3}
    assert spearman(x, {"C": 3, "B": 2, "A": 1}) == pytest.approx(math.sqrt(0.75))
    assert spearman(x, {"C": -3, "B": -2, "A": -1}) == pytest.approx(-math.sqrt(0.75))
    assert spearman(x, dict.fromkeys(x, 0)) is None


@pytest.mark.parametrize("constant", [False, True])
def test_last_day_never_reads_validation(monkeypatch, constant):
    source, schedule = history(constant=constant)
    read = source.events_between

    def bounded(left, right, symbol):
        assert right <= 10 * DAY
        return read(left, right, symbol)

    monkeypatch.setattr(source, "events_between", bounded)
    reports = diagnose_train(source, schedule, SYMBOLS, 8 * DAY, 10 * DAY)
    assert [r.hours for r in reports] == [168, 72, 24]
    for result in reports:
        assert result.decisions == 2
        assert result.excluded_constant + result.usable == 1
        assert result.passes_g2 is not constant
        if constant:
            assert result.flat == 2 and result.mean_ic is None and result.positive_fraction is None
        else:
            assert result.mean_ic == result.positive_fraction == 1
    assert all(not r.passes_g2 for r in diagnose_train(source, schedule, SYMBOLS, 8 * DAY, 9 * DAY))
