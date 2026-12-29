// Standalone project owned by the live capture account. No historical-data writes.
const PILOT_INDEX = {
  SENSEX: 'BSE_INDEX|SENSEX',
  FINNIFTY: 'NSE_INDEX|Nifty Fin Service',
  MIDCPNIFTY: 'NSE_INDEX|NIFTY MID SELECT'
};
const PILOT_SAMPLES = 5;
const PILOT_MARK_KEY = /^RESEARCH_MARK_(\d{4}-\d{2}-\d{2})_(1515|close(?:_BFO|_NFO)?)$/;
const PILOT_MARK_DAYS = 90;

function pilotDay_(millis) {
  return Utilities.formatDate(new Date(millis), 'Asia/Kolkata', 'yyyy-MM-dd');
}

function brokerBatch_(requests, allowMissing = false, props = PropertiesService.getScriptProperties(), timeoutSeconds = 15) {
  const token = props.getProperty('UPSTOX_TOKEN')?.trim();
  if (!token) throw new Error('Set UPSTOX_TOKEN in this project');
  const responses = UrlFetchApp.fetchAll(requests.map(({path, params}) => {
    const query = Object.entries(params || {}).map(([k,v]) => k + '=' + encodeURIComponent(v)).join('&');
    return {url:'https://api.upstox.com/v2/' + path + (query ? '?' + query : ''),
      headers:{Accept:'application/json', Authorization:'Bearer ' + token},
      muteHttpExceptions:true, followRedirects:false, timeoutSeconds};
  }));
  if (responses.length && responses.every(r => [401,403].includes(r.getResponseCode())))
    throw new Error('Broker HTTP ' + responses[0].getResponseCode());
  // There is no chain to enrich when every request was throttled or unavailable.
  // Keep partial results and the existing quote archive path for successful chains.
  if (responses.length && requests.every(r => r.path === 'option/chain') &&
      responses.every(r => r.getResponseCode() === 429 || r.getResponseCode() >= 500)) {
    const throttled = responses.some(r => r.getResponseCode() === 429);
    throw new Error('Broker HTTP ' + (throttled ? 429 : responses[0].getResponseCode()));
  }
  return responses.map((response, i) => {
    const code = response.getResponseCode();
    if (code !== 200) {
      if (allowMissing) return null;
      throw new Error(requests[i].path + ' HTTP ' + code);
    }
    let body;
    try { body = JSON.parse(response.getContentText()); } catch (err) { if (allowMissing) return null; throw err; }
    if (body.status !== 'success' || !body.data) {
      if (allowMissing) return null;
      throw new Error('Incomplete ' + requests[i].path);
    }
    return body.data;
  });
}

function pilotPeriod_(hours, at) {
  return hours && (hours.windows || [hours]).find(w=>at >= w.start && at < w.end+60000);
}

function commonSession_(rows, day) {
  if (!Array.isArray(rows)) throw new Error('Invalid market timings');
  const exchanges = {};
  for (const r of rows) {
    if (!['BFO','NFO'].includes(r.exchange) || !Number.isFinite(r.start_time) || !Number.isFinite(r.end_time)
      || r.start_time >= r.end_time || pilotDay_(r.start_time) !== day || pilotDay_(r.end_time) !== day) continue;
    if (!exchanges[r.exchange]) exchanges[r.exchange] = [];
    exchanges[r.exchange].push({start:r.start_time,end:r.end_time});
  }
  for (const [name,periods] of Object.entries(exchanges)) {
    periods.sort((a,b)=>a.start-b.start);
    if (periods.some((w,i)=>i && w.start<=periods[i-1].end)) throw new Error('Overlapping exchange windows');
    exchanges[name] = periods.length===1 ? periods[0] :
      {start:periods[0].start,end:periods[periods.length-1].end,windows:periods};
  }
  const windows = Object.values(exchanges);
  return windows.length ? {day, exchanges, start:Math.min(...windows.map(w=>w.start)), end:Math.max(...windows.map(w=>w.end))} : null;
}

function pilotCatalogue_(day, props = PropertiesService.getScriptProperties()) {
  const previous = JSON.parse(props.getProperty('PILOT_CATALOGUE') || 'null');
  if (previous && previous.day === day && Object.keys(previous.indices).length === Object.keys(PILOT_INDEX).length) return previous;
  const indices = {};
  const symbols = Object.keys(PILOT_INDEX);
  const contracts = brokerBatch_(symbols.map(sym => ({path:'option/contract', params:{instrument_key:PILOT_INDEX[sym]}})), true, props);
  const futures = brokerBatch_(symbols.map(sym => ({path:'instruments/search', params:{query:sym, segments:'FUT',
    exchanges:sym === 'SENSEX' ? 'BSE' : 'NSE', records:30}})), true, props);
  symbols.forEach((sym,i) => {
    if (!Array.isArray(contracts[i])) return;
    const specs = {};
    for (const c of contracts[i]) {
      if (c.underlying_key !== PILOT_INDEX[sym] || !['CE','PE'].includes(c.instrument_type)
        || !/^\d{4}-\d{2}-\d{2}$/.test(c.expiry) || c.expiry < day) continue;
      if (typeof c.weekly !== 'boolean' || !Number.isInteger(c.lot_size) || c.lot_size <= 0) return;
      const spec = {weekly:c.weekly, lot_size:c.lot_size};
      const prev = specs[c.expiry];
      if (prev && (prev.weekly !== spec.weekly || prev.lot_size !== spec.lot_size)) return;
      specs[c.expiry] = spec;
    }
    const dates = Object.keys(specs).sort();
    const monthly = dates.filter(d => !specs[d].weekly).slice(0,3);
    if (!monthly.length) return;
    const selected = dates.filter(d => d <= monthly[monthly.length-1] && (sym === 'SENSEX' || !specs[d].weekly));
    indices[sym] = {option_expiries:selected, contracts:Object.fromEntries(selected.map(d => [d,specs[d]])),
      futures:(Array.isArray(futures[i]) ? futures[i] : []).filter(f => f.underlying_key === PILOT_INDEX[sym] && f.instrument_type === 'FUT'
        && selected.includes(f.expiry)).map(f => ({instrument_key:f.instrument_key, expiry:f.expiry}))};
  });
  const result = {day, indices};
  if (Object.keys(indices).length === symbols.length && futures.every(Array.isArray)) props.setProperty('PILOT_CATALOGUE', JSON.stringify(result));
  return result;
}

function pilotFolder_(props = PropertiesService.getScriptProperties()) {
  const id = props.getProperty('CAPTURE_FOLDER_ID') ||
    (typeof DEPLOYED_CAPTURE_FOLDER !== 'undefined' ? DEPLOYED_CAPTURE_FOLDER : null);
  const folder = DriveApp.getFolderById(id);
  const email = user => String(user?.getEmail() || '').trim().toLowerCase();
  const owner = email(Session.getEffectiveUser());
  const allowed = new Set([owner]);
  if (typeof DEPLOYED_ARCHIVE_COLLABORATOR === 'string' && DEPLOYED_ARCHIVE_COLLABORATOR.trim())
    allowed.add(DEPLOYED_ARCHIVE_COLLABORATOR.trim().toLowerCase());
  if (!owner || folder.isTrashed() || email(folder.getOwner()) !== owner
    || folder.getSharingAccess() !== DriveApp.Access.PRIVATE
    || folder.getEditors().concat(folder.getViewers()).some(user => !allowed.has(email(user))))
    throw new Error('Capture folder owner or sharing does not match deployment settings');
  return folder;
}

function archiveStorage_() {
  try {
    const limit = DriveApp.getStorageLimit(), used = DriveApp.getStorageUsed();
    if (limit > 0 && used >= 0) return limit-used < 2e9 ? 'low' : 'ok';
  } catch (_) {}
  return 'unknown';
}

