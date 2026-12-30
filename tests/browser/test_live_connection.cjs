// Offline regression of the actual browser functions and Apps Script capture path.
// Broker and Google services are fixtures; no credentials, orders, or Drive writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '../..');
const html = fs.readFileSync(path.join(root, 'docs/index.html'), 'utf8');
const gs = fs.readFileSync(process.env.COLLECTOR_SOURCE_PATH || path.join(root, 'volatility_lab/cloud/apps_script/Code.gs'), 'utf8');
assert(!gs.includes('function evaluateForwardTest_'));
const clone = value => JSON.parse(JSON.stringify(value));
let now = Date.parse('2026-11-13T03:50:00Z');
class Clock extends Date {
  constructor(...args) { super(...(args.length ? args : [now])); }
  static now() { return now; }
}
function browserFunction(name) {
  const start = html.indexOf('      function ' + name + '(');
  assert(start >= 0, name);
  const end = html.indexOf('\n      }', start);
  return html.slice(start, end + 8);
}
const web = vm.createContext({ Date: Clock, console, window: {}, B76_RISK_FREE_RATE: 0.066, B76_INV_SQRT_2PI: 1 / Math.sqrt(2 * Math.PI),
  marketCatalog: {NIFTY: [], BANKNIFTY: []}, REAL_HISTORICAL_1Y: {NIFTY: [], BANKNIFTY: []},
  activeSymbol: 'NIFTY', activeExpiryIdx: 0, lastSyncedRetrievedAt: '', loadedCloudCapture:false, liveSnapshotRequest: null,
  deskSessionDay:'2026-11-13', userSelectedExpiryManually: false, lastCloudRefresh:{kind:'idle'},
  CLOUD_EXEC_URL: 'https://example.invalid', updateMarketClock() {
    if (web.snapshotSource === 'cloud') web.showCaptureState(web.lastCloudIntegrity, true, web.liveSnapshotAccepted);
    return {isOpen:true};
  },
  loadPricingInputs: async () => {},
  populateExpiryDropdown() {}, renderActiveOptionsTab() {}, renderForwardWorkspace() {},
  setLiveCaptureIntegrity(message) { web.message = message; }
});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/trading-sessions.js'),'utf8'),web);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/snapshot-metrics.js'),'utf8'),web);
const forwardBands = vm.runInContext(fs.readFileSync(path.join(__dirname,'../../scripts/research/forward-bands.js'),'utf8')+'\nForwardBands',web);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/expiry-chain.js'),'utf8'),web);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8'),web);
for (const name of ['normPdf', 'normCdf', 'computeBlack76ParityForward', 'black76Greeks', 'black76Price',
  'black76IvDec', 'black76Iv', 'currentPricingInputs', 'relativeBookSpread', 'selectOptionPricing', 'enrichItemWithBlack76', 'liveNumber', 'liveTimestamp', 'liveBookValid',
  'liveDeltaIv', 'capturedDeltaIv','validCloudCapture','showCaptureState','combineDailyCaptures','applyClosingRisk','normalizeLiveSnapshot', 'acceptChainTimes', 'currentRow', 'snapshotRow', 'getMarketSessionState', 'isFreshValidatedCloudSnapshot', 'applyMarketSnapshot', 'rememberMarketSnapshot', 'restoreMarketSnapshot', 'syncLiveCloudSnapshot',
  'publishedLot','acceptPublishedLots','completePrimaryLots',
  'istDayAndMinute','nextTradingDay','expiryClock','researchSessionDay','selectableExpiry','syncDeskExpiry']) {
  vm.runInContext(browserFunction(name), web);
}
web.publishedLots=null;
web.acceptedChainTimes=new Map();
web.expiryCaptures=new Map();
web.AbortSignal=AbortSignal;
vm.runInContext(html.slice(html.indexOf('      async function loadPublishedSnapshot()'),
  html.indexOf('      function syncLiveCloudSnapshot(')),web);
// A saved capture replaces the waiting badge on first paint, while the live clock stays off.
{
  const stamp=new Date(now).toISOString(), elements={};
  const clock=vm.createContext({Date:Clock,activeSymbol:'NIFTY',window:{},liveTimestamp:Date.parse,
    getMarketSessionState:()=>({isOpen:true,day:'2026-11-13'}), currentRow:()=>null,liveSnapshotAccepted:false,snapshotSource:'archive',
    lastCloudRefresh:{kind:'loading'},document:{getElementById(id){return elements[id] ||= {};}},
    setLiveCaptureIntegrity(message){elements.integrity=message;}});
  for (const file of ['trading-sessions.js','desk-surface.js'])
    vm.runInContext(fs.readFileSync(path.join(root,'docs/scripts',file),'utf8'),clock);
  Object.assign(clock,{expiryCaptures:new Map(),expiryDeadline:undefined,expiryTimer:null,setTimeout(){},clearTimeout(){}});
  for (const name of ['deskExpirySession','expiryDeskRow','syncExpiryCutoff','updateMarketClock']) vm.runInContext(browserFunction(name),clock);
  const synced={ivCapturedAt:stamp,greeksAt:stamp,spotQuoteAt:stamp,snapshotId:stamp,sessionDate:'2026-11-13',
    atmEvidence:true,spot:25000,atm:25000,expiry:'2026-11-17',
    chain:[{k:25000,cKey:'call',pKey:'put',uCallIv:20,uPutIv:21,cQuoteAt:stamp,pQuoteAt:stamp}]};
  clock.updateMarketClock();
  assert.match(elements.integrity,/Awaiting option capture/);
  clock.snapshotSource='saved';
  clock.currentRow=()=>({ivCapturedAt:stamp,spotQuoteAt:stamp});
  clock.updateMarketClock();
  assert.equal(elements.integrity,'Quotes not live');
  assert.match(elements.snapshotAsOf.textContent,/13 Nov 2026/);
  assert.match(elements.marketClockText.textContent,/quotes not live/);
  clock.currentRow=()=>({ivCapturedAt:stamp,spotQuoteAt:stamp,atmEvidence:false});
  clock.snapshotSource='cloud';
  clock.liveSnapshotAccepted=true;
  clock.updateMarketClock();
  assert.match(elements.integrity,/ATM option evidence incomplete/);
  assert.match(elements.marketClockText.textContent,/quotes not live/);
  clock.showCaptureState=()=>{};
  clock.lastCloudIntegrity={};
  clock.currentRow=()=>synced;
  clock.updateMarketClock(new Date(now+59000));
  assert.equal(elements.marketClockText.textContent,'Live quotes');
  assert.match(elements.snapshotAsOf.textContent,/^Captured · /);
  clock.updateMarketClock(new Date(now+60000));
  assert.match(elements.marketClockText.textContent,/quotes not live/);
  assert.match(elements.snapshotAsOf.textContent,/^Snapshot · /);
  clock.window.IndexPilot={keys:{NIFTY:true},statusFor:()=>({verified:true})};
  clock.updateMarketClock(new Date(now+60000));
  assert.equal(elements.integrity,'Quotes not live');
  clock.getMarketSessionState=()=>({isOpen:false,status:'Market closed'});
  clock.updateMarketClock(new Date(now+60000));
  assert.equal(elements.integrity,'');
  assert.match(elements.snapshotAsOf.textContent,/^Snapshot · /);
  clock.getMarketSessionState=()=>({isOpen:false,status:'Market closed',lastClosed:'2099-01-02'});
  clock.updateMarketClock(new Date(now+60000));
  assert.match(elements.snapshotAsOf.textContent,/^Latest session missing · /);
  delete clock.window.IndexPilot;
  clock.getMarketSessionState=()=>({isOpen:true,day:synced.sessionDate});
  for(const extra of [{atmEvidence:undefined},{spotQuoteAt:new Date(now-60000).toISOString()},
      {ivCapturedAt:new Date(now+1).toISOString()}]) {
    clock.currentRow=()=>({...synced,...extra});
    clock.updateMarketClock(new Date(now));
    assert.match(elements.marketClockText.textContent,/quotes not live/);
  }
  Object.assign(clock,{activeResTab:'zerodte',deskSessionDay:'2026-11-13',
    marketCatalog:{NIFTY:[{expiry:'2026-11-17'}]}});
  clock.updateMarketClock();
  assert.match(elements.marketClockText.textContent,/No listed 0DTE/);
  assert.equal(elements.integrity,'');
  clock.marketCatalog.NIFTY.push({expiry:clock.deskSessionDay});
  clock.updateMarketClock();
  assert.match(elements.integrity,/Awaiting option capture/);
  assert.match(elements.marketClockText.textContent,/quotes not live/);
}
vm.runInContext(fs.readFileSync(path.join(root,'docs/scripts/eod-desk.js'),'utf8'),web);
web.eod = vm.runInContext('createEodDesk({clock:expiryClock})',web);
web.pricingInputs = {schema:1,rate:{model_rate:.066,source:'https://www.rbi.org.in/',sha256:'a'.repeat(64),yield_percent:100*Math.expm1(0.066*91/365)*365/91,checked_at:new Date(now).toISOString()},
  dividends:Object.fromEntries(['NIFTY','BANKNIFTY'].map((s,i)=>[s,{model_yield:.0142,sha256:'b'.repeat(64),yield_percent:1.42,checked_at:new Date(now).toISOString(),as_of:'2026-10-30',source:'https://www.niftyindices.com/Factsheet/'+(i?'ind_nifty_bank.pdf':'ind_nifty50.pdf')}]))};
