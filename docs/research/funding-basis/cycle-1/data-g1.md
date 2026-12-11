# Task 4. Проверка данных G1

**2026-12-10.** G1 пройден при загрузке с Bybit mainnet. База `data/funding_basis.db` хранится
локально. Зарегистрированное окно и условия проверки описаны в [плане](../plan.md#task-4--данные--m--pr-7).

## Загрузка и покрытие

Команда из корня проекта в PowerShell.

```powershell
.\.venv\Scripts\python.exe .\scripts\load_funding_basis.py
```

Вывод загрузчика от 2026-12-10, без строк прогресса.

```text
BTC/USDT spot: launchTime absent
BTC/USDT linear: launchTime 2020-03-15 00:00 UTC
ETH/USDT spot: launchTime absent
ETH/USDT linear: launchTime 2021-03-15 00:00 UTC
Bybit mainnet: [2023-12-25 00:00 UTC, 2026-09-17 00:00 UTC)
BTC/USDT spot 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
BTC/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
train: [2024-01-01 00:00 UTC, 2025-05-10 00:00 UTC); 11880 hourly bars
validation: [2025-05-10 00:00 UTC, 2025-11-24 00:00 UTC); 4752 hourly bars
test: [2025-11-24 00:00 UTC, 2026-09-17 00:00 UTC); 7128 hourly bars
BTC/USDT linear funding: 2991; 2023-12-25 00:00 UTC to 2026-09-16 16:00 UTC; gaps 0; edge gap 0; duplicates 0; off-grid 0; missing markPrice 2991/2991 (100.0%)
ETH/USDT spot 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
ETH/USDT linear 1h: 23928/23928; missing 0; duplicates 0; off-grid 0
ETH/USDT linear funding: 2991; 2023-12-25 00:00 UTC to 2026-09-16 16:00 UTC; gaps 0; edge gap 0; duplicates 0; off-grid 0; missing markPrice 2991/2991 (100.0%)
Margin snapshot: 2 symbols at 2026-12-10 11:36 UTC
G1 passed: C:\Pythonpro\crypto_bot\data\funding_basis.db (schema v12)
```

При отсутствии `markPrice` применяется зарегистрированное правило оценки по закрытию
часовой свечи `linear` к моменту фандинга.

## Проверка готовой базы

```powershell
@'
import sqlite3
from pathlib import Path

path = Path('data/funding_basis.db').resolve()
with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
    print('quick_check:', db.execute('PRAGMA quick_check').fetchone()[0])
    print('schema:', db.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0])
    print('candles:', db.execute('SELECT symbol, market, timeframe, COUNT(*) FROM candles GROUP BY symbol, market, timeframe ORDER BY symbol, market').fetchall())
    print('funding:', db.execute('SELECT symbol, COUNT(*), COUNT(mark_price) FROM funding_rates GROUP BY symbol ORDER BY symbol').fetchall())
    print('margin snapshot:', db.execute('SELECT COUNT(*) FROM funding_basis_margin_snapshot').fetchone()[0])
'@ | .\.venv\Scripts\python.exe -
```

```text
quick_check: ok
schema: 12
candles: [('BTC/USDT', 'linear', '1h', 23928), ('BTC/USDT', 'spot', '1h', 23928), ('ETH/USDT', 'linear', '1h', 23928), ('ETH/USDT', 'spot', '1h', 23928)]
funding: [('BTC/USDT', 2991, 0), ('ETH/USDT', 2991, 0)]
margin snapshot: 2
```

```powershell
(Get-FileHash .\data\funding_basis.db -Algorithm SHA256).Hash
```

```text
ACA93B4615752AFDCE6647BC4E01C64ABEC7DC009F9C088B410C0295E611F95C
```
