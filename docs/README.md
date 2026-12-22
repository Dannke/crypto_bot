# Документация crypto_bot

Точка входа. Всё, что здесь не упомянуто, — не документация проекта.

## С чего начать

1. Этот файл — состояние и карта.
2. [`architecture/overview.md`](architecture/overview.md) — как устроена система.
3. [`architecture/backlog.md`](architecture/backlog.md) — все известные открытые пункты.
4. Методология исследований — `.claude/skills/research-methodology/SKILL.md` (Claude подгружает
   её сам, когда задача исследовательская).

Для задачи по конкретной стратегии достаточно её папки в `research/`.

## Состояние на 2026-12-18

| стратегия | вердикт | документ |
|---|---|---|
| CSM, cross-sectional momentum | **REJECTED** — Test Sharpe −0.63 на 874 сделках | [`research/csm/closure.md`](research/csm/closure.md) |
| Mean reversion, цикл 1 (регистрации v1–v4) | **INVALIDATED** — дефект статистики сигнала, гипотеза не тестировалась | [`research/mean-reversion/cycle-1/closure.md`](research/mean-reversion/cycle-1/closure.md) |
| Mean reversion, цикл 2 | **REJECTED** — Sharpe(test) −0.1858, Sharpe(validation) −0.2337 | [`research/mean-reversion/cycle-2/4-closure.md`](research/mean-reversion/cycle-2/4-closure.md) |
| Funding carry, цикл 1 — межсекционный carry по фандингу | **Task 2.3** — сбор данных и проверка G1 | [План](research/funding-carry/plan.md) · [Решения до данных](research/funding-carry/cycle-1/1-hypothesis-and-decision-rule.md) |
| Funding/basis, цикл 1 — cash-and-carry на BTC и ETH | **REJECT** — V0 не прошёл C1, C2 и C4 | [Итог walk-forward](research/funding-basis/cycle-1/4-closure.md) |

