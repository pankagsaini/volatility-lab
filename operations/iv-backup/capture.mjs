// Private archive. No dependency on Google, GitHub or the dashboard.
import {saveOnce,selectedContracts,storeQuotes,storeFutures} from './books.mjs';
export const indices = Object.freeze({
  NIFTY:'NSE_INDEX|Nifty 50', BANKNIFTY:'NSE_INDEX|Nifty Bank',
  SENSEX:'BSE_INDEX|SENSEX', FINNIFTY:'NSE_INDEX|Nifty Fin Service',
  MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'
});
export const minuteOf = t => Math.floor(t / 60000) * 60000;
export const dayOf = t => new Date(t + 19800000).toISOString().slice(0,10);
const positive = v => Number.isFinite(v) && v > 0;
function requireValid(test, message) {
  if (!test) throw new Error(message);
}

export function hours(rows, day) {
  requireValid(Array.isArray(rows),'invalid timings');
  const result = {BFO:[], NFO:[]};
  for (const r of rows) {
    if (!Object.hasOwn(result,r?.exchange)) continue;
    const {start_time:start,end_time:end} = r;
    requireValid(Number.isSafeInteger(start) && Number.isSafeInteger(end) && end>start &&
      dayOf(start)===day && dayOf(end)===day,'invalid hours');
    result[r.exchange].push([start,end]);
  }
  for (const periods of Object.values(result)) {
    periods.sort((a,b)=>a[0]-b[0]);
    requireValid(periods.every(([start],i)=>!i || start>periods[i-1][1]),'overlap');
  }
  return result;
}

export function market(periods, at) {
  if (!periods.some(([start,end],i)=>at>=start && (at<end ||
      (i===periods.length-1 && at<end+60000)))) return null;
  const day=dayOf(at), end=periods.at(-1)[1];
  const regular = periods[0][0]===Date.parse(day+'T09:15:00+05:30');
  const cutoff = regular ? Math.min(end,Date.parse(day+'T15:30:00+05:30')) : end;
  return {day,cutoff,end};
}

export function expiryDates(rows, symbol, day) {
  const sides = new Map();
  for (const r of rows) {
    if (r?.underlying_key!==indices[symbol] || !/^\d{4}-\d\d-\d\d$/.test(r.expiry) || r.expiry<day) continue;
    if (!['SENSEX','NIFTY'].includes(symbol) && r.weekly!==false) continue;
    const side=r.instrument_type==='CE'?1:r.instrument_type==='PE'?2:0;
    sides.set(r.expiry,(sides.get(r.expiry)||0)|side);
  }
  const dates=[...sides.keys()].filter(d=>sides.get(d)===3).sort();
  requireValid(dates.length>0,'no dated options');
  return dates;
}

// Mirror both collectors' listed expiries through the third monthly contract.
// Keep the original front-pair path if the richer catalogue is unavailable.
export function listedDates(rows,symbol,day) {
  const dates=expiryDates(rows,symbol,day);
  const monthly=new Set(rows.filter(r=>r?.underlying_key===indices[symbol] && r.weekly===false).map(r=>r.expiry));
  const end=dates.filter(d=>monthly.has(d)).slice(0,3).at(-1);
  const selected=dates.filter(d=>!end || d<=end);
  return selected.slice(0,symbol==='SENSEX'||symbol==='NIFTY'?9:3);
}

export function activeDates(dates, session, at) {
  return dates.filter(d=>d>session.day || (d===session.day && at<session.cutoff)).slice(0,2);
}

// A recent independently dated inventory is a veto on silent promotion,
// never authority to synthesize an expiry or request an obsolete contract.
export async function omittedDates(db,dates,session,at) {
  const from=dayOf(Date.parse(session.day+'T00:00:00+05:30')-7*86400000);
  const raw=await db.prepare('SELECT data FROM daily WHERE id>=? AND id<? ORDER BY id DESC LIMIT 1')
    .bind('listed/'+from,'listed/'+session.day).first('data');
  if(!raw)return [];
  const eligible=d=>d>session.day || (d===session.day && at<session.cutoff);
  const previous=JSON.parse(raw.data??raw).filter(eligible);
  const current=dates.filter(eligible);
  // A shorter active inventory can omit the last monthly too. A new earlier
  // listing can legitimately displace a tail date at the selection cap.
  return previous.filter(d=>!current.includes(d) &&
    (d<current.at(-1) || current.length<previous.length));
}

function iv(o) {
  const value=o?.option_greeks?.iv;
  return positive(value) ? value : null;
}

