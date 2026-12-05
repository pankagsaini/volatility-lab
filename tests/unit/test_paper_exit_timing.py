import pytest

from volatility_lab.backtest import forward_test as engine


DAY = "2026-11-23"
EXPIRY = "2026-12-01"


def position(deadline, expiry=EXPIRY):
    stamp = DAY + "T09:25:10+05:30"
    return {
        "id": "OPEN-20261123-NIF-1201-S2", "date": DAY, "session_date": DAY, "triggerTime": stamp,
        "sym": "NIFTY", "exp": expiry, "strat": "S2", "holding": "intraday", "policy_version": "research-v1",
        "capital": 50000, "scheduled_exit_at": deadline, "provenance_status": "VALIDATED_EVENT_QUOTES",
        "legs": [{"type": kind, "strike": 25000, "side": 1, "mult": 1, "entryPx": 100, "entryQuoteAt": stamp}
                 for kind in ("CE", "PE")],
    }


def advance(state, day, clock, bid=None):
    stamp = f"{day}T{clock}+05:30"
    records = []
    if bid is not None:
        row = {"strike": 25000}
        for side in ("c", "p"):
            row.update({side + "Bid": bid, side + "Ask": bid+1, side + "BidQty": 65,
                        side + "AskQty": 65, side + "QuoteTimestamp": stamp})
        records = [{"label": "NIFTY|" + EXPIRY, "data": [row], "retrieved_at": stamp}]
    return engine.process_live_upstox_snapshot(
        {"status": "complete", "day": day, "retrieved_at": stamp, "nfo_session_validated": True, "records": records},
        ledger=state,
    )


@pytest.mark.parametrize("bid", [100, 140])
def test_first_executable_capture_after_missed_deadline_keeps_actual_exit(bid):
    due = DAY + "T15:15:00+05:30"
    initial = dict(engine.CLEAN_SLATE_LEDGER, open_positions=[position(due)])
    before = advance(initial, DAY, "15:14:44", 100)
    after = advance(before, DAY, "15:16:44", bid)
    assert not after["open_positions"]
    trade, = after["closed_trades"]
    assert "15:15 IST" in trade["exitReason"] and "delayed until fresh quote" in trade["exitReason"]
    assert trade["path_status"] == "INCOMPLETE_CAPTURE_PATH" and trade["unobserved_path_since"] == due
    assert trade["exit_at"] == DAY + "T15:16:44+05:30"
    assert all(leg["exitQuoteAt"] == trade["exit_at"] and leg["exitPx"] == bid for leg in trade["legs"])
    assert trade["gross"] == (bid - 100) * 130


def test_exit_during_scheduled_minute_uses_saved_session_deadline():
    due = DAY + "T12:45:00+05:30"
    initial = dict(engine.CLEAN_SLATE_LEDGER, open_positions=[position(due)])
    result = advance(initial, DAY, "12:45:58", 100)
    trade, = result["closed_trades"]
    assert "12:45 IST" in trade["exitReason"]
    assert "delayed" not in trade["exitReason"]
    assert trade["provenance_status"] == "VALIDATED_EVENT_QUOTES"


def test_no_chains_after_expiry_requires_settlement_reconciliation():
    due = DAY + "T15:15:00+05:30"
    initial = dict(engine.CLEAN_SLATE_LEDGER, open_positions=[position(due, expiry=DAY)])
    pending = advance(initial, DAY, "15:15:44")
    held, = pending["open_positions"]
    assert held["exit_pending"] and not held.get("manual_reconciliation_required")
    result = advance(pending, "2026-11-25", "09:15:45")
    held, = result["open_positions"]
    assert held["exit_pending"] and held["manual_reconciliation_required"] and held["settlement_pending"]
    assert "settlement" in held["staleReason"]
    assert not result["closed_trades"] and result["intraday_mtm_series"][-1]["net_mtm"] is None


def test_scorecard_uses_banknifty_unit_capital_and_sl_replay_passes_exit_day(monkeypatch):
    bn = engine.evaluate_forward_test_scorecard(dict(engine.CLEAN_SLATE_LEDGER), index_filter="BANKNIFTY", lots=1)
    assert [row["unit_capital"] for row in bn["scorecard"]] == [26570, 46718, 26570, 53140, 26570, 53140]

    seen_exit_days = []
    real_charges = engine.compute_position_charges

    def spy_charges(*args, **kwargs):
        seen_exit_days.append(kwargs.get("exit_day"))
        return real_charges(*args, **kwargs)

    monkeypatch.setattr(engine, "compute_position_charges", spy_charges)
    legs = [{"side": -1, "mult": 1, "strike": 25000, "type": "CE", "entryPx": 100.0}]
    ledger = dict(
        engine.CLEAN_SLATE_LEDGER,
        closed_trades=[{
            "id": "SL-1", "date": DAY, "session_date": DAY, "exit_session_date": "2026-11-26",
            "triggerTime": DAY + "T09:20:00+05:30", "sym": "NIFTY", "exp": EXPIRY, "dte": 8,
            "frontScope": True, "strat": "S1", "policy_version": "research-v1", "provenance_status": "VALIDATED_EVENT_QUOTES",
            "lots": 1, "lot_size": 65, "capital": 28037, "maxCredit": 6500, "maxLoss": 13000, "gross": 0.0, "legs": legs,
            "mtmPath": [{"t": "2026-11-25 10:00 IST", "fresh": True, "exit_prices": [250.0], "quote_times": ["2026-11-25T10:00:00+05:30"]}],
        }],
    )
    sim = engine.simulate_forward_portfolio(ledger=ledger, symbol="NIFTY", expiry_scope="ALL", sl_rule="SL_25_CAP")
    assert len(sim["closed_trades"]) == 1
    assert seen_exit_days == ["2026-11-26", "2026-11-25"]


