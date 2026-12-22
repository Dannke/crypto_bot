# Task 2 · допуск данных G1

## Task 2.1 · доступ к архивам на 2026-12-22

**Можно начинать Task 2.2 на синтетике. G1 остаётся закрытым.** Для каждой пары
«контракт × окно» получено явное объявление будущего расчёта до его срока.
Подтверждение фактического начисления требует сопоставления с первичным рядом
в Task 2.3. Его не запрашивали. Состав взят из снимка ниже, POL исключён до проверки.
База кода `7b65bb1`. Доступ анонимный, без оплаты.

### Матрица и объём

[Суточные файлы Tardis](availability/tardis21.csv) содержат URL, размер, SHA-256
сжатого файла, счётчики и смены объявленного срока в порядке получения.
В [образцах исходного потока](availability/raw21all.csv) сохранены только тип сообщения,
время, идентификаторы, хеш ответа и число пропусков поля.
[Пробы CryptoHFTData](availability/hft21.csv) включают также ответы 404.
Это материалы проверки доступности. Они не заменяют полный манифест B3.

В каждом столбце Tardis указаны число прочитанных суток, число различных будущих
сроков при смене поля в CSV и число сроков, сверенных с исходным потоком на образце.
В CryptoHFTData единица наблюдения — файл контракта за час UTC. Столбец после 404
считает контракты с хотя бы одной своевременной меткой. Команда из корня проекта
`python docs/research/funding-carry/cycle-1/availability/summary.py`.
Для выгрузки почасового перечня добавить `--inventory` (создаёт
`logs/hft-hours.csv` без перезаписи). Фактический вывод:

~~~text
Tardis files bytes rows empty late 264 393178696 32920241 34 9762
symbol train validation test (days/unique next times/raw matches)
BTC 17/51/1 6/18/1 10/30/1
ETH 17/51/1 6/18/1 10/30/1
SOL 17/51/1 6/18/1 10/30/1
XRP 17/51/1 6/18/1 10/30/1
AVAX 17/51/1 6/18/1 10/30/1
ADA 17/51/1 6/18/1 10/30/1
DOGE 17/51/1 6/18/1 10/30/1
BNB 17/51/1 6/18/1 10/30/1
CryptoHFTData UTC | 200 | 404 | nonempty timely symbols | bytes
2024-01-01/00 0 1 0 0
2025-06-28/00 0 8 0 0
2025-06-28/23 7 1 0 444369
2025-08-01/00 8 0 8 849856
2025-11-24/04 3 5 0 187659
2026-09-02/08 8 0 8 422326
2026-09-02/12 1 0 0 115058
2026-09-16/23 8 0 0 404144
2026-09-17/00 8 0 8 435202
HFT candidate hours per symbol val/test; files; estimated bytes; minutes at 60/min 3576 6376 79616 5292823540 1326.9
HFT inventory {'before_catalog': 105856, 'unchecked': 78632, 'partial_gap_check': 984, 'reported_gap': 6088}
~~~

### Tardis

Проверены все первые числа месяцев с января 2024 по сентябрь 2026 включительно
для каждого кандидата. Раздел определяется днём приёма UTC. Прогрев с 25 декабря
2023 и левый служебный край находятся после бесплатных суток декабря. На стыках
10 мая и 24 ноября 2025, у правой границы 17 сентября 2026 бесплатных суток нет.
Срок относится к окну (начало, конец]. Прогрев и служебные метки не входят в минимум.

