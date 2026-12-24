"""Expiry-specific option snapshots and durable, source-labelled IV history."""

from datetime import datetime, time

import json

import sqlite3

from copy import deepcopy
from functools import lru_cache

import numpy as np

import pandas as pd

try:
    from . import market_table as base
except ImportError:  # Support existing standalone script entrypoints.
    import market_table as base

from collector_support import serialized,atomic_csv,atomic_json
from volatility_lab.core.market_calendar import CalendarHorizonError, expiry_close, session_window
from volatility_lab.pricing.pricing_policy import fresh, timestamp

from market_data import IST, MarketDataError

from option_math import reversal_values

from trade_review import archive_quotes

from history_policy import compatible,register

DATA=base.DATA

SCHEMA=4
COMPATIBLE_SCHEMAS=(3,SCHEMA)

def calculation_key(rate,dividend,max_spread):

    from history_policy import key
    return key(rate,dividend,max_spread)

def listed_expiries(master,symbol,now):

    sub=master[master.name==symbol]

    today = now.astimezone(IST).date()
    options = {d for d in sub.loc[sub.instrument_type.isin(['CE','PE']), 'expiry'] if pd.notna(d) and d >= today}
    if today in options:
        try:
            if now >= expiry_close(today):
                options.remove(today)
        except ValueError:
            options.remove(today)

    monthly=sorted(options.intersection(set(sub.loc[sub.instrument_type=='FUT','expiry'])))[:3]

    if not monthly:return []

    dates=sorted(d for d in options if d<=monthly[-1]) if symbol=='NIFTY' else monthly

    entries = []
    for day in dates:
        try:
            close = expiry_close(day)
        except CalendarHorizonError:
            # Keep the broker listing and IV even when the expiry clock is not yet sourced.
            close = None
        except ValueError:
            continue  # A confirmed closure cannot be an expiry session.
        if close is None or close > now:
            entries.append({'date':str(day),'kind':'Monthly' if day in monthly else 'Weekly'})
    return entries

def month_future_contract(futures,expiry):
    """Return the actual monthly future for this expiry's calendar month.

    Index futures are monthly while NIFTY options can be weekly. A weekly
    synthetic therefore gets its own month's future as a reference, never the
    nearest future from another calendar month.
    """
    exact=futures[futures.expiry==expiry]
    if len(exact)==1:return exact.iloc[0].to_dict(),'Same-expiry monthly future'
    month=futures[(pd.to_datetime(futures.expiry).dt.year==expiry.year)&
                  (pd.to_datetime(futures.expiry).dt.month==expiry.month)]
    if len(month)==1:return month.iloc[0].to_dict(),'Monthly future for weekly expiry month'
    return None,'No listed monthly future for expiry month'

def db():

    DATA.mkdir(parents=True,exist_ok=True)

    con=sqlite3.connect(DATA/'monitor.sqlite',timeout=20)

    con.execute('''CREATE TABLE IF NOT EXISTS expiry_observations (

        date TEXT, symbol TEXT, expiry TEXT, config TEXT, iv REAL, spread REAL,

        source TEXT, PRIMARY KEY(date,symbol,expiry,config))''')

    return con

def save_observation(symbol,expiry,config,date,iv,spread,source,replace=True):

    # Only verified Google Cloud imports enter trusted IV history.
    if source!='Upstox supplied IV (Google Cloud)' or not np.isfinite(iv) or iv<=0:return

    con=db()

    try:

        with con:

            suffix='DO UPDATE SET iv=excluded.iv,spread=excluded.spread,source=excluded.source' if replace else 'DO NOTHING'

            con.execute('INSERT INTO expiry_observations VALUES (?,?,?,?,?,?,?) ON CONFLICT(date,symbol,expiry,config) '+suffix,

                        [str(date),symbol,str(expiry),config,float(iv),float(spread) if np.isfinite(spread) else None,source])

    finally:con.close()

