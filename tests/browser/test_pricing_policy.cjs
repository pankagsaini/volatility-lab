// Execute production browser pricing functions with deterministic quote/source fixtures.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname,'../../docs/index.html'),'utf8');
const now = Date.parse('2026-11-13T04:30:00Z');
class Clock extends Date {static now(){return now;}}
const web = vm.createContext({Date:Clock,console, B76_RISK_FREE_RATE:NaN,B76_INV_SQRT_2PI:1/Math.sqrt(2*Math.PI)});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8'),web);
for (const name of ['normPdf','normCdf','liveNumber','liveTimestamp','liveBookValid','computeBlack76ParityForward',
  'black76Greeks','black76Price','black76IvDec','relativeBookSpread',
  'selectOptionPricing','enrichItemWithBlack76','liveDeltaIv','currentPricingInputs']) {
  const a=html.indexOf('      function '+name+'('); assert(a>=0,name);
  vm.runInContext(html.slice(a,html.indexOf('\n      }',a)+8),web);
}
assert(!html.includes('bsmGreeks(') && !html.includes('bsmIvDec('));
const clone = x=>JSON.parse(JSON.stringify(x));
function item(spread=2) {
  const expiry='2026-11-17', stamp=new Date(now).toISOString();
  return {expiry,lotSize:65,atm:25000,spot:25000,dte:4,rate:.06,dividend:.0142,snapshotId:stamp,spotQuoteAt:stamp,
    brokerAtmIv:22,chain:[{k:25000,cBid:200-spread,cAsk:200+spread,pBid:200-spread,pAsk:200+spread,
      cBidQty:100,cAskQty:100,pBidQty:100,pAskQty:100,cQuoteAt:stamp,pQuoteAt:stamp,
      uCallIv:22,uPutIv:22}], futureBook:{expiry,fBid:25019,fAsk:25021,fBidQty:100,fAskQty:100,fQuoteAt:stamp}};
}
function weekly() {
  const x={...item(),kind:'Weekly',sessionDate:'2026-11-13',ivCapturedAt:now,tCal:4/365};
  const q='Upstox /v2/market-quote/quotes';
  Object.assign(x.chain[0],{cKey:'call',pKey:'put',cBookSource:q,pBookSource:q});
  x.chain.push({k:24950},{k:25050});
  return x;
}
for (const symbol of ['NIFTY','SENSEX']) {
  const week={...weekly(),symbol,dividend:null};
  Object.assign(week.chain[0],{cBid:216,cAsk:220});
  const expected=25000+18*Math.exp(.06*4/365);
  const decision=web.selectOptionPricing(week);
  assert.equal(decision.source,'synthetic_forward');
  assert(Math.abs(decision.forward-expected)<1e-9);
  week.futureBook.expiry='2026-11-24';
  week.dividend=.014;
  week.chain[0].pQuoteAt=new Date(now-6010).toISOString();
  assert.equal(web.selectOptionPricing(week).model,null);
  assert.equal(web.enrichItemWithBlack76(week).brokerAtmIv,22);
}
let r=item();
assert.equal(web.selectOptionPricing(r).source,'listed_future');
assert.equal(web.selectOptionPricing(r).forward,25020);
r.futureBook.expiry='2026-11-24';
assert.equal(web.selectOptionPricing(r).source,'synthetic_forward','Do not use a monthly future for a different weekly expiry');
assert.equal(web.selectOptionPricing(r).forward,25000);
for(const spread of [2.999,3,3.001,20]) {
  r=item(spread);delete r.futureBook;
  assert.equal(web.selectOptionPricing(r).model,'black76');
  assert.equal(web.selectOptionPricing(r).source,spread<3?'synthetic_forward':'cost_of_carry_forward','3% boundary: '+spread);
}
r=item(3.1);delete r.futureBook;
const carry=web.enrichItemWithBlack76(r);
assert.equal(carry.modelDecision.model,'black76');
assert.equal(carry.pricingModel,'Broker IV only');
assert.equal(carry.modelAtmIv,null);assert.equal(carry.b76AtmIv,null);
assert.match(carry.modelDecision.atmWarning,/Wide ATM spread 3.1%/);
for (const symbol of ['FINNIFTY','MIDCPNIFTY','NIFTY','BANKNIFTY','SENSEX']) {
  const wide={...item(),symbol,lotSize:65,strad:555};
  Object.assign(wide.chain[0],{pBid:306.65,pAsk:386.35});
  web.enrichItemWithBlack76(wide);
  assert.equal(wide.modelDecision.source,'listed_future');
  assert.equal(wide.modelDecision.atmWarning,'Wide ATM spread 23.0%');
  assert.equal(wide.modelAtmIv,null);assert.equal(wide.iv,22);assert(Number.isNaN(wide.strad));
}
const quality=item();
assert.match(web.selectOptionPricing(quality).atmWarning,/trades unconfirmed/);
Object.assign(quality.chain[0],{cTradeAt:now,pTradeAt:now,cLtp:201,pLtp:200});
assert.equal(web.selectOptionPricing(quality).atmWarning,'');
quality.chain[0].pTradeAt=now-120001;
assert.match(web.selectOptionPricing(quality).atmWarning,/trades unconfirmed/);
quality.chain[0].pQuoteAt=now-120001;
assert.equal(web.selectOptionPricing(quality).atmWarning,'ATM book unverified');
assert.equal(web.selectOptionPricing(item(3)).atmBookOK,false);
assert.equal(carry.modelForward,carry.spot*Math.exp((carry.rate-carry.dividend)*carry.dte/365));
assert(Number.isNaN(carry.fut) && Number.isNaN(carry.syn),'Carry is neither a listed future nor observed parity');
assert.equal(carry.brokerAtmIv,22);assert.equal(carry.chain[0].uCallIv,22,'Broker observation is immutable');
r=item();delete r.futureBook;r.chain[0].pQuoteAt=new Date(now-6000).toISOString();
assert.equal(web.selectOptionPricing(r).source,'cost_of_carry_forward','Desynchronized pair is not a forward');
r.chain[0].cBidQty=0;assert.equal(web.selectOptionPricing(r).source,'cost_of_carry_forward');
r=item();r.rate=null;assert.equal(web.selectOptionPricing(r).model,null,'No assumed rate');
r=item(3);delete r.futureBook;r.dividend=null;assert.equal(web.selectOptionPricing(r).model,null,'No assumed dividend');
r=item();r.futureBook.fQuoteAt=new Date(now-121000).toISOString();r.chain[0].pBid=201;
assert.equal(web.selectOptionPricing(r).model,null,'An expired matched future must not silently switch sources');
for (const change of [{fQuoteAt:null},{fAsk:25200},{fBidQty:64},{fAskQty:1},{lotSize:0}]) {
  const test=item(); Object.assign(test.futureBook,change);
  assert.equal(web.selectOptionPricing(test).model,null);
}
delete r.futureBook;
assert.equal(web.selectOptionPricing(r).model,'black76');
r.chain[0].pBid=203;assert.equal(web.selectOptionPricing(r).source,'cost_of_carry_forward','Crossed book cannot set parity');
r.spotQuoteAt=new Date(now-121000).toISOString();assert.equal(web.selectOptionPricing(r).model,null);
r=item();r.dte=0;assert.equal(web.selectOptionPricing(r).model,null);
r=item();r.dte=.01;web.enrichItemWithBlack76(r);assert(r.modelAtmIv>0,'Sub-day time is preserved');
r=item();delete r.futureBook;r.chain[0].cAsk=r.chain[0].cBid;
assert.equal(web.selectOptionPricing(r).source,'cost_of_carry_forward','A locked ATM call cannot supply parity');
for (const call of [true,false]) {
  const S=25000,K=25200,T=30/365,rate=.058,q=.0142,vol=.22,F=S*Math.exp((rate-q)*T);
  const g=web.black76Greeks(F,K,T,rate,vol,call);
  assert(Math.abs(web.black76IvDec(g.price,F,K,T,rate,call)-vol)<1e-6);
  const delta=(web.black76Price(F+.1,K,T,rate,vol,call)-web.black76Price(F-.1,K,T,rate,vol,call))/.2;
  assert(Math.abs(g.delta-delta)<1e-5,'Forward delta');
  const gamma=(web.black76Greeks(F+.1,K,T,rate,vol,call).delta-web.black76Greeks(F-.1,K,T,rate,vol,call).delta)/.2;
  assert(Math.abs(g.gamma-gamma)<1e-8,'Forward gamma');
}
// Re-rendering must retain an interpolated 25-delta skew for both option sides.
r=item();delete r.futureBook;
r.chain=Array.from({length:21},(_,i)=>{
  const k=24500+50*i,node={...r.chain[0],k};
  for(const [prefix,call] of [['c',true],['p',false]]) {
    const px=web.black76Price(25000,k,r.dte/365,r.rate,.20,call);
    node[prefix+'Bid']=px-.05;node[prefix+'Ask']=px+.05;
  }
  return node;
});
const solve = web.black76IvDec;
let solves = 0;
web.black76IvDec = (...args) => { solves++; return solve(...args); };
web.enrichItemWithBlack76(r);assert(Math.abs(r.rev25)<1e-5);assert(Math.abs(r.bfly25)<1e-5);
assert.equal(solves,42,'Each of the 21 paired strikes is priced once on arrival');
web.enrichItemWithBlack76(r,true);assert(Number.isFinite(r.rev25),'Re-render must not discard skew');
assert.equal(solves,42,'Repainting the same capture reuses its prices');
web.expiryClock = () => ({tCal:r.dte/365,tVol:r.dte/245,is0Dte:false});
web.enrichItemWithBlack76(r,true);
assert.equal(solves,84,'Applying a new exchange clock invalidates the prices');
web.enrichItemWithBlack76(item(),true);
assert.equal(solves,86,'A newly arrived row gets priced even with the same expiry clock');
const source={schema:1,rate:{source:'https://www.rbi.org.in/',sha256:'a'.repeat(64),yield_percent:100*Math.expm1(0.06*91/365)*365/91,checked_at:new Date(now).toISOString(),model_rate:.06},
  dividends:{NIFTY:{source:'https://www.niftyindices.com/Factsheet/ind_nifty50.pdf',sha256:'b'.repeat(64),yield_percent:1.42,checked_at:new Date(now).toISOString(),as_of:'2026-10-30',model_yield:.0142}}};
