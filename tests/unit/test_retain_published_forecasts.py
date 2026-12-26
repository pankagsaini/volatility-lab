from copy import deepcopy
from datetime import datetime
import json

import pytest

from scripts import public_artifact, retain_published_forecasts as retain

NOW = datetime.fromisoformat("2026-11-23T18:00:00+05:30")


@pytest.fixture
def publication(tmp_path, monkeypatch):
    day = "2026-11-13"
    row = {"expiry": "2026-11-23", "as_of": day + "T15:40:00+05:30", "training_through": day,
           "status": "Ready", "model": "EGARCH(1,1,1) Gaussian", "egarch": 14.3,
           "sessions": 6, "training_returns": 750, "simulations": 20000}
    state = {"schema": 1, "surface_archive_status": "available",
             "forecasts": {symbol: {"training_through": day, "yang_zhang20": 14.0, "expiries": [deepcopy(row)]}
                           for symbol in ("NIFTY", "BANKNIFTY")},
             "sources": {"nifty_one_year.csv": "a" * 64, "banknifty_one_year.csv": "b" * 64,
                         "archived_surface": "c" * 64},
             "forecast_update": {"completed_session": day, "generated_at": day + "T17:00:00+05:30",
                                 "provider": "Upstox daily candles", "status": "complete"}}
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/live_state.json").write_text(json.dumps(state))
    html = '<main>Current release</main><script type="application/json" id="deskPublicState">{}</script>'
    (tmp_path / "docs/index.html").write_text(html)
    deployed = deepcopy(state)
    deployed["forecast_update"]["generated_at"] = "2026-11-19T18:00:00+05:30"
    deployed["ledger"] = {"wrong": "ledger from a previous release"}
    monkeypatch.setattr(retain.publish_live_state, "ROOT", tmp_path)
    monkeypatch.setattr(retain, "fetch_json", lambda *args: deployed)
    return state, deployed


def test_latest_dated_forecast_reuses_only_forecast_fields(tmp_path, publication):
    local, deployed = publication
    deployed["forecasts"]["NIFTY"]["expiries"][0]["egarch"] = 21.3
    deployed["forecasts"]["NIFTY"]["unrelated"] = "discard me"
    deployed["sources"]["banknifty_one_year.csv"] = "e" * 64
    deployed["sources"]["archived_surface"] = "f" * 64
    retain.retain(NOW)
    result = json.loads((tmp_path / "docs/live_state.json").read_bytes())
    assert result["forecast_update"] == deployed["forecast_update"]
    assert result["forecasts"]["NIFTY"]["expiries"][0]["egarch"] == 21.3
    assert "unrelated" not in result["forecasts"]["NIFTY"]
    assert "ledger" not in result
    assert result["surface_archive_status"] == local["surface_archive_status"]
    assert result["sources"] == {**local["sources"], "banknifty_one_year.csv": "e" * 64}
    html = (tmp_path / "docs/index.html").read_bytes()
    assert not (tmp_path / "index.html").exists()
    assert b"Current release" in html and b"discard me" not in html


def test_older_training_session_cannot_win_on_generation_time(tmp_path, publication):
    local, deployed = publication
    new_day = "2026-11-12"
    deployed["forecast_update"]["completed_session"] = new_day
    for series in deployed["forecasts"].values():
        series["training_through"] = new_day
        for point in series["expiries"]:
            point.update(training_through=new_day, sessions=7, as_of=new_day + "T15:40:00+05:30")
    retain.retain(NOW)
    assert json.loads((tmp_path / "docs/live_state.json").read_bytes()) == local


def test_year_rollover_retains_original_generation_time(tmp_path, publication):
    _, deployed = publication
    retain.retain(datetime.fromisoformat("2028-01-04T18:00:00+05:30"))
    state = json.loads((tmp_path / "docs/live_state.json").read_bytes())
    assert state["forecast_update"] == {**deployed["forecast_update"],
                                        "calendar_status": "Awaiting sourced 2028 calendar"}
    assert state["forecasts"]["NIFTY"]["training_through"] == deployed["forecast_update"]["completed_session"]