// Compile every inline script, including the large generated data section.
for (const [, attributes, script] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
  if (/application\/(?:ld\+)?json/.test(attributes)) JSON.parse(script);
  else new vm.Script(script);
}
const webAppUrl = html.match(/var CLOUD_EXEC_URL = '([^']+)'/)[1];
const syncConfig = JSON.parse(fs.readFileSync(path.join(root,'volatility_lab/cloud/apps_script/sync_config.json'),'utf8'));
assert.equal(syncConfig.web_app_url,webAppUrl,'Frontend and default collector deployment must match');

function candles() {
  let close = 25000;
  const rows = [];
  for (let i = 70; i >= 0; i--) {
    const date = new Date(now - i * 86400000);
    if ([0, 6].includes(date.getUTCDay())) continue;
    close *= Math.exp(rows.length % 2 ? 0.007 : -0.007);
    rows.push([date.toISOString().slice(0, 10) + 'T00:00:00+05:30', close, close, close, close, 100, 0]);
  }
  return rows.reverse(); // Real API returns newest first, including possible current-day input.
}
function rawChain(sym, expiry, spot = sym === 'NIFTY' ? 25000 : 60000) {
  const step = sym === 'NIFTY' ? 50 : 100;
  const rows = [];
  for (let k = spot - step * 16; k <= spot + step * 16; k += step) {
    const row = { expiry, strike_price: k, underlying_spot_price: spot,
      underlying_key: sym === 'NIFTY' ? 'NSE_INDEX|Nifty 50' : 'NSE_INDEX|Nifty Bank' };
    for (const [side, call] of [['call_options', true], ['put_options', false]]) {
      row[side] = { instrument_key: 'NSE_FO|' + sym + k + (call ? 'C' : 'P'),
        option_greeks: {iv: 20, delta: call ? 0.5 : -0.5},
        market_data: {ltp: 999, bid_price: 998, ask_price: 1000, bid_qty: 1000, ask_qty: 1000} };
    }
    rows.push(row);
  }
  return rows;
}
const properties = new Map();
const cache = new Map();
const cloud = vm.createContext({ Date: Clock, console: {log() {}}, Utilities: {
  formatDate(d, tz, format) {
    const iso = new Date(d.getTime() + 19800000).toISOString();
    if (format === 'yyyy-MM-dd') return iso.slice(0, 10);
    if (format === 'HH' || format === 'H') return iso.slice(11, 13);
    if (format === 'mm' || format === 'm') return iso.slice(14, 16);
    if (format === 'HHmmss') return iso.slice(11, 19).replaceAll(':', '');
    return iso.slice(11, 16);
  }
}});
vm.runInContext(gs, cloud);
cloud.safeError_ = error => String(error.stack || error);
cloud.props_ = () => ({getProperty: key => properties.get(key) || null,
  getProperties: () => Object.fromEntries(properties),
  setProperty: (key, val) => properties.set(key, val)});
cloud.scriptCache_ = () => ({get: key => cache.get(key), put: (k, v) => cache.set(k, v), remove: k => cache.delete(k)});
cloud.marketClosed_ = () => false;
cloud.marketWindow_ = () => ({closed: false, startMins: 555, endMins: 940});
cloud.catalogue_ = () => ({day:cloud.day_(new Date(now)), indices: {
  NIFTY: {futures: [], option_expiries: ['2026-11-17']},
  BANKNIFTY: {futures: [], option_expiries: ['2026-11-23']}
}});
cloud.save_ = () => 'fixture-report';
let mode = 'valid';
const keysToOptions = new Map();
cloud.apiAll_ = requests => requests.map(req => {
  let data;
  if (req.label.startsWith('risk:')) {
    if (mode === 'no-history') return {...req, error: 'Broker HTTP 503'};
    data = {candles: candles()};
  } else if (req.label === 'quotes') {
    data = Object.fromEntries(req.params.instrument_key.split(',').map((key, i) => [String(i),
      {instrument_token: key, timestamp: new Date(now).toISOString(), last_price: key.endsWith('50') ? 25000 : key.endsWith('Bank') ? 60000 : 15}]));
  } else if (req.path === '/v2/option/chain') {
    const [sym, exp] = req.label.split('|');
    data = rawChain(sym, exp);
    for (const r of data) for (const side of ['call_options', 'put_options']) keysToOptions.set(r[side].instrument_key, {r, side});
  } else {
    assert(req.params.instrument_key.split(',').length <= 500);
    assert(('https://api.upstox.com' + req.path + '?instrument_key=' + encodeURIComponent(req.params.instrument_key)).length < 2082);
    data = Object.fromEntries(req.params.instrument_key.split(',').map(key => {
      const {r, side} = keysToOptions.get(key);
      const years = (Date.parse(r.expiry + 'T15:30:00+05:30') - now) / (365 * 86400000);
      const px = web.black76Price(r.underlying_spot_price, r.strike_price, years, 0.066, 0.20, side === 'call_options');
      return [key, {instrument_token: key, timestamp: mode === 'no-times' ? null : new Date(now - (mode === 'stale' ? 300000 : 1000)).toISOString(),
        last_trade_time: '1000000000000', last_price: px, volume: 10000, oi: 10000,
        depth: {buy: [{price: Math.max(0.01, px - 0.1), quantity: 1000}], sell: [{price: px + 0.1, quantity: 1000}]}}];
    }));
  }
  return {...req, data};
});

