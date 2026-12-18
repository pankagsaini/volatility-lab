"""Dated statutory and broker transaction charge schedules for NSE and BSE F&O."""
from volatility_lab.runtime.settings import data_dir as runtime_data_dir
from volatility_lab import PACKAGE_ROOT
from datetime import date, datetime, timezone
from pathlib import Path
from math import isfinite
from numbers import Real
import json
from volatility_lab.storage.unified_history import LIVE_SPEC

ROOT = PACKAGE_ROOT
STORE = runtime_data_dir() / 'charges' / 'upstox'

# Dated against the NSE transaction-charge circular effective 2026-03-01 and
# the STT change effective 2026-04-01.  Keep the version alongside reports so
# historical simulations retain their original cost convention.
CHARGE_MODEL_VERSION = 'upstox-nse-2026-12-v5'

# NSE/FA/73061, effective 1 March 2026. Upstox publishes bundled exchange
# totals of ₹183/₹3553 per crore including the ₹0.01/crore IPFT.
REGIMES = [
    (date(2026, 4, 1), {'fut_stt': 0.0005, 'opt_stt': 0.0015, 'fut_exch': 0.000018299, 'opt_exch': 0.000355299, 'fut_stamp': 0.00002, 'opt_stamp': 0.00003, 'sebi': 0.000001, 'ipft_fut': 0.000000001, 'ipft_opt': 0.000000001, 'stt_opt_sell': 0.0015, 'stt_fut_sell': 0.0005, 'exch_opt': 0.000355299, 'exch_fut': 0.000018299, 'ipft': 0.000000001}),
    (date(2026, 3, 1), {'fut_stt': 0.0002, 'opt_stt': 0.001,  'fut_exch': 0.000018299, 'opt_exch': 0.000355299, 'fut_stamp': 0.00002, 'opt_stamp': 0.00003, 'sebi': 0.000001, 'ipft_fut': 0.000000001, 'ipft_opt': 0.000000001, 'stt_opt_sell': 0.0010, 'stt_fut_sell': 0.0002, 'exch_opt': 0.000355299, 'exch_fut': 0.000018299, 'ipft': 0.000000001}),
    (date(2024, 10, 1), {'fut_stt': 0.0002, 'opt_stt': 0.001,  'fut_exch': 0.0000173, 'opt_exch': 0.0003503, 'fut_stamp': 0.00002, 'opt_stamp': 0.00003, 'sebi': 0.000001, 'ipft_fut': 0.000001, 'ipft_opt': 0.000005, 'stt_opt_sell': 0.0010, 'stt_fut_sell': 0.0002, 'exch_opt': 0.0003503, 'exch_fut': 0.0000173, 'ipft': 0.000005}),
    (date(2023, 4, 1), {'fut_stt': 0.000125, 'opt_stt': 0.000625, 'fut_exch': 0.0000188, 'opt_exch': 0.000495, 'fut_stamp': 0.00002, 'opt_stamp': 0.00003, 'sebi': 0.000001, 'ipft_fut': 0.000001, 'ipft_opt': 0.000005, 'stt_opt_sell': 0.000625, 'stt_fut_sell': 0.000125, 'exch_opt': 0.000495, 'exch_fut': 0.000019, 'ipft': 0.000005}),
    (date(1970, 1, 1), {'fut_stt': 0.0001, 'opt_stt': 0.0005, 'fut_exch': 0.0000188, 'opt_exch': 0.000495, 'fut_stamp': 0.00002, 'opt_stamp': 0.00003, 'sebi': 0.000001, 'ipft_fut': 0.000001, 'ipft_opt': 0.000005, 'stt_opt_sell': 0.0005, 'stt_fut_sell': 0.0001, 'exch_opt': 0.000495, 'exch_fut': 0.000019, 'ipft': 0.000005}),
]


def exchange_for_symbol(symbol):
    return LIVE_SPEC[symbol][2].split('_', 1)[0]


def rates(day=None, *, exchange="NSE"):
    if exchange == "BSE":
        if not day or str(day)[:10] < "2024-10-01":
            raise ValueError("No verified BSE archive fee schedule for this date")
        # Upstox's published BSE options charge including IPFT is 0.0325% of premium.
        nse = rates(day)
        # Upstox's Equity Futures schedule lists BSE turnover charges as nil.
        return {**nse, "opt_exch": .000325, "exch_opt": .000325, "ipft_opt": 0.0,
                "fut_exch": 0.0, "exch_fut": 0.0, "ipft_fut": 0.0, "ipft": 0.0}
    if exchange != "NSE":
        raise ValueError("Unknown exchange")
    if not day:
        return REGIMES[0][1]
    d = date.fromisoformat(str(day)[:10])
    for start, table in REGIMES:
        if d >= start:
            return table
    return REGIMES[-1][1]


