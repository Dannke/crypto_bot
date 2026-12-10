from contextlib import closing

import pytest

from crypto_bot.simulation import seed_history
from crypto_bot.storage import Database, Repositories
from scripts import seed_history_sync


@pytest.mark.parametrize("synchronous", [False, True])
async def test_seed_overlapping_pages_and_repeat(tmp_path, monkeypatch, capsys, synchronous):
    """Two overlapping responses, end-of-window clipping and an identical rerun."""
    db_path = tmp_path / "history.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "seed.log"))
    monkeypatch.setenv("CRYPTO_BOT_MODE", "signal_only")
    start = 1_735_689_600_000  # 2025-01-01 00:00 UTC
    step = 3_600_000
    pages = [[-1, 0, 0, 1], [1, 2], [5]]
    calls = []

    def page(symbol, timeframe, *, since, limit):
        i = len(calls)
        calls.append(since)
        assert i < len(pages), "loader requested the same stale page again"
        return [[start + h * step, 10, 12, 9, 11, 5] for h in pages[i]]

    class Client:
        def __init__(self, config):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

    class SyncClient(Client):
        fetch_ohlcv = staticmethod(page)

    class AsyncClient(Client):
        async def fetch_ohlcv(self, *args, **kwargs):
            return page(*args, **kwargs)

    monkeypatch.setattr(seed_history_sync, "MarketDataClientSync", SyncClient)
    monkeypatch.setattr(seed_history, "MarketDataClient", AsyncClient)
    for expected in [3, 0]:
        calls.clear()
        args = ("BTC/USDT", "1h", "2025-01-01", "2025-01-01T04:00:00Z")
        if synchronous:
            seed_history_sync._run(*args)
        else:
            await seed_history._run(*args)
        assert calls == [start, start + step + 1, start + 2 * step + 1]
        assert f"Done: {expected} candles seeded" in capsys.readouterr().out
    with closing(Database(db_path, read_only=True)) as db:
        candles = Repositories(db).candles.fetch_since("BTC/USDT", "1h", 0, market="unverified")
        assert [c.timestamp for c in candles] == [start, start + step, start + 2 * step]


def test_utc_window_with_offset_and_default_lookback():
    from crypto_bot.simulation.time_window import resolve_utc_window

    start, end = resolve_utc_window(None, "2025-01-01T07:00:00+07:00", default_days=7)
    assert end == 1_735_689_600_000
    assert end - start == 7 * 86_400_000
    assert resolve_utc_window("2025-01-01", "2025-01-01T01:00Z", default_days=30) == (
        end, end + 3_600_000,
    )


def test_stale_page_is_reported(tmp_path):
    from crypto_bot.core.exceptions import DataFeedError
    from crypto_bot.simulation.seed_history import store_page

    with closing(Database(tmp_path / "stale.db")) as db, pytest.raises(DataFeedError, match="no progress"):
        store_page(Repositories(db).candles, "BTC/USDT", "1h", [[7, 1, 1, 1, 1, 1]], 8, 10)


@pytest.mark.parametrize(("start", "end", "flag"), [
    ("bad", None, "--start"), (None, "bad", "--end"),
    ("2025-01-02", "2025-01-01", "--end"), ("2025-01-01", "2025-01-01", "--end"),
])
def test_invalid_utc_window(start, end, flag):
    from crypto_bot.simulation.time_window import resolve_utc_window

    with pytest.raises(ValueError, match=flag):
        resolve_utc_window(start, end, default_days=7)
