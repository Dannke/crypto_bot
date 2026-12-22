"""Read Bybit ticker archive timestamps without using price or rate columns."""

import csv
import gzip
import io
import json
import re
import zlib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from crypto_bot.core.exceptions import DataFeedError
from scripts.funding_carry_b3 import Observation

NS_PER_MS = 1_000_000
MS_PER_HOUR = 3_600_000
NS_PER_DAY = 24 * MS_PER_HOUR * NS_PER_MS
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TARDIS_COLUMNS = ["exchange", "symbol", "timestamp", "local_timestamp", "funding_timestamp"]
HFT_COLUMNS = ["symbol", "event_time", "received_time", "next_funding_time"]
REPLAY_RECEIVED = re.compile(rb"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z")


@dataclass(frozen=True)
class Parsed:
    rows: int
    empty: int
    late: int
    observations: tuple[Observation, ...]
    states: tuple[Observation, ...] = ()


def _epoch_ns(utc: datetime) -> int:
    delta = utc - EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000


def _partition_ns(instant: datetime, step: timedelta) -> tuple[int, int]:
    if instant.utcoffset() != timedelta(0) or (instant - EPOCH) % step:
        raise DataFeedError("B3 ticker partition must be aligned on UTC")
    return _epoch_ns(instant), _epoch_ns(instant + step)


def _wire_symbol(symbol: str) -> str:
    if re.fullmatch(r"[A-Z0-9]+/USDT", symbol) is None:
        raise DataFeedError("B3 ticker symbol must be BASE/USDT")
    return symbol.replace("/", "")


@dataclass
class _Partition:
    start_ns: int
    stop_ns: int
    rows: int = 0
    empty: int = 0
    late: int = 0
    observations: dict[tuple[int, int], Observation] = field(default_factory=dict)

    states: dict[tuple[int, int], Observation] = field(default_factory=dict)

    def add(
        self,
        exchange_ns: int,
        received_ns: int,
        next_ms: int | None,
        *,
        csv_state: bool = False,
        csv_change: bool = False,
    ) -> None:
        if not self.start_ns <= received_ns < self.stop_ns:
            raise DataFeedError("B3 ticker receive time outside partition")
        if exchange_ns <= 0 or abs(received_ns - exchange_ns) >= NS_PER_DAY:
            raise DataFeedError("B3 ticker invalid exchange time")
        self.rows += 1
        if next_ms is None:
            self.empty += 1
            return
        if next_ms <= 0:
            raise DataFeedError("B3 ticker invalid next funding time")
        if max(exchange_ns, received_ns) >= next_ms * NS_PER_MS:
            self.late += 1
            return
        exchange_ms = exchange_ns // NS_PER_MS
        # В одном биржевом часе следующая метка на сетке 1h одинакова.
        # Самое раннее наблюдение сохраняет проверку у смены шага.
        key = exchange_ms // MS_PER_HOUR, next_ms
        if csv_state:
            self._keep_first(self.states, key, exchange_ms, received_ns, next_ms)
        if not csv_state or csv_change:
            self._keep_first(self.observations, key, exchange_ms, received_ns, next_ms)

    @staticmethod
    def _keep_first(
        observations: dict[tuple[int, int], Observation],
        key: tuple[int, int],
        exchange_ms: int,
        received_ns: int,
        next_ms: int,
    ) -> None:
        previous = observations.get(key)
        if previous is None or (exchange_ms, received_ns) < (
            previous.exchange_ms,
            previous.received_ns,
        ):
            observations[key] = Observation(exchange_ms, received_ns, next_ms)

    def result(self) -> Parsed:
        if not self.rows:
            raise DataFeedError("B3 ticker partition has no rows")
        return Parsed(
            self.rows,
            self.empty,
            self.late,
            tuple(self.observations.values()),
            tuple(self.states.values()),
        )