def history(symbol,expiry,config):

    con=db()

    try:

        keys=compatible(DATA/'monitor.sqlite',config)

        marks=','.join('?' for _ in keys)

        frame=pd.read_sql_query(f"SELECT date AS Date,expiry AS Expiry,iv AS IV,spread AS Spread,source AS Source,config AS Config FROM expiry_observations WHERE symbol=? AND expiry=? AND source='Upstox supplied IV (Google Cloud)' AND config IN ({marks}) ORDER BY date",con,params=[symbol,str(expiry),*keys],parse_dates=['Date'])
        from volatility_lab.storage.snapshot_history import exclude_modeled_daily
        frame=exclude_modeled_daily(frame,con,symbol).drop(columns='Expiry')

        frame['_preferred']=frame.Config.eq(config)

        return frame.sort_values(['Date','_preferred','Config']).drop_duplicates(['Date','Source'],keep='last').drop(columns='_preferred')

    finally:con.close()

def preserve_failed_rows(result,previous):
    """Retain whole old rows on transport/session failure, never blend quote times."""
    if previous.get('config')!=result.get('config') or previous.get('provider')!=result.get('provider'):return result
    saved={(r.get('Instrument'),r.get('Expiry')):r for r in previous.get('rows',[])}
    rows=[]
    for row in result.get('rows',[]):
        old=saved.get((row.get('Instrument'),row.get('Expiry')), {})
        if row.get('Source')=='Unavailable' and not row.get('As of') and old.get('As of') and pd.notna(old.get('IV')):
            row={**old,'Refresh status':'Refresh failed; retaining saved snapshot'}
        rows.append(row)
    return {**result,'rows':rows}

def write_snapshot(result):

    path=DATA/'expiry_latest.json'
    try:result=preserve_failed_rows(result,json.loads(path.read_text(encoding='utf-8')))
    except (OSError,ValueError):pass

    clean=json.loads(pd.Series(result).to_json())

    atomic_json(path, clean)

    return clean

def load_snapshot(config,allow_saved=False):

    try:

        raw=(DATA/'expiry_latest.json').read_bytes()
        result=json.loads(raw)

        # Keep an existing verified snapshot visible until the next refresh adds
        # the synthetic-future diagnostic.  Old rows simply show it unavailable.
        if result.get('schema') in COMPATIBLE_SCHEMAS and (allow_saved or result.get('config')==config):
            revision=[]
            for symbol in sorted({r['Instrument'] for r in result.get('rows',[])}):
                path=DATA/f'{symbol.lower()}_one_year.csv'
                try:
                    stat=path.stat();revision.append((str(path),stat.st_mtime_ns,stat.st_size))
                except OSError:revision.append((str(path),None,None))
            return deepcopy(_aligned_snapshot(raw,tuple(revision)))

    except (OSError,ValueError):pass

    return None


@lru_cache(maxsize=8)
def _aligned_snapshot(raw,history_revision):
    """Invalidate on either quote content or saved OHLC; callers receive a copy."""
    from volatility_lab.storage.snapshot_history import historical_fields
    snapshot = json.loads(raw)
    snapshot['rows'] = [historical_fields(row) for row in snapshot.get('rows', [])]
    return align_snapshot(snapshot)


