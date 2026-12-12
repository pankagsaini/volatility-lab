from hashlib import sha256
from io import BytesIO
import gzip
import json
from zipfile import ZipFile

import pytest

from scripts.research.paired_exits import simulate
from scripts.research.wing_divergence import dhan_rows


def pack(tmp_path):
    day = "2025-05-05"
    key = "NIFTY_2025-05-01_2025-05-31.zip"
    bars = [[i, 25000, [["25000CE", 10, 15], ["25000PE", 12, 15]]] for i in range(600, 916)]
    raw = BytesIO()
    with ZipFile(raw, "w") as z:
        z.writestr(day + ".json.gz", gzip.compress(json.dumps(bars).encode()))
    digest = sha256(raw.getvalue()).hexdigest()
    path = tmp_path / f"{key[:-4]}_WEEK_{digest}.zip"
    path.write_bytes(raw.getvalue())
    item = dict(name=key, symbol="NIFTY", cycles={"WEEK": dict(name=path.name, sha256=digest)})
    (tmp_path / "catalog.json").write_text(json.dumps(dict(schema=1, windows={key:item})))
    return path


def test_parallel_and_cached_exit_rows_match_and_recheck_archive(tmp_path, monkeypatch):
    path = pack(tmp_path)
    cache = tmp_path / "cache"
    baseline = dhan_rows(tmp_path, study=simulate)
    assert baseline[0]["status"] == "complete"
    assert dhan_rows(tmp_path, study=simulate, cache=cache, workers=2) == baseline
    cached, = cache.glob("*.json")
    cached.write_bytes(b"truncated")
    assert dhan_rows(tmp_path, study=simulate, cache=cache) == baseline
    assert dhan_rows(tmp_path, cache=cache) != baseline
    monkeypatch.setattr(gzip, "decompress", lambda _: pytest.fail("cache hit decoded again"))
    assert dhan_rows(tmp_path, study=simulate, cache=cache) == baseline
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="checksum"):
        dhan_rows(tmp_path, study=simulate, cache=cache)
