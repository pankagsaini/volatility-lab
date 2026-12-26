// Retain only the five display marks from dated public Upstox closes. No
// collector access. Never copy a leg or compute an IV from a trade price.
'use strict';
const fs=require('node:fs'), path=require('node:path'), vm=require('node:vm');
const docs=path.resolve(__dirname,'../docs');
const script=name=>fs.readFileSync(path.join(docs,'scripts',name+'.js'),'utf8');
const {TradingSessions,ExpiryChain,DeskSurface}=vm.runInNewContext(
  ['trading-sessions','expiry-chain','desk-surface'].map(script).join('\n')+
  '\n;({TradingSessions,ExpiryChain,DeskSurface})');

function extract(snapshot,reference) {
  const {day,records}=snapshot;
  if (snapshot.provider!=='Upstox' || snapshot.status!=='complete' || snapshot.mode!=='snapshot' ||
      !Array.isArray(records) || !TradingSessions.session(day) || !ExpiryChain.datedIds(day,reference)) return [];
  const counts=ExpiryChain.legCounts(records.flatMap(r=>Array.isArray(r.data)?r.data:[]));
  const captured=Date.parse(snapshot.retrieved_at), midnight=Date.parse(day+'T00:00:00+05:30');
  const hours=TradingSessions.captureHours(snapshot.nfo_window,snapshot.retrieved_at) || TradingSessions.session(day);
  const time=t=>/^\d{10,13}$/.test(String(t)) ? Number(t)*(Number(t)<1e11?1000:1) : Date.parse(t||'');
  const result=[];
  for (const rec of records) {
    const [symbol,expiry]=String(rec.label).split('|');
    const at=rec.chain_retrieved_at || rec.retrieved_at;
    const lag=Date.parse(snapshot.retrieved_at)-Date.parse(at);
    if (!Object.hasOwn(ExpiryChain.keys,symbol) || rec.label!==symbol+'|'+expiry ||
        records.filter(r=>r.label===rec.label).length!==1 ||
        !/^\d{4}-\d\d-\d\d$/.test(expiry) || !(expiry>day) || !(lag>=0 && lag<=120000) ||
        !DeskSurface.closeWindow({sessionDate:day,ivCapturedAt:at})?.eligible ||
        !Array.isArray(rec.data) || !rec.data.length) continue;
    const spot=rec.data[0]?.underlying_spot_price;
    if (!(Number.isFinite(spot)&&spot>0) || rec.data.some(n=>n?.expiry!==expiry ||
        n.underlying_spot_price!==spot || n.underlying_key!==ExpiryChain.keys[symbol])) continue;
    const actual=snapshot.exchange_session?.exchanges?.[symbol==='SENSEX'?'BFO':'NFO'];
    const valid=t=>DeskSurface.validEvent(time(t),time(rec.retrieved_at),captured,actual,hours,midnight);
    const chain=rec.data.map(n=>{
      const c=ExpiryChain.checkedLeg(n,'CE',symbol,expiry,day,counts,reference);
      const p=ExpiryChain.checkedLeg(n,'PE',symbol,expiry,day,counts,reference);
      const node={k:n.strike_price,cKey:c?.instrument_key,pKey:p?.instrument_key,
        uCallIv:c?.option_greeks?.iv,uCallDelta:c?.option_greeks?.delta,
        uPutIv:p?.option_greeks?.iv,uPutDelta:p?.option_greeks?.delta};
      for (const [prefix,option] of [['c',c],['p',p]]) {
        const md=option?.market_data || {};
        const event=md.quote_timestamp || md.feed_timestamp || md.currentTs || md.ts;
        node[prefix+'TradeAt']=valid(md.last_trade_time)?md.last_trade_time:null;
        node[prefix+'QuoteAt']=valid(event)?event:null;
        node[prefix+'Ltp']=Number(md.ltp);
        node[prefix+'Bid']=Number(md.bid_price);
        node[prefix+'Ask']=Number(md.ask_price);
        node[prefix+'BidQty']=Number(md.bid_qty);
        node[prefix+'AskQty']=Number(md.ask_qty);
        DeskSurface.legQuality(node,prefix,md);
      }
      return node;
    }).sort((a,b)=>a.k-b.k);
    const atm=chain[ExpiryChain.atmIndex(chain.map(n=>n.k),spot,symbol,expiry,day,reference)]?.k;
    if (!atm) continue;
    const listedStrikes=ExpiryChain.listedStrikes(symbol,expiry,day,reference);
    const {marks}=DeskSurface.reading({spot,atm,chain,listedStrikes},true);
    const values=marks.map(m=>m?.iv??null);
    const quality=marks.map(m=>m && {indicative:m.flag,interpolated:!!m.interpolated});
    const meta=snapshot.catalogue?.day===day && snapshot.catalogue.indices?.[symbol];
    const weekly=meta?.contracts?.[expiry]?.weekly;
    const futures=meta?.futures;
    const kind=typeof weekly==='boolean' ? (weekly?'Weekly':'Monthly') :
      Array.isArray(futures) && futures.length && meta.option_expiries?.includes(expiry) ?
      (futures.some(f=>String(f.expiry).slice(0,10)===expiry)?'Monthly':'Weekly') : null;
    if (values.some(Boolean)) result.push({broker:'Upstox',symbol,expiry,day,kind,at,values,quality});
  }
  return result;
}

