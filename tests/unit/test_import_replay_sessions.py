"""One-session replay importing, using local broker-shaped observation fixtures."""

from datetime import datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock
import gzip
import json

import pytest

from scripts import import_replay_sessions as importer

DAY = "2026-12-04"
OTHER = "2026-12-17"
EXPIRY = "2026-12-10"
AT = datetime.fromisoformat("2026-12-04T16:30:00+05:30")


def test_health_uses_the_listed_front_even_when_replay_defaults_to_next_month():
    from scripts.publish_checked_data import validate_archive
    def counts(n):
        return dict(nativePoints=391, atmTradePairs=n, atmBookPairs=n, atmTradePairsAt0922=int(n > 0))
    day, front, deferred = "2026-12-28", "2026-12-29", "2027-01-25"
    data = {deferred: counts(0), front: counts(378)}
    result = importer.front_pair_counts(day, [deferred, front], data)
    assert result == dict(counts(378), pairedExpiry=front)
    assert data[deferred] == counts(0)
    assert importer.front_pair_counts(day, [day, front], data) == dict(counts(0), nativePoints=0, pairedExpiry=day)
    assert importer.front_pair_counts(day, [day, front], {day:counts(0), front:counts(391)})["atmBookPairs"] == 0
    item = dict(nativeMinutes=391, expectedMinutes=391, **result)
    archive = {day: dict(coverageVersion=1, files=391, digest="a"*64, coverage={"FINNIFTY":item})}
    validate_archive(archive, "secondary")
    for bad in ("2026-12-27", "2026-12-99", "20261229", None):
        item["pairedExpiry"] = bad
        with pytest.raises(ValueError):
            validate_archive(archive, "secondary")


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(importer.encode(value))


def test_repair_hydrates_exact_previous_release(tmp_path, monkeypatch):
    name = "SENSEX-" + DAY + ".json"
    payload = {"date":DAY,"symbol":"SENSEX","points":[{"at":"09:16"}]}
    raw = importer.encode(payload)
    digest = importer.digest(raw)
    row = {"date":DAY,"symbol":"SENSEX","points":1,"first":"09:16","last":"09:16",
           "file":name,"sha256":digest,"releaseAsset":True}
    (tmp_path / name).write_text("volatility-lab-replay-release-v1 " + digest + "\n")
    response = MagicMock()
    response.__enter__.return_value = response
    response.raw = BytesIO(gzip.compress(raw))
    def fetch(url, **kwargs):
        assert url.endswith(f"/replay-2026-12/SENSEX-{DAY}-{digest}.json.gz")
        return response
    monkeypatch.setattr("requests.get",fetch)
    assert importer.previous_payload(tmp_path,row,name) == payload
    response.raw = BytesIO(gzip.compress(b"different"))
    with pytest.raises(ValueError,match="checksum"):
        importer.previous_payload(tmp_path,row,name)


def snapshot(folder, clock, *, valid=True, price=10.0, day=DAY, expiries=(EXPIRY, OTHER), symbols=importer.SECONDARY):
    dt = datetime.fromisoformat(f"{day}T{clock}+05:30")
    date = lambda time: int(datetime.fromisoformat(f"{day}T{time}+05:30").timestamp() * 1000)
    bounds = {"start": date("09:15:00"), "end": date("15:40:00")}
    scopes, records = {}, []
    for sym in symbols:
        scopes[sym] = {"option_expiries": list(expiries), "contracts": {e: {"lot_size": 20} for e in expiries}}
        for n, exp in enumerate(expiries):
            prefix = "BSE_FO|" if sym == "SENSEX" else "NSE_FO|"
            row = {
                "underlying_key": importer.SPOT_TOKENS[sym],
                "underlying_spot_price": 101,
                "strike_price": 100,
                "expiry": exp,
            }
            for i, field in enumerate(["call_options", "put_options"]):
                row[field] = {"instrument_key": prefix + str(1000 + 10 * n + i), "market_data": {"ltp": price}}
            records.append(
                {
                    "label": sym + "|" + exp,
                    "chain_retrieved_at": dt.isoformat(),
                    "retrieved_at": dt.isoformat(),
                    "data": [row],
                }
            )
    doc = {
        "schema": 1,
        "provider": "Upstox",
        "mode": "snapshot",
        "status": "complete",
        "feed": "index-pilot",
        "day": day,
        "retrieved_at": dt.isoformat(),
        "exchange_session": {"day": day, "exchanges": {"BFO": bounds, "NFO": bounds}},
        "catalogue": {"day": day, "indices": scopes},
        "records": records,
    }
    if not valid:
        records[0]["data"][0]["call_options"]["instrument_key"] = "NSE_FO|1"
    path = folder / f"{day}_snapshot_{clock.replace(':', '')}_complete.json.gz"
    path.write_bytes(gzip.compress(importer.encode(doc)))
    return path


