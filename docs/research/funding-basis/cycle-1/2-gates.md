# Funding/basis, цикл 1. Проверки G0–G4

Дата — 2026-12-16. Основание — [Task 0′ с поправками](1-hypothesis-and-decision-rule.md), §7.
Окна и пороги взяты из него. Профиль — [К1](../../../../config/funding_basis.yaml).
Это проверки перед регистрацией. Результат на отложенных сегментах funding/basis не вычисляется.

## Итог Task 8

**G0–G4 пройдены. В Task 9 переходит V0.** Вариант V1 не запускался по правилу §4.3.
Все измерения ниже приведены в полном выводе команд в разделе «Воспроизведение».

| Проверка | Вердикт | Основание |
|---|---|---|
| G0, учёт | PASS | MR воспроизведён по эталону после комиссий. Совпали контрольные суммы всех таблиц обоих окон и вывод правила решения. |
| G1, данные | PASS | Сетки обеих ног BTC и ETH полны, пропусков расчётов нет. Из-за отсутствия markPrice использовано закрытие linear на момент расчёта. |
| G2, базис | PASS | Общий квантиль 0,3335011351% ниже 2%. Для регистрации production использовать `risk.group_stop_fraction = 0.010570022702678636`. |
| G3, экономика | PASS | V0 в diagnostic_widened дал 14,6191943576% годовых при минимуме 8%. Запас маржи и баланс USDT оставались положительными. |
| G4, издержки | PASS | Среднее удержание 11 879 ч на 1h (494,9583 суток) выше требуемых 41,7218 суток. |

Показатель G3 измеряет фандинг за вычетом затрат относительно начального капитала
с линейным приведением к году. Он не включает переоценку базиса. Обе пары оставались
открытыми до конца train. Фактических закрытий не было, для оценки выхода учтены
два терминальных круга. Поэтому нулевой оборот по закрытиям не означает нулевые расходы.

Для funding/basis проверена только экономика train. Результаты архивного MR ниже
относятся к другому исследованию. Для следующего шага нужны регистрация, снимок
production с рассчитанным X и скрипт решения по §8. Walk-forward funding/basis не запускался.

## Правила расчёта до первого измерения

- G0 использует архивный MR с [эталоном после комиссий](../../mean-reversion/cycle-2/replay-after-fees.json).
  Это единственное воспроизведение закрытых окон другой стратегии. Требуются полная регрессия
  и явный запуск теста 8 с проверкой VERDICT. Пропущенный тест не засчитывается.
- G1 сверяет SHA-256 с [загрузкой Task 4](data-g1.md), снимки инструментов и маржи,
  полную часовую сетку обоих рынков и расчёты фандинга по §3.3. Для validation и test
  читаются только метки и признаки наличия, D1 снята поправкой 2. Базы открываются на чтение.
- G2 использует абсолютные значения отношения закрытий linear к spot минус единица за train,
  отдельно печатает обе монеты. Для единственного X в К1 берётся линейно интерполированный
  квантиль по объединению обеих равнодлинных серий 1h. Порог строгий. Проверка
  и формула X применяются до округления. X предназначен для production.
- G3 использует общий Backtester, режим diagnostic_widened из §8, стоп счёта 100% и
  отключённый групповой стоп. Время закрытия свечи и расчёта фандинга трактуется по
  поправке 1. Чистый carry в годовых = (полученный фандинг − комиссии − проскальзывание)
  / начальный капитал × 365 / длительность train в сутках. Начисления со знаком, расходы
  по фактическим объёмам обеих ног, включая выкуп спотовой комиссии. Для открытых групп
  учитывается стоимость taker-выхода на последнем закрытии по поправке 2.
  Переоценка базиса в carry не включается. Неполные данные или техническая ошибка
  останавливают проверку и не разрешают переход к V1.
- Круг считается по группе из двух ног. Терминальная оценка учитывается в сроке удержания
  и числе полных экономических кругов отдельно от фактических закрытий. Длительность —
  от исполнения входа до закрытия либо конца train. G4 использует среднее по группам,
  включая терминальные. Для оборота на единицу номинала книги число кругов делится
  на количество равновесных мест для пар и на длительность в годах. Оборот
  по фактическим закрытиям и с терминальными выходами показывается раздельно.
  Средний суточный фандинг — сумма ставок обеих монет за (начало, конец] / число монет
  / календарные сутки train, включая дни вне рынка. При неположительной ставке окупаемость
  недостижима. G4 проверяется только после G3. Условия остановки и порядок V0 → V1 из §7.

## Воспроизведение

