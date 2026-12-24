import assert from 'node:assert/strict';
import {saveOnce,fresh,usable,datedFutures,selectedContracts} from '../../operations/iv-backup/books.mjs';
import {gunzipSync} from 'node:zlib';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {recover,validate} from '../../operations/iv-backup/recover.mjs';
import {indices, observation, runMinute, captureIndex, captureChain, market, hours, minuteOf} from '../../operations/iv-backup/capture.mjs';

const day='2026-12-15', time=t=>Date.parse(day+'T'+t+'+05:30');
const schema=readFileSync(new URL('../../operations/iv-backup/schema.sql',import.meta.url),'utf8');
const dbs={}, env={UPSTOX_ANALYTICS:'fixture'};
const symbols=Object.keys(indices);
const rows=(sym,sql='SELECT * FROM iv')=>dbs[sym].prepare(sql).all();
for (const sym of symbols) {
  const db=dbs[sym]=new DatabaseSync(':memory:');
  db.exec(schema);
  env[sym]={prepare(sql){
    const statement=db.prepare(sql);
    return {bind(...values){return {
      async first(name){return statement.get(...values)?.[name]??null;},
      async run(){return statement.run(...values.map(v=>v instanceof ArrayBuffer?new Uint8Array(v):v));}
    };}};
  }};
}
const dates=[day,'2026-12-22','2026-12-29'];
{
  const {omittedDates}=await import('../../operations/iv-backup/capture.mjs');
  const cutoff=time('13:00:00'),listed={day,cutoff};
  const db=dbs.NIFTY;
  db.prepare('INSERT INTO daily VALUES(?,?)').run('listed/2026-12-14',JSON.stringify(dates));
  assert.deepEqual(await omittedDates(env.NIFTY,dates.slice(1),listed,cutoff-1),[day]);
  assert.deepEqual(await omittedDates(env.NIFTY,dates.slice(1),listed,cutoff),[]);
  assert.deepEqual(await omittedDates(env.NIFTY,dates.slice(0,2),listed,cutoff-1),[dates[2]]);
  assert.deepEqual(await omittedDates(env.NIFTY,[day,'2026-12-21',dates[1]],listed,cutoff-1),[]);
  assert.deepEqual(await omittedDates(env.NIFTY,[...dates,'2027-01-26'],listed,cutoff-1),[]);
  assert.deepEqual(await omittedDates(env.NIFTY,[day,'2026-12-21',dates[2]],listed,cutoff-1),[dates[1]]);
  db.prepare('DELETE FROM daily WHERE id=?').run('listed/2026-12-14');
}
const periods=['BFO','NFO'].map(exchange=>({exchange,start_time:time('09:15:00'),end_time:time('15:45:00')}));
const quotes=(key,expiry)=>Array.from({length:51},(_,i)=>{
  const prefix=key.startsWith('BSE')?'BSE_FO|':'NSE_FO|';
  return {underlying_key:key, expiry, underlying_spot_price:10002,strike_price:8750+i*50,
    call_options:{instrument_key:prefix+(2*i),market_data:{oi:250000,ltp:13.25},option_greeks:{iv:14,delta:0.5,theta:-2.7,gamma:0.001}},
    put_options:{instrument_key:prefix+(2*i+1),option_greeks:{iv:18}}};
});
let bookFailure=false;
let now=time('09:15:02'), outage=false, invalidIV=false, missingBack=false, forbidden=0;
const realNow=Date.now, originalFetch=globalThis.fetch;
Date.now=()=>now;
const seen=[];
globalThis.fetch=async(url,opts)=>{
  const u=new URL(url);
  if(u.origin!=='https://api.upstox.com') {
    forbidden++;
    throw new Error('Simulated Apps Script, Drive and GitHub outage');
  }
  assert.equal(opts.headers.Authorization,'Bearer fixture');
  assert.equal(opts.redirect,'manual');
  assert.equal(opts.method??'GET','GET');
  seen.push(u.pathname);
  const key=u.searchParams.get('instrument_key'),expiry=u.searchParams.get('expiry_date');
  let data;
  if(u.pathname==='/v2/market/timings/'+day) data=periods;
  else if(u.pathname==='/v2/option/contract') data=dates.flatMap(expiry=>['CE','PE'].map(instrument_type=>({
    expiry, underlying_key:key, weekly:false, instrument_type
  })));
  else if(u.pathname==='/v2/instruments/search') {
    const s=u.searchParams.get('query');
    const prefix=s==='SENSEX'?'BSE_FO|':'NSE_FO|';
    data=dates.map((expiry,i)=>({expiry,instrument_type:'FUT',underlying_key:indices[s],instrument_key:prefix+(3000+i)}));
  } else if(u.pathname==='/v2/market-quote/quotes') {
    if(bookFailure) return new Response('',{status:503});
    const requested=key.split(',');
    assert.ok(requested.length<=250);
    data=Object.fromEntries(requested.map((instrument_token,i)=>[String(i),{instrument_token,
      last_price:100, timestamp:new Date(now-300).toISOString(),last_trade_time:String(now-300000),
      depth:{buy:[{price:99,quantity:2}],sell:[{price:101,quantity:3}]}}]));
  } else {
    assert.equal(u.pathname,'/v2/option/chain');
    assert(Object.values(indices).includes(key));
    if(outage && key===indices.SENSEX && expiry===day) return new Response('',{status:503});
    data=quotes(key,expiry);
    if(missingBack && expiry===dates[1] && key===indices.MIDCPNIFTY) {
      data[25].call_options.option_greeks.iv=0;
      data[25].put_options.option_greeks.iv=0;
    }
    if(invalidIV && expiry===day && key===indices.FINNIFTY) data[25].call_options.option_greeks.iv=0;
  }
  return Response.json({status:'success',data});
};
const run=(at=now)=>runMinute(env,at,(...args)=>captureIndex(env,...args,(...a)=>captureChain(env,...a)));
try {
  await assert.rejects(fetch('https://script.google.com/'),/Simulated/);
  assert.equal(await run(),5);
  assert.equal(seen.length,16);
  assert.equal(forbidden,1,'backup attempted to contact an unavailable dependency');
  for(const sym of symbols) {
    const saved=rows(sym);
    assert.equal(saved.length,2);
    assert.deepEqual(saved.map(r=>r.expiry),dates.slice(0,2));
    assert.equal(saved[0].atm,10000);
    assert.equal(saved[0].received_ms,now);
    assert.equal((saved[0].call_iv+saved[0].put_iv)/2,16);
    assert.equal(JSON.parse(saved[0].strikes).length,41);
  }
  const read=(sym,from,to)=>dbs[sym].prepare('SELECT * FROM iv WHERE minute>=? AND minute<? ORDER BY minute,expiry').all(from,to);
  const opening=recover(day,'09:15','09:15',read);
  for(const sym of symbols) {
    assert.deepEqual(opening.indices[sym].incomplete,[]);
    assert.equal(opening.indices[sym].rows[0].atm_iv,16);
  }
  assert.throws(()=>validate({...rows('SENSEX')[0],atm:9999},'SENSEX',day),/ATM mismatch/);
  assert.throws(()=>recover(day,'10:35','10:04',read),/Invalid range/);
  now+=5000;
  // A replay cannot attest to the original receipt without reading it.
  await assert.rejects(run(),/incomplete/);
  assert.equal(seen.length,26,'reuse the same dated exchange hours and contract listings');
  assert.equal(rows('SENSEX').length,2,'a duplicate event cannot overwrite an existing receipt');
  now+=60000; outage=true; invalidIV=true;
  await assert.rejects(run(),/incomplete/);
  assert.equal(rows('SENSEX').length,3);
  assert.equal(rows('SENSEX','SELECT reason FROM incidents')[0].reason,'broker 503');
  assert.equal(rows('FINNIFTY','SELECT call_iv FROM iv ORDER BY minute DESC,expiry LIMIT 1')[0].call_iv,null);
  assert.equal(rows('MIDCPNIFTY').length,4);
  now+=60000; outage=false; invalidIV=false;
  await run();
  assert.equal(rows('SENSEX').length,5);
  await assert.rejects(run(now-60000),/expired/);
  const recovery=recover(day,'09:15','09:17',read);
  assert.deepEqual(recovery.indices.SENSEX.incomplete,['09:16']);
  assert.deepEqual(recovery.indices.FINNIFTY.incomplete,['09:16']);
  assert.deepEqual(recovery.indices.NIFTY.incomplete,[]);
  assert.equal(recovery.indices.FINNIFTY.rows.find(r=>r.call_iv===null).atm_iv,null);
  now+=60000; missingBack=true;
  assert.equal(await run(),5);
  assert.deepEqual(recover(day,'09:18','09:18',read).indices.MIDCPNIFTY.incomplete,['09:18']);
  assert.equal(rows('MIDCPNIFTY','SELECT reason FROM incidents')[0].reason,'missing IV');
  missingBack=false; invalidIV=true; now+=60000;
  await assert.rejects(run(),/incomplete/);
  invalidIV=false;
  now=time('15:30:04');
  await run();
  for(const sym of symbols) assert.deepEqual(rows(sym).slice(-2).map(r=>r.expiry),dates.slice(1));
  now=time('15:46:00');
  const prior=seen.length;
  assert.equal(await run(),0);
  assert.equal(seen.length,prior);
  const special=[[time('18:00:00'),time('19:00:00')]];
  assert.equal(market(special,time('18:01:00')).cutoff,special[0][1]);
  assert.equal(market([[time('09:15:00'),time('11:00:00')],[time('12:00:00'),time('13:00:00')]],time('11:15:00')),null);
  assert.deepEqual(hours([],day),{NFO:[],BFO:[]});
  now=time('11:00:01'); // Fixture quote timestamps are 300 ms before receipt.
  const session=market(hours(periods,day).NFO,now);
  const check=(d,received=now)=>observation(d,'NIFTY',day,now,received,session);
  const data=quotes(indices.NIFTY,day);
  assert.throws(()=>check(data.filter((_,i)=>i!==25)),/ATM gap/);
  assert.throws(()=>check(data.concat(data[0])),/identity/);
  assert.throws(()=>check(quotes(indices.BANKNIFTY,day)),/identity/);
  assert.throws(()=>check(quotes(indices.NIFTY,dates[1])),/identity/);
  assert.throws(()=>check(data,minuteOf(now)+60000),/late quote/);
  data[25].put_options.instrument_key=data[25].call_options.instrument_key;
  assert.throws(()=>check(data),/keys/);
  assert.equal(forbidden,1);
  const cacheDDL=readFileSync(new URL('../../operations/iv-backup/buffer.sql',import.meta.url),'utf8');
  for(const s of symbols){
    dbs[s].exec(cacheDDL);
    env['EOD_'+s]=env[s];
    dbs[s].prepare("INSERT INTO chains VALUES(1,'old','x',1,1,x'01')").run();
  }
  await run();
  for(const s of symbols){
    const staged=rows(s,'SELECT * FROM chains ORDER BY expiry');
    assert.deepEqual(staged.map(r=>r.expiry),[...dates,'old']);
    assert.equal(staged.at(-1).minute,1,'Capture must preserve unverified legacy rows');
    assert.deepEqual(JSON.parse(gunzipSync(staged[0].payload)),quotes(indices[s],day));
    const books=rows(s,'SELECT * FROM books ORDER BY label');
    assert.equal(books.length,4);
    const ref=JSON.parse(gunzipSync(books.at(-1).payload));
    assert.deepEqual(ref.contracts.slice(2).map(c=>c[2]),dates);
    assert.equal(books.at(-1).expected,5);
    const sample=JSON.parse(gunzipSync(books[0].payload));
    const q=Object.values(sample.quotes)[0];
    assert.equal(sample.contracts[0][2],day);
    assert(usable(q,now));
    assert(!fresh({...q,timestamp:new Date(now+2000).toISOString()},now));
    assert(!usable(q,now+120001));
    assert(!usable({...q,depth:{buy:q.depth.buy,sell:q.depth.buy}},now));
    assert.equal(q.last_trade_time,String(now-300000));
    assert.equal(selectedContracts(s,day,quotes(indices[s],day),10000,true).length,102);
    assert.equal(rows(s,'SELECT * FROM iv WHERE minute='+minuteOf(now)).length,2);
  }
  now+=60000;
  bookFailure=true;
  await run();
  for (const s of symbols) {
    assert.equal(rows(s,'SELECT * FROM chains WHERE minute='+minuteOf(now)).length,3);
    assert.equal(rows(s,'SELECT * FROM books WHERE minute='+minuteOf(now)).length,0);
  }
  bookFailure=false;
  const realTimer=globalThis.setTimeout, getStub=globalThis.fetch, before=now;
  try {
    globalThis.setTimeout=(resolve,delay)=>{now+=delay;resolve();};
    let commits=0;
    const stmt={async run(){if(!commits++)throw Error('D1 reset');return 42;}};
    assert.equal(await saveOnce(stmt),42);
    assert.equal(commits,2);
    await assert.rejects(saveOnce({run(){throw Error('bad schema');}}),/bad schema/);
    // An empty or stale index must remain in the raw response but fail
    // the capture check. Stale futures alone must not discard the index.
    const sampleSession=market(hours(periods,day).NFO,now);
    for(const [clock,mode] of [['11:04:02','empty'],['11:05:02','stale'],['11:06:02','future']]){
      now=time(clock);
      const s='BANKNIFTY', slot=minuteOf(now);
      globalThis.fetch=async(url,opts)=>{
        const res=await getStub(url,opts);
        if(!url.includes('market-quote/quotes'))return res;
        const {data}=await res.json();
        if(data[0].instrument_token!==indices[s])return Response.json({status:'success',data});
        if(mode==='empty')return Response.json({status:'success',data:{}});
        data[mode==='stale'?0:2].timestamp=String(slot-1);
        return Response.json({status:'success',data});
      };
      assert.equal(await captureIndex(env,s,slot,sampleSession,(...args)=>captureChain(env,...args)),mode==='future');
      assert.equal(rows(s,"SELECT * FROM books WHERE label='reference' AND minute="+slot).length,1);
      assert.equal(rows(s,'SELECT * FROM iv WHERE minute='+slot).length,2);
    }
    globalThis.fetch=getStub;
    now=time('11:07:02');
    missingBack=true;
    const s='MIDCPNIFTY', back=dates[1], t=minuteOf(now);
    dbs[s].exec("CREATE TRIGGER reject_iv BEFORE INSERT ON iv WHEN NEW.expiry='"+back+"' BEGIN SELECT RAISE(FAIL,'write failed'); END");
    assert.equal(await captureChain(env,s,back,t,sampleSession,true,false),false);
    dbs[s].exec('DROP TRIGGER reject_iv');
    now+=60000;
    assert.equal(await captureChain(env,s,back,minuteOf(now),sampleSession,true,false),'unpriced');
    missingBack=false;
    assert.equal(await captureChain(env,s,back,minuteOf(now),sampleSession,true,false),false);
    assert.equal(rows(s,'SELECT call_iv FROM iv WHERE minute='+minuteOf(now))[0].call_iv,null);
    // Protect the initial raw chain. A second timed receipt may supply
    // missing IV only at the same ATM with both original instrument keys.
    for (const [clock,change,success,attempts] of [
      ['09:15:02','same',true,2], ['09:16:02','shift',false,2],
      ['09:17:02','key',false,2], ['09:18:56','same',false,1],
      ['09:19:02','late',false,2], ['09:20:02','empty',false,2]]) {
      now=time(clock);
      const slot=minuteOf(now), s='FINNIFTY';
      dbs[s].prepare('DELETE FROM iv WHERE minute=?').run(slot);
      let calls=0;
      globalThis.fetch=async (url,opts)=>{
        if(!url.includes('/option/chain'))return getStub(url,opts);
        const data=quotes(indices[s],day);
        if(++calls===1 || change==='empty')data[25].put_options.option_greeks.iv=0;
        else if(change==='shift')for(const r of data)r.underlying_spot_price=10051;
        else if(change==='key')data[25].call_options.instrument_key='NSE_FO|123456';
        else if(change==='late')now=slot+60000;
        return Response.json({status:'success',data});
      };
      const result=await captureChain(env,s,day,slot,market([[time('09:15:00'),time('15:45:00')]],now),true,true);
      assert.equal(result,success?true:'unpriced',clock);
      assert.equal(calls,attempts);
      const receipt=rows(s,'SELECT * FROM iv WHERE minute='+slot)[0];
      const raw=rows(s,'SELECT * FROM chains WHERE minute='+slot)[0];
      assert.equal(JSON.parse(gunzipSync(raw.payload))[25].put_options.option_greeks.iv,0);
      assert.equal(receipt.put_iv,success?18:null);
      if(success)assert(receipt.requested_ms>raw.received_ms);
    }
    // Replay the 15:35 MIDCPNIFTY far-chain transport failure and an
    // independent failed book request. Successful retries must use new times.
    now=time('15:35:35');
    const slot=minuteOf(now), symbol='MIDCPNIFTY', expiry=dates[2];
    const session=market([[time('09:15:00'),time('15:45:00')]],now);
    const calls={chain:0,book:0}, attempts=[];
    globalThis.fetch=async(url,opts)=>{
      const key=url.includes('option/chain')?'chain':'book';
      attempts.push([key,now]);
      if(++calls[key]===1)throw Error('network down');
      return getStub(url,opts);
    };
    assert.equal(await captureChain(env,symbol,expiry,slot,session,false),true);
    assert.deepEqual(calls,{chain:2,book:2});
    const chainRow=rows(symbol,'SELECT * FROM chains WHERE minute='+slot)[0];
    const bookRow=rows(symbol,'SELECT * FROM books WHERE minute='+slot)[0];
    assert.equal(chainRow.requested_ms,attempts[1][1]);
    assert.equal(bookRow.requested_ms,attempts[3][1]);
    assert(chainRow.requested_ms>attempts[0][1] && bookRow.requested_ms>attempts[2][1]);
    assert.equal(bookRow.fresh,bookRow.expected);
    let errors=0;
    globalThis.fetch=async()=>{errors++;throw Error('offline');};
    assert.equal(await captureChain(env,symbol,dates[1],slot,session,true),false);
    assert.equal(errors,1,'a second expiry cannot consume another chain retry in this minute');
    now=time('15:36:55');
    assert.equal(await captureChain(env,symbol,expiry,minuteOf(now),session,false),false);
    assert.equal(errors,2,'no retry when the minute has too little time');
    for(const status of [401,403,429]){
      now+=60000; now=minuteOf(now)+1000;
      let n=0;
      globalThis.fetch=async()=>{n++;return new Response('',{status});};
      assert.equal(await captureChain(env,symbol,expiry,minuteOf(now),session,false),false);
      assert.equal(n,1,'never retry authorization errors or a rate limit');
    }
  } finally {globalThis.fetch=getStub; globalThis.setTimeout=realTimer; now=before+60000;}
  dbs.SENSEX.exec('DROP TABLE chains');
  await assert.rejects(run(),/incomplete/);
  assert.equal(rows('SENSEX','SELECT * FROM iv WHERE minute='+minuteOf(now)).length,2);
  assert.equal(rows('SENSEX','SELECT * FROM books WHERE minute='+minuteOf(now)).length,4,'a chain storage error must not skip captured books');
  assert.equal(rows('NIFTY','SELECT * FROM chains WHERE minute='+minuteOf(now)).length,3);
  assert.equal(forbidden,1);
  for (const missing of ['NFO','BFO']){
    dbs.NIFTY.exec("DELETE FROM daily WHERE id LIKE '%hours/%'");
    const removed=periods.splice(periods.findIndex(p=>p.exchange===missing),1);
    const ok=[];
    await assert.rejects(runMinute(env,now,async s=>{ok.push(s);return true;}),new RegExp(missing+' hours absent'));
    assert.deepEqual(ok,symbols.filter(s=>(s==='SENSEX')===(missing==='NFO')));
    assert.equal(rows('NIFTY',"SELECT * FROM daily WHERE id LIKE 'partial-hours/%'").length,1);
    periods.push(...removed);
  }
  assert.equal(await runMinute(env,now,async()=>true),5,'restore both segments on the next invocation');
  console.log('PASS: all five indices captured during simulated Google outage. Duplicate, failure isolation, expiry roll and IV validity verified.');
} finally {
  Date.now=realNow;
  globalThis.fetch=originalFetch;
  for(const db of Object.values(dbs)) db.close();
}
