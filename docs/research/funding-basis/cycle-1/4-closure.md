# Funding/basis V0 · Итог исторического walk-forward

2026-12-17, Новосибирск. **REJECT.** В [регистрации](3-preregistration.md) требуется выполнение всех условий C1–C7.
Доходность на капитал ниже порога 8% годовых и на validation (C1), и на test (C2).
На test сам фандинг после комиссий и проскальзывания также ниже порога (C4).
Все части test прибыльны, риск укладывается в лимиты и HAC-t проходит порог.
Этого недостаточно для принятия гипотезы. Стопы не срабатывали, снятие ограничений результата не изменило.

По [правилу форварда](3-preregistration.md#форвард) Task 11 не запускается.
V1 исключён после прохождения G3 вариантом V0. Окно раскрыто, параметры после прогона не менялись.
Вывод относится к BTC и ETH, этому периоду и модели исполнения К1. Историческая симуляция
не проверяет одновременность исполнения ног в реальной торговле или риск биржи.

## Решение одной командой

Из корня рабочей копии с сохранёнными базами. Ниже фактический stdout. Код 1 означает штатный REJECT.

~~~powershell
python -m scripts.carry_decision_rule --label production --db-dir data/backtests/carry_cycle1_production --terminal-funding data/carry_terminal.json
~~~

~~~text
Profile: production
validation (198 days, 1h): R_ann=6.5102275779%, MaxDD=0.4282810747%, min margin buffer=8281.2056531280 USDT, min cash=505.6008025705 USDT, group stops=0, halted=False
test (297 days, 1h): R_ann=1.3975157783%, MaxDD=0.1956245677%, min margin buffer=9288.0557008474 USDT, min cash=559.9540024902 USDT, group stops=0, halted=False
test: funding=149.4400051703, fees=27.3624475217, slippage=7.0601890158 USDT, annual carry=1.4135131162%
test subwindows: 0.3979120425%, 0.1466606352%, 0.5873263434%
test: HAC-t=3.2730745904, lag=5 days, open days=297/297
C1: FAIL
C2: FAIL
C3: PASS
C4: FAIL
C5: PASS
C6: PASS
C7: PASS
VERDICT: REJECT
~~~

### Диагностика, код 0

~~~powershell
python -m scripts.carry_decision_rule --label diagnostic_widened --db-dir data/backtests/carry_cycle1_diagnostic_widened --terminal-funding data/carry_terminal.json
~~~

~~~text
Profile: diagnostic_widened
validation (198 days, 1h): R_ann=6.5102275779%, MaxDD=0.4282810747%, min margin buffer=8281.2056531280 USDT, min cash=505.6008025705 USDT, group stops=0, halted=False
test (297 days, 1h): R_ann=1.3975157783%, MaxDD=0.1956245677%, min margin buffer=9288.0557008474 USDT, min cash=559.9540024902 USDT, group stops=0, halted=False
test: funding=149.4400051703, fees=27.3624475217, slippage=7.0601890158 USDT, annual carry=1.4135131162%
test subwindows: 0.3979120425%, 0.1466606352%, 0.5873263434%
test: HAC-t=3.2730745904, lag=5 days, open days=297/297
C1: FAIL
C2: FAIL
C3: PASS
C4: FAIL
C5: PASS
C6: PASS
C7: PASS
DIAGNOSTIC ONLY: excluded from production verdict
~~~

## Почему общая сводка показывает нули

[Общая сводка](../../../../src/crypto_bot/simulation/pnl.py#L195) возвращает пустой PnLSummary,
если нет закрытых позиций. В каждом окне обе пары оставались открытыми. Поэтому строки
«0 trades» и «NOT ENOUGH DATA» в stdout ниже не измеряют доходность carry.
[Правило](../../../../scripts/carry_decision_rule.py) читает часовую эквити с расходами
на выход на границе окна и фактические платежи. Проверка ниже восстанавливает конечный
капитал отдельно по ценам исполнений и закрытиям часовых свечей. Каждое окно начинается заново.

Вывод по порядку — профиль, окно, (всего ног, закрытых ног), число платежей,
полученный фандинг в USDT, конечный капитал в USDT, остаток сверки в USDT.
Для спота комиссия покупки удержана в монете. Для шорта учитываются обе комиссии в USDT.
Проверяем уникальность платежей и целостность SQLite. Хеш исходной базы после прогона
совпадает с [Task 4](data-g1.md).

~~~powershell
@'
from pathlib import Path
import sqlite3, math, hashlib
def read(p):
    return sqlite3.connect(Path(p).resolve().as_uri()+'?mode=ro', uri=True)
src = read('data/funding_basis.db')
for profile in ('production','diagnostic_widened'):
    for segment in ('train','validation','test'):
        path = Path('data/backtests/carry_cycle1_'+profile,segment+'.db')
        db = read(path)
        assert db.execute('pragma integrity_check').fetchall()==[('ok',)]
        end,equity = db.execute('select ts_ms,equity from equity order by ts_ms desc limit 1').fetchone()
        rows = db.execute('select position_id,funding_time_ms,amount from funding_payments').fetchall()
        assert rows and len(set((p,t) for p,t,a in rows))==len(rows)
        funding = -math.fsum(a for p,t,a in rows)
        net = 10000.
        for pid,sym,mkt,q in db.execute('select id,symbol,market,size from positions'):
            fills = db.execute('select size,price from trades where position_id=? order by id',(pid,)).fetchall()
            assert len(fills) in (1,2)
            gross,entry = fills[0]
            spot = mkt=='spot'
            if len(fills)==2:
                qty,exit_price = fills[1]
                assert math.isclose(qty,q)
            else:
                mark, = src.execute("select close from candles where symbol=? and market=? and timeframe='1h' and ts_ms=?",(sym,mkt,end-3600000)).fetchone()
                exit_price = mark*(0.9998 if spot else 1.0002)
            if spot:
                net += q*exit_price*0.999 - gross*entry
            else:
                net += q*(entry-exit_price) - q*(entry+exit_price)*0.00055
        error = equity-net-funding
        print(profile,segment,db.execute('select count(*),count(closed_at_ms) from positions').fetchone(),len(rows),f'{funding:.8f}',f'{equity:.8f}',f'{error:.3e}')
        assert abs(error)<1e-7
        db.close()
print('archive',hashlib.sha256(Path('data/funding_basis.db').read_bytes()).hexdigest())
'@ | python -
~~~

~~~text
production train (4, 0) 2970 2032.74182671 11998.43190256 4.775e-12
production validation (4, 0) 1188 384.06026835 10348.05787631 1.364e-12
production test (4, 0) 1782 149.44000517 10113.56844478 9.095e-13
diagnostic_widened train (4, 0) 2970 2032.74182671 11998.43190256 4.775e-12
diagnostic_widened validation (4, 0) 1188 384.06026835 10348.05787631 1.364e-12
diagnostic_widened test (4, 0) 1782 149.44000517 10113.56844478 9.095e-13
archive aca93b4615752afdce6647bc4e01c64abec7dc009f9c088b410c0295e611f95c
~~~

## Воспроизведение

Коммит `3fc749db883cd849390c5121aaa2de00f63d32d7` по `git rev-parse HEAD`.
Команда `git diff 88c454c HEAD` дала пустой вывод. Снимки, окружение и пути входных данных
описаны в [Task 8](2-gates.md) и [Task 9](3-preregistration.md).
Все три проверки выполнены на этом коммите до запроса последних начислений.
preregistration-guardian — PASS, cost-gate-auditor — MATCH, regression-guardian — G0 PASS.
Полные журналы допуска приведены в приложении. Первый вызов carry_economics до появления
журналов остановился с G0 ERROR: FileNotFoundError. После завершения G0 проверка пройдена.

### Граница окна

По [поправке 5](1-hypothesis-and-decision-rule.md) добавлены только последние начисления.
Оба профиля прочитали один файл с проверкой SHA-256 перед каждым запуском.
При повторном чтении использовать сохранённый файл. Загрузка предназначена для новой рабочей копии без файла начислений и каталогов обоих профилей.

~~~powershell
python -m scripts.carry_terminal --output data/carry_terminal.json
~~~

~~~text
BTC/USDT linear funding: 1; 2026-09-17 00:00 UTC to 2026-09-17 00:00 UTC; gaps 0; edge gap 0; duplicates 0; off-grid 0; missing markPrice 1/1 (100.0%)
ETH/USDT linear funding: 1; 2026-09-17 00:00 UTC to 2026-09-17 00:00 UTC; gaps 0; edge gap 0; duplicates 0; off-grid 0; missing markPrice 1/1 (100.0%)
2026-09-17 00:00 UTC: 2 settlements, sha256=a5e58143cc48fcaa15c4cef90b59255cc8e09694d5c1a1cfdb4aec30bc1e2ba5
~~~

`Get-Content data/carry_terminal.json` для восстановления точных байтов (UTF-8 без BOM, один LF в конце)

~~~json
{"events": [{"funding_rate": 5.959e-05, "funding_time_ms": 1789603200000, "mark_price": null, "symbol": "BTC/USDT"}, {"funding_rate": 4.67e-05, "funding_time_ms": 1789603200000, "mark_price": null, "symbol": "ETH/USDT"}], "source": "https://api.bybit.com/v5/market/funding/history"}
~~~

### Production · код 0

~~~powershell
python -m scripts.walk_forward --config config/funding_basis.yaml --carry-profile production --mode portfolio --symbols BTC/USDT ETH/USDT --timeframe 1h --three-way --split 0.5 --validation-split 0.2 --enable-funding --db data/funding_basis.db --terminal-funding data/carry_terminal.json --start 2024-01-01 --end 2026-09-17 --db-dir data/backtests/carry_cycle1_production --instrument-snapshot data/instruments/bybit_instruments_2026-10-06T0742Z.json --instrument-snapshot-sha256 dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c
~~~

~~~text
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
  Pinned window: start=2024-01-01 end=2026-09-17 (UTC, end exclusive)
  Mode: portfolio  Strategy: cash_and_carry_v0
  Train window: 2024-01-01 00:00 -> 2025-05-10 00:00 (11880 bars)
  Validation window: 2025-05-10 00:00 -> 2025-11-24 00:00 (4752 bars)
  Test window:  2025-11-24 00:00 -> 2026-09-17 00:00 (7128 bars)
  Train:      0 trades, PnL=0.00%, Sharpe=0.00, WinRate=0.0%, MaxDD=0.00%
  Validation: 0 trades, PnL=0.00%, Sharpe=0.00, WinRate=0.0%, MaxDD=0.00%
  Test:       0 trades, PnL=0.00%, Sharpe=0.00, WinRate=0.0%, MaxDD=0.00%
  Hint:   NOT ENOUGH DATA (train=0 trades, test=0 trades)
~~~

### Diagnostic_widened · код 0

~~~powershell
python -m scripts.walk_forward --config config/funding_basis.yaml --carry-profile diagnostic_widened --mode portfolio --symbols BTC/USDT ETH/USDT --timeframe 1h --three-way --split 0.5 --validation-split 0.2 --enable-funding --db data/funding_basis.db --terminal-funding data/carry_terminal.json --start 2024-01-01 --end 2026-09-17 --db-dir data/backtests/carry_cycle1_diagnostic_widened --instrument-snapshot data/instruments/bybit_instruments_2026-10-06T0742Z.json --instrument-snapshot-sha256 dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c
~~~

~~~text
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
  Pinned window: start=2024-01-01 end=2026-09-17 (UTC, end exclusive)
  Mode: portfolio  Strategy: cash_and_carry_v0
  Train window: 2024-01-01 00:00 -> 2025-05-10 00:00 (11880 bars)
  Validation window: 2025-05-10 00:00 -> 2025-11-24 00:00 (4752 bars)
  Test window:  2025-11-24 00:00 -> 2026-09-17 00:00 (7128 bars)
  Train:      0 trades, PnL=0.00%, Sharpe=0.00, WinRate=0.0%, MaxDD=0.00%
  Validation: 0 trades, PnL=0.00%, Sharpe=0.00, WinRate=0.0%, MaxDD=0.00%
  Test:       0 trades, PnL=0.00%, Sharpe=0.00, WinRate=0.0%, MaxDD=0.00%
  Hint:   NOT ENOUGH DATA (train=0 trades, test=0 trades)
~~~

Оба запуска используют 1h. Число свечей в каждой строке окна равно длительности в часах,
явные границы UTC и длительности приведены в G1 ниже.

## Приложение. Допуск перед запуском

Окружение PowerShell по протоколу Task 8. Снимок проверен строго, приведён конец вывода.
Для G0 сохранены stdout регрессии, коды выхода pytest и ruff и вывод отдельного воспроизведения.
Пропуски cross_validate связаны с отсутствием живых данных, известный XFAIL относится к MR.
Отдельное воспроизведение MR выполнено с явным включением. Его REJECT относится к архивному циклу.

~~~powershell
$env:PYTEST_ADDOPTS='-o addopts=-ra'
$env:PYTHONPATH="C:/Users/User/.codex/worktrees/task7/crypto_bot/logs/mr-deps;$PWD/src;$PWD"
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
$env:Path="C:/Pythonpro/crypto_bot/.venv/Scripts;$env:Path"
$env:CRYPTO_BOT_REPRODUCE_MR_CYCLE2=$null
python scripts/check_config_snapshot.py docs/research/funding-basis/cycle-1/3-preregistration.md --config config/funding_basis.yaml --strict-unregistered
~~~

~~~text
MISMATCH: 0 из 125
UNREGISTERED: 0

ВЕРДИКТ: PASS
~~~

~~~powershell
pytest tests/ -q -n auto --dist worksteal 2>&1 | Tee-Object logs/g0-regression.txt -Encoding utf8
"pytest exit: $LASTEXITCODE" | Add-Content logs/g0-regression.txt -Encoding utf8
ruff check src/ | Tee-Object logs/g0-regression.txt -Append -Encoding utf8
"ruff exit: $LASTEXITCODE" | Add-Content logs/g0-regression.txt -Encoding utf8
~~~

~~~text
bringing up nodes...
bringing up nodes...

........................................................................ [  8%]
.....................................................s.................. [ 16%]
........................................................................ [ 24%]
........................................................................ [ 32%]
........................................................................ [ 40%]
........................................................................ [ 48%]
........................................................................ [ 56%]
...............................................................s........ [ 64%]
........................................................................ [ 72%]
sssssssss............................................................... [ 80%]
.........................................ssssssss....................... [ 88%]
..............................................................s......... [ 96%]
.....................x.....                                              [100%]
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
870 passed, 20 skipped, 1 xfailed in 300.33s (0:05:00)
pytest exit: 0
All checks passed!
ruff exit: 0
~~~

~~~powershell
$env:CRYPTO_BOT_REPRODUCE_MR_CYCLE2='1'
python -m pytest tests/test_reproduce_mr_cycle2.py -o addopts=-ra -v -s -rA | Tee-Object logs/g0-replay.txt
$env:CRYPTO_BOT_REPRODUCE_MR_CYCLE2=$null
~~~

~~~text
============================= test session starts =============================
platform win32 -- Python 3.11.9, pytest-9.1.1, pluggy-1.6.0 -- C:\Pythonpro\crypto_bot\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\User\.codex\worktrees\task10\crypto_bot
configfile: pyproject.toml
plugins: asyncio-1.4.0, xdist-3.8.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 8 items

tests/test_reproduce_mr_cycle2.py::test_mr_cycle2_reproduces_number_for_number reproduced databases: C:\Users\User\AppData\Local\Temp\pytest-of-User\pytest-838\test_mr_cycle2_reproduces_numb0
config snapshot: MISMATCH: 0 из 69 | UNREGISTERED: 0 | ВЕРДИКТ: PASS (exit 0)
instrument specs: bybit_instruments_2026-09-26T0709Z.json, sha256 ok, tradable {'BTC/USDT': True, 'ETH/USDT': True, 'SOL/USDT': True, 'XRP/USDT': True, 'ADA/USDT': True, 'DOGE/USDT': True, 'BNB/USDT': True, 'POL/USDT': True}
validation: 2025-05-10 00:00 .. 2025-11-24 00:00 replayed in 8.9 min
test: 2025-11-24 00:00 .. 2026-09-17 00:00 replayed in 14.1 min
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
======================= 8 passed in 1394.99s (0:23:14) ========================
~~~

~~~powershell
python -m scripts.carry_economics
~~~

~~~text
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
~~~