@pytest.mark.parametrize('deployed_is_newer', [False, True])
def test_old_numeric_estimates_for_provisional_expiries_are_withheld(tmp_path, publication, deployed_is_newer):
    local, deployed = publication
    deployed['forecast_update']['generated_at'] = (
        '2026-11-14T18:00:00+05:30' if deployed_is_newer else local['forecast_update']['generated_at'])
    for source in (local, deployed):
        for series in source['forecasts'].values():
            series['expiries'].append(dict(series['expiries'][0], expiry='2028-01-25'))
    path = tmp_path / 'docs/live_state.json'
    path.write_text(json.dumps(local))
    retain.retain(NOW)
    for series in json.loads(path.read_bytes())['forecasts'].values():
        assert series['expiries'][0]['egarch'] > 0
        withheld = series['expiries'][1]
        assert 'egarch' not in withheld and 'sessions' not in withheld
        assert withheld['status'] == 'Awaiting sourced exchange calendar'


@pytest.mark.parametrize("fault", ["missing", "future", "mixed_days", "nonfinite", "duplicate", "hash", "wrong_model"])
def test_unverified_prior_publication_blocks_replacement(fault, publication, tmp_path, monkeypatch):
    local, deployed = publication
    series = deployed["forecasts"]["NIFTY"]
    if fault == "missing":
        def missing(*args):
            raise FileNotFoundError
        monkeypatch.setattr(retain, "fetch_json", missing)
    elif fault == "future":
        deployed["forecast_update"]["generated_at"] = "2099-11-13T18:00:00+05:30"
    elif fault == "mixed_days":
        series["training_through"] = "2026-11-12"
    elif fault == "nonfinite":
        series["expiries"][0]["egarch"] = float("nan")
    elif fault == "duplicate":
        series["expiries"].append(series["expiries"][0])
    elif fault == "hash":
        deployed["sources"]["nifty_one_year.csv"] = "invalid"
    elif fault == "wrong_model":
        series["expiries"][0]["model"] = "EWMA"
    html_before = (tmp_path / "docs/index.html").read_bytes()
    with pytest.raises((ValueError, FileNotFoundError)):
        retain.retain(NOW)
    assert json.loads((tmp_path / "docs/live_state.json").read_bytes()) == local
    assert (tmp_path / "docs/index.html").read_bytes() == html_before


def test_same_origin_reader_size_and_redirects(monkeypatch):
    class Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_content(self, size):
            return [b'{"a":', b'123}']

    response = Response()

    def get(url, **options):
        assert url == "https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/live_state.json"
        assert options["allow_redirects"] is False and options["stream"] is True
        assert options["timeout"] == (5, 15)
        return response

    monkeypatch.setattr(public_artifact.requests, "get", get)
    assert public_artifact.fetch_json("live_state.json", 9) == {"a": 123}
    with pytest.raises(ValueError, match="size"):
        public_artifact.fetch_json("live_state.json", 8)
    with pytest.raises(ValueError, match="name"):
        public_artifact.fetch_json("../live_state.json", 9)
    response.status_code = 302
    with pytest.raises(RuntimeError, match="302"):
        public_artifact.fetch_json("live_state.json", 9)
    response.status_code = 404
    with pytest.raises(FileNotFoundError):
        public_artifact.fetch_json("live_state.json", 9)


def test_published_artifacts_are_read_anonymously(monkeypatch, tmp_path):
    from scripts import daily_candle_history

    seen = []

    class Response:
        status_code = 200

        def __init__(self, chunks):
            self._chunks = chunks

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_content(self, size):
            return self._chunks

    monkeypatch.setattr(public_artifact.requests, "get", lambda url, **opts: seen.append((url, opts)) or Response([b'{"ok":1}']))
    assert public_artifact.fetch_json("live_state.json", 64) == {"ok": 1}
    assert "headers" not in seen[-1][1]

    daily_candle_history.write_bundle(daily_candle_history.REFERENCE_DIR, tmp_path / "bundle.json")
    raw = (tmp_path / "bundle.json").read_bytes()
    monkeypatch.setattr(daily_candle_history.requests, "get", lambda url, **opts: seen.append((url, opts)) or Response([raw]))
    bundle = daily_candle_history.fetch_bundle()
    assert set(bundle["files"]) == {"nifty_one_year.csv", "banknifty_one_year.csv"}
    assert seen[-1][0] == daily_candle_history.URL
    assert "headers" not in seen[-1][1]


def test_daily_candle_bundle_rejects_corrupt_or_unexpected_files(tmp_path):
    from scripts import daily_candle_history as history

    path = tmp_path / "daily-candle-history.json"
    history.write_bundle(history.REFERENCE_DIR, path)
    bundle = json.loads(path.read_bytes())
    bundle["files"][history.NAMES[1]]["sha256"] = "invalid"
    with pytest.raises(ValueError, match="checksum"):
        history.validate(bundle)
    bundle["files"]["../another.csv"] = {}
    with pytest.raises(ValueError, match="Unknown"):
        history.validate(bundle)
