import assert from 'node:assert/strict';
import {route,cleanChain,reference} from '../../operations/desk-reader/latest.mjs';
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
  const data=cleanChain([r],book,s,expiry,slot);
  assert.equal(data[0].call_options.market_data.bid_price,6);
  const quotes=reference(book,s,[],slot);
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
  assert.equal(doc.capture_source,'Cloudflare');
  assert.equal(doc.records.length,names.length+1);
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
