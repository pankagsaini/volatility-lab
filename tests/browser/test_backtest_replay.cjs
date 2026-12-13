const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const vm = require('node:vm');
const context = {module:{exports:{}}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../archive/backtest/backtest-replay.js'),'utf8'),context);
const engine = context.module.exports;
const rates = {opt_exch:0,opt_stt:0,ipft_opt:0,sebi:0,opt_stamp:0};
const point = (time, price, extras={}) => ({at:'2026-11-18T'+time+':00+05:30',spot:100,atm:100,
  chain:[[100,price,15,.5,1000,1,price,15,-.5,1000,1]],source:time,...extras});
const session = points => ({symbol:'NIFTY',date:'2026-11-18',expiry:'2026-11-24',lot:10,
  hvAsOf:'2026-11-17',hv10:12,hv30:13,previousClose:100,rates,points});
const config = {symbol:'NIFTY',structure:'S2',logic:'AND',criteria:[],lots:1,slip:0,priceMode:'marks',
  from:'',to:'',weekday:'ALL',start:'09:20',end:'09:30',exit:'15:15',
  stop:null,target:null,trail:null,hold:null,spotMove:null,ivMove:null};
const geometry = [[1,'CE',0,1],[1,'PE',0,1]];
const trade = (points, overrides={}) => engine.sessionTrade(session(points),'S2',geometry,{...config,...overrides});
// A fresh quote timestamp cannot make an old uptick a current trade.
const priced=(clock,px,age=0)=>{
  const p=point(clock,px), at=Date.parse(p.at);
  const event=[at-age,at,px-1,px+1,100,100];
  return {...p,quoteEvidence:{100:[event,event]}};
};
const verified={priceMode:undefined,end:'09:20',exit:'09:21'};
const inverted=priced('09:20',100);
inverted.quoteEvidence[100][0][1]-=133;
assert(trade([inverted,priced('09:21',105)],verified).incomplete);
assert(trade([point('09:20',100),point('09:21',105)],verified).incomplete);
assert(trade([priced('09:20',100,120001),priced('09:21',105)],verified).incomplete);
assert(trade([priced('09:20',100),priced('09:21',105,-1)],verified).open);
assert.equal(trade([priced('09:20',100,120000),priced('09:21',105)],verified).row.gross,100);
// A later capture alone cannot close a verified trade. Both original legs
// need a post-entry trade and time exits need the actual deadline as well.
const repeated=priced('09:21',100,60000);
assert(trade([priced('09:20',100),repeated],verified).open);
assert.equal(trade([priced('09:20',100),repeated],{...verified,priceMode:'marks'}).row.priceEvents,null);
const earlyLeg=priced('09:21',110);
earlyLeg.quoteEvidence[100][1]=[Date.parse(earlyLeg.at)-1];
assert(trade([priced('09:20',100),earlyLeg],verified).open);
const freshAfter=priced('09:22',95,59673);
const waited=trade([priced('09:20',100,1327),earlyLeg,freshAfter],verified).row;
assert.equal(waited.gross,-100);
assert.equal(waited.exitAt,'09:22:00');
assert.equal(waited.priceEvents[0].exit.ms,Date.parse(freshAfter.at)-59673);
assert(trade([priced('09:20',100),priced('09:21',90,60000)],{...verified,exit:'09:24',stop:50}).open);
assert(trade([priced('09:20',100),priced('09:25',120,1)],{...verified,exit:'09:30',hold:5}).open);
assert(trade([priced('09:20',100),priced('09:50',120,3000)],{...verified,exit:'09:50'}).open);
const secondMark=(time,price)=>{
  const p=priced(time.slice(0,5),price);
  p.at='2026-11-18T'+time+'+05:30';
  p.quoteEvidence[100]=[[Date.parse(p.at)],[Date.parse(p.at)]];
  return p;
};
const byHold={priceMode:'verified',start:'10:11',end:'10:11',hold:1};
const beforeHold=[secondMark('10:11:59',100),secondMark('10:12:05',125)];
assert(trade(beforeHold,byHold).open,'A minute change does not complete a 60-second hold');
assert.equal(trade([...beforeHold,secondMark('10:12:59',90)],byHold).row.exitAt,'10:12:59');
const receipt={expiry:'2026-11-24',priceTime:'bar end',instruments:['CE','PE'].map(kind=>({
  kind,strike:100,sha256:'f'.repeat(64),bars:[['09:20',105,1,40]]}))};
const entry=priced('09:20',100), close=point('09:21',105,{source:'Upstox 1-minute candle close'});
const recovered=(points,backfill)=>engine.sessionTrade({...session(points),backfill},'S2',geometry,{...config,...verified});
assert.equal(recovered([entry,close],receipt).row.net,5.6);
assert.equal(recovered([entry,close],receipt).row.priceEvents[1].exit.basis,'bar end');
assert.equal(recovered([entry,close],receipt).row.source,'upstox_snapshot_and_minute_close');
const firstBar=point('09:20',100,{source:close.source});
const bothBars={...receipt,instruments:receipt.instruments.map(i=>({...i,bars:[['09:19',100,1,40],...i.bars]}))};
assert.equal(recovered([firstBar,priced('09:21',105)],bothBars).row.source,'upstox_snapshot_and_minute_close');
assert.equal(recovered([firstBar,close],bothBars).row.source,'upstox_minute_close');
assert(recovered([entry,{...close,at:point('09:22',105).at}],receipt).open);
assert(recovered([entry,close],undefined).open);
const pairedDhan={...session([point('09:20',100,{source:'Dhan.zip'}),point('09:21',105,{source:'Dhan.zip'})]),
  source:'Dhan traded minute close'};
assert.equal(engine.sessionTrade(pairedDhan,'S2',geometry,{...config,...verified}).row.gross,100);
let out = trade([point('09:20',100),point('09:21',80),point('09:22',140),point('15:15',150)],{stop:100,target:100});
assert.equal(out.row.exitAt,'09:21:00');
assert.equal(out.row.exitReason,'Stop loss');
assert.equal(out.row.net,-494.4,'Observed overshoot, not a fictional fill at the stop threshold');
assert.equal(out.row.gross,-400);
assert.equal(out.row.stops[0].threshold,-100);
assert.equal(out.row.stops[0].observed,-494.4);
assert.equal(out.row.stops[0].triggerBasis,'Historical mark');
assert.equal(out.row.stops[0].nextBook,null);
assert.equal(out.row.stops[0].nextClose,null,'A later LTP capture cannot stand in for a completed traded bar');
assert.equal(out.row.hvAsOf,'2026-11-17');
out = trade([point('09:20',100),point('09:21',120),point('09:22',110)],{trail:100});
assert.equal(out.row.exitReason,'Trailing stop');
assert.equal(out.row.exitAt,'09:22:00');
out = trade([point('09:20',100),point('09:21',120,{atm:150,chain:[[100,120,15,.5,1000,1,120,15,-.5,1000,1],[150,1,15,.5,1000,1,1,15,-.5,1000,1]]})],{target:100});
assert.equal(out.row.gross,400,'A moving ATM must not change the entered contracts');
assert.match(out.row.legs,/100CE/);
out = trade([point('09:20',100),point('09:21',120,{chain:[]}),point('09:24',125)],{target:100});
assert(out.open,'A target cannot be resolved across a missing contract price');
out = trade([point('09:20',100),point('09:21',120,{chain:[]}),point('09:24',125)],{exit:'09:24'});
assert.equal(out.row.exitAt,'09:24:00');
assert.equal(out.row.maxGap,4);
assert.equal(out.row.pathTotal,2);
assert.equal(out.row.pathN,1);
assert(trade([point('09:20',100),point('15:21',120)]).open,'Late captures cannot manufacture a time exit');
assert(trade([point('09:20',100),point('15:14',120)]).open,'Do not close before the requested deadline');
assert.equal(trade([point('09:20',100),point('15:17',120)]).row.exitReason,'Time exit');
assert.equal(trade([point('09:20',100),point('09:25',101)],{hold:5}).row.exitReason,'Maximum holding time');
const precise=(time,price)=>({...point('09:20',price),at:'2026-11-18T'+time+'+05:30'});
out=trade([precise('09:20:01.900',100),precise('09:21:01.100',95),precise('09:21:01.950',101)],{hold:1});
assert.equal(out.row.gross,20,'A holding period uses the observed fractional seconds');
assert.equal(trade([point('09:20',100),point('09:21',101,{spot:102})],{spotMove:1}).row.exitReason,'Spot move');
const candle='Upstox 1-minute candle close';
const optionOnly={spot:null,atm:null,source:candle};
out=trade([point('09:20',100),point('09:21',105,optionOnly),point('15:15',110,optionOnly)],{spotMove:1});
assert(out.open,'A missing spot makes a requested spot exit unknown');
out=trade([point('09:20',100),point('09:21',105,optionOnly),point('15:15',110,optionOnly)]);
assert.equal(out.row.exitReason,'Time exit');
assert.equal(out.row.source,'upstox_snapshot_and_minute_close');
assert(trade([point('09:20',100,optionOnly),point('15:15',110)]).incomplete);
assert(trade([point('09:20',100),point('09:23',110)],{target:50}).open);
assert.equal(trade([point('09:20',100),point('09:21',101,{chain:[[100,101,18,.5,1000,1,101,18,-.5,1000,1]]})],{ivMove:2}).row.exitReason,'ATM IV change');
out = trade([point('09:20',100),point('09:21',120),point('15:15',140)],{end:'09:21',criteria:[{key:'spotChange',min:1,max:null}]});
assert.equal(out.skip,'No qualifying entry','Future profits do not qualify an entry');
assert(!out.incomplete);
assert(trade([point('09:21',100),point('15:15',110)]).incomplete,'A later entry cannot replace a missing opening minute');
assert(trade([point('09:20',100),point('15:15',110)],{criteria:[{key:'spotChange',min:1,max:null}]}).incomplete,
  'An unobserved minute at the end of the entry window may have qualified');
const missingIv=point('09:20',100,{chain:[[100,100,null,null,null,null,100,null,null,null,null]]});
const filters=[{key:'iv',min:1,max:null},{key:'spotChange',min:1,max:null}];
const checkEntry=logic=>trade([missingIv,point('15:15',110)],{end:'09:20',criteria:filters,logic});
assert.equal(checkEntry('AND').incomplete,undefined,'A failed AND condition settles the decision');
assert.equal(checkEntry('OR').incomplete,true,'An unknown OR condition can qualify');
out=trade([point('09:20',100),point('09:21',105,optionOnly)],{exit:'09:21',spotMove:1});
assert.equal(out.row.exitReason,'Time exit','A known exit at the same observation settles the trade');
assert.equal(out.row.lotSize,10);
assert.throws(()=>engine.sessionTrade({...session([]),rates:{}},'S2',geometry,config),/fee schedule/);
assert.equal(trade([point('09:20',100),point('15:15',120)],{lots:2}).row.cost,94.4,'Brokerage is per leg order, not per lot');
assert.equal(trade([point('09:20',100),point('15:15',120)],{slip:1}).row.cost,96.4);
assert.match(trade([point('09:20',100),point('15:15',120)],{slip:1}).row.legs,/fills 100\.05→119\.95/);
const lowPremium=(side,entryPrice,exitPrice,opts={})=>engine.sessionTrade(
  session([point('09:20',entryPrice),point('09:21',exitPrice),point('09:22',1)]),
  'CUSTOM',[[side,'CE',0,1,'offset',opts.legStop ?? null]],{...config,end:'09:20',exit:'09:21',slip:10,...opts});
for (const px of [.45,.5]) {
  assert(lowPremium(-1,px,1).incomplete,'No short entry at a zero or negative simulated price');
  assert(lowPremium(1,1,px).open,'A better later price cannot replace the impossible scheduled sale');
  assert(lowPremium(1,1,px,{exit:'09:22',legStop:25}).open,'A stopped long leg cannot be sold at zero');
  assert(lowPremium(1,1,px,{exit:'09:22',stop:500}).open,'A conditional exit needs a valid mark');
}
assert.match(lowPremium(-1,.55,1).row.legs,/fills 0\.05→1\.50/);
assert.equal(lowPremium(1,1,.45,{exit:'09:22'}).row.exitAt,'09:22:00','Unused intermediate marks need no sale');
const percentSlip={slipUnit:'percent',slip:0.5};
const slippedLong=trade([point('09:20',100),point('15:15',120)],percentSlip).row;
assert.equal(slippedLong.gross,400);
assert.equal(slippedLong.cost,116.4,'Each of 20 units pays ₹0.50 at entry and ₹0.60 at exit plus order charges');
assert.equal(slippedLong.net,283.6);
assert.equal(slippedLong.slipPercent,0.5);
assert.equal(slippedLong.slipTicks,undefined);
assert.match(slippedLong.legs,/fills 100\.50→119\.40/);
assert.equal(trade([point('09:20',100),point('15:15',120)],{slip:1,slipUnit:'ticks'}).row.slipTicks,1);
assert.throws(()=>engine.validate({...config,slipUnit:'unknown'}),/slippage unit/);
for(const slip of [-1,100,Infinity,NaN]) assert.throws(()=>engine.validate({...config,...percentSlip,slip}),/Slippage/);
assert.throws(()=>engine.validate({...config,start:'09:99'}),/valid entry/);
assert.throws(()=>engine.validate({...config,stop:-1}),/positive/);
assert.throws(()=>engine.sessionTrade({...session([]),hvAsOf:'2026-11-18'},'S2',geometry,config),/precede/);
const manifest={geometry:{NIFTY:{S2:geometry}}};
// The entry chain, including the option side, determines the contracts held through exit.
const optionRow=(strike,call,put,callDelta,putDelta)=>[strike,call,15,callDelta,10,1,put,15,putDelta,10,1];
// Execute the same dated pricing inputs, clock and model the desk uses.
const html=fs.readFileSync(path.join(__dirname,'../../docs/index.html'),'utf8');
context.B76_INV_SQRT_2PI=1/Math.sqrt(2*Math.PI);
for (const name of ['normPdf','normCdf','black76Greeks','black76Price']) {
  const start=html.indexOf('      function '+name+'(');
  vm.runInNewContext(html.slice(start,html.indexOf('\n      }',start)+8),context);
}
function expiring(exit,expiry='2026-12-08',day=expiry) {
  const points=['15:27',exit].map(t=>({...point(t,100),at:day+'T'+t+':00+05:30'}));
  const contract={...session(points),date:day,expiry};
  return engine.sessionTrade(contract,'S2',geometry,{...config,start:'15:27',end:'15:27',exit:'15:28'});
}
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/trading-sessions.js'),'utf8'),context);
assert(expiring('15:29','2099-12-08').incomplete,'An unknown expiry clock must fail closed');
assert.equal(expiring('15:29').row.exitAt,'15:29:00','Grace remains available before expiry');
assert(expiring('15:30').open,'The contract cutoff is exclusive for native observations');
assert(expiring('15:33').open,'Grace cannot extend past expiry');
assert(expiring('15:29','2026-12-08','2026-12-09').incomplete);
assert.equal(expiring('15:33','2026-12-01').row.exitAt,'15:33:00','Original CAS cutoff permits this observation');
const stamp='2026-11-13T06:34:25Z';
const receiptAtEntry={rate:{source:'https://www.rbi.org.in/',sha256:'a'.repeat(64),yield_percent:5.8681,model_rate:Math.log1p(.058681*91/365)*365/91,checked_at:stamp},
  dividends:{NIFTY:{source:'https://www.niftyindices.com/Factsheet/ind_nifty50.pdf',sha256:'b'.repeat(64),
    yield_percent:1.42,model_yield:.0142,checked_at:stamp,as_of:'2026-10-30'}}};
const stressSession={...session([point('09:20',100),point('09:21',100)]),expiry:'2026-11-23'};
const stressGeometry=[[-1,'CE',0,2],[1,'PE',0,1]];
const settings={...config,equity:1e4,lots:2,exit:'09:21',end:'09:20'};
const riskFor=(record=stressSession,receipts=[receiptAtEntry])=>engine.sessionTrade(record,'S2',stressGeometry,settings,receipts).row.risk;
const risk=riskFor();
assert.equal(risk.shortCall,4000);
assert.equal(risk.shortPut,0);
assert.equal(risk.signedDelta,-3000);
assert.equal(risk.equity,1e4);
assert.equal(risk.scenarios.length,15);
assert.equal(risk.scenarios.find(s=>s.spotPct===0 && s.ivPp===0).pnl,0);
assert(risk.scenarios.find(s=>s.spotPct===10 && s.ivPp===20).pnl < -300,'Full revaluation captures losses beyond the linear delta on this short-gamma basket');
assert(risk.scenarios.find(s=>s.spotPct===-10 && s.ivPp===20).pnl > 0);
const noGreek={...stressSession,points:[{...stressSession.points[0],chain:[[100,100,null,null,1000,1,100,10,-.5,1000,1]]},stressSession.points[1]]};
assert.equal(riskFor(noGreek).signedDelta,null);
assert.equal(riskFor(noGreek).shortCall,4000);
assert.equal(riskFor(noGreek).scenarios.length,0);
const ahead={...receiptAtEntry,rate:{...receiptAtEntry.rate,checked_at:'2026-11-18T09:20:01+05:30'}};
assert.equal(riskFor(stressSession,[ahead]).scenarios.length,0,'Reject a future receipt, even on the same day');
assert.equal(riskFor(stressSession,[]).scenarios.length,0);
const badRate={...receiptAtEntry,rate:{...receiptAtEntry.rate,model_rate:.058681}};
assert.equal(riskFor(stressSession,[badRate]).scenarios.length,0,'Reject a rate that disagrees with the raw RBI yield');
const badDividend={...receiptAtEntry,dividends:{NIFTY:{...receiptAtEntry.dividends.NIFTY,yield_percent:1.32}}};
assert.equal(riskFor(stressSession,[badDividend]).scenarios.length,0,'Reject a dividend receipt with a different yield');
assert.throws(()=>engine.validate({...config,equity:0}),/equity/);
// Independent premium stops settle each original contract exactly once. Realized
// legs contribute to the strategy total even after their quotes disappear.
const stopPoint=(time,call,put)=>point(time,0,{chain:[optionRow(100,call,put,.5,-.5)]});
const shortCall=[-1,'CE',0,1,'offset',25], shortPut=[-1,'PE',0,1,'offset'];
const triggerPoint=priced('09:21',130), tooSmall=priced('09:22',150), later=priced('09:23',160);
tooSmall.quoteEvidence[100][0]=[Date.parse(tooSmall.at),Date.parse(tooSmall.at),140,151,99,19];
const bookStop=engine.sessionTrade(session([priced('09:20',100),triggerPoint,tooSmall,later]),'CUSTOM',[shortCall],{...config,lots:2,priceMode:'verified'}).row.stops[0];
const separate=engine.sessionTrade(session([priced('09:20',100),triggerPoint,tooSmall]),'CUSTOM',[shortCall,shortPut],
  {...config,priceMode:'verified',end:'09:20',exit:'09:22'}).row;
assert.equal(separate.priceEvents[0].exit.ms,Date.parse(triggerPoint.at));
assert.equal(separate.priceEvents[1].exit.ms,Date.parse(tooSmall.at));
assert.equal(bookStop.threshold,125);
assert.equal(bookStop.observed,130);
assert.equal(bookStop.nextBook.at,later.at);
assert.equal(bookStop.nextBook.prices[0],161);
assert.equal(bookStop.nextBook.change,-620,'Cover the short at the displayed ask for all 20 units');
assert.equal(bookStop.nextClose,null);
const candleOnly={...session([priced('09:20',100),triggerPoint,later].map(p=>({...p,source:'Dhan.zip'}))),source:'Dhan traded minute close'};
const candleStop=engine.sessionTrade(candleOnly,'CUSTOM',[shortCall],config).row.stops[0];
assert.equal(candleStop.nextClose.at,later.at);
assert.equal(candleStop.nextBook,null,'A minute candle cannot establish an exit book, even if a quote field is attached');
const nextClose=point('09:24',180,{source:'Upstox 1-minute candle close'});
const closeReceipt={...receipt,instruments:[{kind:'CE',strike:100,sha256:'a'.repeat(64),bars:[['09:23',180,1]]}]};
const gapStop=engine.sessionTrade({...session([priced('09:20',100),triggerPoint,nextClose]),backfill:closeReceipt},'CUSTOM',[shortCall],config).row.stops[0];
assert.equal(gapStop.nextClose.at,nextClose.at);
assert.equal(gapStop.nextClose.change,-500);
assert.equal(gapStop.nextBook,null);
const stopped=(legs,points,exits={})=>engine.replay([session(points)],manifest,
  {...config,structure:'CUSTOM',legs,end:'09:20',exit:'09:22',...exits});
const staggered=[stopPoint('09:20',100,100),stopPoint('09:21',130,null),stopPoint('09:22',null,66)];
const partial=stopped([shortCall,shortPut],staggered,{lots:2,slip:1}).rows[0];
const percentageStopped=stopped([shortCall,shortPut],staggered,percentSlip).rows[0];
assert.equal(percentageStopped.net,-74.2,'The call settles once at 130.65 and the put at 66.33 after two 99.50 entries');
assert.match(percentageStopped.legs,/fills 99\.50→130\.65/);
assert.match(percentageStopped.legs,/fills 99\.50→66\.33/);
assert.equal(stopped([shortCall],[staggered[0],stopPoint('09:21',124.4,100)],percentSlip).rows[0].exitAt,
  '09:21:00','A 25% short stop uses the 99.50 fill as its basis');
assert.equal(partial.gross,80);
assert.equal(partial.cost,98.4);
assert.equal(partial.net,-18.4);
assert.match(partial.legs,/100CE \(fills 99.95→130.05 at 09:21:00 IST, 25% leg stop\)/);
assert.match(partial.legs,/100PE \(fills 99.95→66.05 at 09:22:00 IST, Time exit\)/);
assert.equal(partial.exitReason,'Leg premium stop + Time exit');
assert(stopped([shortCall,shortPut],[staggered[0],staggered[2]]).skips[0].unclosed,
  'A missing minute can conceal the stop');
assert(stopped([shortCall,shortPut],[staggered[0],stopPoint('09:21',null,130),staggered[2]]).skips[0].unclosed,
  'A missing price on a monitored leg can conceal the stop');
const stopBoth=stopped([shortCall,[...shortPut,25]],[staggered[0],stopPoint('09:21',125,140)]);
assert.equal(stopBoth.rows[0].exitAt,'09:21:00');
assert.equal(stopBoth.rows[0].gross,-650,'A gap beyond the threshold fills at the observed price');
assert.equal(stopBoth.rows[0].exitReason,'All legs stopped');
const combined=stopped([shortCall,[...shortPut,25]],[staggered[0],stopPoint('09:21',125,140),priced('09:22',150)],{stop:500}).rows[0];
assert.equal(combined.stops.length,3,'Keep both leg stops and the simultaneous strategy stop');
const basketStop=combined.stops.find(s=>s.rule==='Stop loss');
assert.equal(basketStop.contracts.length,2);
assert.equal(basketStop.nextBook.change,-370,'Both stopped legs appear in the strategy comparison');
const slipTrigger=stopped([shortCall],[stopPoint('09:20',100,100),stopPoint('09:21',124.95,100)],{slip:1});
assert.equal(slipTrigger.rows[0].exitAt,'09:21:00','The short stop uses the slipped entry fill as its basis');
assert(stopped([shortCall],[priced('09:20',100),priced('09:21',135,120001)],
  {priceMode:'verified'}).skips[0].unclosed,'An older trade cannot trigger a verified premium stop');
const longWing=[1,'PE',0,1,'offset',25];
const hedge=stopped([shortCall,longWing],[staggered[0],stopPoint('09:21',105,75),stopPoint('09:22',26,null)],
  {target:200,exit:'09:24'}).rows[0];
assert.equal(hedge.gross,490);
assert.equal(hedge.net,395.6);
assert.match(hedge.legs,/100PE \(fills 100.00→75.00 at 09:21:00 IST, 25% leg stop\)/);
assert.match(hedge.legs,/100CE \(fills 100.00→26.00 at 09:22:00 IST, Profit target\)/);
assert.equal(hedge.exitReason,'Leg premium stop + Profit target');
const noStops=[shortCall.slice(0,5),shortPut];
const common=[staggered[0],stopPoint('09:21',130,95),stopPoint('09:22',40,80)];
assert.deepEqual(stopped(noStops,common),stopped(noStops.map(l=>[...l,null]),common));
assert.equal(stopped(noStops,common).rows[0].gross,800);
assert.throws(()=>stopped([[1,'PE',0,1,'offset',100]],common),/below 100/);
assert.throws(()=>stopped([[-1,'CE',0,1,'offset',0]],common),/positive leg stop/);
const openingChain=[optionRow(90,130,80,.7,-.3),optionRow(100,100,100,.5,-.5),optionRow(110,80,120,.3,-.7)];
const closingChain=[optionRow(90,130,95,.9,-.1),optionRow(100,108,95,.7,-.3),optionRow(110,100,100,.5,-.5)];
const rulePoints=[point('09:20',0,{chain:openingChain}),point('09:21',0,{atm:110,chain:closingChain})];
function custom(legs,overrides={},points=rulePoints) {
  return engine.replay([session(points)],manifest,{...config,structure:'CUSTOM',legs,end:'09:20',exit:'09:21',...overrides});
}
// The nearest recorded premium and delta can belong to an old trade. Rank the eligible observations.
const rankedPoints=rulePoints.map(p=>({...p,quoteEvidence:Object.fromEntries(p.chain.map(row=>{
  const timestamp=Date.parse(p.at)-(row[0]===100?120001:0);
  return [row[0],[[timestamp],[timestamp]]];
}))}));
for (const [mode,target] of [['premium',100],['delta',.49]]) {
  const legs=[[1,'CE',target,1,mode]];
  assert.match(custom(legs,{},rankedPoints).rows[0].legs,/100CE/);
  assert.match(custom(legs,{priceMode:'verified'},rankedPoints).rows[0].legs,/110CE/);
}
for (const [mode,value] of [['fixed',110],['premium',82],['delta',.31]]) {
  const result=custom([[1,'CE',value,1,mode]]);
  assert.match(result.rows[0].legs,/110CE/);
  assert.equal(result.rows[0].gross,200);
}
assert.match(custom([[1,'PE',.3,1,'delta']]).rows[0].legs,/90PE/);
assert.equal(custom([[1,'PE',.31,1,'delta']]).rows[0].strikeSelection,'90PE delta 0.31 → 0.3');
assert.match(custom([[1,'CE',.4,1,'delta']]).rows[0].legs,/100CE/,'Ties favor the nearer ATM strike');
for (const [mode,value] of [['premium',150],['delta',.1]]) {
  assert.match(custom([[1,'CE',value,1,mode]]).skips[0].reason,/does not cover/);
}
assert(custom([[1,'CE',.3,1,'delta']],{},[point('09:20',100,{chain:[optionRow(100,100,100,null,null)]})]).skips[0].incomplete);
assert.match(custom([[1,'CE',110,1,'fixed'],[-1,'CE',.3,1,'delta']]).skips[0].reason,/same option/);
assert.throws(()=>custom([[1,'PE',1.2,1,'delta']]),/strike rule/);
const oneCall=[[1,'CE',0,1]];
const exitPrices=[point('09:20',100),point('09:21',110),point('09:22',140),point('09:23',90)];
const pct={exit:'09:23',exitUnit:'premiumPercent',target:10};
assert.equal(custom(oneCall,pct,exitPrices).rows[0].exitAt,'09:22:00','₹100 gross is below the 10% net target after fees');
assert.equal(custom(oneCall,pct,exitPrices).rows[0].entryPremiumBasis,1000);
const spreadPoint=(time,long,short)=>point(time,long,{chain:[
  optionRow(100,long,60,.5,-.5),optionRow(105,short,65,.4,-.6)]});
const debitSpread=[spreadPoint('09:20',100,99),spreadPoint('09:21',104.5,99),spreadPoint('09:22',99,99)];
const twoCalls=[[1,'CE',100,1,'fixed'],[-1,'CE',105,1,'fixed']];
const slipped=engine.sessionTrade({...session(debitSpread),lot:50},'CUSTOM',twoCalls,
  {...config,slip:10,exitUnit:'premiumPercent',target:50,exit:'09:22'});
assert.equal(slipped.row.entryPremiumBasis,100,'₹100.50 paid and ₹98.50 received for 50 units');
assert.equal(slipped.row.exitAt,'09:22:00');
assert.equal(slipped.row.exitReason,'Time exit');
assert.equal(slipped.row.net,-244.4);
const smallDebit=[point('09:20',2.8),point('09:21',5.3),point('09:22',1.8)];
function smallExit(prices,rules) {
  return engine.sessionTrade({...session(prices),lot:20},'CUSTOM',oneCall,
    {...config,exitUnit:'premiumPercent',exit:'09:23',...rules}).row;
}
assert.equal(smallExit(smallDebit,{target:5}).net,2.8,'A ₹2.80 net gain exactly meets 5% of ₹56');
assert.equal(smallExit(smallDebit,{target:5.001,stop:5}).exitAt,'09:22:00','A threshold just above ₹2.80 requires another paisa');
assert.equal(smallExit([point('09:20',2.8),point('09:21',5.02)],{stop:5}).exitReason,'Stop loss');
assert.equal(smallExit([...smallDebit.slice(0,2),point('09:22',5.16)],{trail:5}).exitReason,'Trailing stop');
assert.equal(custom(oneCall,{...pct,exitUnit:'cash'},exitPrices).rows[0].exitAt,'09:21:00');
assert.equal(custom([[-1,'CE',0,2]],{...pct,lots:2,stop:8},exitPrices).rows[0].exitReason,'Stop loss');
assert.equal(custom(oneCall,{...pct,target:null,trail:10},exitPrices).rows[0].exitAt,'09:23:00');
assert.match(custom([[1,'CE',0,1],[-1,'PE',0,1]],pct,exitPrices).skips[0].reason,/zero/);
assert.equal(custom(oneCall,{...pct,target:null},exitPrices).rows[0].exitReason,'Time exit');
const stats=engine.performance([-50,200,-70,-30,40].map(net=>({net})));
assert.equal(stats.drawdown,100); assert.equal(stats.average,18); assert.equal(stats.profitFactor,1.6);
assert.equal(engine.performance([{net:-25}]).drawdown,25);
assert.equal(engine.performance([{net:10},{net:0}]).profitFactor,null);
assert.equal(engine.performance([]).average,null);

// Period tables include verified no-entry days and withhold only groups with an unknown outcome.
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/backtest-workspace.js'),'utf8'),context);
{
  assert.match(context.recordedPriceTimes(waited),/100CE trade 09:19:58.673 → trade 09:21:00.327/);
  assert.match(context.recordedPriceTimes(recovered([entry,close],receipt).row),/bar end 09:21:00.000/);
  const coverage={nativeMinutes:3,expectedMinutes:5,bookMinutes:3,candleOnlyMinutes:1,unresolvedMinutes:1,
    nativePoints:4,atmTradePairs:1,atmBookPairs:3,atmTradePairsAt0922:0,missingNativeRanges:['10:10','12:05']};
  const item={expiry:'2026-11-24',coverageByExpiry:{'2026-11-24':coverage,
    '2026-12-01':{...coverage,atmTradePairs:0,atmBookPairs:1}}};
  const description=context.recordedCoverageSummary([item],'');
  assert.match(description,/Expiry 2026-11-24.*3\/5 minutes captured/);
  assert.match(description,/any strike.*1 candle-only.*1 unresolved/);
  assert.match(description,/Moving ATM.*1\/4 snapshots.*3\/4 with synchronized/);
  assert.match(description,/10:10.*12:05.*selected strikes and times/);
  const alternate=context.recordedCoverageSummary([item,item,{}],'2026-12-01');
  assert.match(alternate,/Expiry 2026-12-01.*2 of 3.*0\/8 snapshots.*2\/8 with synchronized/);
  assert.doesNotMatch(context.recordedCoverageSummary([{coverage}],'2026-11-24'),/Moving ATM|Expiry 2026-11-24/);
  assert.match(context.recordedCoverageSummary([{coverage}],''),/Moving ATM.*09:22 IST · 0\/1 recording/);
  assert.equal(context.recordedCoverageSummary([{}],''),'');
  const partial={rows:[{date:'2026-11-18',net:5}],skips:[{date:'2026-11-08',outside:true},
    {date:'2026-11-16',incomplete:true,unclosed:true},{date:'2026-11-17',incomplete:true},{date:'2026-11-19'}]};
  assert.deepEqual({...context.recordedSelectionCounts(partial)},
    {eligible:4,closed:1,entered:2,outside:1,noEntry:1,unclosed:1,incomplete:2});
  assert.equal(context.recordedPeriodStats(partial,'month')[0].noEntry,1);
}
const periodResult = {
  rows: [{date:'2026-10-02', net:-12.34}, {date:'2026-10-09', net:42.99}, {date:'2026-11-06', net:100}],
  skips: [{date:'2026-11-02', incomplete:true}, {date:'2026-11-08', incomplete:false}, {date:'2026-12-04', incomplete:false}]
};
const [october, november, december] = context.recordedPeriodStats(periodResult,'month');
assert.equal(october.net,30.65);
assert.equal(october.closed,2);
assert.equal(october.winRate,50);
assert.equal(october.worst,-12.34);
assert.equal(november.incomplete,1);
assert.equal(november.closed,1);
assert.equal(november.noEntry,1);
assert.equal(november.net,100);
assert.equal(november.winRate,100);
assert.equal(november.worst,100);
assert.equal(december.closed,0);
assert.equal(december.noEntry,1);
assert.equal(december.net,0);
assert.equal(december.winRate,null);
assert.equal(december.worst,null);
const [monday, friday, sunday] = context.recordedPeriodStats(periodResult,'weekday');
assert.equal(monday.incomplete,1);
assert.equal(monday.net,null);
assert.equal(friday.net,130.65);
assert.equal(friday.closed,3);
assert.equal(friday.noEntry,1);
assert.equal(friday.winRate,200/3);
assert.equal(sunday.noEntry,1);
assert.equal(sunday.net,0);
assert.equal(context.recordedPeriodStats({rows:[],skips:[]},'month').length,0);
assert.equal(engine.replay([session([point('09:20',100),point('15:15',120)])],manifest,{...config,weekday:'1'}).rows.length,0);

// Audit every published file and exercise all real sessions with the supported structures.
const root=path.resolve(__dirname,'../..'), folder=path.join(root,'archive/backtest/replay');
const published=JSON.parse(fs.readFileSync(path.join(folder,'manifest.json')));
const sessions=published.sessions.map(item=>{
  const raw=fs.readFileSync(path.join(folder,item.file));
  assert.equal(crypto.createHash('sha256').update(raw).digest('hex'),item.sha256);
  const s=JSON.parse(raw);
  assert.equal(s.symbol,item.symbol);assert.equal(s.date,item.date);assert.equal(s.points.length,item.points);
  assert.equal(item.first,s.points[0].at);assert.equal(item.last,s.points.at(-1).at);
  assert(s.expiry>=s.date && Number.isSafeInteger(s.lot) && s.lot>0);
  assert(s.points.every((p,i)=>p.at.endsWith('+05:30') && (!i || Date.parse(s.points[i-1].at)<Date.parse(p.at))));
  if (s.symbol==='SENSEX') assert(s.rates.opt_exch===.000325 && s.rates.ipft_opt===0);
  assert(!s.hvAsOf||s.hvAsOf<s.date);
  assert.equal(new Set(s.points.map(p=>p.at)).size,s.points.length);
  for(const p of s.points) assert(p.at.startsWith(s.date) &&
    ((s.backfill && p.source===candle) || p.source.endsWith(s.source==='Dhan traded minute close'?'.zip':'.json.gz')));
  if (s.backfill) {
    const prices=new Map();
    assert.equal(s.backfill.expiry,s.expiry);
    for(const instrument of s.backfill.instruments) {
      assert.match(instrument.sha256,/^[a-f0-9]{64}$/);
      for(const [time,close,volume,oi] of instrument.bars) {
        const end=Date.parse(s.date+'T'+time+':00+05:30')+60000;
        assert(close>0 && (instrument.kind==='index' || volume>0));
        const key=[end,instrument.strike,instrument.kind].join('|');
        assert(!prices.has(key));
        prices.set(key,[close,oi]);
      }
    }
    assert.equal(item.capturePoints+item.candlePoints,s.points.length);
    assert.equal(item.lastSnapshot,s.points[item.capturePoints-1].at);
    assert.equal(item.last,s.points.at(-1).at);
    for(const p of s.points.slice(item.capturePoints)) {
      assert.equal(p.source,candle);
      const end=Date.parse(p.at);
      assert(end>Date.parse(item.lastSnapshot) && p.chain.length>0);
      const cash=end+'||index';
      assert.equal(p.spot,prices.get(cash)?.[0]??null);
      if (p.spot===null) assert.equal(p.atm,null);
      prices.delete(cash);
      for (const cell of p.chain) for (const [side,col] of [['CE',1],['PE',6]]) {
        const key=[end,cell[0],side].join('|');
        const [price,oi]=prices.get(key) || [null,null];
        assert.deepEqual(cell.slice(col,col+5),[price,null,null,oi,null]);
        prices.delete(key);
      }
    }
    assert.equal(prices.size,0);
  }
  if (s.source==='Dhan traded minute close') {
    assert(s.lotAsOf<s.date && s.lotSourceSha256.length===64 && s.lot>0);
    assert(s.points.every(p=>p.chain.length===1 && p.chain[0][0]===p.atm));
  }
  return s;
});
const pennyTrade=slip=>engine.replay(sessions,published,{...config,structure:'CUSTOM',
  from:'2026-12-04',to:'2026-12-04',start:'09:22',end:'09:22',legs:[[-1,'CE',28700,1,'fixed']],slip});
assert.match(pennyTrade(8).rows[0].legs,/fills 0\.05→0\.85/);
assert.match(pennyTrade(10).skips[0].reason,/no positive sale price at entry/);
for(const symbol of ['NIFTY','BANKNIFTY']) {
  const result=engine.replay(sessions,published,{...config,symbol,structure:'ANY'});
  assert(result.rows.length>25,'Real capture paths produce usable trades');
  assert.deepEqual([...new Set([...result.rows,...result.skips].map(row=>row.strat))].sort(),['S1','S2']);
  assert.equal(result.rows.length+result.skips.length,published.sessions.filter(s=>s.symbol===symbol).length*2);
  for (const structure of ['S3','S4','S5','S6'])
    assert.throws(()=>engine.replay(sessions,published,{...config,symbol,structure}),/Unsupported backtest structure/);
  assert(result.rows.every(r=>r.entryAt<r.exitAt&&Number.isFinite(r.net)&&r.capital>0));
}
const {rows:archive, meta:btMeta}=JSON.parse(fs.readFileSync(path.join(root,'archive/backtest/ledger.json'),'utf8'));
assert(archive.length >= 2*4*15,'Archive covers both indices and the supported structures');
assert.equal(archive.length,btMeta.counts.structures,'Metadata accounts for every structure');
assert.equal(new Set(archive.map(r=>r.date)).size,btMeta.counts.sessions);
assert.equal(archive.filter(r=>r.rulePass).length,btMeta.counts.rulePass,'Rule-pass count matches metadata');
assert(btMeta.counts.sessions >= 15,'Recorded history is continuous, not a six-session stub');
assert.equal(archive.filter(r=>r.sym==='NIFTY').length,archive.filter(r=>r.sym==='BANKNIFTY').length,'Both indices replay the same sessions');
const excludedDates = new Set(btMeta.excluded.flatMap(e=>(e.symbols||['NIFTY','BANKNIFTY']).map(s=>s+'|'+e.date)));
for (const symbol of ['SENSEX','FINNIFTY','MIDCPNIFTY']) {
  const days=sessions.filter(s=>s.symbol===symbol);
  const result=engine.replay(days,published,{...config,symbol,structure:'ANY'});
  assert(days.length>0 && result.rows.length+result.skips.length===days.length);
  assert(result.rows.every(r=>r.strat==='S2' && r.entryAt<r.exitAt && Number.isFinite(r.net)));
  assert(archive.some(r=>r.sym===symbol && r.lot_size>0));
}
for(const sym of ['NIFTY','BANKNIFTY']) {
  for(const strat of ['S1','S2','S4','S5'])
    assert(archive.some(r=>r.sym===sym&&r.strat===strat),sym+' '+strat+' is replayed');
}
assert.equal(new Set(archive.map(r=>r.date+'|'+r.sym+'|'+r.strat)).size,archive.length,'One row per session/index/structure');
for(const row of archive) {
  assert(!excludedDates.has(row.sym+'|'+row.date),'Excluded sessions never appear as rows');
  assert.equal(typeof row.gross,'number');
  assert.equal(typeof row.charges,'number');
  assert.equal(typeof row.capital,'number');
  assert(row.capital>0&&row.charges>0);
  assert(row.sig && row.sigCalc && row.date && row.exp && row.legs);
  for (const v of [row.iv,row.hv10,row.hv30]) assert(v===null || Number.isFinite(v));
  if (row.iv===null || row.hv30===null) assert.equal(row.vrp,null);
  assert(row.hvAsOf < row.date,'HV uses completed closes, never the entry session close');
  assert.equal(row.dte,(Date.parse(row.exp)-Date.parse(row.date))/86400000);
  if (row.vrp!==null) assert(Math.abs(row.vrp-(row.iv-row.hv30))<0.011,'VRP follows from recorded IV and restated HV30');
  if (row.ivhv10!==null) assert(Math.abs(row.ivhv10-(row.iv-row.hv10))<0.011,'IV minus HV10 follows from the recorded inputs');
  assert.equal(typeof row.rulePass,'boolean');
  assert.equal(typeof row.dteInBand,'boolean','DTE band outcome is recorded');
  assert(Array.isArray(row.dteBand)&&row.dteBand.length===2);
  assert(row.expiryKind==='weekly'||row.expiryKind==='monthly');
  assert(/^\d{2}:\d{2}:\d{2}$/.test(row.entryAt),'Captured entry clock is recorded');
  assert(/^\d{2}:\d{2}:\d{2}$/.test(row.exitAt),'Captured exit clock is recorded');
  const eMin = Number(row.entryAt.slice(0,2))*60+Number(row.entryAt.slice(3,5));
  assert.equal(row.entryMin,eMin-(9*60+15),'Entry clock is measured from the 09:15 open');
  assert(row.entryMin>=4&&row.entryMin<=20,'Entry clock follows the preset window');
  const toSec = c => (Number(c.slice(0,2))*3600+Number(c.slice(3,5))*60+Number(c.slice(6,8)));
  assert.equal(row.holdMin,Math.round((toSec(row.exitAt)-toSec(row.entryAt))/60),'Holding time matches the captured clocks');
  assert(row.holdMin>300);
  assert(Number.isFinite(row.maePct)&&row.maePct>=0&&row.maePct<=100);
  assert(Number.isFinite(row.mfePct)&&row.mfePct>=0);
  assert(Number.isInteger(row.pathN)&&row.pathN>0);
  assert(row.pathTotal>=row.pathN,'Missing captures are skipped, never filled');
  // Gross must reproduce from the displayed leg marks and lot size.
  let sumRatio = 0, gross = 0;
  for(const part of row.legs.split(' / ')) {
    const m = part.match(/^([SB])(\d*) (\d+)(CE|PE) \(([\d.]+)\D+([\d.]+)\)$/);
    assert(m,'Leg parses: '+part);
    const ratio = Number(m[2]||1), entry = Number(m[5]), exit = Number(m[6]);
    sumRatio += ratio;
    gross += (m[1]==='S'?-1:1)*ratio*(exit-entry);
  }
  const lot = row.unitLegs/sumRatio;
  assert.equal(lot,row.lot_size??btMeta.lotSizes[row.sym],'Archived quantity must match the verified contract lot');
  assert(Math.abs(gross*lot-row.gross) <= 0.11*sumRatio*lot+1,'Gross reproduces from recorded marks');
}
// A rolling ATM series can change strikes many times. Both actual legs must be
// present on both recorded candles, and the exchange-specific costs must reconcile.
const bySession = new Map(sessions.map(s=>[s.symbol+'|'+s.date,s]));
for (const row of archive.filter(r=>r.priceSource==='Dhan traded minute close')) {
  const s=bySession.get(row.sym+'|'+row.date);
  assert.equal(s.expiry,row.exp);
  const entry=s.points.find(p=>p.at.slice(11,19)===row.entryAt);
  const leave=s.points.find(p=>p.at.slice(11,19)===row.exitAt);
  const opening=entry.chain.find(c=>c[0]===entry.atm);
  const closing=leave.chain.find(c=>c[0]===entry.atm);
  assert(opening && closing,'Original strike is observable at both ends');
  const gross=(closing[1]+closing[6]-opening[1]-opening[6])*s.lot;
  const fees=[1,6].reduce((total,col)=>total+engine.fees(opening[col],s.lot,true,s.rates)
                                       +engine.fees(closing[col],s.lot,false,s.rates),0);
  assert(Math.abs(row.gross-gross)<.006,'Fixed-strike P&L agrees to the paise');
  assert(Math.abs(row.charges-fees)<.006,'Archived costs agree to the paise');
}
const sample = archive.find(r=>r.date==='2026-11-02'&&r.sym==='NIFTY'&&r.strat==='S1');
assert.equal(sample.gross,78.0,'Known 11-02 S1 gross reproduces');
assert.equal(sample.capital,22684,'Known 11-02 S1 capital reproduces');
assert.equal(sample.exp,'2026-11-09');
assert.equal(sample.hvAsOf,'2026-10-30');
assert(btMeta.excluded.every(e=>e.reason.length>0),'Every excluded session states why');

console.log('Chronological replay, costs, missing marks and published archive checks passed.');
