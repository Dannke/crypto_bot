"""Synthetic fixtures for the pre-registered carry economic gate sequence."""
from contextlib import closing
from dataclasses import replace
from math import nextafter

import pytest

from crypto_bot.data.funding import HistoricalFundingSource
from crypto_bot.simulation.historical_source import HistoricalCandleSource
from crypto_bot.storage.db import Database
from scripts import carry_economics as gates


def result(*, carry=0.08, margin=1.0, cash=0.0, daily=gates.ROUND_TRIP):
    return gates.Economics(
        annual_carry=carry, margin_min=margin, quote_min=cash,
        funding=1.0, commissions=0.1, slippage=0.05, booked_funding=2,
        rounds=(gates.RoundTrip("BTC/USDT", 0, 72 * gates.HOUR, True),),
        train_days=4, daily_funding=daily,
    )


def test_registered_economic_thresholds_and_zero_actual_closes(capsys):
    exact = result()
    assert exact.passes_g3
    assert not replace(exact, annual_carry=nextafter(0.08, 0.0)).passes_g3
    assert not replace(exact, margin_min=0.0).passes_g3
    assert not replace(exact, quote_min=-0.01).passes_g3
    assert not replace(exact, halted=True).passes_g3

    assert gates.report_g4(exact)
    text = capsys.readouterr().out
    assert "actual turnover=0 round trips/year" in text
    assert "turnover with terminal exits=45.625 round trips/year" in text
    assert "mean holding=72 h (1h) = 3 days" in text
    assert not gates.report_g4(replace(exact, daily_funding=nextafter(gates.ROUND_TRIP, 0.0)))
    assert not gates.report_g4(replace(exact, daily_funding=0.0))


@pytest.mark.parametrize(("results", "status", "variants"), [
    ([result()], 0, ["V0"]),
    ([result(carry=0.07), result()], 0, ["V0", "V1"]),
    ([result(carry=0.07), result(carry=0.07)], 1, ["V0", "V1"]),
    ([result(daily=0)], 1, ["V0"]),
])
def test_v1_is_allowed_only_if_v0_fails_g3(monkeypatch, results, status, variants):
    called = []

    def replay(variant, source, funding):
        called.append(variant)
        return results[len(called) - 1]

    monkeypatch.setattr(gates, "run_variant", replay)
    assert gates.run_economic_gates(HistoricalCandleSource(), HistoricalFundingSource()) == status
    assert called == variants


def test_infrastructure_error_aborts_before_v1(monkeypatch, capsys):
    called = []

    def replay(variant, source, funding):
        called.append(variant)
        raise ValueError("private fill price 42.875")

    monkeypatch.setattr(gates, "check_g0", lambda *_: None)
    monkeypatch.setattr(gates, "run_data_gates", lambda *_: None)
    monkeypatch.setattr(gates, "load_train", lambda *_: (HistoricalCandleSource(), HistoricalFundingSource()))
    monkeypatch.setattr(gates, "run_variant", replay)
    assert gates.main() == 2
    assert called == ["V0"]
    text = capsys.readouterr().out
    assert "G3/G4 ERROR: ValueError" in text
    assert "42.875" not in text


REGRESSION_LOG = """826 passed, 20 skipped, 1 xfailed in 295.09s (0:04:55)
pytest exit: 0
All checks passed!
ruff exit: 0
"""
REPLAY_LOG = """VERDICT: REPRODUCED
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_cycle2_reproduces_number_for_number
============================ 8 passed in 12.35s ===============================
"""


@pytest.mark.parametrize(("regression", "replay"), [
    (REGRESSION_LOG.replace("826 passed", "1 failed, 826 passed"), REPLAY_LOG),
    (REGRESSION_LOG, REPLAY_LOG.replace("8 passed", "7 passed, 1 skipped")),
    (REGRESSION_LOG, REPLAY_LOG.replace("REPRODUCED", "NOT REPRODUCED")),
    (REGRESSION_LOG, REPLAY_LOG.replace("PASSED tests/", "skipped tests/")),
    (REGRESSION_LOG.replace("ruff exit: 0", "ruff exit: 1"), REPLAY_LOG),
])
def test_g0_requires_success_of_both_logs(tmp_path, regression, replay):
    regression_path = tmp_path / "regression.txt"
    replay_path = tmp_path / "replay.txt"
    regression_path.write_text(regression, encoding="utf-8")
    replay_path.write_text(replay, encoding="utf-8")
    with pytest.raises(gates.GateError, match="G0:"):
        gates.check_g0(regression_path, replay_path)
    regression_path.write_text(REGRESSION_LOG, encoding="utf-8")
    replay_path.write_text(REPLAY_LOG.replace("tests/", "tests\\"), encoding="utf-8")
    gates.check_g0(regression_path, replay_path)


