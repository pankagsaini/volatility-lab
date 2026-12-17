import pytest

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
    p.refresh(tmp_path)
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


def test_expiry_does_not_fill_invalid_iv_or_accept_wrong_series(monkeypatch):
    monkeypatch.setenv("VL_CAPTURE_SOURCE", "cloudflare")
    start = p.a.minute(p.datetime.fromisoformat(AT))
    report = dict(day=DAY, through=None, source="cloudflare", indices={
        s: dict(primaryPack=s, verifiedArchive="archive") for s in p.a.KEYS})
    points = [[start+100, 100, 14], [start+60100, 125, None]]
    def load(s, label):
        doc = dict(schema=1, day=DAY, symbol=s, archive="archive")
        if s == "SENSEX":
            doc.update(window=dict(start=start, end=start+120000), series=points, basis=[])
        return doc
    recovery = report, load
    assert p.expiry("secondary", DAY, recovery)[1] == {"SENSEX": points}
    points.append(points[0])
    with pytest.raises(ValueError):
        p.expiry("secondary", DAY, recovery)
    monkeypatch.setenv("VL_CAPTURE_SOURCE", "google")
    assert p.expiry("secondary", DAY, recovery) is None
