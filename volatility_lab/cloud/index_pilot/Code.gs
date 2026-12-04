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

function brokerBatch_(requests, allowMissing = false) {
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

function commonSession_(rows, day) {
  const exchanges = {};
  for (const r of rows) {
    if (!['BFO','NFO'].includes(r.exchange) || !Number.isFinite(r.start_time) || !Number.isFinite(r.end_time)
      || r.start_time >= r.end_time || pilotDay_(r.start_time) !== day || pilotDay_(r.end_time) !== day) continue;
    exchanges[r.exchange] = {start:r.start_time,end:r.end_time};
  }
  const windows = Object.values(exchanges);
  return windows.length ? {day, exchanges, start:Math.min(...windows.map(w=>w.start)), end:Math.max(...windows.map(w=>w.end))} : null;
}

function pilotCatalogue_(day) {
  const props = PropertiesService.getScriptProperties();
  const previous = JSON.parse(props.getProperty('PILOT_CATALOGUE') || 'null');
  if (previous && previous.day === day && Object.keys(previous.indices).length === Object.keys(PILOT_INDEX).length) return previous;
  const indices = {};
  const symbols = Object.keys(PILOT_INDEX);
  const contracts = brokerBatch_(symbols.map(sym => ({path:'option/contract', params:{instrument_key:PILOT_INDEX[sym]}})), true);
  const futures = brokerBatch_(symbols.map(sym => ({path:'instruments/search', params:{query:sym, segments:'FUT',
    exchanges:sym === 'SENSEX' ? 'BSE' : 'NSE', records:30}})), true);
  symbols.forEach((sym,i) => {
    if (!Array.isArray(contracts[i])) return;
    const specs = {};
    for (const c of contracts[i]) {
      if (c.underlying_key !== PILOT_INDEX[sym] || !['CE','PE'].includes(c.instrument_type)
        || !/^\d{4}-\d{2}-\d{2}$/.test(c.expiry) || c.expiry < day) continue;
      if (typeof c.weekly !== 'boolean' || !(c.lot_size > 0)) return;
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
      futures:(futures[i] || []).filter(f => f.underlying_key === PILOT_INDEX[sym] && f.instrument_type === 'FUT'
        && selected.includes(f.expiry)).map(f => ({instrument_key:f.instrument_key, expiry:f.expiry}))};
  });
  const result = {day, indices};
  if (Object.keys(indices).length === symbols.length && futures.every(Array.isArray)) props.setProperty('PILOT_CATALOGUE', JSON.stringify(result));
  return result;
}

function pilotFolder_() {
  const id = PropertiesService.getScriptProperties().getProperty('CAPTURE_FOLDER_ID') ||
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
      const report = saveSessionCapture_(props, session, started);
      observation.status = report.status;
      observation.chains = report.records.length - 1;
    } catch (err) {
      observation.status = 'failed';
      // No broker response bodies or authorization material in diagnostics.
      observation.reason = String(err.message).slice(0,180);
    }
    observation.elapsed_ms = Date.now() - started;
    run.observations.push(observation);
    props.setProperty('PILOT_RUN', JSON.stringify(run));
    chargeRuntime_(props, started);
    // The owner already authorized these pilot triggers. Hand over after a successful
    // capture or the final pilot slot. The worker skips remaining pilot slots.
    if (observation.status === 'complete' || target === run.first+(PILOT_SAMPLES-1)*60000) enableMinuteCapture_();
    if (observation.status === 'failed') throw new Error(observation.reason);
  } finally { lock.releaseLock(); }
}

