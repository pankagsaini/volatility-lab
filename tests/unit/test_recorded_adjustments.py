from copy import deepcopy
from datetime import datetime

import pytest

from scripts.research import recorded_adjustments as study


def point(clock, atm, strike_deltas, spot):
    stamp = "2026-11-16T"+clock+"+05:30"
    ms = int(datetime.fromisoformat(stamp).timestamp()*1000)
    chain = [[strike, 40, 15, dc, 0, None, 42, 15, dp, 0, None] for strike, dc, dp in strike_deltas]
    return {"at":stamp, "atm":atm, "spot":spot, "chain":chain,
            "quoteEvidence":{str(row[0]):[[None,ms-1000,39,41,65,65],[None,ms-1000,41,43,65,65]] for row in chain}}


@pytest.fixture
def session():
    chain = [(1000,.5,-.5),(1050,.31,-.69)]
    moved = [(1000,.69,-.3),(1050,.46,-.54)]
    return {"date":"2026-11-16","symbol":"NIFTY","lot":65,"expiry":"2026-11-17",
            "points":[point("10:00:45",1000,chain,1000),point("10:01:12",1000,chain,1000),
                      point("10:02:40",1050,moved,1050),point("10:03:15",1050,moved,1040),
                      point("15:15:20",1000,chain,1005)]}


def test_event_must_follow_decision_even_in_new_snapshot(session):
    entry = session["points"][1]
    entry["quoteEvidence"]["1000"][0][1] = study.timestamp(session["points"][0])
    assert study.replay(session,"L1",1)["entry_gap"] == "book predates execution window"
    assert "net" in study.replay(session,"marks",1)["hold"]


def test_recenter_cannot_reuse_quotes_from_before_trigger(session):
    fill = session["points"][3]
    fill["quoteEvidence"]["1050"][0][1] = study.timestamp(session["points"][2])-1
    row = study.replay(session,"L1",1)
    assert "net" in row["hold"] and "net" in row["roll"]
    assert row["recenter"]["gap"] == "book predates execution window"


def test_scheduled_exit_rejects_old_quote_even_if_less_than_one_minute_old(session):
    point = session["points"][-1]
    point["quoteEvidence"]["1000"][0][1] = study.timestamp(point)-21000
    row = study.replay(session,"L1",1)
    assert row["hold"]["gap"] == "book predates execution window"
    assert "net" in row["close"]


def test_missing_monitoring_gap_affects_only_conditional_arms(session):
    del session["points"][2]
    row = study.replay(session,"L1",1)
    assert row["monitoring_gap"] == "missing monitoring minute" and row["hold"]["orders"] == 4
    assert all(row[a]["gap"] == row["monitoring_gap"] for a in study.ARMS if a != "hold")


def test_equal_quantities_costs_and_identical_triggered_sessions(session):
    row = dict(symbol="NIFTY", day="2026-11-16", expiry=session["expiry"], **study.replay(session,"L1",1))
    assert row["trigger"] == 602 and row["actionable"] and row["reversed_move"]
    assert [row[a]["orders"] for a in study.ARMS] == [4,4,6,8]
    assert row["close"]["post_delta"] == 0 and row["hold"]["post_delta"] == pytest.approx(-.39)
    assert row["hold"]["fees"] > 0 and row["recenter"]["fees"] > row["roll"]["fees"] > row["hold"]["fees"]
    partial = deepcopy(row)
    partial.update(day="2026-11-17",recenter={"gap":"missing full quote"})
    partial["roll"]["net"] = -9000
    summary = study.summarize([row, partial])
    assert summary["roll"]["paired_triggered"] == 2 and summary["four_way_triggered"] == 1
    assert summary["common_cohort"]["roll"]["gain_vs_hold"] == pytest.approx(row["roll"]["net"]-row["hold"]["net"])
    assert summary["common_triggered_sessions"] == [["NIFTY","2026-11-16","2026-11-17"]]


def test_trigger_strikes_locked_even_if_atm_moves_again_by_fill(session):
    session["points"][3]["atm"] = 1100
    row = study.replay(session,"L1",1)
    assert row["recenter"]["orders"] == 8
    assert row["recenter"]["post_delta"] == pytest.approx(.08)
