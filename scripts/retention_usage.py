"""Read a completed UTC day's Cloudflare adaptive analytics without exposing responses."""

from datetime import UTC, date, datetime, timedelta
from math import isfinite

# Compare observed requests (excluding subrequests) and rows with 80% of daily budgets.
_READS = 5_000_000
_WRITES = 100_000
_REQUESTS = 100_000
_D1 = """query($acct: string!, $start: Time!, $end: Time!) {
  viewer { accounts(filter:{accountTag:$acct}) {
    d1AnalyticsAdaptiveGroups(limit:2, filter:{datetime_geq:$start, datetime_lt:$end}) {
      dimensions { date } sum { rowsRead rowsWritten }
    }
  } }
}"""
_SCRIPT_LIMIT = 200
_WORKERS = """query($acct: string!, $start: Time!, $end: Time!, $open: Time!, $close: Time!) {
  viewer { accounts(filter:{accountTag:$acct}) {
    workersInvocationsAdaptive(limit:200, filter:{datetime_geq:$start, datetime_lt:$end}) {
      dimensions { date scriptName } sum { requests errors } quantiles { cpuTimeP99 }
    }
    cleanup: workersInvocationsAdaptive(limit:200, filter:{datetime_geq:$open, datetime_lt:$close}) {
      dimensions { date scriptName } sum { requests errors } quantiles { cpuTimeP99 }
    }
  } }
}"""


# A single dated split reuses the existing Workers analytics request.
# Start at the beginning of the deployment minute, including its first 17 seconds.
CHANGE_DAY = "2026-12-29"
CHANGE_TIME = CHANGE_DAY + "T14:55:00Z"
_SPLIT = """
    previous: workersInvocationsAdaptive(limit:200, filter:{datetime_geq:$start, datetime_lt:$change}) {
      dimensions { date scriptName } sum { requests errors }
    }
    released: workersInvocationsAdaptive(limit:200, filter:{datetime_geq:$change, datetime_lt:$end}) {
      dimensions { date scriptName } sum { requests errors } quantiles { cpuTimeP99 }
    }
"""
_CHANGE_WORKERS = _WORKERS.replace("$open: Time!", "$change: Time!, $open: Time!").replace(
    "    cleanup:", _SPLIT + "    cleanup:")


def _account(query, document, variables):
    try:
        response = query(document, dict(variables))
        if response.get("errors") not in (None, []):
            return {}
        accounts = response["data"]["viewer"]["accounts"]
        if not isinstance(accounts, list) or len(accounts) != 1:
            return {}
        return accounts[0]
    except Exception:
        # Callback failures, denied analytics and malformed results contain private details.
        return {}


def _rows(account, field, day, limit):
    try:
        rows = account[field]
        # Hitting the limit may mean a partial page. Never add a pagination request.
        if not isinstance(rows, list) or not 0 < len(rows) < limit:
            return []
        if all(row["dimensions"]["date"] == day for row in rows):
            return rows
    except Exception:
        pass
    return []


def _metric(row, name, *, cpu=False):
    group = row.get("quantiles" if cpu else "sum")
    value = group.get(name) if isinstance(group, dict) else None
    if type(value) not in (int, float) or not 0 <= value <= 2**53 - 1 or not isfinite(value):
        return None
    if cpu:
        return value
    return int(value) if value == int(value) else None


def _warning(value, budget):
    return None if value is None else value * 5 >= budget * 4


def _workers(account, field, day):
    scripts = {}
    for row in _rows(account, field, day, _SCRIPT_LIMIT):
        name = row["dimensions"].get("scriptName")
        if not isinstance(name, str) or not name.strip() or name in scripts:
            scripts.clear()
            break
        scripts[name] = row
    requests = [_metric(row, "requests") for row in scripts.values()]
    metrics = {"workerRequests": sum(requests) if requests and None not in requests else None}
    for label, name in (("retention", "vl-eod-retention"), ("continuity", "vl-d1-continuity")):
        row = scripts.get(name, {})
        metrics[label + "Requests"] = _metric(row, "requests")
        metrics[label + "Errors"] = _metric(row, "errors")
        metrics[label + "CpuP99Us"] = _metric(row, "cpuTimeP99", cpu=True)
    return metrics


def usage(query, day: str) -> dict:
    """Make two independent, read-only requests. The caller injects the account ID."""
    if not isinstance(day, str):
        raise ValueError("Expected a complete UTC date")
    start = date.fromisoformat(day)
    if start.isoformat() != day or start >= datetime.now(UTC).date():
        raise ValueError("Expected a complete UTC date")
    window = {"start": day + "T00:00:00Z", "end": (start + timedelta(days=1)).isoformat() + "T00:00:00Z"}
    d1 = _rows(_account(query, _D1, window), "d1AnalyticsAdaptiveGroups", day, 2)
    # Both intervals share the same request. A daily p99 can hide a slower readback window.
    interval = {"open": day + "T19:00:00Z", "close": day + "T23:00:00Z"}
    variables = {**window, **interval}
    if day == CHANGE_DAY:
        variables["change"] = CHANGE_TIME
    workers = _account(query, _CHANGE_WORKERS if day == CHANGE_DAY else _WORKERS, variables)
    metrics = {
        "d1RowsRead": _metric(d1[0], "rowsRead") if d1 else None,
        "d1RowsWritten": _metric(d1[0], "rowsWritten") if d1 else None,
        **_workers(workers, "workersInvocationsAdaptive", day),
    }
    cleanup = _workers(workers, "cleanup", day)
    values = [*metrics.values(), *cleanup.values()]
    count = sum(value is not None for value in values)
    status = "available" if count == len(values) else "partial" if count else "unavailable"
    if day == CHANGE_DAY:
        previous = _workers(workers, "previous", day)
        metrics["releaseReview"] = {
            "change": CHANGE_TIME,
            "before": {k: previous[k] for k in ("workerRequests", "continuityRequests", "continuityErrors")},
            "after": _workers(workers, "released", day),
        }
    return {
        "day": day,
        "status": status,
        **metrics,
        "cleanup": {**interval, **cleanup},
        "d1ReadWarning": _warning(metrics["d1RowsRead"], _READS),
        "d1WriteWarning": _warning(metrics["d1RowsWritten"], _WRITES),
        "workerWarning": _warning(metrics["workerRequests"], _REQUESTS),
    }
