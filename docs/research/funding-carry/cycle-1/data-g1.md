# Task 2 · допуск данных G1

## Task 2.3 · допуск исторических данных 2026-12-22

**G1 по данным пройден по поправке 3.** Состав фиксируется до проверки сигнала.
В Task 3 остаются проверка ничьих и G2 на train. Стратегия не оценивалась.

Оба прохода публичной истории Bybit совпали по исходным значениям. Для каждого
контракта прошли все окна, смен шага нет. Поздний листинг POL исключён до загрузки
по закреплённому снимку. Снимок сделан позже исследуемого периода и не устраняет
риск отбора выживших инструментов. Частичная сверка не исключает общего пропуска
в обоих запросах Bybit, особенно на train, где нет CryptoHFTData.
Внешний архив проверяет объявленные сроки, а не значения и факт платежа.

Весь ряд без markPrice. По поправке 2 используется закрытие свечи linear 1h в τ
(открытие τ − 1 ч). Для каждой метки проверено наличие этой свечи, включая
последнюю метку окна. В архиве сохранено отсутствие markPrice.

### Команды и первичные проверки

Код `0a7e4a9`, Python из проектной .venv, PYTHONPATH включает src и корень
текущей копии. PyArrow установлен локально в logs/b3-deps. Сбор выполнялся
с временным JWT. Для воспроизведения см. команды Task 2.2 ниже. Не запускать
загрузку поверх готовых артефактов. В Git сохранены код и отчёт, локально —
свидетельства, манифест и рыночная БД. Источники и все хеши отдельных файлов
зафиксированы в JSONL. CSV и replay Tardis сверены с Task 2.1, как и все пробы
CryptoHFTData внутри каталога. Единственный контроль до его начала,
BTC за 2024-01-01 00 UTC, повторно вернул HTTP 404 и в перечень загрузки не входит.

Фрагменты stdout команд `python -u -m scripts.funding_carry_evidence`
и `python -u -m scripts.funding_carry_load --evidence $file --evidence-sha256 $digest`.
Интервалы в гистограмме даны в часах. Часовые свечи включают прогрев 168 ч.

~~~text
evidence sha256=2ad2e8b5c1d68565d583e5fe674f4df7850d072c43296304a522089fbe7e18c7
snapshot sha256=dfd42cd9a3dff93981b4d7a343311481731bbc0991a9f45efcdf25dec2b4ad9c
BTC/USDT: eligible by snapshot, external evidence required
ETH/USDT: eligible by snapshot, external evidence required
SOL/USDT: eligible by snapshot, external evidence required
XRP/USDT: eligible by snapshot, external evidence required
AVAX/USDT: eligible by snapshot, external evidence required
ADA/USDT: eligible by snapshot, external evidence required
DOGE/USDT: eligible by snapshot, external evidence required
BNB/USDT: eligible by snapshot, external evidence required
POL/USDT: excluded, launch 2024-09-05 08:30 UTC after warmup start
evidence sha256=2ad2e8b5c1d68565d583e5fe674f4df7850d072c43296304a522089fbe7e18c7, interval=(2023-12-25 00:00 UTC, 2026-09-17 00:00 UTC]
schema=13, source=https://api.bybit.com, market=linear
BTC/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
train: [2024-01-01 00:00 UTC, 2025-05-10 00:00 UTC); 11880 hourly bars
validation: [2025-05-10 00:00 UTC, 2025-11-24 00:00 UTC); 4752 hourly bars
test: [2025-11-24 00:00 UTC, 2026-09-17 00:00 UTC); 7128 hourly bars
ETH/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
SOL/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
XRP/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
AVAX/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
ADA/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
DOGE/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
BNB/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
fixed universe=('BTC/USDT', 'ETH/USDT', 'SOL/USDT', 'XRP/USDT', 'AVAX/USDT', 'ADA/USDT', 'DOGE/USDT', 'BNB/USDT'), N=8, k=2
BTC/USDT: events=2991, gaps_h={8: 2990}, missing_mark=2991/2991 (100.000%), resolution=1e-8
ETH/USDT: events=2991, gaps_h={8: 2990}, missing_mark=2991/2991 (100.000%), resolution=1e-8
SOL/USDT: events=2991, gaps_h={8: 2990}, missing_mark=2991/2991 (100.000%), resolution=1e-8
XRP/USDT: events=2991, gaps_h={8: 2990}, missing_mark=2991/2991 (100.000%), resolution=1e-8
AVAX/USDT: events=2991, gaps_h={8: 2990}, missing_mark=2991/2991 (100.000%), resolution=1e-8
ADA/USDT: events=2991, gaps_h={8: 2990}, missing_mark=2991/2991 (100.000%), resolution=1e-8
DOGE/USDT: events=2991, gaps_h={8: 2990}, missing_mark=2991/2991 (100.000%), resolution=1e-8
BNB/USDT: events=2991, gaps_h={8: 2990}, missing_mark=2991/2991 (100.000%), resolution=1e-8
B3 manifest=C:\workspace\funding-carry\data\funding_carry.b3.json, sha256=c2fa83f9a643dc7dfacada28a35644708a87a084f02199a48d28d71ba6276233
data sha256=a8bf38a65be2b98c5ba0f23cff15c511e6310a6bf619f63fdabc133bda4eafcf
~~~

