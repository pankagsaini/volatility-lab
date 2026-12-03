// Standalone project owned by the live capture account. No historical-data writes.
const PILOT_INDEX = {
  SENSEX: 'BSE_INDEX|SENSEX',
  FINNIFTY: 'NSE_INDEX|Nifty Fin Service',
  MIDCPNIFTY: 'NSE_INDEX|NIFTY MID SELECT'
};
const PILOT_SAMPLES = 5;

function pilotDay_(millis) {
  return Utilities.formatDate(new Date(millis), 'Asia/Kolkata', 'yyyy-MM-dd');
}

function brokerBatch_(requests) {
  const token = PropertiesService.getScriptProperties().getProperty('UPSTOX_TOKEN')?.trim();
  if (!token) throw new Error('Set UPSTOX_TOKEN in this project');
  const responses = UrlFetchApp.fetchAll(requests.map(({path, params}) => {
    const query = Object.entries(params || {}).map(([k,v]) => k + '=' + encodeURIComponent(v)).join('&');
    return {url:'https://api.upstox.com/v2/' + path + (query ? '?' + query : ''),
      headers:{Accept:'application/json', Authorization:'Bearer ' + token},
      muteHttpExceptions:true, followRedirects:false, timeoutSeconds:15};
  }));
  return responses.map((response, i) => {
    const code = response.getResponseCode();
    if (code !== 200) throw new Error(requests[i].path + ' HTTP ' + code);
    const body = JSON.parse(response.getContentText());
    if (body.status !== 'success' || !body.data) throw new Error('Incomplete ' + requests[i].path);
    return body.data;
  });
}

function commonSession_(rows, day) {
  const segments = ['BFO','NFO'].map(name => rows.find(r => r.exchange === name));
  if (segments.some(r => !r || !Number.isFinite(r.start_time) || !Number.isFinite(r.end_time)
    || pilotDay_(r.start_time) !== day || pilotDay_(r.end_time) !== day)) return null;
  const start = Math.max(...segments.map(r => r.start_time));
  const end = Math.min(...segments.map(r => r.end_time));
  return end > start ? {day, start, end} : null;
}

function pilotCatalogue_(day) {
  const props = PropertiesService.getScriptProperties();
  const previous = JSON.parse(props.getProperty('PILOT_CATALOGUE') || 'null');
  if (previous && previous.day === day) return previous;
  const indices = {};
  const symbols = Object.keys(PILOT_INDEX);
  const contracts = brokerBatch_(symbols.map(sym => ({path:'option/contract', params:{instrument_key:PILOT_INDEX[sym]}})));
  const futures = brokerBatch_(symbols.map(sym => ({path:'instruments/search', params:{query:sym, segments:'FUT',
    exchanges:sym === 'SENSEX' ? 'BSE' : 'NSE', records:30}})));
  symbols.forEach((sym,i) => {
    const specs = {};
    for (const c of contracts[i]) {
      if (c.underlying_key !== PILOT_INDEX[sym] || !['CE','PE'].includes(c.instrument_type)
        || !/^\d{4}-\d{2}-\d{2}$/.test(c.expiry) || c.expiry < day) continue;
      if (typeof c.weekly !== 'boolean' || !(c.lot_size > 0)) throw new Error('Incomplete contract ' + sym);
      const spec = {weekly:c.weekly, lot_size:c.lot_size};
      const prev = specs[c.expiry];
      if (prev && (prev.weekly !== spec.weekly || prev.lot_size !== spec.lot_size)) throw new Error('Conflicting contract ' + sym);
      specs[c.expiry] = spec;
    }
    const dates = Object.keys(specs).sort();
    const monthly = dates.filter(d => !specs[d].weekly).slice(0,3);
    if (!monthly.length) throw new Error('Missing monthly expiry for ' + sym);
    const selected = dates.filter(d => d <= monthly[monthly.length-1] && (sym === 'SENSEX' || !specs[d].weekly));
    indices[sym] = {option_expiries:selected, contracts:Object.fromEntries(selected.map(d => [d,specs[d]])),
      futures:futures[i].filter(f => f.underlying_key === PILOT_INDEX[sym] && f.instrument_type === 'FUT'
        && selected.includes(f.expiry)).map(f => ({instrument_key:f.instrument_key, expiry:f.expiry}))};
  });
  const result = {day, indices};
  props.setProperty('PILOT_CATALOGUE', JSON.stringify(result));
  return result;
}

