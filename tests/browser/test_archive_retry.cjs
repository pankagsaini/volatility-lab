const fs = require('node:fs'),path = require('node:path'),vm = require('node:vm'),assert = require('node:assert/strict');
const dir = path.resolve(__dirname,'../../docs');
const read = name => fs.readFileSync(path.join(dir,name),'utf8');
const cal = read('scripts/trading-sessions.js'), chain = read('scripts/expiry-chain.js');
const wait = () => new Promise(resolve=>setImmediate(resolve));
async function check(symbol, persistent) {
 const day = symbol==='SENSEX'?'2026-12-31':'2026-12-29';
 const mark = t => Date.parse(day+'T'+t+'+05:30');
 let now=mark('15:29:00'),calls=0;
 class Clock extends Date {static now(){return now;}}
 const context = vm.createContext({Date:Clock,AbortSignal,fetch:async()=>{
   calls++; if (persistent || now<mark('15:30:00')) return {ok:false};
   return {ok:true,json:async()=>({day,schema:1,series:{[symbol]:[[mark('15:27:00'),100,10],[mark('15:28:00'),null,null]]}})};
 }});
 const trading = vm.runInContext(cal+'; TradingSessions',context), expr = vm.runInContext(chain+'; ExpiryChain',context);
 const {start,end,hours,segmentEnd}=trading.expirySession(day,symbol);
 assert.equal(end,mark('15:30:00'));assert.equal(segmentEnd,mark('15:45:00'));
 const row={symbol,expiry:day,expiryIvMinutes:[[now,100,11]]};
 function makeDesk(){
   const els={};const blank={addEventListener(){}};
   const doc={getElementById:id=>els[id]??={...blank,value:10,tHead:blank,tBodies:[{replaceChildren(){}}]},createDocumentFragment(){return {}}};
   const desk=expr.createDesk(doc,null,()=>now);
   return {show:()=>desk.show(row,start,end,hours),tick:desk.tick,status:()=>els.expiryIvCoverage.textContent};
 }
 const held=makeDesk();held.show();await wait();
 const before=held.status();assert.match(before,/unavailable/);
 for(const time of ['15:30:15','15:31:15','15:35:00','15:44:45']){now=mark(time);held.tick();held.show();await wait();}
 assert.equal(calls,2,'Bounded retry stops after success or one more error');
 if(persistent) assert.match(held.status(),/unavailable/);
 else {
   assert.match(held.status(),/^2 recorded minutes/);
   assert.doesNotMatch(held.status(),/unavailable/);
 }
}
(async()=>{
 for(const symbol of ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'])
   for(const persistent of [false,true]) await check(symbol,persistent);
})().catch(e=>{console.error(e);process.exitCode=1});
