"""Exercise the operator entry point and a persisted loss lock across separate processes."""
import json
import subprocess
import sys
from datetime import datetime, timedelta

from volatility_lab.core.market_calendar import IST


def test_monitor_survives_restart_and_rejects_duplicate_provisioning(tmp_path):
    command = [sys.executable, '-m', 'volatility_lab.core.account_risk', '--state', str(tmp_path / 'risk.sqlite')]
    init = command + ['init', 'shadow', '10000', '20000']
    subprocess.run(init, check=True)
    now = datetime.now(IST)
    snapshot = dict(source='broker_reconciliation', account='shadow', observed_at=now.isoformat(),
                    session=now.date().isoformat(), week_start=(now.date()-timedelta(days=now.weekday())).isoformat(),
                    marks_complete=True, day_opening_equity=1_000_000, week_opening_equity=1_000_000,
                    day_net_funding=0, week_net_funding=0, liquidation_equity_before_costs=995_000, unbooked_costs=0)
    path = tmp_path / 'account.json'
    for equity in (995_000, 1_000_000):
        snapshot.update(liquidation_equity_before_costs=equity, observed_at=datetime.now(IST).isoformat())
        path.write_text(json.dumps(snapshot))
        result = subprocess.run(command + ['check', str(path)], capture_output=True, text=True)
        assert result.returncode == 1 and 'EXIT_ONLY' in result.stdout
    assert subprocess.run(init, capture_output=True).returncode != 0