Test-сегмент 2025-11-24..2026-09-17 для mean reversion израсходован. Завершено исследование
funding/basis, приоритет №4 из [`research/mean-reversion/plan.md`](research/mean-reversion/plan.md),
раздел 9: cash-and-carry на BTC и ETH с моделью капитала К1 (решение владельца 2026-09-27), план
шага — [`research/funding-basis/plan.md`](research/funding-basis/plan.md). Учёт фандинга в
бэктесте исправлен (Task 1 плана, PR #8: F0–F5 в разделе 0.2 документа межсекционного carry).
Данные цикла — отдельный файл `data/funding_basis.db`; `data/crypto_bot.db` заморожена на v11
и для закрытых циклов открывается только на чтение (поправка 2 Task 0').

### На чём остановились

Действует [поправка 3 к Task 0](research/funding-carry/cycle-1/1-hypothesis-and-decision-rule.md).
[Учёт на синтетике](research/funding-carry/cycle-1/1-accounting.md) проверен. Для [G1](research/funding-carry/cycle-1/data-g1.md) реализована частичная внешняя сверка, допуск по данным пока не получен. Предыдущий цикл funding/basis закрыт в PR #14.

### История funding/basis

| Работа | Где находится | Что дальше |
|---|---|---|
| Гипотеза funding/basis, поправки 1–3 | `research/funding-basis-cycle-1` на `e27eabf` | История решений до регистрации |
| Task 2, метрики вердикта | Реализация из `feat/verdict-metrics` влита в `feat/market-attribute` | Использовать при проверке вердикта funding/basis |
| Task 3, рынок инструмента и схема v12 | `feat/market-attribute`, реализация `04fd183`, обзор `60a4310` | Использовать раздельные ряды для spot и linear |
| Task 4, данные BTC и ETH | [Отчёт G1](research/funding-basis/cycle-1/data-g1.md) | Использовать локальную `data/funding_basis.db` |
| Task 5, исполнение пары и учёт | Тесты пары и [поправка к закрытию MR](research/mean-reversion/cycle-2/4-closure.md#поправка-2026-12-11-utc-комиссии-в-эквити) | Отдельно воспроизвести исторический CSM |
| Task 6, риск пары и счёта | [Конфиг риска](../config/funding_basis.yaml), [синтетические проверки](../tests/test_simulation/test_pair_risk.py) | Порог стопа из G2 закреплён в регистрации |
| Task 7, `cash_and_carry_v0` | [Профиль К1](../config/funding_basis.yaml), [тесты решений](../tests/test_simulation/test_cash_and_carry.py) | По правилу G3 выбран V0 |
| Task 8, G0–G4 | [Протокол и полный вывод](research/funding-basis/cycle-1/2-gates.md) | Проверки пройдены, выбран V0 |
| Task 9, регистрация | [Конфигурация и решение C1–C7](research/funding-basis/cycle-1/3-preregistration.md) | Параметры зафиксированы до прогона |
| Task 10, walk-forward | [Решение и журналы](research/funding-basis/cycle-1/4-closure.md) | REJECT, условие запуска Task 11 не выполнено |

Команды установки и локальной проверки находятся в [корневом README](../README.md).

## Структура

```
docs/
├── README.md                          ← вы здесь
├── architecture/
│   ├── overview.md                    ← устройство системы
│   └── backlog.md                     ← открытые пункты
└── research/
    ├── csm/
    │   └── closure.md                 ← вердикт, поправка 1
    ├── funding-basis/
    │   ├── plan.md                    ← план шага cash-and-carry: задачи, риски, DoD
    │   └── cycle-1/
    │       ├── 1-hypothesis-and-decision-rule.md ← Task 0': гипотеза, decision rule, гейты — до измерений, поправки 1–5
    │       ├── data-g1.md               ← Task 4: покрытие рядов и отпечаток базы
    │       ├── 2-gates.md               ← Task 8, G0–G4
    │       ├── 3-preregistration.md     ← Task 9, регистрация V0
    │       └── 4-closure.md             ← Task 10, REJECT
    ├── funding-carry/
    │   ├── plan.md                     ← план межсекционного carry
    │   └── cycle-1/
    │       ├── 0-readiness.md           ← ревизия перед возобновлением
    │       ├── 1-hypothesis-and-decision-rule.md ← Task 0 с поправкой 3
    │       ├── 1-accounting.md          ← Task 1, сверка учёта
    │       └── data-g1.md               ← Task 2, статус источников
    └── mean-reversion/
        ├── plan.md                    ← план шага MR: задачи, шаблон decision rule, риски
        ├── cycle-1/
        │   └── closure.md             ← итог линии v1–v4
        └── cycle-2/
            ├── 1-signal-definition.md ← решение до измерений, поправки 1–3
            ├── 2-signal-validation.md ← гейты G1–G3, частота сигнала
            ├── 3-preregistration.md   ← замороженная регистрация
            └── 4-closure.md           ← вердикт
```

## Соглашения

- **Язык** — русский; код, идентификаторы и docstrings — английский (`CLAUDE.md`).
- **Имена** — латиница, строчные, через дефис. Контекст задаёт папка (стратегия, цикл), имя —
  роль документа. Даты в имена не пишутся — они в шапке.
- **Шапка** каждого документа — дата и статус.
- **Исследование стратегии** — `research/<стратегия>/`, каждый цикл — `cycle-<N>/`, файлы по
  порядку шагов: `1-` решение до измерений, `2-` измерение, `3-preregistration.md`,
  `4-closure.md`. Каждый шаг — отдельный коммит: порядок «решение до измерения» проверяется по git.
- **Числа** — вывод команды из того же документа или ссылка на датированный документ, где он
  так оформлен (правило provenance в skill).
- **Закрытые документы не переписываются.** Исправление — датированная поправка поверх. При
  переносе файла в них обновляются только полные пути `docs/...`; упоминания коротким именем
  сверяются с таблицей ниже.
- **Отработавшие документы удаляются**, а не копятся: заменённые версии регистраций,
  промежуточные статусы, handoff'ы между сессиями. Долговечное из них переносится в регистрацию,
  итог цикла или бэклог. История остаётся в git.
- **Ссылки проверяются тестом** `tests/test_docs_links.py`: полные пути `docs/...` во всём
  репозитории, относительные markdown-ссылки внутри `docs/`, их якоря и `@`-импорты CLAUDE.md.
- **Ссылка на раздел — с якорем:** `[раздел 0.2](файл.md#якорь)`. Якорь — как у GitHub:
  заголовок строчными, без знаков препинания, пробелы — дефисы (`0.2 А — б` → `02-а--б`). Тест
  проверяет, что такой заголовок есть в целевом файле. Ссылка без якоря подтверждает только, что
  файл существует: если путь займёт другой документ, она молча укажет на него (перенос 2026-09-27).
- **`@`-импорт в CLAUDE.md** — всё от `@` до первого пробела, поэтому импорт стоит последним в
  строке: точка или запятая сразу после пути становятся частью имени, и Claude Code молча не
  загружает файл.

## Перемещённые и удалённые документы — 2026-09-26

Любой удалённый файл доступен в истории: `git show 6e88fe8:docs/<путь из таблицы>`
(`6e88fe8` — `main` до реструктуризации). Пути ниже — относительно `docs/`.

| было | стало | почему |
|---|---|---|
| `architecture/audit.md` | `architecture/overview.md` + `architecture/backlog.md` | устройство и открытые пункты разделены; устаревшее удалено: копия конфига CSM, статус тестов на 2026-08-25, дубль вердикта CSM |
| `architecture/CSM_closure_final_summary.md` | `research/csm/closure.md` | это исследование, а не архитектура |
| `architecture/R0_R8_implementation_summary.md` | удалён | отчёт о завершённой фазе; суть — в `overview.md`, раздел 4 |
| `research/mean_reversion_plan.md` | `research/mean-reversion/plan.md` | |
| `research/MR_closure_final_summary.md` | `research/mean-reversion/cycle-1/closure.md` | |
| `research/mean_reversion_preregistration.md`, `_v2`, `_v3`, `_v4` | удалены | регистрации закрытой линии v1–v4; итог — `cycle-1/closure.md` |
| `research/MR_implementation_status.md` | удалён | промежуточный статус времён v3 |
| `research/handoff_mr_v1v4_to_task0.md` | удалён | handoff, принятый циклом 2; его входы цитируются в `cycle-2/1-signal-definition.md` |
| `research/session_handoff_2026-09-21.md` | удалён | handoff, принятый сессией 2026-09-21 |
| `research/mr_cycle2_signal_definition.md` | `research/mean-reversion/cycle-2/1-signal-definition.md` | |
| `research/mr_cycle2_signal_validation.md` | `research/mean-reversion/cycle-2/2-signal-validation.md` | |
| `research/mr_cycle2_preregistration.md` | `research/mean-reversion/cycle-2/3-preregistration.md` | |
| `research/MR_cycle2_closure_final_summary.md` | `research/mean-reversion/cycle-2/4-closure.md` | |

Корневой `audit.md` удалён: он был устаревшей копией `architecture/audit.md`.

Упоминаются в старых документах, но в репозитории не было никогда: `tasks_summary.md`,
`handoff_csm_to_mean_reversion.md`, `method-and-working-style.md`, `plan_stage2.md`.

## Перенос 2026-09-27 — путь переиспользуется

`research/funding-basis/cycle-1/1-hypothesis-and-decision-rule.md` — Task 0 межсекционного carry
(`b4913e4`) — перенесён в `research/funding-carry/cycle-1/`: вариант отложен, а его прежний путь
займёт документ решения cash-and-carry. Ссылки на этот путь в коммитах до переноса означают
документ carry: `git show f8dc7ad:docs/research/funding-basis/cycle-1/1-hypothesis-and-decision-rule.md`.
Ссылки в текущих документах переведены на новый путь в коммите переноса.
