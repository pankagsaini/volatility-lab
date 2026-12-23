"""Multi-leg options strategy backtest using explicit fills and marked-only missing-minute carry-forward."""
from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR
from datetime import datetime, timedelta
import json
import math
import numpy as np
import pandas as pd
from backtest_common import record_skip
from volatility_lab.core.market_calendar import sourced_year_at
from volatility_lab.backtest.margin import estimate_exchange_margin, finite_nonnegative as _finite_nonnegative
from volatility_lab.backtest.contract_units import contract_units, positive_units
from volatility_lab.backtest.scenario_presets import PRESETS, settings as preset_settings
from broker_charges import CHARGE_MODEL_VERSION, charge, exchange_for_symbol
from volatility_lab.storage.unified_history import LIVE_SPEC

EXECUTION_ASSUMPTION_VERSION = 'completed-minute-close-proxy-v3'
MARGIN_ASSUMPTION_VERSION = 'scenario-margin-proxy-v2'

RETIRED_SCENARIOS = {
    'Scenario 5 · Intraday Theta Decay Iron Butterfly (09:20–15:15)',
    'Scenario 4 · Steep Put Skew Ratio Spread (RR25 ≥ +2.5 pp)',
    'Scenario 3 · Post-Event Front-Week Crush (Iron Butterfly)',
    'Scenario 6 · Synthetic Basis Skewed Condor (Call-Rich Parity)',
}

TEMPLATES = {
    'Short straddle': [
        {'Side': 'Sell', 'Type': 'CE', 'Offset': 0, 'Ratio': 1, 'kind': 'CE', 'side': -1, 'offset': 0, 'ratio': 1},
        {'Side': 'Sell', 'Type': 'PE', 'Offset': 0, 'Ratio': 1, 'kind': 'PE', 'side': -1, 'offset': 0, 'ratio': 1},
    ],
    'Short strangle': [
        {'Side': 'Sell', 'Type': 'CE', 'Offset': 200, 'Ratio': 1, 'kind': 'CE', 'side': -1, 'offset': 200, 'ratio': 1},
        {'Side': 'Sell', 'Type': 'PE', 'Offset': 200, 'Ratio': 1, 'kind': 'PE', 'side': -1, 'offset': 200, 'ratio': 1},
    ],
    'Iron butterfly': [
        {'Side': 'Sell', 'Type': 'CE', 'Offset': 0, 'Ratio': 1, 'kind': 'CE', 'side': -1, 'offset': 0, 'ratio': 1},
        {'Side': 'Sell', 'Type': 'PE', 'Offset': 0, 'Ratio': 1, 'kind': 'PE', 'side': -1, 'offset': 0, 'ratio': 1},
        {'Side': 'Buy', 'Type': 'CE', 'Offset': 300, 'Ratio': 1, 'kind': 'CE', 'side': 1, 'offset': 300, 'ratio': 1},
        {'Side': 'Buy', 'Type': 'PE', 'Offset': 300, 'Ratio': 1, 'kind': 'PE', 'side': 1, 'offset': 300, 'ratio': 1},
    ],
    'Iron condor': [
        {'Side': 'Sell', 'Type': 'CE', 'Offset': 200, 'Ratio': 1, 'kind': 'CE', 'side': -1, 'offset': 200, 'ratio': 1},
        {'Side': 'Sell', 'Type': 'PE', 'Offset': 200, 'Ratio': 1, 'kind': 'PE', 'side': -1, 'offset': 200, 'ratio': 1},
        {'Side': 'Buy', 'Type': 'CE', 'Offset': 500, 'Ratio': 1, 'kind': 'CE', 'side': 1, 'offset': 500, 'ratio': 1},
        {'Side': 'Buy', 'Type': 'PE', 'Offset': 500, 'Ratio': 1, 'kind': 'PE', 'side': 1, 'offset': 500, 'ratio': 1},
    ],
    PRESETS["S1"]["name"]: [
        {'Side': 'Sell', 'Type': 'CE', 'Offset': 200, 'Ratio': 1, 'kind': 'CE', 'side': -1, 'offset': 200, 'ratio': 1},
        {'Side': 'Sell', 'Type': 'PE', 'Offset': 200, 'Ratio': 1, 'kind': 'PE', 'side': -1, 'offset': 200, 'ratio': 1},
        {'Side': 'Buy', 'Type': 'CE', 'Offset': 500, 'Ratio': 1, 'kind': 'CE', 'side': 1, 'offset': 500, 'ratio': 1},
        {'Side': 'Buy', 'Type': 'PE', 'Offset': 500, 'Ratio': 1, 'kind': 'PE', 'side': 1, 'offset': 500, 'ratio': 1},
    ],
    PRESETS["S2"]["name"]: [
        {'Side': 'Buy', 'Type': 'CE', 'Offset': 0, 'Ratio': 1, 'kind': 'CE', 'side': 1, 'offset': 0, 'ratio': 1},
        {'Side': 'Buy', 'Type': 'PE', 'Offset': 0, 'Ratio': 1, 'kind': 'PE', 'side': 1, 'offset': 0, 'ratio': 1},
    ],
}

