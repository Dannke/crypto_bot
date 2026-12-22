import csv
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

root = Path(__file__).parent


def read(name):
    with (root / (name + ".csv")).open(encoding="utf-8-sig") as src:
        return list(csv.DictReader(src))


t = read("tardis21")
h = read("hft21")
raw = read("raw21all")
symbols = ["BTC", "ETH", "SOL", "XRP", "AVAX", "ADA", "DOGE", "BNB"]
assert len({(r["symbol"], r["day"]) for r in raw}) == 24
assert len(t) == 264 and len(raw) == 24 and len(h) == 58
assert len({r["url"] for r in t + h}) == len(t + h)
assert all(r["status"] == "ok" for r in t)
assert all(r["status"] in ("200", "404") for r in h)
assert all(
    r["bytes"] == r["content_length"] and len(r["sha256"]) == 64
    for r in t + h
    if r["status"] != "404"
)
print(
    "Tardis files bytes rows empty late",
    len(t),
    *(sum(int(r[k]) for r in t) for k in ("bytes", "rows", "empty", "late")),
)
print("symbol train validation test (days/unique next times/raw matches)")
for s in symbols:
    line = []
    for a, b in zip(
        ("2024-01-01", "2025-05-10", "2025-11-24"),
        ("2025-05-10", "2025-11-24", "2026-09-17"),
        strict=True,
    ):
        days = {r["day"]: r for r in t if r["symbol"] == s and a <= r["day"] < b}
        events = set()
        for d in days.values():
            for triple in d["triples_us"].split():
                u, v, tau = map(int, triple.split("/"))
                assert max(u, v) < tau
                assert (
                    a + "T00:00:00"
                    < datetime.fromtimestamp(tau / 1e6, UTC).isoformat()[:19]
                    <= b + "T00:00:00"
                )
                events.add(tau)
        matches = set()
        for r in raw:
            if r["symbol"] != s or r["day"] not in days:
                continue
            assert r["status"] == "200" and len(r["sha256"]) == 64
            for event in r["explicit"].split():
                kind, local, u, tau = event.split("/")
                if int(u) < int(tau) and datetime.fromisoformat(
                    local.replace("Z", "+00:00")
                ).timestamp() * 1000 < int(tau):
                    assert any(
                        int(x.split("/")[2]) == int(tau) * 1000
                        for x in days[r["day"]]["triples_us"].split()
                    )
                    matches.add(int(tau))
        assert len(matches) == 1 and len(events) == 3 * len(days)
        line.append(f"{len(days)}/{len(events)}/{len(matches)}")
    print(s, *line)
print("CryptoHFTData UTC | 200 | 404 | nonempty timely symbols | bytes")
for hour in sorted({r["hour"] for r in h}):
    rows = [r for r in h if r["hour"] == hour]
    ok = [r for r in rows if r["status"] == "200"]
    print(
        hour,
        len(ok),
        len(rows) - len(ok),
        sum(int(r["triples"]) > 0 for r in ok),
        sum(int(r["bytes"]) for r in ok),
    )


def hours(a, b):
    return int((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 3600)


val = hours("2025-06-28", "2025-11-24")
test = (
    hours("2025-11-24", "2026-09-17T09")
    - hours("2025-11-26T10", "2025-12-26T20")
    - hours("2026-04-13T15", "2026-04-14T22")
)
ok = [r for r in h if r["status"] == "200"]
print(
    "HFT candidate hours per symbol val/test; files; estimated bytes; minutes at 60/min",
    val,
    test,
    (val + test) * 8,
    round(sum(int(r["bytes"]) for r in ok) / len(ok) * (val + test) * 8),
    round((val + test) * 8 / 60, 1),
)

# Разделы по времени получения. Края расширены на максимальный шаг модели.


def inventory():
    start = datetime(2023, 12, 24, 16)
    end = datetime(2026, 9, 17, 9)
    observed = {(r["symbol"], r["hour"]): r["status"] for r in h}
    while start < end:
        hour = start.strftime("%Y-%m-%d/%H")
        for s in symbols:
            if hour < "2025-06-28/00":
                status = "before_catalog"
            elif (
                "2025-11-26/10" <= hour <= "2025-12-26/19"
                or "2026-04-13/15" <= hour <= "2026-04-14/21"
            ):
                status = "reported_gap"
            elif "2025-11-21/07" <= hour <= "2025-11-26/09":
                status = "partial_gap_check"
            else:
                status = "unchecked"
            yield s, hour, status, observed.get((s, hour), "")
        start += timedelta(hours=1)


counts = Counter(x[2] for x in inventory())
assert counts["unchecked"] + counts["partial_gap_check"] == (val + test) * len(symbols)
print("HFT inventory", dict(counts))
if "--inventory" in sys.argv:
    with open("logs/hft-hours.csv", "x", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["symbol", "utc_hour", "catalog", "sample_http"])
        writer.writerows(inventory())