### Независимое чтение архива и повтор B3

`python docs/research/funding-carry/cycle-1/availability/verify_g1.py` из корня проекта.
Строка hashes содержит SHA-256 внешних свидетельств, манифеста и базы в этом порядке.
Для каждого окна указаны число начислений, уникальные подтверждённые сроки, их доля
и максимальный промежуток между подтверждениями с учётом краёв в часах.
Строки changes перечисляют стыки, passes — хеши полных проходов по каждому символу.
Счётчики empty и late отражают исходные строки до сокращения повторов.
Значения ставок запрашиваются только на train после проверки связей и состава.

~~~text
hashes 2ad2e8b5c1d68565d583e5fe674f4df7850d072c43296304a522089fbe7e18c7 c2fa83f9a643dc7dfacada28a35644708a87a084f02199a48d28d71ba6276233 a8bf38a65be2b98c5ba0f23cff15c511e6310a6bf619f63fdabc133bda4eafcf
integrity, manifest, B3 replay OK
symbol window events confirmed fraction max_uncovered_h
BTC/USDT train 1485 51 0.03434343434343434 728.0
BTC/USDT validation 594 449 0.7558922558922558 640.0
BTC/USDT test 891 794 0.8911335578002245 600.0
BTC/USDT changes []
BTC/USDT passes 3ec172a13222caf5b9502d83a23612c3866ab05836cf5164581cb2f1f5f7a74a 3ec172a13222caf5b9502d83a23612c3866ab05836cf5164581cb2f1f5f7a74a
ETH/USDT train 1485 51 0.03434343434343434 728.0
ETH/USDT validation 594 444 0.7474747474747475 640.0
ETH/USDT test 891 795 0.8922558922558923 600.0
ETH/USDT changes []
ETH/USDT passes 341547210f4e741e5bd30ffbad960c7c74402bf206a94e0c44383cdf0eaaf994 341547210f4e741e5bd30ffbad960c7c74402bf206a94e0c44383cdf0eaaf994
SOL/USDT train 1485 51 0.03434343434343434 728.0
SOL/USDT validation 594 447 0.7525252525252525 640.0
SOL/USDT test 891 800 0.8978675645342312 600.0
SOL/USDT changes []
SOL/USDT passes a4b25cb2007c70a81d48fe5880250b6384c71f2899c4a3b4090c25db41262e62 a4b25cb2007c70a81d48fe5880250b6384c71f2899c4a3b4090c25db41262e62
XRP/USDT train 1485 51 0.03434343434343434 728.0
XRP/USDT validation 594 441 0.7424242424242424 704.0
XRP/USDT test 891 795 0.8922558922558923 600.0
XRP/USDT changes []
XRP/USDT passes 981a275c846c1640c63c8797ad58c1c335368d6872353ff0cc9ba34f71a21be9 981a275c846c1640c63c8797ad58c1c335368d6872353ff0cc9ba34f71a21be9
AVAX/USDT train 1485 51 0.03434343434343434 728.0
AVAX/USDT validation 594 447 0.7525252525252525 640.0
AVAX/USDT test 891 801 0.898989898989899 600.0
AVAX/USDT changes []
AVAX/USDT passes 9fc2ee15fa53480c69cd65a947ec93ee78ffd4d0fc93fd873306c576a11f819a 9fc2ee15fa53480c69cd65a947ec93ee78ffd4d0fc93fd873306c576a11f819a
ADA/USDT train 1485 51 0.03434343434343434 728.0
ADA/USDT validation 594 443 0.7457912457912458 640.0
ADA/USDT test 891 793 0.8900112233445566 600.0
ADA/USDT changes []
ADA/USDT passes e1e5197b9bec5572ebf3f86755af12e2b49e569da57b0b5cab2659c517b17575 e1e5197b9bec5572ebf3f86755af12e2b49e569da57b0b5cab2659c517b17575
DOGE/USDT train 1485 51 0.03434343434343434 728.0
DOGE/USDT validation 594 447 0.7525252525252525 640.0
DOGE/USDT test 891 794 0.8911335578002245 600.0
DOGE/USDT changes []
DOGE/USDT passes 5d2aa40c3ea240a57d7584b9827c2b8af450a8b667b7936594bb47f8ccb3779f 5d2aa40c3ea240a57d7584b9827c2b8af450a8b667b7936594bb47f8ccb3779f
BNB/USDT train 1485 51 0.03434343434343434 728.0
BNB/USDT validation 594 449 0.7558922558922558 640.0
BNB/USDT test 891 794 0.8911335578002245 600.0
BNB/USDT changes []
BNB/USDT passes 6a0274bbe2105fdfd66c96602ae9d311674181cc7fc2c8122a725c002d7ced89 6a0274bbe2105fdfd66c96602ae9d311674181cc7fc2c8122a725c002d7ced89
train resolution violations 0
missing fallback close at settlement 0
source [files, missing, rows, empty, late] {'csv': [264, 0, 32920241, 34, 9762], 'replay': [24, 0, 7220, 7187, 8], 'hft': [78973, 6731, 323827199, 323807688, 3]}
train external coverage 3.43% 3.43%
validation external coverage 74.24% 75.59%
test external coverage 89.00% 89.90%
~~~