Правила и скрипты зафиксированы в `4af1414` до измерения. Команды ниже выполнялись из
корня рабочей копии в PowerShell. Локальные пути к пакетам можно заменить эквивалентным
окружением из [эталона MR](../../mean-reversion/cycle-2/replay-after-fees.json).
Исходные файлы — копии замороженных баз `data/crypto_bot.db` и `data/funding_basis.db`.
Снимки инструментов берутся из репозитория.

### G0. Полная регрессия и архивный MR

Базовая регрессия на `ef8b6e8`. Пропуски cross_validate относятся к отсутствию решений
после контрольной даты в локальном журнале. XFAIL относится к известному ограничению
поля max_positions у MR. Архивный тест по умолчанию пропущен и проверен отдельно ниже.

```powershell
$env:PYTEST_ADDOPTS='-o addopts=-ra'
$env:PYTHONPATH="C:/Users/User/.codex/worktrees/task7/crypto_bot/logs/mr-deps;$PWD/src;$PWD"
$env:PYTHONUTF8='1'
$env:Path="C:/Pythonpro/crypto_bot/.venv/Scripts;$env:Path"
pytest tests/ -q -n auto --dist worksteal 2>&1 | Tee-Object -FilePath 'logs/g0-regression.txt' -Encoding utf8
"pytest exit: $LASTEXITCODE" | Tee-Object -FilePath 'logs/g0-regression.txt' -Append -Encoding utf8
ruff check src/ 2>&1 | Tee-Object -FilePath 'logs/g0-regression.txt' -Append -Encoding utf8
"ruff exit: $LASTEXITCODE" | Tee-Object -FilePath 'logs/g0-regression.txt' -Append -Encoding utf8
```

```text
bringing up nodes...
bringing up nodes...

........................................................................ [  8%]
........................................................................ [ 17%]
.................................s...................................... [ 25%]
........................................................................ [ 34%]
........................................................................ [ 42%]
........................................................................ [ 51%]
........................................................................ [ 59%]
........................................................................ [ 68%]
..s..........................................sssssssss.................. [ 76%]
........................................................................ [ 85%]
......ssssssss.......................................................... [ 93%]
..............s....................................x...                  [100%]
=========================== short test summary info ===========================
SKIPPED [1] tests\test_reproduce_mr_cycle2.py:26: прогон двух окон walk-forward ~30 мин; включается CRYPTO_BOT_REPRODUCE_MR_CYCLE2=1
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для AVAX/USDT 1h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для BTC/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для ETH/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для SOL/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для BNB/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для XRP/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для ADA/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для AVAX/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для DOGE/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для POL/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для ETH/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для SOL/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для BNB/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для XRP/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для ADA/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для AVAX/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для DOGE/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для POL/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для BTC/USDT 15m после FIX_CUTOFF_MS=1789657200000
XFAIL tests/test_mean_reversion_fields_wired.py::TestFieldsThatAreNotWired::test_max_positions_limits_concurrent_book - варьируется ТОЛЬКО mean_reversion.max_positions; risk.max_open_positions (5) и risk.max_positions (5) зафиксированы. Пик одновременно открытых одинаков при 1 и 5, то есть поле стратегии декоративно — в evaluate_market оно не читается. Риск-лимит этим НЕ затронут: он живёт в risk.* и покрыт отдельно (test_portfolio_constraints.py::test_max_open_positions_caps_the_canonical_book)
826 passed, 20 skipped, 1 xfailed in 295.09s (0:04:55)
pytest exit: 0
All checks passed!
ruff exit: 0
```