def setup(tmp):
    base = tmp / "checked-in" / "replay"
    out = tmp / "incremental" / "replay"
    root = tmp / "raw"
    root.mkdir()
    write(base / "manifest.json", {"schema": 1, "sessions": []})
    research = tmp / "research.json"
    write(
        research,
        {"indices": {sym: {"series": [["2026-12-03", 100], ["2026-12-04", 105]]} for sym in importer.SECONDARY}},
    )
    return (
        base,
        out,
        root,
        lambda **kwargs: importer.import_sessions(
            DAY, "secondary", root, out, base, None, research, **{"now": AT, **kwargs}
        ),
    )


def test_next_day_front_is_monitored_without_changing_replay_default(tmp_path):
    _, out, raw, run = setup(tmp_path)
    front = "2026-12-05"
    snapshot(raw, "09:20:05", expiries=(front, EXPIRY))
    first = run()
    assert first["coverage"]["FINNIFTY"]["pairedExpiry"] == front
    assert first["coverage"]["FINNIFTY"]["nativePoints"] == 1
    replay = importer.read(out / ("FINNIFTY-" + DAY + ".json"))
    assert replay["expiry"] == EXPIRY
    assert front in replay["otherExpiries"]
    assert "pairedExpiry" not in importer.read(out / "manifest.json")["sessions"][0]["coverage"]
    assert run()["writtenSymbols"] == []


def test_import_extends_each_expiry_preserves_candles_and_retries(tmp_path):
    base, out, raw, run = setup(tmp_path)
    t1 = snapshot(raw, "09:20:05")
    first = run()
    assert set(first["availableSymbols"]) == set(importer.SECONDARY)
    assert first["missingSymbols"] == [] and len(first["historyUpdated"]) == 3
    first_bytes = {p.name: p.read_bytes() for p in out.iterdir()}
    assert run()["writtenSymbols"] == []
    assert all((out / name).read_bytes() == b for name, b in first_bytes.items())
    # Promote the first receipt to baseline, including a closing candle that the
    # next, partial source batch cannot supply.
    data = json.loads((out / f"SENSEX-{DAY}.json").read_bytes())
    p = dict(data["points"][0], at=DAY + "T15:40:00+05:30", source=importer.CANDLE)
    data["points"].append(p)
    data["backfill"] = {"provider": "Upstox", "evidence": "retained"}
    name = f"SENSEX-{DAY}.json"
    write(base / name, data)
    item = next(r for r in importer.read(out / "manifest.json")["sessions"] if r["symbol"] == "SENSEX")
    item.update(
        sha256=importer.digest((base / name).read_bytes()),
        points=2,
        last=p["at"],
        candlePoints=1,
        capturePoints=1,
        lastSnapshot=data["points"][0]["at"],
    )
    write(base / "manifest.json", {"schema": 1, "sessions": [item]})
    (out / "manifest.json").unlink()
    (out / name).unlink()
    t1.unlink()
    snapshot(raw, "09:21:05")
    res = run()
    assert res["historyUpdated"] == []
    merged = importer.read(out / name)
    assert merged["backfill"] == data["backfill"] and merged["points"][-1] == p
    assert len(merged["points"]) == 3 and len(merged["otherExpiries"][OTHER]["points"]) == 2
    assert run()["writtenSymbols"] == []
    h = importer.read(out.parent / "historical-prices.json")
    assert h["SENSEX"][DAY] == {"indexClose": 105, "marks": {}}