function pilotFolder_() {
  const id = PropertiesService.getScriptProperties().getProperty('CAPTURE_FOLDER_ID') ||
    (typeof DEPLOYED_CAPTURE_FOLDER !== 'undefined' ? DEPLOYED_CAPTURE_FOLDER : null);
  const folder = DriveApp.getFolderById(id);
  const owner = Session.getEffectiveUser().getEmail();
  if (folder.isTrashed() || folder.getOwner().getEmail() !== owner
    || folder.getSharingAccess() !== DriveApp.Access.PRIVATE || folder.getEditors().concat(folder.getViewers()).some(user => user.getEmail() !== owner))
    throw new Error('Select a private capture folder owned by the trigger account');
  return folder;
}

function armPilot() {
  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const props = PropertiesService.getScriptProperties();
    const previous = JSON.parse(props.getProperty('PILOT_RUN') || 'null');
    if (previous && Date.now() < previous.first + (PILOT_SAMPLES + 1) * 60000) return previous.first;
    pilotFolder_();
    const now = Date.now();
    for (let n = 0; n < 10; n++) {
      const day = pilotDay_(now + n * 86400000);
      const [rows] = brokerBatch_([{path:'market/timings/' + day}]);
      const session = commonSession_(rows, day);
      if (!session) continue;
      if (Math.max(now + 90000, session.start + 60000) + PILOT_SAMPLES * 60000 > session.end) continue;
      // Market timings are public. Verify the saved token on each options endpoint
      // before creating a trigger. After-hours quotes never enter the capture archive.
      const catalogue = pilotCatalogue_(pilotDay_(now));
      const symbols = Object.keys(PILOT_INDEX);
      const checks = brokerBatch_(symbols.map(sym => ({path:'option/chain', params:{
        instrument_key:PILOT_INDEX[sym], expiry_date:catalogue.indices[sym].option_expiries.find(d => d >= day)}})));
      const counts = {};
      symbols.forEach((sym,i) => {
        if (!Array.isArray(checks[i]) || !checks[i].length || checks[i].some(r => r.underlying_key !== PILOT_INDEX[sym]))
          throw new Error('Option chain preflight failed for ' + sym);
        counts[sym] = checks[i].length;
      });
      const first = Math.ceil(Math.max(Date.now() + 90000, session.start + 60000) / 60000) * 60000;
      if (first + PILOT_SAMPLES * 60000 > session.end) continue;
      const run = {first, session, preflight:counts, slots:{}, observations:[]};
      const triggers = [];
      try {
        for (let i = 0; i < PILOT_SAMPLES; i++) {
          const target = first + i * 60000;
          const trigger = ScriptApp.newTrigger('capturePilotMinute').timeBased().at(new Date(target)).create();
          triggers.push(trigger);
          run.slots[trigger.getUniqueId()] = target;
        }
        props.setProperty('PILOT_RUN', JSON.stringify(run));
      } catch (err) {
        triggers.forEach(t => ScriptApp.deleteTrigger(t));
        throw err;
      }
      console.log('First scheduled capture: ' + new Date(first).toISOString());
      return first;
    }
    throw new Error('No common session available in the next ten dates');
  } finally { lock.releaseLock(); }
}

function capturePilotMinute(event) {
  const started = Date.now();
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1500)) return;
  try {
    const props = PropertiesService.getScriptProperties();
    const run = JSON.parse(props.getProperty('PILOT_RUN') || 'null');
    const target = run && event && run.slots[event.triggerUid];
    if (!target || run.observations.some(o => o.target === target)) return;
    const observation = {target, started};
    try {
      if (started < target || started >= target + 60000) throw new Error('Outside scheduled minute');
      const [timings] = brokerBatch_([{path:'market/timings/' + run.session.day}]);
      const session = commonSession_(timings, run.session.day);
      if (!session || started < session.start || started >= session.end) throw new Error('Exchange session closed');
      const report = pilotSnapshot_(session);
      const captured = Date.parse(report.retrieved_at);
      if (captured >= session.end || captured - started > 55000) throw new Error('Capture exceeded live window');
      const name = run.session.day + '_snapshot_' + Utilities.formatDate(new Date(started),'Asia/Kolkata','HHmmss') + '_complete.json.gz';
      const blob = Utilities.gzip(Utilities.newBlob(JSON.stringify(report),'application/json'), name);
      const file = pilotFolder_().createFile(blob);
      props.setProperty('LATEST_PILOT', JSON.stringify({id:file.getId(), stamp:report.retrieved_at}));
      observation.status = 'complete';
      observation.chains = report.records.length - 1;
    } catch (err) {
      observation.status = 'failed';
      // No broker response bodies or authorization material in diagnostics.
      observation.reason = String(err.message).slice(0,180);
    }
    observation.elapsed_ms = Date.now() - started;
    run.observations.push(observation);
    props.setProperty('PILOT_RUN', JSON.stringify(run));
    if (observation.status === 'failed') throw new Error(observation.reason);
  } finally { lock.releaseLock(); }
}

