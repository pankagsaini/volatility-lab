/* Display-only reconciliation of intraday Upstox observations with an exchange final settlement. */
const ExpirySettlement = (() => {
  const minute = 60000;
  const format = new Intl.NumberFormat('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
  const clock = t => new Date(t+19800000).toISOString().slice(11,19);
  const dayOf = t => new Date(t+19800000).toISOString().slice(0,10);
  const positive = x => Number.isFinite(x) && x>0;
  const basis = (f,reference) => 10000*(f-reference)/reference;
  const markName = {mid:'futures midpoint',trade:'futures last trade',parity:'ATM parity midpoint'};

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

  function createDesk(doc, request = ExpiryChain.archiveFile, now = Date.now) {
    const el = id => doc.getElementById(id), date = el('expiryBasisDate'), details = el('expiryBasisMinutes');
    let current, live = new Map(), liveRates = new Map(), selected, lastRender;
    function draw() {
      if (!selected) return;
      const {symbol,day,file} = selected, time=now();
      const useCurrent = day===current.day && symbol===current.symbol;
      const window = useCurrent && current.window===null ? null : file?.windows?.[symbol] ?? (useCurrent ? current.window : undefined);
      const listed = (useCurrent && current.listed) || !!window || Array.isArray(file?.series?.[symbol]);
      const session = listed ? TradingSessions.expirySession(day,symbol,window) : null;
      const archived = file?.basis?.[symbol];
      const tuples = Array.isArray(archived) && archived.length<=1440 ? archived : [];
      const rates = Array.isArray(file?.rates) ? file.rates : [];
      const observed = observations([...tuples,...(useCurrent ? live.values() : [])],session,time,[...rates,...(useCurrent ? liveRates.values() : [])]);
      const recorded = official(file?.settlements?.[symbol],symbol,day,session,time);
      el('expiryBasisRegime').textContent = session ? day+' · '+session.regime+' · Expiring contracts close '+
        clock(session.end).slice(0,5)+' IST · Other maturities close '+clock(session.segmentEnd).slice(0,5)+' IST' :
        symbol+' · '+day+' · '+(listed ? 'Exchange hours unconfirmed.' : 'Listed expiry unconfirmed.');
      const last = observed.filter(r=>r.paired).at(-1);
      const stale = last && time<session.end && time-Math.min(last.ft,last.st)>120000;
      el('expiryBasisLive').textContent = last ? (stale ? 'Stale · ' : '')+format.format(last.intraday)+' bp · '+clock(last.ft)+' IST · '+
        markName[last.mark]+' '+format.format(last.f)+' · Spot '+format.format(last.spot) :
        'Unavailable · Awaiting a same-expiry forward and a timestamped spot in the same minute.';
      const link = el('expiryBasisReceipt');
      link.hidden = !recorded;
      if (recorded) link.href=recorded.source; else link.removeAttribute('href');
      el('expiryBasisOfficial').textContent = recorded ? format.format(recorded.price)+' · Observed '+dayOf(Date.parse(recorded.observed_at))+
        ' '+clock(Date.parse(recorded.observed_at))+' IST' :
        session && time<session.segmentEnd ? 'Available only after the session and exchange publication.' : 'Official expiry settlement unavailable.';
      el('expiryBasisCount').textContent = observed.length+' recorded forward minute'+(observed.length===1?'':'s')+
        ' · '+observed.filter(r=>r.paired).length+' paired with spot'+(selected.failed ? ' · Archive unavailable' : '');
      if (!details.open) return;
      if (lastRender?.archive===file && lastRender?.live===live.size && lastRender?.latest===current.quote &&
          lastRender?.receipt===recorded && lastRender?.session===session?.start && lastRender?.n===observed.length) return;
      lastRender={archive:file,live:live.size,latest:current.quote,receipt:recorded,session:session?.start,n:observed.length};
      const body = doc.createDocumentFragment();
      for (const row of observed) {
        const tr=doc.createElement('tr');
        for (const v of [clock(row.ft),format.format(row.f)+' · '+markName[row.mark],
          row.paired ? format.format(row.spot)+' · '+clock(row.st) : '—',row.paired ? format.format(row.intraday) : '—',
          recorded ? format.format(basis(row.f,recorded.price)) : '—']) {
          const td=doc.createElement('td');
          td.textContent=v;
          tr.appendChild(td);
        }
        body.appendChild(tr);
      }
      el('expiryBasisRows').replaceChildren(body);
    }
    function tick() {
      if (!selected) return;
      draw();
      const state=selected, time=now();
      if (state.pending || time-state.checked < minute || state.day>dayOf(time)) return;
      state.checked=time;
      state.pending=true;
      request(state.day,state.symbol).then(file=>{
        if (file.day!==state.day || file.schema!==1) throw Error('Archive identity mismatch');
        state.file=file;
        state.failed=false;
      }).catch(()=>{state.failed=true;}).finally(()=>{
        state.pending=false;
        if (state===selected) draw();
      });
    }
    function select() {
      if (!current) return;
      const day=date.value || current.day;
      if (!selected || selected.symbol!==current.symbol || selected.day!==day) {
        selected={symbol:current.symbol,day,checked:-Infinity};
        lastRender=null;
      }
      tick();
    }
    date.addEventListener('change',select);
    details.addEventListener('toggle',()=>{if (details.open) draw();});
    function show(symbol,day,row,window) {
      if (!current || current.symbol!==symbol || current.day!==day) { live=new Map(); liveRates=new Map(); }
      current={symbol,day,window,listed:!!row,quote:row?.basisQuote};
      if (row?.basisQuote) live.set(row.basisQuote[0],row.basisQuote);
      if (row?.forwardRateReceipt) liveRates.set(row.forwardRateReceipt.checked_at,row.forwardRateReceipt);
      date.max=dayOf(now());
      select();
    }
    return {show,tick};
  }
  return {observations,official,createDesk};
})();
