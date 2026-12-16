"""Exercise the seven registered thresholds independently of the replay."""
from dataclasses import replace
from math import nextafter

import pytest

from crypto_bot.simulation.metrics import SegmentMetrics
from scripts import carry_decision_rule as rule


def window():
    return rule.Window(
        SegmentMetrics(
            start_ms=0, end_ms=297 * 86_400_000, days=297, initial_equity=10_000,
            final_equity=11_000, r_ann=0.08, max_drawdown=0.10, mtm_step_ms=rule.HOUR,
            daily_returns=(), hac_lag=5, hac_t=2, subwindow_returns=(0.01, 0.02, 0),
            open_days=149, funding_received=1000,
        ),
        margin=1.0, cash=0.0, fees=20, slippage=10, stops=0, halted=False,
    )


@pytest.mark.parametrize(("code", "field", "value"), [
    ("C1", "r_ann", nextafter(0.08, 0)),
    ("C2", "r_ann", nextafter(0.08, 0)),
    ("C3", "max_drawdown", nextafter(0.10, 1)),
    ("C4", "funding_received", 670),
    ("C5", "subwindow_returns", (0, 0, 1)),
    ("C6", "hac_t", nextafter(2.0, 0)),
    ("C7", "open_days", 148),
])
def test_each_failure_is_a_veto(code, field, value):
    baseline = window()
    assert all(rule.conditions(baseline, baseline).values())
    bad = replace(baseline, metrics=replace(baseline.metrics, **{field: value}))
    pair = (bad, baseline) if code == "C1" else (baseline, bad)
    assert [k for k, v in rule.conditions(*pair).items() if not v] == [code]
    assert rule.report("production", *pair) == 1


@pytest.mark.parametrize("changes", [{"margin": 0.0}, {"cash": -0.01}])
def test_risk_binds_both_windows(changes):
    ok = window()
    bad = replace(ok, **changes)
    for pair in ((bad, ok), (ok, bad)):
        assert not rule.conditions(*pair)["C3"]


def test_diagnostic_cannot_issue_a_verdict(capsys):
    assert rule.report("diagnostic_widened", window(), window()) == 0
    assert "VERDICT" not in capsys.readouterr().out
    assert rule.report("production", window(), window()) == 0
    assert "VERDICT: ACCEPT" in capsys.readouterr().out


def test_missing_run_is_not_rejection_or_a_new_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["decision", "--label", "production", "--db-dir", str(tmp_path),
                                     "--terminal-funding", str(tmp_path / "terminal.json")])
    assert rule.main() == 2
    assert "INVALID RUN" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mismatch", [None, "validation.db", "test.db"])
def test_cli_requires_same_terminal_file(tmp_path, monkeypatch, capsys, mismatch):
    from crypto_bot.data.funding import FundingEvent
    from scripts.carry_terminal import SYMBOLS, save_terminal

    terminal = tmp_path / "terminal.json"
    digest = save_terminal(terminal, [FundingEvent(s, rule.END, 0.001, None) for s in SYMBOLS])
    monkeypatch.setattr("sys.argv", ["decision", "--label", "production", "--db-dir", str(tmp_path),
                                     "--terminal-funding", str(terminal)])
    monkeypatch.setattr(rule, "load_window", lambda path, *_: replace(
        window(), terminal_sha256="0" * 64 if path.name == mismatch else digest,
    ))
    assert rule.main() == (2 if mismatch else 0)
    assert ("VERDICT" in capsys.readouterr().out) == (mismatch is None)
