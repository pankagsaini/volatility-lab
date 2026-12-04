import json

import pytest

from volatility_lab.backtest import backtest_engine, broker_charges, forward_test, futures_backtest, strategy_backtest
from volatility_lab.storage.unified_history import LIVE_SPEC


def flat_bar(price):
    return [price, price, price, price, 1000]


def market(symbol, strikes):
    day = "2026-12-04"
    contracts = []
    spot = LIVE_SPEC[symbol][2]
    bars = {spot: {day + " 09:19": flat_bar(50000)}}
    for kind, strike in strikes:
        key = f"{kind}{strike}"
        contracts.append(dict(instrument_key=key, trading_symbol=key, instrument_type=kind,
                              strike_price=strike, expiry="2026-12-10", lot_size=20))
        bars[key] = {day + " 09:20": flat_bar(500), day + " 09:21": flat_bar(550)}
    return day, contracts, spot, bars


def test_sensex_costs_across_three_replays():
    day, contracts, spot, bars = market("SENSEX", [("CE", 50000), ("PE", 50000)])
    leg = dict(entryPx=500, exitPx=550, side=1)
    assert forward_test.compute_position_charges(day, "SENSEX", [leg], lot_size=20) == 72.07
    assert forward_test.compute_position_charges(day, "NIFTY", [leg], lot_size=20) == 72.83
    single, _ = strategy_backtest.simulate(dict(symbol="SENSEX", start=day, end=day, entry="09:20",
        exit="09:21", legs=[dict(Side="Buy", Type="CE", Offset=0, Ratio=1)], slip_bps=0), contracts, bars)
    assert single.iloc[0]["IPFT"] == 0
    assert single.iloc[0]["Exchange"] == pytest.approx(.000325 * (500 + 550) * 20)
    assert single.iloc[0]["Charges"] == pytest.approx(72.07, abs=.005)
    pair, _ = backtest_engine.simulate(contracts, bars, spot, day, day, exit="09:21", quantity=20, slip_bps=0)
    assert pair.iloc[0]["IPFT"] == 0
    assert pair.iloc[0]["Exchange"] == pytest.approx(2 * .000325 * (500 + 550) * 20)


def test_banknifty_custom_strike_distance_is_in_points():
    day, contracts, _, bars = market("BANKNIFTY", [("CE", 50200), ("CE", 50300), ("CE", 50500)])
    trades, _ = strategy_backtest.simulate(dict(symbol="BANKNIFTY", start=day, end=day, entry="09:20", exit="09:21",
        legs=[dict(Side="Buy", Type="CE", Offset=250, Ratio=1)]), contracts, bars)
    assert json.loads(trades.iloc[0]["Legs"])[0]["strike"] == 50200


def test_futures_require_integral_lot_and_apply_bse_fee_schedule():
    for value in (None, {}, 0, True, 25.5):
        with pytest.raises(ValueError, match="lot size"):
            futures_backtest.broker_lot_size(value)
    assert futures_backtest.broker_lot_size({"lot_size": 20}) == 20
    charges = broker_charges.charge("2026-12-04", "Futures", 81000, 20, "sell", exchange="BSE")
    assert charges["Exchange"] == charges["IPFT"] == 0
    assert charges["STT"] > 0
