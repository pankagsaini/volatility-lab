"""HAR evaluation requires genuine daily realized variance and availability times."""
from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR
import io
import numpy as np
import pandas as pd
from experimental_models import har_forecast
from volatility_lab.core.market_calendar import session_window
from volatility_lab.forecasting.expiry_forecast import sessions


def read_rv(raw):
    frame=pd.read_csv(io.BytesIO(raw))
    if not {'Date','RV','AvailableAt','Source'}.issubset(frame):
        raise ValueError('Requires Date, RV, AvailableAt, Source. RV is decimal daily variance from intraday returns.')
    frame['Date']=pd.to_datetime(frame.Date).dt.normalize()
    if frame.Date.isna().any() or frame.Date.duplicated().any():raise ValueError('Unique daily dates required')
    for value in frame.AvailableAt:
        stamp=pd.Timestamp(value)
        if pd.isna(stamp) or stamp.tzinfo is None:raise ValueError('AvailableAt requires a timezone')
    frame['AvailableAt']=pd.to_datetime(frame.AvailableAt,utc=True)
    frame['RV']=pd.to_numeric(frame.RV)
    if not np.isfinite(frame.RV).all() or (frame.RV<0).any() or frame.Source.isna().any():raise ValueError('Invalid RV or source')
    windows = [session_window(day.date()) for day in frame.Date]
    if any(window is None for window in windows):
        raise ValueError('Full-session RV requires a verified trading session')
    earliest = pd.Series([window[1] for window in windows], index=frame.index)
    if (frame.AvailableAt<earliest).any():raise ValueError('Full-session RV cannot be available before the session closes')
    return frame.sort_values('Date').reset_index(drop=True)


def evaluate(frame,horizons=(5,10,20,30)):
    rows=[]
    if frame.empty:
        return pd.DataFrame()
    # Observation offsets only represent session offsets when the calendar has no missing dates.
    calendar = pd.DatetimeIndex(sessions(frame.Date.iloc[0], frame.Date.iloc[-1]), tz=frame.Date.dt.tz)
    positions = calendar.get_indexer(frame.Date)
    if (positions < 0).any() or (np.diff(positions) <= 0).any():
        raise ValueError('Chronological, unique trading sessions required')
    for i in range(len(frame)):
        origin=frame.Date.iloc[i]
        if origin<frame.Date.iloc[0]+pd.DateOffset(years=1):continue
        decision=frame.AvailableAt.iloc[i]
        # Do not skip unavailable observations then pretend they are consecutive.
        cutoff = origin - pd.DateOffset(years=1)
        train=frame[(frame.Date>cutoff)&(frame.Date<=origin)]
        if len(train) != positions[i] + 1 - calendar.searchsorted(cutoff, side='right'):
            continue
        if len(train)<200 or (train.AvailableAt>decision).any():continue
        for h in horizons:
            if i+h>=len(frame) or positions[i+h] != positions[i]+h:continue
            actual=float(frame.RV.iloc[i+1:i+h+1].mean())
            target = session_window(frame.Date.iloc[i + 1].date())
            if target is None or decision >= target[0]:continue
            try:prediction=har_forecast(train.RV.to_numpy(),h);status='ok'
            except ValueError as error:prediction=np.nan;status=str(error)
            for model,value in [('HAR-RV',prediction),('RV30 mean',float(train.RV.tail(30).mean()))]:
                rows.append({'Origin':str(origin.date()),'Horizon':h,'Model':model,'Forecast variance':value,
                    'Realized variance':actual,'Status':status if model=='HAR-RV' else 'ok'})
    return pd.DataFrame(rows)


def har_components_summary(frame):
    from vol_lib import validate_ohlc
    clean=validate_ohlc(frame)
    log_ret=np.log(clean.Close/clean.Close.shift(1)).dropna()
    daily_var=(log_ret**2)
    rv_day=np.sqrt(daily_var*TRADING_SESSIONS_PER_YEAR)*100
    rv_week=np.sqrt(daily_var.rolling(5).mean()*TRADING_SESSIONS_PER_YEAR)*100
    rv_month=np.sqrt(daily_var.rolling(22).mean()*TRADING_SESSIONS_PER_YEAR)*100
    dates=clean.index[1:]
    date_str=dates.strftime('%Y-%m-%d') if hasattr(dates,'strftime') else dates.astype(str)
    df=pd.DataFrame({
        'Date':date_str,
        'Daily RV %':rv_day,
        'Weekly (5d) RV %':rv_week,
        'Monthly (22d) RV %':rv_month
    }).dropna()
    return df