export function observation(data,symbol,expiry,requested,received,session) {
  requireValid(Object.hasOwn(indices,symbol) && Array.isArray(data) && data.length,'empty chain');
  requireValid(received>=requested && minuteOf(received)===minuteOf(requested) &&
    dayOf(received)===session.day && received<session.end+60000 &&
    (expiry>session.day || (expiry===session.day && received<session.cutoff)), 'late quote');
  const spot=data[0]?.underlying_spot_price;
  requireValid(positive(spot),'invalid spot');
  let step=Infinity;
  const rows=data.slice().sort((a,b)=>a.strike_price-b.strike_price);
  for (let i=0;i<rows.length;i++) {
    const row=rows[i], k=row.strike_price;
    requireValid(row.underlying_key===indices[symbol] && row.expiry===expiry &&
      positive(k) && (!i || k>rows[i-1].strike_price),'identity or grid');
    if (i) step=Math.min(step,k-rows[i-1].strike_price);
  }
  requireValid(rows.every(row=>row.underlying_spot_price===spot),'mixed chain spots');
  let p=rows.findIndex(r=>r.strike_price>=spot);
  requireValid(p>=0,'unbracketed spot');
  if (rows[p].strike_price!==spot) {
    requireValid(p>0 && rows[p].strike_price-rows[p-1].strike_price===step,'ATM gap');
    if (spot-rows[p-1].strike_price<=rows[p].strike_price-spot) p--;
  }
  const {strike_price:atm,call_options:call,put_options:put}=rows[p];
  const prefix=symbol==='SENSEX'?'BSE_FO|':'NSE_FO|';
  function paired(c,p) {
    return typeof c?.instrument_key==='string' && typeof p?.instrument_key==='string' &&
      c.instrument_key.startsWith(prefix) && p.instrument_key.startsWith(prefix) &&
      c.instrument_key!==p.instrument_key;
  }
  requireValid(paired(call,put),'ATM keys');
  const strikes=rows.slice(Math.max(p-20,0),p+21).map(r=>{
    const c=r.call_options, p=r.put_options;
    return paired(c,p)?[r.strike_price,iv(c),iv(p)]:[r.strike_price,null,null];
  });
  return [minuteOf(received),expiry,symbol,requested,received,spot,atm,call.instrument_key,
    put.instrument_key,iv(call),iv(put),JSON.stringify(strikes)];
}

// One write per dated expiry. A replay of the cron event cannot replace a
// receipt with an older reading or manufacture the missing side of an IV.
export const INSERT = 'INSERT INTO iv (minute,expiry,symbol,requested_ms,received_ms,spot,atm,call_key,put_key,call_iv,put_iv,strikes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(minute,expiry) DO NOTHING';

async function get(env,path,params) {
  const suffix=params?'?'+new URLSearchParams(params):'';
  let res;
  try {
    res=await fetch('https://api.upstox.com/v2/'+path+suffix,{
      headers:{Accept:'application/json', Authorization:'Bearer '+env.UPSTOX_ANALYTICS},
      redirect:'manual', cache:'no-store', signal:AbortSignal.timeout(path==='market-quote/quotes'?3800:8500)
    });
  } catch { throw new Error('transport'); }
  requireValid(res.ok,'broker '+res.status);
  let body;
  try { body=await res.json(); } catch { throw new Error('invalid response'); }
  const shape=path==='market-quote/quotes' ? body.data && typeof body.data==='object' && !Array.isArray(body.data) :
    Array.isArray(body.data);
  requireValid(body.status==='success' && shape,'invalid envelope');
  return body.data;
}

async function dated(db,id,load) {
  const saved=await db.prepare('SELECT data FROM daily WHERE id=?').bind(id).first('data');
  if (saved) return JSON.parse(saved);
  const value=await load();
  if (value) await db.prepare('INSERT OR IGNORE INTO daily(id,data) VALUES(?,?)').bind(id,JSON.stringify(value)).run();
  return value;
}

export async function incident(db,minute,stage,error) {
  // Never log response bodies, requests, tokens or untrusted error text.
  const message=String(error?.message);
  const cause=/^(broker \d{3}|transport|invalid (timings|hours|spot|response|envelope)|no dated options|empty chain|late quote|identity or grid|unbracketed spot|ATM gap|ATM keys|missing IV|overlap|missing expiry|slot expired)$/.test(message)
    ?message:'worker or storage';
  console.error(stage,cause);
  try {
    await db.prepare('INSERT OR IGNORE INTO incidents(minute,stage,reason) VALUES(?,?,?)').bind(minute,stage,cause).run();
  } catch { console.error('receipt unavailable'); }
}

// Short-lived raw chain buffer, isolated from the permanent IV receipt.
// No inferred trade timestamps. Keep actual receipt time even after compression.
export async function stageChain(db,record,rows) {
  const [minute,expiry,symbol,start,end]=record;
  const stream=new Response(JSON.stringify(rows)).body.pipeThrough(new CompressionStream('gzip'));
  const body=await new Response(stream).arrayBuffer();
  await saveOnce(db.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?) ON CONFLICT(minute,expiry) DO NOTHING')
    .bind(minute,expiry,symbol,start,end,body));
}

