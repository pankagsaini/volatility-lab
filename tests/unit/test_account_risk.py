from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import sqlite3

import pytest

from volatility_lab.core.account_risk import assess, initialize


NOW = datetime.fromisoformat('2026-12-02T09:25:00+05:30')


@pytest.fixture
def account(tmp_path):
    path = tmp_path / 'account.sqlite'
    initialize(path, 'pilot', 500_000, 1_000_000)
    return path


def snapshot(now=NOW, **fields):
    return dict({
        'account':'pilot', 'session':str(now.date()), 'week_start':'2026-11-30',
        'source':'broker_reconciliation', 'observed_at':now.isoformat(), 'marks_complete':True,
        'day_opening_equity':10_000_000, 'week_opening_equity':10_000_000,
        'liquidation_equity_before_costs':10_000_000, 'unbooked_costs':0,
        'day_net_funding':0, 'week_net_funding':0, 'free_liquid_funds':500_000,
        'open_baskets':0, 'working_orders':0,
    }, **fields)


def basket(symbol='NIFTY', **fields):
    return dict({
        'basket_id':symbol + '-shadow', 'symbol':symbol, 'session':'2026-12-02',
        'expiry_or_event_session':False, 'intraday':True, 'hedge_first_verified':True, 'lots':1,
        'broker_margin_at':NOW.isoformat(), 'peak_incremental_margin':250_000, 'debit':150_000,
        'stressed_loss_with_costs':20_000, 'exit_and_entry_costs':200,
        'legs':[{'instrument_key':symbol + kind, 'symbol':symbol, 'expiry':'2026-12-08',
                 'right':kind, 'strike_paise':2_500_000, 'side':'buy', 'quantity':65, 'listed_lot':65, 'ratio':1, 'bid':100, 'ask':102,
                 'quote_at':NOW.isoformat(), 'bid_size':65, 'ask_size':65} for kind in ('CE','PE')],
    }, **fields)


@pytest.mark.parametrize('fields', [{'open_baskets':1}, {'working_orders':1}, {'free_liquid_funds':312499},
                                    {'marks_complete':False}, {'session':'2026-12-01'}])
def test_missing_capacity_or_reconciliation_blocks(account, fields):
    assert assess(account, snapshot(**fields), basket(), now=NOW).startswith('BLOCKED')


@pytest.mark.parametrize('fields', [{'hedge_first_verified':False}, {'lots':2}, {'lots':True}, {'lots':1.0}, {'stressed_loss_with_costs':25001},
                                    {'expiry_or_event_session':True}, {'intraday':False}])
def test_loss_and_construction_risk(account, fields):
    assert assess(account, snapshot(), basket(**fields), now=NOW).startswith('BLOCKED')


def test_earlier_latched_weekly_loss_survives_daily_recovery(account):
    hit = snapshot(week_opening_equity=11_000_000)
    assert assess(account, hit, now=NOW).startswith('EXIT_ONLY')
    tomorrow = NOW + timedelta(days=1)
    recovered = snapshot(tomorrow, week_opening_equity=11_000_000, liquidation_equity_before_costs=11_000_000)
    assert assess(account, recovered, now=tomorrow).startswith('EXIT_ONLY')


def test_fees_latch_day_and_deposits_do_not_mask_it(account):
    hit = snapshot(liquidation_equity_before_costs=10_950_100, day_net_funding=1_000_000,
                   week_net_funding=1_000_000, unbooked_costs=100)
    assert assess(account, hit, now=NOW).startswith('EXIT_ONLY')
    assert assess(account, snapshot(), basket(), now=NOW).startswith('EXIT_ONLY')


def test_missing_state_and_reinitialization(account):
    with pytest.raises(FileExistsError):
        initialize(account,'pilot',1,1)
    with pytest.raises(sqlite3.OperationalError):
        assess(account.with_name('missing.sqlite'),snapshot(),basket(),now=NOW)


def test_remaining_limit_and_asynchronous_or_future_legs(account):
    near_limit = snapshot(liquidation_equity_before_costs=9_965_000)
    assert 'remaining' in assess(account, near_limit, basket(), now=NOW)
    for delta in (-3, 1):
        proposal = basket()
        proposal['legs'][0]['quote_at'] = (NOW + timedelta(seconds=delta)).isoformat()
        assert assess(account, snapshot(), proposal, now=NOW).startswith('BLOCKED')


def test_concurrent_indices_get_only_one_shadow_reservation(account):
    def reserve(symbol):
        return assess(account, snapshot(), basket(symbol), now=NOW, reserve=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(reserve, ('NIFTY', 'BANKNIFTY')))
    assert sum(x == 'SHADOW_ONLY' for x in outcomes) == 1
    assert sum(x.startswith('BLOCKED') for x in outcomes) == 1


def test_credit_spread_must_fund_buys_before_receiving_short_premium(account):
    proposal = basket(peak_incremental_margin=100, debit=0)
    proposal['legs'][1].update(right='CE', side='sell', strike_paise=2_499_900, bid=104, ask=105)
    # The hedge costs 65 x 102 paise. Its buffered cash floor is 8287.5 paise.
    assert 'insufficient buffered' in assess(account, snapshot(free_liquid_funds=8287), proposal, now=NOW, reserve=True)
    assert assess(account, snapshot(free_liquid_funds=8288), proposal, now=NOW, reserve=True) == 'SHADOW_ONLY'


@pytest.mark.parametrize('expiry', ['unknown', '2026-02-30', '20261208', '2026-12-06', '2026-12-02'])
def test_invalid_expiry_blocks_shadow_reservation(account, expiry):
    proposal = basket()
    for leg in proposal['legs']:
        leg['expiry'] = expiry
    assert 'contract identity' in assess(account, snapshot(), proposal, now=NOW, reserve=True)


@pytest.mark.parametrize('minute,expected', [(14, 'SHADOW_ONLY'), (15, 'BLOCKED'), (20, 'BLOCKED')])
def test_exit_deadline_precedes_exchange_close(account, minute, expected):
    now = NOW.replace(hour=15, minute=minute)
    proposal = basket(broker_margin_at=now.isoformat())
    for leg in proposal['legs']:
        leg['quote_at'] = now.isoformat()
    assert assess(account, snapshot(now), proposal, now=now, reserve=True).startswith(expected)


def test_naked_or_undercosted_baskets_cannot_reserve(account):
    naked = basket()
    naked['legs'][0]['side'] = 'sell'
    assert 'unhedged' in assess(account, snapshot(), naked, now=NOW)
    assert 'understates' in assess(account, snapshot(), basket(stressed_loss_with_costs=100), now=NOW)
