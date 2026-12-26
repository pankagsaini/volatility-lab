const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {capture,minuteSeries}=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/expiry-chain.js'),'utf8')+';ExpiryChain');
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
const get=r=>capture(r,'NIFTY',day,iso(open+8000));
const snap=get(rec);
assert.equal(snap.at,open+2000);
assert.equal(snap.atm,25250,'At the midpoint the lower listed strike wins');
assert.equal(snap.iv,16);
{
  const test=structuredClone(rec);
  const atm=test.data.find(r=>r.strike_price===25250);
  const at=open+2000;
  const inspect=()=>capture(test,'NIFTY',day,iso(open+8000),true).rows[10];
  Object.assign(atm.call_options.market_data,{last_trade_time:at-500});
  assert.match(inspect().callNote,/Undated/,'Do not date chain LTP using a different record');
  const md=atm.call_options.chain_market_data;
  Object.assign(md,{bid_price:10.45,ask_price:10.55,last_trade_time:at-501});
  assert.equal(inspect().callNote,'');
  md.last_trade_time=at-14400000;
  assert.equal(inspect().callNote,'Old trade');
  Object.assign(md,{last_trade_time:at+1,bid_price:11,ask_price:11.05});
  assert.equal(inspect().callNote,'Undated · Outside book');
  assert.equal(inspect().call[1],10.5);
  assert.equal(get(test).iv,snap.iv);
  assert(!Object.hasOwn(get(test).rows[10],'callNote'),'archive shape stays unchanged');
}
for (const key of [undefined, '', '  ', 'NSE_FO|PE25250', 'NSE_FO|CE25300', 'BSE_FO|CE25250','NSE_FO|CE 25250']) {
  const invalid=structuredClone(rec);
  invalid.data.find(r=>r.strike_price===25250).call_options.instrument_key=key;
  assert.equal(get(invalid).iv,null);
  assert.equal(get(invalid).atm,25250);
}
assert.deepEqual(Array.from(snap.rows,r=>r.k),Array.from({length:21},(_,i)=>24750+50*i));
assert.deepEqual([...snap.rows[10].put],[17,10.5,0,-3.2,-.5,0]);
const rolled=structuredClone(rec);
rolled.data.forEach(r=>r.underlying_spot_price=25305);
const atm=rolled.data.find(r=>r.strike_price===25300);
atm.call_options.option_greeks.iv=21;
assert.equal(get(rolled).atm,25300);
assert.equal(get(rolled).iv,19,'Uses the new ATM, never the opening strike');
atm.put_options.option_greeks.iv=0;
delete atm.put_options.option_greeks.theta;
assert.equal(get(rolled).iv,null);
assert.deepEqual([...get(rolled).rows[10].put],[null,10.5,0,null,-.5,0]);
const edge=structuredClone(rec);
edge.data.forEach(r=>r.underlying_spot_price=24500);
assert.equal(get(edge).rows.length,11);
assert.equal(get({...rec,data:rec.data.filter(r=>r.strike_price!==25250)}),null,'Do not move ATM across a hole');
assert.equal(get({...rec,data:rec.data.filter(r=>r.strike_price>25275)}),null,'A one-sided chain cannot locate ATM');
assert.equal(get({...rec,data:[rec.data[0],rec.data[0]]}),null);
assert.equal(get({...rec,chain_retrieved_at:iso(open-130000)}),null);
assert.equal(get({...rec,chain_retrieved_at:iso(open+9000)}),null);
assert.equal(get({...rec,data:[{...rec.data[0],expiry:'2026-12-15'}]}),null);
const data=minuteSeries([[open+2000,25250,16],[open+1000,25200,11],[open+125000,25300,18],
  [open+126000,25300,null],[open+181000,25350,19],[open+244000,25350,99],[open-1,25000,12]],
  open,open+300000,open+242000);
assert.deepEqual(Array.from(data,p=>p.y),[16,null,null,19,null]);
assert.equal(data[0].k,25250);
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
  const read=(desk,r=test,counts)=>desk.capture(r,'NIFTY',day,iso(open+8000),true,counts);
  assert.equal(read(dated).atm,25300);
  assert.equal(read(dated,rec).atm,25250);
  assert.equal(read(dated,thin),null);
  assert.equal(read(api({day:'2026-12-09',ids})),null,'Do not apply a later listing');
  assert.equal(read(api({day:'2026-12-07',ids})).atm,25300,'A continuing listing survives a delayed morning refresh');
  assert.equal(read(api({day:'2026-12-07',ids}),thin),null);
  assert.equal(read(api({day:'2026-12-09',ids:{},previous:{[day]:ids}})).atm,25300);
  const coarse=api({day,ids:Object.fromEntries(Object.entries(ids).filter(([,r])=>r[2]%100===50))});
  assert.equal(read(coarse,thin).atm,25250);
  const a=test.data.find(n=>n.strike_price===25300), b=test.data.find(n=>n.strike_price===25350);
  assert.equal(read(dated,test,dated.legCounts([...test.data,a])).iv,null);
  [a.call_options,b.call_options]=[b.call_options,a.call_options];
  assert.equal(read(dated).iv,null);
  assert.deepEqual(Array.from(read(dated).rows[10].put),[17,10.5,0,-3.2,-.5,0]);
}
console.log('Expiry IV verified: minute gaps, moving ATM, identity, broker fields and 21-strike window.');

require('./test_archive_retry.cjs');
