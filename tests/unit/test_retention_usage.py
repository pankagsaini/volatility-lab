"""Exercise the analytics callback offline, including malformed and denied reports."""

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from scripts.retention_usage import usage

DAY = "2024-02-29"
D1 = "d1AnalyticsAdaptiveGroups"
WORKERS = "workersInvocationsAdaptive"


def result(field, rows):
    return {"data": {"viewer": {"accounts": [{field: rows, "cleanup": rows}]}}}


def d1(read=269_820, written=29_855):
    return result(D1, [{"dimensions": {"date": DAY}, "sum": {"rowsRead": read, "rowsWritten": written}}])


def worker(name, requests=1, errors=0, cpu=4323):
    return {
        "dimensions": {"date": DAY, "scriptName": name},
        "sum": {"errors": errors, "requests": requests, "subrequests": 9999},
        "quantiles": {"cpuTimeP99": cpu},
    }


def workers(other=42_493):
    return result(
        WORKERS,
        [
            worker("vl-eod-retention", 239, 0, 4123.5),
            worker("vl-d1-continuity", 6257, 796),
            worker("private-other", other),
        ],
    )


def test_exact_utc_window_and_allowlisted_counters():
    query = Mock(side_effect=[d1(), workers()])
    assert usage(query, DAY) == {
        "day": DAY,
        "status": "available",
        "d1RowsRead": 269_820,
        "d1RowsWritten": 29_855,
        "workerRequests": 48_989,
        "retentionRequests": 239,
        "retentionErrors": 0,
        "retentionCpuP99Us": 4123.5,
        "continuityRequests": 6257,
        "continuityErrors": 796,
        "continuityCpuP99Us": 4323,
        "cleanup": dict(open=DAY+"T19:00:00Z", close=DAY+"T23:00:00Z", workerRequests=48_989,
                        retentionRequests=239, retentionErrors=0, retentionCpuP99Us=4123.5,
                        continuityRequests=6257, continuityErrors=796, continuityCpuP99Us=4323),
        "d1ReadWarning": False,
        "d1WriteWarning": False,
        "workerWarning": False,
    }
    assert query.call_count == 2
    for call, field in zip(query.call_args_list, (D1, WORKERS), strict=True):
        document, variables = call.args
        assert field in document and "accountTag:$acct" in document
        assert "datetime_geq:$start" in document and "datetime_lt:$end" in document
        assert "mutation" not in document and "subrequests" not in document
        expected = {"start": "2024-02-29T00:00:00Z", "end": "2024-03-01T00:00:00Z"}
        if field == WORKERS:
            assert "cleanup: workersInvocationsAdaptive" in document
            expected.update(open=DAY+"T19:00:00Z", close=DAY+"T23:00:00Z")
        assert variables == expected


@pytest.mark.parametrize(
    "day", [None, "2023-02-29", "20240229", "2024-W09-4", "9999-12-31", datetime.now(UTC).date().isoformat()]
)
def test_rejects_incomplete_or_noncanonical_date_before_calls(day):
    query = Mock()
    with pytest.raises(ValueError):
        usage(query, day)
    query.assert_not_called()


@pytest.mark.parametrize("delta", [-1, 0, 1, 10_000_000])
def test_independent_warnings_at_eighty_percent(delta):
    report = usage(Mock(side_effect=[d1(4_000_000 + delta, 79_999), workers(80_000 - 6496 + delta)]), DAY)
    assert report["d1ReadWarning"] is (delta >= 0)
    assert report["d1WriteWarning"] is False
    assert report["workerWarning"] is (delta >= 0)
    report = usage(Mock(side_effect=[d1(0, 80_000 + delta), workers()]), DAY)
    assert report["d1ReadWarning"] is False
    assert report["d1WriteWarning"] is (delta >= 0)
    assert report["workerWarning"] is False


def test_explicit_numeric_zero_is_valid():
    rows = [worker(name, 0, 0, 0) for name in ("vl-eod-retention", "vl-d1-continuity")]
    report = usage(Mock(side_effect=[d1(0, 0), result(WORKERS, rows)]), DAY)
    assert report["status"] == "available"
    assert all(value == 0 for key, value in report.items() if key not in {"day", "status", "cleanup"})


@pytest.mark.parametrize(
    "missing",
    [
        None,
        {},
        [],
        {"data": None},
        {"data": {"viewer": {"accounts": []}}},
        {"data": {"viewer": {"accounts": [{}, {}]}}},
        TimeoutError("private transport"),
    ],
)
def test_unavailable_is_distinct_from_zero(missing, capsys):
    query = Mock(side_effect=[missing, missing])
    report = usage(query, DAY)
    assert query.call_count <= 2
    assert report["status"] == "unavailable"
    assert all(value is None for key, value in report.items() if key not in {"day", "status", "cleanup"})
    assert capsys.readouterr() == ("", "")