function saveSessionCapture_(props, session, started) {
  const folder = pilotFolder_();
  const report = pilotSnapshot_(session);
  const captured = Date.parse(report.retrieved_at);
  const closes = Object.entries(session.exchanges || {}).filter(([,w]) => started >= w.end && captured < w.end+60000);
  const close = started >= session.end;
  if (captured >= session.end + (close ? 60000 : 0) || captured - started > 55000) throw new Error('Capture exceeded observation window');
  const timed = reportsAt => report.records.concat(report.option_only?.records || []).filter(r => r.label !== 'quotes')
    .every(r => Math.floor(Date.parse(r.chain_retrieved_at)/60000) === Math.floor(reportsAt/60000));
  const anchor = Date.parse(session.day+'T15:15:00+05:30');
  const marks = timed(anchor) ? ['1515'] : [];
  if (closes.length === 2 && closes[0][1].end === closes[1][1].end && timed(closes[0][1].end)) marks.push('close');
  else for (const [exchange, w] of closes) if (timed(w.end)) marks.push('close_'+exchange);
  if (!session.exchanges && close && timed(session.end)) marks.push('close');
  report.capture_slot = marks.some(m=>m.startsWith('close')) ? 'close' : marks[0] || 'minute';
  const name = session.day + '_snapshot_' + Utilities.formatDate(new Date(started),'Asia/Kolkata','HHmmss') + '_' + report.status + '.json.gz';
  const blob = Utilities.gzip(Utilities.newBlob(JSON.stringify(report),'application/json'), name);
  const file = folder.createFile(blob);
  const symbols = [...Object.keys(report.catalogue.indices), ...Object.keys(report.option_only?.indices || {})];
  const pointer = JSON.stringify({id:file.getId(), stamp:report.retrieved_at, slot:Math.floor(started/60000), symbols});
  props.setProperty('LATEST_PILOT', pointer);
  for (const sym of Object.keys(report.catalogue.indices)) props.setProperty('LATEST_' + sym, pointer);
  for (const mark of marks) props.setProperty('RESEARCH_MARK_' + session.day + '_' + mark, pointer);
  return report;
}

function enableMinuteCapture_() {
  const props = PropertiesService.getScriptProperties();
  if (!ScriptApp.getProjectTriggers().some(t => t.getHandlerFunction() === 'captureSessionMinute')) {
    ScriptApp.newTrigger('captureSessionMinute').timeBased().everyMinutes(1).create();
  }
  if (props.getProperty('MINUTE_SCHEDULE') !== 'enabled') props.setProperty('MINUTE_SCHEDULE', 'enabled');
}

function runtimeWindow_(props, now) {
  const prior = JSON.parse(props.getProperty('MINUTE_RUNTIME') || '{}');
  const bucket = Math.floor(now/900000)*900000;
  // Retain the entire oldest 15-minute bucket, so a rolling 24h total cannot undercount.
  const buckets = (prior.buckets || []).filter(([at])=>at >= bucket-86400000 && at <= bucket);
  if (!prior.buckets && prior.ms > 0 && now < prior.start+86400000) buckets.push([bucket,prior.ms]);
  return {buckets, ms:buckets.reduce((sum, row)=>sum+row[1],0)};
}

function chargeRuntime_(props, started) {
  const now = Date.now(), bucket = Math.floor(now/900000)*900000;
  const {buckets} = runtimeWindow_(props, now);
  const last = buckets[buckets.length-1], elapsed = Math.max(0,now-started);
  if (last && last[0] === bucket) last[1] += elapsed;
  else buckets.push([bucket,elapsed]);
  props.setProperty('MINUTE_RUNTIME', JSON.stringify({buckets}));
}

function captureSessionMinute() {
  const started = Date.now(), day = pilotDay_(started);
  const midnight = Date.parse(day+'T00:00:00+05:30');
  const minute = Math.floor((started-midnight)/60000);
  if (minute < 420 || minute > 22*60) return;
  const props = PropertiesService.getScriptProperties();
  const run = JSON.parse(props.getProperty('PILOT_RUN') || 'null');
  if (run && started < run.first + PILOT_SAMPLES*60000) return;
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(100)) return;
  let charged = false;
  try {
    let timing = JSON.parse(props.getProperty('MINUTE_TIMING') || 'null');
    if (timing?.day !== day) {
      charged = true;
      const [rows] = brokerBatch_([{path:'market/timings/'+day}]);
      timing = {day, session:commonSession_(rows,day)};
      props.setProperty('MINUTE_TIMING',JSON.stringify(timing));
    }
    const session = timing.session;
    if (!session || started < session.start || started >= session.end+60000) return;
    const close = Math.floor((session.end-midnight)/60000);
    const exit = Math.max(Math.floor((session.start-midnight)/60000),Math.min(915,close-15));
    // Match the primary consumer policy: 85 minutes, protecting 90 seconds for
    // each later research mark. Do not assume a paid Workspace account.
    const protectedMinutes = new Set([exit,...Object.values(session.exchanges || {common:session}).map(w=>Math.floor((w.end-midnight)/60000))]);
    const limit = 85*60000 - [...protectedMinutes].filter(m=>m>minute).length*90000;
    if (runtimeWindow_(props,started).ms >= limit) return;
    const last = JSON.parse(props.getProperty('LATEST_PILOT') || 'null');
    if (last && (last.slot ?? Math.floor(Date.parse(last.stamp)/60000)) === Math.floor(started/60000)) return;
    charged = true;
    saveSessionCapture_(props,session,started);
  } finally {
    try { if (charged) chargeRuntime_(props,started); } finally { lock.releaseLock(); }
  }
}