// Owner-only trigger setup and the initial five samples use a separate lock.
// A stuck setup call must never hold the recurring writer's state lock.
function armPilot() {
  const lock = LockService.getUserLock();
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
  const lock = LockService.getUserLock();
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
      const report = saveSessionCapture_(props, session, started);
      observation.status = report.status;
      observation.chains = report.records.length - 1 + (report.option_only?.records.length || 0);
    } catch (err) {
      observation.status = 'failed';
      // No broker response bodies or authorization material in diagnostics.
      observation.reason = String(err.message).slice(0,180);
    }
    observation.elapsed_ms = Date.now() - started;
    run.observations.push(observation);
    props.setProperty('PILOT_RUN', JSON.stringify(run));
    pilotState_(props, () => chargeRuntime_(props, started));
    // The owner already authorized these pilot triggers. Hand over after a successful
    // capture or the final pilot slot. The worker skips remaining pilot slots.
    if (observation.status === 'complete' || target === run.first+(PILOT_SAMPLES-1)*60000) enableMinuteCapture_();
    if (observation.status === 'failed') throw new Error(observation.reason);
  } finally { lock.releaseLock(); }
}

function prunePilotMarks_(props, day) {
  // Expire only lookup pointers. The original Drive files remain the source of history.
  const first = pilotDay_(Date.parse(day+'T00:00:00+05:30') - (PILOT_MARK_DAYS-1)*86400000);
  for (const key of props.getKeys()) {
    const match = PILOT_MARK_KEY.exec(key);
    if (match && match[1] < first) props.deleteProperty(key);
  }
}

// Store only spot-validated index chains, including healthy symbols in partial reports.
// Each property holds at most one hour. The next expiry overwrites the same keys.
function expiryMinuteUpdates_(props, report) {
  const updates = {};
  const through = Date.parse(report.retrieved_at);
  for (const [sym, scope] of Object.entries(report.catalogue.indices)) {
    if (!Object.hasOwn(PILOT_INDEX,sym) || !scope.option_expiries.includes(report.day)) continue;
    const records = report.records.filter(r => r.label === sym+'|'+report.day);
    if (records.length !== 1) continue;
    const rec = records[0], at = Date.parse(rec.chain_retrieved_at || rec.retrieved_at);
    if (!(at <= through && through-at <= 120000) || pilotDay_(at) !== report.day || !Array.isArray(rec.data)) continue;
    // Match ExpiryChain.atmIndex. Use the actual listing grid for this expiry.
    const spot = rec.data[0]?.underlying_spot_price;
    if (!Number.isFinite(spot) || spot <= 0 || rec.data.some(r => r?.underlying_spot_price !== spot)) continue;
    const chain = rec.data.slice().sort((a,b) => a.strike_price-b.strike_price);
    if (chain.some((r,i) => r.expiry !== report.day || r.underlying_key !== PILOT_INDEX[sym] ||
        !Number.isFinite(r.strike_price) || r.strike_price <= 0 || (i && r.strike_price === chain[i-1].strike_price))) continue;
    const hi = chain.findIndex(r => r.strike_price >= spot);
    if (hi < 0) continue;
    let atm = chain[hi];
    if (atm.strike_price !== spot) {
      if (!hi) continue;
      const lo = chain[hi-1], gap = atm.strike_price-lo.strike_price;
      if (chain.some((r,i) => i && r.strike_price-chain[i-1].strike_price < gap)) continue;
      if (spot-lo.strike_price <= atm.strike_price-spot) atm = lo;
    }
    const ids = [atm.call_options?.instrument_key, atm.put_options?.instrument_key];
    const identified = ids.every(id => typeof id === 'string' && id.trim()) && ids[0].trim() !== ids[1].trim();
    const call = atm.call_options?.option_greeks?.iv, put = atm.put_options?.option_greeks?.iv;
    const iv = identified && Number.isFinite(call) && call > 0 && Number.isFinite(put) && put > 0 ? (call+put)/2 : null;
    const time = new Date(at), key = 'EXPIRY_IV_'+sym+'_'+time.getUTCHours();
    let hour;
    try { hour = JSON.parse(props.getProperty(key)); } catch (_) { /* Start a fresh bucket. */ }
    if (hour?.day > report.day) continue;
    const rows = hour?.day === report.day && Array.isArray(hour.rows) ? hour.rows : [];
    const minute = time.getUTCMinutes();
    if (!rows[minute] || at >= rows[minute][0]) rows[minute] = [at,atm.strike_price,iv];
    updates[key] = JSON.stringify({day:report.day,rows});
  }
  return updates;
}

function expiryMinuteHistory_(values, report) {
  const series = {}, through = Date.parse(report.retrieved_at);
  for (const [name,value] of Object.entries(values)) {
    const match = /^EXPIRY_IV_(SENSEX|FINNIFTY|MIDCPNIFTY)_([0-9]{1,2})$/.exec(name);
    if (!match || !report.catalogue.indices[match[1]]?.option_expiries.includes(report.day)) continue;
    let hour;
    try { hour = JSON.parse(value); } catch (_) { continue; }
    if (hour?.day !== report.day || !Array.isArray(hour.rows) || hour.rows.length > 60) continue;
    for (const point of hour.rows) {
      if (!Array.isArray(point) || point.length !== 3) continue;
      const [at,k,iv] = point;
      if (!(Number.isSafeInteger(at) && at > 0 && at <= through && Number.isFinite(k) && k > 0 &&
          (iv === null || Number.isFinite(iv) && iv > 0))) continue;
      if (!series[match[1]]) series[match[1]] = [];
      series[match[1]].push([at,k,iv]);
    }
  }
  for (const rows of Object.values(series)) rows.sort((a,b) => a[0]-b[0]);
  return {day:report.day,series};
}

// Only short property transactions belong here. Broker, trigger and Drive
// operations can take longer than a minute, including after a server error.
function pilotState_(props, action) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(3000)) {
    props.setProperty('LAST_PILOT_OVERLAP', new Date().toISOString());
    throw new Error('Pilot state busy');
  }
  try { return action(); } finally { lock.releaseLock(); }
}

