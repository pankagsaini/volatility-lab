// Official traded closing prices. Derived IV stays separate from broker observations.
function createEodDesk(math) {
  let files = {}, seed = {}, listed = {}, historicalCloses = {}, forecasts = {}, cache = new Map();
  let publishedAt, rateObservations = [], dividendObservations = {};
  function setChains(data) {
    if (data?.schema !== 1 || !data.indices) return false;
    const stamp = Date.parse(data.published_at);
    if ((data.published_at && !(stamp <= Date.now())) || (publishedAt && !(stamp >= publishedAt))) return false;
    if (Number.isFinite(stamp)) publishedAt = stamp;
    dividendObservations = Object.fromEntries(Object.entries(data.dividend_observations || {}).filter(([,rows])=>Array.isArray(rows)));
    rateObservations = Array.isArray(data.rate_observations) ? data.rate_observations : [];
    for (const [sym, e] of Object.entries(data.indices)) {
      if (!e.contracts || !Number.isFinite(e.spot) || e.spot <= 0 || !(Date.parse(e.as_of) <= Date.now()) ||
          !e.as_of.startsWith(e.day) || e.day < (files[sym]?.day || '')) continue;
      files[sym] = e;
    }
    forecasts = data.forecast_releases || {};
    historicalCloses = data.historical_atm_closes || {};
    cache.clear();
    return true;
  }
  function withContractMonths(symbol, rows, sessionDay) {
    const entry = files[symbol];
    const byExpiry = new Map(rows.filter(row => !row.exchangeListing).map(row => [row.expiry,row]));
    for (const expiry of Object.keys(entry?.contracts || {})) {
      if (!byExpiry.has(expiry)) byExpiry.set(expiry, {
        expiry, kind:'Listed', catalogueOnly:true, exchangeListing:true, chain:[], intraday:[]
      });
    }
    const ordered = [...byExpiry.values()].sort((a,b) => a.expiry.localeCompare(b.expiry));
    const first = ordered.find(row => row.expiry >= sessionDay);
    if (!first || !sessionDay) return ordered.filter(row => !row.exchangeListing);
    const end = new Date(first.expiry.slice(0,7)+'-01T00:00:00Z');
    const nextMonth = new Date(sessionDay.slice(0,7)+'-01T00:00:00Z');
    nextMonth.setUTCMonth(nextMonth.getUTCMonth()+1);
    if (end > nextMonth) end.setTime(nextMonth.getTime());
    end.setUTCMonth(end.getUTCMonth()+3);
    return ordered.filter(row => row.expiry < end.toISOString().slice(0,10) &&
      (!row.exchangeListing || row.expiry >= sessionDay));
  }
  function setHistory(data) {
    if (data?.schema !== 1 || data.source !== 'Dhan closing-minute IV') return;
    seed = data.series || {};
    // Use only valid listed dates. If the catalogue ends early, keep the mark unverified.
    listed = Object.fromEntries(Object.entries(data.listed || {}).map(([sym, dates]) => [sym,
      (Array.isArray(dates) ? dates : []).filter(d => typeof d === 'string' && /^\d{4}-\d\d-\d\d$/.test(d) &&
        Number.isFinite(Date.parse(d)) && new Date(d).toISOString().slice(0,10) === d).sort()]));
  }
  function history(sym, surface) {
    const now = Date.now(), today = new Date(now+19800000).toISOString().slice(0,10);
    const dates = new Map((seed[sym] || []).filter(([day,iv]) =>
      iv > 0 && (day < today || (day === today && now >= Date.parse(day+'T00:00:00+05:30')+TradingSessions.session(day)?.endMins*60000))
    ).map(([day,iv]) => [day,[day,iv,'dhan_close',(listed[sym]||[]).find(d=>d>day)||null,null]]));
    for (const r of surface?.eod_observations || []) {
      if (r.expiry > r.date && r.atm_iv_pct > 0 && Date.parse(r.available_at) <= now)
        dates.set(r.date,[r.date,r.atm_iv_pct,'upstox_close',r.expiry,r.quote_at||r.chain_at||null]);
    }
    for (const close of historicalCloses[sym] || []) {
      const session = TradingSessions.session(close.day);
      const cutoff = Date.parse(close.day+'T00:00:00+05:30') + session?.endMins*60000;
      if (dates.has(close.day) || close.exchange !== (sym === 'SENSEX' ? 'BSE' : 'NSE') || !close.contracts ||
          Date.parse(close.as_of) !== cutoff || !(Date.parse(close.available_at) <= now) ||
          !(Date.parse(close.as_of) <= Date.parse(close.available_at))) continue;
      const [expiry] = Object.keys(close.contracts).sort();
      // Legacy front-only receipts predate the cycle flag. The archived
      // December 2026 chain identifies the monthly futures on 29 and 31 Dec.
      const weekly = sym === 'NIFTY' ? ['2026-12-01','2026-12-08','2026-12-15','2026-12-22']
        : sym === 'SENSEX' ? ['2026-12-10','2026-12-17','2026-12-24'] : [];
      const row = closingRow(sym, {expiry,kind:weekly.includes(expiry) ? 'Weekly' : undefined}, close);
      if (row?.eodAtmIv > 0) dates.set(close.day,[close.day,row.eodAtmIv,close.exchange+' closing prices ('+row.pricingModel+')',expiry,close.as_of]);
    }
    return Array.from(dates.values()).sort((a,b)=>a[0].localeCompare(b[0]));
  }
  function isClose(row) {
    const t = Date.parse(row?.ivCapturedAt), day = row?.sessionDate;
    const session = day && TradingSessions.session(day);
    const start = session && Date.parse(day+'T00:00:00+05:30') + session.endMins*60000;
    const spot = Date.parse(row?.spotQuoteAt);
    return !!session && t >= start && t < start+60000 && spot >= start && spot < start+60000 &&
      t <= Date.now() && spot <= Date.now() && row?.brokerAtmIv > 0;
  }
  function closingForward(sym, e, spec, t, kind, expiry) {
    const missing = {forward:null, source:null};
    if (!(t > 0 && Number.isFinite(e.rate))) return missing;
    const listed = Number.isFinite(spec.future) && spec.future > 0;
    // A missing future price alone does not identify a weekly contract.
    const hasWeeklies = ['NIFTY','SENSEX'].includes(sym);
    const laterMonthly = hasWeeklies && Object.entries(e.contracts).some(([date,contract]) =>
      date > expiry && date.slice(0,7) === expiry.slice(0,7) &&
      (contract.weekly === false || (Number.isFinite(contract.future) && contract.future > 0)));
    const weekly = spec.weekly ?? (kind === 'Weekly' || (!listed && kind !== 'Monthly' && laterMonthly)
      ? true : listed || kind === 'Monthly' || !hasWeeklies ? false : null);
    if (typeof weekly !== 'boolean') return missing;
    if (!weekly && listed) return {forward:spec.future, source:'listed_future'};
    if (weekly) {
      const [atm, other] = [...spec.strikes].sort((a,b)=>Math.abs(a[0]-e.spot)-Math.abs(b[0]-e.spot));
      if (!atm || (other && Math.abs(atm[0]-e.spot) === Math.abs(other[0]-e.spot))) return missing;
      const [k,c,,p] = atm;
      if (![k,c,p].every(x=>Number.isFinite(x) && x > 0)) return missing;
      const growth = Math.exp(e.rate*t);
      const forward = k + growth * (c-p);
      if (!Number.isFinite(forward) || forward <= 0 || p*growth >= k) return missing;
      return {forward, source:'synthetic_forward'};
    }
    if (!Number.isFinite(e.dividend)) return missing;
    const forward = e.spot * Math.exp((e.rate - e.dividend) * t);
    return Number.isFinite(forward) && forward > 0 ? {forward, source:'cost_of_carry_forward'} : missing;
  }
  function closingRow(sym, item, e = files[sym]) {
    if (!item) return null;
    const spec = e?.contracts[item.expiry];
    if (isClose(item) && (!e || item.sessionDate >= e.day)) return item;
    if (!spec || item.expiry <= e.day) return null;
    const key = e === files[sym] ? sym+'|'+item.expiry : sym+'|'+e.day+'|'+item.expiry;
    const cacheKey = key+'|'+(item.kind || '');
    if (cache.has(cacheKey)) return cache.get(cacheKey);
    const t = math.clock(item.expiry,e.as_of)?.tCal;
    const {forward, source} = closingForward(sym,e,spec,t,item.kind,item.expiry);
    const future = source === 'listed_future' ? forward : null;
    const model = forward ? 'Black-76' : null;
    const chain = [], sums = [0,0];
    for (const [k,cClose,cOi,pClose,pOi] of spec.strikes) {
      const n = {k,cClose,pClose};
      sums[0] += cOi || 0; sums[1] += pOi || 0;
      for (const [side,call,price] of [['Call',true,cClose],['Put',false,pClose]]) {
        if (!(price > 0) || !model) continue;
        const vol = math.blackIv(price,forward,k,t,e.rate,call);
        if (!(vol > 0) || !Number.isFinite(vol)) continue;
        const g = math.black(forward,k,t,e.rate,vol,call);
        Object.assign(n,{['close'+side+'Iv']:100*vol,['close'+side+'Delta']:g.delta,
          ['risk'+side+'Gamma']:g.gamma,['risk'+side+'Vega']:g.vega,['risk'+side+'Theta']:g.thetaDaily});
      }
      chain.push(n);
    }
    const byDistance = [...chain].sort((a,b)=>Math.abs(a.k-e.spot)-Math.abs(b.k-e.spot));
    const atm = byDistance[0] && Math.abs(byDistance[0].k-e.spot)!==Math.abs(byDistance[1]?.k-e.spot) ? byDistance[0] : null;
    const iv = atm?.closeCallIv > 0 && atm?.closePutIv > 0 ? (atm.closeCallIv+atm.closePutIv)/2 : null;
    const row = {symbol:sym,expiry:item.expiry,kind:item.kind,lotSize:item.lotSize,dte:t*365,
      eod:true,pricingModel:model,modelForward:forward,
      forwardSource:source,syn:source === 'synthetic_forward' ? forward : null,
      archivedAsOf:e.as_of,sessionDate:e.day,spot:e.spot,fut:future,
      atm:atm?.k,eodAtmIv:iv,pcr:sums[0]>0?sums[1]/sums[0]:null,chain,intraday:[]};
    cache.set(cacheKey,row);
    return row;
  }
  function closingQuality(sym, expiry, kind) {
    const e = files[sym], spec = e?.contracts[expiry];
    if (!spec || expiry <= e.day) return '';
    const t = math.clock(expiry,e.as_of)?.tCal;
    const {forward} = closingForward(sym,e,spec,t,kind,expiry);
    const future = Number.isFinite(spec.future) && spec.future > 0 ? spec.future : null;
    const eligible = forward !== null;
    const discount = Math.exp(-e.rate*t);
    let missing = 0, invalid = 0, nearest;
    for (const strike of spec.strikes) {
      const [k,call,,put] = strike;
      if (!nearest || Math.abs(k-e.spot) < Math.abs(nearest[0]-e.spot)) nearest = strike;
      for (const [price,sign] of [[call,1],[put,-1]]) {
        if (price == null) missing++;
        else if (eligible && (price <= discount*Math.max(sign*(forward-k),0) ||
            price >= discount*(sign === 1 ? forward : k))) invalid++;
      }
    }
    const notes = [];
    if (missing) notes.push(missing+' missing closes');
    if (invalid) notes.push(invalid+' outside IV bounds');
    if (!eligible) notes.push('valuation inputs or expiry time unverified');
    if (eligible && future && nearest && nearest[1]>0 && nearest[3]>0) {
      const implied = nearest[0] + (nearest[1]-nearest[3])/discount;
      if (Math.abs(implied/future - 1) > .005) notes.push('ATM parity differs from futures by over 0.5%');
    }
    return notes.length ? 'Exchange data, '+e.day+' · '+notes.join(' · ')+'.' : '';
  }
  function forecastAt(sym, expiry, day, captured) {
    const session = day && TradingSessions.session(day);
    const prior = session && TradingSessions.previous(day);
    if (!prior || expiry < day) return null;
    const close = Date.parse(day+'T00:00:00+05:30') + session.endMins*60000;
    const cutoff = Math.min(close, captured);
    const origin = Date.parse(prior+'T00:00:00+05:30') + TradingSessions.session(prior).endMins*60000;
    const estimated = !TradingSessions.annualSourced(expiry);
    const sessions = TradingSessions.forecastSessions(prior,expiry);
    if (!sessions || (estimated ? expiry === day : !(cutoff < TradingSessions.expiryMillis(expiry)))) return null;
    const stamp = value => /(Z|[+-]\d\d:\d\d)$/.test(value) ? Date.parse(value) : NaN;
    return (forecasts[sym] || []).filter(r => {
      const value = estimated ? r.estimates?.[expiry] : r.values?.[expiry];
      // Old receipts contain only calendar-verified values keyed by exact expiry.
      // A weekday estimate always requires both a separate value and a count.
      return r.training === prior && origin <= stamp(r.generated_at) &&
        stamp(r.generated_at) <= stamp(r.available_at) && stamp(r.available_at) <= cutoff &&
        (estimated ? r.values?.[expiry] == null : r.estimates?.[expiry] == null) &&
        ((!estimated && r.sessions === undefined) || r.sessions?.[expiry] === sessions) &&
        Number.isFinite(value) && value > 0;
    })
      .sort((a,b)=>Date.parse(b.available_at)-Date.parse(a.available_at))[0] || null;
  }
  function comparison(sym, item) {
    const row = closingRow(sym,item);
    const iv = row?.eod ? row.eodAtmIv : row?.brokerAtmIv;
    const release = forecastAt(sym, item.expiry, row?.sessionDate, Infinity);
    const egarch = release?.values?.[item.expiry] ?? release?.estimates?.[item.expiry] ?? null;
    return {iv,egarch,day:row?.sessionDate, dte:row?.dte, books:row?.bookCoverage,
      source:row?.eod ? 'Exchange close · '+(row.pricingModel || 'price only') : row ? 'Broker close' : '',
      estimatedSessions:release?.estimates?.[item.expiry] ? release.sessions[item.expiry] : null,
      training:release?.training, available:release?.available_at};
  }
  function displayRow(sym, item) {
    if (!item) return null;
    const e = files[sym];
    if (item.catalogueOnly || (e && Date.parse(item.ivCapturedAt || item.archivedAsOf) < Date.parse(e.as_of)))
      return closingRow(sym,item) || item;
    return item;
  }
  // Only the dated exchange listing may resolve a missing weekly flag.
  function weeklyAt(symbol,day,expiry) {
    const entry=files[symbol];
    return entry?.day===day && entry.contracts?.[expiry]?.weekly===true;
  }
  return {weeklyAt,setChains,withContractMonths,setHistory,history,closingRow,closingQuality,displayRow,isClose,comparison,forecastAt,
    get dividendObservations() { return dividendObservations; },
    get rateObservations() { return rateObservations; }};
}
