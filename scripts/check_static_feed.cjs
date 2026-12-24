// The public assets are separate from the collector and the Pages archive.
// Use the actual desk reader with no broker, fallback or authenticated calls.
'use strict';
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const reader = path.join(__dirname, '../docs/scripts/d1-feed.js');
const feed = vm.runInNewContext(fs.readFileSync(reader, 'utf8') + '\n;D1Feed');
const website = 'https://volatilitylab.in';

async function checkGroup(group, context, get = fetch, clock = Date.now) {
  const names = feed.groups[group];
  const rows = await Promise.all(names.map(async symbol => {
    const response = await get(feed.origin + '/v1/' + symbol, {
      headers: {Origin: website}, redirect: 'error', credentials: 'omit', signal: AbortSignal.timeout(12000)
    });
    if (!response.ok || ![website, '*'].includes(response.headers.get('access-control-allow-origin')))
      throw Error('Public feed unavailable');
    return response.json();
  }));
  const now = clock();
  for (const [i, row] of rows.entries()) {
    const expected = context.due[names[i] === 'SENSEX' ? 'BFO' : 'NFO'];
    const latest = Math.floor(expected / 60000) * 60000;
    if (!Number.isSafeInteger(expected) || row.slot < latest - 120000 ||
        (now - expected >= 120000 && row.slot !== latest)) throw Error('Overdue feed');
  }
  const closed = rows.every(r => r.slot === r.session.end);
  // A mixed-minute release is unusable by the browser even if each
  // individual quote is recent. Never splice the two groups to repair it.
  feed.combine(group, rows, context.listing, now, closed);
  return 'ok';
}

async function inspect(context) {
  const issues = [];
  await Promise.all(Object.keys(feed.groups).map(async group => {
    try { await checkGroup(group, context); }
    catch { issues.push(group); }
  }));
  return issues.sort();
}

module.exports = {checkGroup};
if (require.main === module) {
  inspect(JSON.parse(fs.readFileSync(0, 'utf8'))).then(issues => process.stdout.write(JSON.stringify(issues)));
}
