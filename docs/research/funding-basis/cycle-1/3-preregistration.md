# Funding/basis, цикл 1. Регистрация V0

Дата фиксации — 2026-12-17 по Новосибирску. Основания — [Task 0′ с поправками](1-hypothesis-and-decision-rule.md)
и [пройденные G0–G4](2-gates.md). До фиксации на validation и test этого цикла
использованы только временные метки и счётчики. Просмотренные в прежних исследованиях
цены делают историческую проверку отсевом кандидата. Независимую проверку даёт форвард.
Код фиксируется коммитом этой регистрации вместе с исполняемым правилом. Менять настройки
после раскрытия результатов запрещено.

## Гипотеза и единственный вариант

Фандинг шорта линейного перпетуала после издержек при хедже монетой на споте
даёт не менее 8% годовых на капитал при риске из §8 Task 0′. Нулевая гипотеза —
хотя бы одно условие C1–C7 нарушено. V0 прошёл G3, поэтому V1 исключён.
Сетки, оптимизации, переобучения и подбора порога по результату нет.

По §§4–6 Task 0′ в 01:00 UTC каждые 24 ч на свечах 1h восстанавливаем отсутствующие
пары BTC/USDT и ETH/USDT. Действующие пары не перевзвешиваются. Для каждой пары
целевой вес одной ноги равен 0,475 капитала на момент решения. Резерв USDT 5%,
кредитования нет. Шорт округляется вниз до шага перпетуала, покупка спота
с учётом комиссии в базовой монете округляется вверх до точности спота.
Учитываем округлённый остаток. Общий фильтр проверяет целую книгу, режимные
множители равны 1. Лимиты заданы в снимке. Индивидуальные SL/TP выключены для группы.

Только исполнение taker. Комиссии spot/linear 10 и 5,5 bps, проскальзывание
2 bps на каждую сторону каждой ноги. Круг 39 bps номинала. Комиссия входа сразу
уменьшает капитал. Для открытых групп на границе окна учитываем выход по
ликвидационной стоимости, без фиктивной сделки в журнале. Расчёты фандинга
только на linear, по одному на позицию и момент, открытие < τ ≤ закрытие.
При отсутствии markPrice берётся закрытие свечи перпетуала в τ. Положительный
amount в журнале означает расход. Границы, комиссии и допуск — по поправкам 1–4.

К1 проверяется ежечасно, включая стресс по минимуму spot и максимуму linear.
В production аварийный стоп счёта 15% от пика, групповой стоп X = 0.010570022702678636
от номинала пары по G2. После группового стопа обе ноги закрываются, повторный вход
возможен со следующего решения. В diagnostic_widened меняются только аварийный стоп
на 100% и групповой на null по §8 Task 0′. Диагностика показывает влияние стопов
и не участвует в выборе или вердикте. Ручных переопределений нет.

## Источники и границы

Снимок Bybit mainnet от 2026-10-06 07:42 UTC, [поправка 3](1-hypothesis-and-decision-rule.md).
Файл и SHA-256 указаны в командах ниже. Шаги количества BTC/ETH для linear
0,001 и 0,01, для spot 0,000001 и 0,00001. Минимальный номинал каждой ноги
5 USDT. Для spot без launchTime допуск по полной истории с прогревом.
[Снимок данных Task 4](data-g1.md) — `data/funding_basis.db`, схема v12,
SHA-256 `aca93b4615752afdce6647bc4e01c64abec7dc009f9c088b410c0295e611f95c`.
У обеих монет по снимку залога от 2026-12-10 11:36 UTC коэффициент 0,98,
поддерживающая маржа первого тира 0,0033. Эти доли постоянны на всей истории.
Ограничения исторической применимости перечислены в §11 Task 0′.