def test_provider_denial_and_partial_graphql_errors_do_not_leak(capsys):
    denied = {**workers(), "errors": [{"message": "private provider details"}]}
    report = usage(Mock(side_effect=[d1(), denied]), DAY)
    assert report["status"] == "partial" and report["workerRequests"] is None
    assert report["workerWarning"] is None and report["d1RowsRead"] == 269_820
    report = usage(Mock(side_effect=[PermissionError("private token"), workers()]), DAY)
    assert report["status"] == "partial" and report["workerRequests"] == 48_989
    assert report["d1ReadWarning"] is None and report["d1WriteWarning"] is None
    assert "private" not in str(report)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("bad", [None, "0", "", False, True, -1, float("nan"), float("inf"), 2**60])
def test_invalid_metrics_cannot_create_a_green_status(bad):
    rows = [worker("vl-eod-retention", bad, bad, bad), worker("vl-d1-continuity")]
    report = usage(Mock(side_effect=[d1(bad, 0), result(WORKERS, rows)]), DAY)
    assert report["status"] == "partial"
    for key in (
        "workerRequests",
        "retentionRequests",
        "retentionErrors",
        "retentionCpuP99Us",
        "d1RowsRead",
        "d1ReadWarning",
        "workerWarning",
    ):
        assert report[key] is None


def test_missing_quantile_preserves_verified_account_totals():
    response = workers()
    del response["data"]["viewer"]["accounts"][0][WORKERS][0]["quantiles"]
    report = usage(Mock(side_effect=[d1(0.5, 0), response]), DAY)
    assert report["status"] == "partial" and report["retentionCpuP99Us"] is None
    assert report["workerRequests"] == 48_989 and report["d1RowsRead"] is None


def test_cleanup_metrics_are_separate_from_daily_counters_and_never_inferred():
    raw = workers()
    account = raw["data"]["viewer"]["accounts"][0]
    account["cleanup"] = [worker("vl-eod-retention", 220, cpu=5000),
                          worker("vl-d1-continuity", 300, cpu=50000)]
    report = usage(Mock(side_effect=[d1(), raw]), DAY)
    assert report["continuityCpuP99Us"] == 4323
    assert report["cleanup"]["continuityCpuP99Us"] == 50000
    assert report["cleanup"]["workerRequests"] == 520
    account.pop("cleanup")
    report = usage(Mock(side_effect=[d1(), raw]), DAY)
    assert report["status"] == "partial" and report["workerRequests"] == 48989
    assert report["cleanup"]["continuityErrors"] is None


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [worker("duplicate"), worker("duplicate")],
        [worker("")],
        [{"dimensions": {"date": DAY}}],
        [{"dimensions": {"date": "2024-02-28", "scriptName": "other"}, "sum": {"requests": 100}}],
        [worker(str(i)) for i in range(200)],
    ],
)
def test_duplicate_missing_truncated_or_wrong_day_rows_are_rejected(rows):
    first = d1()["data"]["viewer"]["accounts"][0][D1][0]
    report = usage(Mock(side_effect=[result(D1, [first, first]), result(WORKERS, rows)]), DAY)
    assert report["status"] == "unavailable"
    assert report["workerRequests"] is None and report["d1RowsRead"] is None


def test_release_intervals_same_two_requests(monkeypatch):
    from scripts import retention_usage as meter
    reviewed = "2026-12-29"
    monkeypatch.setitem(globals(), "DAY", reviewed)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 30, 4, tzinfo=UTC)

    monkeypatch.setattr(meter, "datetime", Later)
    payload = workers()
    obj = payload["data"]["viewer"]["accounts"][0]
    obj["previous"] = [worker("vl-d1-continuity", 4200, 52)]
    obj["released"] = [worker("vl-d1-continuity", 810), worker("vl-eod-retention", 240)]
    query = Mock(side_effect=[d1(), payload])
    output = meter.usage(query, reviewed)
    assert query.call_count == 2
    gql, variables = query.call_args.args
    assert gql.count("workersInvocationsAdaptive(") == 4 and gql.count("$change") == 3
    assert variables["change"] == "2026-12-29T14:55:00Z"
    assert output["releaseReview"]["before"]["continuityErrors"] == 52
    assert output["releaseReview"]["after"]["continuityErrors"] == 0
    obj.pop("released")
    missing = meter.usage(Mock(side_effect=[d1(), payload]), reviewed)
    assert missing["releaseReview"]["after"]["continuityErrors"] is None
