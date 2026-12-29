"""Compare bounded D1 observations without a broker, Drive account or deployment key."""
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys

from .retention_client import Reader, count, request

IST = timezone(timedelta(hours=5, minutes=30))
FIRST = date(2026, 12, 17)
SYMBOLS = ('NIFTY', 'SENSEX', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY')
BEFORE = '49 16 * * *'
AFTER = '43 0 * * *'
FLOW = '.github/workflows/d1-retention.yml'
REPO = 'pankagsaini/volatility-lab'
DAY = timedelta(days=1)


def check(ok):
    if not ok:
        raise ValueError('Incomplete retention evidence')


def plan(now, cron):
    """Use actual IST execution time. Never repair a late run by shifting the target."""
    hm = now.strftime('%H%M')
    today = now.date()
    if cron == BEFORE:
        check(hm >= '2200' or hm < '0025')
        return 'before', today - (6 if hm < '0025' else 5)*DAY
    if cron == AFTER:
        # Until 05:30 IST the UTC date covering this cleanup has not ended.
        check('0530' <= hm < '0825')
        return 'after', today - 6*DAY
    check(cron == 'manual' and (today.weekday() >= 5 or hm < '0825' or hm >= '1630'))
    # A one-off inventory is never used as a scheduled baseline.
    return 'inventory', today - 2*DAY


def earlier(runs, target, *, conclusion='success'):
    candidates = []
    for run in runs:
        if not (run['path'] == FLOW and run['head_branch'] == 'master' and
                run['head_repository']['full_name'] == REPO and (run['event'] == 'schedule' or (run['event'] == 'workflow_dispatch'
                    and run.get('display_title') == 'D1 observation before')) and
                run['conclusion'] == conclusion and run['run_attempt'] == 1):
            continue
        start = datetime.fromisoformat(run['created_at']).astimezone(IST)
        if ((start.date() == target + 5*DAY and start.hour >= 22) or
                (start.date() == target + 6*DAY and start.strftime('%H%M') < '0025')):
            candidates.append(count(run['id']))
    check(len(candidates) == 1)
    return candidates[0]


def catchup(now, token, send=request):
    """Use the existing health cadence and one dispatch at most per missed window."""
    hm = now.strftime('%H%M')
    if '2240' <= hm < '2355':
        cron, window = BEFORE, 'before'
    elif '0635' <= hm < '0800':
        cron, window = AFTER, 'after'
    else:
        return
    if plan(now, cron)[1] < FIRST:
        return
    endpoint = f'https://api.github.com/repos/{REPO}/actions/workflows/d1-retention.yml'
    rows = send(endpoint+'/runs?branch=master&per_page=20', token)['workflow_runs']
    for row in rows:
        if row['path'] != FLOW or row['head_repository']['full_name'] != REPO:
            continue
        start = datetime.fromisoformat(row['created_at']).astimezone(IST)
        try:
            if plan(start, cron) != plan(now, cron):
                continue
        except ValueError:
            continue
        if row['event'] == 'workflow_dispatch' and row['display_title'] == 'D1 observation '+window:
            return
        if row['event'] != 'schedule':
            continue
        if row['status'] != 'completed':
            return
        if row['conclusion'] == 'success' or window == 'after':
            # A delayed evening cron can start in the morning, skip every probe
            # and finish green. Only the requested phase's dated artifact counts.
            # Never repeat a morning measurement that captured an incident.
            name = f'd1-{window}-{plan(now, cron)[1].isoformat()}'
            url = f'https://api.github.com/repos/{REPO}/actions/artifacts?name={name}'
            artifacts = send(url, token)['artifacts']
            if any(not a['expired'] and a['name'] == name and a['workflow_run']['id'] == row['id']
                   for a in artifacts):
                return
    import subprocess
    subprocess.run(['gh', 'workflow', 'run', 'd1-retention.yml', '--ref', 'master', '-f', 'window='+window],
                   check=True, timeout=25)
    print('Requested one missed D1 observation', window)


def artifact_run(phase, target, *, retry=False):
    url = f'https://api.github.com/repos/{REPO}/actions/artifacts?name=d1-{phase}-{target.isoformat()}'
    doc = request(url, os.environ['GH_TOKEN'])
    matches = [a for a in doc['artifacts'] if not a['expired']
               and a['name'] == f'd1-{phase}-{target.isoformat()}'
               and a['workflow_run']['head_branch'] == 'master']
    if not matches:
        return None
    if phase == 'before':
        # Retain failed reports but never let them compete with a valid baseline.
        ids = {count(a['workflow_run']['id']) for a in matches}
        check(len(ids) == len(matches))
        url = f'https://api.github.com/repos/{REPO}/actions/workflows/d1-retention.yml/runs'
        rows = request(url+'?branch=master&per_page=20', os.environ['GH_TOKEN'])['workflow_runs']
        runs = [r for r in rows if r['id'] in ids]
        check(len(runs) == len(ids))
        if retry and len(runs) == 1:
            failed = runs[0]
            # Only one in-window fallback for a failed scheduled observation.
            if failed['event'] == 'schedule' and failed['conclusion'] == 'failure':
                earlier([failed], target, conclusion='failure')
                return None
        return earlier(runs, target)
    check(len(matches) == 1)
    return count(matches[0]['workflow_run']['id'])


def skipped(reason):
    message = f'Observation skipped. {reason} No D1 query issued. No new retention evidence.'
    print('::warning::'+message)
    if path := os.getenv('GITHUB_STEP_SUMMARY'):
        with open(path, 'a', encoding='utf8') as out:
            print('## D1 retention · skipped\n\n'+message, file=out)


def prepare(now, cron):
    try:
        phase, target = plan(now, cron)
    except ValueError:
        if cron not in (BEFORE, AFTER):
            raise
        skipped('Outside the intended observation window.')
        return
    retry = phase == 'before' and os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
    if phase != 'inventory' and (target < FIRST or artifact_run(phase, target, retry=retry) is not None):
        skipped('No eligible or outstanding observation.')
        return
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        print('phase='+phase, file=out)
        print('target='+target.isoformat(), file=out)
        if phase == 'after' and target >= FIRST:
            try:
                prior = artifact_run('before', target)
                check(prior is not None)
            except Exception:
                print('::warning::Missing unique evening observation. Morning inventory will remain unverified.')
            else:
                print('prior='+str(prior), file=out)


def validate(x):
    if x == {'status': 'no_session'}:
        return
    check(set(x) == {'status', 'ivRows', 'ivHash', 'evidenceHash', 'chains', 'books'})
    check(x['status'] == 'sealed' and 0 < count(x['ivRows']) <= 480*9)
    hashes = [x['ivHash'], x['evidenceHash']]
    for name in ('chains', 'books'):
        t = x[name]
        check(set(t) == {'eligible', 'protected', 'protectedHash'})
        check(count(t['eligible']) + count(t['protected']) <= 4800)
        hashes.append(t['protectedHash'])
    check(all(re.fullmatch('[a-f0-9]{64}', v) for v in hashes))


class PendingRows(ValueError):
    """Only raised once all protected fingerprints match."""


def compare(before, after):
    """Only a non-empty reduction with all protected evidence intact is a witnessed removal."""
    validate(before)
    validate(after)
    if before['status'] != after['status']:
        raise ValueError('Session evidence changed')
    if before['status'] == 'no_session':
        return 'no_session', 0
    for key in ('ivRows', 'ivHash', 'evidenceHash'):
        check(before[key] == after[key])
    removed = 0
    for name in ('chains', 'books'):
        a, b = before[name], after[name]
        check((a['protected'], a['protectedHash']) == (b['protected'], b['protectedHash']))
        removed += a['eligible']
    # Check every protected table first, even when the first table has leftovers.
    chains = after['chains']['eligible']
    books = after['books']['eligible']
    if chains or books:
        raise PendingRows(f'{chains + books} eligible rows remain ({chains} chains, {books} books). '
                          'Permanent IV, sealed evidence and protected rows match the baseline.')
    return ('removed' if removed else 'already_empty'), removed


def predecessor(path, target, prior):
    doc = json.loads(path.read_bytes())
    check(doc['schema'] == 1 and doc['phase'] == 'before' and doc['target'] == target.isoformat())
    check(doc['run'] == prior and set(doc['indices']) == set(SYMBOLS))
    times = []
    for field in ('started', 'finished'):
        t = datetime.fromisoformat(doc[field])
        check(t.tzinfo and plan(t.astimezone(IST), BEFORE) == ('before', target))
        times.append(t)
    check(times[0] <= times[1] and not doc.get('alerts'))
    return doc


# The earlier observation recorded exactly these exceptions. Keep the original
# daily result and alert intact. Neither a missing reading nor zero is a match.
PREVIOUS_ALERT = "Continuity Worker reported 52 errors on 2026-12-29 UTC"


def release_intervals(metrics):
    """Corroborate the old incident and require clean measurements since rollout."""
    from .retention_usage import CHANGE_DAY, CHANGE_TIME
    if metrics.get("day") != CHANGE_DAY or metrics.get("status") != "available":
        return False
    try:
        split = metrics["releaseReview"]
        prior, live, cleanup = split["before"], split["after"], metrics["cleanup"]
        check(split["change"] == CHANGE_TIME)
        check(count(metrics["continuityErrors"]) == count(prior["continuityErrors"]) == 52)
        check(count(prior["workerRequests"]) >= count(prior["continuityRequests"]) >= 52)
        for k in ("workerRequests", "continuityRequests"):
            check(count(metrics[k]) == count(prior[k]) + count(live[k]))
        check(count(metrics["retentionRequests"]) >= count(live["retentionRequests"]))
        for k in ("workerRequests", "continuityRequests", "retentionRequests"):
            check(count(live[k]) >= count(cleanup[k]) > 0)
        check(live["workerRequests"] - cleanup["workerRequests"] >=
              sum(live[k] - cleanup[k] for k in ("continuityRequests", "retentionRequests")))
        for worker in ("retention", "continuity"):
            check(count(live[worker+"Errors"]) == 0)
            cpu = live[worker+"CpuP99Us"]
            check(type(cpu) in (int, float) and 0 <= cpu < 10_000)
        return True
    except (KeyError, ValueError, TypeError):
        return False


def evidence(report, *, deployment=False):
    """Separate the row comparison from complete account and execution evidence."""
    outcomes = report['outcomes']
    metrics = report['usage']
    if report['phase'] != 'after':
        return 'observation_only'
    if deployment:
        if (report["target"] != DECEMBER_TARGET or report["alerts"] != [PREVIOUS_ALERT]
                or not release_intervals(metrics)):
            return "review_required"
    if (report['alerts'] and not deployment) or set(outcomes) != set(SYMBOLS):
        return 'review_required'
    if any(s not in ('already_empty', 'removed') for s in outcomes.values()):
        return 'incomplete_comparison'
    if 'removed' not in outcomes.values():
        return 'no_removal_observed'
    expected = (date.fromisoformat(report['target']) + 5*DAY).isoformat()
    if metrics['day'] != expected or metrics['status'] != 'available':
        return 'usage_unverified'
    if any(metrics.get(k) is not False for k in ('d1ReadWarning', 'd1WriteWarning', 'workerWarning')):
        return 'review_required'
    # The two lanes can remove at most 2*38 and 3*14 temporary rows per
    # invocation. Analytics may be partial or sampled. Never extrapolate.
    cleanup = metrics.get('cleanup')
    if (not isinstance(cleanup, dict) or cleanup.get('open') != expected+'T19:00:00Z'
            or cleanup.get('close') != expected+'T23:00:00Z'):
        return 'usage_unverified'
    counters = ('workerRequests', 'retentionRequests', 'continuityRequests')
    for period in (metrics, cleanup):
        if any(type(period.get(k)) is not int or not 0 < period[k] < 80_000 for k in counters):
            return 'execution_unverified'
        if period['workerRequests'] < period['retentionRequests'] + period['continuityRequests']:
            return 'execution_unverified'
        for worker in ('retention', 'continuity'):
            errors = period.get(worker+'Errors')
            cpu = period.get(worker+'CpuP99Us')
            expected_errors = 52 if deployment and period is metrics and worker == "continuity" else 0
            if type(errors) is not int or errors != expected_errors or type(cpu) not in (int, float) or not 0 <= cpu < 10_000:
                return 'execution_unverified'
    # Requests belonging to all other Workers must also fit the daily total.
    if (any(cleanup[k] > metrics[k] for k in counters)
            or metrics['workerRequests'] - cleanup['workerRequests'] <
            sum(metrics[k] - cleanup[k] for k in counters[1:])):
        return 'execution_unverified'
    removed = report.get('removed', {})
    if (set(removed) != {s for s, state in outcomes.items() if state == 'removed'}
            or any(type(n) is not int or n <= 0 for n in removed.values())):
        return 'execution_unverified'
    visits = readbacks = 0
    for lane, limit in ((('NIFTY', 'SENSEX'), 76), (('BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY'), 42)):
        # Lanes alternate symbols. The last required visit cannot skip intervening turns.
        minimum = max((len(lane)*((removed[sym]-1)//limit) + i
                       for i, sym in enumerate(lane, 1) if sym in removed), default=0)
        if minimum > min(240, cleanup['retentionRequests']):
            return 'execution_unverified'
        visits += minimum
        readbacks += sum((removed.get(sym, 0) + limit - 1)//limit for sym in lane)
    deletions = sum(removed.values())
    if cleanup['continuityRequests'] < readbacks:
        return 'execution_unverified'
    # The baseline and cleanup run on the same UTC day. Each deletion needs
    # a staging read. Each confirmed lane visit claims, saves and unlocks.
    baseline = report.get('baselineReads')
    reads, written = metrics.get('d1RowsRead'), metrics.get('d1RowsWritten')
    if (type(baseline) is not int or not deletions <= baseline <= 50_000
            or type(reads) is not int or not baseline + deletions <= reads < 4_000_000
            or type(written) is not int or not deletions + 3*visits <= written < 80_000):
        return 'usage_unverified'
    return 'removal_and_usage_verified'


def cpu_warnings(metrics, day):
    """Identify the failing worker and period without changing the evidence gate."""
    if metrics.get('day') != day or metrics.get('status') not in ('available', 'partial'):
        return []
    messages = []
    for label, period in (('full day', metrics), ('cleanup', metrics.get('cleanup'))):
        if not isinstance(period, dict):
            continue
        for worker in ('retention', 'continuity'):
            cpu = period.get(worker + 'CpuP99Us')
            if type(cpu) in (int, float) and cpu >= 10_000:
                messages.append(f'{day} UTC {label} · {worker} CPU p99 {cpu / 1000:.3f} ms '
                                'reached the 10 ms review threshold')
    return messages


def observe(now, cron, reader, snapshot, usage, base=None, *, baseline_reads=None):
    phase, target = plan(now, cron)
    if phase == 'inventory':
        # Weekend dates may have a special session. Decline the manual probe
        # if either exchange has a current or partial clock during the day.
        if '0825' <= now.strftime('%H%M') < '1630':
            today = now.date().isoformat()
            check(not reader.read('NIFTY', 'SELECT id FROM daily WHERE id IN (?,?)',
                                  ('hours/'+today, 'partial-hours/'+today)))
    errors = []
    if target >= FIRST and phase == 'after':
        if not base or set(base) != set(SYMBOLS):
            errors.append('No unique evening baseline')
    report = dict(schema=1, phase=phase, target=target.isoformat(), started=now.isoformat(),
                  storage=reader.storage, indices={}, outcomes={}, removed={})
    if phase == 'after':
        report['baselineReads'] = baseline_reads
    if reader.storage['largestBytes'] >= 400_000_000 or reader.storage['allocatedBytes'] >= 4_000_000_000:
        errors.append('Storage above the 80 percent warning level')
    for symbol in SYMBOLS:
        if target < FIRST:
            report['outcomes'][symbol] = 'before_exports'
            continue
        try:
            x = snapshot(reader.read, symbol, target.isoformat())
            validate(x)
            report['indices'][symbol] = x
            result = 'no_session' if x['status'] == 'no_session' else phase
            if phase == 'after':
                result, removed = compare(base[symbol], x)
                if result == 'removed':
                    report['removed'][symbol] = removed
            if result == 'no_session':
                # A day without any evidence cannot certify a successful purge.
                result = 'no_evidence'
            report['outcomes'][symbol] = result
        except PendingRows as remaining:
            report['outcomes'][symbol] = 'unverified'
            errors.append(f'{symbol} {remaining}')
        except Exception:
            report['outcomes'][symbol] = 'unverified'
            errors.append(symbol+' missing or changed evidence. Verify IV, export and protected fingerprints.')
    check(not reader.writes)
    report['probe'] = dict(queries=reader.calls, rowsRead=reader.reads, rowsWritten=reader.writes)
    # The prior full UTC date includes the entire 19:00 to 22:59 UTC cleanup window on the morning pass.
    day = (now.astimezone(timezone.utc).date()-DAY).isoformat()
    metrics = usage(reader.query, day)
    report['usage'] = metrics
    # Evening analytics describe the previous UTC day. Keep that incident
    # visible without discarding a valid, read-only baseline for tonight.
    warnings = cpu_warnings(metrics, day)
    if any(metrics.get(k) for k in ('d1ReadWarning', 'd1WriteWarning', 'workerWarning', 'retentionErrors')):
        if phase == 'before' and metrics.get('day') == day:
            warnings.append(f'Previous UTC day {day} had provider usage warnings or retention errors')
        else:
            errors.append('Provider usage warning or overnight execution errors')
    if metrics.get('continuityErrors'):
        message = f"Continuity Worker reported {metrics['continuityErrors']} errors on {day} UTC"
        # A manual inventory concerns the session two IST dates ago.
        # After 05:30 IST, complete UTC metrics describe a later date.
        # Retain that incident without attributing it to a sealed inventory.
        if (phase == 'inventory' and metrics.get('day') == day and day > target.isoformat()
                and metrics.get('status') == 'available' and not errors
                and all(report['outcomes'].get(s) == 'inventory' for s in SYMBOLS)):
            warnings.append(f'{message}. Review separately from the {target} inventory.')
        else:
            (warnings if phase == 'before' else errors).append(message)
    # A partial daily aggregate can omit a known cleanup-window failure.
    # Use the same query, with an exact UTC interval, and never double count.
    window = metrics.get('cleanup')
    if (phase == 'after' and isinstance(window, dict) and metrics.get('day') == day
            and window.get('open') == day+'T19:00:00Z' and window.get('close') == day+'T23:00:00Z'):
        for worker in ('retention', 'continuity'):
            total = metrics.get(worker+'Errors')
            count = window.get(worker+'Errors')
            if type(count) is int and count > 0 and (type(total) is not int or total < count):
                errors.append(f'{worker} cleanup error count {count}. Full-day count missing or inconsistent.')
    report['warnings'] = warnings
    report['alerts'] = errors
    report['evidence'] = evidence(report)
    return report


# Temporary rows and permanent IV counts from the independently reconstructed
# 24 December archive. An empty holiday or a partial pass cannot satisfy this.
DECEMBER_TARGET = "2026-12-24"
DECEMBER_COUNTS = {
    "NIFTY": (2737, 3128, 782), "SENSEX": (3112, 3503, 782),
    "BANKNIFTY": (1173, 1564, 782), "FINNIFTY": (1173, 1564, 782), "MIDCPNIFTY": (1173, 1564, 782),
}


def verified_december_pair(before, after):
    """Re-evaluate the exact unattended comparison with no further provider reads."""
    check(count(before["run"]) > 0 and before["run"] == count(after["baselineRun"]) < count(after["run"]))
    for report, phase, cron in ((before, "before", BEFORE), (after, "after", AFTER)):
        required_alerts = [] if phase == "before" else [PREVIOUS_ALERT]
        check(report["schema"] == 1 and report["phase"] == phase and report["alerts"] == required_alerts
              and report["target"] == DECEMBER_TARGET and report["protectedContent"] == "row-sha256-v1")
        check(set(report["indices"]) == set(SYMBOLS))
        start, end = (datetime.fromisoformat(report[field]) for field in ("started", "finished"))
        check(start <= end and all(t.tzinfo and plan(t.astimezone(IST), cron) ==
                                   (phase, date.fromisoformat(DECEMBER_TARGET)) for t in (start, end)))
        probe, sizes = report["probe"], report["storage"]
        check(0 < count(probe["rowsRead"]) <= 50_000 and 0 < count(probe["queries"]) <= 80
              and count(probe["rowsWritten"]) == 0)
        check(0 < count(sizes["largestBytes"]) < 400_000_000
              and sizes["largestBytes"] <= count(sizes["allocatedBytes"]) < 4_000_000_000)
    check(before["probe"]["rowsRead"] == after["baselineReads"])
    for sym, (chains, books, iv) in DECEMBER_COUNTS.items():
        old, new = before["indices"][sym], after["indices"][sym]
        check(old["ivRows"] == iv and all(old[k]["eligible"] + old[k]["protected"] == n
              for k, n in (("chains", chains), ("books", books))))
        check(compare(old, new) == ("removed", after["removed"][sym]))
    check(after["evidence"] == evidence(after) == "review_required")
    check(evidence(after, deployment=True) == "removal_and_usage_verified")
    check(after["warnings"] == [] and not cpu_warnings(after["usage"], after["usage"]["day"]))
    return True


def assessment(report):
    # Keep separate facts visible even when the combined release gate fails.
    outcomes, usage = report['outcomes'], report['usage']
    if set(outcomes) != set(SYMBOLS) or 'unverified' in outcomes.values():
        rows = 'unverified'
    elif set(outcomes.values()) == {'no_evidence'}:
        rows = 'no session evidence for any index, no removal proved'
    elif report['phase'] != 'after':
        rows = 'observation only'
    elif not set(outcomes.values()) <= {'already_empty', 'removed'}:
        rows = 'incomplete comparison'
    else:
        rows = 'removal observed' if 'removed' in outcomes.values() else 'already empty'
    def errors(field):
        count = usage.get(field)
        return str(count) if type(count) is int and count >= 0 else 'unknown'
    message = (f"Row comparison · {rows}. Retention Worker errors · {errors('retentionErrors')}. "
               f"Continuity Worker errors · {errors('continuityErrors')}.")
    window = usage.get("cleanup")
    if isinstance(window, dict):
        def observed(worker):
            count = window.get(worker+'Errors')
            return str(count) if type(count) is int and count >= 0 else "unknown"
        message += (f" Cleanup window alone · retention {observed('retention')}, "
                    f"continuity {observed('continuity')}.")
    return message


def run():
    if sys.argv[1] == 'catchup':
        return catchup(datetime.now(IST), os.environ['GH_TOKEN'])
    from .retention_proof import content_review, snapshot
    from .retention_usage import usage

    cron = os.environ['AUDIT_CRON']
    now = datetime.now(IST)
    if sys.argv[1] == 'plan':
        return prepare(now, cron)
    check(sys.argv[1] == 'measure')
    phase, target = plan(now, cron)
    check((phase, target.isoformat()) == (os.environ['PHASE'], os.environ['TARGET']))
    folder = Path(os.environ['RUNNER_TEMP'])
    prior = os.environ.get('PRIOR')
    base = predecessor(folder/'prior'/'report.json', target, int(prior)) if prior else None

    def inspect(read, symbol, day):
        # Both the day-two inventory and the evening baseline predate cleanup.
        return snapshot(read, symbol, day, before=phase in ("inventory", "before"))

    result = observe(now, cron, Reader(), inspect, usage, base['indices'] if base else None,
                     baseline_reads=base.get('probe', {}).get('rowsRead') if base else None)
    if content_review(target.isoformat()):
        result['protectedContent'] = 'row-sha256-v1'
        if phase == 'after':
            result['baselineRun'] = int(prior) if prior else None
    end = datetime.now(IST)
    check(plan(end, cron) == (phase, target))
    result.update(finished=end.isoformat(), run=int(os.environ['GITHUB_RUN_ID']))
    dated = phase == "after" and result["target"] == DECEMBER_TARGET
    if dated:
        result["deploymentEvidence"] = evidence(result, deployment=True)
    (folder/'report.json').write_text(json.dumps(result, indent=2)+'\n', encoding='utf8')
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as out:
        print(f'## D1 retention · {phase} · {target} IST\n', file=out)
        print(assessment(result), file=out)
        print('Combined evidence · '+result['evidence'].replace('_', ' '), file=out)
        for symbol, status in result['outcomes'].items():
            row = result['indices'].get(symbol, {})
            counts = [row[k]['eligible'] for k in ('chains','books')] if row.get('status') == 'sealed' else None
            note = f' · {counts[0]} eligible chains and {counts[1]} eligible books' if counts else ''
            if status == 'removed':
                removed = result['removed'][symbol]
                proof = 'protected rows including payloads' if result.get('protectedContent') else 'protected keys (bytes not measured)'
                note += f' · {removed} temporary rows removed · IV and {proof} unchanged'
            print(f'- {symbol} · {status.replace("_"," ")}{note}', file=out)
        print(f"\nProbe read {result['probe']['rowsRead']} rows across {result['probe']['queries']} queries.", file=out)
        print(f"Account usage evidence is {result['usage']['status']} for {result['usage']['day']} UTC.", file=out)
        print(f"Allocated bytes across ten stores · {result['storage']['allocatedBytes']}", file=out)
        if result['usage']['status'] != 'unavailable':
            for label, counters in (('Full UTC day', result['usage']), ('19:00–23:00 UTC', result['usage']['cleanup'])):
                print(f"\n{label}", file=out)
                for k, value in counters.items():
                    if k.endswith(('Requests', 'Errors', 'CpuP99Us')) or k in ('d1RowsRead', 'd1RowsWritten'):
                        print(f"- {k} · {value if value is not None else 'unknown'}", file=out)
        for alert in result['alerts']:
            print(f'- {alert}', file=out)
        for warning in result['warnings']:
            print(f'- {warning}', file=out)
            print('::warning::'+warning)
    qualified = False
    if dated:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as out:
            print("Release evidence · " + result["deploymentEvidence"].replace("_", " "), file=out)
            split = result["usage"].get("releaseReview") or {}
            for label in ("before", "after"):
                section = split.get(label) or {}
                print(f"- {label} deployment · continuity errors {section.get('continuityErrors')}", file=out)
        if base and result["deploymentEvidence"] == "removal_and_usage_verified":
            qualified = verified_december_pair(base, result)
    if qualified:
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf8') as out:
            print('december=verified', file=out)
    if result['phase'] == 'after' and result['evidence'] != 'removal_and_usage_verified':
        print('::warning::No joint confirmation of removal and usage. Review the evidence summary.')
    if result['usage']['status'] != 'available':
        print('::warning::Incomplete account analytics. Missing metrics are unknown, never zero.')
    if result['alerts']:
        print('::error::'+assessment(result))
        if not qualified:
            raise ValueError('Review retention evidence')
        print("::notice::Daily alert retained. Verified the earlier errors and zero new errors after rollout.")


if __name__ == '__main__':
    try:
        run()
    except Exception as exc:
        # Do not echo API responses, URLs, account IDs, database IDs or credentials.
        sys.exit(f'Retention observation incomplete ({type(exc).__name__}). Review the step summary.')