// Charge actual simulated elapsed time and exercise the minute trigger's admission checks.
{
  const day = '2026-11-13';
  const midnight = Date.parse(day + 'T00:00:00+05:30');
  const settings = new Map();
  let stamp, minute, captureMs, lockedUsage, lockCalls, failAt;
  const attempts = [];
  class SchedulerClock extends Date {
    constructor(...args) { super(...(args.length ? args : [stamp])); }
    static now() { return stamp; }
  }
  const props = {getProperty: key => settings.get(key) || null,
    setProperty: (key, value) => settings.set(key, value), setProperties: obj => Object.entries(obj).forEach(([k,v])=>settings.set(k,v)), deleteProperty: key => settings.delete(key)};
  const initialWindow = {windowStartMs: midnight, windowEndMs: midnight + 86400000, ms: 0};
  const budgetAt = minutes => settings.set('RUNTIME_BUDGET', JSON.stringify({...initialWindow, ms: minutes * 60000}));
  const scheduler = vm.createContext({Date: SchedulerClock, Utilities: {formatDate: () => '5'},
    LockService: {getUserLock:()=>({waitLock(){},releaseLock(){}}), getScriptLock: () => ({tryLock() {
      lockCalls++;
      if (lockedUsage !== null) budgetAt(lockedUsage);
      return true;
    }, releaseLock() {}})}});
  vm.runInContext(gs, scheduler);
  scheduler.props_ = () => props;
  scheduler.day_ = () => day;
  scheduler.minute_ = () => minute;
  scheduler.marketClosed_ = () => false;
  scheduler.capture_ = mode => {
    assert.equal(mode, 'snapshot');
    attempts.push(minute);
    stamp += captureMs;
    return {status: minute === failAt ? 'partial' : 'complete'};
  };
  function reset(duration = 10000) {
    settings.clear();
    settings.set('SCHEDULE_MODE', 'intraday');
    settings.set('MARKET_CALENDAR', JSON.stringify({year:'2026', checked:day, closed:[], special:{}}));
    attempts.length = 0;
    captureMs = duration;
    lockedUsage = null;
    lockCalls = 0;
    failAt = null;
    budgetAt(0);
  }
  function tick(slot) {
    minute = slot;
    stamp = midnight + slot * 60000;
    scheduler.scheduledCapture();
  }
  function regularSession() {
    for (let slot = 554; slot <= 941; slot++) tick(slot);
  }
  // Re-enter the worker like two timer invocations while the first fetch is stuck.
  reset();
  tick(624); // last complete minute before the stall
  const originalLock = scheduler.LockService.getScriptLock;
  const originalCapture = scheduler.capture_;
  let held = false, starts = 0;
  scheduler.LockService.getScriptLock = () => ({
    tryLock() { if (held) return false; held=true; return true; },
    releaseLock() { assert(held); held=false; }
  });
  scheduler.capture_ = (mode, deferReceipt) => {
    assert(!held, 'broker and Drive work must not block later triggers');
    assert.equal(deferReceipt, true);
    const at = minute;
    if (++starts === 1) {
      tick(at); // concurrent delivery for this slot
      assert.equal(starts,1);
      tick(at+1);
    }
    return {status:'complete',day,file_id:'capture-'+at};
  };
  tick(625);
  assert.equal(starts,2);
  assert.equal(settings.get('LAST_SNAPSHOT_SLOT'),day+'|71');
  assert.equal(settings.get('SNAPSHOT_GAP_DAY'), day);
  assert(settings.get('SNAPSHOT_GAP').startsWith(day+'|69 to '+day+'|71 detected '));
  assert.equal(settings.get('LATEST_SNAPSHOT_FILE_ID'),'capture-626');
  assert.equal(JSON.parse(settings.get('LAST_SNAPSHOT')).file_id,'capture-626');
  assert(!held);
  scheduler.LockService.getScriptLock = originalLock;
  scheduler.capture_ = originalCapture;

  reset();
  regularSession();
  assert.deepEqual(attempts, Array.from({length:386}, (_, i) => 555 + i), 'normal work covers every market minute');
  assert.equal(JSON.parse(settings.get('RUNTIME_BUDGET')).ms, 386 * captureMs);

  reset(17500);
  regularSession();
  assert(attempts.length < 386, 'expensive workload reaches the guard');
  assert(!attempts.includes(914), 'ordinary captures pause under pressure');
  assert(attempts.includes(915), '15:15 exit gets a snapshot');
  assert(attempts.includes(940), '15:40 closing snapshot still has a budget');
  assert.equal(attempts.at(-1), 940);
  assert.equal(JSON.parse(settings.get('RUNTIME_BUDGET')).ms, attempts.length * captureMs);

  reset();
  budgetAt(82);
  tick(914);
  failAt = 915;
  assert.throws(() => tick(915), /Capture incomplete/);
  assert.equal(settings.has('LAST_SNAPSHOT_SLOT'), false);
  tick(916);
  assert.deepEqual(attempts, [915, 916], 'a partial exit does not block the next real capture');
  assert.equal(settings.get('LAST_SNAPSHOT_SLOT'), day + '|361');
  budgetAt(83.5);
  tick(939);
  tick(940);
  assert.deepEqual(attempts, [915, 916, 940], 'closing book keeps its reserve');

  reset();
  budgetAt(82);
  tick(914);
  assert.equal(lockCalls, 0);
  tick(916);
  assert.deepEqual(attempts, [916], 'a late trigger records only the actual minute');
  assert.equal(settings.get('LAST_SNAPSHOT_SLOT'), day + '|361');
  budgetAt(83.5);
  tick(939);
  budgetAt(85);
  tick(940);
  assert.equal(lockCalls, 2, 'only the admitted minute takes a reservation and publication lock');

  reset();
  budgetAt(81);
  lockedUsage = 82;
  tick(914);
  lockedUsage = 83.5;
  tick(915);
  lockedUsage = 85;
  tick(940);
  assert.deepEqual(attempts, [], 'each threshold is checked again after acquiring the lock');

  reset();
  settings.set('COLLECTOR_RUNTIME_MINUTES', '3');
  budgetAt(1.5);
  tick(914);
  tick(915);
  budgetAt(2.25);
  tick(939);
  tick(940);
  assert.deepEqual(attempts, [915, 940], 'small operator limits preserve proportional milestone budgets');

  for (const [open, close, exit] of [[600, 720, 705], [1080, 1140, 1080]]) {
    reset();
    settings.set('SPECIAL_SESSIONS_JSON', JSON.stringify({[day]:{startMins:open, endMins:close}}));
    budgetAt(82);
    tick(exit - 1);
    tick(exit);
    budgetAt(83.5);
    tick(close - 1);
    tick(close);
    tick(close + 1);
    assert.deepEqual(attempts, [exit, close], 'special session uses its own exit and closing time');
  }
  reset();
  const policy = () => scheduler.runtimePolicy_(props);
  for (const value of ['200', 'invalid', '-1', '0', '2.5']) {
    settings.set('COLLECTOR_RUNTIME_MINUTES', value);
    assert.equal(policy().total_minutes, 85);
  }
  settings.set('COLLECTOR_RUNTIME_MINUTES', '60');
  assert.equal(policy().snapshot_minutes, 60);
  settings.set('COLLECTOR_RUNTIME_MINUTES', '3');
  assert.equal(policy().snapshot_minutes, 3);
  settings.set('COLLECTOR_QUOTA_TIER', 'verified_workspace');
  settings.set('COLLECTOR_RUNTIME_MINUTES', '360');
  assert.equal(policy().snapshot_minutes, 355);
  assert.equal(policy().total_minutes, 355);
  settings.set('COLLECTOR_QUOTA_TIER', 'workspace');
  assert.equal(policy().total_minutes, 85);

  // A fixed daily reset would lose yesterday afternoon's runtime at today's open.
  reset();
  const prior = midnight - 86400000;
  settings.set('RUNTIME_BUDGET', JSON.stringify({buckets:[[prior + 550*60000, 3000], [prior + 900*60000, 82*60000]]}));
  tick(555);
  assert.deepEqual(attempts, []);
  assert.equal(JSON.parse(settings.get('RUNTIME_BUDGET')).ms, 82*60000);
  tick(905);
  assert.deepEqual(attempts, [905]);
  assert.equal(JSON.parse(settings.get('RUNTIME_BUDGET')).ms, captureMs);

  reset();
  budgetAt(82);
  scheduler.minute_ = () => { stamp += 200; return minute; };
  tick(914); // Paused ticks are still trigger executions.
  scheduler.watchdogWorker_ = () => { stamp += 1200; throw Error('monitor failed'); };
  assert.throws(() => scheduler.scheduledWatchdog(), /monitor failed/);
  assert.equal(JSON.parse(settings.get('RUNTIME_BUDGET')).ms, 82*60000 + 1400);
  tick(915);
  assert.deepEqual(attempts,[915]);
  assert.equal(JSON.parse(settings.get('RUNTIME_BUDGET')).ms, 82*60000 + 1600 + captureMs);
}
// The exchange schedule wins during a broker outage. An unlisted weekend can recover
// from a failed premarket lookup without treating ordinary weekends as open.
{
  let stamp, reads = 0, available = false, attempts = [];
  class CalendarClock extends Date {
    constructor(...args) {super(...(args.length ? args : [stamp]));}
    static now() {return stamp;}
  }
  const state = new Map([['SCHEDULE_MODE','intraday']]);
  const properties = {getProperty:k=>state.get(k) || null, setProperty:(k,v)=>state.set(k,v), setProperties:obj=>Object.entries(obj).forEach(([k,v])=>state.set(k,v)), deleteProperty:k=>state.delete(k)};
  const sessionDate = '2026-11-21';
  const start = Date.parse(sessionDate + 'T14:20:00+05:30'), end = Date.parse(sessionDate + 'T15:40:00+05:30');
  const calendar = vm.createContext({Date:CalendarClock, console:{log(){}}, LockService:{
    getUserLock:()=>({waitLock(){},releaseLock(){}}),
    getScriptLock:()=>({tryLock:()=>true,releaseLock(){}})}, Utilities:{formatDate(d,tz,f) {
      const ist = new Date(d.getTime()+19800000);
      if (f === 'u') return String(ist.getUTCDay() || 7);
      if (f === 'H') return String(ist.getUTCHours());
      if (f === 'm') return String(ist.getUTCMinutes());
      return ist.toISOString().slice(0,10);
    }}, UrlFetchApp:{fetch() {
      reads++;
      return {getResponseCode:()=>available ? 200 : 503, getContentText:()=>JSON.stringify({status:'success',data:[
        {date:sessionDate, holiday_type:'SPECIAL_TIMING', open_exchanges:[{exchange:'NFO',start_time:start,end_time:end}]},
        {date:'2026-11-27',holiday_type:'TRADING_HOLIDAY',closed_exchanges:['NFO']},
        {date:'2026-11-23',holiday_type:'SPECIAL_TIMING',open_exchanges:[{exchange:'NFO',
          start_time:Date.parse('2026-11-23T14:20:00+05:30'),end_time:Date.parse('2026-11-23T15:40:00+05:30')}]}
      ]})};
    }}});
  vm.runInContext(gs,calendar);
  calendar.props_ = () => properties;
  calendar.capture_ = mode => {attempts.push(mode);return {status:'complete'};};
  const run = (day,time) => {stamp=Date.parse(day+'T'+time+':41+05:30');calendar.scheduledCapture();};
  run('2026-11-08','14:19'); run('2026-11-08','14:20');
  assert.deepEqual(attempts,['snapshot']); assert.equal(reads,0);
  run('2026-11-10','09:15');
  assert.deepEqual(attempts,['snapshot'],'annual NSE holiday stays closed during outage');
  run('2026-11-16','09:15');
  assert.deepEqual(attempts,['snapshot','snapshot'],'annual NSE calendar allows normal weekdays');
  run(sessionDate,'07:00'); const failedAttempts = reads;
  run(sessionDate,'07:01'); assert.equal(reads,failedAttempts);
  run(sessionDate,'14:14');
  assert.match(state.get('COLLECTOR_STATUS'),/Weekend session unverified/);
  available = true;
  run(sessionDate,'14:18'); assert.deepEqual(attempts,['snapshot','snapshot']);
  run(sessionDate,'14:20'); assert.deepEqual(attempts,['snapshot','snapshot','snapshot']);
  assert.equal(JSON.parse(state.get('MARKET_CALENDAR')).special[sessionDate].start_time,start);
  assert.equal(state.has('MARKET_CALENDAR_RETRY_AT'),false);
  run('2026-11-23','09:15');
  assert.deepEqual(attempts,['snapshot','snapshot','snapshot'],'a known weekday special cannot start at the normal open');
  available = false;
  run('2026-11-27','09:15');
  assert.deepEqual(attempts,['snapshot','snapshot','snapshot'],'saved later NSE closure survives broker outage');
  run('2026-11-28','14:20');
  assert.deepEqual(attempts,['snapshot','snapshot','snapshot'],'unknown weekend remains closed');
}

// Only the front listed expiry gets additional wings at the three paper decision clocks.
{
  let minute;
  const ctx = vm.createContext({Date:Clock, console});
  vm.runInContext(gs,ctx);
  ctx.minute_ = () => minute;
  ctx.quoteStrikes_ = () => new Set([100]);
  const captured = [];
  ctx.apiAll_ = requests => {captured.push(...requests.flatMap(r=>r.params.instrument_key.split(',')));return [];};
  const dates = ['2026-11-17','2026-11-23'];
  for (minute of [559,560,565,566,915]) {
    captured.length = 0;
    const records = dates.map(expiry=>({label:'NIFTY|'+expiry,retrieved_at:new Date(now).toISOString(),
      data:[100,200].map(strike=>({strike_price:strike,call_options:{instrument_key:expiry+':'+strike}}))}));
    ctx.enrichSnapshotInputs_({records,catalogue:{indices:{NIFTY:{option_expiries:dates}}}},now,false);
    assert.equal(captured.includes(dates[0]+':200'),[560,565,915].includes(minute));
    assert(!captured.includes(dates[1]+':200'));
  }
}

