"""Fetch official model inputs for the website; never fabricate fallback inputs.

Default: write pricing-inputs.json under docs/.
--output: write only to a deployment artifact directory or another explicit path.
--retain --output FILE: recover a verified dated publication after an official-source outage.
"""
import argparse
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from volatility_lab.pricing.pricing_policy import number, recorded_inputs, timestamp
from volatility_lab.pricing.pricing_sources import fetch_official_inputs
from volatility_lab.storage.collector_support import atomic_json
from scripts.public_artifact import fetch_json


def checked_source_time(row):
    if (not isinstance(row, dict) or not isinstance(row.get('checked_at'), str)
            or not isinstance(row.get('sha256'), str) or not re.fullmatch(r'[a-f0-9]{64}', row['sha256'])):
        raise ValueError('Incomplete original source evidence for pricing inputs')
    checked = timestamp(row['checked_at'])
    if checked is None:
        raise ValueError('Invalid source check time')
    return checked


def rate_check_time(rate):
    checked = checked_source_time(rate)
    y = number(rate.get('yield_percent'))
    model = rate.get('model_rate')
    if (rate.get('source') != 'https://www.rbi.org.in/' or y is None or not 0 < y < 30
            or type(model) not in (int, float) or not math.isclose(model, math.log1p(y / 100 * 91 / 365) * 365 / 91)):
        raise ValueError('Invalid RBI 91-day T-bill rate receipt')
    return checked


def source_dates(bundle, now):
    """Verify the original checks, even when the browser's allowed age has elapsed."""
    symbols = ('NIFTY', 'BANKNIFTY')
    if (not isinstance(bundle, dict) or type(bundle.get('schema')) is not int or bundle['schema'] != 1
            or not isinstance(bundle.get('dividends'), dict) or set(bundle['dividends']) != set(symbols)):
        raise ValueError('Unknown pricing inputs publication')
    checked = timestamp(bundle.get('checked_at'))
    if checked is None or checked > now:
        raise ValueError('Invalid publication check time')
    rate = bundle.get('rate')
    if rate_check_time(rate) != checked:
        raise ValueError('Rate check time differs from the publication')
    dates = []
    for symbol in symbols:
        div = bundle['dividends'][symbol]
        if checked_source_time(div) != checked:
            raise ValueError('Dividend check time differs from the publication')
        r, q = recorded_inputs({'rate_source': rate, 'dividend_source': div}, symbol, checked)
        percent = number(div.get('yield_percent'))
        if (r is None or q is None
                or percent is None or not math.isclose(q, percent / 100)):
            raise ValueError('Published model inputs disagree with the dated RBI or NSE source')
        dates.append(date.fromisoformat(div['as_of']))
    return checked, dates


def retain(output):
    now = datetime.now(timezone.utc)
    published = fetch_json('pricing-inputs.json', 64 * 1024)
    checked, dates = source_dates(published, now)
    selected = published
    if output.exists():
        try:
            checkout = json.loads(output.read_bytes())
            checkout_checked, checkout_dates = source_dates(checkout, now)
        except (KeyError, TypeError, ValueError):
            pass
        else:
            if checkout_checked > checked and all(a >= b for a, b in zip(checkout_dates, dates)):
                selected = checkout
    atomic_json(output, selected)
    print(f"Retained verified RBI and NSE inputs originally checked at {selected['checked_at']}.")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--retain', action='store_true')
    parser.add_argument('--update-python-cache', action='store_true')
    args = parser.parse_args()
    if args.retain:
        if not args.output or args.update_python_cache:
            parser.error('--retain requires --output and applies only to the website artifact')
        retain(args.output)
        sys.exit(0)
    inputs = fetch_official_inputs()
    atomic_json(args.output or ROOT / 'docs/pricing-inputs.json', inputs)
    if args.update_python_cache:
        from volatility_lab.runtime.settings import data_dir
        atomic_json(data_dir() / 'risk_free_rate.json', inputs['rate'])
        atomic_json(data_dir() / 'dividend_yields.json', inputs['dividends'])
    print(json.dumps({'rate_yield_percent':inputs['rate']['yield_percent'],
        'continuous_rate_percent':100*inputs['rate']['model_rate'],
        'dividends':{k:{'yield_percent':v['yield_percent'],'as_of':v['as_of']} for k,v in inputs['dividends'].items()}}))