def test_changed_release_becomes_new_raw_candidate(tmp_path, monkeypatch):
    _, out, raw, run = setup(tmp_path)
    snapshot(raw, "09:20:05")
    run()
    catalogue = importer.read(out / "manifest.json")
    row = next(r for r in catalogue["sessions"] if r["symbol"] == "SENSEX")
    archived = (out / row["file"]).read_bytes()
    (out / row["file"]).write_text(f"volatility-lab-replay-release-v1 {row['sha256']}\n")
    row["releaseAsset"] = True
    write(out / "manifest.json", catalogue)
    response = MagicMock()
    response.__enter__.return_value = response
    response.raw = BytesIO(gzip.compress(archived))
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: response)
    snapshot(raw, "09:21:05")
    run()
    revised = next(r for r in importer.read(out / "manifest.json")["sessions"] if r["symbol"] == "SENSEX")
    assert "releaseAsset" not in revised and revised["sha256"] != row["sha256"]
    assert importer.previous_payload(out,revised,revised["file"])["points"][0] == json.loads(archived)["points"][0]


def test_corrupt_conflicting_and_ineligible_sources_leave_catalog_unchanged(tmp_path):
    base, out, raw, run = setup(tmp_path)
    f = snapshot(raw, "09:20:05")
    with pytest.raises(ValueError, match="not closed"):
        run(now=datetime.fromisoformat(DAY + "T15:00:00+05:30"))
    run()
    prior = {p.name: p.read_bytes() for p in out.iterdir()}
    f.write_bytes(b"bad gzip")
    with pytest.raises(ValueError, match="invalid or duplicate"):
        run()
    snapshot(raw, "09:20:05", valid=False)
    with pytest.raises(ValueError, match="invalid or duplicate"):
        run()
    snapshot(raw, "09:20:05", price=11)
    with pytest.raises(ValueError, match="Conflicting prices"):
        run()
    assert {p.name: p.read_bytes() for p in out.iterdir()} == prior
    f.unlink()
    assert set(run()["missingSymbols"]) == set(importer.SECONDARY)


def test_broker_confirmed_session_beyond_static_calendar(tmp_path):
    base, out, raw, _ = setup(tmp_path)
    day = "2028-01-04"
    snapshot(raw, "09:20:05", day=day, expiries=("2028-01-06", "2028-01-27"))
    local = lambda clock: datetime.fromisoformat(day + "T" + clock + "+05:30")
    windows = dict.fromkeys(importer.SECONDARY, (local("09:15:00"), local("15:45:00")))
    inputs = (day, "secondary", raw, out, base, None, tmp_path / "research.json")
    with pytest.raises(importer.CalendarHorizonError):
        importer.import_sessions(*inputs, now=local("16:47:00"))
    with pytest.raises(ValueError, match="not closed"):
        importer.import_sessions(*inputs, now=local("16:15:00"), market_windows=windows)
    report = importer.import_sessions(*inputs, now=local("16:47:00"), market_windows=windows)
    assert set(report["availableSymbols"]) == set(importer.SECONDARY)
    s = importer.read(out / ("SENSEX-" + day + ".json"))
    assert all(s[k] is None for k in ("previousClose", "hv10", "hv30", "hvAsOf"))