// Exercise the real enrichment loop independently of the capture fixtures.
{
  const batching = vm.createContext({Date: Clock, console, Utilities: {
    sleep(ms) { now += ms; }
  }});
  vm.runInContext(gs, batching);
  batching.scriptCache_ = () => ({get: () => JSON.stringify(candles())});
  batching.day_ = () => '2026-11-12';
  const initialNow = now;
  for (const count of [0, 1, 40, 41, 80, 81]) {
    const starts = [], groups = [], seen = [];
    batching.apiAll_ = requests => {
      starts.push(now); groups.push(requests.length);
      return requests.map(req => {
        const keys = req.params.instrument_key.split(',');
        assert(keys.length <= 500);
        assert(('https://api.upstox.com' + req.path + '?instrument_key=' + encodeURIComponent(req.params.instrument_key)).length < 2082);
        seen.push(...keys);
        return {...req, data: Object.fromEntries(keys.map(key => [key, {
          instrument_token: key, timestamp: new Date(now).toISOString(),
          depth: {buy: [{price: 1, quantity: 1}], sell: [{price: 2, quantity: 1}]}
        }]))};
      });
    };
    // Long keys force exactly one full-quote URL per key, covering group edges.
    const options = Array.from({length: count}, (_, i) => ({instrument_key: 'NSE_FO|' + i + 'x'.repeat(900), market_data: {ltp: 7}}));
    const report = {day: '2026-11-13', errors: [], records: [{
      label: 'NIFTY|2026-11-17', retrieved_at: new Date(now).toISOString(),
      data: options.map(o => ({call_options: o, put_options: o}))
    }]};
    batching.enrichSnapshotInputs_(report, now, true);
    assert.deepEqual(seen, options.map(o => o.instrument_key), 'every unique leg gets a full quote');
    assert(groups.every(size => size <= 40));
    assert.equal(groups.length, Math.ceil(count / 40));
    starts.slice(1).forEach((start, i) => assert(start - starts[i] >= 1000));
    options.forEach((o, i) => assert.equal(o.market_data.quote_timestamp, new Date(starts[Math.floor(i / 40)]).toISOString()));
  }
  now = initialNow;
}

