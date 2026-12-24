// Byte comparison for a sealed two-minute part. The caller must first verify
// the complete manifest, day, segment, expiry catalogue, age and visit limits.
import {Buffer} from 'node:buffer';
import {check,clock,dateIST,frame,minute,symbols} from '../d1-continuity/archive.mjs';

const fields={
  chains:['minute','expiry','symbol','requested_ms','received_ms'],
  books:['minute','label','symbol','requested_ms','received_ms','expected','received','fresh','usable']
};
export function guardRow(db,table,row,cutoff){
  check(Object.hasOwn(fields,table) && Number.isSafeInteger(row.minute) && row.minute<cutoff);
  const columns=fields[table], key=columns[1], payload=Buffer.from(row.body,'hex');
  check(payload.length>0 && payload.length*2===row.body.length && payload.length<=500000);
  // Evaluated even for a disappeared key. Invalid JSON aborts the whole D1
  // batch on any mismatch. Use a bound blob, never a payload in SQL text.
  const where=columns.map(k=>k+'=?').join(' AND ');
  const guard=db.prepare('SELECT CASE WHEN EXISTS(SELECT 1 FROM '+table+
    ' WHERE '+where+' AND payload=?) THEN 1 ELSE json(?) END AS verified')
    .bind(...columns.map(k=>row[k]),Uint8Array.from(payload).buffer,'changed archive row');
  const del=db.prepare('DELETE FROM '+table+' WHERE minute=? AND '+key+'=? AND symbol=? AND minute<?')
    .bind(row.minute,row[key],row.symbol,cutoff);
  return [guard,del];
}

export async function sealedBatch(db,{symbol,day,dates,times,expiryCutoff,cutoff,file},iv,chains,books){
  check(symbols.includes(symbol) && times.length>0 && times.length<=2 &&
    times.every((t,i)=>dateIST(t)===day && Number.isSafeInteger(t) && t%minute===0 &&
      t<cutoff && (!i || t>times[i-1])) && Number.isSafeInteger(cutoff) &&
    Number.isSafeInteger(expiryCutoff) && dates.length<= (['NIFTY','SENSEX'].includes(symbol)?9:3));
  const rebuilt=await frame(symbol,day,dates,times,expiryCutoff,iv,chains,books);
  check(file.name===day+'-'+symbol+'-'+clock(times[0])+'-'+rebuilt.hash+'.vl1' &&
    file.hash===rebuilt.hash && file.size===rebuilt.bytes.length &&
    JSON.stringify(file.stats)===JSON.stringify(rebuilt.stats),'Staged bytes differ from export');
  const active=t=>dates.filter(d=>d>day || t<expiryCutoff);
  const keys=(rows,field)=>rows.map(r=>r.minute+'/'+r[field]);
  const guards=[],deletes=[];
  for(const [table,rows] of [['chains',chains],['books',books]]){
    if(rebuilt.stats[table]!==times.length)continue;
    const expected=times.flatMap(t=>(table==='chains'?active(t):[...active(t),'reference']).map(k=>t+'/'+k));
    check(JSON.stringify(keys(rows,fields[table][1]))===JSON.stringify(expected),'Changed key inventory');
    for(const row of rows){
      const [g,d]=guardRow(db,table,row,cutoff);
      guards.push(g);deletes.push(d);
    }
  }
  check(deletes.length<=38);
  return [...guards,...deletes];
}
