import math
import sys

import pytest

from volatility_lab.backtest.margin import estimate_exchange_margin, expiration_loss_bound
from scripts.research import alpha_research_cycles as cycles


def test_candle_manifest_cannot_open_holdout(monkeypatch, tmp_path):
    manifest = tmp_path / "finalists.json"
    manifest.write_text('[{"execution_evidence":"timestamped_L1"}]')
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["cycles", "missing", "missing", str(out), "--finalists", str(manifest)])
    with pytest.raises(ValueError, match="Candle-only"):
        cycles.main()
    assert not out.exists()


def test_loss_bound_is_not_margin():
    short = dict(side=-1, kind="CE", strike=100, entry=5, quantity=25)
    assert math.isinf(expiration_loss_bound([short]))
    assert math.isfinite(estimate_exchange_margin([short], 100))
    assert expiration_loss_bound([dict(short, kind="PE")]) == 95 * 25
    assert expiration_loss_bound([dict(short, side=1)]) == 125
    assert expiration_loss_bound([short, dict(short, strike=110, side=1, entry=1)]) == 150
    butterfly = [dict(short, side=1, strike=90, entry=12), dict(short, quantity=50),
                 dict(short, side=1, strike=110, entry=2)]
    assert expiration_loss_bound(butterfly) == 100
    assert expiration_loss_bound([dict(x, side=-x["side"]) for x in butterfly]) == 150
    for changes in (dict(side=True), dict(side=2), dict(quantity=3.5), dict(strike=math.nan),
                    dict(entry=0), dict(kind="CALL"), dict(quantity=-1)):
        with pytest.raises(ValueError):
            estimate_exchange_margin([dict(short, **changes)], 100)
    with pytest.raises(ValueError):
        estimate_exchange_margin([short], 100, "OTHER")
