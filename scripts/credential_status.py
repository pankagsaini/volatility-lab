"""Expose only an advisory expiry category to the job that can open issues."""
import base64
from datetime import datetime, timedelta, timezone
import json
import os


def classify(now, env):
    token = env.get("UPSTOX_ANALYTICS_TOKEN", "").strip()
    if not token:
        return "missing"
    try:
        part = token.split(".")[1]
        # An expiry hint only. Never authenticate or validate a request with it.
        expiry = datetime.fromtimestamp(int(json.loads(base64.urlsafe_b64decode(part + "==="))["exp"]), timezone.utc)
        return "due" if expiry <= now + timedelta(days=35) else "later"
    except (ValueError, TypeError, KeyError, IndexError, OSError, OverflowError):
        return "unknown"


def status(now, env):
    if "UPSTOX_CREDENTIAL_STATUS" in env:
        return env["UPSTOX_CREDENTIAL_STATUS"]
    return classify(now, env)


if __name__ == "__main__":
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as result:
        print("status=" + classify(datetime.now(timezone.utc), os.environ), file=result)
