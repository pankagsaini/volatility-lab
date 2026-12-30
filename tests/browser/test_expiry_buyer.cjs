// Exercise the shipped buyer, including the exact pricing code used by the page.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(__dirname,'../../docs');
const read=name=>fs.readFileSync(path.join(root,name),'utf8');
const ctx=vm.createContext({});
for (const file of ['trading-sessions','desk-surface','expiry-chain']) vm.runInContext(read('scripts/'+file+'.js'),ctx);
const html=read('index.html');
vm.runInContext(html.slice(html.indexOf('      var B76_INV_SQRT_2PI'),html.indexOf('      function black76IvDec')),ctx);
const {E,T,B,P}=vm.runInContext('({E:ExpiryBuyer,T:TradingSessions,B:black76Greeks,P:PositionStudy})',ctx);
const profiles=JSON.parse(read('expiry-volatility-models.json')).movements;
const near=(x,y,tol=.001)=>assert(Math.abs(x-y)<tol,x+' ≠ '+y);
const symbols=['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'];
function sample(symbol='NIFTY',offset=0,forward=25000,weekly=false) {
  const expiry=symbol==='SENSEX'?'2026-12-31':weekly?'2027-01-05':'2026-12-29';
  const at=Date.parse(expiry+'T13:30:00+05:30')+offset*60000, end=Date.parse(expiry+'T15:30:00+05:30');
  const id=symbol==='SENSEX'?'BSE_FO|':'NSE_FO|';
  const listedStrikes=[24950,24975,25000,25025,25050];
  const chain=listedStrikes.map(k=>{
    const n={k};
    for(const [s,label] of [['c','Call'],['p','Put']]){
      const greek=B(forward,k,(end-at)/31536000000,.06,.12,s==='c');
      const w=Math.min(.15,greek.price*.009);
      Object.assign(n,{[s+'Key']:id+k+s,[s+'Bid']:greek.price-w,[s+'Ask']:greek.price+w,
        [s+'BidQty']:100,[s+'AskQty']:100,[s+'QuoteAt']:at,
        [s+'BookSource']:'Upstox /v2/market-quote/quotes',['u'+label+'Iv']:12,
        ['u'+label+'Delta']:k===forward?(s==='c'?.51:-.52):greek.delta,
        ['broker'+label+'Gamma']:greek.gamma,['broker'+label+'Theta']:greek.thetaDaily,
        ['broker'+label+'Vega']:greek.vega});
    }
    return n;
  });
  return {symbol,expiry,sessionDate:expiry,catalogueDay:expiry,lotSize:50,rate:.06,
    kind:weekly?'Weekly':'Monthly',spot:forward,cashSpot:forward,chainSpot:forward,atm:forward,
    snapshotId:at+500,greeksAt:at,ivCapturedAt:at,spotQuoteAt:at,chain,listedStrikes,
    futureBook:weekly?null:{expiry,key:id+'f',fBid:forward-.25,fAsk:forward+.25,fBidQty:100,fAskQty:100,fQuoteAt:at}};
}
for (const symbol of symbols) {
  const r=sample(symbol), initial=JSON.stringify(r), session=T.expirySession(r.expiry,symbol), now=r.snapshotId+1;
  const b=E.candidates(r,session,now);
  assert.equal(b.c.k,25000);assert.equal(b.p.k,25000);
  const profile=profiles[symbol];
  for (const h of [5,15,30]) {
    const history=(side,p=profile,day=r.expiry)=>E.history(p,symbol,day,255,h,side,25000);
    const c=history('c'),p=history('p');
    assert(c.n>=12 && c.n===p.n && c.through<r.expiry);
    near(c.numbers[0],-p.numbers[0]); near(c.numbers[3],-p.numbers[4]);
    assert.equal(history('p',profile,profile.through),null);
    assert.equal(history('c',{...profile,sessions:11}),null);
    assert.equal(history('c',{...profile,symbol:'Other'}),null);
    const bad=structuredClone(profile);bad.ppm[h][255][2]=null;
    assert.equal(history('c',bad),null);
    for(const side of ['c','p']) {
      const m=E.observe(r,b[side],session,now), dir=side==='c'?1:-1;
      assert(P.valid(m.s),m.s.reason);
      near(m.timeValue+m.intrinsic,m.leg.ask);
      const itm=E.adjacent(r,b[side]);
      assert.equal(itm.k,25000-25*dir);
      near(E.observe(r,itm,session,now).intrinsic,25);
      const plan=E.plan(m,m.leg.ask,session,now,h,10,50,B);
      assert(plan.required*dir>0 && plan.flat<0 && plan.decay<0,plan.reason);
      const calc=x=>B(25000+x,25000,(120-h)/525600,.06,.12,dir===1).price;
      near(calc(plan.required),m.leg.ask+.15+1);
      near(plan.rows[2].pnl[1],Math.max(0,calc(10)-.15)-m.leg.ask-1);
      assert(plan.rows[0].pnl[1]*dir<plan.rows[2].pnl[1]*dir);
      assert(plan.rows[1].pnl[0]<plan.flat && plan.flat<plan.rows[1].pnl[2]);
      const next=sample(symbol,2,25025), held=E.observe(next,b[side],session,next.snapshotId);
      assert.equal(held.leg.k,25000);
      const pnl=P.explain(m.s,held.s,B,50);
      near(pnl.rupees,(held.leg.bid-m.leg.ask)*50-50);
      near(Object.values(pnl.result).reduce((a,v)=>a+v,0),pnl.net);
      next.chain[2][side+'Key']+='changed';
      assert.equal(E.observe(next,b[side],session,next.snapshotId),null);
    }
  }
  assert.equal(JSON.stringify(r),initial,'Raw broker marks must be immutable');
  assert.equal(E.candidates(r,session,r.greeksAt+60000),null);
  assert.equal(E.observe(r,b.c,session,r.greeksAt+60000),null);
  const c=E.observe(r,b.c,session,now);
  assert.match(E.plan(c,c.leg.ask,session,now,90,10,0,B).reason,/averaging/);
  assert.equal(E.phase(session,session.end-1800000),'averaging');
  assert.equal(E.phase(session,session.end),'closed');
  assert.equal(E.phase({...session,hours:{...session.hours,label:'Special'}},now),'special');
  const change=(key,value)=>{const x=structuredClone(r);x.chain[2][key]=value;return x;};
  for(const bad of [change('cBidQty',49),change('cBid',1),change('cAsk',0),change('cQuoteAt',r.greeksAt-6000),
    change('cBookSource','unknown'),change('cKey',r.chain[0].pKey),{...r,catalogueDay:'2026-12-01'}])
    assert.equal(E.observe(bad,b.c,session,now),null);
  for(const bad of [change('uCallIv',0),change('uCallDelta',.60001),change('uCallDelta',.49999),
    {...r,cashSpot:24999},{...r,chainSpot:24999}]) assert.equal(E.candidates(bad,session,now).c,null);
  const noFuture=E.observe({...r,futureBook:null},b.c,session,now);
  assert(noFuture.leg.bid>0);
  assert.match(E.plan(noFuture,noFuture.leg.ask,session,now,15,10,0,B).reason,/future/);
  assert.equal(E.history(profile,symbol,r.expiry,255,7,'c',25000),null);
}
const weekly=sample('NIFTY',0,25000,true),session=T.expirySession(weekly.expiry,'NIFTY');
const pick=E.candidates(weekly,session,weekly.snapshotId).c;
const observed=E.observe(weekly,pick,session,weekly.snapshotId);
assert.equal(observed.s.source,'Parity');near(observed.s.f,25000);
weekly.chain[2].cAsk+=1;weekly.chain[2].cBid+=1;
assert(!P.valid(E.observe(weekly,pick,session,weekly.snapshotId).s));
assert.equal(E.series([[1,4],[60001,5],[180001,6]]).length,2);
console.log('Expiry buyer passed across five indices, both sides, fixed IDs, book guards, decay, net P&L, history and settlement.');
module.exports={sample,symbols};