function saveSessionCapture_(props, session, started) {
  let folder;
  try { folder = pilotFolder_(props); } catch (_) { throw new Error('Capture folder unavailable or sharing mismatch'); }
  const report = pilotSnapshot_(session,props,started);
  const captured = Date.parse(report.retrieved_at);
  const closes = Object.entries(session.exchanges || {}).filter(([,w]) => started >= w.end && captured < w.end+60000);
  const close = started >= session.end;
  const exceeded = captured >= session.end + (close ? 60000 : 0) || captured - started > 55000;
  const observed = report.records.concat(report.option_only?.records || []).filter(r => r.label !== 'quotes');
  const timed = reportsAt => observed.length > 0 && observed.every(r =>
    Math.floor(Date.parse(r.chain_retrieved_at)/60000) === Math.floor(reportsAt/60000));
  const anchor = Date.parse(session.day+'T15:15:00+05:30');
  const marks = timed(anchor) ? ['1515'] : [];
  if (closes.length === 2 && closes[0][1].end === closes[1][1].end && timed(closes[0][1].end)) marks.push('close');
  else for (const [exchange, w] of closes) {
    const covered = Object.keys(report.catalogue.indices).concat(Object.keys(report.option_only?.indices || {}))
      .some(sym => (sym === 'SENSEX' ? 'BFO' : 'NFO') === exchange);
    if (covered && timed(w.end)) marks.push('close_'+exchange);
  }
  if (!session.exchanges && close && timed(session.end)) marks.push('close');
  report.capture_slot = marks.some(m=>m.startsWith('close')) ? 'close' : marks[0] || 'minute';
  const name = session.day + '_snapshot_' + Utilities.formatDate(new Date(started),'Asia/Kolkata','HHmmss') + '_' + report.status + '.json.gz';
  const blob = Utilities.gzip(Utilities.newBlob(JSON.stringify(report),'application/json'), name);
  let receipt;
  try {
    receipt = writePilotArchive_(props, folder, name, blob);
  } catch (_) { throw new Error('Capture archive write incomplete'); }
  if (report.archive_only?.records.some(r=>r.reason==='broker_authorization'))
    throw new Error('UPSTOX_TOKEN authorization failed');
  if (report.archive_only?.records.some(r=>r.reason==='quote_transport'))
    throw new Error('Broker quote transport failed');
  if (exceeded) throw new Error('Capture exceeded observation window');
  const spotSymbols = Object.keys(report.catalogue.indices);
  const optionOnly = Object.keys(report.option_only?.indices || {});
  const symbols = spotSymbols.concat(optionOnly);
  // An archive with only raw evidence cannot advance a public pointer or a research mark.
  if (!symbols.length) throw new Error('No complete index with a fresh index quote or option quote');
  const slot = Math.floor(started/60000);
  const history = rememberPilotHistory_(report, receipt.id);
  const pointer = JSON.stringify({id:receipt.id, stamp:report.retrieved_at, slot, symbols, history});
  const missing = Object.keys(PILOT_INDEX).filter(sym => {
    const w = session.exchanges?.[sym==='SENSEX'?'BFO':'NFO'] || (!session.exchanges && session);
    return pilotPeriod_(w,started) && !symbols.includes(sym);
  });
  const success = {at:report.retrieved_at, slot, status:report.status, spot_symbols:spotSymbols,
    option_only:optionOnly, missing_symbols:missing, marks};
  const writer = JSON.stringify({at:report.retrieved_at, writer:receipt.writer, storage:receipt.storage});
  // Only a verified Drive receipt may move a pointer. A slow write may
  // finish after the next one. Merge its actual IV minute and research mark
  // without replacing a newer snapshot, including per-symbol partial feeds.
  pilotState_(props, () => {
    const updates = {};
    const newer = key => {
      const prior = JSON.parse(props.getProperty(key) || 'null');
      return !prior || (slot > (prior.slot ?? Math.floor(Date.parse(prior.stamp)/60000)) &&
        captured >= Date.parse(prior.stamp));
    };
    if (newer('LATEST_PILOT')) {
      Object.assign(updates, {LATEST_PILOT:pointer, LAST_PILOT_SUCCESS:JSON.stringify(success), LAST_ARCHIVE_WRITER:writer});
      if (receipt.writer === 'secondary_fallback' || receipt.recovered) updates.LAST_PRIMARY_WRITE_FALLBACK = writer;
    }
    try {
      Object.assign(updates,expiryMinuteUpdates_(props,report));
    } catch (_) {
      console.warn('Expiry IV history unavailable for this capture');
    }
    for (const sym of spotSymbols) if (newer('LATEST_'+sym)) updates['LATEST_'+sym] = pointer;
    for (const mark of marks) {
      const key = 'RESEARCH_MARK_' + session.day + '_' + mark;
      if (newer(key)) updates[key] = pointer;
    }
    if (Object.keys(updates).length) props.setProperties(updates);
  });
  return report;
}

function enableMinuteCapture_() {
  const props = PropertiesService.getScriptProperties();
  const triggers = ScriptApp.getProjectTriggers();
  for (const [handler, minutes] of [['captureSessionMinute',1],['recoverPilotSchedule',30]]) {
    const installed = triggers.filter(t => t.getHandlerFunction() === handler);
    if (!installed.length) ScriptApp.newTrigger(handler).timeBased().everyMinutes(minutes).create();
    for (const duplicate of installed.slice(1)) ScriptApp.deleteTrigger(duplicate);
  }
  if (props.getProperty('MINUTE_SCHEDULE') !== 'enabled') props.setProperty('MINUTE_SCHEDULE', 'enabled');
}

function recoverPilotSchedule() {
  const started = Date.now(), props = PropertiesService.getScriptProperties();
  try {
    recoverPilotScheduleWorker_(props);
  } finally {
    pilotState_(props, () => chargeRuntime_(props, started));
  }
}

function recoverPilotScheduleWorker_(props) {
  if (props.getProperty('MINUTE_SCHEDULE') !== 'enabled') return;
  const lock = LockService.getUserLock();
  if (lock.tryLock(100)) {
    try { enableMinuteCapture_(); } finally { lock.releaseLock(); }
  }
  // Never hold the minute writer's lock during external checks.
  const now = Date.now();
  let failure;
  try { checkPilotContinuity_(props, now); } catch (err) { failure = err; }
  try { warnBrokerRenewal_(props, now); }
  catch (err) {
    if (!failure) throw err;
    const reminder = /^Volatility Lab: renew Upstox Analytics access by \d{4}-\d\d-\d\d IST\./.exec(err.message);
    throw new Error((reminder ? reminder[0] : 'Check broker renewal.') + ' ' +
      (String(failure.message).startsWith('Volatility Lab requires attention.') ?
        failure.message : 'Check the collector watchdog.'));
  }
  if (failure) throw failure;
}

// Independent of the other Google account, GitHub Actions and the Worker.
// Only public receipts are read. A sustained outage raises a Google trigger failure.
function checkPilotContinuity_(props, now) {
  const day = pilotDay_(now);
  const actions = 'https://api.github.com/repos/pankagsaini/volatility-lab/actions/workflows/';
  const urls = [
    'https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/exchange-calendar.json',
    'https://script.google.com/macros/s/AKfycbxDbTwpiRAE9ZRoGGWTyTncZhwUPmTnimv0HyejOiJilfS7lPnxZsF4mj701Fd4jdz5qQ/exec?action=status',
    'https://api.upstox.com/v2/market/timings/' + day,
    actions+'capture-health.yml/runs?branch=master&per_page=30'
  ];
  let batch = [];
  try {
    batch = UrlFetchApp.fetchAll(urls.map(url=>({url, muteHttpExceptions:true, timeoutSeconds:5})));
  } catch (_) { /* Treat an unreachable dependency as unverified. */ }
  const issues = [];
  let github = 'transport';
  const fresh = (stamp, minutes) => stamp > 0 && stamp <= now+60000 && now-stamp <= minutes*60000;
  const read = i => {
    try {
      if (batch[i].getResponseCode() === 200) return JSON.parse(batch[i].getContentText()) || {};
    } catch (_) {}
    return {};
  };
  if (!batch.length) issues.push('external heartbeat unavailable');
  else {
    const site = read(0), primary = read(1), timing = read(2), health = read(3);
    if (!fresh(Date.parse(site.checked_at), 30*60)) issues.push('website or daily publication');
    if (!fresh(Number(primary.watchdog_at_ms), 100)) issues.push('primary watchdog');
    if (primary.archive_storage !== 'ok') issues.push('primary Drive storage');
    if (timing.status !== 'success' || !Array.isArray(timing.data)) issues.push('exchange timings');
    else {
      const session = commonSession_(timing.data, day);
      const active = hours => {
      const w = pilotPeriod_(hours,now);
      return w && now >= w.start + 8*60000 && now <= w.end;
    };
      if (active(session?.exchanges.NFO) && !fresh(Number(primary.last_snapshot_at_ms), 8))
        issues.push('primary capture');
      if (Object.values(session?.exchanges || {}).some(active)) {
        const writer = JSON.parse(props.getProperty('LAST_ARCHIVE_WRITER') || 'null');
        if (!fresh(Date.parse(writer?.at), 8) || writer?.writer !== 'primary') issues.push('secondary capture or archive');
      }
    }
    // A failed public status read is not evidence that either producer stopped.
    // Keep the same threshold and the same four dependency reads.
    const runs = Array.isArray(health.workflow_runs) && health.workflow_runs.every(r =>
      r && typeof r.event === 'string' && Number.isFinite(Date.parse(r.created_at)))
      ? health.workflow_runs : null;
    const backup = r => r.event === 'workflow_dispatch' && r.display_title === 'Cloudflare backup' &&
      r.actor?.login === 'volatility-lab-scheduler[bot]' && r.run_attempt === 1;
    if (!runs) {
      issues.push('GitHub health status unavailable');
      let http;
      try { http = batch[3].getResponseCode(); } catch (_) {}
      if (Number.isInteger(http)) github = http === 200 ? 'invalid' : 'HTTP ' + http;
    } else {
      github = 'ok';
      if (!runs.some(r=>backup(r) && fresh(Date.parse(r.created_at), 240))) issues.push('Cloudflare schedule');
      if (!runs.some(r=>(r.event === 'schedule' || backup(r)) && r.conclusion === 'success' &&
          fresh(Date.parse(r.created_at), 180))) issues.push('automated health check');
    }
  }
  const key = 'CONTINUITY_WATCH';
  const previous = JSON.parse(props.getProperty(key) || '{}');
  const next = {};
  const due = [];
  // One good poll between read failures must not reset the daily alert.
  // Only the GitHub read is debounced. Capture failures keep independent clocks.
  const statusIssue = 'GitHub health status unavailable';
  const prior = previous[statusIssue];
  if (prior?.alerted && !issues.includes(statusIssue)) {
    if (github !== 'ok') next[statusIssue] = {...prior, healthySince:0};
    else if (!prior.healthySince || now-prior.healthySince < 20*60000)
      next[statusIssue] = {...prior, healthySince:prior.healthySince || now};
  }
  for (const issue of issues) {
    const item = previous[issue] || {since:now};
    delete item.healthySince;
    if (now-item.since >= 20*60000 && (!item.alerted || now-item.alerted >= 86400000)) {
      due.push(issue);
      item.alerted = now;
    }
    next[issue] = item;
  }
  const status = {WATCHDOG_AT_MS:String(now), [key]:JSON.stringify(next), GITHUB_HEALTH_READ:github};
  if (github === 'ok') status.GITHUB_HEALTH_OK_MS = String(now);
  props.setProperties(status);
  if (due.length) throw new Error('Volatility Lab requires attention. Check ' + due.join(', ') + '.');
}

