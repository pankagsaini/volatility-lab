// Market-data endpoint on the second account. The primary feed has its own request and clock.
window.IndexPilot = (() => {
  const url = 'https://script.google.com/macros/s/AKfycbxcpUyR41lDOZ-DzSyNg58aA_BUNXuBfzjTGnzToH5jvglG9tUE7ox3lUC3v5EM6h8M/exec';
  const keys = {SENSEX:'BSE_INDEX|SENSEX', FINNIFTY:'NSE_INDEX|Nifty Fin Service', MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
  const feed = {stamp:null, kind:'idle', verified:false, timedOut:false};
  const stamps = {}, restoreAttempts = {};
  let liveSymbols = new Set(), missingSymbols = [];
  let latestSession;
  let lastArchiveStamp=null;
  function sessionFor(symbol, day) {
    if (!Object.hasOwn(keys,symbol) || !latestSession?.exchanges || latestSession.day !== day) return undefined;
    return latestSession.exchanges[symbol==='SENSEX'?'BFO':'NFO'] || null;
  }
  const statusFor = sym => ({...feed, stamp:stamps[sym] || null, verified:feed.verified && liveSymbols.has(sym) && stamps[sym] === feed.stamp});
  let handlers;
  let request = null;
  let history;
  let research, researchRequest;
  const acceptedAt = new Map();
  async function loadResearch() {
    if (researchRequest) return researchRequest;
    researchRequest = (async () => {
      const response = await fetch('index-research.json', {cache:'no-cache', signal:AbortSignal.timeout(10000)});
      if (!response.ok) return {kind:'unavailable'};
      const p = await response.json();
      const releaseTime = value => typeof value === 'string' && /(Z|[+-]\d\d:\d\d)$/.test(value) ? Date.parse(value) : NaN;
      const stamp = releaseTime(p.published_at);
      if (p.schema !== 1 || !Number.isFinite(stamp) || stamp > Date.now()) return {kind:'unavailable'};
      // One file can contain a valid release for only two desks. Retry the missing desk
      // even when the publisher repairs the file without changing its timestamp.
      if (stamp < Date.parse(research?.published_at)) return {kind:'unavailable'};
      const accepted = {}, symbols = [], changed = [];
      const isoDay = d => typeof d === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(d);
      for (const sym of Object.keys(keys)) {
        const e = p.indices?.[sym], forecast = e?.forecast, prior = research?.indices?.[sym]?.forecast;
        const generated = releaseTime(forecast?.generated_at);
        if (!Array.isArray(e?.series) || !e.series.length || !Array.isArray(forecast?.expiries) || !forecast.expiries.length ||
            !e.series.every((r,i,a)=>Array.isArray(r) && r.length===6 && isoDay(r[0]) && (!i || r[0]>a[i-1][0]) &&
              r[1]>0 && r.slice(1).every(n=>Number.isFinite(n) && n>=0)) ||
            e.series.at(-1)[0] !== forecast.training_through || !Number.isFinite(generated) ||
            forecast.training_through < (prior?.training_through || '') || generated < releaseTime(prior?.generated_at) ||
            generated > stamp || !e.contracts || !Object.entries(e.contracts).every(([day,c])=>
              isoDay(day) && Number.isInteger(c?.lot_size) && c.lot_size>0 && typeof c.weekly==='boolean' && (sym==='SENSEX' || !c.weekly)) ||
            !forecast.expiries.every(r=>r && e.contracts[r.expiry]) ||
            !Array.isArray(e.atm_iv_history) || !e.surface ||
            !OptionsCharts.validPublication(forecast,generated,prior)) continue;
        symbols.push(sym);
        if (acceptedAt.get(sym) === stamp) continue;
        if (OptionsCharts.forecastChanged(prior, forecast)) changed.push(sym);
        accepted[sym] = e;
      }
      if (!symbols.length) return {kind:'unavailable'};
      if (!Object.keys(accepted).length) return {kind:'unchanged',symbols,changed};
      const scoped = Object.fromEntries(Object.keys(accepted).map(sym=>[sym,keys[sym]]));
      const previous = research;
      research = {...p,indices:{...research?.indices,...accepted}};
      try { handlers.applyResearch({...p,indices:accepted},scoped); } catch (err) { research=previous; throw err; }
      history ||= {source:'Upstox daily index closes', series:{}, available_at:{}};
      for (const [sym, e] of Object.entries(accepted)) {
        acceptedAt.set(sym,stamp);
        history.series[sym] = e.series;
        history.available_at[sym] = e.forecast.generated_at;
      }
      return {kind:changed.length?'updated':'unchanged',symbols,changed};
    })().catch(() => ({kind:'unavailable'})).finally(() => { researchRequest = null; });
    return researchRequest;
  }
  let lastPoll = -Infinity;
  function accept(payload, source, retainedFor) {
    if (payload.feed !== 'index-pilot' || payload.provider !== 'Upstox' || payload.schema !== 1 ||
        payload.mode !== 'snapshot' || !['complete','partial'].includes(payload.status) || !Array.isArray(payload.records)) return false;
    const stamp = Date.parse(payload.retrieved_at), session = payload.exchange_session;
    if (!(stamp <= Date.now() && stamp >= session?.start && stamp < session?.end + (payload.capture_slot === 'close' ? 60000 : 0) && session.day === payload.day)) return false;
    const indices = payload.catalogue?.indices;
    if (!indices || payload.catalogue.day !== payload.day) return false;
    const names = Object.keys(indices);
    if (!names.length || names.some(s=>!Object.hasOwn(keys,s)) || (payload.status === 'complete') !== (names.length === Object.keys(keys).length)) return false;
    const books = payload.records.filter(r=>r.label === 'quotes');
    if (books.length !== 1 || !books[0].data) return false;
    const quotes = new Map(Object.values(books[0].data).map(q=>[q.instrument_token,q]));
    const scope = new Set();
    for (const symbol of names) {
      const q = quotes.get(keys[symbol]);
      const age = stamp - timestampMillis_(q?.timestamp);
      const window = session.exchanges ? session.exchanges[symbol === 'SENSEX' ? 'BFO' : 'NFO'] : session;
      const quoteTime = timestampMillis_(q?.timestamp), receipt = Date.parse(books[0].retrieved_at);
      if (!window || !(quoteTime<=receipt && receipt<=stamp) ||
          !(window.windows || [window]).some(w=>quoteTime>=w.start && stamp<w.end+60000)) return false;
      if (!(q?.last_price > 0 && age >= 0 && age <= 120000 && stamp >= window.start &&
            stamp < window.end + (payload.capture_slot === 'close' ? 60000 : 0))) return false;
      const meta = indices[symbol];
      if (!Array.isArray(meta?.option_expiries) || !meta.option_expiries.length || meta.option_expiries.some((d,i,a)=>d < payload.day || (i>0 && d<=a[i-1]))) return false;
      for (const expiry of meta.option_expiries) {
        const spec = meta.contracts?.[expiry];
        if (!/^\d{4}-\d{2}-\d{2}$/.test(expiry) || !(spec?.lot_size > 0) || typeof spec.weekly !== 'boolean') return false;
        scope.add(symbol + '|' + expiry);
      }
    }
    for (const rec of payload.records) {
      if (rec.label === 'quotes') continue;
      if (!scope.delete(rec.label) || !rec.data?.length ||
          rec.data.some(row => row.underlying_key !== keys[rec.label.split('|')[0]] || row.expiry !== rec.label.split('|')[1])) return false;
    }
    if (scope.size) return false;
    if (source === 'published' && payload.status !== 'complete') return false;
    if (source === 'retained' && (names.length !== 1 || names[0] !== retainedFor || stamp > Date.parse(lastArchiveStamp))) return false;
    if (source === 'live' && stamp < Date.parse(lastArchiveStamp)) return false;
    if (source === 'live' && stamp < Date.parse(feed.stamp)) return false;
    // A slower response may fill a different index, but can never replace a newer chain.
    // Validate the actual live chains before confirming an equal-time
    // published receipt, even when the response carries no minute history.
    const newer = names.filter(sym => !stamps[sym] || stamp > Date.parse(stamps[sym]) ||
      (source === 'live' && stamp === Date.parse(stamps[sym])));
    if (newer.length) {
      // The desk renders synchronously inside apply. Use this report's
      // exchange cutoff for that draw, reverting it if validation fails.
      const priorSession = latestSession;
      if (!latestSession || session.day >= latestSession.day) latestSession = session;
      try { handlers.apply(payload, Object.fromEntries(newer.map(sym=>[sym,keys[sym]])), history); }
      catch (error) { latestSession = priorSession; throw error; }
      for (const sym of newer) stamps[sym] = payload.retrieved_at;
      if (typeof D1Feed !== 'undefined' && payload.status==='complete' && payload.capture_source!=='Cloudflare')
        D1Feed.remember('secondary',payload);
    }
    if (source === 'live') {
      feed.stamp = payload.retrieved_at;
      liveSymbols = new Set(names);
      missingSymbols = Object.keys(keys).filter(sym=>!liveSymbols.has(sym));
    }
    return newer.length > 0 || source === 'live';
  }
  async function loadPublishedSnapshot() {
    try {
      const response = await fetch('secondary-latest-snapshot.json', {cache:'no-cache', signal:AbortSignal.timeout(15000)});
      if (!response.ok) return;
      const payload = await response.json();
      await handlers.loadPricingInputs();
      if (accept(payload, 'published')) handlers.afterRefresh();
    } catch (_) { /* The direct broker refresh runs independently. */ }
  }
  async function restoreMissing(sym) {
    if (Date.parse(stamps[sym]) >= Date.parse(lastArchiveStamp) || Date.now()-(restoreAttempts[sym] ?? -Infinity)<300000) return;
    restoreAttempts[sym] = Date.now();
    try {
      const response = await fetch(url+'?action=last&symbol='+sym,{cache:'no-store',signal:AbortSignal.timeout(15000)});
      if (response.ok && accept(await response.json(),'retained',sym)) handlers.afterRefresh();
    } catch (_) { /* Dated research remains available. */ }
  }
  function refresh(force = false) {
    if (request) return request;
    if (!force && Date.now() - lastPoll < 30000) return;
    lastPoll = Date.now();
    request = (async () => {
      try {
        const backup = async (timeout=30000) => {
          const r = await fetch(url + '?since=' + encodeURIComponent(lastArchiveStamp || feed.stamp || ''), {cache:'no-store',signal:AbortSignal.timeout(timeout)});
          if (!r.ok) throw new Error('Pilot unavailable');
          return r.json();
        };
        const p = typeof D1Feed === 'undefined' ? await backup() :
          await D1Feed.latest('secondary',lastArchiveStamp || feed.stamp,backup,()=>research,handlers.normalizeLiveSnapshot,researchRequest);
        if (p.feed === 'index-pilot' && p.status === 'awaiting_capture' && !feed.stamp) { feed.kind = 'waiting'; return; }
        if (p.feed === 'index-pilot' && p.unchanged === true && p.retrieved_at && p.retrieved_at === (lastArchiveStamp || feed.stamp)) {
          feed.kind = 'unchanged';
          await Promise.all(missingSymbols.map(restoreMissing));
          return;
        }
        if (p.feed==='index-pilot' && p.provider==='Upstox' && p.schema===1 && p.status==='partial' &&
          p.mode==='snapshot' && p.catalogue?.day===p.day && Object.keys(p.catalogue.indices || {}).length===0 &&
          Object.keys(p.option_only?.indices || {}).some(sym=>Object.hasOwn(keys,sym)) &&
          Date.parse(p.retrieved_at)<=Date.now() && (!lastArchiveStamp || Date.parse(p.retrieved_at)>=Date.parse(lastArchiveStamp))) {
          lastArchiveStamp=p.retrieved_at; feed.kind='option_only'; feed.verified=false;
          missingSymbols=Object.keys(keys);
          await Promise.all(missingSymbols.map(restoreMissing));
          return;
        }
        if (!history) {
          try {
            const response = await fetch('index-pilot-history.json', {cache:'no-cache',signal:AbortSignal.timeout(4000)});
            if (response.ok) {
              const data = await response.json();
              if (data.schema === 1 && data.source === 'Upstox daily index closes' &&
                  Object.keys(keys).every(sym => Array.isArray(data.series?.[sym]) && Number.isFinite(Date.parse(data.available_at?.[sym])))) {
                history ||= {source:data.source,series:{},available_at:{}};
                for (const sym of Object.keys(keys)) {
                  if (Date.parse(history.available_at[sym]) >= Date.parse(data.available_at[sym])) continue;
                  history.series[sym] = data.series[sym];
                  history.available_at[sym] = data.available_at[sym];
                }
              }
            }
          } catch (_) { /* Broker observations remain available during a history outage. */ }
        }
        await handlers.loadPricingInputs();
        const priorStamp = feed.stamp, wasVerified = feed.verified;
        if (!accept(p, 'live')) throw new Error('Incomplete pilot capture');
        lastArchiveStamp=p.retrieved_at;
        feed.kind = Date.parse(priorStamp) === Date.parse(feed.stamp) ? 'unchanged' : 'updated';
        // A valid replay restores transport, but only a newer receipt can re-arm live status after failure.
        feed.verified = wasVerified || feed.kind === 'updated';
        await Promise.all(missingSymbols.map(restoreMissing));
      } catch (error) {
        feed.kind = error?.code === 'OLDER_CHAIN' ? 'older' : 'unavailable';
        feed.timedOut = error?.name === 'TimeoutError' || error?.name === 'AbortError';
        feed.verified = false;
      } finally {
        request = null;
        handlers.afterRefresh();
      }
    })();
    return request;
  }
  return {keys, feed, statusFor, sessionFor, refresh, loadResearch, loadPublishedSnapshot, get research() { return research; }, setHandlers(value) { handlers = value; }};
})();
