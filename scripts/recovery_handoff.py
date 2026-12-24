"""Pass only the dated owner alert to an independent, credential-free issue job."""
from datetime import date
import json
import os
from pathlib import Path


def handoff(env):
    day = env["RECOVERY_DAY"]
    repeated = env.get("RECHECKED_GAP_DAY", "")
    if date.fromisoformat(day).isoformat() != day or repeated not in ("", day):
        raise ValueError("Unverified session")
    findings = json.loads((Path(env["RUNNER_TEMP"]) / "alerts.json").read_text(encoding="utf8"))
    if not isinstance(findings, list) or not all(
        isinstance(line, str) and line.strip() and all(ch.isprintable() for ch in line)
        for line in findings
    ):
        raise ValueError("Invalid alert data")
    body = json.dumps(findings, ensure_ascii=True, separators=(",", ":"))
    if len(body) > 48000 or (repeated and not any(" incomplete evidence. Front IV " in x for x in findings)):
        raise ValueError("Inconsistent alert data")
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf8") as target:
        print(f"day={day}\nrepeated={repeated}\nfindings={body}", file=target)


if __name__ == "__main__":
    try:
        handoff(os.environ)
    except Exception:
        raise SystemExit("Could not verify the recovery findings.") from None
