// No provider, persistence, credentials, or mutation of the input evidence.
import {strict as assert} from 'node:assert';
import {DatabaseSync} from 'node:sqlite';
import {gzipSync} from 'node:zlib';
import {readFileSync} from 'node:fs';
import {randomBytes} from 'node:crypto';
import {verifyStaging} from '../../scripts/verify_staged_archive.mjs';
import {clock,minute,symbols,schedule,digest,block} from '../../operations/d1-continuity/archive.mjs';
const day='2026-12-17',id='d1-export/v1/'+day;
const start=Date.parse(day+'T09:15:00+05:30');
const all=['2026-12-22','2026-12-24','2026-12-29','2026-12-31','2027-01-05','2027-01-12','2027-01-19','2027-01-25','2027-02-02'];
function makeDB(name){
  const db=new DatabaseSync(':memory:');
  db.exec(readFileSync(new URL('../../operations/iv-backup/'+name+'.sql',import.meta.url),'utf8'));
  return db;
}
const d1=db=>({prepare:q=>({bind:(...args)=>({all:()=>({success:true,results:db.prepare(q).all(...args)})})})});
export async function fixture(symbol,n,width,payloadSize=192,missing=false,listed=all){
  const files=new Map(),meta=makeDB('schema'),stage=makeDB('buffer');
  const env={[symbol]:d1(meta),['EOD_'+symbol]:d1(stage)},dates=listed.slice(0,width);
  const put=(k,v)=>meta.prepare('INSERT OR REPLACE INTO daily VALUES(?,?)').run(k,JSON.stringify(v));
  const hours={NFO:[[start,start+(n-1)*minute]],BFO:[[start,start+(n-1)*minute]]};
  const {slots,cutoff}=schedule(hours,day,symbol);
  put('listed/'+day,dates);put('hours/'+day,hours);
  const body=gzipSync(randomBytes(payloadSize),{level:0});
  const chain=stage.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?)');
  const book=stage.prepare('INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?,?)');
  const iv=meta.prepare('INSERT INTO iv VALUES(?,?,?,?,?,?,?,?,?,?,?,?)');
  for(const t of slots){
    for(const [j,expiry] of dates.filter(d=>d>day || t<cutoff).entries()){
      if(j<2)iv.run(t,expiry,symbol,t+2,t+7,100,100,'C','P',14,16,'[]');
      chain.run(t,expiry,symbol,t+2,t+7,body);
      if(!missing||t!==start||j!==0)book.run(t,expiry,symbol,t+9,t+15,1,1,1,1,body);
    }
    book.run(t,'reference',symbol,t+9,t+15,1,1,1,1,body);
  }
  const parts=[];
  for(let i=0;i<n;i+=2){
    const times=slots.slice(i,i+2),{hash,stats,bytes}=await block(env,symbol,day,dates,times,cutoff);
    const name=day+'-'+symbol+'-'+clock(times[0])+'-'+hash+'.vl1';
    const part={name,hash,size:bytes.length,stats};
    parts.push(part);files.set(name,bytes);put(id+'/'+clock(times[0]),part);
  }
  const manifest=Buffer.from(JSON.stringify({day,symbol,source:'Upstox via Cloudflare',slots,files:parts}));
  const hash=await digest(manifest),name=day+'-'+symbol+'-manifest-'+hash+'.json';
  files.set(name,manifest);put(id,{expected:n,done:true,next:n,receipt:{name,hash,size:manifest.length}});
  return {meta,stage,body,files,put,manifest,parts,run:()=>verifyStaging({day,symbol,stage,meta,load:name=>files.get(name)}),
    close(){stage.close();meta.close();}};
}
