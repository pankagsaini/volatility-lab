"""Calendar, publication and point-in-time checks for the dated desk."""
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts import audit_index_reliability, publish_index_research, publish_live_state, refresh_forecasts
from scripts.close_surface_history import close_observation
from scripts.publish_chart_history import captured_iv
from scripts.publish_eod_chains import remember_atm_close, remember_forecasts
from volatility_lab.core.market_calendar import IST, completed_session, session_window
from volatility_lab.core.refresh_policy import refresh_due
from volatility_lab.forecasting.expiry_forecast import TermStructureForecast, eligible_history, sessions
from volatility_lab.services.market_table import aligned_spread, chart_iv_spread


def test_closing_pair_receipt_survives_rebuild_and_withholds_ambiguous_or_untraded_atm():
    seen = datetime(2026, 12, 4, 17, tzinfo=IST)
    chain = {"future": 101, "strikes": [[100, 6, 10, 5, 12], [110, 3, 8, 11, 13]]}
    entry = {"day": "2026-12-04", "spot": 101, "rate": .06, "contracts": {"2026-12-10": chain}}
    history = {}
    remember_atm_close(history, "SENSEX", entry, seen)
    remember_atm_close(history, "SENSEX", entry, seen + timedelta(days=1))
    [close] = history["SENSEX"]
    assert close["available_at"] == seen.isoformat()
    assert close["contracts"]["2026-12-10"]["strikes"] == [chain["strikes"][0]]
    remember_atm_close(history, "SENSEX", {**entry, "spot": 105}, seen)
    assert not history["SENSEX"]
    chain["strikes"][0][1] = None
    remember_atm_close(history, "SENSEX", entry, seen)
    assert not history["SENSEX"]


@pytest.mark.parametrize("day", [date(2024, 3, 2), date(2024, 5, 18)])
def test_split_exchange_session(day):
    def at(t):
        return datetime.combine(day, t, IST)
    assert sessions(day, day) == [day]
    assert session_window(day) == (at(time(9, 15)), at(time(12, 30)))
    assert session_window(at(time(9, 59)))[1] == at(time(10))
    assert session_window(at(time(10))) is None
    assert not refresh_due(at(time(10, 35)))
    assert session_window(at(time(11, 30)))[0] == at(time(11, 30))
    assert session_window(at(time(12, 25)))[1] == at(time(12, 30))


def test_muhurat_windows_and_provisional_year():
    assert [t.time() for t in session_window("2023-11-12")] == [time(18, 15), time(19, 15)]
    assert [t.time() for t in session_window("2024-11-01")] == [time(18), time(19)]
    now = datetime(2028, 1, 4, 17, tzinfo=IST)
    assert completed_session(now) == date(2027, 12, 31)
    with pytest.raises(ValueError, match="Retain dated forecasts"):
        refresh_forecasts.refresh(now=now)


def test_calendar_is_point_in_time_even_in_direct_forecast_apis():
    from volatility_lab.forecasting.expiry_forecast import expiry_forecast, forecast_restriction
    import numpy as np

    expiry = "2027-02-23"
    before = session_window("2026-12-21")[1]
    assert "provisional" in forecast_restriction(expiry, before)
    assert not forecast_restriction(expiry, session_window("2026-12-23")[1])
    with pytest.raises(ValueError, match="provisional"):
        expiry_forecast(None, expiry, before)
    term = TermStructureForecast(None, before)
    with pytest.raises(ValueError, match="Provisional"):
        term.for_expiry(expiry)
    history = pd.DataFrame({"Close": np.arange(751) + 100.}, index=pd.bdate_range(end=before.date(), periods=751))
    term.__dict__["_training"] = (history, history.tail(246), before)
    term.__dict__["_models"] = (np.ones(100), "test", 750, 1.0)
    est = term.for_expiry(expiry, estimate_calendar=True)
    assert est["Trading sessions"] == 45
    assert not est["Comparison ready"]
    assert est["Forecast basis"] == "Estimated session count"


def test_last_sourced_close_keeps_publication_available_without_guessing_roll_date():
    day = "2026-12-31"
    close = session_window(day)[1]
    raw = {"provider":"Upstox", "day":day, "status":"complete", "mode":"snapshot", "records":[],
           "retrieved_at":close.isoformat(), "catalogue":{"day":day,
           "indices":{"NIFTY":{"option_expiries":["2027-01-05"]}}}}
    assert captured_iv(raw, "NIFTY", "captured.json.gz") is None
    assert close_observation(raw, "NIFTY", close) is None


@pytest.mark.parametrize("expiry", ["2026-12-12", "2026-12-25", "2028-01-04"])
def test_invalid_expiry_blocked_at_estimation_and_retention(expiry):
    anchor = session_window("2026-12-04")[1]
    with pytest.raises(ValueError, match="verified trading session|Provisional"):
        TermStructureForecast(None, anchor).for_expiry(expiry)
    point = dict(expiry=expiry, egarch=12, sessions=7, observed_surface={"atm_iv_pct": 24})
    publish_live_state.withhold_provisional_forecasts([point])
    assert not set(point).intersection(("egarch", "sessions", "observed_surface"))
    archived = pd.DataFrame([{"Expiry": expiry, "As of": anchor.isoformat(), "GARCH expiry RV": 14}])
    assert pd.isna(eligible_history(archived)["GARCH expiry RV"].iloc[0])