web.pricingInputs=clone(source);assert.equal(web.currentPricingInputs('NIFTY',now).rate,.06);
web.pricingInputs.rate.checked_at=new Date(now-8*86400000).toISOString();
assert(Number.isNaN(web.currentPricingInputs('NIFTY',now).rate));
web.pricingInputs=clone(source);delete web.pricingInputs.rate.sha256;
assert(Number.isNaN(web.currentPricingInputs('NIFTY',now).rate));
web.pricingInputs=clone(source);web.pricingInputs.dividends.NIFTY.as_of='2026-01-01';
assert(Number.isNaN(web.currentPricingInputs('NIFTY',now).dividend));
web.pricingInputs.dividends.NIFTY.as_of='2026-12-01';
assert(Number.isNaN(web.currentPricingInputs('NIFTY',now).dividend));
web.window=web;
web.IndexPilot={keys:{SENSEX:true,FINNIFTY:true,MIDCPNIFTY:true},research:{indices:{}}};
for (const [symbol,url] of Object.entries({
  SENSEX:'https://www.bseindices.com/Downloads/Factsheet/Factsheet_BSESENSEX_Oct2026.pdf',
  FINNIFTY:'https://www.niftyindices.com/Factsheet/ind_Nifty_Financial_Services.pdf',
  MIDCPNIFTY:'https://www.niftyindices.com/Factsheet/Factsheet_NiftyMidcapSelect.pdf'})) {
  web.pricingInputs=clone(source);
  const div={source:url,as_of:'2026-10-30',sha256:'b'.repeat(64),yield_percent:1,model_yield:.01,checked_at:new Date(now-100).toISOString()};
  web.IndexPilot.research.indices[symbol]={dividend:div};
  assert.equal(web.currentPricingInputs(symbol,now).dividend,.01);
  div.checked_at=new Date(now+100).toISOString();
  assert(Number.isNaN(web.currentPricingInputs(symbol,now).dividend));
  web.pricingInputs.rate.checked_at=new Date(now+100).toISOString();
  assert(Number.isNaN(web.currentPricingInputs(symbol,now).rate));
}
console.log('Pricing policy passed: exact expiry, spread boundary, freshness, sources, Black-76 forward Greeks and immutable broker IV.');

