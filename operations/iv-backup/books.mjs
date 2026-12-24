// Each quote request is tied to the exact contracts selected from this minute's chain.
// Broker quote time and the last trade time are separate, both preserved verbatim.
const VIX='NSE_INDEX|India VIX';
const PRIMARY=new Set(['NIFTY','BANKNIFTY']);
const offsets=[0,1,2,3,4,5,7,10];
const validNumber=v=>typeof v==='number' && Number.isFinite(v);
const pos=v=>validNumber(v) && v>0;
const exchange=s=>s==='SENSEX'?'BSE_FO|':'NSE_FO|';

export function selectedContracts(symbol,expiry,rows,anchor,wide=false) {
  const sorted=rows.slice().sort((a,b)=>a.strike_price-b.strike_price);
  const spot=sorted[0].underlying_spot_price;
  const step=symbol==='NIFTY'?50:100;
  const rounded=Math.round(spot/step)*step;
  const atm=sorted.reduce((a,b)=>Math.abs(a.strike_price-spot)<=Math.abs(b.strike_price-spot)?a:b);
  const center=sorted.indexOf(atm);
  const ks=new Set([anchor,atm.strike_price]), ties=new Set();
  for(const n of offsets) for(const sign of [1,-1]) {
    ks.add(PRIMARY.has(symbol)?rounded+sign*n*step:sorted[center+sign*n]?.strike_price);
  }
  const sides=['call_options','put_options'];
  for (const side of sides) {
    const sign=side==='call_options'?1:-1;
    const delta=r=>sign*r[side]?.option_greeks?.delta;
    const points=sorted.filter(r=>delta(r)>0 && delta(r)<1 && pos(r[side]?.option_greeks?.iv));
    for(const target of [0.10,0.25]) {
      for(const pool of [points,points.filter(r=>(r.strike_price-spot)*sign>0)]) {
        let left,right;
        for(const r of pool){
          const d=delta(r);
          if(d<=target && (!left || d>delta(left))) left=r;
          if(d>=target && (!right || d<delta(right))) right=r;
        }
        for(const row of [left,right]) if(row) ks.add(row.strike_price);
        if(PRIMARY.has(symbol)) for(const row of pool)
          if((left && delta(row)===delta(left)) || (right && delta(row)===delta(right))) ties.add(row.strike_price);
      }
    }
  }
  // A long plateau in reported deltas must not turn routine sampling into a full-chain burst.
  for(const strike of ties) if(ks.size<125) ks.add(strike);
  const result=[];
  for (const r of sorted) {
    if(!wide && !ks.has(r.strike_price)) continue;
    for (const side of sides) {
      const key=r[side]?.instrument_key;
      if(!key?.startsWith(exchange(symbol))) throw Error('invalid option key');
      result.push([key,side==='call_options'?'CE':'PE',expiry,r.strike_price]);
    }
  }
  return result;
}

export function datedFutures(symbol,underlying,rows,dates) {
  const contracts=new Map(), keys=new Set();
  for (const r of rows) {
    if(r.underlying_key!==underlying || r.instrument_type!=='FUT' || !dates.includes(r.expiry)) continue;
    const key=r.instrument_key;
    if(!key?.startsWith(exchange(symbol)) || contracts.has(r.expiry) || keys.has(key))
      throw Error('ambiguous futures');
    contracts.set(r.expiry,[key,'FUT',r.expiry,null]);
    keys.add(key);
  }
  return [...contracts.keys()].sort().slice(0,3).map(d=>contracts.get(d));
}

function quoteMs(q) {
  const v=q?.timestamp;
  return /^\d{13}$/.test(v)?Number(v):Date.parse(v);
}

export function fresh(q,end) {
  const ms=quoteMs(q);
  return Number.isFinite(ms) && ms<=end && end-ms<=120000;
}
export function usable(q,end) {
  const bid=q?.depth?.buy?.[0], ask=q?.depth?.sell?.[0];
  return fresh(q,end) && pos(bid?.price) && pos(bid?.quantity) && pos(ask?.quantity) &&
         pos(ask?.price) && ask.price>bid.price;
}