@pytest.mark.parametrize("open_symbols", [("SENSEX",), ("FINNIFTY", "MIDCPNIFTY")])
def test_only_expect_indices_on_open_exchanges(tmp_path, open_symbols):
    _, out, raw, run = setup(tmp_path)
    start = datetime.fromisoformat(DAY + "T09:15:00+05:30")
    end = datetime.fromisoformat(DAY + "T15:40:00+05:30")
    windows = dict.fromkeys(open_symbols, (start, end))
    snapshot(raw, "09:20:05", symbols=open_symbols)
    result = run(market_windows=windows)
    assert set(result["expectedSymbols"]) == set(result["availableSymbols"]) == set(open_symbols)
    assert not result["missingSymbols"]
    assert {r["symbol"] for r in importer.read(out / "manifest.json")["sessions"]} == set(open_symbols)
    snapshot(raw, "09:21:05")
    with pytest.raises(ValueError, match="invalid or duplicate") as error:
        run(market_windows=windows)
    assert "exchange is closed" in str(error.value.__cause__)
    with pytest.raises(ValueError, match="same exchange"):
        run(market_windows={"FINNIFTY": (start, end)})


def test_missing_contract_units_are_reported_by_expiry(tmp_path):
    _, out, raw, run = setup(tmp_path)
    capture = snapshot(raw, "09:20:05")
    doc = json.loads(gzip.decompress(capture.read_bytes()))
    del doc["catalogue"]["indices"]["SENSEX"]["contracts"][OTHER]
    capture.write_bytes(gzip.compress(importer.encode(doc)))
    result = run()
    assert set(result["availableSymbols"]) == set(importer.SECONDARY)
    assert result["excludedExpiries"] == [
        {"date": DAY, "symbol": "SENSEX", "expiry": OTHER, "reason": "Missing dated contract lot size"}
    ]
    assert not importer.read(out / f"SENSEX-{DAY}.json").get("otherExpiries")


def test_coverage_keeps_expiries_separate_and_counts_only_fresh_books():
    start = importer.stamp(DAY + "T15:38:00+05:30")
    end = importer.stamp(DAY + "T15:40:00+05:30")
    at = int(start.timestamp() * 1000)
    first = {"at": start.isoformat(), "source": "snapshot.gz",
             "quoteEvidence": {"100": [[None, at, 10, 11, 20, 20], None]}}
    candle = {"at": end.isoformat(), "source": importer.CANDLE}
    liquid = importer.expiry_coverage({"points": [first, candle]}, (start, end))
    stale = dict(first, quoteEvidence={"100": [[None, at - 120001, 10, 11, 20, 20], None]})
    other = importer.expiry_coverage({"points": [stale]}, (start, end))
    assert liquid["expectedMinutes"] == 3 and liquid["bookMinutes"] == liquid["candleOnlyMinutes"] == 1
    assert liquid["missingNativeRanges"] == ["15:39–15:40"] and not liquid["bookAtClose"]
    assert other["bookMinutes"] == other["candleOnlyMinutes"] == 0