for (const symbol of ['NIFTY','BANKNIFTY','FINNIFTY','MIDCPNIFTY','SENSEX']) {
  const div = {...(web.IndexPilot.research.indices[symbol]?.dividend || source.dividends.NIFTY),
    checked_at:new Date(now-60000).toISOString()};
  if (symbol==='BANKNIFTY') div.source='https://www.niftyindices.com/Factsheet/ind_nifty_bank.pdf';
  const later = new Date(now+100).toISOString();
  web.pricingInputs={schema:1,rate:{...source.rate,checked_at:later},dividends:{[symbol]:{...div,checked_at:later}}};
  web.eod={rateObservations:[],dividendObservations:{}};
  const absent=web.currentPricingInputs(symbol,now);
  assert(Number.isNaN(absent.rate) && Number.isNaN(absent.dividend),symbol+' withholds later receipts');
  const earlier={...source.rate,checked_at:div.checked_at};
  web.eod.rateObservations.push(earlier,{...source.rate,model_rate:.16});
  web.eod.dividendObservations[symbol]=[div,{...div,checked_at:new Date(now).toISOString(),model_yield:.045}];
  const eligible=web.currentPricingInputs(symbol,now);
  assert.equal(eligible.rate,.06);
  assert.equal(eligible.dividend,div.model_yield);
}