// Keep [bucket, total] compatible with the previous reader. The optional
// third field is 15 four-digit base-36 millisecond totals (60 ASCII bytes).
// A missing or inconsistent breakdown, e.g. after rollback, cannot earn credit.
function pilotRuntimeParts_(row) {
  const packed = row[2];
  if (typeof packed !== 'string' || !/^[0-9a-z]{60}$/.test(packed)) return null;
  const parts = packed.match(/.{4}/g).map(value => parseInt(value,36));
  return parts.reduce((sum, ms)=>sum+ms,0) === row[1] ? parts : null;
}

function runtimeWindow_(props, now) {
  const prior = JSON.parse(props.getProperty('MINUTE_RUNTIME') || '{}');
  const bucket = Math.floor(now/900000)*900000;
  const buckets = (prior.buckets || []).filter(([at])=>at >= bucket-86400000);
  if (!prior.buckets && prior.ms > 0 && now < prior.start+86400000) buckets.push([bucket,prior.ms]);
  let ms = buckets.reduce((sum, row)=>sum+row[1],0);
  const oldest = buckets[0];
  if (oldest && oldest[0] === bucket-86400000) {
    const parts = pilotRuntimeParts_(oldest);
    // A run belongs to the minute when it finished. Retain everything in
    // the boundary minute until that entire minute is older than 24 hours.
    if (parts) ms -= parts.slice(0,Math.floor((now-bucket)/60000)).reduce((sum,n)=>sum+n,0);
  }
  return {buckets, ms};
}

function chargeRuntime_(props, started) {
  const {buckets} = runtimeWindow_(props, Date.now());
  const now = Date.now(), bucket = Math.floor(now/900000)*900000;
  const elapsed = Math.ceil(Math.max(0,now-started));
  // Reading the property may straddle the boundary while the script lock is held.
  while (buckets.length && buckets[0][0] < bucket-86400000) buckets.shift();
  let last = buckets[buckets.length-1];
  if (!last || last[0] !== bucket) {
    last = [bucket,0];
    buckets.push(last);
  }
  const minute = Math.floor((now-bucket)/60000);
  const parts = last[1] === 0 ? Array(15).fill(0) : pilotRuntimeParts_(last);
  last[1] += elapsed;
  if (parts && parts[minute]+elapsed < 36**4) {
    parts[minute] += elapsed;
    last[2] = parts.map(ms=>ms.toString(36).padStart(4,'0')).join('');
  } else last.length = 2;
  const packed = JSON.stringify({buckets});
  // Normal case at most 97 rows. Keep the old conservative representation
  // for exceptional data rather than exceeding the 9 KB per-property limit.
  props.setProperty('MINUTE_RUNTIME', packed.length <= 8800 ? packed :
    JSON.stringify({buckets:buckets.map(([at,n])=>[at,n])}));
}

function captureSessionMinute() {
  const started = Date.now(), props = PropertiesService.getScriptProperties();
  // Include timing, paused and off-session invocations in the same rolling budget.
  try {
    captureSessionWorker_(props, started);
  } finally {
    pilotState_(props, () => chargeRuntime_(props, started));
  }
}

function captureSessionWorker_(props, started) {
  // Reuse the existing outer window only. Compute India Standard Time without
  // a service call and keep the locked runtime charge on every return.
  const slot = Math.floor(started/60000);
  const minute = (slot+330)%1440;
  if (minute < 420 || minute > 22*60) return;
  const day = new Date(started+330*60000).toISOString().slice(0,10);
  const midnight = (slot-minute)*60000;
  const run = JSON.parse(props.getProperty('PILOT_RUN') || 'null');
  if (run && started < run.first + PILOT_SAMPLES*60000) return;
  let claimed = false;
  try {
    // After the daily check succeeds, the scheduler setting is irrelevant
    // to this branch. Continue to read the current exchange timetable.
    if (props.getProperty('PILOT_TRIGGER_CHECK_DAY') !== day && props.getProperty('MINUTE_SCHEDULE') === 'enabled') {
      const setup = LockService.getUserLock();
      if (setup.tryLock(100)) {
        try {
          enableMinuteCapture_();
          props.setProperty('PILOT_TRIGGER_CHECK_DAY',day);
        } catch (_) { console.log('Pilot trigger verification unavailable'); }
        finally { setup.releaseLock(); }
      }
    }
    let timing = JSON.parse(props.getProperty('MINUTE_TIMING') || 'null');
    // Preopen or incomplete timing responses can gain a segment later in the day.
    const incomplete = Object.keys(timing?.session?.exchanges || {}).length < 2;
    if (timing?.day !== day || (incomplete && started >= (timing.retry_at || 0))) {
      const sameDay = timing?.day === day;
      const session = sameDay ? timing.session : null;
      if (!sameDay) prunePilotMarks_(props,day);
      timing = {day, session, retry_at:started+5*60000};
      // A hung timing request may reserve only this minute. The ordinary
      // five-minute backoff is for a received empty/incomplete timetable.
      const pending = JSON.stringify({day, session, retry_at:(slot+1)*60000});
      const reserved = pilotState_(props, () => {
        const prior = JSON.parse(props.getProperty('MINUTE_TIMING') || 'null');
        if (Math.floor(Date.now()/60000) !== slot) return false;
        if (prior?.day === day && (prior.retry_at > started || Object.keys(prior.session?.exchanges || {}).length >= 2)) return false;
        props.setProperty('MINUTE_TIMING',pending);
        return true;
      });
      if (!reserved) return;
      try {
        const [rows] = brokerBatch_([{path:'market/timings/'+day}],false,props);
        const fresh = commonSession_(rows,day);
        if (fresh) timing.session = fresh;
        pilotState_(props, () => {
          if (props.getProperty('MINUTE_TIMING') === pending) props.setProperty('MINUTE_TIMING',JSON.stringify(timing));
        });
      } catch (err) {
        // A failed refresh should not suspend a segment whose own hours were verified.
        if (!session) throw err;
      }
    }
    const session = timing.session;
    if (!session || started < session.start || started >= session.end+60000) return;
    if (!Object.values(session.exchanges || {common:session}).some(w=>pilotPeriod_(w,started))) return;
    const close = Math.floor((session.end-midnight)/60000);
    const exit = Math.max(Math.floor((session.start-midnight)/60000),Math.min(915,close-15));
    // Match the primary consumer policy: 85 minutes, protecting 90 seconds for
    // each later research mark. Do not assume a paid Workspace account.
    const protectedMinutes = new Set([exit,...Object.values(session.exchanges || {common:session}).map(w=>Math.floor((w.end-midnight)/60000))]);
    const limit = 85*60000 - [...protectedMinutes].filter(m=>m>minute).length*90000;
    claimed = pilotState_(props, () => {
      const now = Date.now();
      if (Math.floor(now/60000) !== slot || Number(props.getProperty('PILOT_CLAIM_MINUTE')) >= slot) return false;
      const last = JSON.parse(props.getProperty('LATEST_PILOT') || 'null');
      if (last && (last.slot ?? Math.floor(Date.parse(last.stamp)/60000)) >= slot) return false;
      const usedMs = runtimeWindow_(props,now).ms + (now-started);
      if (usedMs >= limit) {
        props.setProperty('LAST_PILOT_BUDGET_SKIP', JSON.stringify({at:new Date(started).toISOString(), used_ms:usedMs, limit_ms:limit}));
        return false;
      }
      // No cleanup is needed after a killed worker. The next slot wins.
      props.setProperty('PILOT_CLAIM_MINUTE', String(slot));
      return true;
    });
    if (!claimed) return;
    saveSessionCapture_(props,session,started);
  } catch (err) {
    const reason = String(err.message || '');
    let category = 'capture_failed';
    if (reason.includes('Capture folder unavailable')) category = 'archive_folder';
    else if (reason.includes('archive write')) category = 'archive_write';
    else if (/HTTP (401|403)|UPSTOX_TOKEN/.test(reason)) category = 'broker_authorization';
    else if (reason.includes('HTTP 429')) category = 'broker_throttled';
    else if (reason==='Broker quote transport failed') category = 'broker_unavailable';
    else if (/HTTP 5\d\d/.test(reason)) category = 'broker_unavailable';
    else if (/market\/timings|market timings/.test(reason)) category = 'market_timings';
    else if (reason.includes('fresh index quote')) category = 'stale_quotes';
    pilotState_(props, () => {
      const prior = JSON.parse(props.getProperty('LAST_PILOT_ERROR') || 'null');
      if (!prior || prior.slot <= slot) {
        props.setProperty('LAST_PILOT_ERROR',JSON.stringify({at:new Date(started).toISOString(), slot, reason:category}));
      }
      // A verified failed attempt can retry in the same minute. Never clear
      // another worker's claim if this one finished late.
      if (claimed && props.getProperty('PILOT_CLAIM_MINUTE') === String(slot)) props.deleteProperty('PILOT_CLAIM_MINUTE');
    });
    throw err;
  }
}

