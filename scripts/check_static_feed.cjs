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
  let late = false;
  for (const [i, row] of rows.entries()) {
    const expected = context.due[names[i] === 'SENSEX' ? 'BFO' : 'NFO'];
    const latest = Math.floor(expected / 60000) * 60000;
    if (row?.symbol !== names[i] || !Number.isSafeInteger(row.slot) || row.slot % 60000 || row.slot > now)
      throw new DeliveryFault('payload');
    if (!Number.isSafeInteger(expected) || row.slot < latest - 180000 ||
        (now - expected >= 120000 && row.slot !== latest) || (minimum !== null && row.slot < minimum))
      throw new DeliveryFault('overdue');
    if (row.slot < latest - 120000) late = true;
  }
  const slots = rows.map(r => r.slot), newest = Math.max(...slots), gap = newest - Math.min(...slots);
  if (gap || late) {
    // An asset switch can straddle the next minute. Discard the whole group,
    // then confirm exactly once within the same budget. A retry must be
    // fresh against the original deadline and cannot go behind any first read.
    const reason = late ? 'overdue' : 'mixed';
    if (minimum !== null || gap > 60000 || now - started > 7000 ||
        rows.some(r => r.day !== rows[0].day) || context.backup?.[group] === false ||
        (now-newest >= 120000 && !late) || (late && context.backup?.[group] !== true))
      throw new DeliveryFault(reason);
    await pause(5100);
    if (clock() - started > 13000) throw new DeliveryFault(reason);
    return checkGroup(group, context, get, clock, pause, newest);
  }
  try {
    const closed = rows.every(r => r.slot === r.session.end);
    const spec=feed.listingFor(group, rows[0].day, context.listing, context.research);
    feed.combine(group, rows, spec, now, closed);
  } catch { throw new DeliveryFault('validation'); }
  // Check the broker legs themselves, even if the web envelope is valid.
  if (context.verifyPairs && rows.some(row => !frontPair(row.records[0].data)))
    throw new DeliveryFault('IV');
  return 'ok';
}

function frontPair(chain) {
  const spot = chain[0]?.underlying_spot_price;
  if (!Number.isFinite(spot) || spot <= 0 || chain.some(r => r.underlying_spot_price !== spot ||
      !Number.isFinite(r.strike_price) || r.strike_price <= 0)) return false;
  const grid=chain.map(r=>r.strike_price).sort((a,b)=>a-b);
  const hi=grid.findIndex(n=>n>=spot);
  if (new Set(grid).size !== grid.length || hi < 0 || (grid[hi] !== spot &&
      (!hi || grid.some((k,i)=>i && k-grid[i-1] < grid[hi]-grid[hi-1])))) return false;
  const atm = chain.reduce((a,b) => {
    const distance = Math.abs(a.strike_price-spot) - Math.abs(b.strike_price-spot);
    return distance < 0 || (distance === 0 && a.strike_price < b.strike_price) ? a : b;
  });
  const legs = [atm.call_options,atm.put_options];
  return chain.filter(r => r.strike_price === atm.strike_price).length === 1 &&
    legs.every(leg => typeof leg?.instrument_key === 'string' && leg.instrument_key.trim() &&
      Number.isFinite(leg.option_greeks?.iv) && leg.option_greeks.iv > 0) &&
    legs[0].instrument_key.trim() !== legs[1].instrument_key.trim();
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