def test_shared_top_of_book_can_only_close_one_basket_per_event():
    deadline = DAY + "T15:15:00+05:30"
    first = position(deadline)
    second = dict(position(deadline), id=first["id"] + "-second")
    state = dict(engine.CLEAN_SLATE_LEDGER, open_positions=[first, second])
    closed_once = advance(state, DAY, "15:15:01", 100)
    assert len(closed_once["closed_trades"]) == len(closed_once["open_positions"]) == 1
    replayed = advance(closed_once, DAY, "15:15:01", 100)
    assert len(replayed["closed_trades"]) == len(replayed["open_positions"]) == 1
    fresh = advance(replayed, DAY, "15:15:03", 100)
    assert len(fresh["closed_trades"]) == 2
    assert not fresh["open_positions"]


def test_catalogue_units_survive_close_and_legacy_cash_flows_must_reconcile():
    due = DAY + "T15:15:00+05:30"
    pos = dict(position(due), lot_size=20, lot_size_source="entry catalogue", frontScope=True)
    ledger = advance(dict(engine.CLEAN_SLATE_LEDGER, open_positions=[pos]), DAY, "15:15:20", 110)
    trade, = ledger["closed_trades"]
    assert (trade["lot_size"], trade["lot_size_source"], trade["gross"]) == (20, "entry catalogue", 400)
    summary = engine.evaluate_forward_test_scorecard(ledger)
    assert summary["closed_net_pnl"] == trade["net"] == 295.35
    trade.pop("lot_size")
    summary = engine.evaluate_forward_test_scorecard(ledger)
    assert summary["unverified_count"] == 1
    assert summary["total_net_pnl"] is summary["portfolio_roc_pct"] is None
    assert summary["scorecard"][1]["closed_net_pnl"] is None
    assert engine.evaluate_forward_test_scorecard(ledger, index_filter="BANKNIFTY")["unverified_count"] == 0
    pos["lot_size"] = 65
    ledger = advance(dict(engine.CLEAN_SLATE_LEDGER, open_positions=[pos]), DAY, "15:15:20", 110)
    trade, = ledger["closed_trades"]
    trade.pop("lot_size")
    assert engine.evaluate_forward_test_scorecard(ledger)["closed_net_pnl"] == trade["net"]


def test_open_stale_mark_withholds_totals_and_preserves_committed_capital():
    due = DAY + "T15:15:00+05:30"
    pos = dict(position(due), lot_size=65, frontScope=True)
    fresh = advance(dict(engine.CLEAN_SLATE_LEDGER, open_positions=[pos]), DAY, "10:00:00", 110)
    stale = advance(fresh, DAY, "10:01:00")
    summary = engine.evaluate_forward_test_scorecard(stale)
    assert summary["open_count"] == 1 and summary["active_capital"] == 50000
    assert summary["open_net_mtm"] is summary["total_net_pnl"] is summary["total_charges"] is None
    assert summary["scorecard"][1]["roc_pct"] is None


def test_portfolio_uses_peak_simultaneous_capital_and_unknown_exit_stays_unknown():
    due = DAY + "T15:15:00+05:30"
    pos = dict(position(due), lot_size=65, frontScope=True)
    ledger = advance(dict(engine.CLEAN_SLATE_LEDGER, open_positions=[pos]), DAY, "15:15:20", 110)
    first, = ledger["closed_trades"]
    second = dict(first, id="second")
    ledger["closed_trades"].append(second)
    summary = engine.evaluate_forward_test_scorecard(ledger)
    assert summary["peak_capital"] == summary["scorecard"][1]["peak_capital"] == 100000
    assert summary["portfolio_roc_pct"] == 2.34
    assert summary["profit_factor"] is None
    first["exit_at"] = second["triggerTime"] = DAY + "T10:00:00+05:30"
    assert engine.evaluate_forward_test_scorecard(ledger)["peak_capital"] == 50000
    first.pop("exit_at")
    first.pop("exitTime")
    summary = engine.evaluate_forward_test_scorecard(ledger)
    assert summary["peak_capital"] is summary["portfolio_roc_pct"] is None
    assert summary["total_net_pnl"] == 2344.58