SCENARIO_PRESETS = {rule["name"]: preset_settings(code) for code, rule in PRESETS.items()}



def _normalize_leg(leg: dict) -> dict:
    """Ensure every leg dict carries both UI keys (Side/Type/Offset/Ratio) and engine keys (side/kind/offset/ratio)."""
    def side(value):
        if not isinstance(value, bool) and value in (-1, 1):
            return int(value)
        action = str(value).strip().lower()
        if action in ('sell', 'buy'):
            return 1 if action == 'buy' else -1
        raise ValueError('Invalid option direction')

    side_num = side(leg.get('side', leg.get('Side', -1)))
    if 'Side' in leg and side(leg['Side']) != side_num:
        raise ValueError('Conflicting option directions')
    side_str = 'Buy' if side_num > 0 else 'Sell'
    kind_str = str(leg.get('kind', leg.get('Type', 'CE'))).strip().upper()
    if kind_str not in ('CE', 'PE') or str(leg.get('Type', kind_str)).strip().upper() != kind_str:
        raise ValueError('Invalid or conflicting option types')
    offset_val = float(leg.get('offset', leg.get('Offset', 0)))
    if not math.isfinite(offset_val) or float(leg.get('Offset', offset_val)) != offset_val:
        raise ValueError('Invalid or conflicting option offsets')
    ratio_val = _positive_int(leg.get('ratio', leg.get('Ratio', 1)), 'Leg ratio')
    if 'Ratio' in leg and _positive_int(leg['Ratio'], 'Leg ratio') != ratio_val:
        raise ValueError('Conflicting leg ratios')
    return {
        'Side': side_str,
        'Type': kind_str,
        'Offset': int(offset_val) if offset_val == int(offset_val) else offset_val,
        'Ratio': ratio_val,
        'kind': kind_str,
        'side': side_num,
        'offset': offset_val,
        'ratio': ratio_val,
    }


def template(name):
    if name not in TEMPLATES:
        raise ValueError(f'Unsupported strategy template: {name!r}')
    return [_normalize_leg(leg) for leg in TEMPLATES[name]]


def scenario_preset(name):
    """Return scenario metadata + default filter/timing configuration when `name` is a supported trade scenario."""
    return next((preset_settings(code) for code, rule in PRESETS.items() if rule["name"] == name), None)



def _positive_int(value, label: str = "Value") -> int:
    try:
        ivalue = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a positive integer") from exc
    if isinstance(value, bool) or ivalue <= 0 or (not isinstance(value, str) and ivalue != value):
        raise ValueError(f"{label} must be a positive integer")
    return ivalue



def sizing(s: dict) -> tuple[str, int]:
    mode = s.get("sizing_mode", "broker_lot_size" if "lots" in s else "fixed_units")
    if mode not in ("fixed_units", "broker_lot_size"):
        raise ValueError(f"Invalid sizing_mode: {mode!r}")
    if mode == "broker_lot_size":
        return mode, _positive_int(s.get("lots", 1), "Lots")
    return mode, _positive_int(s.get("quantity", 1), "Quantity")


