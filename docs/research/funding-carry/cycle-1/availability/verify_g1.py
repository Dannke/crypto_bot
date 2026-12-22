"""Reproduce the admission summary without evaluating a signal."""

import hashlib
import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from scripts import funding_carry_load as l
from scripts.funding_carry_evidence import inventory


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


evidence = Path("data/funding_carry_evidence.jsonl")
symbols = l.candidates()
doc = l.read_manifest(l.MANIFEST, sha(l.MANIFEST), symbols)
obs = l.read_evidence(evidence, doc["evidence_sha256"], symbols)
print("hashes", sha(evidence), sha(l.MANIFEST), sha(l.OUTPUT))
db = sqlite3.connect(l.OUTPUT.as_uri() + "?mode=ro&immutable=1", uri=True)
meta = dict(db.execute("SELECT key,value FROM schema_meta"))
assert meta["funding_carry_manifest_sha256"] == sha(l.MANIFEST)
assert meta["funding_carry_manifest_version"] == str(l.MANIFEST_VERSION)
assert meta["funding_carry_symbols"] == json.dumps(symbols)
assert meta["funding_carry_instrument_sha256"] == l.base.SNAPSHOT_SHA256
assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
actual = {s: [] for s in symbols}
for s, t in db.execute(
    "SELECT symbol,funding_time_ms FROM funding_rates ORDER BY symbol,funding_time_ms"
):
    actual[s].append(t)
for s in symbols:
    report = doc["reports"][s]
    actual[s] = [report["left_ms"], *actual[s], report["right_ms"]]
assert l.audit_b3(symbols, actual, obs, l.START, l.research_windows()) == doc["reports"]
print("integrity, manifest, B3 replay OK")
print("symbol window events confirmed fraction max_uncovered_h")
for s in symbols:
    report = doc["reports"][s]
    for w in l.research_windows():
        vals = report["windows"][w]
        print(
            s,
            w,
            *(
                vals[k]
                for k in (
                    "observed_count",
                    "confirmed_count",
                    "confirmed_fraction",
                    "max_uncovered_h",
                )
            ),
        )
    print(s, "changes", report["changes"])
    print(s, "passes", *doc["passes_sha256"][s])
violations = sum(
    Decimal(str(v[0])) * 10**8 != (Decimal(str(v[0])) * 10**8).to_integral_value()
    for v in db.execute(
        "SELECT funding_rate FROM funding_rates WHERE funding_time_ms>? AND funding_time_ms<=?",
        (l.base.TRAIN_START, l.base.TRAIN_END),
    )
)
print("train resolution violations", violations)
assert not violations
missing = db.execute("""SELECT count(*) FROM funding_rates f
LEFT JOIN candles c ON c.symbol=f.symbol AND c.market='linear' AND c.timeframe='1h'
AND c.ts_ms=f.funding_time_ms-3600000
WHERE f.mark_price IS NULL AND c.ts_ms IS NULL""").fetchone()[0]
print("missing fallback close at settlement", missing)
assert missing == 0
db.close()
counts = {}
with evidence.open("rb") as src:
    next(src)
    for part, line in zip(inventory(symbols), src, strict=True):
        row = json.loads(line)
        count = counts.setdefault(part.source, [0, 0, 0, 0, 0])
        if row[1] == 404:
            count[1] += 1
        else:
            count[0] += 1
            for i in range(3):
                count[2 + i] += row[3 + i]
print("source [files, missing, rows, empty, late]", counts)
for w in l.research_windows():
    values = [r["windows"][w]["confirmed_fraction"] for r in doc["reports"].values()]
    print(w, "external coverage", f"{min(values):.2%}", f"{max(values):.2%}")
