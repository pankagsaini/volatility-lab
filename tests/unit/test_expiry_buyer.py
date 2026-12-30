"""Audit directional minute profiles without any live data or credentials."""
import numpy as np
import pytest

from scripts.fit_remaining_volatility import movement_profile


def test_expiry_move_windows_are_signed_and_bounded():
    days = np.busday_offset("2026-01-01", np.arange(13)).astype(str)
    expiry = np.ones(len(days), dtype=bool)
    expiry[0] = False
    prices = np.full((len(days), 376), 100.0)
    prices[:, 1:6] = [102, 99, 100, 100, 101]
    prices[0, 1:] = 140
    returns = np.diff(np.log(prices), axis=1) * 10000
    result = movement_profile("NIFTY", days, returns, expiry)
    assert result["first"] == days[1] and result["sessions"] == 12
    assert result["ppm"]["5"][0] == [10000] * 5 + [20000, 10000]
    assert result["ppm"]["5"][1][2] == round((100 / 102 - 1) * 1e6)
    for horizon in (5, 15, 30):
        assert len(result["ppm"][str(horizon)]) == 376 - horizon
        assert result["ppm"][str(horizon)][-1] == [0] * 7
    with pytest.raises(ValueError):
        movement_profile("NIFTY", days[::-1], returns, expiry)
    with pytest.raises(ValueError):
        movement_profile("NIFTY", days[:-1], returns[:-1], expiry[:-1])
    returns[1, 100] = np.nan
    with pytest.raises(ValueError):
        movement_profile("NIFTY", days, returns, expiry)