// Option chains have no trade event time. Only the matching full quote can
// supply a dated LTP. A valid book does not imply a recent trade.
function pilotTrade_(quote, stamp) {
  if (!Number.isFinite(quote?.last_price) || quote.last_price <= 0 ||
      !captureQuoteFresh_(quote.timestamp, stamp) || !captureQuoteFresh_(quote.last_trade_time, stamp) ||
      timestampMillis_(quote.last_trade_time) > timestampMillis_(quote.timestamp)) return null;
  return {ltp:quote.last_price, last_trade_time:quote.last_trade_time};
}

// No second trigger. Reserve at most one of each exceptional read per IST
// day, outside the capture lock, before the 80 minute warning threshold.
function reservePilotRetry_(props, day, invocation, kind, secondsLeft) {
  try {
    return pilotState_(props, () => {
      const now = Date.now(), minute = Math.floor(invocation/60000);
      const key = 'PILOT_RETRY_'+kind;
      if (now < invocation || now+secondsLeft*1000 >= (minute+1)*60000 ||
          now-invocation > 12000 || !Number.isFinite(minute) || pilotDay_(now) !== day ||
          Number(props.getProperty('PILOT_CLAIM_MINUTE')) !== minute ||
          props.getProperty(key) === day) return false;
      const budget = runtimeWindow_(props,now).ms;
      if (!(budget >= 0 && budget + 60000 < 80*60000)) return false;
      props.setProperty(key,day);
      return true;
    });
  } catch (_) { return false; }
}

// fetchAll loses every result on a thrown DNS/address failure. Never retry
// HTTP refusals, throttling, malformed payloads, quotes or a stale minute.
function pilotChains_(chains, props, session, invocation) {
  const batch = chains.map(({sym,expiry}) => ({path:'option/chain',
    params:{instrument_key:PILOT_INDEX[sym],expiry_date:expiry}}));
  try { return brokerBatch_(batch,true,props); }
  catch (error) {
    if (!/^Address unavailable:\s*https:\/\/api\.upstox\.com\/v2\/option\/chain\?/.test(String(error?.message || '')) ||
        batch.length > 16 || invocation+60000 >= session.end ||
        !reservePilotRetry_(props,session.day,invocation,'ADDRESS',25)) throw error;
    Utilities.sleep(1100);
    if (Date.now()+23000 >= (Math.floor(invocation/60000)+1)*60000) throw error;
    return brokerBatch_(batch,true,props,4);
  }
}

function pilotOpeningGrid_(data, expiry) {
  if (!Array.isArray(data) || !data.length) return null;
  const spot = data[0]?.underlying_spot_price, grid = new Map(), ids = new Set();
  let atm;
  if (!(Number.isFinite(spot) && spot > 0)) return null;
  for (const r of data) {
    const k = r?.strike_price;
    if (!Number.isFinite(k) || k <= 0 || grid.has(k) || r.expiry !== expiry ||
        r.underlying_key !== PILOT_INDEX.FINNIFTY || r.underlying_spot_price !== spot) return null;
    const pair = [r.call_options?.instrument_key, r.put_options?.instrument_key];
    for (const id of pair) {
      if (typeof id !== 'string' || !/^NSE_FO\|\d+$/.test(id) || ids.has(id)) return null;
      ids.add(id);
    }
    grid.set(k,pair);
    const distance = atm && Math.abs(k-spot)-Math.abs(atm.strike_price-spot);
    if (!atm || distance < 0 || (distance === 0 && k < atm.strike_price)) atm = r;
  }
  const strikes = [...grid.keys()].sort((a,b)=>a-b);
  const hi = strikes.findIndex(k=>k>=spot);
  if (hi < 0 || (strikes[hi] !== spot && (!hi || strikes.some((k,i)=>
      i && k-strikes[i-1] < strikes[hi]-strikes[hi-1])))) return null;
  return {grid, strike:atm.strike_price, valid:[atm.call_options,atm.put_options].every(leg=>
    Number.isFinite(leg.option_greeks?.iv) && leg.option_greeks.iv > 0)};
}

function pilotOpeningRetry_(session, invocation, props, chains, rows, chainStamp) {
  const open = Date.parse(session.day+'T09:15:00+05:30');
  if (session.exchanges?.NFO?.start !== open || invocation < open || invocation >= open+60000 ||
      Date.parse(chainStamp) < invocation || Date.parse(chainStamp) >= open+60000) return null;
  const i = chains.findIndex(c=>c.sym === 'FINNIFTY');
  if (i < 0) return null;
  const expiry = chains[i].expiry;
  if (chains.some(c=>c.sym === 'FINNIFTY' && c.expiry < expiry)) return null;
  const original = pilotOpeningGrid_(rows[i],expiry);
  if (!original || original.valid || !reservePilotRetry_(props,session.day,invocation,'FIN_OPEN',26)) return null;
  try {
    // Allow the broker's first Greeks to arrive. Keep the full time reserve
    // for the normal quote request and never assign a later slot to 09:15.
    const delay = Date.parse(chainStamp)+4500-Date.now();
    if (delay > 0 && delay <= 4500) Utilities.sleep(delay);
    if (Date.now()+21000 >= open+60000) return null;
    const [fresh] = brokerBatch_([{path:'option/chain',params:{
      instrument_key:PILOT_INDEX.FINNIFTY,expiry_date:expiry}}],true,props,4);
    const received = Date.now(), next = pilotOpeningGrid_(fresh,expiry);
    if (received <= Date.parse(chainStamp) || received+16000 >= open+60000 ||
        !next?.valid || original.strike !== next.strike || original.grid.size !== next.grid.size) return null;
    for (const [strike,pair] of original.grid) {
      const keys = next.grid.get(strike);
      if (!keys || keys[0] !== pair[0] || keys[1] !== pair[1]) return null;
    }
    return {i, data:fresh, stamp:new Date(received).toISOString()};
  } catch (_) { return null; }
}