function retain(rows) {
  const byKey=new Map();
  for (const r of rows) {
    if (r?.broker!=='Upstox' || !Object.hasOwn(ExpiryChain.keys,r.symbol) ||
        !/^\d{4}-\d\d-\d\d$/.test(r.expiry) || !(r.expiry>r.day) ||
        !Array.isArray(r.values) || r.values.length!==5 ||
        !r.values.every(v=>v===null || (Number.isFinite(v) && v>0)) ||
        !DeskSurface.closeWindow({sessionDate:r.day,ivCapturedAt:r.at})?.eligible) continue;
    const key=[r.day,r.symbol,r.expiry].join('|');
    const old=byKey.get(key);
    const {broker,symbol,expiry,day,kind,at,values}=r;
    const quality=DeskSurface.closeQuality(r);
    if (!old || Date.parse(old.at)<Date.parse(at)) {
      byKey.set(key,{broker,symbol,expiry,day,kind,at,values,...(quality?{quality}:{})});
    } else if (old.at===at && old.values.every((v,i)=>v===values[i])) {
      // A matching replay can enrich a legacy close. Never splice a flag
      // onto another receipt, change a mark or fill a gap.
      if (!old.kind && kind) old.kind=kind;
      if (!old.quality && quality) old.quality=quality;
    }
  }
  const days=new Set([...new Set([...byKey.values()].map(r=>r.day))].sort().slice(-260));
  return [...byKey.values()].filter(r=>days.has(r.day))
    .sort((a,b)=>a.day.localeCompare(b.day)||a.symbol.localeCompare(b.symbol)||a.expiry.localeCompare(b.expiry));
}

// Restore the previously published aggregate if the Actions cache is
// evicted. Restrict the read to the existing site and its release manifest.
async function restore() {
  const get=async file=>{
    const r=await fetch('https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/'+file,{redirect:'error',signal:AbortSignal.timeout(8000)});
    if (!r.ok) throw Error('previous release unavailable');
    const bytes=Buffer.from(await r.arrayBuffer());
    if (bytes.length>10000000) throw Error('unexpected size');
    return bytes;
  };
  const manifest=(await get('release.sha256')).toString('utf8');
  const expected=manifest.match(/^([a-f0-9]{64})  smile-history\.json\r?$/m)?.[1];
  if (!expected) throw Error('missing aggregate');
  const data=await get('smile-history.json');
  if (require('node:crypto').createHash('sha256').update(data).digest('hex')!==expected)
    throw Error('release changed');
  const rows=JSON.parse(data);
  if (!Array.isArray(rows) || rows.length>260*5*32) throw Error('invalid history');
  return rows;
}
async function publish() {
  const checkpoint=process.argv[2], target=path.join(docs,'smile-history.json');
  const load=f=>JSON.parse(fs.readFileSync(f,'utf8'));
  const file=n=>path.join(docs,n+'.json');
  TradingSessions.apply(load(file('exchange-calendar')));
  let prior=[];
  if (fs.existsSync(checkpoint)) prior=load(checkpoint);
  else {
    try { prior=await restore(); }
    catch { console.warn('::warning::No verified Smile checkpoint. Keeping the checked-in closes.'); }
  }
  const rows=retain([...load(target),...prior,
    ...['latest-snapshot','secondary-latest-snapshot'].flatMap(name=>extract(load(file(name))))]);
  const body=JSON.stringify(rows)+'\n';
  fs.writeFileSync(target,body);
  fs.writeFileSync(checkpoint+'.tmp',body);
  fs.renameSync(checkpoint+'.tmp',checkpoint);
  console.log('Dated smile references:',rows.length);
}
if (require.main===module) publish().catch(err=>{console.error(err.message);process.exitCode=1;});
module.exports={extract,retain,restore};
