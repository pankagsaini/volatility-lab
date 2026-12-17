import gzip
from hashlib import sha256
import json

import pytest

from scripts.verify_d1_archive import verify


def fixture(root, *, extra_minute=False, mismatch=False):
    minute = 1797479100000
    name = "2026-12-17-NIFTY-"
    expiry = "2026-12-22"
    meta = dict(symbol="NIFTY", minute=minute, requested_ms=minute + 1, received_ms=minute + 2)
    stats = dict(expected=1, front=1, full=1)
    payload = gzip.compress(json.dumps([{"expiry": expiry}]).encode())
    book = gzip.compress(b'{"quotes": {}, "batches": [], "contracts": []}')
    entries = [
        dict(**meta, kind="chain", expiry="2026-12-19" if mismatch else expiry, offset=0, size=len(payload)),
        dict(**meta, kind="book", label=expiry, offset=len(payload), size=len(book)),
    ]
    header = dict(schema=1, symbol="NIFTY", day="2026-12-17", broker="Upstox", via="Cloudflare",
                  dates=[expiry], times=[minute], entries=entries, stats=stats, iv=[dict(**meta, expiry=expiry)])
    data = json.dumps(header).encode() + b"\n" + payload + book
    digest = sha256(data).hexdigest()
    chunk = root / (name + "0915-" + digest + ".vl1")
    chunk.write_bytes(data)
    slots = [minute, minute + 60000] if extra_minute else [minute]
    manifest = dict(source="Upstox via Cloudflare", symbol="NIFTY", day="2026-12-17", slots=slots,
                    files=[dict(name=chunk.name, hash=digest, size=len(data), stats=stats)])
    raw = json.dumps(manifest).encode()
    path = root / (name + "manifest-" + sha256(raw).hexdigest() + ".json")
    path.write_bytes(raw)
    return path, chunk


def test_private_d1_archive_verification(tmp_path):
    manifest, chunk = fixture(tmp_path)
    assert verify(manifest) == dict(day="2026-12-17", symbol="NIFTY", slots=1, members=2, paired=1, full=1)
    chunk.write_bytes(chunk.read_bytes()[:-1])
    with pytest.raises(ValueError):
        verify(manifest)


@pytest.mark.parametrize("defect", ["extra_minute", "mismatch"])
def test_valid_hashes_cannot_hide_missing_slot_or_wrong_expiry(tmp_path, defect):
    manifest, _ = fixture(tmp_path, **{defect: True})
    with pytest.raises(ValueError):
        verify(manifest)
