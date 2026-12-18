# Task 1 · проверка учёта

2026-12-18 · [план](../plan.md) · [гипотеза](1-hypothesis-and-decision-rule.md)

Task 0 утверждён. Task 1 пройдена на синтетике и регрессии. Новая стратегия
не подключена. Тесты используют общий portfolio-исполнитель и штатную модель тестового
стенда. Это не проверка будущего профиля издержек. В таблице приведены имена функций
из [тестов учёта](../../../../tests/test_simulation/test_funding_accounting.py).

| Пункт | Проверяемое свойство | Тест |
|---|---|---|
| F0 | Источник данных передаётся каждому окну независимо от пустой БД результатов | test_fetch_funding_source_reads_the_data_db, test_every_walk_forward_window_gets_the_funding_source, test_single_window_hands_the_funding_source_to_the_backtester |
| F1 | Повторный тик не начисляет повторно, на развороте платёж принадлежит предыдущей позиции | test_each_settlement_is_credited_once, test_linear_reversal_settlement_and_terminal_equity |
| F2 | Закрытие сохраняет платёж, знак соответствует стороне и ставке | test_closed_position_keeps_its_funding, test_linear_reversal_settlement_and_terminal_equity |
| F3 | Комиссия входа сразу в капитале, начисление до решения, остаток оценён с выходом | test_equity_counts_funding_of_open_positions, test_tick_credits_funding_before_it_decides, test_terminal_equity_without_closed_trades |
| F4 | Номинал в USDT по количеству и mark, иначе по закрытию нужной свечи | test_notional_is_quantity_times_price, test_mark_price_of_the_event_sets_the_notional, test_settlement_without_mark_price_is_priced_by_that_bar |
| F5 | Уникальность пары позиция и момент расчёта, сверка с обратным знаком журнала | test_duplicate_funding_payment_is_rejected, test_linear_reversal_settlement_and_terminal_equity |

В сценарии разворота на 1h обе начальные стороны проверяются отдельно. На входе
событие исключено, на развороте ставка отрицательна, на правой границе положительна.
Независимая сверка использует реальные размеры ног, разности цен синтетических свечей,
комиссии за оба входа, один выход и оценку остатка. Терминальная оценка не закрывает
позицию в БД. Проверка вызывает методы учёта напрямую. Полный цикл решений стратегии
через фабрику остаётся для Task 4.

## Сводка без закрытий до исправления (2a0c1f0)

[Источник](../../../../src/crypto_bot/simulation/pnl.py) возвращает пустой PnLSummary
при отсутствии закрытых позиций. Воспроизведение в окружении плана из корня проекта
с текущими src и корнем в PYTHONPATH. В выводе delta — изменение капитала в USDT.

~~~powershell
@'
from tempfile import TemporaryDirectory
from pathlib import Path
from tests.test_simulation.test_funding_accounting import _backtester, _rising, _events, _open, T0, HOUR, Side, CompositeCostModel
s="BTC/USDT"
end=T0+8*HOUR
with TemporaryDirectory() as tmp:
    bt=_backtester(Path(tmp),{s:_rising(8)},T0,end,funding_source=_events(s,{end:-0.0002}))
    ex=bt._executor
    ex._costs=CompositeCostModel.bybit_perp_default()
    def report():
        t=ex.tracker
        print("ticks",len(t.equity_history),"open",len(t.open_symbols()),"closed",t.get_summary().total_trades,"summary",t.get_summary().total_pnl_abs,"delta",round(t.equity_history[-1][1]-t.initial_equity,6) if t.equity_history else None)
    report()
    bt._record_equity(T0+HOUR)
    report()
    _open(ex,s,Side.LONG,0.1,101,T0+2*HOUR)
    for h in range(2,9):
        bt._accrue_funding(T0+h*HOUR)
        bt._record_equity(T0+h*HOUR,terminal=h==8)
    report()
    bt._db.close()
'@ | python -
~~~

~~~text
ticks 0 open 0 closed 0 summary 0.0 delta None
ticks 1 open 0 closed 0 summary 0.0 delta 0.0
ticks 8 open 1 closed 0 summary 0.0 delta 57.558416
~~~

В d116eb7 сохранены показатели закрытых сделок и добавлены equity_ticks, open_positions,
account_pnl_abs, account_pnl_pct и account_max_drawdown_pct. До первого тика показатели
счёта равны None. После него они вычисляются по тем же отметкам, которые бэктестер
пишет в таблицу equity. Для итогового решения читать её непосредственно.
Внутренний equity_history содержит также записи при закрытиях по системному времени.
Штатный sharpe_from_returns отбрасывает крупные изменения, а subwindow_sharpes
относит пограничную точку к следующему интервалу. Эти функции без изменений для
решения по новой гипотезе непригодны.

## Что блокирует перенос результатов на профиль стратегии

- В [исполнителе](../../../../src/crypto_bot/simulation/portfolio_executor.py)
  вход и выход проверены отдельно с моделью funding_carry_linear. В Task 4 подключить
  её через общую фабрику только для нового профиля.
- После закрытия PnLTracker пересчитывает current_equity по реализованному результату.
  Перед входами проверить единую базу с переоценкой оставшихся ног.
- В [бэктестере](../../../../src/crypto_bot/simulation/backtester.py) исключение в pipeline
  может только попасть в лог. В исследовательском профиле такой прогон недействителен.
- Перед измерениями требуется проверить полный профиль издержек, аварийный стоп и
  соответствие записанной часовой сетки. Синтетическая сверка не даёт допуска к данным.

## Регрессия 2026-12-18

Все тесты матрицы прошли на общем стенде. Сначала Windows отклонила os.link
в предыдущем загрузчике терминального события. В scripts/carry_terminal.py для Windows
использовано переименование в пределах одного тома с отказом при существующем файле.
Публикация на POSIX сохранена. Повторный запуск с копией локальной БД из исходного
worktree для cross_validate и новыми синтетическими тестами. Команды и конец stdout
из корня рабочей копии. Полные журналы локально в logs/fc-regression.txt и logs/fc-recheck.txt.

~~~powershell
$env:PYTEST_ADDOPTS='-o addopts=-ra'
$env:PYTHONPATH="C:/Users/User/.codex/worktrees/task7/crypto_bot/logs/mr-deps;$PWD/src;$PWD"
$env:PYTHONUTF8='1'
$env:Path="C:/Pythonpro/crypto_bot/.venv/Scripts;$env:Path"
pytest tests/ -q -n auto --dist worksteal
"pytest exit: $LASTEXITCODE"
ruff check src/
"ruff exit: $LASTEXITCODE"
~~~

~~~text
873 passed, 20 skipped, 1 xfailed in 306.73s (0:05:06)
pytest exit: 0
All checks passed!
ruff exit: 0
~~~

## Итог Task 1

test_carry_execution_costs_match_terminal_mark сверяет long и short при ребалансе,
аварийном выходе и оценке остатка без закрытия. Ожидание независимо вычисляется
из количества, исходных цен, направления исполнения, ставки и параметров поправки 2.
Проверены знак журнала, фактическая цена выхода в SQLite, входная комиссия,
равенство результата условного и фактического выхода. Прежние модели по умолчанию
сохранены. Это проверка исполнения аварийного выхода, срабатывание по порогу и
поведение после него проверяются при подключении стратегии в Task 4.

Повтор тех же команд после исправлений, конец stdout из logs/fc-task1.txt.

~~~text
880 passed, 20 skipped, 1 xfailed in 263.64s (0:04:23)
pytest exit: 0
All checks passed!
ruff exit: 0
~~~