def charge(day, segment, arg3, arg4, arg5='buy', brokerage=20.0, *, exchange="NSE"):
    """Compute statutory + broker charges.
    Supports both:
      - charge(day, segment, price, quantity, action, brokerage=20.0) -> dict
      - charge(day, segment, side_int, price, quantity, brokerage=20.0) -> dict
    """
    try:
        if isinstance(day, datetime):
            trade_date = day.date()
        else:
            trade_date = date.fromisoformat(str(day))
    except ValueError as error:
        raise ValueError("A dated transaction is required") from error
    if trade_date < date(2021, 1, 1):
        raise ValueError("Outside reviewed transaction history")
    product = str(segment).strip().lower()
    if product not in {"opt", "option", "options", "fut", "future", "futures"}:
        raise ValueError("Unknown derivatives product")
    is_opt = product.startswith("opt")
    r = rates(trade_date, exchange=exchange)
    if isinstance(arg5, Real) and not isinstance(arg5, bool):
        if isinstance(arg3, bool) or not isinstance(arg3, Real) or arg3 not in (-1, 1):
            raise ValueError("Expected numeric position side -1 or 1")
        action = "buy" if arg3 == 1 else "sell"
        price, quantity = arg4, arg5
    else:
        side = str(arg5).strip().lower()
        action = {"buy": "buy", "long": "buy", "1": "buy", "sell": "sell",
                  "short": "sell", "-1": "sell", "exercise": "exercise"}.get(side)
        if action is None:
            raise ValueError("Unknown transaction side")
        price, quantity = arg3, arg4
    if any(isinstance(v, bool) or not isinstance(v, Real) or not isfinite(v)
           for v in (price, quantity, brokerage)):
        raise ValueError("Expected finite transaction inputs")
    price, quantity = float(price), float(quantity)
    if quantity <= 0 or not quantity.is_integer() or brokerage < 0 or not isfinite(price * quantity):
        raise ValueError("Invalid quantity, brokerage or turnover")
    if action == 'exercise':
        if not is_opt:
            raise ValueError("Exercise STT applies to options only")
        # Official intrinsic settlement has no exchange-side buy/sell execution.
        return dict(Brokerage=0.0, STT=exercise_stt(day, price, quantity), Exchange=0.0,
                    IPFT=0.0, SEBI=0.0, GST=0.0, **{'Stamp duty': 0.0})

    if price <= 0:
        raise ValueError("Execution price must be positive")
    turnover = price * quantity
    order_brokerage = float(brokerage)
    if not is_opt:
        order_brokerage = min(order_brokerage, turnover * 0.0005)
    is_sell = (action == 'sell')
    stt = turnover * (r['opt_stt'] if is_opt else r['fut_stt']) if is_sell else 0.0
    exch = turnover * (r['opt_exch'] if is_opt else r['fut_exch'])
    sebi = turnover * r['sebi']
    ipft = turnover * (r['ipft_opt'] if is_opt else r['ipft_fut'])
    stamp = turnover * (r['opt_stamp'] if is_opt else r['fut_stamp']) if not is_sell else 0.0
    # Upstox lists GST on brokerage, transaction and IPFT charges; SEBI turnover fees
    # are a separate statutory line item and are excluded from that published base.
    gst = 0.18 * (order_brokerage + exch + ipft)
    return {
        'Brokerage': order_brokerage,
        'STT': stt,
        'Exchange': exch,
        'IPFT': ipft,
        'SEBI': sebi,
        'GST': gst,
        'Stamp duty': stamp,
    }


def exercise_stt(expiry_day, intrinsic, long_quantity):
    """Purchaser STT on intrinsic cash settlement for the reviewed 2021+ option archive."""
    day = date.fromisoformat(str(expiry_day)[:10])
    if (day < date(2021, 1, 1)
            or any(isinstance(v, bool) or not isinstance(v, Real) or not isfinite(v) or v < 0
                   for v in (intrinsic, long_quantity)) or not float(long_quantity).is_integer()
            or not isfinite(intrinsic * long_quantity)):
        raise ValueError("Invalid exercise date, intrinsic value or long quantity")
    return round(intrinsic * long_quantity * (0.0015 if day >= date(2026, 4, 1) else 0.00125), 2)


def current():
    path = STORE / 'current.json'
    if path.exists():
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            pass
    return {'provider': 'Upstox', 'status': 'verified_static_regimes', 'rates': rates()}


def status():
    path = STORE / 'check_status.json'
    if path.exists():
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            pass
    return {'status': 'verified_static_regimes', 'checked_at': datetime.now(timezone.utc).isoformat()}


def refresh():
    """Return deterministic dated statutory regime status without blocking on external HTTP scrapes."""
    return status()