### Регрессия

`python -m pytest tests/ -q -o addopts=-ra -n auto --dist worksteal`
и `python -m ruff check src/ scripts/funding_carry*.py scripts/load_funding_basis.py tests/test_funding_carry*.py`
завершились с кодом 0. Конец stdout:

~~~text
945 passed, 20 skipped, 1 xfailed in 362.96s (0:06:02)
All checks passed!
~~~

## Task 2.2 · реализация поправки 3 на синтетике

На момент завершения реализации данные ещё не были допущены.
Воспроизведение из корня проекта после установки зависимостей `.[dev]`.
Для параллельной загрузки передать ключ в переменной процесса
`CRYPTOHFTDATA_API_KEY`. [Авторизация](https://www.cryptohftdata.com/docs/rest-authentication)
использует временный JWT только для CryptoHFTData. Без ключа действует
последовательный режим с ограничением частоты.
Запускать сбор и загрузку последовательно. При ошибке не переходить к следующей команде.

~~~powershell
python -m scripts.funding_carry_evidence
if ($LASTEXITCODE) { throw "G1: external evidence incomplete" }
$file = 'data/funding_carry_evidence.jsonl'
$digest = (Get-FileHash $file -Algorithm SHA256).Hash.ToLowerInvariant()
python -m scripts.funding_carry_load --evidence $file --evidence-sha256 $digest
~~~

[Сборщик](../../../../scripts/funding_carry_evidence.py) перебирает все первые сутки
Tardis, контрольные минуты исходного потока из Task 2.1 и **каждый** час CryptoHFTData
с начала каталога до правого края с запасом 8 ч. Повторно проверяются также опубликованные
разрывы. Поэтому объём запросов больше оценки Task 2.1. Ответ об отсутствии файла
CryptoHFTData фиксируется отдельно. Ошибки сети, схемы и контрольных сумм блокируют
сбор. Повтор той же команды продолжает прерванный сбор из локальной
`data/funding_carry_evidence.partial.sqlite` с проверкой хешей записей.
Не изменять кэш вручную. Итоговый JSONL, БД и манифест не перезаписываются.

В JSONL после заголовка каждому URL соответствует запись с HTTP-статусом.
Для успешного ответа далее идут SHA-256 исходных байтов, число строк, пустых
и запоздалых меток, затем записи [время биржи мс, получение нс, срок мс, явное объявление].
В пределах одного часа биржи для каждого срока достаточно самого раннего пригодного
наблюдения, поскольку все сравниваемые границы и пороги лежат на сетке 1h UTC.
Противоречащие сроки сохраняются раздельно. В нормализованном CSV отдельно
проверяются состояние и изменение поля. Состояние без изменения проверяется
на противоречия и не подтверждает стык или покрытие. В replay пропуски не заполняются.
Число timely в B3 относится к сохранённым представителям, покрытие — к уникальным срокам.

[Загрузчик](../../../../scripts/funding_carry_load.py) сравнивает два прохода исходных
строк на разных сетках со сдвигом на половину ширины страницы и перекрытием 8 ч.
[Проверка B3](../../../../scripts/funding_carry_b3.py) использует ровно одну соседнюю
метку с каждой стороны. Они не входят в таблицу ставок. Манифест
`data/funding_carry.b3.json` содержит хеш внешнего файла, хеши проходов, фактические
метки, подтверждения и отчёты по окнам. Версия и SHA-256 манифеста привязаны
к БД. [G2](../../../../scripts/funding_carry_g2.py) сверяет эти связи и воспроизводит
B3 до чтения ставок. На реальных данных запуск G2 относится к Task 3.

### Проверка

Синтетический прогон `python logs/fc22-auth-smoke.py` с заменой сетевых ответов
с тестовым токеном, суточными CSV и имитацией отсутствующих HFT-разделов прошёл от сбора до повторной проверки из G2 на всей часовой сетке.
Контрольный вывод перечня до подстановки синтетических файлов и итог:

~~~text
inventory Counter({'hft': 85704, 'csv': 264, 'replay': 24})
synthetic integration OK
~~~

Первый запуск xdist остановился при сборе тестов из-за текущего времени в заголовке
gzip тестовых данных. Для воспроизводимости задано mtime=0. Повтор из корня проекта
с PYTHONPATH текущего src, корня и локальной установки pyarrow в logs/b3-deps:

~~~powershell
python -m pytest tests/ -q -o addopts=-ra -n auto --dist worksteal
python -m ruff check src/ scripts/funding_carry*.py scripts/load_funding_basis.py tests/test_funding_carry*.py
~~~

~~~text
945 passed, 20 skipped, 1 xfailed in 350.70s (0:05:50)
All checks passed!
~~~

## Task 2.1 · доступ к архивам на 2026-12-22

**Решение на момент проверки источников — перейти к синтетике.** Для каждой пары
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
