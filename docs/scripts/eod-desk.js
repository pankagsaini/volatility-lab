// Official traded closing prices. Derived IV stays separate from broker observations.
function createEodDesk(math) {
  let files = {}, seed = {}, historicalCloses = {}, forecasts = {}, cache = new Map();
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
    if (data?.schema === 1 && data.source === 'Dhan closing-minute IV') seed = data.series || {};
  }
  function history(sym, surface) {
    const now = Date.now(), today = new Date(now+19800000).toISOString().slice(0,10);
    const dates = new Map((seed[sym] || []).filter(([day,iv]) =>
      iv > 0 && (day < today || (day === today && now >= Date.parse(day+'T00:00:00+05:30')+TradingSessions.session(day)?.endMins*60000))
    ).map(([day,iv]) => [day,[day,iv,'dhan_close']]));
    for (const r of surface?.eod_observations || []) {
      if (r.expiry > r.date && r.atm_iv_pct > 0 && Date.parse(r.available_at) <= now)
        dates.set(r.date,[r.date,r.atm_iv_pct,'upstox_close']);
    }
    for (const close of historicalCloses[sym] || []) {
      const session = TradingSessions.session(close.day);
      const cutoff = Date.parse(close.day+'T00:00:00+05:30') + session?.endMins*60000;
      if (dates.has(close.day) || close.exchange !== (sym === 'SENSEX' ? 'BSE' : 'NSE') || !close.contracts ||
          Date.parse(close.as_of) !== cutoff || !(Date.parse(close.available_at) <= now) ||
          !(Date.parse(close.as_of) <= Date.parse(close.available_at))) continue;
      const [expiry] = Object.keys(close.contracts).sort();
      const row = closingRow(sym, {expiry}, close);
      if (row?.eodAtmIv > 0) dates.set(close.day,[close.day,row.eodAtmIv,close.exchange+' closing prices ('+row.pricingModel+')']);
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
  function closingRow(sym, item, e = files[sym]) {
    if (!item) return null;
    const spec = e?.contracts[item.expiry];
    if (isClose(item) && (!e || item.sessionDate >= e.day)) return item;
    if (!spec || item.expiry <= e.day) return null;
    const key = e === files[sym] ? sym+'|'+item.expiry : sym+'|'+e.day+'|'+item.expiry;
    if (cache.has(key)) return cache.get(key);
    const t = math.clock(item.expiry,e.as_of)?.tCal;
    const future = Number.isFinite(spec.future) && spec.future > 0 ? spec.future : null;
    const model = t > 0 && Number.isFinite(e.rate) && (future || Number.isFinite(e.dividend))
      ? (future ? 'Black-76' : 'BSM') : null;
    const chain = [], sums = [0,0];
    for (const [k,cClose,cOi,pClose,pOi] of spec.strikes) {
      const n = {k,cClose,pClose};
      sums[0] += cOi || 0; sums[1] += pOi || 0;
      for (const [side,call,price] of [['Call',true,cClose],['Put',false,pClose]]) {
        if (!(price > 0) || !model) continue;
        const vol = future ? math.blackIv(price,future,k,t,e.rate,call) : math.bsmIv(price,e.spot,k,t,e.rate,e.dividend,call);
        if (!(vol > 0) || !Number.isFinite(vol)) continue;
        const g = future ? math.black(future,k,t,e.rate,vol,call) : math.bsm(e.spot,k,t,e.rate,e.dividend,vol,call);
        Object.assign(n,{['close'+side+'Iv']:100*vol,['close'+side+'Delta']:g.delta,
          ['risk'+side+'Gamma']:g.gamma,['risk'+side+'Vega']:g.vega,['risk'+side+'Theta']:g.thetaDaily});
      }
      chain.push(n);
    }
    const byDistance = [...chain].sort((a,b)=>Math.abs(a.k-e.spot)-Math.abs(b.k-e.spot));
    const atm = byDistance[0] && Math.abs(byDistance[0].k-e.spot)!==Math.abs(byDistance[1]?.k-e.spot) ? byDistance[0] : null;
    const iv = atm?.closeCallIv > 0 && atm?.closePutIv > 0 ? (atm.closeCallIv+atm.closePutIv)/2 : null;
    const row = {symbol:sym,expiry:item.expiry,kind:item.kind,lotSize:item.lotSize,dte:t*365,
      eod:true,pricingModel:model,archivedAsOf:e.as_of,sessionDate:e.day,spot:e.spot,fut:future,
      atm:atm?.k,eodAtmIv:iv,pcr:sums[0]>0?sums[1]/sums[0]:null,chain,intraday:[]};
    cache.set(key,row);
    return row;
  }
  function closingQuality(sym, expiry) {
    const e = files[sym], spec = e?.contracts[expiry];
    if (!spec || expiry <= e.day) return '';
    const t = math.clock(expiry,e.as_of)?.tCal;
    const future = spec.future > 0 ? spec.future : null;
    const forward = future || (Number.isFinite(e.dividend) ? e.spot * Math.exp((e.rate-e.dividend)*t) : NaN);
    const eligible = t > 0 && Number.isFinite(e.rate) && forward > 0;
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
    if (!prior || !Number.isFinite(TradingSessions.expiryMillis(expiry))) return null;
    const close = Date.parse(day+'T00:00:00+05:30') + session.endMins*60000;
    const cutoff = Math.min(close, captured);
    return (forecasts[sym] || []).filter(r => r.training === prior &&
      Date.parse(r.generated_at) <= Date.parse(r.available_at) && Date.parse(r.available_at) <= cutoff &&
      Number.isFinite(r.values?.[expiry]) && r.values[expiry] > 0)
      .sort((a,b)=>Date.parse(b.available_at)-Date.parse(a.available_at))[0] || null;
  }
  function comparison(sym, item) {
    const row = closingRow(sym,item);
    const iv = row?.eod ? row.eodAtmIv : row?.brokerAtmIv;
    const release = forecastAt(sym, item.expiry, row?.sessionDate, Infinity);
    const egarch = release?.values?.[item.expiry] ?? null;
    return {iv,egarch,day:row?.sessionDate, dte:row?.dte, books:row?.bookCoverage,
      source:row?.eod ? 'Exchange close · '+(row.pricingModel || 'price only') : row ? 'Broker close' : '',
      training:release?.training, available:release?.available_at};
  }
  function displayRow(sym, item) {
    if (!item) return null;
    const e = files[sym];
    if (item.catalogueOnly || (e && Date.parse(item.ivCapturedAt || item.archivedAsOf) < Date.parse(e.as_of)))
      return closingRow(sym,item) || item;
    return item;
  }
  return {setChains,withContractMonths,setHistory,history,closingRow,closingQuality,displayRow,isClose,comparison,forecastAt,
    get dividendObservations() { return dividendObservations; },
    get rateObservations() { return rateObservations; }};
}
