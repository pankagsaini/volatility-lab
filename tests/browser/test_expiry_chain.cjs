const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const day='2026-12-08', open=Date.parse(day+'T09:15:00+05:30'), iso=ms=>new Date(ms).toISOString();
const leg=(iv,delta)=>({instrument_key:delta>0?'NSE_FO|CE':'NSE_FO|PE',option_greeks:{iv,delta,gamma:0,theta:-3.2},market_data:{ltp:11,oi:700},
  chain_market_data:{ltp:10.5,oi:0}});
const rec={label:'NIFTY|'+day,chain_retrieved_at:iso(open+2000),retrieved_at:iso(open+5000),
  data:Array.from({length:31},(_,i)=>({strike_price:24500+50*i,underlying_spot_price:25275,
    underlying_key:'NSE_INDEX|Nifty 50',expiry:day,call_options:leg(15,.5),put_options:leg(17,-.5)})).reverse()};
for (const row of rec.data) {
  row.call_options.instrument_key+=row.strike_price;
  row.put_options.instrument_key+=row.strike_price;
}
{
  const ids={};
  for (const n of rec.data) for (const [leg,side] of [['call_options','CE'],['put_options','PE']])
    ids[n[leg].instrument_key]=['NIFTY',day,n.strike_price,side];
  const source=fs.readFileSync(path.join(__dirname,'../../docs/scripts/expiry-chain.js'),'utf8');
  const api=reference=>vm.runInNewContext(source.replace('const contractReference = null;',
    'const contractReference = '+JSON.stringify(reference)+';')+';ExpiryChain');
  const dated=api({day,ids}), test=structuredClone(rec);
  for (const r of test.data) r.underlying_spot_price=25280.4;
  const thin={...test,data:test.data.filter(r=>r.strike_price%100===50)};
  const read=(desk,r=test)=>{
    const strikes=r.data.map(x=>x.strike_price).sort((x,y)=>x-y);
    return strikes[desk.atmIndex(strikes,r.data[0].underlying_spot_price,'NIFTY',day,day)] ?? null;
  };
  assert.equal(read(dated),25300);
  assert.equal(read(dated,rec),25250);
  assert.equal(read(dated,thin),null);
  assert.equal(read(api({day:'2026-12-09',ids})),null,'Do not apply a later listing');
  assert.equal(read(api({day:'2026-12-07',ids})),25300);
  assert.equal(read(api({day:'2026-12-07',ids}),thin),null);
  assert.equal(read(api({day:'2026-12-09',ids:{},previous:{[day]:ids}})),25300);
  const coarse=api({day,ids:Object.fromEntries(Object.entries(ids).filter(([,r])=>r[2]%100===50))});
  const a=test.data.find(n=>n.strike_price===25300), b=test.data.find(n=>n.strike_price===25350);
  assert.equal(read(coarse,thin),25250);
  const call=rows=>dated.checkedLeg(a,'CE','NIFTY',day,day,dated.legCounts(rows));
  assert.equal(call(test.data),a.call_options);
  assert.equal(call([...test.data,a]),null);
  [a.call_options,b.call_options]=[b.call_options,a.call_options];
  assert.equal(call(test.data),null);
}
console.log('Chain verified: lower ATM tie, strike gaps, dated grids and unique option IDs.');
