# Бэклог — открытые пункты платформы

**Частичная ревизия перед Funding Carry:** 2026-12-18. Единственное место, где собраны известные открытые пункты. Новый
пункт добавляется сюда с источником; закрытый — удаляется в том же PR, где его закрыли.
Бывший раздел 8 `audit.md`; из него удалены закрытые пункты «Replace CSM strategy»
(проверены два цикла MR) и «Full walk-forward test» (walk-forward работает, им прогнан цикл 2 MR).

---

## Блокирует paper / live

1. **На portfolio-пути нет закрытия позиций в живом оркестраторе.** В
   `orchestrator_portfolio.py` закрытие одно — `_sim_check_positions`, и оно вызывает
   `executor.check_positions(...)`, которого у `PortfolioExecutor` нет (есть только
   `check_positions_range`). `AttributeError` ловится в `price_simulator.py` и логируется
   каждую секунду, пока есть открытые позиции. Касается любой portfolio-стратегии, не только MR.
   Смежно: post-only заявки в живом оркестраторе не обрабатывает никто —
   `process_post_only_entries` / `exits` вызываются только из бэктестера.
   Candidate-режим (single-timeframe) закрывает штатно через `SignalExecutor.check_positions`.
   Фандинг живой portfolio-оркестратор не начисляет вовсе: `accrue_funding` вызывает только
   бэктестер, и эквити paper-режима funding-стратегии будет без её дохода. При подключении: если
   позиции восстанавливаются из БД после рестарта, `PaperPosition.funding_through_ms` нужно
   восстанавливать из `funding_payments` — иначе первый тик повторит записанный расчёт и упадёт на
   уникальном индексе v11. Источник — ревью миграции v11 при
   [Task 1](../research/funding-basis/plan.md#task-1--учёт-фандинга-f0f5--m--pr-a) плана funding/basis.

2. **Полнота фандинга зависит от источника.**
   - Для BTC и ETH в funding/basis есть [отдельный архив](../research/funding-basis/cycle-1/data-g1.md)
     и [последние начисления](../research/funding-basis/cycle-1/4-closure.md).
     Для [межсекционного carry](../research/funding-carry/plan.md) требуется своя проверка G1.
   - В архивной `data/crypto_bot.db` в `funding_rates` — только 2024-01-01 00:00 … 2024-02-01 00:00, восемь символов по 94
     события, у POL/USDT ни одного (приложение A документа Task 0 межсекционного carry). Для последующих окон эта БД
     не обеспечивает полного учёта фандинга.
   - Учёт фандинга исправлен (F0–F5, Task 1 плана funding/basis). Все walk-forward прогоны до
     исправления шли без фандинга, в том числе на январе 2024: вердикты CSM и MR получены без него.
   - Перед решением о реальном капитале нужна валидация модели фандинга на пересекающихся данных
     (план MR, Task 9).

   Источник — [раздел 0.2](../research/funding-carry/cycle-1/1-hypothesis-and-decision-rule.md#02-не-переиспользуется-без-изменений--вопреки-брифу)
   и [приложение A](../research/funding-carry/cycle-1/1-hypothesis-and-decision-rule.md#приложение-a-покрытие-данных--только-счётчики-и-метки-времени)
   документа `funding-carry/cycle-1/1-hypothesis-and-decision-rule.md`.

## Не блокирует

3. **Отказ исполнителя не виден в журнале решений.** Спецификации инструментов бэктест теперь
   берёт из снимка, закреплённого по sha256, и портфельный walk-forward без снимка не стартует
   (план funding/basis, Task 3). Раньше вселенная зависела от живого ответа API: расхождение
   874 и 885 спецификаций — список testnet против mainnet
   ([поправка 3](../research/mean-reversion/cycle-2/1-signal-definition.md#поправка-3-2026-09-27-кэш-спецификаций-2026-09-25--список-testnet-а-не-ответ-mainnet)
   к `cycle-2/1-signal-definition.md`). Открытым остаётся другое: `PortfolioExecutor.open_position`
   молча отвергает символ без спецификации или до его запуска.
   Отказ не виден в журнале решений: бэктестер результат `open_position` не читает
   (`simulation/backtester.py:614–620`). Так же молча проходит отказ по глобальному
   `risk.max_open_positions` — ограничению исполнителя, закреплённому
   `tests/test_portfolio_constraints.py`, — и книга больше этого лимита урезается без следа.
   Источник — E2 в
   [разделе 0.2](../research/funding-carry/cycle-1/1-hypothesis-and-decision-rule.md#02-не-переиспользуется-без-изменений--вопреки-брифу)
   документа `funding-carry/cycle-1/1-hypothesis-and-decision-rule.md`.

4. **Пустая сводка при отсутствии закрытий.** В [Task 10](../research/funding-basis/cycle-1/4-closure.md)
   открытые позиции меняли капитал, но `PnLTracker.get_summary` вернул нули. Проверять сводку
   на книге без закрытий и отдельно на пустой книге. Число закрытий и доходность счёта
   должны выводиться независимо.

   **`PnLSummary.sharpe_ratio` — не тот ряд и не те единицы.** `PnLTracker.close_position`
   дописывает в `equity_history` запись с настенным временем и эквити без нереализованного PnL
   остальных позиций; эквити пишется на каждом тике (часовые доходности), а множитель —
   дневной `sqrt(365)`. Знак не искажается, величина — примерно годовой Sharpe, делённый на
   `sqrt(24)`. Вердикт цикла 2 MR поэтому считался по таблице `equity` БД прогона
   (`scripts/mr_decision_rule.py`). Источник —
   [раздел 8](../research/mean-reversion/cycle-2/3-preregistration.md#8-известные-свойства-и-ограничения--раскрытие-не-гейты)
   `cycle-2/3-preregistration.md`.

5. **time-stop сдвигается на интервал каденции при post-only входе.** `opened_at` пишется
   временем исполнения лимитной заявки, то есть не раньше чем через бар после тика решения.
   При `rebalance_hours > 1` проверка на тике `T + max_holding` видит возраст на бар меньше, и
   выход уезжает на следующий тик (так в v4 вышло 60 ч вместо 48). При каденции в один бар и
   рыночном входе не возникает. Механизм установлен чтением кода —
   [раздел 8](../research/mean-reversion/cycle-2/1-signal-definition.md#8-открытые-пункты-handoff--статус-в-этом-цикле)
   `cycle-2/1-signal-definition.md`.

6. **Объявленные, но не действующие настройки.**
   - корреляционный фильтр инертен для market-стратегий: бэктестер передаёт риск-движку
     `cross_section = None`, а `_apply_correlation_filter` при `features is None` пропускает всех;
   - `portfolio.risk.max_correlation` и соседние поля фабрика не читает — берёт их из
     глобального `risk`;
   - `--max-leverage` и `--maintenance-margin-buffer` в `scripts/walk_forward.py` не
     используются: риск-движок строится из `portfolio.risk`;
   - `portfolio.rebalance_persist` не читает никто.

7. **`mean_reversion.max_positions` декоративен.** Поле не читается в
   `MeanReversionStrategy.evaluate_market`; книгу ограничивает `portfolio.risk.max_positions`.
   Зафиксировано `xfail(strict=True)` в `tests/test_mean_reversion_fields_wired.py`.

8. **`scripts/signal_frequency_check.py` — устаревшая параллельная имитация стратегии.** Она
   пять раз расходилась с боевым кодом (закрытие цикла 1 MR, открытый пункт 3); её заменил
   `scripts/count_mr_trades.py`, который гоняет реальный `Backtester`. Кандидат на удаление
   вместе с `scripts/test_signal_freq.py` и `scripts/test_signal_freq2.py`.

10. **Свечи в `data/crypto_bot.db` — спотовые, а исполняются линейные перпетуалы.** Оба клиента
    загрузки создают рынки с `defaultType: spot` и помечают их `spot: True`
    (`data/exchange.py:72`, `:182`; `data/exchange_sync.py:42`, `:72`); таблица `candles` рынок
    не хранит, по самой БД его не различить. Вход, выход и отметка по рынку во всех бэктестах —
    по споту, а фандинг, спецификации и исполнение — перпетуала: изменение базиса перп − спот в
    PnL не попадает. Насколько это влияет на вердикты CSM и MR, не измерялось. Для межсекционного
    carry смещение связано с сигналом, поэтому этому варианту нужны перп-свечи. Cash-and-carry
    архивные свечи не использует: спот- и перп-свечи загружаются заново в отдельный файл данных с
    меткой рынка, а `data/crypto_bot.db` заморожена на v11 ([поправка 2](../research/funding-basis/cycle-1/1-hypothesis-and-decision-rule.md#поправка-2-2026-10-06-до-данных-комиссии-в-эквити-отдельный-файл-данных-снимок-спецификаций)
    Task 0').
    Источник — D1 в
    [разделе 0.2](../research/funding-carry/cycle-1/1-hypothesis-and-decision-rule.md#02-не-переиспользуется-без-изменений--вопреки-брифу)
    документа `funding-carry/cycle-1/1-hypothesis-and-decision-rule.md`.

12. **SL/TP отключаются по имени стратегии.** `PortfolioExecutor` выключает ценовые стопы только
    для `mean_reversion_v0` (`simulation/portfolio_executor.py:92`); любая другая портфельная
    стратегия получает ATR-стопы, даже если её гипотеза их не предполагает. Исправление — атрибут
    рынка или группы ног, а не имя стратегии (план funding/basis, Task 5). Источник — E1 в
    [разделе 0.2](../research/funding-carry/cycle-1/1-hypothesis-and-decision-rule.md#02-не-переиспользуется-без-изменений--вопреки-брифу)
    документа `funding-carry/cycle-1/1-hypothesis-and-decision-rule.md`.

13. **Операционный кэш спецификаций общий для testnet и mainnet.** Оба режима используют
    `data/cache/bybit_instruments.json`. После смены сети в пределах 24-часового TTL
    оркестратор может взять спецификации предыдущей сети. Исследовательский walk-forward
    использует закреплённый снимок, а портфельные интеграционные тесты получают явно
    заданные спецификации синтетических инструментов. История расхождения описана в
    [поправке 3](../research/mean-reversion/cycle-2/1-signal-definition.md#поправка-3-2026-09-27-кэш-спецификаций-2026-09-25--список-testnet-а-не-ответ-mainnet).

14. **`PnLTracker.mark_to_market_equity` между закрытиями повторно учитывает прошлое движение
    цены.** Метод прибавляет нереализованный PnL к `current_equity`, а `record_equity`
    перезаписывает `current_equity` уже размеченным значением, так что следующий вызов считает
    прежнее движение ещё раз; при закрытии `_update_equity` сбрасывает расхождение. Этим методом
    живые оркестраторы пишут таблицу `equity` (`orchestrator.py`, `orchestrator_portfolio.py`):
    эквити paper-режима между закрытиями неверно. Бэктест его не использует — эквити тика
    пересчитывается от начального капитала (`PnLTracker.mark_to_market`). Тесты
    `tests/test_simulation/test_equity.py` и `tests/test_backtest/test_equity_tracking.py`
    проверяют только эквити после закрытия и расхождения не видят. Источник — установлено при
    [Task 1](../research/funding-basis/plan.md#task-1--учёт-фандинга-f0f5--m--pr-a) плана funding/basis, проверено на синтетике.

15. **`trades.ts_ms` в бэктесте — время записи, а не время бара.** `TradeRepository.insert`
    ставит `ts_ms = int(time.time() * 1000)` (`storage/db.py`), поэтому журнал сделок бэктеста
    хранит момент запуска, и два прогона одной команды расходятся в этом столбце в каждой строке.
    Время симуляции — в `positions.opened_at_ms` / `closed_at_ms`, `decisions.ts_ms` и
    `equity.ts_ms`; любой анализ БД бэктеста по `trades.ts_ms` (оборот во времени, сделки
    сегмента) неверен. `scripts/reproduce_mr_cycle2.py` исключает столбец из сравнения. Источник —
    воспроизведение цикла 2 MR при [Task 1](../research/funding-basis/plan.md#task-1--учёт-фандинга-f0f5--m--pr-a) плана funding/basis.

17. **Строгая проверка типов остаётся отдельной задачей.** Команда `python -m mypy --no-incremental src/crypto_bot`
    с mypy 2.1.0 на Python 3.11 сообщила о 98 ошибках после рефакторинга 2026-12-10
    и о 106 на исходном коммите `60a4310`. Больше всего замечаний в слое SQLite, CLI и бэктестере.
    В первую очередь стоит разобрать несовпадения типов возвращаемых значений и аргументов,
    затем дополнить аннотации.
