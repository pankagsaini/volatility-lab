"""Regressions for published scenario conditions, quote eligibility and replay clocks."""
from datetime import datetime, timezone
import json

import pandas as pd
import pytest

from scripts.rebuild_backtest_archive import PRESETS as archive_presets, evaluate_rule
from volatility_lab.backtest import backtest_signals, forward_test, strategy_backtest, trade_review
from volatility_lab.backtest.contract_units import contract_units, recorded_units
from volatility_lab.backtest.scenario_presets import ARCHIVE_METRICS, PRESETS, settings
from volatility_lab.core.market_calendar import CalendarHorizonError, expiry_close
from volatility_lab.core.quote_quality import assess_quote
from volatility_lab.pricing.pricing_policy import book


@pytest.mark.parametrize("code", PRESETS)
def test_named_scenario_replays_its_displayed_ranges(code):
    preset = settings(code)
    assert strategy_backtest.scenario_preset(preset["name"]) == preset
    day, expiry = "2026-11-19", "2026-11-23"
    stamp = pd.Timestamp(f"{day} {preset['entry']}", tz="Asia/Kolkata")
    fields = {name: (lo + hi) / 2 for name, lo, hi in preset["filters"]}
    row = {ARCHIVE_METRICS[k]: v for k, v in fields.items()}
    row.update(strat=code, dte=4, dteInBand=True)
    assert archive_presets[code]["dte"] == preset["dte"]
    receipt = {}
    assert backtest_signals.decide([(expiry,stamp,fields)],expiry,day,preset["entry"],preset["filters"],evidence=receipt)[0]
    assert evaluate_rule(row)[0]
    for name, low, high in preset["filters"]:
        assert f"{name} {low:g} to {high:g}" in preset["signal_description"]
        assert receipt[name]["value"] == fields[name] and receipt[name]["available_at"] == stamp.isoformat()
        for other in [None, low - .01, high + .01]:
            changed = dict(fields, **{name: other})
            assert not backtest_signals.decide([(expiry,stamp,changed)],expiry,day,preset["entry"],preset["filters"])[0]
            assert not evaluate_rule(dict(row, **{ARCHIVE_METRICS[name]: other}))[0]

    # Normal simulate() entry point: passing the template alone must gate the trade.
    day_prefix = day + " "
    ticks = {"NSE_INDEX|Nifty 50": {}, "call": {}}
    before = (stamp - pd.Timedelta(minutes=1)).strftime("%H:%M")
    for bars in ticks.values():
        for clock in (before,preset["entry"],preset["exit"]):
            bars[day_prefix+clock] = [100,100,100,100,1000]
    contract = dict(instrument_key="call",expiry=expiry,instrument_type="CE",strike_price=100,lot_size=10)
    trades, skips = strategy_backtest.simulate(dict(template=preset["name"],start=day,end=day,filters=[]),
                                                [contract],ticks,signals=[])
    assert trades.empty and "Missing signal" in str(skips)


@pytest.mark.parametrize("ask,bid_qty,age", [(100,10,0),(99,10,0),(101,0,0),(101,None,0),(101,10,130)])
def test_unusable_books_do_not_price_or_fill(ask,bid_qty,age):
    ref = pd.Timestamp("2026-11-19T09:25:00+05:30")
    at = (ref - pd.Timedelta(seconds=age)).isoformat()
    payload = dict(timestamp=at,depth={"buy":[dict(price=100,quantity=bid_qty)],"sell":[dict(price=ask,quantity=10)]})
    node = dict(cBid=100,cAsk=ask,cBidQty=bid_qty,cAskQty=10,cQuoteTimestamp=at)
    assert book(payload,ref) is None
    assert not assess_quote(payload,ref,3)["accepted"]
    for exiting in [True,False]:
        assert not forward_test._executable_quote(node,"CE",1,1,exiting,reference_timestamp=ref,require_event_timestamp=True)


@pytest.mark.parametrize("change", [
    {"ratio": 0}, {"ratio": -1}, {"ratio": 1.5}, {"ratio": True}, {"ratio": float("inf")},
    {"Ratio": 2}, {"side": "unexpected"}, {"side": 0}, {"side": True},
    {"Side": "Buy"}, {"Type": "PE"}, {"offset": float("nan")}, {"Offset": 5},
])
def test_reject_corrupted_strategy_legs(change):
    leg = dict(side=-1, kind="CE", offset=0, ratio=1)
    with pytest.raises(ValueError):
        strategy_backtest._normalize_leg({**leg, **change})
    assert strategy_backtest._normalize_leg(leg)["Side"] == "Sell"


def test_nonpositive_quantity_cannot_qualify_a_zero_volume_mark():
    for qty in (0, -1, .5, False, float("nan")):
        assert not strategy_backtest.valid_price([1, 1, 1, 1, 0], 3, fill=True, quantity=qty)


def test_new_entries_pin_master_units_through_marks_and_fees():
    from test_decision_receipts import capture, trace
    report = capture(depth=80)
    sym, exp = "NIFTY", "2026-11-23"
    master = report["catalogue"]
    master["day"] = report["day"]
    master["indices"][sym]["option_lot_sizes"] = {exp: 80}
    state, _ = trace(report)
    pos = state["open_positions"][0]
    assert recorded_units(pos) == 80 and report["day"] in pos["lot_size_source"]
    assert pos["estCharges"] == forward_test.compute_position_charges(
        pos["date"],sym,pos["legs"],lot_size=80)
    assert 80 in state["consumed_book_depth"].values()
    master["indices"][sym]["option_lot_sizes"][exp] = 40
    assert recorded_units(json.loads(json.dumps(pos))) == 80
    assert contract_units(sym, exp, report["day"], master)[0] == 40
    master["day"] = "2026-11-20"
    assert contract_units(sym, exp, report["day"], master) == (None,None)
    assert contract_units(sym, exp, "2026-10-01") == (None,None)


def test_gap_return_cutoff_and_245_session_volatility():
    frame = pd.DataFrame(dict(Date=["2026-11-18","2026-11-19","2026-11-20"],
                              Open=[99,110,180],Close=[100,100,120]))
    summary = trade_review.gap_summary(frame,"2026-11-19").set_index("Statistic")
    assert summary.loc["Mean Overnight Move","Value"] == "10.00%"
    assert trade_review.gap_summary(frame.drop(columns="Open")).empty
    assert trade_review.gap_summary(frame.drop(columns="Date"), "2026-11-19").empty
    series = pd.Series([.01,-.02,.03])
    assert trade_review.historical_volatility_context(series,series,series)["rv_gap"] == pytest.approx(series.std()*245**.5)


def test_missing_invalid_future_and_string_spot_timestamps():
    now = datetime(2026,11,19,5,tzinfo=timezone.utc)
    context = trade_review.option_book({"spot":100,"retrieved_at":now.isoformat()},"2026-11-23")
    assert context["asof"] is None
    assert not trade_review.freshness(context,now,now)["fresh"]
    for stamp in ("invalid","2026-11-19T05:01:00Z",None):
        assert not trade_review.freshness({"asof":stamp},now,now)["fresh"]
    assert not trade_review.freshness({"asof":now},now,"2026-11-19T04:00:00Z")["fresh"]
    assert trade_review.freshness({"asof":now},now,now.isoformat())["fresh"]
    with pytest.raises(CalendarHorizonError,match="Provisional"):
        expiry_close("2028-01-04")