Архивный тест на `4af1414`. Первый запуск прервался до получения вердикта.
Повторный запуск использует новую временную БД для каждого окна.
Проверяются контрольные суммы таблиц и дословное совпадение вывода правила решения
с [эталоном после поправки учёта](../../mean-reversion/cycle-2/4-closure.md#поправка-2026-12-11-utc-комиссии-в-эквити).
REJECT в выводе относится к закрытой стратегии MR. Критерий G0 — REPRODUCED.

```powershell
$env:PYTHONIOENCODING="utf-8"
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
$env:CRYPTO_BOT_REPRODUCE_MR_CYCLE2='1'; python -m pytest tests/test_reproduce_mr_cycle2.py -o addopts=-ra -v -s -rA | Tee-Object -FilePath logs/g0-replay.txt
```

```text
============================= test session starts =============================
platform win32 -- Python 3.11.9, pytest-9.1.1, pluggy-1.6.0 -- C:\Pythonpro\crypto_bot\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\User\.codex\worktrees\task8\crypto_bot
configfile: pyproject.toml
plugins: asyncio-1.4.0, xdist-3.8.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 8 items

tests/test_reproduce_mr_cycle2.py::test_mr_cycle2_reproduces_number_for_number reproduced databases: C:\Users\User\AppData\Local\Temp\pytest-of-User\pytest-835\test_mr_cycle2_reproduces_numb0
config snapshot: MISMATCH: 0 из 69 | UNREGISTERED: 0 | ВЕРДИКТ: PASS (exit 0)
instrument specs: bybit_instruments_2026-09-26T0709Z.json, sha256 ok, tradable {'BTC/USDT': True, 'ETH/USDT': True, 'SOL/USDT': True, 'XRP/USDT': True, 'ADA/USDT': True, 'DOGE/USDT': True, 'BNB/USDT': True, 'POL/USDT': True}
validation: 2025-05-10 00:00 .. 2025-11-24 00:00 replayed in 11.1 min
test: 2025-11-24 00:00 .. 2026-09-17 00:00 replayed in 13.4 min
fee accounting reference: 558361c68b35505d93409f2272d8b1d534019820
validation.decisions: 647 rows; SHA-256 matches
validation.equity: 4753 rows; SHA-256 matches
validation.positions: 163 rows; SHA-256 matches
validation.trades: 163 rows; SHA-256 matches
validation.funding_payments: 0 rows; SHA-256 matches
test.decisions: 930 rows; SHA-256 matches
test.equity: 7129 rows; SHA-256 matches
test.positions: 233 rows; SHA-256 matches
test.trades: 233 rows; SHA-256 matches
test.funding_payments: 0 rows; SHA-256 matches
mr_decision_rule.py on the reproduced databases (paths shown as in 4-closure.md):
  метка: production
  validation БД: data/backtests/mr_cycle2_production/validation.db; тиков 4753 (2025-05-10 00:00 .. 2025-11-24 00:00)
  test БД: data/backtests/mr_cycle2_production/test.db; тиков 7129 (2025-11-24 00:00 .. 2026-09-17 00:00)
  test-сегмент: 2025-11-24 00:00 .. 2026-09-17 00:00
    под-окно 1: 2025-11-24 00:00 .. 2026-03-03 00:00  Sharpe = -0.0962
    под-окно 2: 2026-03-03 00:00 .. 2026-06-10 00:00  Sharpe = -0.4225
    под-окно 3: 2026-06-10 00:00 .. 2026-09-17 00:00  Sharpe = 0.0000
  1. Sharpe(test) > 0                                   -0.1854  FAIL
  2. Sharpe(validation) > 0                             -0.2337  FAIL
  3. n_trades(test) >= 200                                  233  PASS
  4. Sharpe > 0 в >= 2 из 3 под-окон                     0 из 3  FAIL
  ВЕРДИКТ (production): REJECT
decision output vs replay-after-fees.json: 12 vs 12 lines, differing 0; exit 1 (expected 1)
VERDICT: REPRODUCED

PASSED
tests/test_reproduce_mr_cycle2.py::test_mr_replay_checks_current_config_snapshot config snapshot: MISMATCH: 0 из 69 | UNREGISTERED: 0 | ВЕРДИКТ: PASS (exit 0)
PASSED
tests/test_reproduce_mr_cycle2.py::test_mr_replay_rejects_old_and_new_snapshot_drift[section_path0-changes0-1] PASSED
tests/test_reproduce_mr_cycle2.py::test_mr_replay_rejects_old_and_new_snapshot_drift[section_path1-changes1-2] PASSED
tests/test_reproduce_mr_cycle2.py::test_mr_replay_rejects_old_and_new_snapshot_drift[section_path2-changes2-1] PASSED
tests/test_reproduce_mr_cycle2.py::test_mr_replay_refuses_to_overwrite_a_historical_snapshot_key[section_path0] PASSED
tests/test_reproduce_mr_cycle2.py::test_mr_replay_refuses_to_overwrite_a_historical_snapshot_key[section_path1] PASSED
tests/test_reproduce_mr_cycle2.py::test_mr_replay_refuses_to_overwrite_a_historical_snapshot_key[section_path2] PASSED

=================================== PASSES ====================================
=========================== short test summary info ===========================
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_cycle2_reproduces_number_for_number
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_replay_checks_current_config_snapshot
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_replay_rejects_old_and_new_snapshot_drift[section_path0-changes0-1]
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_replay_rejects_old_and_new_snapshot_drift[section_path1-changes1-2]
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_replay_rejects_old_and_new_snapshot_drift[section_path2-changes2-1]
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_replay_refuses_to_overwrite_a_historical_snapshot_key[section_path0]
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_replay_refuses_to_overwrite_a_historical_snapshot_key[section_path1]
PASSED tests/test_reproduce_mr_cycle2.py::test_mr_replay_refuses_to_overwrite_a_historical_snapshot_key[section_path2]
======================= 8 passed in 1493.71s (0:24:53) ========================
```

### G1 и G2. История и базис

```powershell
python -m scripts.carry_data_gates | Tee-Object -FilePath logs/g1-g2.txt
```

```text
data sha256=aca93b4615752afdce6647bc4e01c64abec7dc009f9c088b410c0295e611f95c
BTC/USDT spot: launchTime absent
BTC/USDT linear: launchTime 2020-03-15 00:00 UTC
ETH/USDT spot: launchTime absent
ETH/USDT linear: launchTime 2021-03-15 00:00 UTC
schema=12, instrument sha256=dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c
BTC/USDT: 2026-12-10 11:36 UTC collateral=0.98, maintenance=0.0033
BTC/USDT spot 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
BTC/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
train: [2024-01-01 00:00 UTC, 2025-05-10 00:00 UTC); 11880 hourly bars
validation: [2025-05-10 00:00 UTC, 2025-11-24 00:00 UTC); 4752 hourly bars
test: [2025-11-24 00:00 UTC, 2026-09-17 00:00 UTC); 7128 hourly bars
BTC/USDT linear funding: 2991; 2023-12-25 00:00 UTC to 2026-09-16 16:00 UTC; gaps 0; edge gap 0; duplicates 0; off-grid 0; missing markPrice 2991/2991 (100.0%)
ETH/USDT: 2026-12-10 11:36 UTC collateral=0.98, maintenance=0.0033
ETH/USDT spot 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
ETH/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
ETH/USDT linear funding: 2991; 2023-12-25 00:00 UTC to 2026-09-16 16:00 UTC; gaps 0; edge gap 0; duplicates 0; off-grid 0; missing markPrice 2991/2991 (100.0%)
G1 PASS
taker spot=10, linear=5.5, slippage=2 bps/side/leg, round trip=39 bps
BTC/USDT train: 11880 h at 1h, q99.99=0.2612206936%, max=0.3410041761%
ETH/USDT train: 11880 h at 1h, q99.99=0.3346153133%, max=0.3925469437%
pooled observations=23760, q99.99=0.3335011351%, max=0.3925469437%
G2 PASS: production group_stop_fraction=0.010570022702678636
```

### G3 и G4. Экономика на train

Команда заново проверяет журналы G0, снимки, временные сетки и базис.
В строках оборота число кругов в год нормировано на одно место для пары.
Число фактических закрытий приведено суммарно по обеим монетам.

```powershell
python -m scripts.carry_economics | Tee-Object -FilePath logs/gates.txt
```

```text
G0 PASS
data sha256=aca93b4615752afdce6647bc4e01c64abec7dc009f9c088b410c0295e611f95c
BTC/USDT spot: launchTime absent
BTC/USDT linear: launchTime 2020-03-15 00:00 UTC
ETH/USDT spot: launchTime absent
ETH/USDT linear: launchTime 2021-03-15 00:00 UTC
schema=12, instrument sha256=dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c
BTC/USDT: 2026-12-10 11:36 UTC collateral=0.98, maintenance=0.0033
BTC/USDT spot 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
BTC/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
train: [2024-01-01 00:00 UTC, 2025-05-10 00:00 UTC); 11880 hourly bars
validation: [2025-05-10 00:00 UTC, 2025-11-24 00:00 UTC); 4752 hourly bars
test: [2025-11-24 00:00 UTC, 2026-09-17 00:00 UTC); 7128 hourly bars
BTC/USDT linear funding: 2991; 2023-12-25 00:00 UTC to 2026-09-16 16:00 UTC; gaps 0; edge gap 0; duplicates 0; off-grid 0; missing markPrice 2991/2991 (100.0%)
ETH/USDT: 2026-12-10 11:36 UTC collateral=0.98, maintenance=0.0033
ETH/USDT spot 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
ETH/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
ETH/USDT linear funding: 2991; 2023-12-25 00:00 UTC to 2026-09-16 16:00 UTC; gaps 0; edge gap 0; duplicates 0; off-grid 0; missing markPrice 2991/2991 (100.0%)
G1 PASS
taker spot=10, linear=5.5, slippage=2 bps/side/leg, round trip=39 bps
BTC/USDT train: 11880 h at 1h, q99.99=0.2612206936%, max=0.3410041761%
ETH/USDT train: 11880 h at 1h, q99.99=0.3346153133%, max=0.3925469437%
pooled observations=23760, q99.99=0.3335011351%, max=0.3925469437%
G2 PASS: production group_stop_fraction=0.010570022702678636
G3 V0 diagnostic_widened: train 2024-01-01 00:00 UTC .. 2025-05-10 00:00 UTC, 495 days
funding=2032.741827 USDT, settlements=2970, commissions=39.85411361 USDT, slippage=10.28464267 USDT
annual carry=14.6191943576%, minimum margin buffer=8526.11245271836 USDT, minimum quote balance=539.6896692955997 USDT, halted=False
actual closes=0, terminal closes=2, economic round trips=2, mean holding=11879 h (1h)
G3 V0 PASS
terminal BTC/USDT: 2024-01-01 01:00 UTC .. 2025-05-10 00:00 UTC, 11879 h (1h)
terminal ETH/USDT: 2024-01-01 01:00 UTC .. 2025-05-10 00:00 UTC, 11879 h (1h)
mean holding=11879 h (1h) = 494.9583333 days
actual turnover=0 round trips/year, annual cost=0.0000000000%
turnover with terminal exits=0.7373737374 round trips/year, annual cost=0.2875757576%
round-trip cost=0.3900000000% per unit pair notional, daily funding=0.0280428899%
break-even holding=13.90726852 days, required mean=41.72180557 days
G4 PASS
PASS G0–G4: V0
```

### Повторная регрессия со скриптами Task 8

В том же окружении на `4af1414`, без переменной включения отдельного теста MR.

```powershell
$env:CRYPTO_BOT_REPRODUCE_MR_CYCLE2=$null
git rev-parse HEAD
python -c "import sys, numpy, pandas, crypto_bot; print(sys.executable, numpy.__version__, pandas.__version__, crypto_bot.__file__)"
ruff check src/
$srcExit = $LASTEXITCODE
ruff check scripts/carry_data_gates.py scripts/carry_economics.py tests/test_carry_data_gates.py tests/test_carry_economics.py
$scriptsExit = $LASTEXITCODE
pytest tests/ -q -n auto --dist worksteal
"pytest exit: $LASTEXITCODE, src ruff exit: $srcExit, scripts ruff exit: $scriptsExit"
```

```text
4af1414f535a04bbd2611e6966f7a9e466e38250
C:\Pythonpro\crypto_bot\.venv\Scripts\python.exe 2.3.5 2.2.3 C:\Users\User\.codex\worktrees\task8\crypto_bot\src\crypto_bot\__init__.py
All checks passed!
All checks passed!
bringing up nodes...
bringing up nodes...

........................................................................ [  8%]
..................................s..................................... [ 16%]
........................................................................ [ 24%]
........................................................................ [ 33%]
........................................................................ [ 41%]
........................................................................ [ 49%]
........................................................................ [ 57%]
........................................................................ [ 66%]
....................................s...........................ssssssss [ 74%]
s....................................................................... [ 82%]
..............................................................ssssssss.. [ 91%]
.............................s......................................x... [ 99%]
.....                                                                    [100%]
=========================== short test summary info ===========================
SKIPPED [1] tests\test_reproduce_mr_cycle2.py:26: прогон двух окон walk-forward ~30 мин; включается CRYPTO_BOT_REPRODUCE_MR_CYCLE2=1
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для AVAX/USDT 1h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для BTC/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для ETH/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для SOL/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для BNB/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для XRP/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для ADA/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для AVAX/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для DOGE/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для POL/USDT 4h после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для ETH/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для SOL/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для BNB/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для XRP/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для ADA/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для AVAX/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для DOGE/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для POL/USDT 15m после FIX_CUTOFF_MS=1789657200000
SKIPPED [1] tests\test_backtest\test_cross_validate.py:148: нет живых данных для BTC/USDT 15m после FIX_CUTOFF_MS=1789657200000
XFAIL tests/test_mean_reversion_fields_wired.py::TestFieldsThatAreNotWired::test_max_positions_limits_concurrent_book - варьируется ТОЛЬКО mean_reversion.max_positions; risk.max_open_positions (5) и risk.max_positions (5) зафиксированы. Пик одновременно открытых одинаков при 1 и 5, то есть поле стратегии декоративно — в evaluate_market оно не читается. Риск-лимит этим НЕ затронут: он живёт в risk.* и покрыт отдельно (test_portfolio_constraints.py::test_max_open_positions_caps_the_canonical_book)
848 passed, 20 skipped, 1 xfailed in 325.16s (0:05:25)
pytest exit: 0, src ruff exit: 0, scripts ruff exit: 0
```