def test_funding_journal_cannot_hide_duplicate_or_reversed_payments():
    assert gates.check_funding([(1, 200, -0.5), (1, 300, 0.125)], {(1, 200): 0.5, (1, 300): -0.125}) == (0.375, 2)
    with pytest.raises(gates.GateError, match="event mismatch"):
        gates.check_funding([(1, 200, -0.5), (1, 200, -0.5)], {(1, 200): 0.5})
    with pytest.raises(gates.GateError, match="amount mismatch"):
        gates.check_funding([(1, 200, 0.5)], {(1, 200): 0.5})


@pytest.mark.parametrize("liquidation", [False, True])
def test_real_train_replay_books_funding_fills_and_stops(tmp_path, monkeypatch, capsys, liquidation):
    start = gates.TRAIN_START
    decision = start + gates.HOUR
    end = start + 24 * gates.HOUR
    warmup = start - gates.HOUR
    monkeypatch.setattr(gates, "START", warmup)
    monkeypatch.setattr(gates, "TRAIN_END", end)
    with closing(Database(tmp_path / "synthetic.db")) as data:
        for index, (symbol, price) in enumerate(zip(gates.SYMBOLS, (40000.0, 2000.0), strict=True)):
            for market in gates.MARKETS:
                bars = [(symbol, market, "1h", ts, price, price, price, price, 1.0)
                        for ts in range(warmup, end, gates.HOUR)]
                if liquidation and index == 0 and market == "linear":
                    shock = price * 4
                    bars[2] = (symbol, market, "1h", decision, price, shock, price, shock, 1.0)
                # Проверка верхней границы свечей. Цена следующего сегмента невалидна.
                bars.append((symbol, market, "1h", end, 0.0, 0.0, 0.0, 0.0, 1.0))
                data.conn.executemany(
                    "INSERT INTO candles (symbol,market,timeframe,ts_ms,open,high,low,close,volume) "
                    "VALUES (?,?,?,?,?,?,?,?,?)", bars,
                )
            data.conn.executemany(
                "INSERT INTO funding_rates (symbol,funding_time_ms,funding_rate,mark_price) VALUES (?,?,?,?)",
                [(symbol, warmup, -0.00005, None), (symbol, decision, 0.001, None),
                 (symbol, end, (index + 1) * 0.0001, None), (symbol, end + 1, 99.0, None)],
            )
        data.conn.commit()

    source, funding = gates.load_train(tmp_path / "synthetic.db")
    assert len(source.slice(end + gates.HOUR, gates.SYMBOLS[0], "1h", market="spot")) == 25
    assert funding.events_between(end + 1, end + gates.HOUR, gates.SYMBOLS[0]) == []
    output = gates.run_variant("V0", source, funding)
    assert len(output.rounds) == 2
    if liquidation:
        assert output.halted
        assert not output.passes_g3
        assert not output.booked_funding
        assert all(not trip.terminal and trip.hours == 1 for trip in output.rounds)
        assert capsys.readouterr().out == ""
        return
    assert all(trip.terminal and trip.hours == 23 for trip in output.rounds)
    # Обе ставки в момент входа исключены для журнала, обе терминальные видны.
    assert output.booked_funding == 2
    assert output.funding == pytest.approx(0.118 * 40000 * 0.0001 + 2.37 * 2000 * 0.0002)
    assert output.daily_funding == pytest.approx((0.001 + 0.0001 + 0.001 + 0.0002) / 2)
    # Размеры заявок spot из зарегистрированной точности 1e-6 BTC и 1e-5 ETH.
    books = [(40000.0, 0.118, 0.118119), (2000.0, 2.37, 2.37238)]
    expected_fees = sum(
        mark * (0.001 * (bought * 1.0002 + bought * 0.999 * 0.9998) + 2 * q * 0.00055)
        for mark, q, bought in books
    )
    expected_slippage = sum(
        0.0002 * mark * (bought + bought * 0.999 + 2 * q) for mark, q, bought in books
    )
    assert output.commissions == pytest.approx(expected_fees)
    assert output.slippage == pytest.approx(expected_slippage)
    assert output.annual_carry == pytest.approx(
        (output.funding - output.commissions - output.slippage) / 10000 * 365
    )
    assert capsys.readouterr().out == ""
