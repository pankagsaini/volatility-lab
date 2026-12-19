// Retain only the five display marks from dated public Upstox closes. No
// collector access. Never copy a leg or compute an IV from a trade price.
'use strict';
const fs=require('node:fs'), path=require('node:path'), vm=require('node:vm');
const docs=path.resolve(__dirname,'../docs');
const script=name=>fs.readFileSync(path.join(docs,'scripts',name+'.js'),'utf8');
const {TradingSessions,ExpiryChain,DeskSurface}=vm.runInNewContext(
  ['trading-sessions','expiry-chain','desk-surface'].map(script).join('\n')+
  '\n;({TradingSessions,ExpiryChain,DeskSurface})');

function extract(snapshot) {
  const {day,records}=snapshot;
  if (snapshot.provider!=='Upstox' || snapshot.status!=='complete' || snapshot.mode!=='snapshot' ||
      !Array.isArray(records) || !TradingSessions.session(day)) return [];
  const result=[];
  for (const rec of records) {
    const [symbol,expiry]=String(rec.label).split('|');
    const at=rec.chain_retrieved_at || rec.retrieved_at;
    const lag=Date.parse(snapshot.retrieved_at)-Date.parse(at);
    if (!Object.hasOwn(ExpiryChain.keys,symbol) || rec.label!==symbol+'|'+expiry ||
        !/^\d{4}-\d\d-\d\d$/.test(expiry) || !(expiry>day) || !(lag>=0 && lag<=120000) ||
        !DeskSurface.closeWindow({sessionDate:day,ivCapturedAt:at})?.eligible ||
        !Array.isArray(rec.data) || !rec.data.length) continue;
    const spot=rec.data[0]?.underlying_spot_price;
    if (!(Number.isFinite(spot)&&spot>0) || rec.data.some(n=>n?.expiry!==expiry ||
        n.underlying_spot_price!==spot || n.underlying_key!==ExpiryChain.keys[symbol])) continue;
    const chain=rec.data.map(n=>{
      const c=n.call_options,p=n.put_options;
      return {k:n.strike_price,cKey:c?.instrument_key,pKey:p?.instrument_key,
        uCallIv:c?.option_greeks?.iv,uCallDelta:c?.option_greeks?.delta,
        uPutIv:p?.option_greeks?.iv,uPutDelta:p?.option_greeks?.delta};
    }).sort((a,b)=>a.k-b.k);
    const keys=chain.flatMap(n=>[n.cKey,n.pKey]).filter(Boolean);
    if (new Set(keys).size!==keys.length) continue;
    const atm=chain[ExpiryChain.atmIndex(chain.map(n=>n.k),spot)]?.k;
    if (!atm) continue;
    const values=DeskSurface.reading({spot,atm,chain},true).marks.map(m=>m?.iv??null);
    if (values.some(Boolean)) result.push({broker:'Upstox',symbol,expiry,day,at,values});
  }
  return result;
}

function retain(rows) {
  const byKey=new Map();
  for (const r of rows) {
    if (r?.broker!=='Upstox' || !Object.hasOwn(ExpiryChain.keys,r.symbol) ||
        !Array.isArray(r.values) || r.values.length!==5 ||
        !r.values.every(v=>v===null || (Number.isFinite(v) && v>0)) ||
        !DeskSurface.closeWindow({sessionDate:r.day,ivCapturedAt:r.at})?.eligible) continue;
    const key=[r.day,r.symbol,r.expiry].join('|');
    const old=byKey.get(key);
    if (!old || Date.parse(old.at)<Date.parse(r.at)) byKey.set(key,r);
  }
  const days=[...new Set([...byKey.values()].map(r=>r.day))].sort().slice(-3);
  return [...byKey.values()].filter(r=>days.includes(r.day))
    .sort((a,b)=>a.day.localeCompare(b.day)||a.symbol.localeCompare(b.symbol)||a.expiry.localeCompare(b.expiry));
}

if (require.main===module) {
  const checkpoint=process.argv[2], target=path.join(docs,'smile-history.json');
  const load=f=>JSON.parse(fs.readFileSync(f,'utf8'));
  const file=n=>path.join(docs,n+'.json');
  TradingSessions.apply(load(file('exchange-calendar')));
  const rows=retain([...load(target),...(fs.existsSync(checkpoint)?load(checkpoint):[]),
    ...['latest-snapshot','secondary-latest-snapshot'].flatMap(name=>extract(load(file(name))))]);
  const body=JSON.stringify(rows)+'\n';
  fs.writeFileSync(target,body);
  fs.writeFileSync(checkpoint+'.tmp',body);
  fs.renameSync(checkpoint+'.tmp',checkpoint);
  console.log('Dated smile references:',rows.length);
}
module.exports={extract,retain};