@pytest.mark.parametrize("sym,day", [("NIFTY", "2026-12-08"), ("SENSEX", "2026-12-10")])
def test_legacy_expiry_recounts_hash_verified_contract_only(tmp_path, sym, day):
    window = importer.session_window(day)
    def point(time):
        at = importer.stamp(day + "T" + time + ":12+05:30")
        return {"at": at.isoformat(), "source": "capture",
                "quoteEvidence": {"100": [[None, int(at.timestamp()*1000), 9, 10, 20, 20], None]}}

    same = dict(symbol=sym, date=day, expiry=day, points=[point("15:29")])
    later = dict(same, expiry="2026-12-29", points=[point("15:29"), point("15:45")])
    payload = dict(later, otherExpiries={day: same}) if sym == "NIFTY" else dict(same, otherExpiries={later["expiry"]: later})
    raw = importer.encode(payload)
    previous = importer.expiry_coverage(dict(same, expiry=later["expiry"]), window)
    full = importer.expiry_coverage(later, window)
    assert previous["expectedMinutes"] == full["expectedMinutes"] == 391
    filename = f"{sym}-{day}.json"
    entry = dict(symbol=sym, date=day, file=filename, sha256=importer.digest(raw),
                 points=len(payload["points"]), first=payload["points"][0]["at"], last=payload["points"][-1]["at"],
                 coverage=full, coverageByExpiry={day: previous, later["expiry"]: full})
    manifest = tmp_path / "manifest.json"
    write(manifest, {"schema": 1, "sessions": [entry]})
    original = manifest.read_bytes()
    with pytest.raises(ValueError, match="checksum"):
        importer.migrate_expiry_coverage(tmp_path, lambda name: (tmp_path/name).write_bytes(raw+b" "))
    assert manifest.read_bytes() == original
    (tmp_path / filename).unlink()
    hydrate = lambda name: (tmp_path/name).write_bytes(raw)
    assert importer.migrate_expiry_coverage(tmp_path, hydrate) == {(day, sym)}
    result = importer.read(manifest)["sessions"][0]
    assert result["coverage"] == full and result["coverageByExpiry"][later["expiry"]] == full
    assert result["sha256"] == entry["sha256"] and (tmp_path/filename).read_bytes() == raw
    fixed = result["coverageByExpiry"][day]
    assert fixed["expectedMinutes"] == 375 and fixed["nativeClose"] and fixed["bookAtClose"]
    assert fixed["unresolvedMinutes"] == 374 and fixed["missingNativeRanges"] == ["09:15–15:28"]
    after = manifest.read_bytes()
    assert not importer.migrate_expiry_coverage(tmp_path, hydrate)
    assert manifest.read_bytes() == after


@pytest.mark.parametrize("bad", ["chain", "full", "before_open", "inverted", "valid"])
def test_option_event_uses_source_receipt_and_active_period(tmp_path, bad):
    _, out, raw, run = setup(tmp_path)
    path = snapshot(raw, "09:15:05")
    doc = json.loads(gzip.decompress(path.read_bytes()))
    rec = doc["records"][0]
    row = rec["data"][0]
    stamp = lambda time: DAY + "T09:" + time + "+05:30"
    rec["chain_retrieved_at"] = stamp("15:01")
    rec["retrieved_at"] = stamp("15:02") if bad == "chain" else stamp("15:04")
    quoted = stamp("15:03")
    trade = {"before_open": stamp("14:59"), "inverted": stamp("15:03.1")}.get(bad, stamp("15:02.5"))
    quotes = {}
    for side in ("call_options", "put_options"):
        leg = row[side]
        leg["market_data"].update(quote_source="Upstox /v2/market-quote/quotes", quote_timestamp=quoted,
                                  last_trade_time=trade, bid_price=9, ask_price=11, bid_qty=20, ask_qty=20)
        key = leg["instrument_key"]
        quotes[key] = dict(instrument_token=key, timestamp=quoted, last_trade_time=trade, last_price=10)
    if bad != "chain":
        doc["records"].append(dict(label="quotes", retrieved_at=stamp("15:02" if bad == "full" else "15:04"), data=quotes))
    path.write_bytes(gzip.compress(importer.encode(doc)))
    report = run()
    sym = rec["label"].split("|")[0]
    entry = next(e for e in importer.read(out/"manifest.json")["sessions"] if e["symbol"] == sym)
    stats = entry["coverageByExpiry"][EXPIRY]
    has_book = bad not in ("chain", "full")
    assert stats["atmTradePairs"] == int(bad == "valid")
    assert stats["atmBookPairs"] == stats["bookMinutes"] == report["coverage"][sym]["bookMinutes"] == int(has_book)
    point = importer.read(out/entry["file"])["points"][0]
    assert (point["chain"][0][5] is not None) == has_book
    assert point["chain"][0][1] == 10


