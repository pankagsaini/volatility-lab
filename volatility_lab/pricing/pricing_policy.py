"""Black-76 on matched futures, tight ATM parity or a verified carry forward.

This module selects current valuation inputs. It never rewrites broker IV history.
Spreads are percentages of each leg's midpoint; both must be strictly below 3%.
"""
from datetime import datetime, timezone
import math
import re
from volatility_lab.core.option_book import book_issue


def number(value):
    try:
        if value is None or isinstance(value, bool) or value == '':
            return None
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def timestamp(value):
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            numeric = float(value)
            return datetime.fromtimestamp(numeric / (1000 if abs(numeric) > 1e11 else 1), timezone.utc)
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result if result.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def fresh(value, as_of, max_age=120):
    observed, reference = timestamp(value), timestamp(as_of)
    return observed is not None and reference is not None and 0 <= (reference-observed).total_seconds() <= max_age


def book(quote, as_of, max_age=120):
    if not isinstance(quote, dict):
        return None
    stamp = quote.get('quote_timestamp') or quote.get('timestamp')
    if not fresh(stamp, as_of, max_age):
        return None
    depth = quote.get('depth') or {}
    if not isinstance(depth, dict):
        return None
    bids, asks = depth.get('buy') or [{}], depth.get('sell') or [{}]
    if not isinstance(bids, list) or not isinstance(asks, list):
        return None
    buy, sell = bids[0], asks[0]
    if not isinstance(buy, dict) or not isinstance(sell, dict):
        return None
    bid = number(buy.get('price', quote.get('bid_price', quote.get('bid'))))
    ask = number(sell.get('price', quote.get('ask_price', quote.get('ask'))))
    if book_issue(bid, ask, buy.get("quantity", quote.get("bid_qty")), sell.get("quantity", quote.get("ask_qty"))):
        return None
    mid = (bid+ask)/2
    size = min(number(buy.get("quantity", quote.get("bid_qty"))),
               number(sell.get("quantity", quote.get("ask_qty"))))
    return {'mid': mid, 'depth': size, 'spread': 100*(ask-bid)/mid, 'timestamp': timestamp(stamp)}


def option_book_valid(quote, *lot_sizes):
    # Legacy normalized quotes may lack contract sizes. Never override a supplied size.
    lots = [number(value) for value in lot_sizes if value is not None]
    return bool(quote and quote['spread'] < 3 and
                all(lot and lot > 0 and lot.is_integer() and quote['depth'] >= lot for lot in lots)
                and len(set(lots)) <= 1)


def recorded_inputs(payload, symbol, as_of):
    """Read only sourced inputs known at the time of an archived broker capture."""
    reference = timestamp(as_of)
    rate = payload.get('rate_source') if isinstance(payload.get('rate_source'), dict) else {}
    div = payload.get('dividend_source') if isinstance(payload.get('dividend_source'), dict) else {}

    def has_receipt(row):
        return isinstance(row.get('sha256'), str) and re.fullmatch(r'[a-f0-9]{64}', row['sha256'])

    def numeric(row, field):
        return number(row.get(field)) if type(row.get(field)) in (int, float) else None

    r, q = numeric(rate, 'model_rate'), numeric(div, 'model_yield')
    y, pct = numeric(rate, 'yield_percent'), numeric(div, 'yield_percent')
    checked = timestamp(rate.get('checked_at'))
    from volatility_lab.pricing.factsheet_sources import factsheet_url
    expected = factsheet_url(symbol, div.get('as_of'))
    if not (reference and checked and 0 <= (reference-checked).total_seconds() <= 7*86400
            and rate.get('source') == 'https://www.rbi.org.in/' and has_receipt(rate)
            and y is not None and 0 < y < 30 and r is not None
            and abs(r - math.log1p(y/100*91/365)*365/91) < 1e-10):
        r = None
    published = timestamp(str(div.get('as_of')) + 'T00:00:00+05:30')
    div_checked = timestamp(div.get('checked_at'))
    if not (reference and published and div_checked and published <= div_checked <= reference
            and (reference-published).total_seconds() <= 62*86400
            and expected and div.get('source') == expected and has_receipt(div)
            and q is not None and 0 <= q <= .15 and pct is not None and abs(q-pct/100) < 1e-10):
        q = None
    return r, q


