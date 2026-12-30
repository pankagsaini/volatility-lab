// Each live refresh uses one complete group. Never join partial chains from different clocks.
const D1Feed = (() => {
  const origin = 'https://vl-desk-static.pankajsaini2148.workers.dev';
  // Static aliases share the same captured bytes. No proxy or extra fetch.
  const route = globalThis.location?.origin === 'https://pankagsaini.github.io' ? '/github/v1/' : '/v1/';
  const groups = {primary:['NIFTY','BANKNIFTY'], secondary:['SENSEX','FINNIFTY','MIDCPNIFTY']};
  const keys={NIFTY:'NSE_INDEX|Nifty 50',BANKNIFTY:'NSE_INDEX|Nifty Bank',SENSEX:'BSE_INDEX|SENSEX',
    FINNIFTY:'NSE_INDEX|Nifty Fin Service',MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
  const check = ok => { if(!ok) throw Error('Primary capture unavailable'); };
  const stamp = t => /^\d{13}$/.test(t) ? +t : Date.parse(t);
  const iso = ms=>new Date(ms).toISOString();
  const metadata = {};
  function remember(group,doc){
    if(doc?.provider==='Upstox' && doc.catalogue?.indices) metadata[group]=doc.catalogue.indices;
  }
  // An exchange can list a new weekly contract on a holiday. A later
  // research catalogue cannot establish what was listed at an older close.
  // Keep every capture-day constraint, including the front-expiry check.
  function listingFor(group, day, known, research) {
    const listing={...known};
    if(group==='secondary')for(const s of groups[group]){
      const entry=research?.indices?.[s];
      if(entry?.listing_day!=null){
        check(/^\d{4}-\d\d-\d\d$/.test(entry.listing_day) &&
          iso(Date.parse(entry.listing_day)).slice(0,10)===entry.listing_day);
        if(entry.listing_day>day)continue;
      }
      listing[s]={...listing[s],contracts:{...listing[s]?.contracts,...entry?.contracts}};
    }
    return listing;
  }
  function combine(group,rows,listing,now,allowClosed=false) {
    const names=groups[group], first=rows[0], {day,slot}=first;
    const records=[],indices={},exchanges={},quotes={},series={};
    const inside = ms=>Number.isFinite(ms) && ms>=slot && ms<slot+60000 && ms<=now;
    check(rows.length===names.length && Number.isSafeInteger(slot) && slot%60000===0 &&
      day===iso(slot+19800000).slice(0,10));
    const receivedBySymbol={};
    let quoteAt=0, captured=0, start=Infinity, end=0;
    for(const [i,row] of rows.entries()){
      const s=names[i], exchange=s==='SENSEX'?'BFO':'NFO',w=row.session;
      check(row.schema===1 && row.via==='Cloudflare' && row.symbol===s && row.day===day && row.slot===slot);
      check(w.windows.some(p=>p.start<=slot && (slot<p.end || slot===w.end && p.end===w.end)) &&
        (!exchanges[exchange] || JSON.stringify(exchanges[exchange])===JSON.stringify(w)));
      start=Math.min(start,w.start);
      end=Math.max(end,w.end);
      exchanges[exchange]=w;
      const expires=row.expiries, spec=listing?.[s];
      check(expires.length && expires.length===row.records.length);
      // A nonempty list of later contracts cannot displace a known live front.
      // Regular expiries leave at 15:30 IST, special sessions at their own end.
      const open=Date.parse(day+'T09:15:00+05:30');
      const cutoff=w.start===open?Math.min(w.end,Date.parse(day+'T15:30:00+05:30')):w.end;
      const known=new Set([...(spec?.option_expiries||[]),...Object.keys(spec?.contracts||{}),
        ...Object.keys(spec?.option_lot_sizes||{})]);
      for(const d of known)if((d>day || (d===day&&slot<cutoff)) && d<expires.at(-1))check(expires.includes(d));
      const meta=indices[s]={option_expiries:expires,futures:row.futures};
      if(group==='secondary') meta.contracts={};
      else meta.option_lot_sizes={};
      const at=stamp(row.quotes.retrieved_at), spot=row.quotes.data[keys[s]];
      check(inside(at) && spot?.last_price>0 && spot.instrument_token===keys[s] && inside(stamp(spot.timestamp)) &&
        stamp(spot.timestamp)<=at);
      quoteAt=Math.max(quoteAt,at);
      receivedBySymbol[s]=iso(at);
      for(const [key,q] of Object.entries(row.quotes.data)){
        check(q.instrument_token===key && inside(stamp(q.timestamp)) && stamp(q.timestamp)<=at);
        if(!quotes[key] || stamp(q.timestamp)>stamp(quotes[key].timestamp)) quotes[key]=q;
      }
      for(const [j,rec] of row.records.entries()){
        const expiry=expires[j], received=stamp(rec.retrieved_at), chain=stamp(rec.chain_retrieved_at);
        check(/^\d{4}-\d\d-\d\d$/.test(expiry) && expiry>=day && (!j||expiry>expires[j-1]) &&
          rec.label===s+'|'+expiry && inside(received) && inside(chain) && chain<=received &&
          rec.data?.length && rec.data.every(r=>r.expiry===expiry && r.underlying_key===keys[s]));
        const contract=spec?.contracts?.[expiry];
        if(group==='secondary'){
          check(Number.isInteger(contract?.lot_size) && contract.lot_size>0 && typeof contract.weekly==='boolean');
          meta.contracts[expiry]={weekly:contract.weekly,lot_size:contract.lot_size};
        } else {
          const lot=spec?.option_lot_sizes?.[expiry];
          if(Number.isInteger(lot)&&lot>0)meta.option_lot_sizes[expiry]=lot;
          // Remember only the contract identity. A past catalogue cannot
          // provide a current price, timestamp or matching futures book.
          if(contract?.weekly===false || spec?.futures?.some(f=>f?.expiry===expiry && f.instrument_key))
            (meta.contracts??={})[expiry]={weekly:false};
        }
        // Older readers omit per-batch clocks. Keep raw IV usable, but never
        // confer a verified quote time on a leg from an ambiguous wide book.
        const wide=group==='primary'&&j===0&&[560,565,915].includes((slot/60000+330)%1440)
          && rec.data.length>125;
        if(wide){
          const data=rec.data.map(r=>{
            const projected={...r};
            for(const side of ['call_options','put_options']){
              const leg=r[side],md=leg?.market_data;
              if(!md?.quote_timestamp)continue;
              const arrived=md.quote_received_ms,checked=md.quote_checked_ms,tick=stamp(md.quote_timestamp);
              if(inside(arrived)&&inside(checked)&&arrived<=checked&&checked<=received&&
                  inside(tick)&&tick<=arrived+350&&tick<=checked)continue;
              projected[side]={...leg,market_data:{...md,quote_timestamp:null,quote_source:null,
                last_trade_time:null,bid_price:null,ask_price:null,bid_qty:null,ask_qty:null}};
            }
            return projected;
          });
          records.push({...rec,data});
        }else records.push(rec);
        captured=Math.max(captured,received);
      }
      if(row.series?.length && expires[0]===day)series[s]=row.series;
    }
    captured=Math.max(captured,quoteAt);
    check(allowClosed ? slot===end : now-captured<=120000);
    records.unshift({label:'quotes',data:quotes,retrieved_at:iso(quoteAt),receivedBySymbol});
    const nfo=exchanges.NFO, midnight=Date.parse(day+'T00:00:00+05:30');
    const mins=w=>({startMins:(w.start-midnight)/60000,endMins:(w.end-midnight)/60000});
    const report={schema:1,provider:'Upstox',mode:'snapshot',day,status:'complete',capture_source:'Cloudflare',
      catalogue:{day,indices},records,retrieved_at:iso(captured),capture_integrity:{age_seconds:(now-captured)/1000},
      exchange_session:{day,start,end,exchanges},expiry_iv_history:{day,series},
      capture_slot:slot===end?'close':'minute'};
    if(group==='secondary')report.feed='index-pilot';
    else {
      report.nfo_session_validated=true;
      report.nfo_window={day,...mins(nfo),...(nfo.windows.length>1?{windows:nfo.windows.map(mins)}:{})};
    }
    return report;
  }

  // Coalesce concurrent lookups and reuse a completed slot only within the
  // same minute. Re-run freshness, schema and rollback checks on every use.
  const requests=new Map();
  async function readGroup(group){
    const now=Date.now(), minute=Math.floor(now/60000);
    const saved=requests.get(group);
    if(saved?.minute===minute && now>=saved.at && (saved.complete||now-saved.at<6000))return saved.result;
    const signal=AbortSignal.timeout(6500);
    const result=Promise.all(groups[group].map(async s=>{
      const r=await fetch(origin+route+s,{signal,credentials:'omit'});
      check(r.ok);
      return r.json();
    }));
    const entry={at:now,minute,result};
    requests.set(group,entry);
    try{
      const rows=await result;
      if(rows.every(r=>Math.floor(r.slot/60000)===minute))entry.complete=true;
      return rows;
    }finally{
      if(!entry.complete&&requests.get(group)===entry)requests.delete(group);
    }
  }
  // Check a complete alternative at most once per group and minute. A failed
  // comparison must leave the original, accurately dated snapshot available.
  const comparisons=new Map();
  async function compare(group,doc,fallback,normalize) {
    const now=Date.now(), names=groups[group];
    const symbols=Object.fromEntries(names.map(s=>[s,keys[s]]));
    const assess=p=>normalize(p,symbols,true);
    const current=assess(doc);
    if(current.aligned)return doc;
    if(now-(comparisons.get(group)??-Infinity)<60000)return doc;
    comparisons.set(group,now);
    const backup=await fallback(7000);
    check(backup?.schema===1 && backup.status==='complete' && backup.provider==='Upstox' &&
      backup.mode==='snapshot' && backup.day===doc.day && backup.catalogue?.day===doc.day &&
      stamp(backup.retrieved_at)>stamp(doc.retrieved_at) && stamp(backup.retrieved_at)<=Date.now() &&
      (group==='secondary' ? backup.feed==='index-pilot' :
        backup.nfo_session_validated===true && Number.isFinite(backup.capture_integrity?.age_seconds) &&
        backup.capture_integrity.age_seconds>=0 && backup.capture_integrity.age_seconds<60));
    const candidate=assess(backup);
    check(candidate.aligned && Object.keys(backup.catalogue.indices).length===names.length);
    for(const s of names) {
      const expiryList=backup.catalogue.indices[s].option_expiries;
      const rows=current.catalog[s], alternative=candidate.catalog[s];
      check(rows.length===alternative.length && expiryList.length===alternative.length &&
        rows.every((r,i)=>expiryList[i]===r.expiry && alternative[i].expiry===r.expiry &&
          (r.kind==='Listed' || r.kind===alternative[i].kind) &&
          stamp(alternative[i].ivCapturedAt)>=stamp(r.ivCapturedAt) &&
          stamp(alternative[i].spotQuoteAt)>=stamp(r.spotQuoteAt)));
    }
    return backup;
  }
  async function latest(group, previous, fallback, research, normalize, pendingListing) {
    try {
      check(origin);
      const rows=await readGroup(group);
      // On a cold load the quote fetch and the catalogue fetch overlap.
      // Resolve the listing at use time. Give only an already running
      // catalogue read a short head start when contract metadata is missing.
      const listing=()=>listingFor(group,rows[0].day,metadata[group],
        typeof research==='function' ? research() : research);
      let spec=listing();
      if(pendingListing && rows.some(r=>r.expiries.some(d=>group==='primary'
          ? !spec[r.symbol]?.option_lot_sizes?.[d] : !spec[r.symbol]?.contracts?.[d]))){
        let timer;
        try{
          await Promise.race([pendingListing,new Promise(resolve=>{timer=setTimeout(resolve,800);})]);
        }catch{ /* combine still validates the available catalogue */ }
        finally{clearTimeout(timer);}
        spec=listing();
      }
      const closed=rows.every(r=>r.slot===r.session.end);
      const doc=combine(group,rows,spec,Date.now(),closed);
      check(!(Date.parse(previous)>Date.parse(doc.retrieved_at)));
      // Never mask today's market with yesterday's complete close.
      if(closed)check(iso(Date.now()+19800000).slice(0,10)===doc.day);
      if(!closed && normalize && Date.now()<doc.exchange_session.end) {
        try { return await compare(group,doc,fallback,normalize); }
        catch { return doc; }
      }
      return doc;
    } catch {
      return fallback();
    }
  }
  return {combine,remember,latest,origin,groups,listingFor};
})();
if(typeof module!=='undefined')module.exports=D1Feed;