def test_exact_atm_evidence_and_original_trade_upgrade():
    at = datetime.fromisoformat("2026-12-04T09:22:13+05:30")
    ms = int(at.timestamp()*1000)
    depth = [ms, 9, 11, 25, 25]
    chain = [100, 15, 12, .5, 5, 1, 8, 13, -.5, 4, 2]
    old = dict(at=at.isoformat(), source="capture", atm=100, chain=[chain],
               quoteEvidence={"100": [[None, *depth], [ms, *depth]]})
    point = dict(old, chain=[[100, 10, *chain[2:]]], chainLtp={"100": [15, 8]},
                 quoteEvidence={"100": [[ms, *depth], [ms, *depth]]})
    contract = dict(symbol="SENSEX", date=DAY, expiry=OTHER, lot=25,
                    rates=dict.fromkeys(("opt_exch", "ipft_opt", "opt_stt", "sebi", "opt_stamp"), 0),
                    points=[old])
    before = importer.paired_coverage(contract)
    assert before["atmTradePairs"] == 0 and before["atmBookPairs"] == 1
    new = importer.merge_expiry(contract, dict(contract, points=[point]))
    assert new["points"] == [point] and old["chain"][0][1] == 15
    after = importer.paired_coverage(new)
    assert after["atmTradePairsAt0922"] == after["atmTradePairs"] == after["nativePoints"] == 1
    assert importer.paired_coverage(dict(new, lot=26))["atmBookPairs"] == 0
    assert importer.merge_expiry(new, new) == new
    for invalid in [dict(point, chainLtp={"100": [14, 8]}), dict(point, source="other"),
                    dict(point, quoteEvidence={"100": [[ms+1, *depth], [ms, *depth]]}),
                    dict(point, quoteEvidence={"100": [[ms, *depth], [ms-1, *depth]]})]:
        with pytest.raises(ValueError, match="Conflicting"):
            importer.merge_expiry(contract, dict(contract, points=[invalid]))


@pytest.mark.parametrize("with_price_change", [False, True])
def test_legacy_trade_after_quote_is_retired_only_with_intact_book(with_price_change):
    pair = importer.read(Path(__file__).parents[1] / "fixtures/recorded_trade_upgrade.json")
    old = pair["old"]
    new = json.loads(json.dumps(pair["new"] if with_price_change else old))
    prior = old["points"][0]["quoteEvidence"]["100"][1]
    event = new["points"][0]["quoteEvidence"]["100"][1]
    prior[1] -= 133
    assert importer.paired_coverage(pair["new"] if with_price_change else old)["atmTradePairs"] == int(with_price_change)
    dated = json.loads(json.dumps(pair["new"]))
    dated["points"][0]["quoteEvidence"]["100"][1] = prior
    assert importer.paired_coverage(dated)["atmTradePairs"] == 0
    event[:2] = [None, prior[1]]
    assert importer.merge_expiry(old, new) == new
    assert prior[0] == prior[1] + 133
    for field, value in enumerate([prior[1], prior[1]-1, 8, 12, 50, 50]):
        bad = json.loads(json.dumps(new))
        bad["points"][0]["quoteEvidence"]["100"][1][field] = value
        with pytest.raises(ValueError, match="Conflicting"):
            importer.merge_expiry(old, bad)
    prior[0] = prior[1]
    with pytest.raises(ValueError, match="Conflicting"):
        importer.merge_expiry(old, new)


def test_prior_stale_time_retained_only_on_identical_book():
    pair = importer.read(Path(__file__).parents[1] / "fixtures/recorded_trade_upgrade.json")
    old = pair["old"]
    point = old["points"][0]
    event = point["quoteEvidence"]["100"][1]
    at = importer.event_millis(point["at"])
    event[0] = at - 120001
    new = json.loads(json.dumps(old))
    new["points"][0]["quoteEvidence"]["100"][1][0] = None
    assert importer.merge_expiry(old, new) == old
    event[0] = at - 120000
    with pytest.raises(ValueError, match="Conflicting"):
        importer.merge_expiry(old, new)
    event[0] -= 1
    event[2] += 1
    with pytest.raises(ValueError, match="Conflicting"):
        importer.merge_expiry(old, new)


