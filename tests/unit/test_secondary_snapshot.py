"""Secondary cold-start releases must keep one intact, dated three-index capture."""
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest

from scripts import publish_secondary_snapshot as snapshot


def report(stamp):
    day = stamp.date().isoformat()
    expiry = (stamp.date() + timedelta(days=10)).isoformat()
    at = stamp.isoformat()
    start = int(stamp.replace(hour=9, minute=15).timestamp() * 1000)
    end = int(stamp.replace(hour=15, minute=45).timestamp() * 1000)
    window = {"start": start, "end": end}
    session = {"day": day, **window, "exchanges": {"BFO": window, "NFO": window}}
    indices, quotes, records = {}, {}, []
    for sym, key in snapshot.KEYS.items():
        indices[sym] = {"option_expiries": [expiry], "contracts": {expiry: {"lot_size": 25, "weekly": False}}}
        quotes[key] = {"instrument_token": key, "last_price": 100, "timestamp": at}
        records.append({"label": sym + "|" + expiry, "retrieved_at": at, "chain_retrieved_at": at, "data": [
            {"underlying_key": key, "underlying_spot_price": 100, "expiry": expiry, "strike_price": 100}]})
    records.append({"label": "quotes", "retrieved_at": at, "data": quotes})
    return {"schema": 1, "provider": "Upstox", "feed": "index-pilot", "mode": "snapshot", "status": "complete",
            "retrieved_at": at, "day": day, "exchange_session": session, "catalogue": {"day": day, "indices": indices},
            "records": records, "capture_slot": "minute"}


AT = datetime(2025, 12, 8, 11, 30, tzinfo=snapshot.IST)


def test_validated_requires_all_three_index_chains_and_timestamps():
    good = report(AT)
    assert snapshot.validated(dict(good, private_field="omit"), AT) == good
    for corrupt in (
        lambda bad: bad.update(status="partial"),
        lambda bad: bad["records"].pop(1),
        lambda bad: bad["records"][1]["data"][0].update(underlying_key=snapshot.KEYS["SENSEX"]),
        lambda bad: bad["records"][0].update(chain_retrieved_at=(AT - timedelta(minutes=3)).isoformat()),
        lambda bad: bad["records"][-1]["data"][snapshot.KEYS["FINNIFTY"]].update(last_price=None),
        lambda bad: bad["exchange_session"]["exchanges"]["BFO"].update(end=int(AT.timestamp()*1000)),
        lambda bad: bad.update(retrieved_at=(AT + timedelta(minutes=1)).isoformat()),
    ):
        bad = deepcopy(good)
        corrupt(bad)
        with pytest.raises((ValueError, KeyError)):
            snapshot.validated(bad, AT)


def test_publish_retains_newest_verified_capture_on_partial_or_outage(tmp_path, monkeypatch):
    output, cache = tmp_path / "secondary-latest-snapshot.json", tmp_path / "cache" / "snapshot.json"
    good, older = report(AT), report(AT - timedelta(minutes=1))
    monkeypatch.setattr(snapshot, "fetch_json", lambda *_: good)
    monkeypatch.setattr(snapshot, "relay", lambda *_: older)
    snapshot.publish(output, cache)
    assert json.loads(output.read_bytes()) == good
    assert cache.read_bytes() == output.read_bytes()
    monkeypatch.setattr(snapshot, "fetch_json", lambda *_: {})
    monkeypatch.setattr(snapshot, "relay", lambda *_: dict(older, status="partial"))
    snapshot.publish(output, cache)
    assert json.loads(output.read_bytes()) == good


def test_publish_can_bootstrap_from_verified_protected_capture(tmp_path, monkeypatch):
    output, cache = tmp_path / "secondary-latest-snapshot.json", tmp_path / "snapshot.json"
    good = report(datetime(2025, 12, 4, 15, 15, tzinfo=snapshot.IST))
    good["capture_slot"] = "1515"
    monkeypatch.setattr(snapshot, "fetch_json", lambda *_: {})
    def relay(action, **params):
        if action == "marks":
            return {"feed": "index-pilot", "marks": {"2025-12-04_1515":good["retrieved_at"]}}
        return good if params.get("key") == "2025-12-04_1515" else {"status": "partial"}
    monkeypatch.setattr(snapshot, "relay", relay)
    snapshot.publish(output, cache)
    assert json.loads(output.read_bytes()) == good


def test_first_release_can_ship_during_total_secondary_outage(tmp_path, monkeypatch):
    output, cache = tmp_path / "secondary-latest-snapshot.json", tmp_path / "snapshot.json"
    def unavailable(*args, **kwargs):
        raise OSError("Offline")
    monkeypatch.setattr(snapshot, "fetch_json", unavailable)
    monkeypatch.setattr(snapshot, "relay", unavailable)
    snapshot.publish(output, cache)
    assert json.loads(output.read_bytes()) == {"schema": 1, "feed": "index-pilot", "status": "unavailable"}
    assert not cache.exists()


def test_newer_protected_mark_beats_valid_checkpoint_when_latest_is_partial(tmp_path, monkeypatch):
    output, cache = tmp_path / "secondary-latest-snapshot.json", tmp_path / "snapshot.json"
    old = report(AT - timedelta(days=3))
    good = dict(report(AT.replace(hour=15, minute=15)), capture_slot="1515")
    cache.write_text(json.dumps(old))
    monkeypatch.setattr(snapshot, "fetch_json", lambda *_: old)
    calls = []

    def relay(action, **params):
        if action == "marks":
            return {"feed": "index-pilot", "marks": {"2025-12-08_1515": good["retrieved_at"],
                                                      "2025-12-05_1515": old["retrieved_at"]}}
        if action == "mark":
            calls.append(params["key"])
            return good
        return {"status": "partial"}

    monkeypatch.setattr(snapshot, "relay", relay)
    snapshot.publish(output, cache)
    assert calls == ["2025-12-08_1515"]
    assert json.loads(output.read_bytes()) == json.loads(cache.read_bytes()) == good
    snapshot.publish(output, cache)
    assert calls == ["2025-12-08_1515"]  # Repeated outage does not download older marks.



def test_secondary_periods_are_preserved_and_enforced():
    captured = report(AT)
    window = captured['exchange_session']['exchanges']['NFO']
    window['windows'] = [{'start':window['start'], 'end':int(AT.replace(hour=10).timestamp()*1000)},
                         {'start':int(AT.timestamp()*1000), 'end':window['end']}]
    assert snapshot.validated(captured, AT)['exchange_session'] == captured['exchange_session']
    for field, value in [('start',window['start']+60000), ('end',window['end']-60000),
                         ('windows',[window['windows'][0],dict(window['windows'][1],start=int(AT.timestamp()*1000)+60000)])]:
        bad = deepcopy(captured)
        bad['exchange_session']['exchanges']['NFO'][field] = value
        with pytest.raises(ValueError):
            snapshot.validated(bad, AT)
    bad = deepcopy(captured)
    bad['records'][-1]['retrieved_at'] = (AT-timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError):
        snapshot.validated(bad, AT)
