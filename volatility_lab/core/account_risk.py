"""Account-wide shadow risk gate. Money is integer paise. No order routing."""
import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3

from volatility_lab.core.market_calendar import IST, intraday_exit_deadline, session_window


def amount(row, name, minimum=None):
    value = row[name]
    if type(value) is not int or (minimum is not None and value < minimum):
        raise ValueError(f"Invalid {name}")
    return value


def initialize(path, account, daily_cap, weekly_cap):
    """Explicit provisioning prevents a lost checkpoint from silently clearing a lock."""
    if not account or min(daily_cap, weekly_cap) <= 0:
        raise ValueError("Account and positive rupee-loss caps in paise are required")
    with path.open('xb'):
        pass
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE account(id TEXT PRIMARY KEY, daily_cap INTEGER, weekly_cap INTEGER);
            CREATE TABLE periods(period TEXT PRIMARY KEY, opening INTEGER NOT NULL, locked INTEGER NOT NULL);
            CREATE TABLE entries(day TEXT PRIMARY KEY, basket TEXT NOT NULL);
            CREATE TABLE last_seen(account TEXT PRIMARY KEY, observed TEXT NOT NULL);
        """)
        db.execute("INSERT INTO account VALUES(?,?,?)", (account, daily_cap, weekly_cap))


def observed(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Broker event requires an explicit timezone")
    return stamp.astimezone(IST)


def assess(path, snapshot, proposal=None, *, now, reserve=False):
    """Persist breaches even on monitor-only calls. Reservation is for one shadow basket."""
    if now.tzinfo is None:
        raise ValueError("Risk check requires an aware decision time")
    now = now.astimezone(IST)
    day = now.date()
    monday = day - timedelta(days=day.weekday())
    stamp = observed(snapshot['observed_at'])
    if not (0 <= (now - stamp).total_seconds() <= 5 and stamp.date() == day):
        return 'BLOCKED: stale or future account observation'
    if (snapshot.get('session') != day.isoformat() or snapshot.get('week_start') != monday.isoformat()
            or snapshot.get('source') != 'broker_reconciliation' or snapshot.get('marks_complete') is not True):
        return 'BLOCKED: incomplete or wrong-period broker reconciliation'
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        owner, daily_cap, weekly_cap = db.execute('SELECT * FROM account').fetchone()
        if owner != snapshot['account']:
            return 'BLOCKED: account mismatch'
        last = db.execute('SELECT observed FROM last_seen WHERE account=?', (owner,)).fetchone()
        if last and observed(last[0]) > stamp:
            return 'BLOCKED: out-of-order account observation'
        equity = amount(snapshot, 'liquidation_equity_before_costs') - amount(snapshot, 'unbooked_costs', 0)
        locked = False
        periods = [('day', day, 200, daily_cap), ('week', monday, 100, weekly_cap)]
        baselines = []
        for label, start, divisor, cap in periods:
            key = label + '/' + start.isoformat()
            opening = amount(snapshot, label + '_opening_equity', 1)
            flow = amount(snapshot, label + '_net_funding')
            prior = db.execute('SELECT opening, locked FROM periods WHERE period=?', (key,)).fetchone()
            if prior and prior[0] != opening:
                return 'BLOCKED: opening equity changed'
            loss = opening + flow - equity
            hit = bool(prior and prior[1]) or loss * divisor >= opening or loss >= cap
            baselines.append((key, opening, int(hit)))
            locked |= hit
        db.executemany('INSERT OR REPLACE INTO periods VALUES(?,?,?)', baselines)
        db.execute('INSERT OR REPLACE INTO last_seen VALUES(?,?)', (owner, stamp.isoformat()))
        if locked:
            return 'EXIT_ONLY: daily or weekly loss limit reached'
        if proposal is None:
            return 'MONITOR_ONLY'
        return check_basket(db, snapshot, proposal, now, reserve)


def check_basket(db, snapshot, proposal, now, reserve):
    day = now.date().isoformat()
    session = session_window(now.date())
    if not session or not session[0] <= now < session[1]:
        return 'BLOCKED: outside exchange session'
    if now >= intraday_exit_deadline(session):
        return 'BLOCKED: intraday exit deadline reached'
    if (amount(snapshot, 'open_baskets', 0) or amount(snapshot, 'working_orders', 0)
            or db.execute('SELECT basket FROM entries WHERE day=?', (day,)).fetchone()):
        return 'BLOCKED: existing exposure, working order or daily entry reservation'
    if (proposal.get('symbol') not in ('NIFTY', 'BANKNIFTY') or proposal.get('session') != day
            or proposal.get('expiry_or_event_session') is not False or proposal.get('intraday') is not True
            or proposal.get('hedge_first_verified') is not True
            or type(proposal.get('lots')) is not int or proposal['lots'] != 1):
        return 'BLOCKED: outside one-lot pilot rules'
    if not 0 <= (now - observed(proposal['broker_margin_at'])).total_seconds() <= 5:
        return 'BLOCKED: stale margin or contract evidence'
    required = max(amount(proposal, 'peak_incremental_margin', 0), amount(proposal, 'debit', 0))
    loss = amount(proposal, 'stressed_loss_with_costs', 1)
    if not required:
        return 'BLOCKED: missing margin or debit requirement'
    if 400 * loss > snapshot['day_opening_equity']:
        return 'BLOCKED: one lot exceeds stressed basket loss budget'
    # Remaining headroom includes losses and funding already observed this period.
    equity = snapshot['liquidation_equity_before_costs'] - snapshot['unbooked_costs']
    daily_cap, weekly_cap = db.execute('SELECT daily_cap, weekly_cap FROM account').fetchone()
    for label, divisor, cap in [('day', 200, daily_cap), ('week', 100, weekly_cap)]:
        opening = snapshot[label + '_opening_equity']
        after_loss = opening + snapshot[label + '_net_funding'] - equity + loss
        if after_loss * divisor >= opening or after_loss >= cap:
            return 'BLOCKED: stressed loss reaches remaining account limit'
    legs = proposal['legs']
    times = []
    seen = set()
    for leg in legs:
        key = leg['instrument_key']
        try:
            expiry = date.fromisoformat(leg['expiry'])
            valid_expiry = expiry.isoformat() == leg['expiry'] and expiry > now.date() and session_window(expiry)
        except (KeyError, ValueError, TypeError):
            valid_expiry = False
        if not valid_expiry or not key or key in seen or leg.get('symbol') != proposal['symbol']:
            return 'BLOCKED: contract identity'
        seen.add(key)
        lot = amount(leg, 'listed_lot', 1)
        needed = lot * amount(leg, 'ratio', 1)
        if (leg.get('side') not in ('buy', 'sell') or amount(leg, 'quantity', 1) != needed
                or amount(leg, 'bid', 1) > amount(leg, 'ask', 1)
                or min(amount(leg, 'bid_size', 0), amount(leg, 'ask_size', 0)) < needed):
            return 'BLOCKED: insufficient executable basket'
        times.append(observed(leg['quote_at']))
    if (not times or min(times) < now - timedelta(seconds=5) or max(times) > now
            or (max(times) - min(times)).total_seconds() > 2):
        return 'BLOCKED: stale or asynchronous basket'
    rights = {leg['right'] for leg in legs}
    if (not rights <= {'CE', 'PE'} or len({leg['expiry'] for leg in legs}) != 1
            or len({leg['listed_lot'] for leg in legs}) != 1):
        return 'BLOCKED: basket contract mismatch'
    signed = [leg['quantity'] * (1 if leg['side'] == 'buy' else -1) for leg in legs]
    for right in rights:
        if sum(q for q, leg in zip(signed, legs) if leg['right'] == right) < 0:
            return 'BLOCKED: unhedged short quantity'
    strikes = [amount(leg, 'strike_paise', 1) for leg in legs]
    hedge_debit = sum(q * leg['ask'] for q, leg in zip(signed, legs) if q > 0)
    if 4 * amount(snapshot, 'free_liquid_funds', 0) < 5 * max(required, hedge_debit):
        return 'BLOCKED: insufficient buffered funds for hedge-first execution'
    debit = hedge_debit + sum(q * leg['bid'] for q, leg in zip(signed, legs) if q < 0)
    worst = 0
    for settlement in [0, *strikes]:
        payout = sum(q * max(0, (settlement - strike) * (1 if leg['right'] == 'CE' else -1))
                     for leg, q, strike in zip(legs, signed, strikes))
        worst = max(worst, debit - payout)
    if loss < worst + amount(proposal, 'exit_and_entry_costs', 1) or proposal['debit'] < max(0, debit):
        return 'BLOCKED: broker stress or quoted debit understates the basket risk'
    if reserve:
        if not proposal.get('basket_id'):
            raise ValueError('A shadow reservation requires a basket identifier')
        db.execute('INSERT INTO entries VALUES(?,?)', (day, proposal['basket_id']))
    return 'SHADOW_ONLY'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init')
    init.add_argument('account')
    init.add_argument('daily_cap_paise', type=int)
    init.add_argument('weekly_cap_paise', type=int)
    check = commands.add_parser('check')
    check.add_argument('snapshot', type=Path)
    check.add_argument('--proposal', type=Path)
    check.add_argument('--reserve-shadow', action='store_true')
    args = parser.parse_args()
    if args.command == 'init':
        initialize(args.state, args.account, args.daily_cap_paise, args.weekly_cap_paise)
        return
    result = assess(args.state, json.loads(args.snapshot.read_bytes()),
                    json.loads(args.proposal.read_bytes()) if args.proposal else None,
                    now=datetime.now(IST), reserve=args.reserve_shadow)
    print(result)
    if result.startswith(('BLOCKED', 'EXIT_ONLY')):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
