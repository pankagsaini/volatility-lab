"""Local issue API, no credentials and no delivery."""

from datetime import date, datetime, timedelta
import pytest

from scripts import d1_budget as d1, weekly_health as weekly

DUE = datetime(2026, 12, 25, 22, 30, tzinfo=weekly.IST)


class Inbox:
    def __init__(self):
        self.issues = []
        self.comments = []
        self.calls = []
        self.drop_response = False

    def __call__(self, verb, url, body=None, paginate=False):
        self.calls.append(verb)
        comments = "/comments" in url
        if verb == "GET":
            assert paginate
            return [self.comments if comments else self.issues]
        if verb == "PATCH":
            self.issues[-1].update(body)
            return self.issues[-1]
        assert verb == "POST"
        record = dict(body, state="open", number=1, user={"login": weekly.BOT})
        (self.comments if comments else self.issues).append(record)
        if comments and self.drop_response:
            raise TimeoutError
        return record


def source(group):
    return {
        f"2026-12-{day}": {
            "digest": "record",
            "coverage": {sym: {"nativeMinutes": 390, "expectedMinutes": 391} for sym in weekly.GROUPS[group]},
        }
        for day in (21, 22, 23, 24)
    }


def test_many_retries_one_bulletin_including_holiday():
    inbox = Inbox()
    for n in (-1, -120, 720, 900):
        weekly.deliver(DUE + timedelta(minutes=n), inbox, source)
    assert inbox.calls == []
    inbox.drop_response = True
    with pytest.raises(TimeoutError):
        weekly.deliver(DUE, inbox, source)
    inbox.drop_response = False
    for n in range(720):
        weekly.deliver(DUE + timedelta(minutes=n), inbox, source)
    assert len(inbox.comments) == len(inbox.issues) == 1
    assert inbox.issues[0]["state"] == "closed"
    assert "7,800 of 7,820" in inbox.comments[0]["body"]
    weekly.deliver(DUE + timedelta(days=7), inbox, source)
    assert len(inbox.comments) == 2 and len(inbox.issues) == 1


def test_no_silent_omissions_or_free_text_in_summary():
    data = {group: source(group) for group in weekly.GROUPS}
    data["primary"].pop("2026-12-21")
    data["secondary"]["2026-12-22"]["coverage"]["SENSEX"]["nativeMinutes"] = 800
    bad = dict(
        number=40,
        user={"login": weekly.BOT},
        state="open",
        body="<!-- volatility-lab-continuity -->\n@unrelated PRIVATE_VALUE",
    )
    body = weekly.summary(data, [bad, dict(bad, number=60, user={"login": "other"})], date(2026, 12, 25))
    assert "3 index-session reports" in body
    assert "Automation #40" in body and "#60" not in body
    assert "PRIVATE_VALUE" not in body and "@unrelated" not in body


def test_wrong_author_cannot_mask_delivery_and_drift_is_rejected():
    api = Inbox()
    api.comments.append(dict(body="<!-- week-ending-2026-12-25 -->", user={"login": "other"}))
    weekly.deliver(DUE, api, source)
    assert len(api.comments) == 2
    api.issues.append(dict(api.issues[0], number=2))
    with pytest.raises(ValueError):
        weekly.deliver(DUE, api, source)


def test_late_half_allowance_only_is_quiet():
    half = dict(reads=2500000, writes=1000)
    for t, measured, alerts in (
        (DUE - timedelta(minutes=1), half, 1),
        (DUE, half, 0),
        (DUE + timedelta(hours=5), half, 0),
        (DUE + timedelta(hours=7), half, 1),
        (DUE, dict(half, writes=70000), 1),
        (DUE, None, 1),
    ):
        api = Inbox()
        d1.reconcile(api, t.astimezone(d1.UTC).date().isoformat(), measured, now=t)
        assert len(api.issues) == alerts
    api = Inbox()
    d1.reconcile(api, "2026-12-25", half, now=DUE - timedelta(hours=1))
    d1.reconcile(api, "2026-12-25", half, now=DUE)
    assert api.issues[0]["state"] == "open"


def test_friday_retry_checks_owner_and_does_not_mistake_a_marker_for_delivery():
    inbox = Inbox()
    first = DUE + timedelta(days=7)
    weekly.deliver(first, inbox, source)
    bulletin = inbox.comments[0]["body"]
    assert "1,954 of 1,955" in bulletin and "#351" in bulletin
    assert "#367" in bulletin and "1,894 of 1,955" in bulletin
    assert "27 missing calls and 34 missing puts" in bulletin
    following = weekly.summary({g:{} for g in weekly.GROUPS}, [], (first+timedelta(days=7)).date())
    assert "#351" not in following and "#367" not in following
    weekly.deliver(first + timedelta(hours=11), inbox, source)
    assert len(inbox.comments) == 1
    for body in (bulletin.splitlines()[0], bulletin.replace("@pankagsaini", "@other")):
        inbox.comments[0]["body"] = body
        with pytest.raises(ValueError, match="incomplete"):
            weekly.deliver(first, inbox, source)
        assert len(inbox.comments) == 1
    inbox.comments[0]["body"] = bulletin
    inbox.comments.append(dict(inbox.comments[0]))
    with pytest.raises(ValueError, match="duplicated"):
        weekly.deliver(first, inbox, source)