def broker_lot_size(contract: dict) -> int:
    return _positive_int(contract.get("lot_size"), "Broker lot size")


def capital_settings(s: dict) -> float | None:
    cap = s.get("capital_allocated")
    if cap is None or cap == "" or cap == 0:
        return None
    val = float(cap)
    if not math.isfinite(val) or val <= 0:
        raise ValueError("capital_allocated must be a positive finite number")
    return val


def _check_retired_scenario(settings):
    for key in ('template', 'name'):
        if settings.get(key) in RETIRED_SCENARIOS:
            raise ValueError(f"Retired scenario cannot be backtested: {settings[key]!r}")


def validate(settings: dict) -> bool:
    """Validate options strategy builder settings before submitting to background job worker."""
    if not isinstance(settings, dict):
        raise ValueError('Settings must be a dictionary.')
    _check_retired_scenario(settings)
    start = str(settings.get('start', ''))
    end = str(settings.get('end', ''))
    if not start or not end or start > end:
        raise ValueError('Choose From <= To date range.')
    entry = str(settings.get('entry', '09:20'))
    exit_t = str(settings.get('exit', '15:15'))
    if entry >= exit_t:
        raise ValueError('Entry time must be earlier than Exit time.')
    _positive_int(settings.get('lots', 1), 'Strategy lots')
    for item in settings.get('legs') or ():
        _normalize_leg(item)
    _finite_nonnegative(settings.get('slip_bps', 5.0), 'Slippage (bps)')
    _finite_nonnegative(settings.get('order_fee', 20.0), 'Order fee')
    _finite_nonnegative(settings.get('margin_per_lot', 0.0) or 0.0, 'Margin per lot')
    for key, label, default in (
        ('short_option_floor_rate', 'Short option floor rate', 0.05),
        ('exposure_add_rate', 'Exposure add rate', 0.02),
        ('spread_floor_rate', 'Spread floor rate', 0.015),
    ):
        _finite_nonnegative(settings.get(key, default), label)
    dte = settings.get('dte', (1, 35))
    if isinstance(dte, (list, tuple)) and len(dte) == 2 and dte[0] > dte[1]:
        raise ValueError('Minimum DTE cannot exceed maximum DTE.')
    return True


def valid_price(bar, index=0, fill=False, quantity=None):
    if bar is None or len(bar) <= max(index, 4):
        return False
    try:
        px = float(bar[index])
        vol = float(bar[4])
        if not (math.isfinite(px) and px > 0 and math.isfinite(vol) and vol >= 0):
            return False
        if not fill:
            return True
        return vol > 0 if quantity is None else vol >= _positive_int(quantity, 'Quantity')
    except (TypeError, ValueError, OverflowError):
        return False