// Only a previously committed history can satisfy the next expiry read.
// Tie its bytes to the Drive receipt, not to a mutable "latest" cache key.
function pilotHistoryDigest_(text) {
  return Utilities.base64EncodeWebSafe(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256,
    text,Utilities.Charset.UTF_8));
}

function rememberPilotHistory_(report, id) {
  const hashes = {};
  try {
    for (const r of report.records) {
      if (!r.label.endsWith('|'+report.day) || !r.straddle_anchor_strike || r.anchor_history_unavailable) continue;
      const text = JSON.stringify({id,stamp:report.retrieved_at,label:r.label,
        straddle_anchor_strike:r.straddle_anchor_strike,straddle_history:r.straddle_history,
        dual_straddle_history:r.dual_straddle_history});
      if (text.length > 94000 || /[^\x20-\x7e]/.test(text)) continue;
      const digest = pilotHistoryDigest_(text);
      CacheService.getScriptCache().put('history:'+digest,text,180);
      hashes[r.label] = digest;
    }
  } catch (_) { /* Optional. Drive is the authority. */ }
  return Object.keys(hashes).length ? hashes : undefined;
}

function recalledPilotHistory_(latest,label) {
  try {
    const digest = latest.history?.[label];
    if (!digest) return null;
    const text = CacheService.getScriptCache().get('history:'+digest);
    if (!text || pilotHistoryDigest_(text) !== digest) return null;
    const row = JSON.parse(text);
    if (row.id === latest.id && row.stamp === latest.stamp && row.label === label &&
        Array.isArray(row.straddle_history) && Array.isArray(row.dual_straddle_history)) return row;
  } catch (_) { /* Recover the original archive below. */ }
  return null;
}