По §3.5 Task 0′ и G1 границы UTC по открытию часовых свечей слева включительно,
справа исключительно. Прогрев с 2023-12-25 00:00 (168 ч при 1h).
Каждое окно стартует с 10 000 USDT и пустых позиций, без переноса капитала.
Источник начального капитала — `PnLTracker.initial_equity`.
Часы эквити включают обе границы по закрытию бара, поэтому расчёт на границе
принадлежит предыдущему окну. Границы получены через calendar_split по BTC linear.

| Окно | Начало 00:00 | Конец 00:00 | Часы при 1h |
|---|---|---|---:|
| train | 2024-01-01 | 2025-05-10 | 11 880 |
| validation | 2025-05-10 | 2025-11-24 | 4 752 |
| test | 2025-11-24 | 2026-09-17 | 7 128 |

## Решение по production

ACCEPT ⇔ C1 ∧ C2 ∧ C3 ∧ C4 ∧ C5 ∧ C6 ∧ C7. При нарушении любого условия
на корректном прогоне — REJECT. Сравнение до округления. Формулы по §8 Task 0′,
поправке 1 и проверке G3. Год — 365 суток. Дневная сетка начинается
с исходного капитала, затем берутся отметки в 00:00 UTC после расчётов.

| Код | Условие |
|---|---|
| C1 | (E_end / E_start)^(365 / 198) − 1 на validation ≥ 8% |
| C2 | (E_end / E_start)^(365 / 297) − 1 на test ≥ 8% |
| C3 | Отдельно в обоих окнах MaxDD от пика по часовой MTM ≤ 10%, минимум запаса маржи > 0 и минимум USDT ≥ 0 |
| C4 | На test (полученный фандинг − комиссии − проскальзывание) / начальный капитал × 365 / 297 ≥ 8%. Переоценка базиса исключена |
| C5 | Чистая доходность больше нуля минимум в двух из трёх последовательных частей test по 99 суток каждая, от границы до границы |
| C6 | HAC-t средней простой дневной доходности test ≥ 2. Newey–West, Бартлетт, лаг floor(4 × (297 / 100)^(2/9)) = 5 суток, без малой поправки |
| C7 | Не менее 149 из 297 суток test с открытой парой в конце суток, открытие < полночь ≤ закрытие |

Единица наблюдения для постоянной пары — сутки. Обоснование C7 вместо порога
числа сделок — §8 Task 0′. Неполное окно, неподтверждённое происхождение данных
или неопределённая статистика не дают права на ACCEPT или изменение порогов.

## Форвард

Только после исторического ACCEPT. По §9 Task 0′ фиксируется одно окно
[2026-12-18 00:00, 2027-03-18 00:00) UTC, строго после даты регистрации.
Код и профиль production берутся из коммита заморозки. До конца окна разрешены
только проверки полноты. По завершении один прогон на новых данных.
Успех требует одновременно R_ann ≥ 8%, часовой MaxDD ≤ 10%, минимум запаса
маржи > 0 и минимум USDT ≥ 0. Правило не разрешает торговлю реальным капиталом.

```powershell
python -c "from datetime import date,timedelta; print(date(2026,12,18)+timedelta(days=90))"
```

```text
2027-03-18
```

## Контроль перед запуском

[Протокол Task 8](2-gates.md) содержит команды, версии зависимостей и stdout
для G0–G4. Стоимость и оборот V0 проверены на train в G3. У V0 календарный
вход без отбора по ставке. Один вход для каждой пары в начале окна и повторные
входы после стопов. До регистрации на test проверяем только календарь и полноту
по меткам G1. Отбор по доходности или частоте сигналов на test запрещён.
На коммите регистрации обязательны три свежих заключения и полная регрессия.
Перед самим walk-forward повторить регрессию, включая отдельный G0 по команде
из протокола, и сверить заключения с запускаемым коммитом.

Из корня проекта в окружении Task 8 с src и корнем в PYTHONPATH.

```powershell
python scripts/check_config_snapshot.py docs/research/funding-basis/cycle-1/3-preregistration.md --config config/funding_basis.yaml --strict-unregistered
python -c "from scripts.carry_data_gates import check_costs;check_costs();from scripts.carry_run import effective_settings;print(effective_settings('production').risk.group_stop_fraction)"
```

