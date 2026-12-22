import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from crypto_bot.core.exceptions import DataFeedError
from scripts import funding_carry_evidence as e

S = ("BTC/USDT",)
PARTS = [
    e.Partition("csv", S[0], datetime(y, m, 1, tzinfo=UTC))
    for y, m in ((2024, 1), (2025, 6), (2026, 1))
]


def sample(part):
    ms = int(part.at.timestamp()) * 1000
    return e.encode([part.url, 200, "a" * 64, 1, 0, 0, [[ms, ms * 10**6, ms + 3600000, True]]])


def test_resume_and_verify_before_primary(tmp_path, monkeypatch):
    path = tmp_path / "proof.jsonl"
    monkeypatch.setattr(e, "inventory", lambda symbols: iter(PARTS))
    calls = []

    def download(session, part):
        calls.append(part)
        if len(calls) == 2:
            raise DataFeedError("interrupted")
        return sample(part)

    monkeypatch.setattr(e, "download", download)
    with pytest.raises(DataFeedError, match="interrupted"):
        e.collect(path, S)
    assert not path.exists()
    digest = e.collect(path, S)
    assert calls == [PARTS[0], PARTS[1], PARTS[1], PARTS[2]]
    assert len(e.read_evidence(path, digest, S)[S[0]]) == 3
    with pytest.raises(DataFeedError, match="overwrite"):
        e.collect(path, S)
    with pytest.raises(DataFeedError, match="SHA-256"):
        e.read_evidence(path, "0" * 64, S)
    with pytest.raises(DataFeedError, match="universe"):
        e.read_evidence(path, digest, ("ETH/USDT",))
    data = path.read_bytes()
    for changed in (
        data + sample(PARTS[0]),
        data.replace(sample(PARTS[1]), b""),
        data.replace(sample(PARTS[1]), sample(PARTS[0])),
        data.replace(sample(PARTS[1]), e.encode([PARTS[1].url, 200, "a" * 64, 1, 1, 0, []])),
    ):
        path.write_bytes(changed)
        with pytest.raises(DataFeedError):
            e.read_evidence(path, hashlib.sha256(changed).hexdigest(), S)


def test_inventory_utc_edges_and_outages():
    parts = list(e.inventory(S))
    days = [p.at for p in parts if p.source == "csv"]
    assert len(days) == 33 and all(d.day == 1 and d.hour == 0 for d in days)
    hours = [p.at for p in parts if p.source == "hft"]
    assert hours[0] == e.HFT_START
    assert hours[-1] == datetime(2026, 9, 17, 8, tzinfo=UTC)
    assert len(hours) == len(set(hours)) == 1 + (hours[-1] - hours[0]) // e.timedelta(hours=1)


def test_file_missing_distinct_from_failed_request(monkeypatch):
    part = e.Partition("hft", S[0], e.HFT_START)
    response = SimpleNamespace(status_code=404, json=lambda: {"error": "File not found"})
    session = SimpleNamespace(get=lambda *args, **kwargs: response)
    assert e.validate(part, e.download(session, part)) == []
    with pytest.raises(DataFeedError, match="404"):
        e.download(session, PARTS[0])
    response.status_code = 503
    response.headers = {}
    monkeypatch.setattr(e.time, "sleep", lambda delay: None)
    with pytest.raises(DataFeedError, match="503"):
        e.download(session, part)
    with pytest.raises(DataFeedError, match="invalid partition"):
        e.validate(part, sample(PARTS[0]))


def test_authenticated_pool_isolates_providers(monkeypatch):
    hft = e.Partition("hft", S[0], e.HFT_START)
    jobs = list(enumerate([PARTS[0], hft, PARTS[1]] * 25))
    calls = []

    def issue(key):
        calls.append(key)
        return "temporary"

    def download(session, part):
        assert session.headers.get("Authorization") == (
            "Bearer temporary" if part.source == "hft" else None
        )
        assert "X-API-Key" not in session.headers
        return sample(part)

    monkeypatch.setattr(e, "token", issue)
    monkeypatch.setattr(e, "download", download)
    assert list(e.fetch_pending(iter(jobs), "fake")) == [(n, p, sample(p)) for n, p in jobs]
    assert calls == ["fake"]


def test_bad_token_fails_without_exposing_key(monkeypatch):
    monkeypatch.setattr(e.requests, "post", lambda *a, **kw: SimpleNamespace(status_code=401))
    with pytest.raises(DataFeedError, match="token exchange failed") as info:
        e.token("fake-key")
    assert "fake-key" not in str(info.value)
