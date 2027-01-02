from scripts import primary_publication as p

DAY = "2026-12-17"
AT = DAY+"T15:15:10+05:30"


def test_dated_overrides_no_duplicate_and_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv("VL_PRIMARY_CACHE", str(tmp_path))
    monkeypatch.setenv("VL_CAPTURE_SOURCE", "cloudflare")
    surface = {"date": DAY, "available_at": AT, "atm_iv_pct": 18}
    marks = {s: dict(surface=surface) for s in p.a.KEYS}
    info = {s: {"verifiedArchive": DAY+"-"+s+"-verified-123"} for s in p.a.KEYS}
    report = dict(schema=1, source="cloudflare", day=DAY, indices=info, primaryMarks=marks)
    entries = [dict(name=DAY+"-report-"+"a"*64+".json.gz")]
    monkeypatch.setattr(p.recovered, "read_report", lambda _: (entries, lambda *_: report))
    for symbol in p.a.KEYS:
        (tmp_path / (symbol + ".replay")).write_bytes(b"{}")
    p.refresh(tmp_path)
    assert {x.name for x in tmp_path.iterdir()} == {"latest.json", entries[0]["name"] + ".marks"}
    assert not list(p.history("2026-12-16"))
    obs = ([], [("NIFTY", dict(surface, atm_iv_pct=11))], [], {}, {})
    for _ in range(2):
        result = p.primary(obs, DAY)
        assert result[1] == [("NIFTY", surface), ("BANKNIFTY", surface)]
    bundle = {"marks": {DAY+"_1515": dict(stamp=AT, rows={"SENSEX": {"date": DAY}})}}
    p.secondary(bundle, DAY)
    assert bundle["marks"][DAY+"_1515"]["rows"] == {s: surface for s in p.a.GROUPS["secondary"]}
    monkeypatch.setenv("VL_CAPTURE_SOURCE", "google")
    assert not list(p.history(DAY))