def test_candle_publishers_check_extra_closed_dates_and_accept_split_days(monkeypatch):
    frame = pd.DataFrame([["2024-03-01", 100, 102, 99, 101]], columns=["Date","Open","High","Low","Close"])
    def bar(day):
        return [str(day) + "T00:00:00+05:30", 100, 102, 99, 101, 0]
    legal = [bar("2024-03-02"), bar("2024-03-04")]
    merged = refresh_forecasts.merge_candles(frame, legal, date(2024, 3, 4))
    assert merged.Date.dt.day.tolist() == [1, 2, 4]
    with pytest.raises(ValueError, match="closed session 2024-03-03"):
        refresh_forecasts.merge_candles(frame, [*legal, bar("2024-03-03")], date(2024, 3, 4))
    through = date(2026, 12, 4)
    secondary = [bar(day) for day in sessions("2023-12-01", through)]
    monkeypatch.setattr(publish_index_research, "fetch", lambda *_: {"data": {"candles": secondary}})
    verified = publish_index_research.daily_frame("SENSEX", through, None)
    assert {"2024-05-18", "2024-03-02"}.issubset(verified.Date)
    secondary.append(bar("2026-11-29"))
    with pytest.raises(ValueError, match="closed session 2026-11-29"):
        publish_index_research.daily_frame("SENSEX", through, None)


def test_spread_requires_immediately_preceding_close():
    frame = pd.read_csv(Path(__file__).parents[2] / "volatility_lab/data/nifty_one_year.csv")
    closes = frame.loc[frame.Date <= "2026-11-13"]
    weekend = aligned_spread(20, "2026-11-16T10:00:00+05:30", "test", closes)
    assert weekend["RV date"] == "2026-11-13" and np.isfinite(weekend["IV-RV Spread"])
    stale = aligned_spread(20, "2026-12-04T10:00:00+05:30", "test", closes)
    assert stale["RV date"] == "2026-11-13" and stale["RV status"] == "Missing completed session"
    assert np.isnan(stale["IV-RV Spread"])
    iv = pd.DataFrame({"Date":["2026-12-04"], "IV":[20], "IV-RV Spread":[99]})
    for hv_day, expected in [("2026-11-13", np.nan), ("2026-12-07", np.nan), ("2026-12-04", 5)]:
        hv = pd.DataFrame({"Date":[hv_day], "Historical vol 30D":[15]})
        result = chart_iv_spread(iv, hv).iloc[0]
        np.testing.assert_equal(result["IV-RV Spread"], expected)
        assert result["RV status"] == ("HV30 unavailable" if np.isnan(expected) else "Same-session close")


def test_repeated_publication_preserves_earliest_observed_forecast_and_distinct_revisions():
    history = {}
    def observe(training, generated, seen, value):
        point = dict(expiry="2026-12-29", training_through=training, as_of=session_window(training)[1].isoformat(),
                     egarch=value, sessions=len(sessions(date.fromisoformat(training)+timedelta(days=1), "2026-12-29")))
        remember_forecasts(history, {"NIFTY": {"training_through": training, "expiries": [point]}},
                           generated.isoformat(), seen, "release")
    prior = datetime(2026, 12, 3, 17, tzinfo=IST)
    today = prior + timedelta(days=1)
    observe("2026-12-03", prior, prior, 15)
    for i in range(24):
        at = today + timedelta(minutes=i)
        observe("2026-12-04", at, at, 17)
    observe("2026-12-04", at, at, 18)
    assert [(row["available_at"], row["values"]["2026-12-29"]) for row in history["NIFTY"]] == [
        (prior.isoformat(), 15), (today.isoformat(), 17), (at.isoformat(), 18)]


def test_archive_keeps_unverified_weekday_horizons_distinct_and_rejects_mismatches():
    training = "2026-12-18"
    seen = datetime(2026, 12, 18, 17, tzinfo=IST)
    base = dict(training_through=training, as_of=session_window(training)[1].isoformat())
    official = dict(base, expiry="2026-12-22", egarch=11, sessions=2)
    estimate = dict(base, expiry="2027-01-05", estimated_egarch=13, estimated_sessions=11,
                    calendar_status="Estimated weekday horizon")

    def record(points, observed=seen):
        remember_forecasts(history, {"NIFTY": dict(training_through=training, expiries=points)},
                           seen.isoformat(), observed, "release")

    history = {}
    record([official, estimate], seen - timedelta(seconds=1))
    record([estimate, estimate, dict(official, sessions=3)])
    record([dict(estimate, estimated_sessions=12), dict(official, as_of="2026-12-18T15:30:00+05:30")])
    record([dict(estimate, egarch=10), dict(official, status="Failed")])
    assert not history
    record([official, estimate])
    record([official, estimate], seen + timedelta(minutes=1))
    record([official, dict(estimate, estimated_egarch=14)], seen + timedelta(minutes=2))
    first, revised = history["NIFTY"]
    assert first["available_at"] == seen.isoformat()
    assert first["values"] == {"2026-12-22": 11}
    assert first["sessions"] == {"2026-12-22": 2, "2027-01-05": 11}
    assert first["estimates"] == {"2027-01-05": 13}
    assert revised["estimates"] == {"2027-01-05": 14}
    history = {}
    record([estimate])
    assert history["NIFTY"][0]["values"] == {}


def test_auditor_rejects_incomplete_targets():
    with pytest.raises(ValueError, match="Insufficient matured"):
        audit_index_reliability.walk_forward("NIFTY", pd.DataFrame({"Close": [100] * 501}))