// Pricing must never coerce an absent leg to zero or mix unsynchronized books.
for (const bad of [null,undefined,0,NaN,-1,Infinity]) {
  assert(Number.isNaN(web.computeBlack76ParityForward(25000,bad,200,4/365,.06)));
  assert(Number.isNaN(web.computeBlack76ParityForward(25000,200,bad,4/365,.06)));
}
for (const skew of [5000,5001,60000]) {
  const x={...weekly(),spotQuoteAt:now-skew};
  assert.equal(web.selectOptionPricing(x).source,skew<=5000?'synthetic_forward':'unavailable');
}
for (const change of [{cBidQty:1},{cBid:150,cAsk:250},{cQuoteAt:now-5001}]) {
  const x=weekly();
  x.chain[1]={...x.chain[0],k:24950,cKey:'call2',pKey:'put2',...change};
  web.enrichItemWithBlack76(x);
  assert.equal(x.chain[1].modelCallIv,null);
  assert.equal(x.chain[1].uCallIv,22);
  assert(x.modelAtmIv>0);
}
for (const mode of ['old','conflict','no source','clean','no monthly future']) {
  const x=weekly(), atm=x.chain[0];
  if (mode==='old') x.spotQuoteAt=atm.cQuoteAt=atm.pQuoteAt=now-90000;
  if (mode==='conflict') x.chain[1]={...atm,k:24950,cKey:'call2',pKey:'put2'};
  if (mode==='no source') delete atm.cBookSource;
  if (mode==='no monthly future') {x.kind='Monthly';delete x.futureBook;}
  web.enrichItemWithBlack76(x);
  assert.equal(x.iv,22);
  assert.equal(x.modelAtmIv>0,mode==='clean',mode);
  assert.equal(Number.isFinite(x.modelForward),mode==='clean',mode);
}
const duplicate=weekly();
duplicate.chain.push({...duplicate.chain[0]});
assert.equal(web.selectOptionPricing(duplicate).model,null);
const eodSource=fs.readFileSync(path.join(__dirname,'../../docs/scripts/eod-desk.js'),'utf8');
vm.runInContext(eodSource,web);
const desk=web.createEodDesk({clock:()=>({tCal:30/365}),black:web.black76Greeks,blackIv:web.black76IvDec});
const exp='2026-12-08', close={spot:25000,day:'2026-11-10',as_of:'2026-11-10T15:40:00+05:30',rate:.06,dividend:.01,
  contracts:{[exp]:{future:null,strikes:[[25000,210,1,190,1]]}}};
const setClose=()=>desk.setChains({schema:1,indices:{NIFTY:close}});
setClose();
assert.equal(desk.closingRow('NIFTY',{expiry:exp}).modelForward,null);
close.contracts['2026-12-29']={future:25100,strikes:[]};
setClose();
assert.equal(desk.closingRow('NIFTY',{expiry:exp}).forwardSource,'synthetic_forward');
