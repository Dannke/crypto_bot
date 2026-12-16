"""Тест 8 Task 1: прогон цикла 2 MR воспроизводит зафиксированный эталон.

До Task 5 эталон составляют архивные базы и вывод из 4-closure.md.
После Task 5 эталон ``replay-after-fees.json`` учитывает момент списания комиссии.
Сравнение выполняет scripts/reproduce_mr_cycle2.py.

Запуск явный: CRYPTO_BOT_REPRODUCE_MR_CYCLE2=1 — два окна walk-forward идут около
получаса. Без этой переменной или без данных на диске (data/ git не отслеживает)
тест пропускается, причина видна в сводке pytest.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import reproduce_mr_cycle2 as replay
from scripts.check_config_snapshot import _extract_snapshot

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.skipif(
    os.environ.get("CRYPTO_BOT_REPRODUCE_MR_CYCLE2") != "1",
    reason="прогон двух окон walk-forward ~30 мин; включается CRYPTO_BOT_REPRODUCE_MR_CYCLE2=1",
)
def test_mr_cycle2_reproduces_number_for_number(tmp_path) -> None:
    missing = [str(p.relative_to(ROOT)) for p in replay.required_paths() if not p.exists()]
    if missing:
        pytest.skip(f"нет на диске: {missing}")

    result = subprocess.run(
        [sys.executable, "scripts/reproduce_mr_cycle2.py", "--db-dir", str(tmp_path)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    print(result.stdout)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "VERDICT: REPRODUCED" in result.stdout


def test_mr_replay_checks_current_config_snapshot():
    assert replay.check_config_snapshot()


@pytest.mark.parametrize(("section_path", "changes", "mismatches"), [
    (("portfolio", "mean_reversion"), {"entry_threshold": 2.9}, 1),
    (("portfolio", "cash_and_carry"), {"variant": "V1", "v0_g3_failed": True}, 2),
    (("regime", "strategy_overrides", "cash_and_carry_v0"), {"exposure_range_low_vol": 0.9}, 1),
])
def test_mr_replay_rejects_old_and_new_snapshot_drift(tmp_path, monkeypatch, capsys, section_path, changes, mismatches):
    config = yaml.safe_load(replay.CONFIG.read_text(encoding="utf-8"))
    section = config
    for part in section_path:
        section = section[part]
    section.update(changes)
    config_path = tmp_path / "settings.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(replay, "CONFIG", config_path)

    assert not replay.check_config_snapshot()
    assert f"MISMATCH: {mismatches} из " in capsys.readouterr().out


@pytest.mark.parametrize("section_path", [
    ("risk", "group_stop_fraction"),
    ("portfolio", "cash_and_carry"),
    ("regime", "strategy_overrides", "cash_and_carry_v0"),
])
def test_mr_replay_refuses_to_overwrite_a_historical_snapshot_key(tmp_path, monkeypatch, capsys, section_path):
    snapshot = _extract_snapshot(replay.PREREGISTRATION)
    section = snapshot
    for part in section_path[:-1]:
        section = section[part]
    section[section_path[-1]] = None
    doc = tmp_path / "registered.md"
    rendered = yaml.safe_dump(snapshot, sort_keys=False)
    doc.write_text(f"## Config Snapshot\n\n```yaml\n{rendered}```\n", encoding="utf-8")
    monkeypatch.setattr(replay, "PREREGISTRATION", doc)

    assert not replay.check_config_snapshot()
    assert ".".join(section_path) in capsys.readouterr().out