class ExpiryMonitor(base.Monitor):

    @serialized()
    def refresh_all(self,client,rate,dividend,max_spread,progress=None):

        register(DATA/'monitor.sqlite',rate,dividend,max_spread)

        now=datetime.now(IST);self.masters(client,now)

        config=calculation_key(rate,dividend,max_spread)

        master=self.nfo[self.nfo.name.isin(base.INDICES)].copy()

        DATA.mkdir(parents=True,exist_ok=True)

        atomic_csv(master,DATA/'index_contracts.csv',index=False)

        rows=[];details=[];catalog={};vix={}
        dividend_inputs=dividend

        for index,(symbol,spot_name) in enumerate(base.INDICES.items()):
            from dividend_yield import for_symbol
            dividend=(dividend_inputs.get(symbol) if isinstance(dividend_inputs,dict) else dividend_inputs) if getattr(client,'provider','')=='Upstox' else for_symbol(dividend_inputs,symbol)

            if progress:progress(index/len(base.INDICES),f'Loading {symbol} expiries')

            entries=listed_expiries(master,symbol,now);catalog[symbol]=entries

            frame=None;spot=np.nan;change=np.nan

            try:

                frame=self.history(client,symbol,now)

            except (MarketDataError,ValueError,KeyError):pass

            # Fetch each underlying immediately before its chains, avoiding old spot timestamps.

            try:

                request_names=['NSE:'+spot_name]+(['NSE:INDIA VIX'] if symbol=='NIFTY' else [])

                spots=self.request(client,'/quote',params=[('i',s) for s in request_names])

                if symbol=='NIFTY':

                    v=spots.get('NSE:INDIA VIX',{});vix={'value':v.get('last_price'),'timestamp':str(v.get('timestamp','Unavailable'))}

                spotq=spots['NSE:'+spot_name];spot=float(spotq['last_price']);previous=float(spotq.get('ohlc',{}).get('close',0))

                if not np.isfinite(spot) or spot<=0:raise MarketDataError('Invalid underlying price.')

                change=(spot/previous-1)*100 if previous>0 else np.nan

                valuation = timestamp(spotq.get('timestamp'))
                spot_received = datetime.now(IST)
                window = session_window(spot_received)
                if not fresh(valuation, spot_received, max_age=60) or not window or not window[0] <= valuation < window[1] + pd.Timedelta(minutes=1):
                    raise MarketDataError('No current-session spot quote.')
                valuation = valuation.astimezone(IST)
                closing = valuation >= window[1]

                dates=[pd.Timestamp(e['date']).date() for e in entries]

                contracts=master[(master.name==symbol)&master.expiry.isin(dates)&master.instrument_type.isin(['CE','PE'])]
                futures=master[(master.name==symbol)&master.instrument_type.eq('FUT')].copy()
                future_by_expiry={expiry:month_future_contract(futures,expiry) for expiry in dates}
                selected_futures=[contract for contract,_ in future_by_expiry.values() if contract is not None]

                wanted=['NFO:'+s for s in pd.concat([contracts.tradingsymbol,pd.Series([item['tradingsymbol'] for item in selected_futures])]).drop_duplicates()];quotes={}

                live_quotes = {}
                batch_size=getattr(client,'quote_batch_size',250)
                for start in range(0,len(wanted),batch_size):

                    batch = self.request(client,'/quote',params=[('i',s) for s in wanted[start:start+batch_size]])
                    batch_received = datetime.now(IST)
                    quotes.update(batch)
                    for key, quote in batch.items():
                        event = timestamp(quote.get('timestamp')) if isinstance(quote,dict) else None
                        if event and window[0] <= event < window[1] and event <= batch_received:
                            live_quotes[key] = quote

                for entry in entries:

                    expiry=pd.Timestamp(entry['date']).date()

                    sub=contracts[contracts.expiry==expiry]

                    if getattr(client,'provider','')!='Upstox':
                        raise MarketDataError('Trusted option IV requires Upstox broker-chain data.')
                    from broker_options import chain_from_response
                    from upstox_data import INDICES as broker_indices
                    broker_raw=client.chain(broker_indices[symbol],str(expiry))
                    chain=chain_from_response(broker_raw,expiry)
                    received=datetime.now(IST)
                    if not fresh(valuation, received, max_age=60):
                        raise MarketDataError('Spot quote became stale; refresh again.')
                    try:
                        contract_close = expiry_close(expiry)
                    except CalendarHorizonError:
                        contract_close = None
                    if contract_close and received >= contract_close:
                        continue
                    atm = min(sub.strike.unique(), key=lambda k: (abs(k - spot), k))
                    future_contract,future_reference=future_by_expiry.get(expiry,(None,'No listed monthly future for expiry month'))
                    future_quote=live_quotes.get('NFO:'+future_contract['tradingsymbol'],{}) if future_contract else None
                    from synthetic_future import calculate as synthetic_future
                    from quote_quality import assess_quote
                    synthetic_rows=[]
                    contract_symbols={str(item['instrument_key']):str(item['tradingsymbol']) for item in sub.to_dict('records')}
                    option_lots = {str(item['instrument_key']):item.get('lot_size') for item in sub.to_dict('records')}
                    for chain_row in broker_raw:
                        if str(chain_row.get('expiry'))!=str(expiry) or float(chain_row['strike_price']) != atm:
                            continue
                        for side,kind in (('call_options','CE'),('put_options','PE')):
                            leg=chain_row.get(side) or {}
                            symbol_name=contract_symbols.get(str(leg.get('instrument_key')))
                            quote=live_quotes.get('NFO:'+symbol_name,{}) if symbol_name else {}
                            quality=assess_quote(quote,received,max_spread,closing=False)
                            if quality['accepted']:
                                synthetic_rows.append({
                                    'expiry':str(expiry),'strike':chain_row['strike_price'],'option_type':kind,
                                    'lot_size':option_lots.get(str(leg.get('instrument_key'))),
                                    'bid':quality['bid'],'ask':quality['ask'],'timestamp':quality['quote_timestamp'],
                                    'bid_qty':quality['bid_qty'],'ask_qty':quality['ask_qty'],
                                })
                    validated_future=None
                    if future_contract and future_quote:
                        future_quality=assess_quote(future_quote,received,max_spread,closing=False)
                        if future_quality['accepted']:
                            validated_future={
                                'expiry':str(future_contract['expiry']),'bid':future_quality['bid'],
                                'ask':future_quality['ask'],'timestamp':future_quality['quote_timestamp'],
                                'bid_qty':future_quality['bid_qty'],'ask_qty':future_quality['ask_qty'],
                            }
                    years_to_expiry = (contract_close - received).total_seconds() / (365 * 86400) if contract_close else None
                    parity=synthetic_future(
                        synthetic_rows,spot,rate=rate,years=years_to_expiry,dividend=dividend,
                        future_quote=validated_future,expiry=str(expiry),as_of=received,
                        spot_timestamp=spotq.get('timestamp'),
                        future_contract=future_contract, weekly=entry['kind'] == 'Weekly',
                    )
                    if contract_close is None:
                        parity.update({'Synthetic status':'Expiry clock unavailable', 'Pricing model':'Broker IV only'})
                    parity.update({'Future reference':future_reference, 'ATM strike':float(atm)})

                    audit=chain.attrs.get('quote_quality',[])

                    quality_dir=DATA/'quote_quality';quality_dir.mkdir(exist_ok=True)

                    pd.DataFrame(audit).to_csv(quality_dir/f'{symbol}_{expiry}_{datetime.now(IST).strftime("%Y%m%dT%H%M%S%f")}.csv',index=False)

                    # Broker chain rows do not carry a validated two-sided,
                    # event-time quote per option.  Preserve broker IV here;
                    # Black-76 re-solving is limited to `synthetic_rows`,
                    # which passed quote-quality validation above.
                    call,put,iv=base.atm_values(chain,sub.strike.unique(),spot,use_black76=False)

                    source='Upstox supplied IV'
                    alignment=base.aligned_spread(iv,valuation,source,frame)

                    spread=alignment['IV-RV Spread']

                    values={'Provider':getattr(client,'provider','Upstox'),'Instrument':symbol,'Expiry':str(expiry),'Type':entry['kind'],'Price':spot,'% change':change,'Call IV':call,'Put IV':put,'IV':iv,**reversal_values(chain,symbol),'IV-RV Spread':spread,'As of':valuation.isoformat(),'Source':source,**alignment,**parity}

                    values.update({'Retrieved at':received.isoformat(),'Timestamp note':'Option-chain API has no per-Greek exchange timestamp; As of is the underlying valuation reference', 'IV method':'Lab arithmetic mean of broker ATM call and put IV', 'Greeks source':'Upstox supplied Greeks'})
                    rows.append(values)

                    missing=[c for c in base.COLUMNS if pd.isna(values.get(c))]

                    reasons={}

                    for item in audit:

                        if not item['accepted']:reasons[item['reason']]=reasons.get(item['reason'],0)+1

                    details.append({'Instrument':symbol,'Expiry':str(expiry),'Status':'Ready' if not missing else 'Unavailable: '+', '.join(missing),'Accepted contracts':len(chain),'Rejected contracts':len(audit)-len(chain),'ATM source':source,**alignment,**parity,'Rejection reasons':json.dumps(reasons,sort_keys=True),'As of':valuation.isoformat()})

                    future_keys={'NFO:'+future_contract['tradingsymbol']} if future_contract else set()
                    keys={'NFO:'+s for s in sub.tradingsymbol}|future_keys

                    from input_provenance import snapshot as pricing_snapshot
                    payload={'provider':getattr(client,'provider','Upstox'),'pricing_inputs':pricing_snapshot(rate,dividend,symbol),'valuation':valuation.isoformat(),'spot':spot,'spot_quote':spotq,

                             'closing':closing,'config':config,'expiry_kind':entry['kind'],

                              'quotes':{k:q for k,q in quotes.items() if k in keys},'contracts':sub.to_dict('records')+([future_contract] if future_contract else [])}

                    payload.update(broker_option_chain=broker_raw,broker_received_at=received.isoformat(),iv_source='Upstox supplied IV')
                    archive_quotes(DATA,symbol,expiry,payload)

            except (MarketDataError,ValueError,KeyError,TypeError) as exc:

                message=str(exc) if isinstance(exc,MarketDataError) else 'Market data unavailable; retry refresh.'

                for entry in entries:

                    if any(r['Instrument']==symbol and r['Expiry']==entry['date'] for r in rows):continue

                    rows.append({**{c:np.nan for c in base.COLUMNS},'Instrument':symbol,'Expiry':entry['date'],'Type':entry['kind'],'Price':spot,'% change':change,'As of':None,'Source':'Unavailable'})

                    details.append({'Instrument':symbol,'Expiry':entry['date'],'Status':message})

                if not entries:details.append({'Instrument':symbol,'Expiry':'','Status':message})

        result={'provider':getattr(client,'provider','Upstox'),'schema':SCHEMA,'config':config,'parameters':{'rate':rate,'dividend':dividend_inputs,'max_spread':max_spread},'timestamp':datetime.now(IST).isoformat(),'rows':rows,'details':details,'catalog':catalog,'india_vix':vix}

        # Publish broker quotes and raw capture provenance together.

        result=write_snapshot(result)

        if progress:progress(.95,'Saving option snapshot')

        if progress:progress(1.,'Updated')

        return result