def select_model(chain_rows, *, spot, expiry, as_of, spot_timestamp, years, rate, dividend,
                 future_quote=None, max_quote_age_seconds=120, weekly=False, lot_size=None):
    from volatility_lab.pricing.option_math import parity_implied_forward, forward_from_spot
    result = {'model': None, 'source': 'unavailable', 'forward': None, 'synthetic_forward': None,
              'basis': None, 'confidence': 'UNAVAILABLE', 'is_synthetic': False,
              'rate': number(rate), 'dividend': number(dividend), 'spread_percent': None,
              'reason': 'Verified RBI rate or time to expiry unavailable'}
    spot, years = number(spot), number(years)
    if years is None or years <= 0 or result['rate'] is None:
        return result
    spot_ok = spot is not None and spot > 0 and fresh(spot_timestamp, as_of, max_quote_age_seconds)
    candidates = [n for n in chain_rows if str(n.get('expiry', ''))[:10] == str(expiry)[:10]
                  and (number(n.get('strike_price', n.get('strike'))) or 0) > 0]
    call = put = None
    if candidates and spot_ok:
        node = min(candidates, key=lambda n: (abs(float(n.get('strike_price', n.get('strike')))-spot),
                                            float(n.get('strike_price', n.get('strike')))))
        strike = float(node.get('strike_price', node.get('strike')))
        result['atm_strike'] = strike
        def side(name):
            leg = node.get(name) or {}
            market = leg.get('market_data', leg)
            quote = book(market, as_of, max_quote_age_seconds)
            return quote, (lot_size, node.get('lot_size'), leg.get('lot_size'), market.get('lot_size') if quote else None)
        (call, call_sizes), (put, put_sizes) = side('call_options'), side('put_options')
        if call and put:
            spread = result['spread_percent'] = max(call['spread'], put['spread'])
            times = [timestamp(spot_timestamp), call['timestamp'], put['timestamp']]
            unique = sum(float(n.get('strike_price', n.get('strike'))) == strike for n in candidates) == 1
            sizes = call_sizes + put_sizes
            if (unique and option_book_valid(call, *sizes) and option_book_valid(put, *sizes)
                    and (max(times)-min(times)).total_seconds() <= 5):
                forward = parity_implied_forward(strike, call['mid'], put['mid'], years, result['rate'])
                if math.isfinite(forward) and forward > 0:
                    result['synthetic_forward'] = forward
    if (not weekly and isinstance(future_quote, dict)
            and str(future_quote.get('expiry', ''))[:10] == str(expiry)[:10]):
        future = book(future_quote, as_of, min(5, max_quote_age_seconds))
        lot = number(future_quote.get('lot_size'))
        stamps = [timestamp(spot_timestamp), future and future['timestamp']]
        if candidates:
            stamps.extend([call and call['timestamp'], put and put['timestamp']])
        if not (spot_ok and future and lot and lot.is_integer() and lot > 0
                and future['depth'] >= lot and future['spread'] < 0.1 and all(stamps)
                and (max(stamps)-min(stamps)).total_seconds() <= 5):
            result['reason'] = 'Matched future failed time, spread or lot checks'
            return result
        result.update(model='black76', source='listed_future', forward=future['mid'],
                      confidence='VALIDATED_BOOK', reason='Fresh future with matching expiry', expiry=str(expiry)[:10])
    elif result['synthetic_forward'] is not None:
        result.update(model='black76', source='synthetic_forward', forward=result['synthetic_forward'],
                      confidence='VALIDATED_OPTION_BOOKS', is_synthetic=True,
                      reason='Matched ATM call/put spreads below 3%', expiry=str(expiry)[:10])
    elif weekly:
        result['reason'] = 'Weekly ATM parity unavailable'
    elif spot_ok and result['dividend'] is not None:
        forward = forward_from_spot(spot, years, result['rate'], result['dividend'])
        if not math.isfinite(forward) or forward <= 0:
            result['reason'] = 'Pricing inputs produce an invalid forward'
            return result
        result.update(model='black76', source='cost_of_carry_forward', forward=forward, confidence='THEORETICAL',
                      reason='No eligible matched future or tight synthetic forward')
    else:
        result['reason'] = 'Fresh spot or verified NSE dividend yield unavailable'
    if spot_ok and result['forward'] is not None:
        result['basis'] = result['forward']-spot
    return result


def price_observed_option(price, strike, years, kind, selection, *, spot):
    """Return model IV and Greeks separately from any captured broker observations."""
    from volatility_lab.pricing.option_math import solve_black76_iv, black76_greeks
    forward = number(selection.get('forward'))
    if selection.get('model') != 'black76' or forward is None or forward <= 0:
        return {'iv': None, 'model': None}
    iv = solve_black76_iv(price, forward, strike, years, selection['rate'], kind)
    if not math.isfinite(iv):
        return {'iv': None, 'model': 'black76'}
    return {'iv': iv, 'model': 'black76',
            **black76_greeks(forward, strike, years, selection['rate'], iv, kind)}