function pilotSnapshot_(session) {
  const catalogue = pilotCatalogue_(session.day);
  const chains = [];
  for (const [sym, scope] of Object.entries(catalogue.indices)) {
    for (const expiry of scope.option_expiries) chains.push({sym, expiry});
  }
  const rows = brokerBatch_(chains.map(({sym,expiry}) => ({path:'option/chain',
    params:{instrument_key:PILOT_INDEX[sym],expiry_date:expiry}})));
  const chainStamp = new Date().toISOString();
  const keys = new Set(Object.values(PILOT_INDEX));
  for (const scope of Object.values(catalogue.indices)) scope.futures.forEach(f => keys.add(f.instrument_key));
  const records = chains.map(({sym,expiry},i) => {
    const data = rows[i];
    if (!Array.isArray(data) || !data.length || data.some(r => r.underlying_key !== PILOT_INDEX[sym] || r.expiry !== expiry
      || !(r.strike_price > 0) || !(r.underlying_spot_price > 0))) throw new Error('Invalid chain ' + sym + ' ' + expiry);
    const strikes = new Set(data.map(r => r.strike_price));
    if (strikes.size !== data.length) throw new Error('Duplicate strike ' + sym);
    const spot = data[0].underlying_spot_price;
    const atm = data.reduce((a,b) => Math.abs(a.strike_price-spot) <= Math.abs(b.strike_price-spot) ? a : b);
    for (const side of ['call_options','put_options']) if (atm[side]?.instrument_key) keys.add(atm[side].instrument_key);
    return {label:sym + '|' + expiry, chain_retrieved_at:chainStamp, data};
  });
  const batches = [];
  let batch = [];
  for (const key of keys) {
    if (encodeURIComponent(batch.concat(key).join(',')).length > 1650) { batches.push(batch); batch = []; }
    batch.push(key);
  }
  if (batch.length) batches.push(batch);
  const blocks = brokerBatch_(batches.map(group => ({path:'market-quote/quotes', params:{instrument_key:group.join(',')}})));
  const quotes = Object.assign({}, ...blocks);
  const byKey = new Map(Object.values(quotes).map(q => [q.instrument_token,q]));
  const stamp = new Date().toISOString();
  const now = Date.parse(stamp);
  for (const key of Object.values(PILOT_INDEX)) {
    const q = byKey.get(key);
    const age = now - Date.parse(q?.timestamp);
    if (!(q?.last_price > 0 && age >= 0 && age <= 120000)) throw new Error('Missing fresh index quote for ' + key);
  }
  for (const rec of records) {
    rec.retrieved_at = stamp;
    for (const row of rec.data) for (const side of ['call_options','put_options']) {
      const leg = row[side], q = byKey.get(leg?.instrument_key);
      if (!leg || !q?.timestamp) continue;
      const bid = q.depth?.buy?.[0], ask = q.depth?.sell?.[0];
      leg.chain_market_data = leg.market_data;
      leg.market_data = Object.assign({}, leg.market_data, {bid_price:bid?.price, bid_qty:bid?.quantity,
        ask_price:ask?.price, ask_qty:ask?.quantity, quote_timestamp:q.timestamp, quote_source:'Upstox /v2/market-quote/quotes'});
    }
  }
  records.push({label:'quotes', retrieved_at:stamp, data:quotes});
  return {schema:1, provider:'Upstox', feed:'index-pilot', mode:'snapshot', status:'complete', day:session.day,
    retrieved_at:stamp, exchange_session:session, catalogue, records};
}

function doGet(e) {
  const props = PropertiesService.getScriptProperties();
  const latest = JSON.parse(props.getProperty('LATEST_PILOT') || 'null');
  let result = {feed:'index-pilot', status:'awaiting_capture'};
  if (e?.parameter?.action === 'status') {
    const run = JSON.parse(props.getProperty('PILOT_RUN') || 'null');
    result = {feed:'index-pilot', first:run?.first || null, scheduled:Object.values(run?.slots || {}).sort((a,b) => a-b),
      preflight:run?.preflight || null, observations:(run?.observations || []).map(
      ({target, started, status, elapsed_ms, chains}) => ({target, started, status, elapsed_ms, chains}))};
  } else if (latest && e?.parameter?.since === latest.stamp) {
    result = {feed:'index-pilot', unchanged:true, retrieved_at:latest.stamp};
  } else if (latest) {
    result = JSON.parse(Utilities.ungzip(DriveApp.getFileById(latest.id).getBlob()).getDataAsString());
  }
  return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}