// The per-index database arbitrates parallel expiry workers. Reserve one
// retry per endpoint and minute only after a transient failure. No cron replay.
async function withTransportRetry(db,slot,until,kind,operation) {
  try { return await operation(); }
  catch (err) {
    if (!/^(transport|broker (408|500|502|503|504))$/.test(String(err?.message))) throw err;
    const stop=Math.min(slot+60000,until);
    const budget=kind==='chain'?9000:4200;
    const delay=650+Math.floor(Math.random()*350);
    if (Date.now()+delay+budget>=stop) throw err;
    const claim=await db.prepare('INSERT OR IGNORE INTO incidents(minute,stage,reason) VALUES(?,?,?)')
      .bind(slot,'retry/'+kind,err.message).run();
    if ((claim.meta?.changes??claim.changes)!==1) throw err;
    await new Promise(resolve=>setTimeout(resolve,delay));
    if (Date.now()+budget>=stop || minuteOf(Date.now())!==slot) throw err;
    return operation();
  }
}

export async function captureChain(env,symbol,expiry,slot,session,near=true,front=false) {
  const db=env[symbol];
  try {
    const staging=env['EOD_'+symbol];
    const until=expiry===session.day?session.cutoff:session.end+60000;
    const readChain=async()=>{
      const start=Date.now();
      requireValid(minuteOf(start)===slot && start<until,'slot expired');
      const rows=await get(env,'option/chain',{instrument_key:indices[symbol],expiry_date:expiry});
      const received=Date.now();
      try {
        return {rows,record:observation(rows,symbol,expiry,start,received,session)};
      } catch (err) {
        // Retain malformed originals for diagnosis without assigning them an ATM.
        if(staging && err.message==='mixed chain spots')
          await stageChain(staging,[slot,expiry,symbol,start,received],rows);
        throw err;
      }
    };
    const {rows,record}=staging ? await withTransportRetry(db,slot,until,'chain',readChain) : await readChain();
    // The raw chain keeps its original timestamp. Only a missing front IV
    // may use a second, independent receipt. Never mix legs or cross a minute.
    const retryIV=near && front && staging && (record[9]===null || record[10]===null);
    let failed=false,conflict=false;
    const persist=async value=>{
      try {
        const saved=await saveOnce(db.prepare(INSERT).bind(...value));
        // DO NOTHING confirms no new receipt. We cannot infer the stored
        // pair from this replay, even if both incoming legs were priced.
        conflict=(saved.meta?.changes??saved.changes)!==1;
        if(conflict)console.warn('Unverified IV duplicate',symbol,slot,expiry);
      }
      catch (err) { failed=true; await incident(db,slot,'iv/'+expiry,err); }
    };
    if (near && !retryIV) await persist(record);
    if (staging) {
      try { await stageChain(staging,record,rows); }
      catch (err) {
        failed=true;
        await incident(db,slot,'stage/'+expiry,err);
      }
    }
    if (staging) {
      try {
        const anchor=await dated(db,'anchor/'+session.day+'/'+expiry,async()=>record[6]);
        const m=(slot/60000+330)%1440;
        const wide=front && ['NIFTY','BANKNIFTY'].includes(symbol) && [560,565,915].includes(m);
        const plan=selectedContracts(symbol,expiry,rows,anchor,wide);
        const readBooks=()=>storeQuotes(staging,(path,params)=>get(env,path,params),symbol,slot,expiry,plan,until);
        // Do not repeat a successful first batch of a wide book.
        const complete=plan.length<=250 ? await withTransportRetry(db,slot,until,'book',readBooks) : await readBooks();
        if(!complete)
          await incident(db,slot,'quotes/'+expiry,new Error('late quote'));
      } catch (err) {
        await incident(db,slot,'quotes/'+expiry,err);
      }
    }
    if (!near) return !failed;
    if (retryIV) {
      let best=record;
      const stop=Math.min(slot+60000,expiry===session.day?session.cutoff:session.end+60000);
      // Leave space for the regular chain and quote burst, then at most one GET per index.
      const delay=Math.max(1200,slot+12000-Date.now());
      if (Date.now()+delay+9000<stop) {
        await new Promise(resolve=>setTimeout(resolve,delay));
        const requested=Date.now();
        if (minuteOf(requested)===slot && requested+9000<stop) {
          try {
            const next=await get(env,'option/chain',{instrument_key:indices[symbol],expiry_date:expiry});
            const second=observation(next,symbol,expiry,requested,Date.now(),session);
            if ([6,7,8].every(i=>second[i]===record[i]) && second[9]!==null && second[10]!==null)
              best=second;
          } catch (err) { await incident(db,slot,'retry/'+expiry,err); }
        }
      }
      await persist(best);
      if (best!==record) return !failed && !conflict;
    }
    if (conflict) return false;
    if (record[9]===null || record[10]===null) {
      // Only a durable receipt may count as an unpriced back month.
      await incident(db,slot,expiry,new Error('missing IV'));
      return failed ? false : 'unpriced';
    }
    return !failed;
  } catch (e) {
    await incident(db,slot,expiry,e);
    return false;
  }
}