[Derivative ticker](https://docs.tardis.dev/downloadable-csv-files/data-types)
содержит биржевое время, получение и следующий срок в мкс UTC. В `triples_us` порядок
именно такой. Проверены заголовки, exchange, symbol, сутки приёма, целостность gzip
и оба строгих неравенства до срока. В late попадает также равенство. Первая строка
суток сама по себе сменой не считается. CSV хранит нормализованное состояние,
по нему нельзя отличить все повторённые поля от явных обновлений.

Для прямой проверки запрошен [replay](https://api.tardis.dev/v1/data-feeds/bybit)
с filters=[{"channel":"tickers","symbols":["BTCUSDT"]}] с заменой символа по строке,
from=дата строки + T08:00:00.000Z, offset=0. В `explicit` записаны
тип / получение ISO UTC / ts в мс / nextFundingTime в мс. Пример BTC 2026-04-01
показывает delta, опоздавший snapshot со старым сроком и повтор delta. Обе дельты
объявляют один срок. Пустую дельту не дополнять предыдущим значением. При проверке
B3 использовать явные сообщения, проверять расхождения до удаления повторов.
Совпадение CSV и replay одного поставщика не даёт второго независимого источника.

### CryptoHFTData

[Каталог](https://www.cryptohftdata.com/datasets/bybit-funding-rate-data)
начинается 28 июня 2025, после train. В прогреве, на левом крае и в train
покрытия от него не ожидаем. Для каждого символа путь
`bybit/YYYY-MM-DD/HH/{BASE}USDT_mark_price.parquet`, часы UTC по получению.
Перечень строится с 2023-12-24 16 до 2026-09-17 08 включительно с запасом на
максимальный шаг 8 ч, включая час правой служебной метки. Уточнить границы по
служебным меткам и учесть задержку приёма при сверке. Час после конца окна
в минимум test не входит.

[Опубликованные разрывы](https://www.cryptohftdata.com/docs/data-gaps-and-corrections)
с 2025-11-26 10 по 2025-12-26 19 и с 2026-04-13 15 по 2026-04-14 21 включительно
выделены в reported_gap. С 2025-11-21 07 по 2025-11-26 09 затронута часть символов.
На 2025-11-24 04 получены лишь ETH, XRP и AVAX, во всех поле пустое. В первый день
каталога в 23 UTC отсутствовал XRP. Проверить пробелы повторно при сборе.
Пустой sample_http в перечне означает отсутствие запроса. Статус unchecked
не гарантирует наличия файла. Сетевой сбой или ошибка чтения блокируют допуск.

В августе 2025 потребовалось снять внешнее сжатие Zstandard перед чтением Parquet
(сигнатура 28 b5 2f fd, хеш до распаковки совпал при повторе). В сентябре 2026
прочитан обычный Parquet. В обоих форматах проверены symbol, received_time (нс),
event_time и next_funding_time (мс) в UTC. В first_valid_ns_ms порядок тот же
без символа. Биржевое время может предшествовать часу файла. В части файлов
поле пусто целиком, в других встречается повтор. Тип snapshot/delta в этой
схеме отсутствует. Учитывать только непустое значение при обоих временах строго
раньше срока, сохранять точность до сравнения.

Оценка в байтах — средний Content-Length успешных часовых проб, умноженный
на число разделов после исключения общих разрывов. Частичные разрывы включены,
выборка часов целевая. Это ориентир для диска и сети. Время оценено по
[анонимному лимиту](https://www.cryptohftdata.com/pricing) без задержек и повторов.
Полную загрузку выполнять возобновляемо в Task 2.3, с проверкой свежего каталога.

### Hugging Face

[Снимок rogerdehe/klines-bybit](https://huggingface.co/datasets/rogerdehe/klines-bybit/tree/3b69d6da573cc27fd40493a72b57477cf3a79561)
указывает Bybit USDT perpetual. Автор не документирует точный канал получения
и преобразование funding_rate. Файл из примера 8h вернул 404. В фактическом
[файле BTC](https://huggingface.co/datasets/rogerdehe/klines-bybit/blob/3b69d6da573cc27fd40493a72b57477cf3a79561/futures/1h/BTC_USDT_USDT-funding_rate.parquet)
прочитаны схема и только date. Шаг 8 ч при пути 1h не доказывает ни агрегации,
ни её отсутствия. Времени получения и объявления следующего срока нет.
Источник исключён из B3 для всех окон. Проверка из корня проекта с requests и pyarrow (фрагмент stdout локального
`python logs/hf21.py`, ниже воспроизведение с закреплённой ревизией).

~~~python
import hashlib
import io
from collections import Counter

import pyarrow.parquet as pq
import requests

rev = "3b69d6da573cc27fd40493a72b57477cf3a79561"
print(rev)
for tf in ("8h", "1h"):
    url = f"https://huggingface.co/datasets/rogerdehe/klines-bybit/resolve/{rev}/futures/{tf}/BTC_USDT_USDT-funding_rate.parquet"
    r = requests.get(url, timeout=40)
    print(tf, r.status_code)
    if r.ok:
        f = pq.ParquetFile(io.BytesIO(r.content))
        print(f.schema.names, hashlib.sha256(r.content).hexdigest(), f.metadata.num_rows)
        ts = f.read(columns=["date"]).column(0).to_pylist()
        print(ts[0], ts[-1], Counter(str(b-a) for a,b in zip(ts, ts[1:])).most_common(5))
~~~

~~~text
3b69d6da573cc27fd40493a72b57477cf3a79561
8h 404
1h 200
['date', 'open', 'high', 'low', 'close', 'volume'] b8c40e68d075b49337e2500b99af0ed2fec172a193fe45a11891b277c7830d04 6910
2020-03-25 16:00:00+00:00 2026-07-15 16:00:00+00:00 [('0 days 08:00:00', 6909)]
~~~

### Проверка Task 2.1

В окружении проекта с текущими src и корнем в PYTHONPATH выполнены
`python -m pytest tests/ -q` (лог `logs/task21-regression.txt`, код выхода 0)
и `python -m ruff check src/ docs/research/funding-carry/cycle-1/availability/summary.py`
(код выхода 0). При двойном quiet счётчики получены из индикатора прогресса.

~~~powershell
python -c "from collections import Counter; from pathlib import Path; import re; print(Counter(''.join(re.findall(r'(?m)^([.sxFE]+) +\[',Path('logs/task21-regression.txt').read_text(errors='replace')))))"
~~~

~~~text
Counter({'.': 920, 's': 20, 'x': 1})
All checks passed!
~~~

Повторный расчёт воспроизводит таблицу и почасовой файл. На временных копиях
проверены запрет перезаписи, отсутствие явного сообщения, пустой хеш,
ответ 503 и получение ровно в срок. Все эти случаи остановили проверку.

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
