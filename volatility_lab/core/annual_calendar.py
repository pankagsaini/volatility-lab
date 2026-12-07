"""Validation shared by the scheduled exchange reader and the calendar consumer."""
from datetime import date

BASE_YEAR = 2026


def validate_year(year, record):
    closed = [date.fromisoformat(d) for d in record['closed']]
    special = date.fromisoformat(record['muhurat'])
    if (special.year != year or special.month not in (10, 11)
            or closed != sorted(set(closed)) or not 10 <= len(closed) <= 30
            or any(d.year != year or d.weekday() >= 5 for d in closed)):
        raise ValueError(f'Invalid annual calendar for {year}')
    fixed = [date(year, m, d) for m, d in [(1, 26), (8, 15), (10, 2), (12, 25)]]
    if any(d.weekday() < 5 and d not in closed for d in [*fixed, special]):
        raise ValueError(f'Incomplete annual calendar for {year}')
    return closed, special


def validate_calendar(data):
    if data['schema'] != 1 or not isinstance(data['years'], dict):
        raise ValueError('Invalid exchange calendar schema')
    for year, key in enumerate(sorted(data['years']), BASE_YEAR + 1):
        if key != str(year):
            raise ValueError('Missing or out-of-order calendar year')
        validate_year(year, data['years'][key])
    return data['years']