def parse_tardis_csv(data: bytes, symbol: str, day: date) -> Parsed:
    """Parse normalized derivative tickers for a UTC receive day."""
    wire = _wire_symbol(symbol)
    partition = _Partition(*_partition_ns(datetime.combine(day, time(), UTC), timedelta(days=1)))
    try:
        with (
            gzip.GzipFile(fileobj=io.BytesIO(data)) as archive,
            io.TextIOWrapper(archive, encoding="utf-8", newline="") as stream,
        ):
            rows = csv.reader(stream, strict=True)
            header = next(rows, [])
            if header[:5] != TARDIS_COLUMNS or len(header) != len(set(header)):
                raise DataFeedError("B3 unexpected Tardis CSV schema")
            previous_next_ms = None
            for row in rows:
                if len(row) != len(header) or row[:2] != ["bybit", wire]:
                    raise DataFeedError("B3 invalid Tardis CSV row or contract")
                exchange_us, received_us = int(row[2]), int(row[3])
                next_ms = None
                if row[4]:
                    next_ms, remainder = divmod(int(row[4]), 1000)
                    if remainder:
                        raise DataFeedError("B3 non-integral next funding milliseconds")
                change = previous_next_ms is not None and next_ms != previous_next_ms
                partition.add(
                    exchange_us * 1000,
                    received_us * 1000,
                    next_ms,
                    csv_state=True,
                    csv_change=change,
                )
                if next_ms is not None:
                    previous_next_ms = next_ms
    except (OSError, EOFError, ValueError, csv.Error, zlib.error) as exc:
        raise DataFeedError("B3 unreadable Tardis CSV archive") from exc
    return partition.result()


def parse_cryptohft_parquet(data: bytes, symbol: str, hour: datetime) -> Parsed:
    """Parse an hourly CryptoHFTData partition in either archived format."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise DataFeedError("B3 CryptoHFTData parsing requires pyarrow") from exc

    wire = _wire_symbol(symbol)
    partition = _Partition(*_partition_ns(hour, timedelta(hours=1)))
    try:
        buf = io.BytesIO(data)
        if data.startswith(bytes.fromhex("28b52ffd")):
            with pa.CompressedInputStream(buf, "zstd") as archive:
                buf = io.BytesIO(archive.read())
        tickers = pq.read_table(buf, columns=HFT_COLUMNS)
        for actual, exchange_ms, received_ns, next_ms in zip(
            *(column.to_pylist() for column in tickers.columns), strict=True
        ):
            if actual != wire:
                raise DataFeedError("B3 CryptoHFTData contract mismatch")
            if type(exchange_ms) is not int or type(received_ns) is not int:
                raise DataFeedError("B3 CryptoHFTData timestamps must be integers")
            if next_ms is not None and type(next_ms) is not int:
                raise DataFeedError("B3 CryptoHFTData funding time must be an integer")
            partition.add(exchange_ms * NS_PER_MS, received_ns, next_ms)
    except (OSError, ValueError, KeyError) as exc:
        raise DataFeedError("B3 unreadable CryptoHFTData archive") from exc
    return partition.result()


def _receive_ns(value: bytes) -> int:
    match = REPLAY_RECEIVED.fullmatch(value)
    if match is None:
        raise DataFeedError("B3 invalid Tardis replay receive time")
    base, fraction = match.groups()
    stamp = datetime.fromisoformat(base.decode()).replace(tzinfo=UTC)
    return _epoch_ns(stamp) + int((fraction or b"").ljust(9, b"0"))


def parse_tardis_replay(data: bytes, symbol: str, minute: datetime) -> Parsed:
    """Parse explicit announcements in a Bybit ticker replay receive minute."""
    wire = _wire_symbol(symbol)
    partition = _Partition(*_partition_ns(minute, timedelta(minutes=1)))
    try:
        if data.startswith(b"\x1f\x8b"):
            data = gzip.decompress(data)
        for line in data.splitlines():
            if not line:
                continue
            receive, raw = line.split(b" ", 1)
            message = json.loads(raw)
            topic = message.get("topic")
            if topic is None:
                continue
            payload = message["data"]
            if topic != f"tickers.{wire}" or payload.get("symbol") != wire:
                raise DataFeedError("B3 Tardis replay contract mismatch")
            if message.get("type") not in {"snapshot", "delta"} or type(message["ts"]) is not int:
                raise DataFeedError("B3 invalid Tardis replay ticker")
            announced = payload.get("nextFundingTime")
            if announced is None or announced == "":
                next_ms = None
            elif type(announced) is int or (isinstance(announced, str) and announced.isdecimal()):
                next_ms = int(announced)
            else:
                raise DataFeedError("B3 invalid Tardis replay funding time")
            partition.add(message["ts"] * NS_PER_MS, _receive_ns(receive), next_ms)
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError, zlib.error) as exc:
        raise DataFeedError("B3 unreadable Tardis replay archive") from exc
    return partition.result()
