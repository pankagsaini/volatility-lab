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
        if row['event'] == 'schedule' and (row['status'] != 'completed' or row['conclusion'] == 'success'):
            return
        if row['event'] == 'schedule' and window == 'after':
            # A completed morning report showing a real incident cannot be
            # repaired by dispatching a no-op that would mask the failure.
            name = 'd1-after-' + plan(now, cron)[1].isoformat()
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
        # A leftover can represent a missed tick, a late arrival, or a guard refusal.
        # Do not count partial disappearance as a completed cleanup.
        check(b['eligible'] == 0)
        removed += a['eligible']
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
    return doc['indices']


def evidence(report):
    """Separate the row comparison from complete account and execution evidence."""
    outcomes = report['outcomes']
    metrics = report['usage']
    if report['phase'] != 'after':
        return 'observation_only'
    if report['alerts'] or set(outcomes) != set(SYMBOLS):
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
    requests = metrics.get('retentionRequests')
    written = metrics.get('d1RowsWritten')
    removed = report.get('removed', {})
    if (type(requests) is not int or requests <= 0 or metrics.get('retentionErrors') != 0
            or set(removed) != {s for s, state in outcomes.items() if state == 'removed'}
            or any(type(n) is not int or n <= 0 for n in removed.values())):
        return 'execution_unverified'
    if type(written) is not int or written < sum(removed.values()):
        return 'usage_unverified'
    for lane, limit in ((('NIFTY', 'SENSEX'), 76), (('BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY'), 42)):
        minimum = sum((removed.get(sym, 0) + limit - 1) // limit for sym in lane)
        if minimum > min(240, requests):
            return 'execution_unverified'
    if type(metrics.get('workerRequests')) is not int or metrics['workerRequests'] < requests:
        return 'execution_unverified'
    if metrics.get('continuityErrors') != 0:
        return 'review_required'
    return 'removal_and_usage_verified'


def observe(now, cron, reader, snapshot, usage, base=None):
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
        except Exception:
            report['outcomes'][symbol] = 'unverified'
            errors.append(symbol+' missing evidence, changed protected data or pending rows')
    check(not reader.writes)
    report['probe'] = dict(queries=reader.calls, rowsRead=reader.reads, rowsWritten=reader.writes)
    # The prior full UTC date includes the entire 19:00 to 22:59 UTC cleanup window on the morning pass.
    day = (now.astimezone(timezone.utc).date()-DAY).isoformat()
    metrics = usage(reader.query, day)
    report['usage'] = metrics
    # Evening analytics describe the previous UTC day. Keep that incident
    # visible without discarding a valid, read-only baseline for tonight.
    warnings = []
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
    report['warnings'] = warnings
    report['alerts'] = errors
    report['evidence'] = evidence(report)
    return report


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
    return (f"Row comparison · {rows}. Retention Worker errors · {errors('retentionErrors')}. "
            f"Continuity Worker errors · {errors('continuityErrors')}.")


def run():
    if sys.argv[1] == 'catchup':
        return catchup(datetime.now(IST), os.environ['GH_TOKEN'])
    from .retention_proof import REVIEW_DATE, snapshot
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

    result = observe(now, cron, Reader(), inspect, usage, base)
    if target.isoformat() == REVIEW_DATE:
        result['protectedContent'] = 'row-sha256-v1'
        if phase == 'after':
            result['baselineRun'] = int(prior) if prior else None
    end = datetime.now(IST)
    check(plan(end, cron) == (phase, target))
    result.update(finished=end.isoformat(), run=int(os.environ['GITHUB_RUN_ID']))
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
            for k in ('workerRequests', 'd1RowsRead', 'd1RowsWritten', 'retentionRequests',
                      'retentionErrors', 'retentionCpuP99Us', 'continuityErrors', 'continuityCpuP99Us'):
                value = result['usage'][k]
                print(f"- {k} · {value if value is not None else 'unknown'}", file=out)
        for alert in result['alerts']:
            print(f'- {alert}', file=out)
        for warning in result['warnings']:
            print(f'- {warning}', file=out)
            print('::warning::'+warning)
    if result['phase'] == 'after' and result['evidence'] != 'removal_and_usage_verified':
        print('::warning::No joint confirmation of removal and usage. Review the evidence summary.')
    if result['usage']['status'] != 'available':
        print('::warning::Incomplete account analytics. Missing metrics are unknown, never zero.')
    if result['alerts']:
        print('::error::'+assessment(result))
        raise ValueError('Review retention evidence')


if __name__ == '__main__':
    try:
        run()
    except Exception as exc:
        # Do not echo API responses, URLs, account IDs, database IDs or credentials.
        sys.exit(f'Retention observation incomplete ({type(exc).__name__}). Review the step summary.')