Итог сверки и вывод второй команды

```text
MISMATCH: 0 из 125
UNREGISTERED: 0

ВЕРДИКТ: PASS
taker spot=10, linear=5.5, slippage=2 bps/side/leg, round trip=39 bps
0.010570022702678636
```

## Команды Task 10 после допуска

По поправке 5 интервал начислений (start, end]. Отдельно получить только
расчёты BTC и ETH на 2026-09-17 00:00 UTC. Записать SHA-256 в протокол,
сохранить файл для повторного чтения обоими профилями. При отсутствии записи,
дубликате, изменении хеша или расхождении источников остановиться. Не подставлять
ноль. База Task 4 остаётся только для чтения. Каталоги результатов должны
отсутствовать. Входной режим signal_only при симуляции заменяется на paper
общего Backtester. Не использовать --override, живой кэш и параметры окружения
для настройки стратегии.

```powershell
python -m scripts.carry_terminal --output data/carry_terminal.json
python -m scripts.walk_forward --config config/funding_basis.yaml --carry-profile production --mode portfolio --symbols BTC/USDT ETH/USDT --timeframe 1h --three-way --split 0.5 --validation-split 0.2 --enable-funding --db data/funding_basis.db --terminal-funding data/carry_terminal.json --start 2024-01-01 --end 2026-09-17 --db-dir data/backtests/carry_cycle1_production --instrument-snapshot data/instruments/bybit_instruments_2026-10-06T0742Z.json --instrument-snapshot-sha256 dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c
python -m scripts.walk_forward --config config/funding_basis.yaml --carry-profile diagnostic_widened --mode portfolio --symbols BTC/USDT ETH/USDT --timeframe 1h --three-way --split 0.5 --validation-split 0.2 --enable-funding --db data/funding_basis.db --terminal-funding data/carry_terminal.json --start 2024-01-01 --end 2026-09-17 --db-dir data/backtests/carry_cycle1_diagnostic_widened --instrument-snapshot data/instruments/bybit_instruments_2026-10-06T0742Z.json --instrument-snapshot-sha256 dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c
python -m scripts.carry_decision_rule --label production --db-dir data/backtests/carry_cycle1_production --terminal-funding data/carry_terminal.json
python -m scripts.carry_decision_rule --label diagnostic_widened --db-dir data/backtests/carry_cycle1_diagnostic_widened --terminal-funding data/carry_terminal.json
```

Проверять код завершения каждой команды отдельно. Правило читает validation.db
и test.db, сверяет контрольные суммы журналов и запись funding_basis.cycle1.completed
в state. Она содержит минимумы маржи и денег, издержки обеих ног с выходом,
фандинг, стопы, границы и хеши источников и эффективных настроек.
Для production код 0 означает ACCEPT, 1 означает REJECT. Для diagnostic_widened
код 0 означает только успешную диагностику. Код 2 означает ошибку входных данных
или непригодный прогон, вердикт не выносится.

## Config Snapshot

Снимок всех полей после загрузки [профиля К1](../../../../config/funding_basis.yaml).
Поля неактивных стратегий приведены для строгой проверки. Режим signal_only
сохранён при загрузке, для исторической симуляции движок использует PAPER.
Подключение боевого исполнителя и включение торговли не требуются.