function pilotSnapshot_(session, props = PropertiesService.getScriptProperties(), invocation = Date.now()) {
  const indices = {}, chains = [], cutoffs = {}, started = Date.now();
  for (const [sym, scope] of Object.entries(pilotCatalogue_(session.day,props).indices)) {
    const window = session.exchanges?.[sym === 'SENSEX' ? 'BFO' : 'NFO'] || (!session.exchanges && session);
    if (!pilotPeriod_(window,started)) continue;
    // BSE 20261125-25 and NSE/FAOP/77356: expiring contracts stop before the segment closes.
    const regular = window.start === Date.parse(session.day+'T09:15:00+05:30');
    const cutoff = regular && session.day >= '2026-12-07' ? Math.min(window.end,Date.parse(session.day+'T15:30:00+05:30')) : window.end;
    cutoffs[sym] = cutoff;
    const dates = scope.option_expiries.filter(d => d > session.day || (d === session.day && started < cutoff));
    if (!dates.length) continue;
    indices[sym] = {...scope, option_expiries:dates, contracts:Object.fromEntries(dates.map(d=>[d,scope.contracts[d]])),
      futures:scope.futures.filter(f=>dates.includes(f.expiry))};
    for (const expiry of dates) chains.push({sym, expiry});
  }
  if (!chains.length) throw new Error('No trading index contracts');
  const rows = pilotChains_(chains, props, session, invocation);
  const chainStamp = new Date().toISOString();
  const keys = new Set([...Object.values(PILOT_INDEX), 'NSE_INDEX|India VIX']);
  const previous = {};
  const archives = new Map();
  for (const {sym, expiry} of chains) {
    if (expiry !== session.day) continue;
    try {
      const latest = JSON.parse(props.getProperty('LATEST_'+sym) || props.getProperty('LATEST_PILOT') || 'null');
      if (!latest || pilotDay_(Date.parse(latest.stamp)) !== session.day) continue;
      const label = sym+'|'+expiry;
      const cached = recalledPilotHistory_(latest,label);
      if (cached) { previous[label] = cached; continue; }
      if (!archives.has(latest.id)) {
        const saved = JSON.parse(Utilities.ungzip(DriveApp.getFileById(latest.id).getBlob()).getDataAsString());
        archives.set(latest.id, saved.records);
      }
      previous[label] = archives.get(latest.id).find(r => r.label === label);
      if (previous[label]?.anchor_history_unavailable) previous[label] = {unavailable:true};
    } catch (_) {
      previous[sym+'|'+expiry] = {unavailable:true};
    }
  }
  const retry = pilotOpeningRetry_(session,invocation,props,chains,rows,chainStamp);
  const invalid = new Map();
  for (const scope of Object.values(indices)) scope.futures.forEach(f => keys.add(f.instrument_key));
  let records = chains.map(({sym,expiry},i) => {
    const data = retry?.i === i ? retry.data : rows[i];
    if (!Array.isArray(data) || !data.length || data.some(r => !r || r.underlying_key !== PILOT_INDEX[sym] || r.expiry !== expiry
      || !Number.isFinite(r.strike_price) || r.strike_price <= 0 ||
      !Number.isFinite(r.underlying_spot_price) || r.underlying_spot_price <= 0 ||
      r.underlying_spot_price !== data[0].underlying_spot_price) || new Set(data.map(r=>r.strike_price)).size !== data.length) {
      invalid.set(sym,'incomplete_expiries');
      return null;
    }
    const spot = data[0].underlying_spot_price;
    const sorted = data.slice().sort((a,b) => a.strike_price-b.strike_price);
    const atm = sorted.reduce((a,b) => Math.abs(a.strike_price-spot) <= Math.abs(b.strike_price-spot) ? a : b);
    const label = sym + '|' + expiry;
    const anchor = expiry === session.day && !previous[label]?.unavailable ? previous[label]?.straddle_anchor_strike || atm.strike_price : null;
    const selected = new Set(anchor ? [anchor] : []);
    const center = sorted.indexOf(atm);
    for (const offset of [0,1,2,3,4,5,7,10]) {
      for (const n of [center-offset,center+offset]) if (sorted[n]) selected.add(sorted[n].strike_price);
    }
    for (const side of ['call_options','put_options']) {
      const sign = side === 'call_options' ? 1 : -1;
      const points = sorted.filter(r => r[side]?.option_greeks?.iv > 0 &&
        r[side].option_greeks.delta * sign > 0 && r[side].option_greeks.delta * sign < 1);
      for (const target of [.1,.25]) {
        for (const group of [points,points.filter(r => (r.strike_price-spot)*sign > 0)]) {
          let below, above;
          for (const row of group) {
            const d = sign * row[side].option_greeks.delta;
            if (d <= target && (!below || d > sign*below[side].option_greeks.delta)) below = row;
            if (d >= target && (!above || d < sign*above[side].option_greeks.delta)) above = row;
          }
          for (const row of [below,above]) if (row) selected.add(row.strike_price);
        }
      }
    }
    for (const row of sorted) if (selected.has(row.strike_price)) {
      for (const side of ['call_options','put_options']) if (row[side]?.instrument_key) keys.add(row[side].instrument_key);
    }
    return {label, chain_retrieved_at:retry?.i === i ? retry.stamp : chainStamp, straddle_anchor_strike:anchor, anchor_history_unavailable:!!previous[label]?.unavailable, data};
  });
  const batches = [];
  let batch = [];
  for (const key of keys) {
    if (encodeURIComponent(batch.concat(key).join(',')).length > 1650) { batches.push(batch); batch = []; }
    batch.push(key);
  }
  if (batch.length) batches.push(batch);
  let blocks;
  try {
    blocks = brokerBatch_(batches.map(group => ({path:'market-quote/quotes', params:{instrument_key:group.join(',')}})), true, props);
  } catch (error) {
    blocks = [];
    const denied = /^(Broker HTTP (401|403)|Set UPSTOX_TOKEN in this project)$/.test(String(error?.message || ''));
    for (const sym of Object.keys(indices)) invalid.set(sym,denied ? 'broker_authorization' : 'quote_transport');
  }
  const quotes = Object.assign({}, ...blocks);
  const byKey = new Map();
  for (const q of Object.values(quotes)) {
    const token = q?.instrument_token;
    if (token) byKey.set(token, byKey.has(token) ? null : q);
  }
  const stamp = new Date().toISOString();
  const now = Date.parse(stamp);
  const optionOnly = {indices:{}, records:[]};
  const raw = {indices:{}, records:[]};
  if (retry) raw.opening_original = {label:'FINNIFTY|'+chains[retry.i].expiry,
    chain_retrieved_at:chainStamp, data:rows[retry.i]};
  // Enforce the same cutoff by actual receipt time, including the exact millisecond.
  // Keep any later expiries eligible without exposing the expired contract.
  records = records.filter(rec => {
    if (!rec) return false;
    const [sym,expiry] = rec.label.split('|');
    if (expiry !== session.day || Date.parse(chainStamp) < cutoffs[sym]) return true;
    const scope = indices[sym];
    raw.indices[sym] = scope;
    raw.records.push({label:rec.label, chain_retrieved_at:chainStamp, retrieved_at:stamp,
      reason:'expiry_cutoff', data:rec.data});
    const dates = scope.option_expiries.filter(d=>d!==expiry);
    if (dates.length) {
      indices[sym] = {...scope, option_expiries:dates, contracts:Object.fromEntries(dates.map(d=>[d,scope.contracts[d]])),
        futures:scope.futures.filter(f=>f.expiry!==expiry)};
    } else {
      delete indices[sym];
    }
    return false;
  });
  for (const sym of Object.keys(indices)) {
    const q = byKey.get(PILOT_INDEX[sym]);
    const age = now - timestampMillis_(q?.timestamp);
    const end = pilotPeriod_(session.exchanges?.[sym==='SENSEX'?'BFO':'NFO'] ?? session,started).end;
    // Reject a crossed window before quote enrichment mutates the received chains.
    // A denied or failed quote batch already forces private-only storage. Keep its actionable cause.
    const quoteFailed = ['broker_authorization','quote_transport'].includes(invalid.get(sym));
    if (!quoteFailed && ((started < end && now >= end) || now >= end+60000 || now-invocation > 55000 ||
        (invocation < session.end && now >= session.end))) invalid.set(sym,'session_boundary');
    if (invalid.has(sym) || (q?.last_price > 0 && age >= 0 && age <= 120000)) continue;
    // The cash index can stop ticking while its options are still trading.
    // Keep independently timestamped option prices out of spot-based signals.
    const usable = [];
    for (const rec of records.filter(r => r?.label.startsWith(sym+'|'))) {
      const data = [];
      for (const row of rec.data) {
        const mark = {strike_price:row.strike_price, expiry:row.expiry, underlying_key:row.underlying_key};
        for (const side of ['call_options','put_options']) {
          const key = row[side]?.instrument_key, quote = byKey.get(key);
          if (!quote || !captureQuoteFresh_(quote.timestamp, stamp)) continue;
          const bid = quote.depth?.buy?.[0], ask = quote.depth?.sell?.[0];
          const book = bid?.price > 0 && ask?.price > bid.price && bid.quantity > 0 && ask.quantity > 0;
          const traded = pilotTrade_(quote, stamp);
          if (!book && !traded) continue;
          mark[side] = {instrument_key:key, market_data:{
            ltp:traded?.ltp ?? null, last_trade_time:traded?.last_trade_time ?? null,
            quote_timestamp:quote.timestamp, quote_source:'Upstox /v2/market-quote/quotes',
            bid_price:book ? bid.price : null, bid_qty:book ? bid.quantity : null,
            ask_price:book ? ask.price : null, ask_qty:book ? ask.quantity : null
          }};
        }
        if (mark.call_options || mark.put_options) data.push(mark);
      }
      if (data.length) usable.push({label:rec.label, chain_retrieved_at:rec.chain_retrieved_at, retrieved_at:stamp, data});
    }
    if (usable.length) {
      const dates = usable.map(r=>r.label.split('|')[1]);
      optionOnly.indices[sym] = {option_expiries:dates, contracts:Object.fromEntries(dates.map(d=>[d,indices[sym].contracts[d]]))};
      optionOnly.records.push(...usable);
    }
    invalid.set(sym,'stale_or_missing_index');
  }
  // Keep the broker chain and its receipt even when that symbol cannot be published.
  // Existing replay and health readers only consume records and option_only.
  const archiveOnly = raw;
  for (const [sym, reason] of invalid) {
    for (const rec of records) {
      if (!rec?.label.startsWith(sym+'|')) continue;
      if (!archiveOnly.indices[sym]) archiveOnly.indices[sym] = indices[sym];
      archiveOnly.records.push({label:rec.label, chain_retrieved_at:rec.chain_retrieved_at,
        retrieved_at:stamp, reason, data:rec.data});
    }
    delete indices[sym];
  }
  if (!Object.keys(indices).length && !optionOnly.records.length && !archiveOnly.records.length)
    throw new Error('No complete index with a fresh index quote or option quote');
  records = records.filter(r => r && indices[r.label.split('|')[0]]);
  const catalogue = {day:session.day, indices};
  for (const rec of records) {
    rec.retrieved_at = stamp;
    for (const row of rec.data) for (const side of ['call_options','put_options']) {
      const leg = row[side], q = byKey.get(leg?.instrument_key);
      if (!leg || !q?.timestamp) continue;
      const bid = q.depth?.buy?.[0], ask = q.depth?.sell?.[0];
      leg.chain_market_data = leg.market_data;
      const trade = pilotTrade_(q, stamp);
      leg.market_data = Object.assign({}, leg.chain_market_data, {
        ltp:trade?.ltp ?? leg.chain_market_data?.ltp ?? null, last_trade_time:trade?.last_trade_time ?? null,
        bid_price:bid?.price, bid_qty:bid?.quantity,
        ask_price:ask?.price, ask_qty:ask?.quantity, quote_timestamp:q.timestamp, quote_source:'Upstox /v2/market-quote/quotes'});
    }
    if (rec.straddle_anchor_strike) {
      const old = previous[rec.label];
      const point = dualStraddlePoint_(rec, stamp);
      rec.dual_straddle_history = (old?.dual_straddle_history || []).slice(-449);
      if (point) rec.dual_straddle_history.push(point);
      rec.straddle_history = (old?.straddle_history || []).slice(-449);
      const row = rec.data.find(r => r.strike_price === rec.straddle_anchor_strike);
      if (row) {
        const c = row.call_options, p = row.put_options;
        const iv = c?.option_greeks?.iv > 0 && p?.option_greeks?.iv > 0 ? (c.option_greeks.iv+p.option_greeks.iv)/2 : null;
        rec.straddle_history.push([Date.parse(rec.chain_retrieved_at),now,iv,point?.anchorStrad ?? null,
          timestampMillis_(c?.market_data?.quote_timestamp),timestampMillis_(p?.market_data?.quote_timestamp)]);
      }
    }
  }
  records.push({label:'quotes', retrieved_at:stamp, data:quotes});
  return {schema:1, provider:'Upstox', feed:'index-pilot', mode:'snapshot', status:Object.keys(indices).length === 3 ? 'complete' : 'partial', day:session.day,
    retrieved_at:stamp, exchange_session:session, catalogue, records, ...(optionOnly.records.length ? {option_only:optionOnly} : {}),
    ...(archiveOnly.records.length || retry ? {archive_only:archiveOnly} : {})};
}