def align_snapshot(result):

    """Re-evaluate derived spreads on load; preserve original quotes and timestamp."""

    frames={};alignments={}

    for row in result.get('rows',[]):

        symbol=row['Instrument']

        if symbol not in frames:

            try:frames[symbol]=pd.read_csv(DATA/f'{symbol.lower()}_one_year.csv')

            except (OSError,ValueError):frames[symbol]=None

        if not row.get('As of'):continue

        # All expiries at the same session/source use the same completed HV.
        # Only IV differs; avoid rebuilding identical rolling windows per expiry.
        key=(symbol,row['As of'],row.get('Source',''))
        if key not in alignments:
            alignments[key]=base.aligned_spread(0.,row['As of'],key[2],frames[symbol])
        alignment=dict(alignments[key])
        alignment['IV-RV Spread']=pd.to_numeric(row.get('IV'),errors='coerce')-alignment['HV30']

        row.update(alignment)

        for detail in result.get('details',[]):

            if detail.get('Instrument')==symbol and detail.get('Expiry')==row['Expiry']:

                detail.update(alignment)

    from synthetic_future import calculate as calc_synthetic

    for row in result.get('rows', []):
        sym = row.get('Instrument')
        exp = row.get('Expiry')
        step = 50.0 if sym == 'NIFTY' else 100.0
        row_price = row.get('Price')

        # Guarantee mathematically accurate ATM strike for the row's underlying spot
        if row_price and (row.get('ATM strike') is None or abs(float(row.get('ATM strike') or 0) - float(row_price)) > step * 1.5):
            row['ATM strike'] = round(float(row_price) / step) * step

        # Ensure DTE is always populated for consistent display across radar & term structure
        if row.get('DTE') is None and exp and row.get('As of'):
            try:
                asof = pd.Timestamp(row['As of'])
                asof = asof.tz_localize(IST) if asof.tzinfo is None else asof.tz_convert(IST)
                row['DTE'] = max(0.0, (expiry_close(exp) - asof).total_seconds() / 86400.0)
            except Exception:
                pass

        if row.get('Synthetic future') is None and sym and exp:
            q_file = DATA / f'{sym.lower()}_option_quotes_{exp}.json'
            if q_file.exists():
                try:
                    c = json.loads(q_file.read_text(encoding='utf-8'))
                    chain = c.get('broker_option_chain')
                    c_spot = c.get('spot')
                    spot = row_price or c_spot
                    # Only accept quote file if quotes belong to the same spot regime (within 2 strike steps)
                    if chain and spot and (c_spot is None or row_price is None or abs(float(row_price) - float(c_spot)) <= step * 2.0):
                        p = calc_synthetic(chain, spot)
                        row['Synthetic future'] = p.get('Synthetic future')
                        syn_atm = p.get('ATM strike')
                        if syn_atm and abs(float(syn_atm) - float(spot)) <= step * 1.5:
                            row['ATM strike'] = syn_atm
                except Exception:
                    pass

    # Recover only the exact expiry, from a contemporaneous executable quote.
    # Other maturities retain their own stored reference and cannot cross-fill it.
    futures_path = DATA / 'futures' / 'futures.sqlite'
    if futures_path.exists():
        from contextlib import closing
        from volatility_lab.core.quote_quality import timestamp as parse_quote_time
        try:
            with closing(sqlite3.connect(futures_path.resolve().as_uri() + '?mode=ro', uri=True)) as con:
                for row in result.get('rows', []):
                    if row.get('Month future LTP') is not None:
                        continue
                    asof = parse_quote_time(row.get('As of'))
                    stored = con.execute(
                        'SELECT payload FROM snapshots WHERE symbol=? ORDER BY stamp DESC LIMIT 1',
                        (row.get('Instrument'),)
                    ).fetchone()
                    if stored is None:
                        continue
                    for leg in json.loads(stored[0]).get('legs', []):
                        quote = leg.get('quote') or {}
                        if str(leg.get('expiry')) != str(row.get('Expiry')):
                            continue
                        if quote.get('Source') != 'Live midpoint' or quote.get('Status') != 'Accepted':
                            continue
                        quote_time = parse_quote_time(quote.get('As of'))
                        age = (asof - quote_time).total_seconds()
                        price = float(quote.get('Price'))
                        if 0 <= age <= 90 and np.isfinite(price) and price > 0:
                            row['Month future LTP'] = price
                            row['Future quote time'] = quote_time.isoformat()
                            row['Future contract'] = leg.get('contract')
                            row['Future reference'] = 'Same-expiry monthly future'
                            break
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            pass

    result['spread_version']='session-aligned-v2'

    return result
