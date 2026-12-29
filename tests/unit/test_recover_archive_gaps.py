from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import gzip
import json
import time

import pytest
import requests

from scripts import recover_archive_gaps as job


def test_candle_exhaustion_is_separate_from_new_bars():
    item = {"wanted":["09:15","09:16","09:17","09:18"], "bars":{"09:15":[1]},
            "skippedExpired":["09:16"], "empty":[]}
    before = job.checkpoint_counts([item])
    item["unverifiedMinutes"] = ["09:17"]
    after = job.checkpoint_counts([item])
    assert before["validated"] == after["validated"] == 1
    assert after == dict(planned=4, validated=1, expired=1, unverified=1, pending=1, empty=0)
    item["unverifiedMinutes"].append("09:15")
    with pytest.raises(ValueError, match="Conflicting"):
        job.checkpoint_counts([item])


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    # Keep dated tests independent of the runner's time zone and job start.
    class Clock(datetime):
        instant = datetime.combine(date.today(), datetime.min.time(), job.IST).replace(hour=20)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)
    monkeypatch.setattr(job, "datetime", Clock)
    return Clock


@pytest.mark.parametrize("missing", ["empty", "unverifiedMinutes"])
def test_already_requested_dated_bars_can_resolve_missing_minutes_without_an_extra_call(monkeypatch, tmp_path, missing):
    day = "2026-12-10"
    item = {"wanted":["09:15","09:16","09:17"], "contract":{"expiry":"2026-12-29"},
            "bars":{}, "empty":[]}
    item[missing] = ["09:15","09:17"]
    state = {"day": day, "instruments":{"k":item}}
    rows = [[day + "T" + t + ":00+05:30", 12, 14, 10, 13, 0, 3] for t in ("09:15","09:16","09:18")]
    calls = []
    def fetch(key, instrument, requested, today, wanted):
        calls.append((key, requested, wanted))
        return job.select_bars(rows, requested, None)
    monkeypatch.setattr(job, "download", fetch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        for _ in range(2):
            assert not job.recover(state, tmp_path / "state", "2026-12-11", pool, [2], set(), time.monotonic()+15)
    assert calls == [("k", day, {"09:16"})]
    assert item["bars"] == {"09:15":rows[0], "09:16":rows[1]}
    assert item[missing] == ["09:17"]


def test_actual_bar_start_is_selected_and_bad_or_duplicate_prices_are_rejected():
    day = '2026-12-10'
    at = day + 'T10:38:00+05:30'
    row = [at, 12, 14, 10, 13, 0, 3]
    assert job.select_bars([row, [at.replace('10:38', '10:39'), *row[1:]]], day, {'10:38'}) == {'10:38': row}
    for invalid in ([at, 12, 14, 10, 17, 1, 3], [at, 12, 14, 10, 13, -1, 3],
                    [at.replace('+05:30', ''), *row[1:]]):
        with pytest.raises(ValueError):
            job.select_bars([invalid], day, {'10:38'})
    with pytest.raises(ValueError):
        job.select_bars([row, [*row[:-1], 4]], day, {'10:38'})


def test_dated_requests_and_no_reused_exchange_id():
    key = 'NSE_FO|123'
    assert '/intraday/NSE_FO%7C123/' in job.endpoint(key, '2026-12-15', '2026-12-10', '2026-12-10')
    assert job.endpoint(key, '2026-12-15', '2026-12-10', '2026-12-11').endswith('/minutes/1/2026-12-10/2026-12-10')
    for today in ('2026-12-15', '2026-12-16'):
        with pytest.raises(ValueError, match='upcoming'):
            job.endpoint(key, '2026-12-15', '2026-12-10', today)


def recovery_fixture(day, sym, times):
    from scripts.import_replay_sessions import recovery_proof
    contracts = {("2099-12-31", 100, kind, "NSE_FO|"+key) for kind, key in [("CE", "321"), ("PE", "322")]}
    start = datetime.fromisoformat(day+"T"+times[0]+":00+05:30")
    proof = recovery_proof({"contracts": contracts, "listed": {"2099-12-31"}},
                           [(start, start+timedelta(minutes=len(times)))])
    bars = {t: [day+"T"+t+":00+05:30", 1, 1, 1, 1, 0, 0] for t in times}
    options = {key: {"contract": dict(kind=k, strike=s, expiry=d), "empty": [], "wanted": times, "bars": bars}
               for d, s, k, key in contracts}
    return proof, {sym: {"contract": {"kind": "index"}, "empty": [], "wanted": times, "bars": {}}, **options}


def signature(times, uuid, proof):
    import hashlib
    return [times, uuid, hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()]


def test_automatic_run_batches_missing_minutes_and_resumes_without_new_api_calls(tmp_path, monkeypatch):
    day = (date.today() - timedelta(days=4)).isoformat()
    clock = ['10:38', '10:39']
    receipt = {'digest': 'verified', 'files': 2, 'coverage': {'NIFTY': {'missingNativeRanges': ['10:38–10:39']}}}
    receipt["recoveryProof"] = {"NIFTY": recovery_fixture(day, "NIFTY", clock)[0]}
    (tmp_path/'primary-imports.json').write_text(json.dumps({day: receipt}))
    (tmp_path/'secondary-imports.json').write_text('{}')
    listing = [{'name': f'{day}_snapshot_{t}_complete.json.gz'} for t in ['103741', '104041']]
    requests_seen = []
    drive_reads = []
    packet = {'provider':'Upstox', 'mode':'snapshot', 'day':day, 'records':[], 'option_only':{'records':[
        {'label':'NIFTY|2099-12-31','data':[{'expiry':'2099-12-31','underlying_key':job.SPOT_TOKENS['NIFTY'],
         'strike_price':100,'call_options':{'instrument_key':'NSE_FO|321'},'put_options':{'instrument_key':'NSE_FO|322'}}]}]}}
    class Reader:
        def inventory(self, first, last):
            assert first == last == day
            return {day:listing}

    @contextmanager
    def sources(groups):
        yield {'primary': Reader()}

    def captures(reader, date_key, dest, files):
        drive_reads.append(files)
        paths = []
        for row in files:
            path = job.Path(dest) / row['name']
            path.write_bytes(gzip.compress(json.dumps(packet).encode()))
            paths.append(path)
        return paths

    def fetch(key, item, day, today, wanted):
        requests_seen.append(key)
        assert wanted == set(clock)
        if key.endswith('322') and requests_seen.count(key) == 1:
            raise requests.Timeout()
        if key.endswith('321'):
            return {}
        return {t:[f'{day}T{t}:00+05:30', 1, 1, 1, 1, 0, 0] for t in wanted}

    monkeypatch.setattr(job, 'session_sources', sources)
    monkeypatch.setattr(job, 'fetch_captures', captures)
    monkeypatch.setattr(job, 'download', fetch)
    with pytest.raises(RuntimeError, match='pending'):
        job.run(tmp_path)
    job.run(tmp_path)
    output = tmp_path/'gap-candles'/f'NIFTY-{day}.json.gz'
    before = output.read_bytes()
    job.run(tmp_path)
    assert output.read_bytes() == before
    assert len(drive_reads) == 1
    assert len(requests_seen) == 4 and requests_seen.count('NSE_FO|322') == 2
    state = json.loads(gzip.decompress(before))
    assert state['instruments']['NSE_FO|321']['empty'] == []
    assert state['instruments']['NSE_FO|321']['retryEmptyAfter']
    assert set(state['instruments']['NSE_FO|322']['bars']) == set(clock)
    assert state['minutesWithoutContractMap'] == []


def test_intraday_missing_is_revisited_once_and_rate_limits_leave_work_pending(tmp_path, monkeypatch):
    day = '2026-12-10'
    item = {'contract': {'kind':'index'}, 'wanted':['10:38','10:39'], 'empty':[], 'bars':{}}
    state = {'day':day,'instruments':{'spot':item}}
    def fetch(key, instrument, session, today, wanted):
        if today == day:
            return {'10:38':[day+'T10:38:00+05:30',1,1,1,1,0,0]}
        response = requests.Response()
        response.status_code = 429
        raise requests.HTTPError(response=response)
    monkeypatch.setattr(job, 'download', fetch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        def run(today, blocked):
            return job.recover(state,tmp_path/'data.gz',today,pool,[10],blocked,time.monotonic()+60)
        assert not run(day, set())
        assert not job.pending(item, True)
        assert job.pending(item, False) == {'10:39'}
        blocked = set()
        assert run('2026-12-11',blocked) == {'429'} and blocked == {'all'}
        monkeypatch.setattr(job, 'download', lambda *a: {})
        assert not run('2026-12-11',set())
        assert item['empty'] == [] and job.pending(item, False) == {'10:39'}
        item["retryEmptyAfter"] = (job.datetime.now(job.IST)-timedelta(seconds=1)).isoformat()
        monkeypatch.setattr(job, 'download', lambda *a: {'10:39': [1], '15:29': [1]})
        assert not run('2026-12-11', set())
        assert not job.pending(item, False)


def test_capped_run_restarts_only_unfinished_symbols_and_issues_receipt_after_all(tmp_path, monkeypatch):
    day = (date.today() - timedelta(days=4)).isoformat()
    clock = "10:34"
    symbols = ["NIFTY", "BANKNIFTY"]
    coverage = {k: {"missingNativeRanges": [clock]} for k in symbols}
    receipt = {"digest": "abc", "files": 2, "coverage": coverage}
    receipt["recoveryProof"] = {sym: recovery_fixture(day, sym, [clock])[0] for sym in symbols}
    (tmp_path / "primary-imports.json").write_text(json.dumps({day: receipt}))
    (tmp_path / "secondary-imports.json").write_text("{}")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    seen = []

    def download(key, *args):
        seen.append(key)
        return {clock: [1]}

    for sym in symbols:
        path = tmp_path / "gap-candles" / f"{sym}-{day}.json.gz"
        proof, instruments = recovery_fixture(day, sym, [clock])
        state = {"day": day, "plan": signature([clock], "abc", proof), "instruments": instruments}
        job.save(path, state)
    monkeypatch.setattr(job, "download", download)
    job.run(tmp_path, request_limit=1)
    assert seen == ["NIFTY"] and "checked=" not in output.read_text()
    assert "progress=" + job.pass_name(day, dict.fromkeys(symbols, "abc"), True) + "-progress" in output.read_text().splitlines()
    output.write_text("")
    job.run(tmp_path, request_limit=1)
    assert seen == symbols
    assert "checked=" + job.pass_name(day, dict.fromkeys(symbols, "abc"), True) in output.read_text().splitlines()
    job.run(tmp_path, request_limit=1)
    assert seen == symbols


def test_last_eligible_expiry_precedes_longer_chains_across_indices(tmp_path, monkeypatch, clock):
    day = clock.now(job.IST).date().isoformat()
    times = ["10:38"]
    data = {"digest":"verified", "files":1, "coverage":{}, "recoveryProof":{}}
    for sym in ("NIFTY", "BANKNIFTY"):
        data["coverage"][sym] = {"missingNativeRanges":times}
        proof, instruments = recovery_fixture(day, sym, times)
        data["recoveryProof"][sym] = proof
        instruments[sym]["bars"] = {"10:38":[1]}
        option = instruments.pop("NSE_FO|321")
        option["bars"] = {}
        if sym == "BANKNIFTY":
            option["contract"]["expiry"] = job.next_expiry(day)
        instruments["opt-"+sym] = option
        job.save(tmp_path / "gap-candles" / f"{sym}-{day}.json.gz",
                 {"day":day, "plan":signature(times, "verified", proof), "instruments":instruments})
    (tmp_path / "primary-imports.json").write_text(json.dumps({day:data}))
    (tmp_path / "secondary-imports.json").write_text("{}")
    seen = []
    def download(key, *args):
        seen.append(key)
        return {"10:38":[1]}
    monkeypatch.setattr(job, "download", download)
    job.run(tmp_path, request_limit=1)
    assert seen == ["opt-BANKNIFTY"]
    job.run(tmp_path, request_limit=1)
    assert seen == ["opt-BANKNIFTY", "opt-NIFTY"]


def test_latest_receipt_does_not_hide_older_capped_sessions(tmp_path, monkeypatch):
    old, latest = "2026-12-09", "2026-12-10"
    clock = "10:38"
    data = {"digest": "verified", "files": 1, "coverage": {"NIFTY": {"missingNativeRanges": [clock]}}}
    (tmp_path / "primary-imports.json").write_text(json.dumps({
        d: dict(data, recoveryProof={"NIFTY": recovery_fixture(d, "NIFTY", [clock])[0]}) for d in (old, latest)}))
    (tmp_path / "secondary-imports.json").write_text("{}")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    for day in (old, latest):
        path = tmp_path / "gap-candles" / f"NIFTY-{day}.json.gz"
        proof, instruments = recovery_fixture(day, "NIFTY", [clock])
        job.save(path, {"day": day, "plan": signature([clock], "verified", proof), "instruments": instruments})
    seen = []
    def fetch(key, item, day, today, wanted):
        seen.append(day)
        return {t: [1] for t in wanted}
    monkeypatch.setattr(job, "download", fetch)
    job.run(tmp_path, request_limit=1)
    assert seen == [latest]
    assert f"checked=upstox-checked-{latest}" in output.read_text()
    assert "backlog=pending" in output.read_text()
    output.write_text("")
    job.run(tmp_path, explicit_day=latest)
    assert "backlog=" not in output.read_text()
    job.run(tmp_path, request_limit=1)
    assert seen == [latest, old]
    assert "backlog=clear" in output.read_text()


def test_clean_latest_session_does_not_hide_older_unfinished_recovery(tmp_path, monkeypatch):
    old, latest = "2026-12-09", "2026-12-10"
    def receipt(gaps):
        return {"digest": "verified", "files": 1, "coverage": {"NIFTY": {"missingNativeRanges": gaps}}}
    (tmp_path / "primary-imports.json").write_text(json.dumps({old: receipt(["10:38"]), latest: receipt([])}))
    (tmp_path / "secondary-imports.json").write_text("{}")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    job.run(tmp_path, request_limit=0)
    assert output.read_text().strip() == "backlog=pending"
    output.write_text("")
    job.run(tmp_path, explicit_day=old, request_limit=0)
    assert not output.read_text()


def test_empty_intraday_pass_issues_only_an_intraday_receipt(tmp_path, monkeypatch):
    day = job.datetime.now(job.IST).date().isoformat()
    data = {"digest": "verified", "files": 1, "coverage": {"NIFTY": {"missingNativeRanges": ["09:15"]}}}
    proof, instruments = recovery_fixture(day, "NIFTY", ["09:15"])
    data["recoveryProof"] = {"NIFTY": proof}
    (tmp_path / "primary-imports.json").write_text(json.dumps({day: data}))
    (tmp_path / "secondary-imports.json").write_text("{}")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    job.save(tmp_path / "gap-candles" / f"NIFTY-{day}.json.gz", {
        "day": day, "plan": signature(["09:15"], "verified", proof), "instruments": instruments,
    })
    monkeypatch.setattr(job, "download", lambda *args: {})
    job.run(tmp_path)
    assert "checked=" + job.pass_name(day, {"NIFTY": "verified"}, False) in output.read_text().splitlines()


def test_latest_index_candles_are_saved_before_any_option_even_on_resume(tmp_path, monkeypatch):
    day = (date.today() - timedelta(days=2)).isoformat()
    symbols = ["NIFTY", "BANKNIFTY"]
    coverage = {s: {"missingNativeRanges": ["09:15"]} for s in symbols}
    receipt = {"digest": "ok", "files": 2, "coverage": coverage}
    (tmp_path / "primary-imports.json").write_text(json.dumps({day: receipt}))
    (tmp_path / "secondary-imports.json").write_text("{}")
    for sym in symbols:
        instruments = {sym + "-" + k: {"contract": {"kind": k}, "bars": {}, "empty": [], "wanted": ["09:15"]}
                       for k in ("CE", "index")}
        job.save(tmp_path / "gap-candles" / f"{sym}-{day}.json.gz", {
            "day": day, "plan": [["09:15"], "ok"], "instruments": instruments,
        })
    seen = []

    def download(key, *args):
        seen.append(key)
        return {"09:15": [1], "15:29": [1]}

    monkeypatch.setattr(job, "download", download)
    job.run(tmp_path, request_limit=2)
    assert seen == ["NIFTY-index", "BANKNIFTY-index"]
    job.run(tmp_path, request_limit=2)
    assert seen == ["NIFTY-index", "BANKNIFTY-index", "NIFTY-CE", "BANKNIFTY-CE"]


def test_completed_runs_reserve_their_allowance_until_the_window_expires():
    now = job.datetime.fromisoformat("2026-12-12T08:30:00+05:30")
    def samples(*ages):
        return list(job.previous_usage([(now - timedelta(seconds=s)).isoformat() for s in ages], now, 5000))
    assert not samples(1801, 3000)
    assert samples(300, 1801) == [4700] * 1650
    assert samples(1000, 1200, 300) == [4000] * 230 + [4700] * 1650
    assert samples(-2) == [5000] * 1650

def test_old_checkpoint_skips_expired_without_losing_bars_or_spending_budget(tmp_path, monkeypatch):
    day = "2026-12-10"
    clocks = ["15:06", "15:17"]
    expired_day = "2026-12-10"
    next_expiry = "2099-01-01"
    coverage = {"SENSEX": {"missingNativeRanges": clocks}}
    receipt = {"digest": "saved", "files": 1, "coverage": coverage}
    (tmp_path / "secondary-imports.json").write_text(json.dumps({day: receipt}))
    (tmp_path / "primary-imports.json").write_text("{}")
    path = tmp_path / "gap-candles" / f"SENSEX-{day}.json.gz"
    def option(expiry):
        return {"contract": {"kind": "CE", "expiry": expiry}, "bars": {}, "empty": [], "wanted": clocks}
    items = {"old": option(expired_day), "later": option("2099-02-02"), "next": option(next_expiry)}
    items["old"].update(bars={"15:06": [1]}, awaitingHistory=["15:17"])
    job.save(path, {"day": day, "plan": [clocks, "saved"], "instruments": items})
    requests_seen = []
    def download(key, *args):
        requests_seen.append(key)
        return {t: [1] for t in clocks}
    monkeypatch.setattr(job, "download", download)
    job.run(tmp_path, request_limit=1)
    assert requests_seen == ["next"]
    job.run(tmp_path, request_limit=1)
    before = path.read_bytes()
    job.run(tmp_path)
    assert path.read_bytes() == before
    assert requests_seen == ["next", "later"]
    result = json.loads(gzip.decompress(before))
    old = result["instruments"]["old"]
    assert old["bars"] == {"15:06": [1]} and old["empty"] == []
    assert old["skippedExpired"] == ["15:17"] and "awaitingHistory" not in old
    assert not job.pending(old, False)
    assert result["counts"] == dict(requestedInstrumentMinutes=5, brokerCandles=5, confirmedEmpty=0,
                                    skippedExpired=1, unmappedMinutes=2)


def test_expired_only_does_not_call_broker_or_stay_pending(monkeypatch, tmp_path):
    state = {"day": "2026-12-10", "instruments": {"old": {
        "contract": {"expiry": "2026-12-10"}, "wanted": ["15:06"], "bars": {}, "empty": []}}}
    budget = [100]
    def no_call(*args):
        pytest.fail("unexpected broker request")
    monkeypatch.setattr(job, "download", no_call)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert not job.recover(state, tmp_path / "state", "2026-12-12", pool, budget, set(), time.monotonic()+10)
    assert budget == [100]
    assert job.skip_expired(state, "2026-12-12") == 1
    assert job.skip_expired(state, "2026-12-12") == 0
    assert not job.pending(state["instruments"]["old"], False)


def test_unpublished_history_cannot_settle_or_trigger_option_sweep(tmp_path, monkeypatch, clock):
    from unittest.mock import Mock
    day = "2026-12-17"
    request_times = ["09:15", "09:16"]
    signature = [request_times, "saved"]
    row = {"digest": "saved", "files": 1, "coverage": {"NIFTY": {"missingNativeRanges": request_times}}}
    (tmp_path / "primary-imports.json").write_text(json.dumps({day: row}))
    (tmp_path / "secondary-imports.json").write_text("{}")
    path = tmp_path / "gap-candles" / f"NIFTY-{day}.json.gz"
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    index = job.SPOT_TOKENS["NIFTY"]
    option = "NSE_FO|123"
    good = [day + "T09:15:00+05:30", 10, 10, 10, 10, 0, 0]
    missing = [day + "T09:16:00+05:30", 12, 12, 12, 12, 1, 0]
    job.save(path, {"day": day, "plan": signature, "instruments": {
        index: {"contract": {"kind": "index"}, "empty": ["09:16"], "wanted": request_times,
                "bars": {"09:15": good}},
        option: {"contract": {"kind": "CE", "expiry": "2026-12-29"}, "empty": request_times,
                 "wanted": request_times, "bars": {}},
    }})
    store = Mock()
    store.finished.side_effect = lambda path, plan: plan == signature
    store.write.side_effect = job.save
    monkeypatch.setattr(job, "throttle", lambda: None)
    broker = Mock()
    monkeypatch.setattr(job.requests, "get", broker)
    broker.return_value.status_code = 200
    reply = broker.return_value.json
    reply.return_value = {"status": "success", "data": {"candles": []}}

    def read():
        return json.loads(gzip.decompress(path.read_bytes()))

    def attempt(hm, explicit=True):
        clock.instant = datetime.fromisoformat("2026-12-18T" + hm + ":00+05:30")
        output.write_text("")
        job.run(tmp_path, explicit_day=day if explicit else None, store=store)
        return output.read_text()

    assert "checked=" not in attempt("02:47", False)
    assert "checked=" not in attempt("07:14")
    assert "checked=" not in attempt("10:00")
    broker.assert_not_called()
    store.write.assert_not_called()
    assert "checked=" not in attempt("07:15")
    assert broker.call_count == 1 and "NSE_INDEX" in broker.call_args.args[0]
    store.finish.assert_not_called()
    assert read()["counts"]["confirmedEmpty"] == 0
    assert read()["instruments"][option]["unverifiedEmpty"] == request_times

    def packet(rows):
        return {"status": "success", "data": {"candles": rows}}
    closing = [good[0].replace("09:15", "15:29"), *good[1:]]
    reply.side_effect = [packet([good, missing, closing]), packet([]), packet([]),
                         packet([good, missing, closing]), packet([missing])]
    assert "checked=" not in attempt("07:20")
    assert broker.call_count == 1
    assert "checked=" not in attempt("07:45")
    assert broker.call_count == 3
    assert read()["instruments"][index]["bars"] == {"09:15": good, "09:16": missing}
    assert read()["instruments"][option]["empty"] == []
    assert "checked=" not in attempt("07:49")
    assert broker.call_count == 3
    store.finish.assert_not_called()
    assert "checked=" not in attempt("08:15")
    store.finish.assert_not_called()
    assert broker.call_count == 4
    result = attempt("16:31")
    assert "checked=" not in result and "history-v3-incomplete" in result
    assert broker.call_count == 6
    assert read()["instruments"][option]["bars"] == {"09:16": missing}
    assert read()["instruments"][option]["empty"] == []
    assert read()["instruments"][option]["unverifiedMinutes"] == ["09:15"]
    assert read()["counts"]["unverifiedInstrumentMinutes"] == 1
    assert "retryEmptyAfter" not in read()["instruments"][option]
    store.finish.assert_not_called()


def test_empty_option_requires_an_independent_later_confirmation(tmp_path, monkeypatch, clock):
    from unittest.mock import Mock
    clock.instant = datetime.fromisoformat("2026-12-18T07:20:00+05:30")
    item = {"contract": {"kind": "PE", "expiry": "2026-12-22"}, "wanted": ["10:45"], "bars": {}, "empty": []}
    state = {"historyReady": True, "day": "2026-12-17", "instruments": {"NSE_FO|345": item}}
    broker = Mock(return_value=None)
    monkeypatch.setattr(job, "download", broker)
    with ThreadPoolExecutor(1) as pool:
        for minute in (0, 15, 30):
            clock.instant = datetime.fromisoformat("2026-12-18T07:20:00+05:30") + timedelta(minutes=minute)
            assert not job.recover(state, tmp_path / "data", "2026-12-18", pool, [2], set(),
                                   time.monotonic() + 10, phase="options")
            assert item["empty"] == []
            assert item.get("unverifiedMinutes", []) == ([] if minute < 30 else ["10:45"])
    assert broker.call_count == 2
    assert not job.pending(item, False)


@pytest.mark.parametrize("fault", ["truncated", "unmapped", "option"])
def test_incomplete_history_never_certifies_a_session(tmp_path, monkeypatch, clock, fault):
    from unittest.mock import Mock
    day, wanted = "2026-12-17", ["15:15"]
    row = {"digest": "saved", "files": 1, "coverage": {"NIFTY": {"missingNativeRanges": wanted}}}
    (tmp_path/"primary-imports.json").write_text(json.dumps({day: row}))
    (tmp_path/"secondary-imports.json").write_text("{}")
    output = tmp_path/"output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    path = tmp_path/"gap-candles"/f"NIFTY-{day}.json.gz"
    instruments = {"index": {"contract": {"kind": "index"}, "empty": [], "bars": {}, "wanted": wanted}}
    if fault != "unmapped":
        instruments["option"] = {"contract": {"kind": "PE", "expiry": "2026-12-29"},
                                 "empty": [], "bars": {}, "wanted": wanted}
    job.save(path, {"day": day, "plan": [wanted, "saved"], "instruments": instruments,
                    "minutesWithoutContractMap": wanted if fault == "unmapped" else []})
    store = Mock()
    store.finished.return_value = False
    store.write.side_effect = job.save
    def download(key, *args):
        if key == "option":
            return {"15:14": [2]}
        return {"09:15": [1]} if fault == "truncated" else {"15:15": [3], "15:29": [4]}
    broker = Mock(side_effect=download)
    monkeypatch.setattr(job, "download", broker)
    for hm in ("07:15", "07:30", "07:45"):
        clock.instant = datetime.fromisoformat(f"2026-12-18T{hm}:00+05:30")
        output.write_text("")
        job.run(tmp_path, explicit_day=day, store=store)
        assert "checked=" not in output.read_text()
        if hm == "07:30" and fault == "truncated":
            assert broker.call_count == 1
    state = json.loads(gzip.decompress(path.read_bytes()))
    assert "history-v3-incomplete" in output.read_text()
    assert state["counts"]["confirmedEmpty"] == 0
    if fault == "truncated":
        assert state["truncatedIndex"] and broker.call_count == 2
        assert all(call.args[0] == "index" for call in broker.call_args_list)
    elif fault == "unmapped":
        assert state["counts"]["unmappedMinutes"] == 1
    else:
        assert state["instruments"]["option"]["unverifiedMinutes"] == wanted
    store.finish.assert_not_called()


def complete_fixture(tmp_path, day, symbols, monkeypatch):
    from unittest.mock import Mock
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("UPSTOX_ANALYTICS_TOKEN", raising=False)
    wanted = ["09:15"]
    receipt = {"files": 1, "digest": "verified", "coverage": {}, "recoveryProof": {}}
    for sym in symbols:
        proof, instruments = recovery_fixture(day, sym, wanted)
        receipt["recoveryProof"][sym] = proof
        receipt["coverage"][sym] = {"missingNativeRanges": wanted}
        path = tmp_path / "gap-candles" / f"{sym}-{day}.json.gz"
        job.save(path, dict(day=day, symbol=sym, plan=signature(wanted, "verified", proof), instruments=instruments))
    (tmp_path / "primary-imports.json").write_text(json.dumps({day: receipt}))
    (tmp_path / "secondary-imports.json").write_text("{}")
    broker = Mock()
    broker.return_value.status_code = 200
    broker.return_value.json.return_value = {
        "status": "success", "data": {"candles": [[day+"T09:15:00+05:30", 1, 1, 1, 1, 0, 0]]}}
    monkeypatch.setattr(job.requests, "get", broker)
    monkeypatch.setattr(job, "throttle", lambda: None)
    store = Mock()
    settled = {}
    store.finished.side_effect = lambda p, key: settled.get(p) == key
    store.finish.side_effect = lambda p, key: settled.update({p: key})
    store.write.side_effect = job.save
    return output, broker, store


@pytest.mark.parametrize("start,after,day", [
    ("2026-12-19T08:26", "2026-12-19T08:30", "2026-12-18"),
    ("2026-12-18T23:58", "2026-12-19T00:01", "2026-12-18"),
    ("2026-12-18T10:15", "2026-12-18T10:15", "2026-12-18"),
])
def test_throttle_cannot_cross_live_pause_or_switch_intraday_dates(tmp_path, monkeypatch, clock, start, after, day):
    output, broker, store = complete_fixture(tmp_path, day, ["NIFTY"], monkeypatch)
    clock.instant = datetime.fromisoformat(start + ":00+05:30")

    def wait():
        clock.instant = datetime.fromisoformat(after + ":00+05:30")

    monkeypatch.setattr(job, "throttle", wait)
    job.run(tmp_path, store=store)
    broker.assert_not_called()
    store.finish.assert_not_called()
    assert "checked=" not in output.read_text() and "partial=" not in output.read_text()
    clock.instant = datetime.fromisoformat("2026-12-19T16:31:00+05:30")
    monkeypatch.setattr(job, "throttle", lambda: None)
    job.run(tmp_path, store=store)
    assert broker.call_count == 1 and "history-v5" in output.read_text()


def test_complete_intraday_bars_still_require_independent_history(tmp_path, monkeypatch, clock):
    day = "2026-12-18"
    output, broker, store = complete_fixture(tmp_path, day, ["NIFTY"], monkeypatch)
    clock.instant = datetime.fromisoformat(day + "T17:30:00+05:30")
    job.run(tmp_path, store=store)
    assert "intraday-v4" in output.read_text() and "history-" not in output.read_text()
    store.finish.assert_not_called()
    output.write_text("")
    clock.instant = datetime.fromisoformat("2026-12-19T07:17:00+05:30")
    job.run(tmp_path, store=store)
    assert broker.call_count == 2 and "intraday" not in broker.call_args.args[0]
    assert "history-v5" in output.read_text()
    store.finish.assert_called_once()


def test_timeout_preserves_other_symbols_and_restarts_within_cap(tmp_path, monkeypatch, clock):
    day = "2026-12-18"
    output, broker, store = complete_fixture(tmp_path, day, ["NIFTY", "BANKNIFTY"], monkeypatch)
    clock.instant = datetime.fromisoformat("2026-12-19T07:24:00+05:30")
    broker.side_effect = [requests.ReadTimeout(), broker.return_value, broker.return_value]
    with pytest.raises(RuntimeError, match="NIFTY .*ReadTimeout"):
        job.run(tmp_path, request_limit=2, store=store)
    assert broker.call_count == 2
    assert "checked=" not in output.read_text()
    store.finish.assert_called_once()
    assert store.finish.call_args.args[0].name.startswith("BANKNIFTY-")
    job.run(tmp_path, request_limit=1, store=store)
    assert broker.call_count == 3 and "history-v5" in output.read_text()
    assert broker.call_args.args[0] == broker.call_args_list[0].args[0]


@pytest.mark.parametrize("fault", ["timeout", "service"])
def test_provider_outage_stops_after_one_failed_full_batch(tmp_path, monkeypatch, clock, fault):
    from unittest.mock import Mock
    clock.instant = datetime.fromisoformat("2026-12-19T07:25:00+05:30")
    state = {"day": "2026-12-18", "instruments": {
        str(i): {"contract": {"kind": "CE", "expiry": "2026-12-29"}, "bars": {}, "empty": [], "wanted": ["10:12"]}
        for i in range(24)}}
    response = requests.Response()
    response.status_code = 503
    broker = Mock(side_effect=requests.ReadTimeout() if fault == "timeout" else requests.HTTPError(response=response))
    monkeypatch.setattr(job, "download", broker)
    budget, blocked = [24], set()
    with ThreadPoolExecutor(8) as pool:
        assert job.recover(state, tmp_path/"data", "2026-12-19", pool, budget, blocked, time.monotonic()+60)
    assert broker.call_count == 8 and budget == [16] and "all" in blocked
    assert all(job.pending(v, False) == {"10:12"} for v in state["instruments"].values())


@pytest.mark.parametrize("fault", ["redirect", "shape", "non_text_stamp"])
def test_malformed_replies_cannot_certify_or_discard_valid_sibling(tmp_path, monkeypatch, clock, fault):
    day = "2026-12-18"
    output, broker, store = complete_fixture(tmp_path, day, ["NIFTY", "BANKNIFTY"], monkeypatch)
    clock.instant = datetime.fromisoformat("2026-12-19T07:24:00+05:30")
    from unittest.mock import Mock
    bad = Mock(status_code=302 if fault == "redirect" else 200)
    bad.json.return_value = broker.return_value.json.return_value
    if fault == "shape":
        bad.json.return_value = []
    elif fault == "non_text_stamp":
        bad.json.return_value = {"status": "success", "data": {"candles": [[1] * 7]}}
    broker.side_effect = [bad, broker.return_value]
    with pytest.raises(RuntimeError, match="pending"):
        job.run(tmp_path, request_limit=2, store=store)
    assert "checked=" not in output.read_text()
    store.finish.assert_called_once()
    assert store.finish.call_args.args[0].name.startswith("BANKNIFTY-")


def test_invalidate_legacy_same_day_settlement_without_replaying_valid_bars(tmp_path, monkeypatch, clock):
    day = "2026-12-18"
    output, broker, store = complete_fixture(tmp_path, day, ["NIFTY"], monkeypatch)
    path = tmp_path / "gap-candles" / f"NIFTY-{day}.json.gz"
    saved = json.loads(gzip.decompress(path.read_bytes()))
    saved["instruments"]["NIFTY"]["bars"]["09:15"] = [day+"T09:15:00+05:30", 2, 2, 2, 2, 0, 0]
    job.save(path, saved)
    store.finish(path, [*saved["plan"], "history-v4"])
    clock.instant = datetime.fromisoformat("2026-12-19T07:32:00+05:30")
    job.run(tmp_path, request_limit=1, store=store)
    assert broker.call_count == 1 and "/intraday/" not in broker.call_args.args[0]
    assert "history-v5" in output.read_text()
    assert store.finished(path, [*saved["plan"], "history-v5"])
    verified = json.loads(gzip.decompress(path.read_bytes()))
    assert verified["historyReady"] and verified["instruments"] == saved["instruments"]
    job.run(tmp_path, request_limit=1, store=store)
    assert broker.call_count == 1
    assert "history-v3" in job.pass_name("2026-12-17", {}, True)
    assert "intraday-v4" in job.pass_name(day, {}, False)


def historical_queue(tmp_path, monkeypatch, clock, cases):
    """One pending option per date, with a previously verified index window."""
    clock.instant = datetime.fromisoformat("2026-12-24T07:30:00+05:30")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    calls, receipts = [], {}
    for day, (expiry, extra) in cases.items():
        wanted = ["10:38"]
        proof, instruments = recovery_fixture(day, "NIFTY", wanted)
        instruments["NIFTY"]["bars"] = {"10:38": [1]}
        instruments["NSE_FO|321"].update({"bars": {}, **extra})
        for key in ("NSE_FO|321", "NSE_FO|322"):
            instruments[key]["contract"]["expiry"] = expiry
        proof["grid"] = job.grid_digest({(expiry, 100, side, key) for side, key in
                                         (("CE", "NSE_FO|321"), ("PE", "NSE_FO|322"))}, {expiry})
        receipts[day] = dict(files=1, digest="v", coverage={"NIFTY": {"missingNativeRanges": wanted}},
                             recoveryProof={"NIFTY": proof})
        job.save(tmp_path / "gap-candles" / f"NIFTY-{day}.json.gz",
                 dict(day=day, plan=signature(wanted, "v", proof), instruments=instruments, historyReady=True))
    (tmp_path / "primary-imports.json").write_text(json.dumps(receipts))
    (tmp_path / "secondary-imports.json").write_text("{}")

    def download(key, item, day, today, wanted):
        calls.append((day, key))
        return {"10:38": [1]}
    monkeypatch.setattr(job, "download", download)
    return output, calls


@pytest.mark.parametrize("older,newer,first", [
    ("2026-12-25", "2027-01-28", "2026-12-22"),
    ("2027-01-28", "2026-12-25", "2026-12-23"),
    ("2027-01-28", "2027-01-28", "2026-12-22"),
])
def test_historical_expiry_priority_and_older_drain(tmp_path, monkeypatch, clock, older, newer, first):
    output, calls = historical_queue(tmp_path, monkeypatch, clock, {
        "2026-12-22": (older, {}), "2026-12-23": (newer, {})})
    job.run(tmp_path, request_limit=1)
    assert calls == [(first, "NSE_FO|321")]
    assert ("backlog=pending" in output.read_text()) == (first == "2026-12-23")
    output.write_text("")
    job.run(tmp_path, request_limit=1)
    assert sorted(calls) == [(d, "NSE_FO|321") for d in ("2026-12-22", "2026-12-23")]
    assert "checked=" in output.read_text() and "backlog=clear" in output.read_text()


@pytest.mark.parametrize("already_skipped", [True, False])
def test_exhausted_and_expired_peers_do_not_spend_budget_or_claim_success(
        tmp_path, monkeypatch, clock, capsys, already_skipped):
    extra = {"retryEmptyAfter": "2026-12-23T18:00:00+05:30"}
    if already_skipped:
        extra["skippedExpired"] = ["10:38"]
    output, calls = historical_queue(tmp_path, monkeypatch, clock, {
        "2026-12-21": ("2026-12-24", extra),
        "2026-12-22": ("2026-12-29", {"unverifiedMinutes": ["10:38"]}),
        "2026-12-23": ("2026-12-29", {})})
    job.run(tmp_path, request_limit=1)
    assert calls == [("2026-12-23", "NSE_FO|321")]
    assert "backlog=clear" in output.read_text()
    assert "Older incomplete: 2." in capsys.readouterr().out
    path = tmp_path / "gap-candles" / "NIFTY-2026-12-21.json.gz"
    item = json.loads(gzip.decompress(path.read_bytes()))["instruments"]["NSE_FO|321"]
    assert "retryEmptyAfter" not in item and item["skippedExpired"] == ["10:38"]
    output.write_text("")
    job.run(tmp_path, explicit_day="2026-12-21")
    assert len(calls) == 1
    assert "partial=" in output.read_text() and "checked=" not in output.read_text()


def test_unassessed_older_work_retains_retry_signal(tmp_path, monkeypatch, clock, capsys):
    output, calls = historical_queue(tmp_path, monkeypatch, clock, {
        "2026-12-22": ("2026-12-29", {}), "2026-12-23": ("2026-12-29", {})})
    job.run(tmp_path, request_limit=0)
    assert not calls and output.read_text().strip() == "backlog=pending"
    assert "Older unassessed: 1." in capsys.readouterr().out


def test_overnight_backlog_cannot_issue_progress_for_deferred_date(tmp_path, monkeypatch, clock):
    output, calls = historical_queue(tmp_path, monkeypatch, clock, {
        "2026-12-22": ("2026-12-29", {}), "2026-12-23": ("2026-12-29", {})})
    clock.instant = datetime.fromisoformat("2026-12-24T02:12:03+05:30")
    job.run(tmp_path, request_limit=1)
    assert calls == [("2026-12-22", "NSE_FO|321")]
    assert output.read_text().strip() == "backlog=clear"


@pytest.mark.parametrize("late_bar", [False, True])
def test_uncapped_confirmation_wait_records_progress_then_real_result(tmp_path, monkeypatch, clock, late_bar):
    day = "2026-12-24"
    output, calls = historical_queue(tmp_path, monkeypatch, clock, {day: ("2026-12-29", {})})
    clock.instant = datetime.fromisoformat("2026-12-25T07:58:00+05:30")
    name = job.pass_name(day, {"NIFTY": "v"}, True)

    def download(key, item, requested, today, wanted):
        calls.append(key)
        if key == "NIFTY" or (late_bar and len(calls) > 1):
            return {"10:38": [1]}
        return {}

    monkeypatch.setattr(job, "download", download)

    def run(hm):
        clock.instant = datetime.fromisoformat(f"2026-12-25T{hm}:00+05:30")
        output.write_text("")
        job.run(tmp_path, explicit_day=day)
        return output.read_text().splitlines()

    assert run("07:58") == ["progress="+name+"-progress"]
    assert run("08:14") == []  # No new work, no new progress.
    assert run("09:45") == []
    assert calls == ["NSE_FO|321"]
    assert run("16:35") == (["checked="+name] if late_bar else ["partial="+name+"-incomplete"])
    assert calls == ["NSE_FO|321", "NIFTY", "NSE_FO|321"]


def test_holiday_runner_rechecks_explicit_date_and_reserves_budget(tmp_path, monkeypatch, clock):
    day = "2026-12-24"
    output, broker, store = complete_fixture(tmp_path, day, ["NIFTY","BANKNIFTY"], monkeypatch)
    clock.instant = datetime.fromisoformat("2026-12-25T12:00:00+05:30")
    monkeypatch.setattr(job, "confirmed_holiday", lambda target, now: False)
    job.run(tmp_path, day, 5, store, check_holiday=True)
    assert not broker.called
    monkeypatch.setattr(job, "confirmed_holiday", lambda target, now: str(target)==day)
    job.run(tmp_path, None, 5, store, check_holiday=True)
    assert not broker.called
    output.write_text("")
    job.run(tmp_path, day, 5, store, check_holiday=True)
    assert broker.call_count == 1 and "progress=" in output.read_text()
    assert not job.recovery_open("2026-12-23","2026-12-25", (day,"2026-12-25"))
    clock.instant += timedelta(days=1)
    assert not job.recovery_open(day,"2026-12-25", (day,"2026-12-25"))


def test_retry_maturing_after_index_phase_waits_for_fresh_index_check(tmp_path, monkeypatch, clock):
    day = "2026-12-23"
    output, calls = historical_queue(tmp_path, monkeypatch, clock, {
        day: ("2026-12-29", {"retryEmptyAfter": "2026-12-24T07:31:00+05:30"})})
    original = job.recover

    def advance(*args, **kwargs):
        result = original(*args, **kwargs)
        clock.instant += timedelta(minutes=2)
        return result

    monkeypatch.setattr(job, "recover", advance)
    job.run(tmp_path, request_limit=2)
    assert not calls and "checked=" not in output.read_text()
    job.run(tmp_path, request_limit=2)
    assert calls == [(day, "NIFTY"), (day, "NSE_FO|321")]
    assert "checked=" in output.read_text()


@pytest.mark.parametrize("other_day", ["2026-12-22", "2026-12-23"])
def test_capped_history_progress_survives_exhausted_peer(
        tmp_path, monkeypatch, clock, capsys, other_day):
    day = "2026-12-23"
    clock.instant = datetime.fromisoformat("2026-12-24T18:07:00+05:30")
    output, broker, store = complete_fixture(tmp_path, day, ["NIFTY", "BANKNIFTY"], monkeypatch)
    manifest = tmp_path / "primary-imports.json"
    receipts = json.loads(manifest.read_text())
    row = receipts[day]
    if other_day != day:
        receipts[other_day] = {
            "files": 1, "digest": "other",
            "coverage": {"NIFTY": row["coverage"].pop("NIFTY")},
            "recoveryProof": {"NIFTY": recovery_fixture(other_day, "NIFTY", ["09:15"])[0]},
        }
        row["recoveryProof"].pop("NIFTY")
        manifest.write_text(json.dumps(receipts))
    for symbol, date_key in (("NIFTY", other_day), ("BANKNIFTY", day)):
        path = tmp_path / "gap-candles" / f"{symbol}-{date_key}.json.gz"
        entry = receipts[date_key]
        proof = entry["recoveryProof"][symbol]
        _, items = recovery_fixture(date_key, symbol, ["09:15"])
        items[symbol]["bars"] = {"09:15": [1]}
        for key in ("NSE_FO|321", "NSE_FO|322"):
            items[key]["bars"] = {}
            if symbol == "NIFTY":
                items[key]["unverifiedMinutes"] = ["09:15"]
        job.save(path, dict(day=date_key, symbol=symbol, historyReady=True, instruments=items,
                            plan=signature(["09:15"], entry["digest"], proof)))

    job.run(tmp_path, request_limit=1, store=store)
    expected = job.pass_name(day, dict.fromkeys(row["coverage"], "verified"), True)
    assert broker.call_count == 1
    assert output.read_text().splitlines() == [f"progress={expected}-progress", "backlog=clear"]
    log = capsys.readouterr().out
    assert "Pending for 2026-12-23: BANKNIFTY." in log
    if other_day == day:
        assert "Incomplete for 2026-12-23: NIFTY. No history certification." in log
    else:
        assert "Older incomplete: 1." in log

    # The progress receipt must not suppress further work or certify gaps.
    output.write_text("")
    job.run(tmp_path, request_limit=1, store=store)
    assert broker.call_count == 2
    if other_day == day:
        assert output.read_text().splitlines() == [f"partial={expected}-incomplete", "backlog=clear"]
    else:
        assert output.read_text().splitlines() == [f"checked={expected}", "backlog=clear"]


@pytest.mark.parametrize("damage", ["source", "clock", "ohlc", "segment", "symbol", "date", "overlap", "index", "unit"])
def test_drive_candle_receipt_rejects_cross_session_or_corrupted_evidence(tmp_path, damage):
    day = "2026-12-24"
    key = job.SPOT_TOKENS["NIFTY"]
    proof, instruments = recovery_fixture(day, key, ["10:38"])
    data = dict(source="Upstox", day=day, symbol="NIFTY", interval="1 minute", timeBasis="bar start IST",
                fields=job.FIELDS, instruments=instruments, plan=signature(["10:38"], "x", proof))
    name = "NIFTY-" + day + ".json.gz"
    assert job.verify_checkpoint(data, name)["validated"] == 2
    opt = instruments["NSE_FO|321"]
    if damage == "source":
        data["source"] = "other"
    elif damage == "clock":
        opt["bars"]["10:39"] = opt["bars"].pop("10:38")
    elif damage == "ohlc":
        opt["bars"]["10:38"][2] = 0
    elif damage == "segment":
        instruments["BSE_FO|321"] = instruments.pop("NSE_FO|321")
    elif damage == "symbol":
        data["symbol"] = "BANKNIFTY"
    elif damage == "date":
        opt["bars"]["10:38"][0] = "2026-12-23T10:38:00+05:30"
    elif damage == "index":
        instruments["other"] = instruments.pop(key)
    elif damage == "unit":
        data["interval"] = "5 minutes"
    else:
        opt["empty"] = ["10:38"]
    store = job.DriveCandles.__new__(job.DriveCandles)
    store.upload = lambda *_: pytest.fail("refuse damaged upload")
    with pytest.raises(ValueError):
        store.write(tmp_path / name, data)
    assert not (tmp_path / name).exists()


def test_candle_store_rejects_unrelated_files_before_drive_access(tmp_path):
    store = job.DriveCandles.__new__(job.DriveCandles)
    store.index = tmp_path / "settled.json"
    store.files = {}
    folder = tmp_path / "gap-candles"
    file = folder / "NIFTY-2026-12-24.json.gz"
    assert store.allowed(store.index) == "application/json"
    assert store.allowed(file) == "application/gzip"
    with pytest.raises(ValueError):
        store.upload(file, "application/json")
    for other in [tmp_path / file.name, folder / "settled.json", folder / "NIFTY-2026-02-31.json.gz",
                  folder / "OTHER-2026-12-24.json.gz", folder / "private.txt"]:
        with pytest.raises(ValueError):
            store.restore(other)
        with pytest.raises(ValueError):
            store.upload(other, "application/gzip")


@pytest.mark.parametrize("peer", ["exhausted", "expired"])
@pytest.mark.parametrize("missing_index", [True, False])
def test_mixed_checkpoint_reports_only_real_progress(tmp_path, monkeypatch, clock, peer, missing_index):
    """Previously unresolved options cannot certify or erase work on another expiry."""
    day, minute = "2026-12-28", "10:38"
    expiry = "2027-01-25"
    output, calls = historical_queue(tmp_path, monkeypatch, clock, {day: (expiry, {})})
    path = tmp_path / "gap-candles" / f"NIFTY-{day}.json.gz"
    state = json.loads(gzip.decompress(path.read_bytes()))
    items = state["instruments"]
    if missing_index:
        items["NIFTY"].update(bars={}, unverifiedMinutes=[minute])
    previous = "2026-12-29" if peer == "expired" else "2027-01-05"
    for key, kind in (("NSE_FO|411", "CE"), ("NSE_FO|412", "PE")):
        items[key] = dict(contract=dict(kind=kind, expiry=previous, strike=100), bars={}, wanted=[minute], empty=[])
        if peer == "exhausted":
            items[key]["unverifiedMinutes"] = [minute]
    manifest = tmp_path / "primary-imports.json"
    receipts = json.loads(manifest.read_bytes())
    proof = receipts[day]["recoveryProof"]["NIFTY"]
    proof["grid"] = job.grid_digest(
        {(c["expiry"], c["strike"], c["kind"], key) for key, v in items.items()
         if (c := v["contract"])["kind"] != "index"}, {expiry, previous})
    state["plan"] = signature([minute], "v", proof)
    job.save(path, state)
    manifest.write_text(json.dumps(receipts))

    def download(key, *args):
        calls.append(key)
        return {minute: [1]} if key == "NIFTY" else {}

    def run(at):
        clock.instant = datetime.fromisoformat(f"2026-12-29T{at}:00+05:30")
        output.write_text("")
        job.run(tmp_path, explicit_day=day)
        return output.read_text().splitlines()

    monkeypatch.setattr(job, "download", download)
    name = job.pass_name(day, {"NIFTY": "v"}, True)
    expected = [] if missing_index else ["progress=" + name + "-progress"]
    assert run("18:20") == expected
    assert run("18:30") == []
    assert calls == ["NSE_FO|321"]
    assert run("19:00") == ["partial=" + name + "-incomplete"]
    assert calls == ["NSE_FO|321", "NIFTY", "NSE_FO|321"]


def test_accepted_expiry_disposition_is_limited_to_verified_plan(monkeypatch):
    from copy import deepcopy
    import hashlib

    day, sym = job.REVIEW_DAY, "FINNIFTY"
    bar = [day+"T10:38:00+05:30", 100, 101, 99, 100, 4, 0]
    minute = ["10:38"]
    items = {job.SPOT_TOKENS[sym]: dict(contract={"kind": "index"}, wanted=minute, bars={"10:38": bar}, empty=[]),
             "NSE_FO|321": dict(contract=dict(kind="CE", strike=100, expiry="2026-12-29"),
                                wanted=minute, bars={}, skippedExpired=minute, empty=[]),
             "NSE_FO|322": dict(contract=dict(kind="PE", strike=100, expiry="2027-01-25"),
                                wanted=minute, bars={}, unverifiedMinutes=minute, empty=[])}
    state = dict(day=day, symbol=sym, plan=[minute, "a", "b"], indexWindow=minute, instruments=items,
                 historyReady=True, timeBasis="bar start IST", source="Upstox", interval="1 minute", fields=job.FIELDS)
    rows = [[k, v["contract"], minute, v.get("skippedExpired", [])] for k, v in sorted(items.items())]
    pin = hashlib.sha256(json.dumps([state["plan"], minute, rows], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert not job.reviewed_checkpoint(state, sym)
    monkeypatch.setitem(job.REVIEW_PLANS, sym, (3, 1, 1, pin))
    assert job.reviewed_checkpoint(state, sym)
    for field in ("pending", "stale", "moved", "gap", "control", "plan", "unmapped", "expiry"):
        copy = deepcopy(state)
        options = copy["instruments"]
        if field == "pending": options["NSE_FO|322"].pop("unverifiedMinutes")
        if field == "stale": options["NSE_FO|322"]["retryEmptyAfter"] = "later"
        if field == "moved":
            options["NSE_FO|321"]["unverifiedMinutes"] = options["NSE_FO|321"].pop("skippedExpired")
            options["NSE_FO|322"]["skippedExpired"] = options["NSE_FO|322"].pop("unverifiedMinutes")
        if field == "gap": options[job.SPOT_TOKENS[sym]]["bars"] = {}
        if field == "control": copy["historyReady"] = False
        if field == "plan": copy["plan"][1] = "changed"
        if field == "unmapped": copy["minutesWithoutContractMap"] = minute
        if field == "expiry": options["NSE_FO|321"]["contract"]["expiry"] = "2026-12-30"
        assert not job.reviewed_checkpoint(copy, sym)
