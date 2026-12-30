import assert from 'node:assert/strict';
import {route,cleanChain,reference,latest} from '../../operations/desk-reader/latest.mjs';
import {gzipSync} from 'node:zlib';
import {indices} from '../../operations/iv-backup/capture.mjs';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const reader=vm.runInThisContext(readFileSync('docs/scripts/d1-feed.js','utf8')+';D1Feed');

const day='2026-12-17',expiry='2026-12-29',slot=Date.parse(day+'T10:00:00+05:30');
const time=t=>new Date(slot+t).toISOString();
const keys=Object.keys(indices);
const spec={};
function row(s){
  const prefix=s==='SENSEX'?'BSE_FO|':'NSE_FO|';
  const book={quotes:{},contracts:[],at:slot+300};
  const r={strike_price:100,underlying_key:indices[s],underlying_spot_price:100,expiry,private:'secret'};
  for(const [side,kind] of [['call_options','CE'],['put_options','PE']]){
    const id=prefix+kind;
    r[side]={instrument_key:id,market_data:{ltp:7,private:'secret'},option_greeks:{iv:13}};
    book.contracts.push([id,kind,expiry,100]);
    book.quotes[id]={instrument_token:id,timestamp:time(150),depth:{buy:[{quantity:50,price:6}],sell:[{quantity:50,price:8}]}};
  }
  book.quotes[indices[s]]={instrument_token:indices[s],timestamp:time(200),last_price:100,private:'secret'};
  book.batches=[[slot,slot+300,2,slot+300]];
  const data=cleanChain([r],book,s,expiry,slot);
  assert.equal(data[0].call_options.market_data.bid_price,6);
  const quotes=reference({...book,contracts:[[indices[s],'INDEX',null,null]],batches:[[slot,slot+300,1,slot+300]]},s,[],slot);
  const records=[{label:s+'|'+expiry,chain_retrieved_at:time(120),retrieved_at:time(300),data}];
  const session={start:slot,end:slot+60000,windows:[{start:slot,end:slot+60000}]};
  spec[s]={contracts:{[expiry]:{weekly:false,lot_size:50}},option_lot_sizes:{[expiry]:50}};
  return {schema:1,via:'Cloudflare',symbol:s,day,slot,session,expiries:[expiry],futures:[],records,quotes};
}
for(const s of keys)assert.equal(route(new Request('https://example.com/v1/'+s)),s);
for(const path of ['/','/v1/NIFTY?day=2026-12-15','/v1/UNKNOWN','/v1/NIFTY/archive'])
  assert.equal(route(new Request('https://example.com'+path)),null);
assert.equal(route(new Request('https://example.com/v1/NIFTY',{method:'POST'})),null);
for(const [group,names] of Object.entries(reader.groups)){
  const rows=names.map(row);
  const doc=reader.combine(group,rows,spec,slot+1000);
  const staggered=structuredClone(rows);
  staggered.at(-1).quotes.retrieved_at=time(6100);
  const mixed=reader.combine(group,staggered,spec,slot+6500);
  const batchQuotes=mixed.records.find(r=>r.label==='quotes');
  assert.equal(mixed.retrieved_at,time(6100));
  assert.equal(batchQuotes.receivedBySymbol[names[0]],rows[0].quotes.retrieved_at);
  assert.equal(batchQuotes.receivedBySymbol[names.at(-1)],time(6100));
  assert.equal(doc.capture_source,'Cloudflare');
  assert.equal(doc.records.length,names.length+1);
  const partial=structuredClone(spec);
  partial[names[0]].option_expiries=[day,expiry];
  assert.throws(()=>reader.combine(group,rows,partial,slot+1000));
  if(group==='secondary'){
    const today=structuredClone(spec);
    const extra='2026-12-24', research={indices:{SENSEX:{
      listing_day:'2026-12-18',contracts:{[extra]:{weekly:true,lot_size:20}}
    }}};
    const listing=()=>reader.listingFor(group,day,today,research);
    assert.deepEqual(reader.combine(group,rows,listing(),slot+1000),doc);
    assert(!Object.hasOwn(today.SENSEX.contracts,extra));
    for(const d of [day,'2026-12-16',null,'2026-02-30']){
      research.indices.SENSEX.listing_day=d;
      assert.throws(()=>reader.combine(group,rows,listing(),slot+1000));
    }
    research.indices.SENSEX.listing_day='2026-12-18';
    today.SENSEX.option_expiries=[extra,expiry];
    assert.throws(()=>reader.combine(group,rows,listing(),slot+1000));
    delete today.SENSEX.option_expiries;
    delete today.SENSEX.contracts[expiry];
    research.indices.SENSEX.contracts[expiry]=spec.SENSEX.contracts[expiry];
    assert.throws(()=>reader.combine(group,rows,listing(),slot+1000));
  }
  const originalNow=Date.now;
  let calls=0;
  try{
    Date.now=()=>slot+1000;
    // On a fresh tab a fast feed must not discard a catalogue already
    // in flight, or substitute a second snapshot to recover contract sizes.
    let delivered;
    const pending=new Promise(resolve=>setImmediate(()=>{
      if(group==='primary')reader.remember(group,{provider:'Upstox',catalogue:{indices:spec}});
      else delivered={indices:spec};
      resolve();
    }));
    globalThis.fetch=async url=>{
      calls++;
      return {ok:true,json:async()=>rows.find(r=>url.endsWith('/'+r.symbol))};
    };
    const first=await reader.latest(group,null,()=>assert.fail('premature fallback'),()=>delivered,null,pending);
    assert.deepEqual(first,doc);
    reader.remember(group,{provider:'Upstox',catalogue:{indices:spec}});
    const get=()=>reader.latest(group,null,()=>assert.fail('unexpected fallback'));
    const burst=await Promise.all(Array.from({length:256},get));
    for(const result of burst)assert.deepEqual(result,burst[0]);
    Date.now=()=>slot+31000;
    await get();
    assert.equal(calls,names.length);
  }finally{Date.now=originalNow;}
  assert(!JSON.stringify(doc).includes('secret'));
  assert.throws(()=>reader.combine(group,rows,spec,slot+130000));
  assert.throws(()=>reader.combine(group,rows.slice(1),spec,slot+1000));
  rows[0].slot+=60000;
  assert.throws(()=>reader.combine(group,rows,spec,slot+1000));
  globalThis.fetch=async()=>{throw Error('outage');};
  const fallback=await reader.latest(group,null,async()=>({google:true}));
  assert.equal(fallback.google,true);
}
console.log('All five indices passed source, age, session, allowlist, redaction and Google fallback tests.');