// Only for INSERT ... ON CONFLICT DO NOTHING with the same bound payload.
export async function saveOnce(statement) {
  try { return await statement.run(); }
  catch (err) {
    if (!/timeout|timed out|reset|overload|temporar|internal error|network|busy|locked|retry|disconnected/i.test(String(err?.message))) throw err;
    await new Promise(resolve=>setTimeout(resolve,150+Math.random()*150));
    return statement.run();
  }
}

export async function storeQuotes(db,get,symbol,slot,label,contracts,cutoff) {
  const keys=new Set(contracts.map(c=>c[0]));
  if(!keys.size || keys.size!==contracts.length || keys.size>500 || Date.now()>=slot+60000)
    throw Error('invalid quote plan');
  const quotes={}, batches=[];
  const requested=Date.now();
  if(requested<slot || requested>=cutoff) throw Error('slot expired');
  // Ordinary sampling fits a single request. Wide entry/exit chains may need two.
  for(let offset=0;offset<contracts.length;offset+=250) {
    const group=contracts.slice(offset,offset+250).map(c=>c[0]);
    const start=Date.now();
    if(start>=Math.min(slot+60000,cutoff)) throw Error('slot expired');
    const data=await get('market-quote/quotes',{instrument_key:group.join(',')});
    const received=Date.now();
    if(received<start || received>=Math.min(slot+60000,cutoff)) throw Error('late quote');
    const wanted=new Set(group);
    for(const q of Object.values(data)) {
      const key=q?.instrument_token;
      if(!wanted.has(key) || Object.hasOwn(quotes,key)) throw Error('wrong quote');
      quotes[key]=q;
    }
    // Keep both real clocks. If the broker is just ahead, wait for a real
    // validation time. A future quote is never usable at receipt or backdated.
    const ahead=Math.max(0,...group.map(k=>quoteMs(quotes[k])-received).filter(Number.isFinite));
    if(ahead>0 && ahead<=350) await new Promise(resolve=>setTimeout(resolve,ahead+50));
    const checked=Date.now();
    if(checked>=Math.min(slot+60000,cutoff)) throw Error('late quote');
    batches.push([start,received,group.length,checked]);
  }
  const end=batches.at(-1)[1], count=Object.keys(quotes).length;
  let recent=0, books=0, indexReady=false;
  for(let i=0;i<contracts.length;i++) {
    const [id]=contracts[i], q=quotes[id], [,arrived,,at]=batches[Math.floor(i/250)];
    if(quoteMs(q)>arrived+350 || quoteMs(q)<slot || !fresh(q,at)) continue;
    recent++;
    if(contracts[i][1]==='INDEX' && pos(q.last_price))indexReady=true;
    if(usable(q,at)) books++;
  }
  const stream=new Response(JSON.stringify({contracts,quotes,batches})).body.pipeThrough(new CompressionStream('gzip'));
  const body=await new Response(stream).arrayBuffer();
  await saveOnce(db.prepare('INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(minute,label) DO NOTHING')
    .bind(slot,label,symbol,requested,end,keys.size,count,recent,books,body));
  // Keep the raw response, but never attest to a missing or stale index
  // just because other members of the reference batch were fresh.
  if(label==='reference' && !indexReady)throw Error('invalid spot');
  return count===keys.size && recent===count;
}

export async function storeFutures(db,get,symbol,slot,session,underlying,dates,cache) {
  let discovered=[];
  const catalogue=await cache('futures/'+session.day,async()=>{
    const rows=await get('instruments/search',{query:symbol,segments:'FUT',exchanges:symbol==='SENSEX'?'BSE':'NSE',records:'30'});
    discovered=datedFutures(symbol,underlying,rows,dates);
    return discovered.length>=3?discovered:null;
  });
  const active=(catalogue||discovered).filter(c=>c[2]!==session.day || Date.now()<session.cutoff);
  const until=active.some(c=>c[2]===session.day)?session.cutoff:session.end+60000;
  const completed=await storeQuotes(db,get,symbol,slot,'reference',
    [[underlying,'INDEX',null,null],[VIX,'VIX',null,null],...active],until);
  return completed && active.length>0;
}