function pilotSnapshot_(session) {
  const indices = {}, chains = [], started = Date.now();
  for (const [sym, scope] of Object.entries(pilotCatalogue_(session.day).indices)) {
    const window = session.exchanges?.[sym === 'SENSEX' ? 'BFO' : 'NFO'] || (!session.exchanges && session);
    if (!window || started < window.start || started >= window.end+60000) continue;
    // BSE 20261125-25 and NSE/FAOP/77356: expiring contracts stop before the segment closes.
    const regular = window.start === Date.parse(session.day+'T09:15:00+05:30');
    const cutoff = regular && session.day >= '2026-12-07' ? Math.min(window.end,Date.parse(session.day+'T15:30:00+05:30')) : window.end;
    const dates = scope.option_expiries.filter(d => d > session.day || (d === session.day && started < cutoff));
    if (!dates.length) continue;
    indices[sym] = {...scope, option_expiries:dates, contracts:Object.fromEntries(dates.map(d=>[d,scope.contracts[d]])),
      futures:scope.futures.filter(f=>dates.includes(f.expiry))};
    for (const expiry of dates) chains.push({sym, expiry});
  }
  if (!chains.length) throw new Error('No trading index contracts');
  const rows = brokerBatch_(chains.map(({sym,expiry}) => ({path:'option/chain',
    params:{instrument_key:PILOT_INDEX[sym],expiry_date:expiry}})), true);
  const chainStamp = new Date().toISOString();
  const keys = new Set([...Object.values(PILOT_INDEX), 'NSE_INDEX|India VIX']);
  const previous = {};
  const archives = new Map();
  for (const {sym, expiry} of chains) {
    if (expiry !== session.day) continue;
    const props = PropertiesService.getScriptProperties();
    const latest = JSON.parse(props.getProperty('LATEST_'+sym) || props.getProperty('LATEST_PILOT') || 'null');
    if (!latest || pilotDay_(Date.parse(latest.stamp)) !== session.day) continue;
    if (!archives.has(latest.id)) archives.set(latest.id,JSON.parse(Utilities.ungzip(DriveApp.getFileById(latest.id).getBlob()).getDataAsString()));
    const label = sym+'|'+expiry;
    previous[label] = archives.get(latest.id).records.find(r => r.label === label);
  }
  const invalid = new Set();
  for (const scope of Object.values(indices)) scope.futures.forEach(f => keys.add(f.instrument_key));
  let records = chains.map(({sym,expiry},i) => {
    const data = rows[i];
    if (!Array.isArray(data) || !data.length || data.some(r => r.underlying_key !== PILOT_INDEX[sym] || r.expiry !== expiry
      || !(r.strike_price > 0) || !(r.underlying_spot_price > 0)) || new Set(data.map(r=>r.strike_price)).size !== data.length) {
      invalid.add(sym);
      return null;
    }
    const spot = data[0].underlying_spot_price;
    const sorted = data.slice().sort((a,b) => a.strike_price-b.strike_price);
    const atm = sorted.reduce((a,b) => Math.abs(a.strike_price-spot) <= Math.abs(b.strike_price-spot) ? a : b);
    const label = sym + '|' + expiry;
    const anchor = expiry === session.day ? previous[label]?.straddle_anchor_strike || atm.strike_price : null;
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
    return {label, chain_retrieved_at:chainStamp, straddle_anchor_strike:anchor, data};
  });
  const batches = [];
  let batch = [];
  for (const key of keys) {
    if (encodeURIComponent(batch.concat(key).join(',')).length > 1650) { batches.push(batch); batch = []; }
    batch.push(key);
  }
  if (batch.length) batches.push(batch);
  const blocks = brokerBatch_(batches.map(group => ({path:'market-quote/quotes', params:{instrument_key:group.join(',')}})), true);
  const quotes = Object.assign({}, ...blocks);
  const byKey = new Map(Object.values(quotes).map(q => [q.instrument_token,q]));
  const stamp = new Date().toISOString();
  const now = Date.parse(stamp);
  const optionOnly = {indices:{}, records:[]};
  for (const sym of Object.keys(indices)) {
    const q = byKey.get(PILOT_INDEX[sym]);
    const age = now - timestampMillis_(q?.timestamp);
    const end = session.exchanges?.[sym==='SENSEX'?'BFO':'NFO']?.end ?? session.end;
    if ((started < end && now >= end) || now >= end+60000) invalid.add(sym);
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
          if (quote?.last_price > 0 && captureQuoteFresh_(quote.timestamp, stamp))
            mark[side] = {instrument_key:key, market_data:{ltp:quote.last_price, quote_timestamp:quote.timestamp}};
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
    invalid.add(sym);
  }
  for (const sym of invalid) delete indices[sym];
  if (!Object.keys(indices).length && !optionOnly.records.length) throw new Error('No complete index with a fresh index quote or option quote');
  records = records.filter(r => r && indices[r.label.split('|')[0]]);
  const catalogue = {day:session.day, indices};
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
        rec.straddle_history.push([Date.parse(chainStamp),now,iv,point?.anchorStrad ?? null,
          timestampMillis_(c?.market_data?.quote_timestamp),timestampMillis_(p?.market_data?.quote_timestamp)]);
      }
    }
  }
  records.push({label:'quotes', retrieved_at:stamp, data:quotes});
  return {schema:1, provider:'Upstox', feed:'index-pilot', mode:'snapshot', status:Object.keys(indices).length === 3 ? 'complete' : 'partial', day:session.day,
    retrieved_at:stamp, exchange_session:session, catalogue, records, ...(optionOnly.records.length ? {option_only:optionOnly} : {})};
}

