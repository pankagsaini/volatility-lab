const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname,'../..');
const api = vm.runInNewContext(fs.readFileSync(path.join(root,'docs/scripts/remaining-volatility.js'),'utf8')+
  ';RemainingVolatility',{AbortSignal,Date});
const file = JSON.parse(fs.readFileSync(path.join(root,'docs/expiry-volatility-models.json')));
const day='2026-12-29', open=Date.parse(day+'T09:15:00+05:30'), end=open+375*60000;
const bars=Array.from({length:375},(_,i)=>[new Date(open+i*60000).toISOString(),100,101,99,100,0,0]);
const flat=Array(375).fill(1);
for (const [symbol,model] of Object.entries(file.indices)) {
  assert(api.validModel(symbol,model),symbol);
  for (const through of ['2026-02-29','2026-13-01','20261209',null])
    assert(!api.validModel(symbol,{...model,through}));
  assert(!api.validModel(symbol,{...model,variance:Array(375).fill(0)}));
  if(model.params) {
    for(const [i,value] of [[0,2.01],[1,.0001],[2,-.251],[3,.999]]) {
      const params=[...model.params]; params[i]=value;
      assert(!api.validModel(symbol,{...model,params}));
    }
    assert(!api.validModel(symbol,{...model,log_adjustment:flat}));
  }
  assert.equal(model.method,['NIFTY','SENSEX'].includes(symbol)?'expiry_profile':'egarch');
}
const returns=api.completedReturns([...bars].reverse(),open,30);
assert.equal(returns.length,30);
assert(returns.every(x=>x===0));
const rising=structuredClone(bars);
rising[0][4]=101;
assert(Math.abs(api.completedReturns(rising,open,30)[0]-10000*Math.log(1.01))<1e-9);
assert.equal(api.completedReturns(bars.slice(1),open,30),null);
assert.equal(api.completedReturns([...bars,bars[12]],open,30),null);
assert.equal(api.completedReturns(bars,open+86400000,30),null);
assert.equal(api.completedReturns([[bars[0][0],100,99,99,100],...bars.slice(1)],open,30),null);
assert.equal(api.estimate({method:'expiry_profile',variance:flat},30),Math.sqrt(345)/100);
assert.equal(api.estimate({method:'expiry_profile',variance:flat},374),.01);
assert.equal(api.estimate(file.indices.BANKNIFTY,30,returns.slice(1)),null);
for (const origin of [29,375]) assert.equal(api.estimate(file.indices.NIFTY,origin),null);

// Two remaining bars. A single negative return must use the signed leverage term.
// The first future minute has no shock adjustment; the second uses one integration step.
const simple={method:'egarch', variance:flat, params:[0,.2,-.1,.5], center:0,
  log_adjustment:[0,.04,...Array(373).fill(.04)]};
const beforeClose=Array(373).fill(0);
beforeClose[372]=-2;
const expected=Math.sqrt(Math.exp(.6)+Math.exp(.5*.6+.04))/100;
assert(Math.abs(api.estimate(simple,373,beforeClose)-expected)<1e-14);

async function integration(){
  const dom={remainingVolValue:{},remainingVolNote:{}};
  let time=open+30*60000;
  let pending,requests=0;
  function request(url) {
    if (url==='expiry-volatility-models.json') return Promise.resolve({ok:true,json:async()=>file});
    assert(url.includes('/intraday/bank/minutes/1'));
    requests++;
    return new Promise(resolve=>{pending=candles=>resolve({ok:true,json:async()=>({status:'success',data:{candles}})});});
  }
  const desk=api.createDesk({getElementById:id=>dom[id]}, {BANKNIFTY:'bank'},request,()=>time);
  const flush=()=>new Promise(r=>setImmediate(r));
  const text=()=>dom.remainingVolValue.textContent;
  const note=()=>dom.remainingVolNote.textContent;
  desk.show('NIFTY',day,open,end,{});await flush();
  assert.match(text(),/^\d+\.\d\d%$/);assert.match(note(),/09:45–15:30 IST · Historical expiry profile/);
  desk.show('BANKNIFTY',day,open,end,{});await flush();
  assert.equal(text(),'—');assert.equal(requests,1);
  // Symbol change while the previous broker request is in flight.
  desk.show('SENSEX',day,open,end,{});const sensex=text();
  pending(bars);await flush();assert.equal(text(),sensex);
  desk.show('BANKNIFTY',day,open,end,{});pending(bars);await flush();
  assert.match(text(),/^\d+\.\d\d%$/);assert.match(note(),/Expiry-adjusted EGARCH/);
  time+=60000;desk.tick();assert.equal(text(),'—');
  pending(bars.slice(1));await flush();assert.equal(text(),'—');assert.match(note(),/through 09:46/);
  time+=15000;desk.tick();pending(bars);await flush();assert.match(text(),/%$/);
  desk.show('NIFTY',day,open,end,{label:'SPECIAL SESSION'});assert.equal(text(),'—');
  desk.show('NIFTY',day,open,end+600000,{});assert.equal(text(),'—');
  for(const age of [0,90,91]){
    const date=new Date(Date.parse(file.indices.NIFTY.through)+age*86400000).toISOString().slice(0,10);
    const start=Date.parse(date+'T09:15:00+05:30');
    time=start+30*60000;
    desk.show('NIFTY',date,start,start+375*60000,{});
    if (!age) assert.equal(text(),'—');
    else assert.equal(note().includes('Review calibration'),age>90);
  }
  const past='2022-01-04', pastOpen=Date.parse(past+'T09:15:00+05:30');
  time=pastOpen+30*60000;desk.show('NIFTY',past,pastOpen,pastOpen+375*60000,{});
  assert.match(note(),/No calibration dated before/);
  time=open+29*60000;desk.show('NIFTY',day,open,end,{});assert.match(note(),/First estimate at 09:45/);
  time=end;desk.tick();assert.equal(text(),'0.00%');assert.match(note(),/closed/);
  desk.clear();assert.equal(text(),'—');
}
integration().catch(err=>{console.error(err);process.exitCode=1;});
