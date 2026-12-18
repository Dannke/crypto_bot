# Task 2 · допуск данных G1

**2026-12-19 · G1 не пройден.** Действует [поправка 3](1-hypothesis-and-decision-rule.md).
Сначала выполнить [Task 2.1–2.3](../plan.md). Ниже сохранён протокол прежней версии.
Требование сплошного архива и команды с параметром `--schedule` относятся к коду
`8970665`. Для новой процедуры потребуется реализация и отдельный отчёт о запуске.

## Исторический протокол по поправке 2

2026-12-18 · **BLOCKED на B3 до запроса рядов**. [Правило допуска](1-hypothesis-and-decision-rule.md)
и [загрузчик](../../../../scripts/funding_carry_load.py). Выход зафиксирован до обращения
к бирже. Список по снимку предварительный. Итоговые N и k не определены.

~~~powershell
python -m scripts.funding_carry_load
"exit: $LASTEXITCODE"
~~~

~~~text
snapshot sha256=dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c
BTC/USDT: eligible by snapshot, schedule required
ETH/USDT: eligible by snapshot, schedule required
SOL/USDT: eligible by snapshot, schedule required
XRP/USDT: eligible by snapshot, schedule required
AVAX/USDT: eligible by snapshot, schedule required
ADA/USDT: eligible by snapshot, schedule required
DOGE/USDT: eligible by snapshot, schedule required
BNB/USDT: eligible by snapshot, schedule required
POL/USDT: excluded, launch 2024-09-05 08:30 UTC after warmup start
G1 BLOCKED: B3: independent schedule missing: C:\workspace\funding-carry\data\funding_carry_schedule.json
exit: 1
~~~

## Что требуется для B3

[История начислений Bybit](https://bybit-exchange.github.io/docs/v5/market/history-fund-rate)
не подтверждает полноту сама по себе. [Сообщение биржи об автоматической смене частоты](https://www.bybit.com/en/press/post/bybit-launches-dynamic-settlement-frequency-system-for-perpetual-contracts-bltcd0548e9d1b5c84a)
допускает смены без отдельного объявления. Потенциальный источник для восстановления
расписаний — [архив tickers](https://docs.tardis.dev/historical-data-details/bybit)
с [nextFundingTime](https://bybit-exchange.github.io/docs/v5/market/tickers).
Наличие непрерывного покрытия и доступ к нему не подтверждены. По самим ставкам
восстанавливать график нельзя.

Перед использованием требуется проверить первичный архив и происхождение нормализованного
расписания, зафиксировать источник, границы и контрольную сумму. Проверка хеша защищает
от подмены файла после сверки, независимость источника она не устанавливает.

Входной JSON содержит exchange со значением Bybit, market со значением linear, source
с указанием источника и symbols со всеми кандидатами после фильтра спецификаций.
Ключ каждого символа имеет вид BTC/USDT. Значение — упорядоченный список режимов.
Целые поля from_ms и until_ms задают непрерывные интервалы [from_ms, until_ms) UTC,
first_ms задаёт первое начисление внутри режима, hours — период в часах. Интервалы
должны охватывать начало прогрева и правую границу test включительно.
Время в миллисекундах Unix. Запуск после внешней сверки архива из окружения плана.

~~~powershell
git rev-parse HEAD
python -m scripts.funding_carry_load --schedule $schedule --schedule-sha256 $verifiedHash
~~~

Проверяются перекрытия страниц, график, свечи 1h и календарный сплит. Противоречие,
неизвестный пробел или ошибка сети останавливают загрузку без исключения инструмента.
Подтверждённых пропусков с независимым доказательством для исключения пока нет.
Кратность исходной строки единице 1e-8 проверяется только после фиксации состава.
Для событий без markPrice используется закрытие свечи за час, закончившийся в момент
начисления. Загружается только linear. Готовая БД публикуется без перезаписи.
Поздний снимок спецификаций создаёт риск отбора выживших. Он не подтверждает
историческую ликвидность. До получения архива нет подтверждения G1, данных о ничьих
и результатов G2–G4.

## Task 3 · проверка только на синтетике

[Сигнал](../../../../src/crypto_bot/strategy/funding_carry.py) и
[ранговая диагностика](../../../../scripts/funding_carry_g2.py) подготовлены для
последующего запуска после G1. Замороженные окна на 1h проверяются в порядке
168, 72 и 24 часа. Суммы в целых единицах. Функция отбора включает все ничьи
и возвращает пустую книгу при пересечении. В отчёте expanded учитываются непустые
книги, в которых хотя бы одна нога расширилась, flat учитывается отдельно.
Доля считается от всех решений train. Последний неполный горизонт переноса
исключается только из IC. Отсутствие валидных сечений не проходит G2.

После допуска данных и фиксации контрольных сумм предусмотрена команда ниже.
Она открывает БД только для чтения, сверяет хеши и метаданные, запрашивает ставки
с прогревом до конца train включительно. До реального G1 эту команду не запускать.

~~~powershell
python -m scripts.funding_carry_g2 --db-sha256 $verifiedDbHash --schedule $schedule --schedule-sha256 $verifiedHash
~~~

Проверки на искусственных данных включают запись и чтение временной БД, запрет
перезаписи и остановку при ошибке сети, расхождении страниц, несовпадении графика,
неверном хеше и потере точности. Сценарии сигнала проверяют границы окна, порядок
символов, разные интервалы, пропуски, ничьи, неизменность от будущей ставки
и запрет чтения событий после конца train. Исторический результат не получен.

## Регрессия на синтетике и штатных данных тестового стенда

В окружении [плана](../plan.md) из корня рабочей копии. Полный вывод сохранён
локально в logs/fc-g1-final.txt. Ниже конец stdout.

~~~powershell
pytest tests/ -q -n auto --dist worksteal
"pytest exit: $LASTEXITCODE"
ruff check src/
"ruff exit: $LASTEXITCODE"
~~~

~~~text
920 passed, 20 skipped, 1 xfailed in 269.75s (0:04:29)
pytest exit: 0
All checks passed!
ruff exit: 0
~~~
