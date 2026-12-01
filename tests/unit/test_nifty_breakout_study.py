import hashlib
from io import BytesIO
from zipfile import ZipFile
from datetime import date

import numpy as np
import pandas as pd
import pytest

from scripts import nifty_breakout_study as study


def test_signal_uses_only_previous_close_and_preceding_range():
    def candle(day, values):
        return [f'2008-01-0{day}T00:00:00+05:30', *values]
    bars = [candle(1, [100, 106, 98, 105]), candle(2, [105, 114, 104, 111]),
            candle(3, [110, 112, 101, 103]), candle(4, [100, 107, 99, 101]),
            candle(5, [102, 103, 98, 102])]
    result = study.directions_and_returns(study.daily_prices(bars))
    assert result.side.tolist() == [0, 0, 1, -1, 0]
    assert result.iloc[2].bps == pytest.approx(10000 * (103 / 110 - 1))
    changed = bars[:2] + [candle(3, [110, 130, 101, 125])] + bars[3:]
    assert study.directions_and_returns(study.daily_prices(changed)).side.iloc[2] == 1
    with pytest.raises(ValueError, match='unique'):
        study.daily_prices(bars + [changed[2]])


def test_constant_market_drift_cannot_pass_incremental_screen():
    signals = np.tile([-1, 1, 1, 0], 100)
    result = study.screen(pd.DataFrame({'side': signals, 'bps': np.full(len(signals), 8.)}))
    assert result['signals'] == 300 and result['mean_bps_per_session'] == 2
    assert result['drift_adjusted_bps'] == result['adjusted_lower_95_bps'] == 0
    assert result['screen'] == 'FAIL'


def test_calendar_proof_uses_dated_exchange_rows(tmp_path, monkeypatch):
    name = 'cm01JAN2009bhav.csv'
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as archive:
        archive.writestr(name, 'TIMESTAMP,TOTTRDQTY\n1-JAN-2009,1246\n')
    (tmp_path / (name + '.zip')).write_bytes(buffer.getvalue())
    proof = study.session_proof(date(2009, 1, 1), tmp_path)
    assert proof['sha256'] == hashlib.sha256(buffer.getvalue()).hexdigest()
    def wrong_day(folder, filename, url):
        if filename.endswith('.csv'):
            return b'Index Date,Index Name\n01-01-2009,Nifty 50\n'
        buf = BytesIO()
        with ZipFile(buf, 'w') as archive:
            archive.writestr(filename.removesuffix('.zip'), 'TIMESTAMP,TOTTRDQTY\n1-JAN-2009,1246\n')
        return buf.getvalue()

    monkeypatch.setattr(study, 'receipt', wrong_day)
    with pytest.raises(ValueError, match='No independent NSE session'):
        study.session_proof(date(2009, 1, 2), tmp_path)