def simulate(s, contracts, ticks, signals=None, callback=None):
    """Simulate options with marked-only carry-forward; slippage and margin defaults are calibration hypotheses."""
    preset = scenario_preset(s.get("template", s.get("name")))
    if preset:
        # A named scenario always includes its declared gates. Custom filters may narrow it.
        extra = [tuple(f) for f in (s.get("filters") or ()) if tuple(f) not in preset["filters"]]
        s = {**preset, **s, "dte": preset["dte"], "expiry_rank": preset["expiry_rank"],
             "entry": preset["entry"], "filters": preset["filters"] + extra}
    symbol = s.get('symbol', 'NIFTY')
    spot_key = s.get('spot_key', LIVE_SPEC[symbol][2])
    exchange = exchange_for_symbol(symbol)
    entry_time = s.get('entry', '09:20')
    exit_time = s.get('exit', '15:15')
    slip_bps = _finite_nonnegative(s.get('slip_bps', 5.0), 'Slippage (bps)')
    slippage_model = str(s.get('slippage_model', 'uniform_bps_proxy_v1'))
    if slippage_model != 'uniform_bps_proxy_v1':
        raise ValueError('Unsupported slippage_model; only the documented uniform_bps_proxy_v1 is available')
    stop_loss = s.get('stop') if s.get('stop') and float(s.get('stop', 0)) > 0 else None
    profit_target = s.get('target') if s.get('target') and float(s.get('target', 0)) > 0 else None
    use_upstox_fees = bool(s.get('use_upstox_fees', True))
    order_fee = _finite_nonnegative(s.get('order_fee', 20.0), 'Order fee')
    template_name = s.get('template', s.get('name', 'Short straddle'))
    _check_retired_scenario(s)
    raw_legs = s.get('legs') or template(template_name if template_name in TEMPLATES else 'Short straddle')
    legs_spec = [_normalize_leg(item) for item in raw_legs]
    dte_tuple = s.get('dte')
    min_dte = int(dte_tuple[0]) if isinstance(dte_tuple, (list, tuple)) and len(dte_tuple) == 2 else int(s.get('min_dte', 1))
    max_dte = int(dte_tuple[1]) if isinstance(dte_tuple, (list, tuple)) and len(dte_tuple) == 2 else int(s.get('max_dte', 35))
    filters = s.get('filters') or ()
    weekdays_allowed = set(s.get('weekdays', ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']))

    spot_bars = ticks.get(spot_key, {})
    captured_days = {str(ts)[:10] for ts in spot_bars if str(s['start']) <= str(ts)[:10] <= str(s['end'])}
    try:
        from backtest_engine import _expected_trading_days
        days = _expected_trading_days(s['start'], s['end'], captured_days)
    except Exception:
        days = sorted(captured_days)
    trades, skips = [], []
    unresolved_since = None
    first_seen = {key: min(bars) for key, bars in ticks.items() if bars}

    for idx_day, day in enumerate(days):
        if callback:
            callback(idx_day, len(days))
        if weekdays_allowed and pd.Timestamp(day).strftime('%a') not in weekdays_allowed:
            continue
        if unresolved_since is not None:
            record_skip(skips, day, f'Open basket from {unresolved_since} awaits exit or settlement evidence')
            continue
        if day not in captured_days:
            record_skip(skips, day, 'No real captured intraday option data for session')
            continue
        decision_ts = (datetime.fromisoformat(f'{day} {entry_time}') - timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M')
        spot_bar = spot_bars.get(decision_ts)
        if not valid_price(spot_bar, 3, fill=False):
            record_skip(skips, day, 'Missing preceding spot minute')
            continue
        spot_px = float(spot_bar[3])

        entry_stamp = f'{day} {entry_time}'
        horizon = sourced_year_at(day)
        eligible = [c for c in contracts if first_seen.get(c['instrument_key'], '9999') <= entry_stamp
                    and pd.Timestamp(c['expiry']).year <= horizon
                    and min_dte <= (pd.Timestamp(c['expiry']) - pd.Timestamp(day)).days <= max_dte]
        if not eligible:
            record_skip(skips, day, 'No eligible expiry in catalogue')
            continue
        expiries_sorted = sorted({c['expiry'] for c in eligible})
        rank_map = {'Nearest': 0, 'Next': 1, 'Next+1': 2}
        rank_idx = rank_map.get(str(s.get('expiry_rank', 'Nearest')), 0)
        if rank_idx >= len(expiries_sorted):
            record_skip(skips, day, 'Requested expiry rank unavailable')
            continue
        exp = expiries_sorted[rank_idx]

        signal_evidence = {}
        if filters:
            from backtest_signals import decide
            allowed, sig_reason = decide(signals if signals is not None else [], exp, day, entry_time, filters,
                                         evidence=signal_evidence)
            if not allowed:
                record_skip(skips, day, sig_reason)
                continue

        if preset:
            signal_evidence["expiry"] = dict(value=exp, rank=s["expiry_rank"],
                                            dte=(pd.Timestamp(exp) - pd.Timestamp(day)).days,
                                            minimum=min_dte, maximum=max_dte)
        chain = [c for c in eligible if c['expiry'] == exp]

        def pick_contract(kind, target_strike):
            cands = [c for c in chain if c.get('instrument_type') == kind]
            return min(cands, key=lambda c: (abs(float(c['strike_price']) - target_strike), float(c['strike_price']))) if cands else None

        active_legs = []
        skip_reason = None
        lots_mult = _positive_int(s.get('lots', 1), 'Lots')
        selected_keys = set()
        for spec in legs_spec:
            raw_off = float(spec.get('offset', 0.0))
            target_k = spot_px + (raw_off if spec['kind'] == 'CE' else -raw_off)
            contract = pick_contract(spec['kind'], target_k)
            if not contract:
                skip_reason = 'Missing contract definitions'
                break
            key = contract['instrument_key']
            if key in selected_keys:
                skip_reason = 'Sparse chain collapses distinct strategy legs'
                break
            selected_keys.add(key)
            eb = ticks.get(key, {}).get(entry_stamp)
            side = int(spec['side'])
            if s.get("sizing_mode") == "fixed_units" or ("quantity" in s and "lots" not in s and "sizing_mode" not in s):
                units = positive_units(s.get("quantity", 1))
            elif "lot_size" in contract and contract["lot_size"] is not None:
                units = positive_units(contract["lot_size"])
            else:
                units, _ = contract_units(symbol, exp, day)
            if units is None:
                skip_reason = "Missing or invalid contract lot size"
                break
            qty = units * int(spec.get("ratio", 1)) * lots_mult
            if not valid_price(eb, 3, fill=True, quantity=qty):
                skip_reason = 'Missing exact entry minute or insufficient traded volume'
                break
            raw_entry = float(eb[3])
            fill_entry = raw_entry * (1.0 + side * slip_bps / 10000.0)
            active_legs.append({
                'contract': contract.get('trading_symbol', key),
                'key': key,
                'kind': spec['kind'],
                'strike': float(contract['strike_price']),
                'side': side,
                'quantity': qty,
                'units_per_leg_ratio': units,
                'raw_entry': raw_entry,
                'entry': fill_entry,
                'last_close': float(eb[3]) if valid_price(eb, 3, fill=True) else raw_entry,
                'last_close_at': entry_stamp,
            })
        if skip_reason:
            record_skip(skips, day, skip_reason)
            continue

        user_margin = float(s.get('margin_per_lot') or 0.0)
        if user_margin > 0:
            cap_req = user_margin * lots_mult
            margin_model = 'user_supplied_per_lot'
            margin_status = 'USER_SUPPLIED'
        elif s.get('estimate_margin', True):
            cap_req = estimate_exchange_margin(
                active_legs, spot_px, symbol=symbol,
                short_option_floor_rate=float(s.get('short_option_floor_rate', 0.05)),
                exposure_add_rate=float(s.get('exposure_add_rate', 0.02)),
                spread_floor_rate=float(s.get('spread_floor_rate', 0.015)),
            )
            margin_model = 'scenario_proxy'
            margin_status = 'UNVALIDATED_PROXY'
        else:
            cap_req = 0.0
            margin_model = 'not_modelled'
            margin_status = 'NOT_MODELLED'
        cap_alloc = float(s['capital_allocated']) if s.get('capital_allocated') else None
        if cap_alloc is not None and cap_alloc > 0 and cap_req > cap_alloc + 0.005:
            record_skip(skips, day, 'Insufficient allocated capital for configured margin assumption')
            continue

        monitor = stop_loss is not None or profit_target is not None
        entry_fee_total = 0.0
        if monitor:
            for leg in active_legs:
                act = 'buy' if leg['side'] > 0 else 'sell'
                entry_fee_total += sum(charge(day, 'Options', leg['entry'], leg['quantity'], act,
                                              exchange=exchange).values()) if use_upstox_fees else order_fee

        entry_dt = datetime.fromisoformat(entry_stamp)
        cursor = entry_dt
        end_dt = datetime.fromisoformat(f'{day} {exit_time}')
        exit_dt = end_dt
        exit_reason = 'Scheduled time exit'
        missing_monitor = None
        while monitor and cursor < end_dt:
            cursor_str = cursor.strftime('%Y-%m-%d %H:%M')
            marked_net = -entry_fee_total
            for leg in active_legs:
                b = ticks.get(leg['key'], {}).get(cursor_str)
                if not valid_price(b, 3, fill=True):
                    missing_monitor = cursor_str
                    break
                est_exit = float(b[3]) * (1.0 - leg['side'] * slip_bps / 10000.0)
                marked_net += leg['side'] * (est_exit - leg['entry']) * leg['quantity']
                action = 'sell' if leg['side'] > 0 else 'buy'
                marked_net -= sum(charge(day, 'Options', est_exit, leg['quantity'], action,
                                         exchange=exchange).values()) if use_upstox_fees else order_fee
            if missing_monitor:
                break
            stop_hit = stop_loss is not None and marked_net <= -float(stop_loss)
            if stop_hit or (profit_target is not None and marked_net >= float(profit_target)):
                exit_dt = cursor + timedelta(minutes=1)
                exit_reason = 'Stop loss' if stop_hit else 'Profit target'
                break
            cursor += timedelta(minutes=1)
        if missing_monitor:
            unresolved_since = day
            skips.append({'Date': day, 'Status': 'UNKNOWN_EXIT_PATH', 'Expiry': exp,
                          'Reason': f'Missing monitoring close at {missing_monitor}. Stop or target timing unknown.'})
            continue

        # Search for an executable exit; carried last_close values remain marks and are never treated as fills.
        fill_dt = exit_dt
        while fill_dt <= end_dt:
            fill_str = fill_dt.strftime('%Y-%m-%d %H:%M')
            if all(valid_price(
                ticks.get(leg['key'], {}).get(fill_str), 3, fill=True, quantity=leg['quantity']
            ) for leg in active_legs):
                break
            fill_dt += timedelta(minutes=1)
        else:
            # Look for previous marks only when a scheduled or triggered exit failed.
            for leg in active_legs:
                mark_time = end_dt
                while mark_time >= entry_dt:
                    stamp = mark_time.strftime('%Y-%m-%d %H:%M')
                    bar = ticks[leg['key']].get(stamp)
                    if valid_price(bar, 3, fill=True):
                        leg.update(last_close=float(bar[3]), last_close_at=stamp)
                        break
                    mark_time -= timedelta(minutes=1)
            mark_gross = sum(
                leg['side'] * (leg['last_close'] - leg['raw_entry']) * leg['quantity']
                for leg in active_legs
            )
            unresolved_since = day
            skips.append({
                'Date': day,
                'Status': 'UNFILLED_EXIT',
                'Open legs': json.dumps(active_legs, default=str),
                'Reason': f'Position has no executable exit quote by {end_dt:%H:%M}; latest prices are marks only',
                'Expiry': exp,
                'Entry time': entry_time,
                'Exit reason': exit_reason,
                'Last mark times': json.dumps({leg['contract']: leg['last_close_at'] for leg in active_legs}),
                'Unrealised gross': mark_gross,
            })
            continue

        fill_str = fill_dt.strftime('%Y-%m-%d %H:%M')
        gross = slippage = 0.0
        cost_parts = {}
        fills_out = []
        for leg in active_legs:
            xb = ticks.get(leg['key'], {}).get(fill_str)
            if valid_price(xb, 3, fill=True):
                raw_exit = float(xb[3])
            else:
                raise RuntimeError('Exit selection did not produce a volume-qualified fill')
            side = leg['side']
            qty = leg['quantity']
            fill_exit = raw_exit * (1.0 - side * slip_bps / 10000.0)
            gross += side * (raw_exit - leg['raw_entry']) * qty
            slippage += (leg['raw_entry'] + raw_exit) * (slip_bps / 10000.0) * qty
            if use_upstox_fees:
                for px, act in [(leg['entry'], 'buy' if side > 0 else 'sell'), (fill_exit, 'sell' if side > 0 else 'buy')]:
                    for k_fee, v_fee in charge(day, 'Options', px, qty, act, exchange=exchange).items():
                        cost_parts[k_fee] = cost_parts.get(k_fee, 0.0) + v_fee
            fills_out.append({
                'contract': leg['contract'],
                'key': leg['key'],
                'expiry': exp,
                'strike': leg['strike'],
                'option_type': leg['kind'],
                'side': side,
                'entry': leg['entry'],
                'exit': fill_exit,
                'quantity': qty,
                'units_per_leg_ratio': leg['units_per_leg_ratio'],
            })
        charges_total = sum(cost_parts.values()) if use_upstox_fees else 2.0 * len(active_legs) * order_fee
        net_pnl = gross - slippage - charges_total
        premium_val = abs(sum(-leg['side'] * leg['entry'] * leg['quantity'] for leg in active_legs))
        total_cost_val = slippage + charges_total
        trades.append({
            'Date': day,
            'Expiry': exp,
            'Entry time': entry_time,
            'Exit time': fill_dt.strftime('%H:%M'),
            'Exit reason': exit_reason,
            'Spot signal': spot_px,
            'Capital required': cap_req,
            'Margin model': margin_model,
            'Margin assumption status': margin_status,
            'Margin assumption version': MARGIN_ASSUMPTION_VERSION,
            'Premium': premium_val,
            'Gross': gross,
            'Slippage': slippage,
            'Slippage bps': slip_bps,
            'Slippage model': slippage_model,
            'Price evidence': 'Completed candle closes; hypothetical prices, execution unverified',
            'Entry mark available': (datetime.fromisoformat(entry_stamp) + timedelta(minutes=1)).isoformat(),
            'Exit mark available': (fill_dt + timedelta(minutes=1)).isoformat(),
            'Eligible for live promotion': False,
            'Execution assumption version': EXECUTION_ASSUMPTION_VERSION,
            'Charge model version': ('upstox-bse-options-0.0325pct' if exchange == 'BSE' else CHARGE_MODEL_VERSION) if use_upstox_fees else 'per-order-fee-proxy',
            'Charges': charges_total,
            'Cost': total_cost_val,
            'Net': net_pnl,
            'Net / capital %': (net_pnl / cap_req * 100.0) if cap_req > 0 else 0.0,
            'Legs': json.dumps(fills_out),
            **({'Signal evidence': json.dumps(signal_evidence, allow_nan=False)} if signal_evidence else {}),
            **cost_parts,
        })
    results = pd.DataFrame(trades)
    results.attrs['candle_marks_only'] = True
    results.attrs['unresolved_positions'] = sum(row.get('Status') in ('UNFILLED_EXIT', 'UNKNOWN_EXIT_PATH') for row in skips)
    return results, pd.DataFrame(skips)



RISK_METRIC_VERSION = 'daily-capital-return-v2'


def summarize_performance(trades: pd.DataFrame, annualization: float = TRADING_SESSIONS_PER_YEAR) -> dict:
    """Withhold full-path drawdown for hypothetical candle-mark histories."""
    result = _closed_trade_statistics(trades, annualization)
    if trades is not None and (trades.attrs.get('candle_marks_only') or 'Eligible for live promotion' in trades):
        for unit in ('inr', 'pct'):
            key = 'max_drawdown_' + unit
            result['closed_only_drawdown_' + unit] = result[key]
            result[key] = None
        result['unresolved_positions'] = trades.attrs.get('unresolved_positions')
    return result


def _closed_trade_statistics(trades, annualization):
    """Compute descriptive risk ratios on the observed closed daily equity."""
    if not np.isfinite(annualization) or annualization <= 0:
        raise ValueError('annualization must be finite and positive')
    if trades is None or trades.empty or 'Net' not in trades.columns:
        return {
            'trades': 0, 'win_rate_pct': 0.0, 'avg_capital_inr': 0.0, 'total_premium_inr': 0.0,
            'gross_pnl': 0.0, 'slippage': 0.0, 'charges': 0.0, 'net_pnl': 0.0,
            'roi_pct': 0.0, 'max_drawdown_inr': 0.0, 'max_drawdown_pct': 0.0,
            'sharpe': 0.0, 'sortino': 0.0, 'risk_metric_version': RISK_METRIC_VERSION,
        }
    net = pd.to_numeric(trades['Net'], errors='coerce').dropna().to_numpy(dtype=float)
    n = len(net)
    if n == 0:
        return {
            'trades': 0, 'win_rate_pct': 0.0, 'avg_capital_inr': 0.0, 'total_premium_inr': 0.0,
            'gross_pnl': 0.0, 'slippage': 0.0, 'charges': 0.0, 'net_pnl': 0.0,
            'roi_pct': 0.0, 'max_drawdown_inr': 0.0, 'max_drawdown_pct': 0.0,
            'sharpe': 0.0, 'sortino': 0.0, 'risk_metric_version': RISK_METRIC_VERSION,
        }
    cum = np.cumsum(net)
    peaks = np.maximum.accumulate(np.insert(cum, 0, 0.0))[1:]
    dd_inr = peaks - cum
    max_dd_inr = float(np.max(dd_inr)) if len(dd_inr) else 0.0
    cap_series = pd.to_numeric(trades.get('Capital required', pd.Series([0.0])), errors='coerce').dropna()
    avg_cap = float(cap_series.mean()) if len(cap_series) else 0.0
    max_cap = float(cap_series.max()) if len(cap_series) else 0.0
    denom = max_cap + max(0.0, float(np.max(peaks)))
    max_dd_pct = float(max_dd_inr / denom * 100.0) if denom > 0 else 0.0

    if {'Date', 'Capital required'}.issubset(trades.columns):
        dated = trades.assign(Date=pd.to_datetime(trades['Date'], format='mixed').dt.normalize())
        daily = dated.groupby('Date').agg(
            Net=('Net', 'sum'), Capital=('Capital required', 'sum')
        )
        daily['Return'] = daily['Net'] / daily['Capital'].where(daily['Capital'] > 0.0)
        try:
            try:
                from market_calendar import is_trading_day
            except ModuleNotFoundError:
                from .market_calendar import is_trading_day
            sessions = [
                stamp for stamp in pd.date_range(daily.index.min(), daily.index.max(), freq='D')
                if is_trading_day(stamp.date(), include_special=True)
            ]
        except ValueError:
            sessions = list(pd.bdate_range(daily.index.min(), daily.index.max()))
        daily_returns = daily['Return'].reindex(sessions, fill_value=0.0).dropna().to_numpy(dtype=float)
    else:
        daily_returns = np.array([], dtype=float)
    mean_return = float(np.mean(daily_returns)) if daily_returns.size else 0.0
    std_return = float(np.std(daily_returns, ddof=1)) if daily_returns.size > 1 else 0.0
    sharpe = float((mean_return / std_return) * math.sqrt(annualization)) if std_return > 1e-9 else 0.0

    downside = np.minimum(0.0, daily_returns)
    down_dev = float(math.sqrt(np.mean(np.square(downside)))) if downside.size else 0.0
    sortino = float((mean_return / down_dev) * math.sqrt(annualization)) if down_dev > 1e-9 else (sharpe if mean_return > 0 else 0.0)

    net_sum = float(net.sum())
    return {
        'trades': int(n),
        'win_rate_pct': float((net > 0).sum() / n * 100.0),
        'avg_capital_inr': avg_cap,
        'total_premium_inr': float(pd.to_numeric(trades.get('Premium', pd.Series([0.0])), errors='coerce').sum()),
        'gross_pnl': float(pd.to_numeric(trades.get('Gross', pd.Series([0.0])), errors='coerce').sum()),
        'slippage': float(pd.to_numeric(trades.get('Slippage', pd.Series([0.0])), errors='coerce').sum()),
        'charges': float(pd.to_numeric(trades.get('Charges', pd.Series([0.0])), errors='coerce').sum()),
        'net_pnl': net_sum,
        'roi_pct': float(net_sum / avg_cap * 100.0) if avg_cap > 0 else 0.0,
        'max_drawdown_inr': max_dd_inr,
        'max_drawdown_pct': max_dd_pct,
        'sharpe': sharpe,
        'sortino': sortino,
        'risk_metric_version': RISK_METRIC_VERSION,
    }
