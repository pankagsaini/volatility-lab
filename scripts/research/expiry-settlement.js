/* Offline reconciliation of archived forward marks with final settlement. */
const ExpirySettlement = (() => {
  const minute = 60000;
  const positive = x => Number.isFinite(x) && x>0;
  const basis = (f,reference) => 10000*(f-reference)/reference;

  function observations(tuples, session, through, rates = []) {
    if (!session) return [];
    const checked = (Array.isArray(rates) ? rates : []).filter(r =>
      r?.source==='https://www.rbi.org.in/' && /^[a-f0-9]{64}$/.test(r.sha256) &&
      typeof r.checked_at==='string' && /(?:Z|[+-]\d\d:\d\d)$/.test(r.checked_at) &&
      positive(r.yield_percent) && r.yield_percent<30 && Number.isFinite(r.model_rate) &&
      Math.abs(r.model_rate-Math.log1p(r.yield_percent/100*91/365)*365/91)<1e-10
    ).map(r=>({at:Date.parse(r.checked_at),rate:r.model_rate})).sort((a,b)=>b.at-a.at);
    const inside = t => {
      const mins = (t/minute+330)%1440;
      return Number.isSafeInteger(t) && t>=session.start && t<session.end &&
        !(mins>=session.hours.breakStart && mins<session.hours.breakEnd);
    };
    const minutes = new Map();
    for (const row of tuples) {
      if (!Array.isArray(row)) continue;
      const [at,ft,level,mark,st,spot,difference] = row, m = Math.floor(ft/minute);
      if (!inside(at) || at>through || !inside(ft) || ft>at || at-ft>120000 || !positive(level)) continue;
      const paired = inside(st) && st<=at && at-st<=120000 && Math.floor(st/minute)===m && positive(spot);
      let f = level;
      if (mark==='parity') {
        const r = checked.find(r=>r.at<=ft && ft-r.at<=7*86400000);
        if (row.length!==7 || !r || !paired || !Number.isFinite(difference)) continue;
        f += Math.exp(r.rate*(session.end-ft)/(365*86400000))*difference;
        if (!positive(f)) continue;
      } else if (row.length!==6 || !['mid','trade'].includes(mark)) continue;
      const prior = minutes.get(m);
      if (prior && (prior.paired && !paired || prior.paired===paired && (prior.ft>ft || prior.ft===ft && prior.at>at))) continue;
      minutes.set(m,{at,ft,f,mark,paired,st:paired ? st : null,spot:paired ? spot : null,
        intraday:paired ? basis(f,spot) : null});
    }
    return [...minutes.values()].sort((a,b)=>a.ft-b.ft);
  }

  function official(receipt, symbol, day, session, through) {
    if (!session || through < session.segmentEnd || receipt?.symbol!==symbol || receipt.expiry!==day ||
        !positive(receipt.price) || receipt.field!=='SttlmPric' || !/^[a-f0-9]{64}$/.test(receipt.sha256)) return null;
    const date = day.replaceAll('-','');
    const source = symbol==='SENSEX' ? 'https://www.bseindia.com/download/BhavCopy/Derivative/BhavCopy_BSE_FO_0_0_0_'+date+'_F_0000.CSV' :
      'https://archives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_'+date+'_F_0000.csv.zip';
    if (typeof receipt.observed_at!=='string' || !/(?:Z|[+-]\d\d:\d\d)$/.test(receipt.observed_at)) return null;
    const observed = Date.parse(receipt.observed_at);
    return source===receipt.source && observed>=session.segmentEnd && observed<=through ? receipt : null;
  }
  return {observations, official};
})();
