// Deterministic two-sided books, delta wings and gap handling. No live calls.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const at = Date.parse('2026-12-18T10:00:10+05:30');
const clock = class extends Date { static now(){return at+3600000;} };
const {reading,plot,forwardMark} = vm.runInNewContext(fs.readFileSync(
  path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+'; DeskSurface',{Date:clock});
const row = {symbol:'TEST',spot:10000,atm:10000,expiry:'2026-12-22',kind:'Weekly',
  sessionDate:'2026-12-18',rate:.06,tCal:4/365,lotSize:10,ivCapturedAt:at,
  snapshotId:at,spotQuoteAt:at-500,atmEvidence:true,brokerAtmIv:16,chain:[]};
for (let i=0;i<11;i++) {
  const k=9750+i*50, diff=(10055-k)*Math.exp(-row.rate*row.tCal);
  const call=270+diff/2,put=270-diff/2;
  row.chain.push({k, cKey:'c'+i,pKey:'p'+i,cBid:call-.1,cAsk:call+.1,pBid:put-.1,pAsk:put+.1,
    cBidQty:10,cAskQty:10,pBidQty:10,pAskQty:10,cQuoteAt:at-100,pQuoteAt:at-200,
    cStatsAt:at-300,pStatsAt:at-350,uCallIv:i===6?12:15,uPutIv:i===6?14:17});
}
for(const [i,delta,iv] of [[0,-.10,23],[2,-.21,20],[3,-.29,18]])
  Object.assign(row.chain[i],{uPutDelta:delta,uPutIv:iv});
for(const [i,delta,iv] of [[7,.28,15],[8,.22,13],[10,.10,16]])
  Object.assign(row.chain[i],{uCallDelta:delta,uCallIv:iv});
const before=JSON.stringify(row);
const v=reading(row);
assert.equal(v.source,'Parity');
assert.equal(v.forward.pairs,7);
assert.equal(forwardMark(row).value,v.forward.value);
assert(Math.abs(v.forward.value-10055)<1e-8);
assert.equal(v.strike,10050);
assert.deepEqual(Array.from(v.marks,m=>m.iv),[23,19,13,14,16]);
assert.equal(v.rr,5);
assert.equal(v.bf,3.5);
assert(v.interpolated && !v.indicative);
assert.equal(JSON.stringify(row),before,'Must not rewrite recorded spot ATM or either leg');
const variant=fn=>{const copy=structuredClone(row);fn(copy);return reading(copy);};
for(const fn of [r=>r.rate=null,r=>r.tCal=NaN,r=>r.spotQuoteAt=at+1,r=>r.spotQuoteAt=at-5001,
  r=>r.chain.forEach(n=>n.cAskQty=9),r=>r.chain.forEach(n=>n.cBid=n.cAsk),
  r=>r.chain.forEach(n=>n.pQuoteAt=at-8000),r=>{r.chain[5].pAsk+=2;r.chain[5].pBid+=2;},
  r=>r.chain.forEach(n=>{n.pAsk+=30;n.pBid+=30;})]) {
  const fallback=variant(fn);
  assert.equal(fallback.source,'Spot');
  assert.equal(fallback.strike,10000);
  assert.equal(fallback.marks[2].iv,16);
}
const monthly={...row,kind:'Monthly',futureBook:{key:'f',expiry:row.expiry,fQuoteAt:at/1000,
  fBid:10099,fAsk:10101,fBidQty:10,fAskQty:10}};
assert.equal(reading(monthly).source,'Future');
assert.equal(reading(monthly).strike,10100);
for(const change of [{expiry:'2026-12-29'},{fBidQty:9},{fQuoteAt:at-5001},{fBid:10074,fAsk:10076}])
  assert.equal(reading({...monthly,futureBook:{...monthly.futureBook,...change}}).source,'Spot');
assert.equal(reading({...row,futureBook:monthly.futureBook}).source,'Parity');
assert.equal(variant(r=>r.chain[6].uPutIv=null).bf,null);
assert.equal(variant(r=>r.chain[6].uPutIv=null).rr,5);
assert(variant(r=>r.chain[2].pSmileIssue='Old trade').indicative);
for(const change of [r=>r.chain[2].pSmileIssue='Duplicate leg',r=>r.chain[2].uPutIv=0,
  r=>r.chain[3].uPutDelta=-.35,r=>r.chain[4].uPutDelta=-.25,r=>r.chain[3].uPutDelta=-.24,
  r=>r.chain[2].uPutDelta=NaN, r=>r.chain.splice(3,1),r=>r.catalogueOnly=true,r=>r.eod=true]) {
  const w=variant(change);
  assert.equal(w.rr,null);
  assert.equal(w.bf,null);
}
const stream={...row,streamQuality:{usableFuture:true}};
assert.equal(reading(stream).rr,5);
assert.equal(reading({...stream,chain:stream.chain.map(n=>({...n,pStatsAt:at-3001}))}).marks[0],null);
assert.equal(reading({...stream,chain:stream.chain.map(n=>({...n,cStatsAt:at-3001}))}).bf,null);
const opts={plugins:{legend:{},tooltip:{callbacks:{}}},scales:{x:{ticks:{}}}};
const graph=plot({...row,ivCapturedAt:at+23*60000},'TEST',v,opts);
assert.deepEqual([...graph.data.labels],['10Δ put','25Δ put','ATM','25Δ call','10Δ call']);
assert.equal(graph.data.datasets.length,1,'An undated intraday mean cannot replace a close');
assert(graph.data.datasets.every(d=>!d.spanGaps));
console.log('Passed forward and spot ATM, synchronized books, paired IV, RR/BF, five deltas and clean missing history.');

// A verified forward remains visible separately from the like-for-like close.
const display = vm.runInNewContext(fs.readFileSync(
  path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+'; DeskSurface.display',
  {Date:clock,TradingSessions:{session:d=>d===row.sessionDate?{endMins:945}:null}});
const closeMs=Date.parse(row.sessionDate+'T15:45:00+05:30');
const asClose=(dt,now=closeMs+100000)=>{
  const atClose=closeMs+dt;
  const sample=structuredClone(row);
  Object.assign(sample,{snapshotId:atClose,ivCapturedAt:atClose,spotQuoteAt:atClose-400});
  for(const n of sample.chain)Object.assign(n,{cQuoteAt:atClose-300,pQuoteAt:atClose-300});
  return display(sample,now);
};
assert.equal(asClose(-162,closeMs-1).strike,10050);
for(const dt of [-60000,-162,0,35048,60000]){
  const mark=asClose(dt);
  assert(mark.window.eligible);
  assert.equal(mark.strike,10000);assert.equal(mark.raw,16);
  assert.equal(mark.otherStrike,10050);assert.equal(mark.otherIv,13);
  assert.equal(mark.verifiedForward.source,'Parity');
  assert.equal(mark.pcr,null);assert.equal(mark.rr,5);
  assert.equal(mark.bf,.5);
}
for(const dt of [-327053,-60001,60001]){
  const mark=asClose(dt);
  assert(mark.stale);assert.equal(mark.raw,16);
  assert(mark.marks.every(v=>v===null));
  assert.equal(mark.rr,null);assert.equal(mark.bf,null);assert.equal(mark.pcr,null);
}
const openInterest=Array.from({length:45},(_,j)=>({k:8900+j*50,cOi:2,pOi:j<2||j>42?1000000:3}));
const ratio=chain=>display({...row,chain},at+500).pcr;
assert.equal(ratio(openInterest),1.5);
assert.equal(ratio(openInterest.slice(2,43)),1.5);
for(const problem of [{pOi:null},{pOi:-1},{k:9001},{k:9050},{cOi:NaN}])
  assert.equal(ratio(openInterest.map((n,i)=>i===2?{...n,...problem}:n)),null);
assert.equal(ratio(openInterest.slice(1,42)),null);
assert.equal(ratio(openInterest.map(n=>({...n,cOi:0}))),null);
assert.equal(ratio(openInterest.map(n=>({...n,pOi:0}))),0);
assert.equal(JSON.stringify(row),before);
assert.equal(display({...row,chain:openInterest},at+500).oiCount,82);
assert.equal(display({...row,chain:openInterest.map((n,i)=>i===5?{...n,pOi:null}:n)},at+500).oiCount,81);

// Opening on a closed session must not require a previous browser visit.
{
  const days=['2026-12-18','2026-12-17','2026-12-16'];
  const sessions={session:()=>({endMins:945}),previous:d=>days[days.indexOf(d)+1]};
  const api=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+
    ';DeskSurface',{Date:class extends Date { static now(){return closeMs+90000;} },TradingSessions:sessions});
  const r={...row,ivCapturedAt:closeMs},view=asClose(0),prior=closeMs-86400000;
  const old={broker:'Test',at:prior,values:[11,12,13,null,15]};
  const key=d=>[r.symbol,r.expiry,d].join('|');
  const history=new Map([[key(days[1]),old]]);
  const compare=(patch={},name=r.symbol,feed='Test')=>api.previousClose({...r,...patch},name,view,history,feed);
  assert.deepEqual([...compare().mean],old.values);
  assert.equal(compare({expiry:'2026-12-29'}),null);
  assert.equal(compare({},'Other'),null);
  assert.equal(compare({},r.symbol,'Other'),null);
  assert.equal(compare({ivCapturedAt:closeMs+100000}),null);
  assert.equal(api.previousClose(r,r.symbol,{...view,stale:true},history,'Test'),null);
  for(const at of [prior-60001,prior+60001,closeMs,closeMs+86400000]){
    history.set(key(days[1]),{...old,at});
    assert.equal(compare(),null);
  }
  history.set(key(days[2]),{...old,at:prior-86400000});
  assert.match(compare().label,/16 Dec/);
  history.set(key(days[1]),{...old,values:[11,12,0,14,15]});
  assert.match(compare().label,/16 Dec/);
  history.set(key(days[1]),old);
  const graph=api.plot(r,r.symbol,view,opts,history,'Test');
  assert.equal(graph.data.datasets[0].label,'Actual IV');
  assert.match(graph.data.datasets[1].label,/Prior close.*17 Dec/);
  assert.equal(graph.data.datasets[1].data[3],null);
  const drawn=[];
  const chart={chartArea:{width:270,top:10,bottom:200},data:graph.data,
    ctx:{save(){},restore(){},strokeText(){},fillText(...args){drawn.push(args);}},
    isDatasetVisible:()=>true,getDatasetMeta:()=>({data:api.labels.map((_,i)=>({x:i*54+27,y:100}))})};
  api.drawValues(chart);
  assert.equal(drawn.length,view.marks.filter(Boolean).length+4);
  assert.equal(drawn.filter(([v])=>v.endsWith('%')).length,drawn.length);
  assert.deepEqual(drawn.filter(([,x])=>x===135).map(a=>a[2]),[84,116]);
  chart.isDatasetVisible=i=>i===1;
  drawn.length=0;
  api.drawValues(chart);
  assert.deepEqual(drawn.map(a=>a[0]),['11.00%','12.00%','13.00%','15.00%']);
  console.log('Matched only earlier, dated closes and displayed separated IV labels with gaps.');
}

{
  const {extract,retain}=require('../../scripts/retain_smiles.cjs');
  const at='2026-12-17T10:15:35Z';
  const expiry='2026-12-22';
  const record={label:'NIFTY|'+expiry,chain_retrieved_at:at,data:[{
    expiry,underlying_key:'NSE_INDEX|Nifty 50',strike_price:25000,underlying_spot_price:25000,
    call_options:{instrument_key:'C',option_greeks:{iv:13}},put_options:{instrument_key:'P',option_greeks:{iv:15}}}]};
  const sample={provider:'Upstox',status:'complete',mode:'snapshot',day:'2026-12-17',retrieved_at:at,records:[record]};
  const rows=extract(sample);
  assert.equal(rows.length,1);
  assert.deepEqual([...rows[0].values],[null,null,14,null,null]);
  assert.deepEqual(retain([...rows,...rows]),rows);
  assert.equal(extract({...sample,provider:'Other'}).length,0);
  assert.equal(extract({...sample,day:'2026-12-18'}).length,0);
  assert.equal(extract({...sample,records:[{...record,label:'SENSEX|'+expiry}]}).length,0);
  record.data[0].put_options.option_greeks.iv=0;
  assert.equal(extract(sample).length,0);
}

// Every observation is an independent prior session, matched on listed
// calendar DTE and contract family. The real chart path gets the same test.
{
  const api=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8')+
    ';DeskSurface',{Date:class extends Date{static now(){return closeMs+60000;}},
      TradingSessions:{session:()=>({endMins:945}),previous:d=>new Date(Date.parse(d)-86400000).toISOString().slice(0,10)}});
  const iso=t=>new Date(t).toISOString().slice(0,10), D=86400000;
  const r={...row,ivCapturedAt:closeMs},view=asClose(0), broker='Upstox';
  const sample=(i,dte=4)=>{
    const t=closeMs-i*D,ref=20+(i%3);
    return {symbol:r.symbol,broker,kind:r.kind,day:iso(t),expiry:iso(t+dte*D),at:t,
      values:[ref+i,ref+1,ref,ref-1,i<10?ref+2:null]};
  };
  const mapOf=rows=>new Map(rows.map(a=>[[a.symbol,a.expiry,a.day].join('|'),a]));
  const observations=Array.from({length:26},(_,i)=>sample(i+1));
  const medianOf=(items,patch={},quote=view)=>api.typical({...r,...patch},r.symbol,quote,mapOf(items),broker);
  const nine=observations.slice(0,9);
  assert.equal(medianOf(nine),null);
  const ten=medianOf(observations.slice(0,10));
  assert.deepEqual([...ten.counts],[10,10,0,10,9]);
  assert.deepEqual([...ten.mean],[21.5,17,16,15,null]);
  const full=medianOf(observations.slice().reverse());
  assert.deepEqual([...full.counts],[20,20,0,20,9]);
  assert.deepEqual([...full.mean],[26.5,17,16,15,null]);
  const outliers=structuredClone(observations);
  outliers[19].values[0]=1000;
  assert.equal(medianOf(outliers).mean[0],26.5);
  for(const extra of [sample(0),sample(-1),sample(10,2),sample(10,6),
      {...sample(10),symbol:'OTHER'},{...sample(10),kind:'Monthly'},{...sample(10),broker:'Nubra'},
      {...sample(10),values:[1,1,null,1,1]},{...sample(10),at:sample(10).at-60001},
      {...sample(10),day:'invalid'},{...sample(10),expiry:'2026-11-31'}]){
    assert.equal(medianOf([...nine,extra]),null);
  }
  for (const patch of [{eod:true},{catalogueOnly:true},{kind:'Listed'},{expiry:r.sessionDate},
                      {expiry:'2026-12-19'},{expiry:'2026-12-20'}])assert.equal(medianOf(observations,patch),null);
  assert.equal(medianOf(observations,{}, {...view,stale:true}),null);
  assert.equal(medianOf(observations,{}, {...view,marks:[{},null,null,null,{}]}),null);
  const many=observations.flatMap((x,i)=>[x,{...sample(i+1,5),values:[50,50,50,50,50]}]);
  assert.equal(medianOf(many.slice(0,18)),null);
  assert.deepEqual([...medianOf(many).mean],[...full.mean]);
  for(const [target,min,max] of [[1,1,1],[2,2,2],[3,3,4],[7,6,8],[8,6,10],[21,19,23],
    [22,19,25],[45,42,48],[46,41,51],[80,75,85]]){
    const monthly={expiry:iso(closeMs+target*D),kind:'Monthly'};
    for(const dte of [min-1,min,max,max+1]){
      const items=observations.map((_,i)=>({...sample(i+1,dte),kind:'Monthly'}));
      assert.equal(!!medianOf(items,monthly),dte>=min&&dte<=max);
    }
  }
  const fallback={...sample(1,5),values:[50,45,41,42,45]};
  const short=api.plot(r,r.symbol,view,opts,mapOf([fallback,...nine]),broker);
  assert.match(short.data.datasets[1].label,/Prior close/);
  const chart=api.plot(r,r.symbol,view,opts,mapOf([fallback,...observations]),broker);
  assert.match(chart.data.datasets[1].label,/median/);
  assert.deepEqual([...chart.data.datasets[1].data],[26.5,17,16,15,null]);
  assert.equal(chart.data.datasets[0].data[2],chart.data.datasets[1].data[2]);
  assert.equal(chart.opts.plugins.tooltip.callbacks.afterLabel({datasetIndex:1,dataIndex:1}),'20 matched closes');
  assert.equal(chart.opts.plugins.tooltip.callbacks.afterLabel({datasetIndex:1,dataIndex:2}),'Current ATM anchor');
  console.log('Matched observations, strict prior dates, median, maturity bands, isolation and fallback passed.');
}

{
  const {retain}=require('../../scripts/retain_smiles.cjs');
  const snap=JSON.parse(fs.readFileSync(path.join(__dirname,'../../docs/smile-history.json'),'utf8'));
  assert(snap.every(x=>x.broker==='Upstox' && ['Weekly','Monthly'].includes(x.kind)));
  assert.deepEqual(retain([...snap,...snap]),snap);
  assert(snap.some(x=>x.symbol==='NIFTY' && x.expiry==='2026-12-22' && x.kind==='Weekly'));
  assert(snap.some(x=>x.symbol==='NIFTY' && x.expiry==='2026-12-29' && x.kind==='Monthly'));
}