function doGet(e) {
  const props = PropertiesService.getScriptProperties();
  const latest = JSON.parse(props.getProperty('LATEST_PILOT') || 'null');
  let result = {feed:'index-pilot', status:'awaiting_capture'};
  const action = e?.parameter?.action;
  if (action === 'marks') {
    const marks = {};
    for (const key of props.getKeys().filter(k => /^RESEARCH_MARK_\d{4}-\d{2}-\d{2}_(1515|close(?:_BFO|_NFO)?)$/.test(k))) {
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
    const run = JSON.parse(props.getProperty('PILOT_RUN') || 'null');
    let schedule = 'after_first_successful_pilot_capture';
    if (props.getProperty('MINUTE_SCHEDULE') === 'enabled') {
      schedule = ScriptApp.getProjectTriggers().some(t=>t.getHandlerFunction()==='captureSessionMinute') ? 'enabled' : 'missing_trigger';
    }
    let archiveFolderReady = false;
    try { archiveFolderReady = !!pilotFolder_(); } catch (_) { /* Share only the result of the owner-side check. */ }
    result = {feed:'index-pilot', minute_schedule:schedule, archive_folder_ready:archiveFolderReady,
      last_archived_at:latest?.stamp || null, last_archived_symbols:latest?.symbols || null,
      cadence_minutes:1, runtime_limit_minutes:85, runtime_used_ms:runtimeWindow_(props,Date.now()).ms, first:run?.first || null, scheduled:Object.values(run?.slots || {}).sort((a,b) => a-b),
      preflight:run?.preflight || null, observations:(run?.observations || []).map(
      ({target, started, status, elapsed_ms, chains}) => ({target, started, status, elapsed_ms, chains}))};
  } else if (latest && e?.parameter?.since === latest.stamp) {
    result = {feed:'index-pilot', unchanged:true, retrieved_at:latest.stamp};
  } else if (latest) {
    result = JSON.parse(Utilities.ungzip(DriveApp.getFileById(latest.id).getBlob()).getDataAsString());
  }
  return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}