export async function captureIndex(env,symbol,slot,session,chain) {
  const db=env[symbol];
  try {
    const staging=env['EOD_'+symbol];
    const dates=await dated(db,staging?'listed/'+session.day:session.day,async()=>{
      const listed=listedDates(await get(env,'option/contract',{instrument_key:indices[symbol]}),symbol,session.day);
      if(staging){
        try{
          if((await omittedDates(db,listed,session,slot)).length)
            await incident(db,slot,'catalogue',new Error('missing expiry'));
        }catch(err){await incident(db,slot,'catalogue',err);}
      }
      // Preserve the actual inventory for export even on disagreement.
      return listed;
    });
    const chosen=activeDates(dates,session,Date.now());
    requireValid(chosen.length,'missing expiry');
    // Outages in futures discovery or full quotes never suppress the option chain.
    let invalidSpot=false;
    const reference=staging && storeFutures(staging,(path,params)=>get(env,path,params),symbol,slot,
      session,indices[symbol],dates,(id,load)=>dated(db,id,load)).then(ok=>{
        if(!ok) throw Error('missing expiry');
      }).catch(err=>{
        invalidSpot=err?.message==='invalid spot';
        return incident(db,slot,'reference',err);
      });
    const results=await Promise.allSettled(chosen.map((d,i)=>chain(symbol,d,slot,session,true,i===0)));
    // Missing front IV fails the run. A saved but unpriced back month
    // remains visible in incidents and recovery without masking real outages.
    let extrasOK=true;
    if (staging) {
      // Space the extra requests away from front pairs and the Google burst.
      const extras=dates.filter(d=>d>chosen.at(-1));
      if (extras.length) {
        await new Promise(resolve=>setTimeout(resolve,1600));
        // Five index calls + up to 25 child calls + the timer stay under 32.
        const more=await Promise.allSettled(extras.map((d,i)=>i<6 ? chain(symbol,d,slot,session,false) :
          captureChain(env,symbol,d,slot,session,false)));
        extrasOK=more.every(r=>r.status==='fulfilled' && r.value===true);
      }
      await reference;
      // Only the separate overnight Worker may expire verified staging keys.
    }
    const healthy=extrasOK && !invalidSpot && results.every((r,i)=>r.status==='fulfilled' &&
      (r.value===true || (i>0 && r.value==='unpriced')));
    if (results.some(r=>r.status==='rejected')) throw new Error('worker');
    requireValid(chosen.length===2,'missing expiry');
    return healthy;
  } catch(e) {
    await incident(db,slot,'index',e);
    return false;
  }
}

export async function runMinute(env,scheduled,startIndex) {
  const slot=minuteOf(scheduled), now=Date.now(), day=dayOf(now);
  if (minuteOf(now)!==slot) throw new Error('slot expired');
  let windows;
  const read=async()=>hours(await get(env,'market/timings/'+day),day);
  try {
    windows=await dated(env.NIFTY,'hours/'+day,async()=>{
      const schedule=await read();
      windows=schedule;
      return schedule.NFO.length && schedule.BFO.length ? schedule : null;
    }) || windows;
  } catch(e) {
    // Loss of the timing cache must not take the other four stores down.
    if (!windows) {
      try { windows=await read(); }
      catch (failure) { await incident(env.NIFTY,slot,'hours',failure); throw new Error('hours unavailable'); }
    }
  }
  // Never cache incomplete hours as authoritative. Preserve the good
  // segment for the exporter, retry upstream next minute, and signal loss.
  const partial=!!windows.NFO.length!==!!windows.BFO.length;
  if(partial){
    try { await dated(env.NIFTY,'partial-hours/'+day,async()=>windows); }
    catch { console.error('partial hours receipt unavailable'); }
  }
  const active=Object.keys(indices).map(s=>[s,market(windows[s==='SENSEX'?'BFO':'NFO'],now)]).filter(([,session])=>session);
  const reports=await Promise.allSettled(active.map(([s,session])=>startIndex(s,slot,session)));
  for (let i=0;i<reports.length;i++) {
    if (reports[i].status==='rejected') await incident(env[active[i][0]],slot,'dispatch',reports[i].reason);
  }
  if (reports.some(r=>r.status==='rejected'||!r.value)) throw new Error('incomplete IV backup');
  if(partial)throw new Error(windows.NFO.length?'BFO hours absent':'NFO hours absent');
  return active.length;
}
