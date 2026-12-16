"""Synthetic tests of the immutable last settlement supplement."""
import asyncio

import pytest

from crypto_bot.data.funding import FundingEvent, HistoricalFundingSource
from scripts import carry_terminal as terminal
from scripts.load_funding_basis import END, HOUR, SYMBOLS


def test_exact_endpoint_and_no_overwrite(tmp_path, monkeypatch):
    path = tmp_path / "events.json"
    calls = []

    async def fake(session, symbol, start, end):
        calls.append((symbol, start, end))
        return [FundingEvent(symbol, END, 0.0001, None)]

    monkeypatch.setattr(terminal, "fetch_funding", fake)
    digest = asyncio.run(terminal.download(path))
    with pytest.raises(FileExistsError):
        asyncio.run(terminal.download(path))
    assert calls == [(symbol, END - 1, END + 1) for symbol in SYMBOLS]
    source = HistoricalFundingSource()
    for symbol in SYMBOLS:
        source.load_events(symbol, [FundingEvent(symbol, END - 8 * HOUR, -0.001, None)])
    assert terminal.apply_terminal(source, path) == digest
    with pytest.raises(ValueError, match="duplicate"):
        terminal.apply_terminal(source, path)
    for symbol in SYMBOLS:
        assert len(source.events_up_to(END - 1, symbol)) == 1
        assert len(source.events_up_to(END, symbol)) == 2


@pytest.mark.parametrize("event", [
    FundingEvent(SYMBOLS[0], END, 0.1, None),
    FundingEvent(SYMBOLS[1], END - 1, 0.1, None),
    FundingEvent(SYMBOLS[1], END, float("nan"), None),
    FundingEvent(SYMBOLS[1], END, 0.1, 0),
])
def test_bad_event_never_published(tmp_path, event):
    path = tmp_path / "bad.json"
    with pytest.raises(ValueError):
        terminal.save_terminal(path, [FundingEvent(SYMBOLS[0], END, 0.1, None), event])
    assert not path.exists()