// Called only on a decoded web response. Never touch the stored archive.
function publicPilotArchive_(result, only) {
  if (!Object.hasOwn(result, 'archive_only')) return result;
  const visible = result.catalogue?.indices || {};
  const keep = new Set(['NSE_INDEX|India VIX']);
  for (const [sym, data] of Object.entries(visible)) {
    if (!Object.hasOwn(PILOT_INDEX, sym)) continue;
    keep.add(PILOT_INDEX[sym]);
    for (const future of data.futures || []) if (future?.instrument_key) keep.add(future.instrument_key);
  }
  // A retained stale or incomplete symbol can have its books inside the
  // shared quotes record too. Preserve only instruments of accepted chains.
  for (const rec of result.records || []) {
    if (rec.label === 'quotes') continue;
    for (const row of rec.data || []) {
      for (const opt of [row.call_options, row.put_options]) if (opt?.instrument_key) keep.add(opt.instrument_key);
    }
  }
  for (const rec of result.records || []) {
    if (rec.label === 'quotes') rec.data = Object.fromEntries(
      Object.entries(rec.data || {}).filter(([, q]) => keep.has(q?.instrument_token)));
  }
  if (only) delete result.option_only;
  delete result.archive_only;
  return result;
}

function doGet(e) {
  const props = PropertiesService.getScriptProperties();
  const latest = JSON.parse(props.getProperty('LATEST_PILOT') || 'null');
  let result = {feed:'index-pilot', status:'awaiting_capture'};
  const action = e?.parameter?.action;
  if (action === 'marks') {
    const marks = {};
    for (const key of props.getKeys().filter(k => PILOT_MARK_KEY.test(k))) {
      marks[key.slice(14)] = JSON.parse(props.getProperty(key)).stamp;
    }
    result = {feed:'index-pilot', marks};
  } else if (action === 'mark' && /^\d{4}-\d{2}-\d{2}_(1515|close(?:_BFO|_NFO)?)$/.test(e.parameter.key || '')) {
    const saved = JSON.parse(props.getProperty('RESEARCH_MARK_' + e.parameter.key) || 'null');
    if (saved) result = JSON.parse(Utilities.ungzip(DriveApp.getFileById(saved.id).getBlob()).getDataAsString());
  } else if (action === 'last' && Object.hasOwn(PILOT_INDEX, e.parameter.symbol)) {
    const sym = e.parameter.symbol;
    const pointer = JSON.parse(props.getProperty('LATEST_'+sym) || 'null');
    if (pointer) {
      const saved = JSON.parse(Utilities.ungzip(DriveApp.getFileById(pointer.id).getBlob()).getDataAsString());
      const scope = saved.catalogue.indices[sym];
      if (scope) result = {...saved,status:'partial',catalogue:{...saved.catalogue,indices:{[sym]:scope}},
        records:saved.records.filter(r=>r.label==='quotes' || r.label.startsWith(sym+'|'))};
    }
  } else if (action === 'catalogue') {
    result = JSON.parse(props.getProperty('PILOT_CATALOGUE') || 'null') || {};
  } else if (action === 'status') {
    let schedule = 'after_first_successful_pilot_capture', watchdog = false;
    if (props.getProperty('MINUTE_SCHEDULE') === 'enabled') {
      const handlers = ScriptApp.getProjectTriggers().map(t=>t.getHandlerFunction());
      schedule = handlers.includes('captureSessionMinute') ? 'enabled' : 'missing_trigger';
      watchdog = handlers.includes('recoverPilotSchedule');
    }
    let archiveFolderReady = false;
    try { archiveFolderReady = !!pilotFolder_(); } catch (_) { /* Share only the result of the owner-side check. */ }
    const writer = JSON.parse(props.getProperty('LAST_ARCHIVE_WRITER') || 'null');
    const primaryConfigured = !!(props.getProperty('PRIMARY_ARCHIVE_URL') || props.getProperty('SECONDARY_ARCHIVE_SECRET'));

    const stamp = x => typeof x === 'string' &&
      /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3})?(?:Z|[+-]\d\d:\d\d)$/.test(x) &&
      Number.isFinite(Date.parse(x)) ? x : null;
    const symbols = a => Array.isArray(a) && a.every(s => ['SENSEX','FINNIFTY','MIDCPNIFTY'].includes(s)) ? a : null;
    const ok = v => v === 'ok' ? 'ok' : 'unknown';
    const success = JSON.parse(props.getProperty('LAST_PILOT_SUCCESS') || 'null');
    const watchdogAt = props.getProperty('WATCHDOG_AT_MS');
    const ms = runtimeWindow_(props, Date.now()).ms;
    result = {
      feed:'index-pilot', minute_schedule:schedule, watchdog_installed:watchdog, archive_folder_ready:archiveFolderReady,
      watchdog_at_ms:/^\d{13}$/.test(watchdogAt) ? watchdogAt : null,
      primary_archive_configured:primaryConfigured,
      last_archive_writer:writer && {
        writer:['primary','secondary_fallback'].includes(writer.writer) ? writer.writer : 'unknown',
        at:stamp(writer.at),storage:ok(writer.storage)
      },
      archive_storage:primaryConfigured && writer?.writer === 'primary' ? ok(writer.storage) : 'unknown',
      last_archived_at:stamp(latest?.stamp),last_archived_symbols:symbols(latest?.symbols),
      last_success:success && {
        at:stamp(success.at), status:success.status === 'complete' ? 'complete' : 'unconfirmed',
        missing_symbols:symbols(success.missing_symbols),
        marks:Array.isArray(success.marks) ? success.marks.filter(m=>['close','1515','close_BFO','close_NFO'].includes(m)) : []
      },
      cadence_minutes:1, runtime_limit_minutes:85, runtime_used_ms:Number.isFinite(ms) && ms>=0 ? ms : -1
    };
  } else if (latest && e?.parameter?.since === latest.stamp) {
    result = {feed:'index-pilot', unchanged:true, retrieved_at:latest.stamp};
  } else if (latest) {
    result = JSON.parse(Utilities.ungzip(DriveApp.getFileById(latest.id).getBlob()).getDataAsString());
  }
  result = publicPilotArchive_(result, action === 'last');
  if ((!action || action === 'latest' || action === 'last') && result.catalogue?.indices) {
    const expiring = Object.values(result.catalogue.indices).some(scope => scope.option_expiries.includes(result.day));
    if (expiring) {
      try { result.expiry_iv_history = expiryMinuteHistory_(props.getProperties(),result); }
      catch (_) { console.warn('Unable to read expiry IV history'); }
    } else {
      result.expiry_iv_history = {day:result.day,series:{}};
    }
  }
  return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}

// Decode only an expiry hint inside the owner's project. Never log tokens or payloads.
function warnBrokerRenewal_(properties, now) {
  const day = 86400000;
  const token = (properties.getProperty('UPSTOX_TOKEN') || '').trim();
  if (!token) return;
  let expires = 0;
  try {
    const payload = token.split('.')[1];
    if (payload) {
      const bytes = Utilities.base64DecodeWebSafe(payload + '='.repeat((4 - payload.length % 4) % 4));
      expires = Number(JSON.parse(Utilities.newBlob(bytes).getDataAsString()).exp) * 1000;
    }
  } catch (_) { /* An opaque token can use its provider-supplied renewal date. */ }
  if (!Number.isFinite(expires) || expires <= 0) {
    const explicit = properties.getProperty('UPSTOX_EXPIRES_ON');
    if (!explicit) return;
    expires = Date.parse(explicit + 'T00:00:00+05:30');
  }
  if (!Number.isFinite(expires) || expires > now + 35 * day) return;
  const key = 'BROKER_RENEWAL_NOTICE';
  const expiryDay = new Date(expires + 330 * 60000).toISOString().slice(0, 10);
  const [notifiedDay, last] = (properties.getProperty(key) || '').split('|');
  if (notifiedDay === expiryDay && now - Number(last) < (expires > now + 7 * day ? 7 : 1) * day) return;
  properties.setProperty(key, expiryDay + '|' + now);
  throw new Error('Volatility Lab: renew Upstox Analytics access by ' +
    expiryDay + ' IST. The minute trigger remains enabled.');
}
