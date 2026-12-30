// Small fixed-identity fixtures. No accounts, remote services or external clocks.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const docs=path.resolve(__dirname,'../../docs');
const ctx=vm.createContext({});
for (const file of ['trading-sessions','desk-surface','expiry-chain']) {
  vm.runInContext(fs.readFileSync(path.join(docs,'scripts',file+'.js'),'utf8'),ctx);
}
const html=fs.readFileSync(path.join(docs,'index.html'),'utf8');
vm.runInContext(html.slice(html.indexOf('      var B76_INV_SQRT_2PI'),html.indexOf('      function black76IvDec')),ctx);
const {P,B}=vm.runInContext('({P:PositionStudy,B:black76Greeks})',ctx);
const near=(x,y,epsilon=1e-5)=>assert(Math.abs(x-y)<epsilon,x+' ≠ '+y);
const expiry='2026-12-29';
const indices=['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'];
const legs=['c','p'].map(side=>({k:25300,side,qty:1}));
const mark=(r,selection=legs)=>P.capture(r,selection,r.snapshotId+100);
const rate=.06061664500535135;

// Prices and IV reproduce the 24–28 Dec NIFTY example. Other symbol runs test
// routing and arithmetic only. IDs, depth and the two neighbouring strikes are synthetic.
function fixture(symbol,exit=false) {
  const day=exit?'2026-12-28':'2026-12-24';
  const at=Date.parse(day+(exit?'T15:44:35.012':'T15:44:35.017')+'+05:30');
  const f=exit?25367.55:25277.5;
  const id=symbol==='SENSEX'?'BSE_FO|':'NSE_FO|';
  const chain=[25250,25300,25350].map(k=>{
    const node={k};
    for (const [side,label] of [['c','Call'],['p','Put']]) {
      const c=side==='c';
      const [bid,ask,iv]=exit?(c?[101.4,101.8,12.57]:[44.85,45,13.69]):
        (c?[92.8,93.15,9]:[122.3,122.65,9.12]);
      Object.assign(node,{[side+'Key']:id+k+side,[side+'Bid']:bid,[side+'Ask']:ask,
        [side+'BidQty']:130,[side+'AskQty']:130,[side+'QuoteAt']:at+300,
        [side+'BookSource']:'Upstox /v2/market-quote/quotes',['u'+label+'Iv']:iv,
        ['u'+label+'Delta']:c?.46:-.54,['broker'+label+'Gamma']:.0015,
        ['broker'+label+'Theta']:-11,['broker'+label+'Vega']:11.75});
    }
    return node;
  });
  return {symbol,expiry,sessionDate:day,catalogueDay:day,kind:'Monthly',rate,lotSize:65,
    spot:f,spotQuoteAt:at,greeksAt:at,ivCapturedAt:at,snapshotId:at+700,atm:exit?25350:25300,chain,
    futureBook:{expiry,key:id+'future',fBid:f-.5,fAsk:f+.5,fQuoteAt:at,fBidQty:130,fAskQty:130}};
}
for (const sym of indices) {
  const e=fixture(sym), x=fixture(sym,true), original=JSON.stringify(e);
  const a=mark(e), b=mark(x);
  assert(P.valid(a)&&P.valid(b),sym+' '+a.reason+' '+b.reason);
  near(P.debit(a),215.8);near(P.liquidation(b),146.25);
  near(P.maxLoss(a,0),14027);
  assert.equal(P.ist(a.end),'2026-12-29T15:30:00.000Z');
  const v=P.greeks(a.legs);
  [-.08,.003,-22,23.5].forEach((x,i)=>near(v[i],x));
  const {net,result,rupees}=P.explain(a,b,B,0);
  near(net,-69.55);near(rupees,-4520.75);
  for (const [k,v] of Object.entries({delta:-5.643852,gamma:12.034581,higher:-.021143,
    time:-110.499272,iv:38.394176,residual:-3.189491,spread:-.625})) near(result[k],v);
  near(P.explain(a,b,B,124).rupees,rupees-124);
  const params={at:b.at,move:0,shift:false,iv:13,fees:0};
  const flat=P.scenarios(a,B,params);
  near(flat.net,-78.04390528-P.width(a));
  assert(flat.ivRoots.length===1 && flat.ivRoots[0]>20.46 && flat.moves.length===2);
  for (const move of flat.moves) near(P.scenarios(a,B,{...params,move}).net,0);
  near(P.scenarios(a,B,{...params,iv:flat.ivRoots[0]}).net,0);
  near(P.scenarios(a,B,{...params,fees:47}).rupees,flat.rupees-47);
  const payoff=P.scenarios(a,B,{...params,at:a.end,move:22.5,iv:NaN});
  near(payoff.net,-215.8);
  near(payoff.moves[0],22.5-215.8);near(payoff.moves[1],22.5+215.8);
  assert.throws(()=>P.scenarios(a,B,{...params,at:Date.parse('2026-12-25T10:00+05:30')}));
  for(const input of [{at:a.at},{at:a.end+1},{iv:-10,shift:true},{fees:-1},{move:NaN}])
    assert.throws(()=>P.scenarios(a,B,{...params,...input}));
  assert.equal(JSON.stringify(e),original);
}
const a=mark(fixture('NIFTY')), b=mark(fixture('NIFTY',true));
for (const edit of [s=>s.legs[0].key+='new',s=>s.symbol='BANKNIFTY',s=>s.lot=1,
  s=>s.future+='other',s=>s.legs[0].side='p',s=>s.legs[0].k++,s=>s.legs[0].qty=-1,
  s=>s.legs[0].book-=9000,s=>s.end+=1000,s=>s.at=a.at]) {
  const x=structuredClone(b);edit(x);assert.throws(()=>P.explain(a,x,B,0));
}
const leg=legs[0];
for (const edit of [n=>n.cBidQty=1,n=>n.cAsk=null,n=>n.cAsk=n.cBid,n=>n.cBid=50,
  n=>n.cQuoteAt-=6000,n=>n.cQuoteAt+=1000,n=>n.uCallIv=0,n=>n.cBookSource='LTP']) {
  const row=fixture('NIFTY');edit(row.chain[1]);assert(!P.valid(mark(row)));
}
const stale=fixture('NIFTY');
assert.throws(()=>P.capture(stale,legs,stale.snapshotId+90000-86400000));
assert.throws(()=>P.capture({...stale,greeksAt:stale.greeksAt-61000},legs,stale.snapshotId));
assert.throws(()=>mark(stale,[leg,leg]));
assert.throws(()=>mark(stale,[{...leg,qty:.5}]));
assert(!P.valid(mark(stale,[{...leg,qty:3}])));
assert(!P.valid(mark({...stale,rate:NaN})));
assert(!P.valid(mark({...stale,futureBook:{...stale.futureBook,expiry:'2027-01-05'}})));
assert(!P.greeks([{...a.legs[0],theta:null}]));
const short=mark(stale,[{...leg,qty:-2}]);
assert.equal(P.maxLoss(short,0),Infinity);near(P.debit(short),-185.6);
const vertical=mark(stale,[leg,{k:25350,side:'c',qty:-1}]);
near(P.maxLoss(vertical,10),.35*65+10);
const week=fixture('NIFTY');
week.kind='Weekly';week.futureBook=null;
assert(!P.valid(mark(week)),'conflicting parity must not be priced');
for(const n of week.chain) {
  n.cBid=200+(25300-n.k)/Math.exp(rate*(a.end-a.at)/31536000000);
  n.pBid=200;n.cAsk=n.cBid+.5;n.pAsk=200.5;
}
const weekly=mark(week);
assert.equal(weekly.source,'Parity');near(weekly.f,25300);
console.log('Five-index positions, held contracts, holiday clock, IV and move roots, spreads and P&L passed.');
module.exports={fixture,indices};

for (const symbol of indices) {
  const local=fixture(symbol);
  const batch={...local,snapshotId:local.snapshotId+6000,pricingReceiptAt:local.snapshotId};
  assert.equal(mark(batch).f,mark(local).f);
  assert(mark(batch).f>0);
  assert.throws(()=>mark({...batch,pricingReceiptAt:local.greeksAt+5001}),/fresh/);
  const late=structuredClone(batch);
  late.chain[1].cQuoteAt=late.pricingReceiptAt-5001;
  assert.match(mark(late).reason,/synchronized/);
}
