import pytest

from scripts.research.paired_exits import dated_costs_available, net, simulate, summary


def test_no_future_lot_receipt_or_expired_contract():
    record = dict(lot="65", listing_day="2026-12-07", expiry="2026-12-08")
    assert dated_costs_available(record, "NIFTY", "2026-12-08")
    assert not dated_costs_available(record, "NIFTY", "2026-12-07")
    assert not dated_costs_available(record, "NIFTY", "2026-12-09")
    assert not dated_costs_available(dict(record, lot="0"), "NIFTY", "2026-12-08")


def bar(t, call=10, put=10, spot=100):
    # A second strike is priced on every bar. It must never replace the entry strike.
    return [t, spot, [["100CE", call, 0], ["100PE", put, 0], ["150CE", 1, 0], ["150PE", 1, 0]]]


def test_target_uses_next_close_and_original_strike_even_after_spot_moves():
    bars = [bar(600), bar(601), bar(602, 6, 4, 150), bar(603, 12, 6, 150),
            bar(604, 25, 15, 150), bar(605, 16, 25, 150)]
    r = simulate(bars, 50)
    assert r["status"] == "complete"
    assert r["early"] == {"reason": "half", "minute": 603, "prices": [12, 6]}
    assert r["scheduled"] == {"reason": "stop", "minute": 605, "prices": [16, 25]}


def test_common_stop_including_jump_at_next_minute():
    r = simulate([bar(600), bar(601), bar(602, 25, 15), bar(603, 100, 15)], 50)
    assert r["status"] == "complete"
    assert r["scheduled"] == r["early"] == {"reason": "stop", "minute": 603, "prices": [100, 15]}


def test_last_observation_and_missing_or_conflicting_evidence():
    bars = [bar(t) for t in range(600, 916)]
    bars[-2] = bar(914, 5, 5)
    bars[-1] = bar(915, 4, 4)
    result = simulate(bars, 50)
    assert result["early"] == {"reason": "half", "minute": 915, "prices": [4, 4]}
    assert result["scheduled"] == {"reason": "time", "minute": 915, "prices": [4, 4]}
    bars[-2] = bar(914)
    assert simulate(bars, 50)["early"]["reason"] == "time"
    missing = [bar(600), bar(601), bar(602, 5, 5), bar(604)]
    incomplete = simulate(missing, 50)
    assert incomplete["status"] == "incomplete price path" and incomplete["first_missing"] == 603
    assert "early" not in incomplete
    with pytest.raises(ValueError, match="Duplicate minute"):
        simulate([*bars, bars[-1]], 50)
    bars[2][2].append(["100CE", 20, 16])
    with pytest.raises(ValueError, match="Duplicate contract"):
        simulate(bars, 50)


def test_identical_arm_pnl_on_nonhits_and_trades_insufficient_for_stress_fill():
    r = dict(day="2026-11-16", symbol="NIFTY", entry=[10, 10], scheduled={"prices": [6, 6]})
    r["early"] = r["scheduled"]
    for ticks in (1, 2, 5):
        assert net(r, "early", 65, ticks) == pytest.approx(net(r, "scheduled", 65, ticks))
        assert net(r, "early", 65, ticks) < 8 - 4*ticks*.05
    assert net(r, "early", 65, 5) < net(r, "early", 65, 1)
    r["entry"][0] = .05
    assert net(r, "early", 65, 1) is None


def test_paired_means_and_target_hits_followed_by_loss():
    def sample(day, scheduled, early):
        return dict(day=day, scheduled_1=scheduled, early_1=early, scheduled={"minute": 915},
                    early={"minute": 701, "reason": "half"})
    rows = [sample("2026-11-02", -10, 2), sample("2026-11-03", -3, -1), sample("2026-11-04", None, 5)]
    stats = summary(rows, 1)
    assert stats["n"] == 2 and stats["early"]["avg_minutes"] == 100
    assert stats["half_hits_before_scheduled_loss"] == stats["scheduled_losses"] == 2
    assert stats["rescued_timed_losses"] == 1
    assert stats["mean_difference"] == 7
    assert stats["early"]["worst_5pct"] == -1 and stats["scheduled"]["worst_5pct"] == -10
    assert "difference_ci" not in stats