def test_same_secondary_trade_upgrade_as_pages_staging():
    pair = importer.read(Path(__file__).parents[1] / "fixtures/recorded_trade_upgrade.json")
    assert importer.merge_expiry(pair["old"], pair["new"]) == pair["new"]


def test_repair_cannot_erase_verified_symbols(tmp_path):
    _, out, raw, run = setup(tmp_path)
    path = snapshot(raw, "09:20:05")
    run()
    prior = {p.name: p.read_bytes() for p in out.iterdir()}
    path.unlink()
    snapshot(raw, "09:21:05", symbols=("SENSEX",))
    with pytest.raises(ValueError, match="Previously verified"):
        run(required_symbols=importer.SECONDARY)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == prior


def test_split_session_requires_confirmed_and_archived_period(tmp_path):
    _, out, raw, run = setup(tmp_path)
    local = lambda t: datetime.fromisoformat(DAY + "T" + t + ":00+05:30")
    periods = [(local("09:15"), local("10:00")), (local("11:30"), local("12:30"))]
    windows = dict.fromkeys(importer.SECONDARY, periods)
    for clock in ("09:20:05", "12:30:20"):
        path = snapshot(raw, clock)
        doc = json.loads(gzip.decompress(path.read_bytes()))
        for entry in doc["exchange_session"]["exchanges"].values():
            entry["windows"] = [dict(start=int(a.timestamp()*1000), end=int(b.timestamp()*1000)) for a,b in periods]
        path.write_bytes(gzip.compress(importer.encode(doc)))
    report = run(market_windows=windows)
    for row in report["coverage"].values():
        assert row["nativeMinutes"] == 2 and row["nativeClose"] and row["expectedMinutes"] == 107
    for detail in importer.read(out / "manifest.json")["sessions"]:
        assert all(row["expectedMinutes"] == 107 for row in detail["coverageByExpiry"].values())
    snapshot(raw, "11:00:00")
    with pytest.raises(ValueError, match="invalid or duplicate") as error:
        run(market_windows=windows)
    assert "outside confirmed exchange" in str(error.value.__cause__)
    path = snapshot(raw, "11:00:00")
    doc = json.loads(gzip.decompress(path.read_bytes()))
    for entry in doc["exchange_session"]["exchanges"].values():
        entry["windows"] = [dict(start=int(a.timestamp()*1000), end=int(b.timestamp()*1000)) for a,b in periods]
    path.write_bytes(gzip.compress(importer.encode(doc)))
    with pytest.raises(ValueError, match="invalid or duplicate") as error:
        run(market_windows=dict.fromkeys(importer.SECONDARY, (local("09:15"), local("15:40"))))
    assert "outside its archived exchange" in str(error.value.__cause__)
    bounds = {"day": DAY, "startMins": 555, "endMins": 750,
              "windows": [{"startMins": 555, "endMins": 600}, {"startMins": 690, "endMins": 750}]}
    assert importer.archived_periods(bounds, DAY, primary=True) == tuple(periods)


def test_candle_recovery_is_never_trade_or_depth():
    start = datetime.fromisoformat("2026-12-04T09:22:00+05:30")
    end = start.replace(minute=24)
    point = dict(source=importer.CANDLE, at=start.isoformat())
    coverage = importer.expiry_coverage({"points": [point]}, (start, end))
    assert coverage["unresolvedMinutes"] == 2
    assert coverage["nativePoints"] == coverage["atmBookPairs"] == coverage["atmTradePairs"] == 0
    assert coverage["candleOnlyMinutes"] == 1