```yaml
runtime:
  mode: signal_only
  loop_interval_seconds: 60
  timezone: UTC
  strategy: confluence
  strategy_type: portfolio
exchange:
  name: bybit
  sandbox: true
  rate_limit_ms: 75
timeframes:
  primary:
  - 1h
  candles_per_tf: 400
strategy:
  trend:
    ema_fast: 21
    ema_mid: 50
    ema_slow: 200
    adx_min: 20.0
  momentum:
    rsi_period: 14
    rsi_long_min: 50.0
    rsi_long_max: 70.0
    rsi_short_min: 30.0
    rsi_short_max: 50.0
  volatility:
    atr_period: 14
    atr_min_pct: 0.5
    atr_max_pct: 8.0
    bb_period: 20
    bb_std: 2.0
  volume:
    ma_period: 20
    spike_ratio: 1.5
scoring:
  weights:
    trend: 0.25
    momentum: 0.15
    volume: 0.15
    volatility: 0.1
    liquidity: 0.1
    spread: 0.05
    risk: 0.2
  min_score: 65.0
  min_confidence: 0.6
  max_candidates_per_cycle: 3
filters:
  min_quote_volume_usd: 5000000.0
  max_spread_pct: 0.15
  blacklist: []
  cooldown_after_trade_minutes: 240
  enable_liquidity_filter: true
  enable_spread_filter: true
  enable_volume_filter: true
  min_volume_score: 0.2
  min_absolute_volume: 0.0
risk:
  pair_margin:
    BTC/USDT:
      collateral_ratio: 0.98
      maintenance_margin: 0.0033
    ETH/USDT:
      collateral_ratio: 0.98
      maintenance_margin: 0.0033
  group_stop_fraction: 0.010570022702678636
  equity_currency: USDT
  risk_per_trade_pct: 1.0
  take_profit_risk_multiple: 2.0
  max_stop_distance_pct: 3.0
  max_open_positions: 4
  max_daily_drawdown_pct: 3.0
  emergency_drawdown_pct: 15.0
  max_open_unrealized_drawdown_pct: 3.0
  max_correlation: 0.7
  max_correlated_positions: 2
  enable_correlation_filter: true
  correlation_lookback_bars: 168
portfolio:
  strategy_name: cash_and_carry_v0
  volatility_sizing: false
  risk:
    max_positions: 4
    max_position_weight: 0.475
    max_gross_exposure: 1.9
    max_net_exposure: 0.0
    max_leverage: 1.9
    maintenance_margin_buffer_pct: 0.0
    max_correlation: 0.7
    max_correlated_positions: 2
    enable_correlation_filter: true
    correlation_lookback_bars: 168
  csm:
    timeframe: 1h
    lookbacks:
    - 24h
    long_percentile: 0.9
    short_percentile: null
    weighting: equal
    rebalance_hours: 24
    seed: null
  cash_and_carry:
    variant: V0
    v0_g3_failed: false
    rebalance_hours: 24
  mean_reversion:
    timeframe: 1h
    zscore_window_bars: 48
    signal_lookback: 8h
    entry_threshold: 2.0
    exit_threshold: 0.5
    max_holding_bars: 48
    weighting: inverse_vol
    rebalance_hours: 12
    max_positions: 4
    long_percentile: 0.8
    short_percentile: 0.2
    seed: 42
    entry_execution: post_only
    exit_execution: post_only
    min_expected_edge_bps: 10
  rebalance_persist: true
  regime_cadence_hours: 1
regime:
  enabled: true
  reference: universe_basket
  trend_indicator: adx
  trend_period: 14
  trend_threshold: 25.0
  vol_lookback_bars: 168
  vol_percentile_high: 0.75
  hysteresis_min_dwell_bars: 6
  exposure_trend_low_vol: 1.0
  exposure_trend_high_vol: 0.5
  exposure_range_low_vol: 0.25
  exposure_range_high_vol: 0.0
  strategy_overrides:
    cash_and_carry_v0:
      exposure_trend_low_vol: 1.0
      exposure_trend_high_vol: 1.0
      exposure_range_low_vol: 1.0
      exposure_range_high_vol: 1.0
storage:
  db_path: data/crypto_bot.db
logging:
  level: INFO
  file: logs/crypto_bot.log
  json_logs: false
universe:
  quote: USDT
  symbols:
  - BTC/USDT
  - ETH/USDT
  auto_discover:
    enabled: false
    top_n: 60
  exclude: []
  exclude_stablecoins: true
  exclude_leveraged_tokens: true
```
