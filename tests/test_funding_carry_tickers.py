import gzip
import io
import json
from datetime import UTC, date, datetime

import pytest

from crypto_bot.core.exceptions import DataFeedError
from scripts.funding_carry_b3 import Observation
from scripts.funding_carry_tickers import (
    parse_cryptohft_parquet,
    parse_tardis_csv,
    parse_tardis_replay,
)

UTC_HOUR = datetime(2026, 1, 1, tzinfo=UTC)
EPOCH_MS = 1_767_225_600_000
NEXT_MS = EPOCH_MS + 3_600_000
LATER_MS = NEXT_MS + 3_600_000
NS = 1_000_000


def tardis_csv(*rows: tuple[str, str, int, int, int | str]) -> bytes:
    header = "exchange,symbol,timestamp,local_timestamp,funding_timestamp,funding_rate\n"
    return gzip.compress(
        (header + "".join(",".join(map(str, row)) + ",unused\n" for row in rows)).encode(), mtime=0
    )


def csv_row(exchange_us: int, received_us: int, funding_ms: int | None):
    return (
        "bybit",
        "BTCUSDT",
        exchange_us,
        received_us,
        "" if funding_ms is None else funding_ms * 1000,
    )


def test_tardis_csv_keeps_distinct_announcements_and_deduplicates_hour():
    base_us = EPOCH_MS * 1000
    data = tardis_csv(
        csv_row(base_us + 1001, base_us + 1002, NEXT_MS),
        csv_row(base_us + 1100, base_us + 1101, LATER_MS),
        csv_row(base_us + 1700, base_us + 1701, NEXT_MS),
        csv_row(base_us + 901, base_us + 920, NEXT_MS),
        csv_row(base_us + 1800, base_us + 1801, None),
        csv_row(base_us + 1900, NEXT_MS * 1000, NEXT_MS),
    )
    result = parse_tardis_csv(data, "BTC/USDT", UTC_HOUR.date())
    assert (result.rows, result.empty, result.late) == (6, 1, 1)
    assert result.states == (
        Observation(EPOCH_MS, (base_us + 920) * 1000, NEXT_MS),
        Observation(EPOCH_MS + 1, (base_us + 1101) * 1000, LATER_MS),
    )
    assert result.observations == (
        Observation(EPOCH_MS + 1, (base_us + 1101) * 1000, LATER_MS),
        Observation(EPOCH_MS + 1, (base_us + 1701) * 1000, NEXT_MS),
    )


def test_tardis_csv_keeps_carried_state_for_consistency_only():
    base_us = EPOCH_MS * 1000
    data = tardis_csv(
        csv_row(base_us + 1001, base_us + 1002, LATER_MS),
        csv_row(base_us + 3_600_000_000, base_us + 3_600_000_001, LATER_MS),
        csv_row(base_us + 3_600_000_001, base_us + 3_600_000_002, None),
        csv_row(base_us + 3_600_000_002, base_us + 3_600_000_003, LATER_MS),
    )
    result = parse_tardis_csv(data, "BTC/USDT", UTC_HOUR.date())
    assert len(result.states) == 2
    assert result.observations == ()


@pytest.mark.parametrize(
    ("data", "day", "reason"),
    [
        (b"not gzip", UTC_HOUR.date(), "unreadable"),
        (gzip.compress(b"not header", mtime=0), UTC_HOUR.date(), "schema"),
        (tardis_csv(), UTC_HOUR.date(), "no rows"),
        (
            tardis_csv(csv_row(EPOCH_MS * 1000, EPOCH_MS * 1000, NEXT_MS)),
            date(2026, 1, 2),
            "outside partition",
        ),
        (
            tardis_csv(("bybit", "ETHUSDT", EPOCH_MS * 1000, EPOCH_MS * 1000, NEXT_MS * 1000)),
            UTC_HOUR.date(),
            "contract",
        ),
    ],
)
def test_tardis_csv_invalid_partition(data, day, reason):
    with pytest.raises(DataFeedError, match=reason):
        parse_tardis_csv(data, "BTC/USDT", day)


def replay_line(receive: str, kind: str, exchange_ms: int, **update) -> bytes:
    message = dict(
        topic="tickers.BTCUSDT", type=kind, ts=exchange_ms, data=dict(symbol="BTCUSDT", **update)
    )
    return f"{receive} {json.dumps(message)}\n".encode()


def test_replay_deduplicates_delta_across_late_snapshot_without_carrying_empty_delta():
    end_ms = EPOCH_MS + 1000
    data = (
        replay_line(
            "2026-01-01T00:00:00.000000001Z", "snapshot", EPOCH_MS, nextFundingTime=str(end_ms)
        )
        + replay_line("2026-01-01T00:00:00.5Z", "delta", EPOCH_MS + 500)
        + replay_line(
            "2026-01-01T00:00:00.999999999Z", "delta", EPOCH_MS + 900, nextFundingTime=str(NEXT_MS)
        )
        + replay_line(
            "2026-01-01T00:00:01.000000000Z",
            "snapshot",
            EPOCH_MS + 1000,
            nextFundingTime=str(end_ms),
        )
        + replay_line(
            "2026-01-01T00:00:01.100000000Z", "delta", EPOCH_MS + 900, nextFundingTime=str(NEXT_MS)
        )
    )
    result = parse_tardis_replay(gzip.compress(data), "BTC/USDT", UTC_HOUR)
    assert (result.rows, result.empty, result.late) == (5, 1, 1)
    assert result.observations == (
        Observation(EPOCH_MS, EPOCH_MS * NS + 1, end_ms),
        Observation(EPOCH_MS + 900, end_ms * NS - 1, NEXT_MS),
    )


@pytest.mark.parametrize("outer_zstd", [False, True])
def test_cryptohft_parquet_precise_arrival_and_optional_zstd(outer_zstd):
    import pyarrow as pa
    import pyarrow.parquet as pq

    buf = io.BytesIO()
    pq.write_table(
        pa.table(
            {
                "symbol": ["BTCUSDT"] * 4,
                "received_time": [
                    NEXT_MS * NS - 1,
                    NEXT_MS * NS - 1,
                    NEXT_MS * NS - 1,
                    NEXT_MS * NS - 1,
                ],
                "event_time": [NEXT_MS - 2, NEXT_MS - 2, NEXT_MS - 2, NEXT_MS - 2],
                "next_funding_time": [NEXT_MS, NEXT_MS, None, NEXT_MS - 1],
                "funding_rate": ["unused"] * 4,
            }
        ),
        buf,
    )
    payload = buf.getvalue()
    if outer_zstd:
        payload = pa.compress(payload, codec="zstd", asbytes=True)
    parsed = parse_cryptohft_parquet(payload, "BTC/USDT", UTC_HOUR)
    assert (parsed.rows, parsed.empty, parsed.late) == (4, 1, 1)
    assert parsed.observations == (Observation(NEXT_MS - 2, NEXT_MS * NS - 1, NEXT_MS),)
    with pytest.raises(DataFeedError, match="contract"):
        parse_cryptohft_parquet(payload, "ETH/USDT", UTC_HOUR)
    with pytest.raises(DataFeedError, match="unreadable"):
        parse_cryptohft_parquet(payload[:-10], "BTC/USDT", UTC_HOUR)
