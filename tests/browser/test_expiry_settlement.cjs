const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = name => fs.readFileSync(path.join(__dirname,'../../docs/scripts',name+'.js'),'utf8');
const {expirySession} = vm.runInNewContext(read('trading-sessions')+';TradingSessions');
const {observations,official} = vm.runInNewContext(read('expiry-settlement')+';ExpirySettlement');
const {basisQuote} = vm.runInNewContext(read('expiry-chain')+';ExpiryChain');
const day='2026-12-08', stamp=(time,date=day)=>Date.parse(date+'T'+time+'+05:30');
const session=expirySession(day,'NIFTY');
assert.equal(expirySession('2026-07-28','NIFTY').end,stamp('15:30','2026-07-28'));
assert.equal(expirySession('2026-12-01','NIFTY').end,stamp('15:40','2026-12-01'));
assert.equal(session.end,stamp('15:30'));
assert.equal(session.segmentEnd,stamp('15:45'));
assert.equal(expirySession(day,'SENSEX',null),null);
assert.equal(expirySession('2026-11-08','NIFTY').start,stamp('14:20','2026-11-08'));

const t=stamp('15:28:10'), spot='NSE_INDEX|Nifty 50';
const spec={option_expiries:[day],option_lot_sizes:{[day]:65},futures:[{expiry:day,instrument_key:'NSE_FO|1'}]};
const future={timestamp:t,instrument_token:'NSE_FO|1',last_price:25100,
  depth:{buy:[{price:25001,quantity:65}],sell:[{price:25003,quantity:65}]}};
const index={timestamp:t,last_price:25000,instrument_token:spot};
const report={day,retrieved_at:t+2000,catalogue:{day,indices:{NIFTY:spec}},
  records:[{label:'quotes',retrieved_at:t+1000,data:{index,future}}]};
const get=()=>basisQuote(report,'NIFTY',day);
const quote=get();
assert.deepEqual([...quote],[t+2000,t,25002,'mid',t,25000]);
index.timestamp=t-60000;
assert.equal(get()[5],null);
index.timestamp=t;
delete future.depth;
assert.equal(get(),null,'Untimed LTP must not supply a basis');
future.last_trade_time=t;
assert.equal(get()[3],'trade');
spec.futures[0].expiry='2026-12-29';
assert.equal(get(),null,'Do not borrow the monthly future');
const leg=(key,price)=>({instrument_key:'NSE_FO|'+key,market_data:{quote_timestamp:t,quote_source:'Upstox /v2/market-quote/quotes',
  bid_price:price-.05,ask_price:price+.05,bid_qty:65,ask_qty:65}});
const row={strike_price:25000,expiry:day,underlying_key:spot,call_options:leg(2,24),put_options:leg(3,20)};
report.records.push({label:'NIFTY|'+day,retrieved_at:t+1000,data:[row]});
const parity=get();
assert.deepEqual([...parity],[t+2000,t,25000,'parity',t,25000,4]);
row.call_options.market_data.bid_qty=64;
assert.equal(get(),null);
row.call_options.market_data.bid_qty=65;
row.put_options.market_data.quote_timestamp=t-5001;
assert.equal(get(),null);
const rate={source:'https://www.rbi.org.in/',sha256:'a'.repeat(64),yield_percent:6,
  model_rate:Math.log1p(.06*91/365)*365/91,checked_at:new Date(t-1).toISOString()};
const marks=(rows,rates=[],through=session.segmentEnd)=>observations(rows,session,through,rates);
assert.equal(marks([parity]).length,0);
assert.equal(marks([parity],[{...rate,checked_at:new Date(t+1).toISOString()}]).length,0);
assert.equal(marks([parity],[{...rate,model_rate:.07}]).length,0);
assert.equal(marks([parity],[rate])[0].f,25000+4*Math.exp(rate.model_rate*(session.end-t)/(365*86400000)));
assert.equal(marks([quote],[],t).length,0);
assert.equal(marks([[session.end,session.end,25001,'mid',session.end,25000]]).length,0);
assert.equal(marks([quote,[t+3000,t+2000,25004,'trade',null,null]])[0].intraday,.8);
assert.equal(marks([[t+2000,t,25000,'mid',t-60000,25001]])[0].paired,false);

const receipt={symbol:'NIFTY',expiry:day,price:25930.51,field:'SttlmPric',sha256:'a'.repeat(64),
  observed_at:new Date(stamp('17:00')).toISOString(),
  source:'https://archives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20261208_F_0000.csv.zip'};
const check=(r,through=stamp('17:00'))=>official(r,'NIFTY',day,session,through);
assert.equal(check(receipt),receipt);
assert.equal(check(receipt,stamp('16:59')),null);
for (const change of [{symbol:'BANKNIFTY'},{expiry:'2026-12-15'},{field:'UndrlygPric'},{sha256:''},{price:0},
  {source:'https://example.com/'},{observed_at:new Date(stamp('15:31')).toISOString()}]) {
  assert.equal(check({...receipt,...change}),null);
}
const {createDesk}=vm.runInNewContext(read('trading-sessions')+';'+read('expiry-settlement')+';ExpirySettlement');
const fields={};
const doc={getElementById:id=>fields[id]??={addEventListener(){},removeAttribute(){}}};
let now=t+2000;
const desk=createDesk(doc,()=>Promise.resolve({day,schema:1,series:{NIFTY:[]}}),()=>now);
desk.show('NIFTY',day,{basisQuote:[now,t-60000,25002,'mid',t-60000,25000]});
assert.match(fields.expiryBasisLive.textContent,/^0.80 bp/);
now+=60000;
desk.tick();
assert.match(fields.expiryBasisLive.textContent,/^Stale/);
desk.show('BANKNIFTY',day,undefined);
assert.match(fields.expiryBasisLive.textContent,/^Unavailable/);
assert.equal(fields.expiryBasisReceipt.hidden,true);
now=t+2000;
desk.show('NIFTY',day,{basisQuote:parity},undefined,[{...rate,checked_at:new Date(t+1).toISOString()}]);
assert.match(fields.expiryBasisLive.textContent,/^Unavailable/);
desk.show('NIFTY',day,{},undefined,[rate]);
assert.match(fields.expiryBasisLive.textContent,/ATM parity midpoint/,'A later publication can supply the verified rate for a stored quote');
console.log('Expiry settlement verified across session regimes, listed and synthetic marks, and post-close receipts.');