// Futures discovery can return fewer than three confirmed contracts,
// leaving no cached catalogue. Never project an unverified future.
{
  const s='BANKNIFTY', id=indices[s], at=slot+100;
  let previous=[expiry,'2027-01-25'];
  const daily={['hours/'+day]:{NFO:[[slot,slot+60000]]},['listed/'+day]:[expiry]};
  const book={contracts:[[id,'INDEX',null,null]],batches:[[slot,at,1,at]],
    quotes:{[id]:{instrument_token:id,last_price:100,timestamp:at}}};
  const db={prepare(sql){return {first:async()=>slot,bind:key=>({first:async()=>{
    if(sql.includes('FROM books'))return {symbol:s,received_ms:at,body:gzipSync(JSON.stringify(book)).toString('hex')};
    if(sql.includes('id>=?'))return JSON.stringify(previous);
    return daily[key]?{data:JSON.stringify(daily[key])}:null;
  }})};}};
  const read=()=>latest({NIFTY:db,BANKNIFTY:db,EOD_BANKNIFTY:db},s,async()=>'{}',at);
  const result=JSON.parse(await read());
  assert.deepEqual(result.futures,[]);
  assert.deepEqual(result.expiries,[expiry]);
  assert.equal(result.quotes.data[id].last_price,100);
  previous=[day,expiry];
  await assert.rejects(read(),/Invalid evidence/);
}

for(const size of [250,251,252]){
  const data=[],contracts=[],quotes={};
  for(let i=0;i<size;i++){
    const id='NSE_FO|'+(500+i),k=100+Math.floor(i/2);
    if(i%2===0)data.push({expiry,underlying_key:indices.NIFTY,underlying_spot_price:100,strike_price:k});
    data.at(-1)[i%2?'put_options':'call_options']={instrument_key:id,option_greeks:{iv:13}};
    contracts.push([id,i%2?'PE':'CE',expiry,k]);
    quotes[id]={instrument_token:id,timestamp:time(i>=250?2000:850)};
  }
  const batches=[[slot+250,slot+500,250,slot+900]];
  if(size>250)batches.push([slot+1000,slot+2200,size-250,slot+2200]);
  const project=()=>cleanChain(data,{contracts,quotes,batches,at:batches.at(-1)[3]},'NIFTY',expiry,slot);
  assert.equal(project()[0].call_options.market_data.quote_timestamp,time(850));
  quotes[contracts[0][0]].timestamp=time(851);
  assert.equal(project()[0].call_options.market_data.quote_timestamp,undefined);
  assert.equal(project()[0].call_options.option_greeks.iv,13);
  data.at(-1).underlying_spot_price=101;
  assert.throws(project);
}