async function main() {
  await require('./test_quote_clock.cjs')();
  // Exercise capture_ itself through the data-only collector, with documented response shapes.
  const report = cloud.capture_('snapshot');
  const status = JSON.parse(properties.get('LAST_SNAPSHOT'));
  for (const field of ['fetch_seconds', 'archive_seconds']) {
    assert.equal(typeof status[field], 'number');
    assert.equal(status[field], report[field]);
  }
  assert.equal(report.status, 'complete', JSON.stringify(report.errors));
  assert(!Object.keys(report).some(k=>k.startsWith('forward_')));
  assert(!Object.keys(status).some(k=>k.startsWith('forward_')));
  assert.equal(report.risk_metrics, undefined);
  assert.equal(report.prior_daily_candles, undefined);
  const risk = {hv10:11, hv20:13, hv30:15, as_of:'2026-11-12', units:'annualized_percent'};
  web.window.VL_PUBLIC_STATE = {forecasts:{NIFTY:{closing_risk:risk},BANKNIFTY:{closing_risk:risk}}};
  assert.deepEqual(['2026-07-31','2026-08-03','2026-12-07'].map(cloud.regularCloseMinutes_),[930,940,945]);
  assert.equal(cloud.indexExpiryMillis_('2026-12-08'),Date.parse('2026-12-08T15:30:00+05:30'));
  assert.equal(cloud.indexExpiryMillis_('2026-11-17'),Date.parse('2026-11-17T15:40:00+05:30'));
  assert.deepEqual(Array.from(vm.runInContext("[SPECIAL_SESSIONS['2026-11-08'].startMins,SPECIAL_SESSIONS['2026-11-08'].endMins]",cloud)),[860,940]);
  const longChain = rawChain('NIFTY','2026-11-17');
  longChain.forEach((r,i) => {
    r.call_options.option_greeks.delta = (33-i)/34;
    r.put_options.option_greeks.delta = -(i+1)/34;
  });
  const selected = cloud.quoteStrikes_({label:'NIFTY|2026-11-17',data:longChain});
  assert(selected.has(25000) && selected.has(24500) && selected.has(25500));
  assert(selected.size < longChain.length);
  const currentCatalogue = cloud.catalogue_;
  cloud.catalogue_ = () => ({...currentCatalogue(),day:'2000-01-01'});
  const fallbackCapture = cloud.capture_('snapshot');
  assert.equal(fallbackCapture.status,'partial');
  assert(fallbackCapture.records.length > 0);
  assert.equal(fallbackCapture.errors.find(e => e.item === 'catalogue').catalogue_day,'2000-01-01');
  cloud.catalogue_ = currentCatalogue;
  const enrich = cloud.enrichSnapshotInputs_;
  cloud.enrichSnapshotInputs_ = () => {throw new Error('fixture enrichment failure');};
  const rawOnly = cloud.capture_('snapshot');
  assert.equal(rawOnly.status,'complete'); assert.equal(rawOnly.enrichment_status,'failed');
  assert.equal(rawOnly.option_book_coverage.NIFTY.usable_legs,0);
  assert.equal(rawOnly.option_book_coverage.BANKNIFTY.usable_legs,0);
  assert(!('forward_test_status' in rawOnly)); assert.equal(rawOnly.records[1].data[0].call_options.market_data.ltp,999);
  cloud.enrichSnapshotInputs_ = enrich;
  cloud.ContentService = {MimeType:{JSON:'json'},createTextOutput:text => ({setMimeType:() => JSON.parse(text)})};
  cloud.DriveApp = {getFileById: () => ({getSize: () => 128, getBlob: () => JSON.stringify(report)})};
  cloud.Utilities.ungzip = blob => ({getDataAsString: () => blob});
  properties.set('LATEST_SNAPSHOT_FILE_ID',status.file_id);
  assert.equal(cloud.doGet({parameter:{since:status.retrieved_at}}).unchanged,true);
  properties.set('LATEST_SNAPSHOT_FILE_ID','different-file');
  const differentPointer = cloud.doGet({parameter:{since:status.retrieved_at}});
  assert.equal(differentPointer.unchanged, undefined);
  assert.equal(differentPointer.retrieved_at, report.retrieved_at);
  const anchorProps = new Map();
  const localProps = {getProperty:k=>anchorProps.get(k), setProperty:(k,v)=>anchorProps.set(k,v)};
  const anchorRec = {label:'NIFTY|2026-11-17',data:rawChain('NIFTY','2026-11-17')};
  const anchorReport = {day:'2026-11-13',records:[anchorRec],pending:[],errors:[]};
  cloud.attachStraddleAnchors_(anchorReport,localProps);
  assert.equal(anchorRec.straddle_anchor_strike,25000);
  const savedAnchors = anchorProps.get('SESSION_STRADDLE_ANCHORS');
  anchorRec.data = rawChain('NIFTY','2026-11-17',27500);
  anchorRec.data.push(rawChain('NIFTY','2026-11-17',25000)[16]);
  anchorRec.data.forEach(row=>{row.underlying_spot_price=27500;});
  anchorReport.errors.push({reason:'partial'});
  cloud.attachStraddleAnchors_(anchorReport,localProps);
  assert.equal(anchorProps.get('SESSION_STRADDLE_ANCHORS'),savedAnchors);
  assert.equal(anchorRec.straddle_anchor_strike,25000);
  assert(cloud.quoteStrikes_(anchorRec,null).has(25000));
  anchorReport.day = '2026-11-16';anchorReport.errors=[];
  cloud.attachStraddleAnchors_(anchorReport,localProps);
  assert.equal(anchorRec.straddle_anchor_strike,27500);
  assert.equal(report.records[1].straddle_history, undefined);
  const priorSave = cloud.save_;
  cloud.save_ = () => { throw Error('archive write failed'); };
  assert.throws(() => cloud.capture_('snapshot'), /archive write failed/);
  cloud.save_ = priorSave;
  const firstOption = report.records[1].data.find(r => r.strike_price === 25000).call_options.market_data;
  assert.equal(firstOption.quote_timestamp, new Date(now - 1000).toISOString());
  assert.notEqual(firstOption.ltp, 999, 'timestamp must travel with its own book');
  assert.equal(report.records[1].data.find(r => r.strike_price === 25000).call_options.chain_market_data.ltp, 999);
  for (const failure of ['stale', 'no-times', 'no-history']) {
    mode = failure; cache.clear();
    const invalid = cloud.capture_('snapshot');
    assert(!('forward_test_ledger' in invalid));
    assert.equal(invalid.status,'complete','Keep raw observations even when execution inputs are missing');
  }
  mode = 'valid';
  const display = {NIFTY:[{d:'2026-11-13',iv:20,closingEstimate:{iv:21}}],BANKNIFTY:[]};
  assert.equal(web.applyClosingRisk(display,{'2026-11-13':{NIFTY:[26000,11,15,17,16]}}),true);
  assert.equal(display.NIFTY[0].iv,20);
  assert.equal(display.NIFTY[0].closingEstimate.iv,21);
  assert.equal(display.NIFTY[0].h30,17);
  assert.equal(display.NIFTY[0].hvCloseDate,'2026-11-13');
  // Replay two sessions with new ATM, chain prices and expiry membership.
  report.capture_integrity = {age_seconds: 0};
  // A missed historical slot must not reject a later complete, fresh snapshot.
  report.capture_integrity.snapshot_gap = '2026-11-13|124 to 2026-11-13|126 detected earlier';
  assert.equal(web.isFreshValidatedCloudSnapshot(report), true);
  for (const invalid of [
    {...report, status:'partial'},
    {...report, nfo_session_validated:false},
    {...report, retrieved_at:new Date(now-121000).toISOString()},
    {...report, capture_integrity:{...report.capture_integrity,age_seconds:121}},
  ]) assert.equal(web.isFreshValidatedCloudSnapshot(invalid),false,'Current validity gates remain enforced');
  web.REAL_HISTORICAL_1Y = {NIFTY: [{d:'2026-11-12', c:24900, iv:17, h10:14, h30:15}], BANKNIFTY: []};
  const oldHistory = clone(web.REAL_HISTORICAL_1Y.NIFTY[0]);
  web.fetch = async () => ({ok: true, json: async () => report});
  assert.equal(await web.syncLiveCloudSnapshot(true), true);
  assert.deepEqual(clone(web.REAL_HISTORICAL_1Y.NIFTY[0]), oldHistory);
  const previous = web.marketCatalog.NIFTY[0];
  assert.equal(previous.snapshotId, report.retrieved_at);
  // A slow sibling must not change this contract's five-second pricing window.
  {
    const late=clone(report);
    const chain=late.records.find(r=>r.label==='NIFTY|'+previous.expiry);
    const quotes=late.records.find(r=>r.label==='quotes');
    const original=quotes.retrieved_at;
    quotes.receivedBySymbol={NIFTY:original};
    quotes.retrieved_at=late.retrieved_at=new Date(Date.parse(late.retrieved_at)+6200).toISOString();
    const item=web.normalizeLiveSnapshot(late).catalog.NIFTY[0];
    assert.equal(item.snapshotId,late.retrieved_at);
    assert.equal(item.pricingReceiptAt,Math.max(Date.parse(original),Date.parse(chain.retrieved_at)));
    assert(item.pricingReceiptAt<Date.parse(item.snapshotId)-5000);
  }
  assert.equal(previous.lotSize,null);
  assert.equal(previous.b76AtmIv,null,'No pricing from a book with unknown executable lot size');
  assert.equal(previous.brokerAtmIv, 20);
  assert.equal(previous.kind,'Listed','An empty futures list cannot identify a weekly');
  assert.equal(web.REAL_HISTORICAL_1Y.NIFTY.at(-1).iv, 20);
  assert.equal(web.REAL_HISTORICAL_1Y.NIFTY.at(-1).ivSource, 'Upstox option_greeks.iv');
  // A static response can arrive on either side of the live quote, including
  // after a newer quote is on screen. Never use its prices to complete the book.
  {
    const original=web.marketCatalog, stamp=web.lastSyncedRetrievedAt;
    const history=clone(web.REAL_HISTORICAL_1Y), expiry=previous.expiry;
    const publication=clone(report);
    publication.day=previous.sessionDate;
    publication.catalogue={day:publication.day,indices:{NIFTY:{
      option_expiries:[expiry],option_lot_sizes:{[expiry]:65},
      futures:['2026-11-23','2026-12-29','2027-01-25'].map((expiry,i)=>({expiry,instrument_key:'NSE_FO|'+(7000+i)}))}}};
    const load=async payload=>{
      web.fetch=async()=>({ok:true,json:async()=>payload});
      await web.loadPublishedSnapshot();
    };
    const live=clone(report);
    live.catalogue=clone(publication.catalogue);
    delete live.catalogue.indices.NIFTY.option_lot_sizes;
    const read=()=>web.normalizeLiveSnapshot(live).catalog;
    const row=()=>web.marketCatalog.NIFTY.find(r=>r.expiry===expiry);
    try {
      web.marketCatalog=read();
      assert.equal(row().lotSize,null);
      const originalPrice=row().brokerAtmIv, chainTime=row().ivCapturedAt;
      for (const invalid of [{status:'partial'},{provider:'Other'},{day:'2000-01-01'}]) {
        await load({...publication,...invalid});
        assert.equal(row().lotSize,null);
      }
      const older={...publication,retrieved_at:new Date(Date.parse(stamp)-1000).toISOString()};
      await load(older);
      assert.equal(row().lotSize,65);
      assert(row().b76AtmIv > 19 && row().b76AtmIv < 21);
      assert.equal(row().snapshotId,stamp);
      assert.equal(row().ivCapturedAt,chainTime);
      assert.equal(row().brokerAtmIv,originalPrice);
      assert.equal(web.lastSyncedRetrievedAt,stamp);
      assert.deepEqual(clone(web.REAL_HISTORICAL_1Y),history);
      assert.equal(web.completePrimaryLots(),false,'Redelivery is idempotent');
      web.publishedLots=null;
      web.marketCatalog={};
      await load(publication);
      web.marketCatalog=read();
      assert.equal(row().lotSize,65,'Catalogue before quotes');
      const lot=(kind,key,day=publication.day)=>web.publishedLot('NIFTY',expiry,day,stamp,kind,key);
      assert.equal(lot('Weekly',null,'2000-01-01'),null);
      assert.equal(lot('Monthly','wrong'),null);
      assert.equal(web.publishedLot('BANKNIFTY',expiry,publication.day,stamp,'Weekly'),null);
      assert.equal(web.publishedLot('NIFTY','2027-01-01',publication.day,stamp,'Weekly'),null);
      const spec=publication.catalogue.indices.NIFTY;
      spec.futures=[{expiry,instrument_key:'matched'}];
      assert.equal(lot('Weekly'),null);
      assert.equal(lot('Monthly','wrong'),null);
      assert.equal(lot('Monthly','matched'),65);
      spec.futures.push({...spec.futures[0]});
      assert.equal(lot('Monthly','matched'),null);
      spec.futures=[];
      for (const invalid of [0,-1,1.5,'65',null]) {
        spec.option_lot_sizes[expiry]=invalid;
        assert.equal(lot('Weekly'),null);
      }
    } finally {
      web.marketCatalog=original;
      web.publishedLots=null;
      web.fetch=async()=>({ok:true,json:async()=>report});
    }
  }
  // Normalize and render a session that moves away from its initial ATM, loses a
  // leg's contemporaneous book, then recovers. The contract identity stays fixed.
  {
    const previousCatalog = web.marketCatalog;
    try {
      for (const [minute, spot, missing] of [[1,25050,false],[2,25050,true],[3,25000,false]]) {
        const moved = clone(report);
        const stamp = new Date(now + minute * 60000).toISOString();
        moved.retrieved_at = stamp;
        for (const rec of moved.records) {
          rec.retrieved_at = stamp;
          if (Array.isArray(rec.data)) {
            rec.chain_retrieved_at = stamp;
            for (const row of rec.data) for (const side of ['call_options','put_options']) {
              const md = row[side].market_data;
              md.quote_timestamp = stamp;
              if (row.strike_price === 25000 && side === 'put_options' && missing) md.quote_timestamp = new Date(Date.parse(stamp)-65000).toISOString();
            }
          } else for (const q of Object.values(rec.data)) {
            q.timestamp = stamp;
            if (q.instrument_token === 'NSE_INDEX|Nifty 50') q.last_price = spot;
          }
        }
        const expiryRec = moved.records.find(r => r.label.startsWith('NIFTY|'));
        if (minute === 1) {
          const copy=clone(moved), rows=copy.records.find(r=>r.label===expiryRec.label).data;
          rows.forEach(r=>{r.underlying_spot_price=25024;});
          const read=()=>web.normalizeLiveSnapshot(copy).catalog.NIFTY.find(r=>r.expiry===expiryRec.label.split('|')[1]);
          assert.equal(read().atm,25000,'A separate cash tick cannot move recorded ATM');
          rows.reverse();
          assert.equal(read().atm,25000);
          rows[0].underlying_spot_price=25026;
          assert.equal(read().atm,null);
          rows.reverse();
          assert.equal(read().atm,null);
        }
        expiryRec.data.forEach(r=>{r.underlying_spot_price=spot;});
        expiryRec.label = 'NIFTY|' + moved.day;
        expiryRec.data.forEach(row=>{row.expiry=moved.day;});
        if (minute === 1) expiryRec.straddle_anchor_strike = 25000;
        delete moved.catalogue;
        const earlier = [now-60000,25000,18.5];
        if (minute === 1) moved.expiry_iv_history={day:moved.day,series:{NIFTY:[
          earlier,[now+86400000,25000,99],[now-86400000,25000,99],[now,25000,-1]
        ],BANKNIFTY:[[now,60000,88]]}};
        if (minute === 1) {
          const at=Date.parse(stamp), desk=vm.runInContext('ExpiryChain',web);
          for (const fault of ['hole','key','duplicate','otherStrike','wrongExchange']) {
            const copy=clone(moved);
            const record=copy.records.find(r=>r.label===expiryRec.label);
            record.data.forEach(r=>{r.underlying_spot_price=25001;});
            const center=record.data.find(r=>r.strike_price===25000);
            if (fault==='hole') record.data=record.data.filter(r=>r!==center);
            if (fault==='key') delete center.call_options.instrument_key;
            if (fault==='duplicate') center.put_options.instrument_key=center.call_options.instrument_key;
            if (fault==='otherStrike') center.call_options.instrument_key=record.data.find(r=>r!==center).call_options.instrument_key;
            if (fault==='wrongExchange') center.call_options.instrument_key='BSE_FO|123';
            const badTuple=[at,25050,17];
            copy.expiry_iv_history.series.NIFTY=[earlier,badTuple];
            const row=web.normalizeLiveSnapshot(copy).catalog.NIFTY[0];
            if (fault==='hole') assert.equal(row.expiryChain,null);
            else assert.equal(row.expiryChain.iv,null);
            assert.equal(row.expiryIvMinutes.at(-1)[2],null);
            const merged=desk.minuteSeries([badTuple,...row.expiryIvMinutes],at-120000,at+60000,at);
            assert.deepEqual(Array.from(merged,p=>p.y),[18.5,null,null]);
            const previousRows=web.marketCatalog.NIFTY;
            web.marketCatalog.NIFTY=[row];
            const later=clone(moved);
            later.retrieved_at=new Date(at+60000).toISOString();
            later.expiry_iv_history=copy.expiry_iv_history;
            for(const rec of later.records) rec.retrieved_at=rec.chain_retrieved_at=later.retrieved_at;
            const replay=web.normalizeLiveSnapshot(later).catalog.NIFTY[0];
            assert.equal(replay.expiryIvMinutes.find(p=>p[0]===at)[2],null,'Cached tuple cannot restore a rejected minute');
            web.marketCatalog.NIFTY=previousRows;
            const valid=[at+1000,25000,18];
            const next=desk.sessionMinutes(copy.day,at+1000,row.expiryIvMinutes,[badTuple,valid]);
            assert.deepEqual(clone(next.at(-1)),valid);
          }
        }
        web.marketCatalog = web.normalizeLiveSnapshot(moved).catalog;
        const r = web.marketCatalog.NIFTY[0];
        assert.deepEqual(clone(r.expiryIvMinutes[0]),earlier);
        assert(!r.expiryIvMinutes.some(p=>p[2]===88 || p[2]===99 || p[2]===-1));
        assert.equal(r.atm,spot); assert.equal(r.straddleStrike,25000);
        const mark = r.intraday.at(-1);
        assert.equal(mark.atm,25000);
        assert.equal(mark.strad === null,missing);
      }
    } finally {web.marketCatalog = previousCatalog;}
  }
  const nextYear = clone(report);
  const far = clone(nextYear.records.find(rec => rec.label.startsWith('NIFTY|')));
  const farExpiry = '2027-01-25';
  far.label = 'NIFTY|' + farExpiry;
  for (const row of far.data) row.expiry = farExpiry;
  nextYear.catalogue.indices.NIFTY.option_expiries.push(farExpiry);
  nextYear.records.push(far);
  const duplicated = web.normalizeLiveSnapshot(nextYear).catalog.NIFTY;
  assert(duplicated.every(r=>r.brokerAtmIv===null),'An ID shared across expiries cannot certify either pair');
  for (const row of far.data) for (const side of ['call_options','put_options'])
    row[side].instrument_key += '-next';
  const farRow = web.normalizeLiveSnapshot(nextYear).catalog.NIFTY.find(row => row.expiry === farExpiry);
  assert.equal(farRow.brokerAtmIv,20,'A future calendar must not hide observed broker IV');
  assert.equal(farRow.b76AtmIv,null,'A missing expiry clock withholds reconstructed IV');
  // Independent directory, as embedded in the release. Swap two unique IDs
  // rather than copying one. Both must be withheld without losing other IV.
  {
    const copy=clone(nextYear), ids={};
    for (const rec of copy.records) if (Array.isArray(rec.data)) {
      const symbol=rec.label.split('|')[0];
      for (const r of rec.data) for (const [side,k] of [['CE','call_options'],['PE','put_options']])
        ids[r[k].instrument_key]=[symbol,r.expiry,r.strike_price,side];
    }
    const source=fs.readFileSync(path.join(root,'docs/scripts/expiry-chain.js'),'utf8');
    const sealed=source.replace('const contractReference = null;',
      'const contractReference = '+JSON.stringify({day:previous.sessionDate,ids})+';');
    assert.notEqual(source,sealed);
    const bound=vm.runInContext('(()=>{'+sealed+';return ExpiryChain;})()',web);
    const normal=vm.runInContext('((ExpiryChain)=>('+browserFunction('normalizeLiveSnapshot')+'))',web)(bound);
    assert.equal(normal(copy).catalog.NIFTY[0].brokerAtmIv,20);
    const sparse=clone(copy), original=sparse.records.find(r=>r.label.startsWith('NIFTY|'));
    for(const r of original.data)r.underlying_spot_price=24980.4;
    assert.equal(normal(sparse).catalog.NIFTY[0].atm,25000);
    original.data=original.data.filter(r=>r.strike_price%100===50);
    const missing=normal(sparse).catalog.NIFTY[0];
    assert.equal(missing.atm,null);
    assert.equal(missing.brokerAtmIv,null,'A sparse but uniform chain cannot silently promote a strike');
    assert.equal(normal(sparse).catalog.BANKNIFTY[0].brokerAtmIv,20);
    const [near,later]=copy.records.filter(x=>x.label.startsWith('NIFTY|')).map(rec=>
      rec.data.find(r=>r.strike_price===previous.atm));
    const laterDay=new Date(Date.parse(previous.sessionDate+'T00:00:00Z')+86400000).toISOString().slice(0,10);
    assert(bound.matchesContract(later.call_options,'NIFTY',later.expiry,later.strike_price,'CE',laterDay));
    assert.equal(bound.matchesContract({instrument_key:'NSE_FO|999999999'},'NIFTY',
      later.expiry,later.strike_price,'CE',laterDay),false,'An older list cannot certify a new ID');
    assert.equal(bound.matchesContract(near.call_options,'NIFTY',later.expiry,
      later.strike_price,'CE',laterDay),false,'A recycled ID cannot cross expiries');
    [near.call_options,later.call_options]=[later.call_options,near.call_options];
    const checked=normal(copy).catalog;
    assert(checked.NIFTY.every(r=>r.brokerAtmIv===null));
    assert.equal(checked.BANKNIFTY[0].brokerAtmIv,20);
  }
  const missingIv = clone(report);
  for (const rec of missingIv.records) if (Array.isArray(rec.data)) {
    for (const row of rec.data) for (const side of ['call_options','put_options']) row[side].option_greeks.iv = null;
  }
  const noBroker = web.normalizeLiveSnapshot(missingIv);
  assert.equal(noBroker.catalog.NIFTY[0].brokerAtmIv, null);
  assert.equal(noBroker.catalog.NIFTY[0].intraday, undefined, 'Regular expiries have no intraday straddle series');
  assert.equal(noBroker.history.NIFTY.at(-1).iv,20,'Retain an earlier same-day real capture with its original timestamp');
  const savedObserved = web.REAL_HISTORICAL_1Y;
  web.REAL_HISTORICAL_1Y={NIFTY:[],BANKNIFTY:[]};
  assert.equal(web.normalizeLiveSnapshot(missingIv).history.NIFTY[0].iv,null);
  web.REAL_HISTORICAL_1Y=savedObserved;
  assert.equal(await web.syncLiveCloudSnapshot(true), false, 'duplicate snapshot');

  now = Date.parse('2026-11-16T04:30:00Z');
  const next = clone(report);
  next.day = '2026-11-16'; next.retrieved_at = new Date(now).toISOString();
  delete next.catalogue; // Also supports providers sending authoritative records only.
  for (const rec of next.records) {
    rec.retrieved_at = next.retrieved_at;
    if (rec.chain_retrieved_at) rec.chain_retrieved_at = next.retrieved_at;
    if (!Array.isArray(rec.data)) { Object.values(rec.data).forEach(q => {q.last_price += 100; q.timestamp = next.retrieved_at;}); continue; }
    const exp = rec.label.startsWith('NIFTY|') ? '2026-11-24' : '2026-11-30';
    rec.label = rec.label.split('|')[0] + '|' + exp;
    for (const row of rec.data) {
      row.expiry = exp; row.underlying_spot_price += 100;
      for (const side of ['call_options','put_options']) {
        row[side].market_data.ltp += 10;
        delete row[side].market_data.quote_timestamp;
      }
    }
  }
  web.fetch = async () => ({ok:true, json: async () => next});
  assert.equal(await web.syncLiveCloudSnapshot(true), true);
  const current = web.marketCatalog.NIFTY[0];
  assert.equal(current.expiry, '2026-11-24');
  assert.notEqual(current.atm, previous.atm);
  assert.notEqual(current.dte, previous.dte);
  assert.notEqual(current.chain[0].cLtp, previous.chain[0].cLtp);
  assert.equal(current.b76AtmIv, null);
  assert(current.chain.every(n => n.b76CallIv === null));
  assert(Number.isNaN(current.rev25) && Number.isNaN(current.ivPct));
  assert.equal(web.REAL_HISTORICAL_1Y.NIFTY.length, 3);
  assert.deepEqual(clone(web.REAL_HISTORICAL_1Y.NIFTY[0]), oldHistory);

  const staleRisk=clone(next);
  staleRisk.risk_metrics = {NIFTY:{as_of:'2026-11-01',units:'annualized_percent',hv10:15,hv30:15}};
  assert.equal(web.normalizeLiveSnapshot(staleRisk).catalog.NIFTY[0].riskAsOf, null);
  assert.ok(Number.isNaN(current.strad), 'A dated LTP cannot supply the live straddle with incomplete books');

  const missingOi=clone(next);
  const noOiRow=missingOi.records.find(r=>r.label.startsWith('NIFTY|')).data[0];
  delete noOiRow.call_options.market_data.oi;
  assert.equal(web.normalizeLiveSnapshot(missingOi).catalog.NIFTY[0].chain.find(n=>n.k===noOiRow.strike_price).cOi,null,'Missing OI must not become a recorded zero');

  assert(Number.isNaN(web.normalizeLiveSnapshot(missingOi).catalog.NIFTY[0].pcr), 'A missing side cannot be counted as zero in PCR');
  const books = clone(next);
  const expiry = books.records.find(r=>r.label.startsWith('NIFTY|')).label.split('|')[1];
  const legRows = books.records.find(r=>r.label.startsWith('NIFTY|')).data;
  for (const row of legRows) for (const leg of [row.call_options,row.put_options])
    Object.assign(leg.market_data,{bid_price:10,ask_price:12,bid_qty:65,ask_qty:65,quote_timestamp:books.retrieved_at});
  assert(Number.isNaN(web.normalizeLiveSnapshot(books).catalog.NIFTY[0].strad), 'One-lot straddle requires a known lot size');
  books.catalogue = {indices:{NIFTY:{option_lot_sizes:{[expiry]:65}}}};
  assert(Number.isNaN(web.normalizeLiveSnapshot(books).catalog.NIFTY[0].strad),'Wide books cannot mark the straddle');
  for (const row of legRows) for (const leg of [row.call_options,row.put_options])
    Object.assign(leg.market_data,{bid_price:10.9,ask_price:11.1});
  assert.equal(web.normalizeLiveSnapshot(books).catalog.NIFTY[0].strad,22);
  const late=clone(books);
  for (const r of late.records) {
    r.retrieved_at=new Date(Date.parse(late.retrieved_at)-45000).toISOString();
    if (r.chain_retrieved_at) r.chain_retrieved_at=r.retrieved_at;
  }
  const misordered=web.normalizeLiveSnapshot(late).catalog.NIFTY[0];
  assert(!misordered.spotQuoteAt && !Number.isFinite(misordered.strad));
  assert(misordered.chain.every(n=>!n.cQuoteAt && !n.pQuoteAt));
  const opening=clone(books);
  opening.retrieved_at=opening.day+'T09:15:02+05:30';
  const before=opening.day+'T09:14:59+05:30';
  for (const r of opening.records) {
    r.retrieved_at=opening.retrieved_at;
    if (r.chain_retrieved_at) r.chain_retrieved_at=r.retrieved_at;
    if (r.label==='quotes') Object.values(r.data).forEach(q=>q.timestamp=before);
    else for (const row of r.data) for (const side of ['call_options','put_options']) row[side].market_data.quote_timestamp=before;
  }
  const preopen=web.normalizeLiveSnapshot(opening).catalog.NIFTY[0];
  assert(!preopen.spotQuoteAt && !Number.isFinite(preopen.strad));
  const callDepth = legRows[0].call_options.market_data;
  const forwardCapture = clone(books);
  const forwardRec = forwardCapture.records.find(r=>r.label.startsWith('NIFTY|'));
  const forwardExpiry = '2026-11-17';
  forwardCapture.catalogue = {day:forwardCapture.day,indices:{NIFTY:{option_lot_sizes:{[forwardExpiry]:65},
    contracts:{[forwardExpiry]:{weekly:true}}}}};
  forwardRec.label = 'NIFTY|'+forwardExpiry;
  for (const node of forwardRec.data) {
    node.expiry = forwardExpiry;
    for (const side of ['call_options','put_options']) node[side].market_data.quote_source = 'Upstox /v2/market-quote/quotes';
  }
  const oldReceipt = web.pricingInputs.rate;
  web.pricingInputs.rate = {...oldReceipt,sha256:'a'.repeat(64),checked_at:forwardCapture.retrieved_at,
    yield_percent:100*Math.expm1(oldReceipt.model_rate*91/365)*365/91};
  const parityRow = () => web.normalizeLiveSnapshot(forwardCapture).catalog.NIFTY[0];
  const fixedCapture = parityRow();
  {
    const scope=forwardCapture.catalogue.indices.NIFTY;
    const contracts=scope.contracts;
    delete scope.contracts;
    for (const futures of [[],[{expiry:'2026-12-29',instrument_key:'NSE_FO|1'}],
      [{expiry:forwardExpiry,instrument_key:'NSE_FO|2'}]]) {
      scope.futures=futures;
      const held=parityRow();
      assert.equal(held.kind,futures[0]?.expiry===forwardExpiry?'Monthly':'Listed');
      assert.equal(held.brokerAtmIv,fixedCapture.brokerAtmIv);
      assert.equal(held.modelAtmIv,null);
      assert.equal(vm.runInContext('DeskSurface',web).forwardMark(held),null);
    }
    delete scope.futures;
    scope.contracts=contracts;
  }
  const checkpoint = web.pricingInputs.rate;
  const checkedAt = offset=>new Date(Date.parse(fixedCapture.snapshotId)+offset).toISOString();
  const prior = {...checkpoint,checked_at:checkedAt(-60000)};
  const future = {...checkpoint,checked_at:checkedAt(1)};
  const eodRates = {schema:1,indices:{},rate_observations:[
    {...checkpoint,checked_at:checkedAt(-7*86400000-1)},prior,{...prior,checked_at:checkedAt(-1),model_rate:null},future]};
  const receipts = () => [web.pricingInputs.rate,...web.eod.rateObservations];
  const evaluate = () => forwardBands.inspect(fixedCapture,receipts());
  assert.equal(evaluate().bands.length,forwardRec.data.length);
  web.pricingInputs.rate = future;
  assert.equal(evaluate().bands.length,0);
  assert(web.eod.setChains(eodRates));
  assert.equal(evaluate().receipt,prior,'EOD receipts arriving after a capture must restore the eligible books');
  assert.equal(evaluate().bands.length,forwardRec.data.length);
  web.pricingInputs.rate=checkpoint;
  assert.equal(evaluate().receipt,checkpoint,'A subsequently loaded valid pricing receipt wins by check time');
  assert.equal(forwardBands.inspect(parityRow(),receipts()).receipt,checkpoint,'Same outcome for a later capture load');
  forwardCapture.catalogue.day = '2026-11-13';
  assert.match(forwardBands.summary(forwardBands.inspect(parityRow())),/No verified contract lot/);
  web.pricingInputs.rate = oldReceipt;
  callDepth.quote_source = 'Upstox /v2/market-quote/quotes';
  const normalizedCall = () => web.normalizeLiveSnapshot(books).catalog.NIFTY[0].chain.find(n => n.k === legRows[0].strike_price);
  assert.equal(normalizedCall().cBookSource, callDepth.quote_source);
  delete callDepth.quote_timestamp;
  callDepth.feed_timestamp = books.retrieved_at;
  assert.equal(normalizedCall().cBookSource, null, 'A generic feed timestamp cannot attest to a depth quote');
  callDepth.quote_timestamp = books.retrieved_at;
  for (const row of legRows) row.put_options.market_data.quote_timestamp=new Date(Date.parse(books.retrieved_at)-31000).toISOString();
  assert(Number.isNaN(web.normalizeLiveSnapshot(books).catalog.NIFTY[0].strad), 'Straddle requires a synchronized pair of quotes');
  const noLegs = clone(books);
  for (const row of noLegs.records.find(r=>r.label.startsWith('NIFTY|')).data) delete row.call_options;
  assert.equal(web.normalizeLiveSnapshot(noLegs).catalog.NIFTY[0].atmEvidence,false);
  {
    // Exercise the same production normalizer on all five indices. Neither
    // healthy sibling strikes nor a full book can validate missing broker IV.
    const keys = vm.runInContext('ExpiryChain.keys',web);
    const charts = vm.runInContext(fs.readFileSync(path.join(root,'docs/scripts/options-charts.js'),'utf8')+';OptionsCharts',web);
    const expiry='2026-12-29', stamp='2026-12-11T15:45:29+05:30';
    const oldNow=now;
    now=Date.parse(stamp);
    for (const [sym,key] of Object.entries(keys)) {
      const rows=rawChain('NIFTY',expiry,28900);
      for (const r of rows) {
        r.underlying_key=key;
        for (const o of [r.call_options,r.put_options]) {
          o.market_data.quote_timestamp=stamp;
          if (sym==='SENSEX') o.instrument_key=o.instrument_key.replace('NSE_FO|','BSE_FO|');
        }
      }
      const spot={instrument_token:key,last_price:28920.05,timestamp:stamp};
      rows.forEach(r=>{r.underlying_spot_price=spot.last_price;});
      const payload={retrieved_at:stamp,records:[{label:'quotes',retrieved_at:stamp,data:{spot}},
        {label:sym+'|'+expiry,retrieved_at:stamp,data:rows}]};
      const normalize = obj=>web.normalizeLiveSnapshot(obj,{[sym]:key}).catalog[sym][0];
      assert.equal(normalize(payload).brokerAtmIv,20);
      for(const test of ['hole','above','below','zero','put','key','segment','reused']) {
        const copy=clone(payload), rec=copy.records[1], center=rec.data.find(r=>r.strike_price===28900);
        if (test==='hole') rec.data=rec.data.filter(r=>r!==center);
        if (test==='above') rec.data=rec.data.filter(r=>r.strike_price>spot.last_price);
        if (test==='below') rec.data=rec.data.filter(r=>r.strike_price<spot.last_price);
        if (test==='zero') center.call_options.option_greeks.iv=center.put_options.option_greeks.iv=0;
        if (test==='put') center.put_options.option_greeks.iv=null;
        if (test==='key') delete center.put_options.instrument_key;
        if (test==='segment') center.put_options.instrument_key=(sym==='SENSEX'?'NSE_FO|':'BSE_FO|')+'987';
        if (test==='reused') center.put_options.instrument_key=rec.data[0].call_options.instrument_key;
        const row=normalize(copy);
        assert.equal(row.atmEvidence,false,sym+' '+test);
        assert.equal(row.brokerAtmIv,null);
        assert.equal(charts.smile(row)[2],null);
      }
      const dup=clone(payload), atm=dup.records[1].data.find(r=>r.strike_price===28900);
      atm.call_options.instrument_key=atm.put_options.instrument_key;
      const duplicate=normalize(dup);
      assert.equal(duplicate.atmEvidence,false);
      assert.equal(duplicate.brokerAtmIv,null);
      assert(Number.isNaN(duplicate.strad));
      const conflict=clone(payload);
      conflict.records[0].data.duplicate={...spot,last_price:spot.last_price+500};
      assert.throws(()=>normalize(conflict),/Duplicate quote token/);
      if(sym!=='FINNIFTY') continue;
      const call=k=>rows.find(r=>r.strike_price===k).call_options;
      const old=call(29650);
      Object.assign(old.market_data,{ltp:114.6,bid_price:198.3,ask_price:266.65,volume:60});
      Object.assign(old.option_greeks,{iv:12.87,delta:.2383,theta:-7.1441});
      const wide=call(29700);
      Object.assign(wide.market_data,{ltp:193.3,bid_price:159.9,ask_price:237.4,volume:1620});
      wide.option_greeks.delta=.271;
      const result=normalize(payload);
      const mark=result.chain.find(n=>n.k===29650);
      assert.equal(mark.cSmileIssue,'Outside book');
      assert.equal(result.chain.find(n=>n.k===29700).cWide,true);
      assert.equal(charts.smile(result)[3],null,'Do not substitute a 39% wide book');
      assert(Number.isNaN(web.capturedDeltaIv(result.chain,'c',.25,false,result.spot)));
      old.market_data.ltp=230;
      old.market_data.volume=0;
      assert.equal(normalize(payload).chain.find(n=>n.k===29650).cSmileIssue,'No trade');
      Object.assign(old.market_data,{volume:60,bid_price:229,ask_price:231});
      assert.equal(charts.smile(normalize(payload))[3].strike,29650);
      const untraded=()=>normalize(payload).chain.find(n=>n.k===29650).cNoTradeReported;
      for(const [ltp,volume,expected] of [[0,0,true],[0,60,false],[230,0,false],[null,0,false],
        [0,undefined,false],['0',0,false],[0,null,false]]) {
        Object.assign(old.market_data,{ltp,volume});
        assert.equal(untraded(),expected);
      }
    }
    now=oldNow;
  }
  {
    const deltaIv=(a,b)=>web.capturedDeltaIv([a,b],'c',.25,false,25000);
    const first={k:25200,uCallDelta:.226,uCallIv:16};
    const second={k:25150,uCallDelta:.274,uCallIv:18};
    assert.equal(deltaIv(first,second),17);
    for (const invalid of [{uCallDelta:.49,uCallIv:95},{uCallDelta:-.25},{uCallDelta:1.25},
        {k:24900},{k:25000},{cWide:true},{cSmileIssue:'Old trade'}]) {
      assert(Number.isNaN(deltaIv(first,{...second,...invalid})));
    }
    assert.equal(web.capturedDeltaIv([{k:24800,uPutDelta:-.25,uPutIv:19}],'p',-.25,false,25000),19);
  }
  const savedCatalog = web.marketCatalog, savedHistory = web.REAL_HISTORICAL_1Y;
  const bad = clone(next); bad.retrieved_at = new Date(now + 1000).toISOString();
  bad.records = bad.records.filter(r => !r.label.startsWith('BANKNIFTY|'));
  web.fetch = async () => ({ok:true, json: async () => bad});
  assert.equal(await web.syncLiveCloudSnapshot(true), false);
  assert.equal(web.marketCatalog, savedCatalog, 'invalid snapshot must not partially mutate catalog');
  assert.equal(web.REAL_HISTORICAL_1Y, savedHistory);
  assert.equal(web.lastSyncedRetrievedAt, next.retrieved_at, 'failed payload must remain retryable');

  // Two simultaneous callers share one fetch, and older responses cannot roll state back.
  let fetches = 0;
  web.fetch = async () => {fetches++; return {ok:true, json:async () => next};};
  let finishInputs;
  web.loadPricingInputs = () => new Promise(resolve => { finishInputs = resolve; });
  const concurrent = [web.syncLiveCloudSnapshot(true), web.syncLiveCloudSnapshot(true)];
  assert.equal(fetches, 1,'Both callers share the capture request while pricing inputs are pending');
  finishInputs();
  await Promise.all(concurrent);
  web.loadPricingInputs = async () => {};
  web.fetch = async () => ({ok:true, json:async () => report});
  assert.equal(await web.syncLiveCloudSnapshot(true), false);
  assert.equal(web.marketCatalog, savedCatalog);
  // A late, complete capture advances research views while execution remains withheld.
  web.lastSyncedRetrievedAt = report.retrieved_at;
  now += 10*60000;
  const delayed = {...next,capture_integrity:{age_seconds:600,status:'snapshot runtime admission limit reached'}};
  let marks = 0;
  web.window.markForwardPositionsFromPayload = () => { marks++; };
  web.fetch = async () => ({ok:true,json:async () => delayed});
  assert.equal(await web.syncLiveCloudSnapshot(true), true);
  assert.equal(web.lastSyncedRetrievedAt,next.retrieved_at);
  assert.equal(web.liveSnapshotAccepted,false); assert.equal(marks,0);
  assert.match(web.message,/runtime limit.*10 min/);
  web.fetch = async () => ({ok:true,json:async () => ({unchanged:true,retrieved_at:next.retrieved_at,capture_integrity:delayed.capture_integrity})});
  assert.equal(await web.syncLiveCloudSnapshot(true),false);
  assert.match(web.message,/runtime limit/);
  const historicalRow = {d:'2026-11-12',c:24999,iv:18.6,expiry:'2026-11-17',atm:25000,h10:13,
    snapshotId:'2026-11-12T09:00:00Z',archiveFile:'2026-11-12_snapshot_143000_complete.json.gz',ivSource:'Upstox option_greeks.iv'};
  assert.equal(web.combineDailyCaptures([], [historicalRow], '2026-11-13')[0].iv,18.6);
  const finalized = {...historicalRow, hvCloseDate:historicalRow.d, h10:14.5};
  assert.equal(web.combineDailyCaptures([finalized], [historicalRow], '2026-11-13')[0].h10,14.5,
    'A legacy snapshot cannot replace HV computed from the completed close');
  assert.equal(web.combineDailyCaptures([], [{...historicalRow,expiry:'2026-11-12'},{...historicalRow,ivSource:'model'}], '2026-11-13').length,0);
  const lateJoin = clone(delayed);
  const rec = lateJoin.records.find(r => r.label.startsWith('NIFTY|'));
  rec.label = 'NIFTY|' + lateJoin.day;
  rec.data.forEach(row=>{row.expiry=lateJoin.day;});
  delete lateJoin.catalogue;
  rec.straddle_anchor_strike = rec.data[12].strike_price;
  const time = Date.parse(next.retrieved_at)-60000;
  rec.straddle_history = [[time,time,18,99,time,time],[time+1000,time+1000,18,999,time-200000,time+1000]];
  const replay = web.normalizeLiveSnapshot(lateJoin).catalog.NIFTY[0];
  assert.equal(replay.straddleStrike,rec.straddle_anchor_strike);
  assert.equal(replay.intraday.find(p => Date.parse(p.markAt)===time).strad,99);
  assert.equal(replay.intraday.find(p => Date.parse(p.markAt)===time+1000).strad,null);
  // Collector may fall back to the last cached dual mark when today's book is missing.
  rec.dual_straddle = {markAt:time,rollAtm:25000,rollStrad:88,anchorK:rec.straddle_anchor_strike,anchorStrad:99};
  rec.dual_straddle_history = [rec.dual_straddle];
  let dualReplay = web.normalizeLiveSnapshot(lateJoin).catalog.NIFTY[0].dualIntraday;
  assert.equal(dualReplay.length,1);
  assert.equal(Date.parse(dualReplay[0].markAt),time,'Cached marks keep their original source time');
  assert(!dualReplay.some(p=>Date.parse(p.markAt)===Date.parse(next.retrieved_at)), 'No fabricated current mark');
  rec.dual_straddle.markAt = time - 86400000;
  rec.dual_straddle_history = [];
  assert.equal(web.normalizeLiveSnapshot(lateJoin).catalog.NIFTY[0].dualIntraday.length,0,'Prior session cache is rejected');
  rec.dual_straddle.markAt = Date.parse(next.retrieved_at) + 60000;
  assert.equal(web.normalizeLiveSnapshot(lateJoin).catalog.NIFTY[0].dualIntraday.length,0,'Future cache is rejected');
  console.log('Live connection regressions passed: collector contract, event-time gates, HV provenance, atomic refresh, session/expiry transitions, deduplication and parity.');
}
main().catch(error => {console.error(error); process.exitCode = 1;});
