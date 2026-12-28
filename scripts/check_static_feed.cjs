// The public assets are separate from the collector and the Pages archive.
// Use the actual desk reader with no broker, fallback or authenticated calls.
'use strict';
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const reader = path.join(__dirname, '../docs/scripts/d1-feed.js');
const feed = vm.runInNewContext(fs.readFileSync(reader, 'utf8') + '\n;D1Feed');
const website = 'https://volatilitylab.in';

class DeliveryFault extends Error {}
async function checkGroup(group, context, get = fetch, clock = Date.now,
  pause = ms => new Promise(resolve => setTimeout(resolve, ms)), minimum = null) {
  const names = feed.groups[group];
  const started = clock();
  const rows = await Promise.all(names.map(async symbol => {
    const response = await get(feed.origin + '/v1/' + symbol, {
      headers: {Origin: website}, redirect: 'error', credentials: 'omit', cache: 'no-store',
      signal: AbortSignal.timeout(minimum === null ? 12000 : 5000)
    });
    if (!response.ok) {
      const code = response.status;
      throw new DeliveryFault(Number.isInteger(code) && code >= 100 && code < 600 ? 'HTTP ' + code : 'HTTP');
    }
    if (![website, '*'].includes(response.headers.get('access-control-allow-origin')))
      throw new DeliveryFault('origin');
    try { return await response.json(); }
    catch { throw new DeliveryFault('payload'); }
  }));
  const now = clock();
  for (const [i, row] of rows.entries()) {
    const expected = context.due[names[i] === 'SENSEX' ? 'BFO' : 'NFO'];
    const latest = Math.floor(expected / 60000) * 60000;
    if (row?.symbol !== names[i] || !Number.isSafeInteger(row.slot) || row.slot % 60000 || row.slot > now)
      throw new DeliveryFault('payload');
    if (!Number.isSafeInteger(expected) || row.slot < latest - 120000 ||
        (now - expected >= 120000 && row.slot !== latest) || (minimum !== null && row.slot < minimum))
      throw new DeliveryFault('overdue');
  }
  const slots = rows.map(r => r.slot), newest = Math.max(...slots), gap = newest - Math.min(...slots);
  if (gap) {
    // A read across the atomic asset switch can see two adjacent minutes.
    // Discard the entire sample. Allow one fresh group after the 5 s cache
    // lifetime, inside the existing 20 s job deadline. Never join responses.
    if (minimum !== null || gap !== 60000 || now - started > 7000 ||
        newest !== Math.floor(now / 60000) * 60000 || rows.some(r => r.day !== rows[0].day))
      throw new DeliveryFault('mixed');
    await pause(5100);
    if (clock() - started > 13000) throw new DeliveryFault('mixed');
    return checkGroup(group, context, get, clock, pause, newest);
  }
  try {
    const closed = rows.every(r => r.slot === r.session.end);
    const spec=feed.listingFor(group, rows[0].day, context.listing, context.research);
    feed.combine(group, rows, spec, now, closed);
  } catch { throw new DeliveryFault('validation'); }
  return 'ok';
}

async function inspect(context) {
  const issues = [];
  await Promise.all(Object.keys(feed.groups).map(async group => {
    try { await checkGroup(group, context); }
    catch (error) { issues.push([group, error instanceof DeliveryFault ? error.message : 'transport']); }
  }));
  return issues.sort();
}

module.exports = {checkGroup};
if (require.main === module) {
  inspect(JSON.parse(fs.readFileSync(0, 'utf8'))).then(issues => process.stdout.write(JSON.stringify(issues)));
}
