// Offline post-export preflight. No provider, D1, mutation or cleanup entry point.
// Usage: node scripts/verify_staged_archive.mjs DAY SYMBOL meta.sqlite stage.sqlite archive-directory
// The plain local SQLite copies must be from the same session. Also supply
// NIFTY's hours row for this day in the final argument when the index differs.
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,statSync} from 'node:fs';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {clock,dateIST,digest,frame,minute,schedule,symbols} from '../operations/d1-continuity/archive.mjs';

function requireProof(ok,reason){if(!ok)throw new Error(reason);}
const readJSON=(db,key)=>{
  const row=db.prepare('SELECT data FROM daily WHERE id=?').get(key);
  requireProof(row,'metadata absent');
  return JSON.parse(row.data);
};
const hex=/^[a-f0-9]{64}$/;
export async function verifyStaging({day,symbol,meta,stage,hoursDB=meta,load}){
  requireProof(symbols.includes(symbol)&&/^\d{4}-\d\d-\d\d$/.test(day),'identity');
  const start=Date.parse(day+'T00:00:00+05:30');
  requireProof(Number.isSafeInteger(start)&&dateIST(start)===day,'invalid date');
  const id='d1-export/v1/'+day, state=readJSON(meta,id), {receipt}=state;
  const dates=readJSON(meta,'listed/'+day);
  requireProof(Array.isArray(dates)&&dates.length>0&&dates.length<=(['NIFTY','SENSEX'].includes(symbol)?9:3)
    &&dates.every((d,i)=>/^\d{4}-\d\d-\d\d$/.test(d)&&d>=day&&(!i||dates[i-1]<d)&&
        new Date(d).toISOString().slice(0,10)===d)&&dates.at(-1)>day,'catalogue');
  const {slots,cutoff}=schedule(readJSON(hoursDB,'hours/'+day),day,symbol);
  requireProof(state.done===true&&state.expected===slots.length&&state.next===slots.length&&slots.length<=480
    &&hex.test(receipt?.hash)&&receipt.name===day+'-'+symbol+'-manifest-'+receipt.hash+'.json','unsealed');
  const rows=meta.prepare('SELECT id,data FROM daily WHERE id>=? AND id<? ORDER BY id LIMIT 241').all(id+'/',id+'0');
  requireProof(rows.length>0&&rows.length<=240,'receipt count');
  const files=rows.map(r=>JSON.parse(r.data));
  const manifest=Buffer.from(JSON.stringify({day,symbol,source:'Upstox via Cloudflare',slots,files}));
  requireProof(manifest.length===receipt.size&&await digest(manifest)===receipt.hash&&
    manifest.equals(await load(receipt.name,manifest.length)),'manifest mismatch');
  const iv=meta.prepare('SELECT * FROM iv WHERE minute BETWEEN ? AND ? ORDER BY minute,expiry');
  const chains=stage.prepare('SELECT minute,expiry,symbol,requested_ms,received_ms,hex(payload) AS body FROM chains WHERE minute BETWEEN ? AND ? ORDER BY minute,expiry');
  const books=stage.prepare('SELECT minute,label,symbol,requested_ms,received_ms,expected,received,fresh,usable,hex(payload) AS body FROM books WHERE minute BETWEEN ? AND ? ORDER BY minute,label');
  let count=0,offset=0,rawBytes=0,partial=0,ivRows=0;
  for(const [i,file] of files.entries()){
    const n=file?.stats?.expected, part=slots.slice(offset,offset+n);
    requireProof(Number.isInteger(n)&&n>0&&n<=4&&part.length===n&&hex.test(file.hash)&&
      Number.isSafeInteger(file.size)&&file.size>0&&file.size<4900000&&
      file.name===day+'-'+symbol+'-'+clock(part[0])+'-'+file.hash+'.vl1'&&rows[i].id===id+'/'+clock(part[0]),'part identity');
    const read=q=>q.all(part[0],part.at(-1));
    const a=read(iv),c=read(chains),b=read(books);
    for(const row of [...a,...c,...b]){
      const label=row.label??row.expiry;
      requireProof(part.includes(row.minute)&&row.symbol===symbol&&
        (row.label==='reference'||(dates.includes(label)&&(label>day||row.minute<cutoff))),'unexpected row');
    }
    // The frame routine is the exact production serializer, including gzip bytes,
    // insertion order, original broker clocks, complete IV set and session boundary.
    const rebuilt=await frame(symbol,day,dates,part,cutoff,a,c,b);
    requireProof(rebuilt.hash===file.hash&&rebuilt.bytes.length===file.size&&
      JSON.stringify(rebuilt.stats)===JSON.stringify(file.stats)&&
      rebuilt.bytes.equals(await load(file.name,file.size)),'payload mismatch');
    requireProof(!Object.hasOwn(file,'k2')||file.k2===part.map(clock).join(',')+'/'+clock(cutoff)+'/'+dates.join(',')+'/'+
      (Number(file.stats.chains===n)+2*Number(file.stats.books===n)),'inventory mismatch');
    if(file.stats.chains!==n||file.stats.books!==n)partial++;
    count+=c.length+b.length;ivRows+=a.length;offset+=n;rawBytes+=file.size;
  }
  requireProof(offset===slots.length,'missing slots');
  const dayCount=(db,table)=>db.prepare('SELECT COUNT(*) AS n FROM '+table+' WHERE minute>=? AND minute<?').get(start,start+1440*minute).n;
  requireProof(dayCount(stage,'chains')+dayCount(stage,'books')===count&&dayCount(meta,'iv')===ivRows,'outside session');
  // Partial archives can be audited. They must never qualify for full removal.
  requireProof(partial===0,'incomplete archive groups');
  return {day,symbol,parts:files.length,slots:slots.length,ivRows,stagedRows:count,rawBytes,manifestBytes:manifest.length,
    snapshotMatch:true,authorizesDeletion:false};
}

if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href){
  const [day,symbol,metaFile,stageFile,folder,hoursFile]=process.argv.slice(2);
  const dbs=[];
  try{
    const open=f=>{const db=new DatabaseSync(f,{readOnly:true});dbs.push(db);db.exec('PRAGMA query_only=ON; BEGIN');return db;};
    const meta=open(metaFile),stage=open(stageFile),hoursDB=hoursFile?open(hoursFile):meta;
    const load=(name,size)=>{
      const path=join(folder,name);
      requireProof(statSync(path).size===size,'size');
      return readFileSync(path);
    };
    console.log(JSON.stringify(await verifyStaging({day,symbol,meta,stage,hoursDB,load})));
  }catch{
    console.error('HOLD. Missing, damaged, incomplete or inconsistent offline evidence.');
    process.exitCode=1;
  }finally{for(const db of dbs)db.close();}
}
