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
async function fixture(symbol,n,width,payloadSize=192,missing=false){
  const files=new Map(),meta=makeDB('schema'),stage=makeDB('buffer');
  const env={[symbol]:d1(meta),['EOD_'+symbol]:d1(stage)},dates=all.slice(0,width);
  const put=(k,v)=>meta.prepare('INSERT OR REPLACE INTO daily VALUES(?,?)').run(k,JSON.stringify(v));
  const hours={NFO:[[start,start+(n-1)*minute]],BFO:[[start,start+(n-1)*minute]]};
  const {slots,cutoff}=schedule(hours,day,symbol);
  put('listed/'+day,dates);put('hours/'+day,hours);
  const body=gzipSync(randomBytes(payloadSize),{level:0});
  const chain=stage.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?)');
  const book=stage.prepare('INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?,?)');
  const iv=meta.prepare('INSERT INTO iv VALUES(?,?,?,?,?,?,?,?,?,?,?,?)');
  for(const t of slots){
    for(const [j,expiry] of dates.entries()){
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
// Full sessions exercise legacy receipts and a realistic compressed payload envelope.
for(const symbol of symbols){
  const width=['NIFTY','SENSEX'].includes(symbol)?9:3;
  const f=await fixture(symbol,391,width,symbol==='NIFTY'?10000:200);
  const t=performance.now(),result=await f.run();
  assert.equal(result.stagedRows,391*(2*width+1));
  assert.equal(result.authorizesDeletion,false);
  assert.equal(result.ivRows,782);
  console.log(symbol,result.stagedRows,'rows',result.rawBytes,'bytes',result.manifestBytes,'manifest bytes',
    Math.round(performance.now()-t),'local verification ms');
  f.close();
}
{
  const f=await fixture('SENSEX',480,9);
  assert.equal((await f.run()).parts,240);
  console.log('480-slot full archive passed. No operational cleanup approval.');
  f.close();
}
const f=await fixture('NIFTY',4,3),{meta,stage}=f;
const bad=gzipSync(randomBytes(192),{level:0});
assert.equal(bad.length,f.body.length);
const expectHold=async fn=>{
  meta.exec('SAVEPOINT test');stage.exec('SAVEPOINT test');
  fn();
  await assert.rejects(f.run());
  meta.exec('ROLLBACK TO test; RELEASE test');stage.exec('ROLLBACK TO test; RELEASE test');
};
for(const [table,label] of [['chains','expiry'],['books','label']]){
  const key=' WHERE minute=? AND '+label+'=?';
  const vals=[start,all[0]];
  await expectHold(()=>stage.prepare('UPDATE '+table+' SET payload=?'+key).run(bad,...vals));
  await expectHold(()=>stage.prepare('UPDATE '+table+' SET received_ms=received_ms+1'+key).run(...vals));
  await expectHold(()=>stage.prepare('DELETE FROM '+table+key).run(...vals));
  // The offline preflight cannot protect against a change after it finishes.
  // Simulate a single atomic transaction that binds every original field.
  const rows=stage.prepare('SELECT * FROM '+table+' ORDER BY minute,'+label).all();
  const cols=Object.keys(rows[0]);
  const sql='DELETE FROM '+table+' WHERE '+cols.map(k=>k+'=?').join(' AND ');
  const del=stage.prepare(sql);
  assert.match(stage.prepare('EXPLAIN QUERY PLAN '+sql).get(...Object.values(rows[0])).detail,/USING PRIMARY KEY/);
  for(const mode of ['overwrite','delete-reinsert']){
    stage.exec('SAVEPOINT restore');
    assert.equal((await f.run()).snapshotMatch,true);
    const victim=rows.at(-1);
    if(mode==='overwrite')stage.prepare('UPDATE '+table+' SET payload=?'+key).run(bad,victim.minute,victim[label]);
    else{
      stage.prepare('DELETE FROM '+table+key).run(victim.minute,victim[label]);
      stage.prepare('INSERT INTO '+table+' VALUES('+cols.map(()=>'?').join(',')+')').run(...Object.values({...victim,payload:bad}));
    }
    stage.exec('SAVEPOINT compare_delete');
    assert.throws(()=>{
      for(const r of rows)if(del.run(...Object.values(r)).changes!==1)throw Error('identity mismatch');
    },/identity mismatch/);
    stage.exec('ROLLBACK TO compare_delete; RELEASE compare_delete');
    assert.equal(stage.prepare('SELECT COUNT(*) AS n FROM '+table).get().n,rows.length);
    await assert.rejects(f.run(),/payload mismatch/);
    stage.exec('ROLLBACK TO restore; RELEASE restore');
  }
}
await expectHold(()=>stage.prepare('UPDATE books SET usable=0 WHERE minute=?').run(start));
await expectHold(()=>stage.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?)').run(start,all[3],'NIFTY',start,start+1,bad));
await expectHold(()=>stage.prepare('INSERT INTO chains VALUES(?,?,?,?,?,?)').run(start-minute,all[0],'NIFTY',start-minute,start-minute+1,bad));
await expectHold(()=>f.put('listed/'+day,all.slice(0,4)));
await expectHold(()=>meta.prepare('UPDATE iv SET call_iv=17 WHERE minute=?').run(start));
await expectHold(()=>meta.prepare('DELETE FROM daily WHERE id=?').run(id+'/0915'));
const original=f.files.get(f.parts.at(-1).name);
f.files.set(f.parts.at(-1).name,Buffer.alloc(original.length));
await assert.rejects(f.run(),/payload mismatch/);
f.files.set(f.parts.at(-1).name,original);
assert((await f.run()).snapshotMatch);
f.close();
const incomplete=await fixture('NIFTY',4,3,160,true);
await assert.rejects(incomplete.run(),/incomplete archive groups/);
incomplete.close();
console.log('PASS source, extra rows, substitutions, tampered catalogue, missing receipt, private bytes, partial groups, races and atomic rollback');

// Run the exact two-minute conditional batch inside a local transaction.
// Original IV remains in a separate database. No statement can target it.
{
  const {sealedBatch}=await import('../../operations/eod-retention/guarded.mjs');
  for(const symbol of symbols){
    const width=['NIFTY','SENSEX'].includes(symbol)?9:3;
    const fixtureDay=await fixture(symbol,2,width);
    const {meta,stage,parts}=fixtureDay;
    const db={prepare:sql=>({bind:(...args)=>({sql,args:args.map(x=>x instanceof ArrayBuffer?Buffer.from(x):x)})})};
    const info={symbol,day,dates:all.slice(0,width),times:[start,start+minute],expiryCutoff:start+minute,
      cutoff:start+24*60*minute,file:parts[0]};
    const read=(table,label,count='')=>stage.prepare('SELECT minute,'+label+',symbol,requested_ms,received_ms,'+
      count+'hex(payload) AS body FROM '+table+' ORDER BY minute,'+label).all();
    const iv=meta.prepare('SELECT * FROM iv ORDER BY minute,expiry').all();
    const chains=read('chains','expiry'), books=read('books','label','expected,received,fresh,usable,');
    const plan=await sealedBatch(db,info,iv,chains,books);
    assert.equal(plan.length,4*(width*2+1));
    const execute=()=>{
      stage.exec('BEGIN');
      try{
        for(const {sql,args} of plan){
          const q=stage.prepare('EXPLAIN QUERY PLAN '+sql).all(...args);
          assert(q.some(r=>r.detail.includes('USING PRIMARY KEY')));
          assert(!q.some(r=>/SCAN (chains|books)/.test(r.detail)));
          const stmt=stage.prepare(sql);
          if(sql.startsWith('SELECT'))assert.equal(stmt.get(...args).verified,1);
          else assert.equal(stmt.run(...args).changes,1);
        }
        stage.exec('COMMIT');
      }catch(e){stage.exec('ROLLBACK');throw e;}
    };
    const last=books.at(-1);
    const where=' WHERE minute=? AND label=?',params=[last.minute,last.label];
    const body=Buffer.from(last.body,'hex');body[body.length-1]^=1;
    stage.prepare('UPDATE books SET payload=?'+where).run(body,...params);
    assert.throws(execute,/malformed JSON/);
    assert.equal(read('chains','expiry').length,chains.length);
    await assert.rejects(sealedBatch(db,info,iv,chains,read('books','label','expected,received,fresh,usable,')),/differ/);
    stage.prepare('UPDATE books SET payload=?'+where).run(Buffer.from(last.body,'hex'),...params);
    stage.prepare('UPDATE books SET usable=0'+where).run(...params);
    assert.throws(execute,/malformed JSON/);
    stage.prepare('UPDATE books SET usable=?'+where).run(last.usable,...params);
    execute();
    assert.equal(read('chains','expiry').length,0);
    assert.equal(read('books','label').length,0);
    assert.deepEqual(meta.prepare('SELECT * FROM iv ORDER BY minute,expiry').all(),iv);
    assert.throws(execute,/malformed JSON/);
    fixtureDay.close();
  }
}
