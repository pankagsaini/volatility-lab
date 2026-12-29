// D1 is the source of the archive. No market requests and no public route.
import {Buffer} from 'node:buffer';
export const symbols = ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'];
export const minute = 60000;
export const dateIST = t => new Date(t+19800000).toISOString().slice(0,10);
export const clock = t => new Date(t+19800000).toISOString().slice(11,16).replace(':','');
export function check(ok,msg='Invalid evidence') { if (!ok) throw Error(msg); }
export const get = async (db,id) => {
  const row=await db.prepare('SELECT data FROM daily WHERE id=?').bind(id).first();
  return row ? JSON.parse(row.data) : null;
};
// One indexed request. Parse values only when their individual checks run.
export async function dailyRows(db,keys){
  const query='SELECT '+keys.map((_,i)=>'(SELECT data FROM daily WHERE id=?) AS v'+i).join(',');
  const row=await db.prepare(query).bind(...keys).first();
  check(row,'D1 unavailable');
  return id=>{
    const i=keys.indexOf(id);
    check(i>=0 && Object.hasOwn(row,'v'+i),'Unrequested key');
    return row['v'+i]===null?null:JSON.parse(row['v'+i]);
  };
}
export const put = (db,id,value) => db.prepare('INSERT INTO daily(id,data) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data')
  .bind(id,JSON.stringify(value)).run();
export function schedule(hours,day,symbol) {
  const windows=hours?.[symbol==='SENSEX'?'BFO':'NFO'];
  check(windows?.length,'Missing segment');
  const slots=[];
  for (const [i,[from,to]] of windows.entries()) {
    check(Number.isSafeInteger(from)&&Number.isSafeInteger(to)&&from%minute===0&&to%minute===0&&
      from<to&&dateIST(from)===day&&dateIST(to)===day&&(!i||from>windows[i-1][1]));
    for(let t=from;t<to+(i===windows.length-1?minute:0);t+=minute) slots.push(t);
  }
  const cutoff=clock(slots[0])==='0915'?Math.min(slots.at(-1),Date.parse(day+'T15:30:00+05:30')):slots.at(-1);
  return {slots,cutoff};
}
export function quality(symbol,day,dates,times,cutoff,iv,chains,books) {
  check(dates?.length && dates.every((d,i)=>d>=day&&(!i||d>dates[i-1])),'No expiry catalogue');
  const keys=(rows,field)=>new Map(rows.map(r=>[r.minute+'/'+r[field],r]));
  const price=keys(iv,'expiry'),chain=keys(chains,'expiry'),book=keys(books,'label');
  const counters={expected:times.length,chains:0,books:0,front:0,full:0,missing:[]};
  for(const t of times) {
    const active=dates.filter(d=>d>day||t<cutoff);
    check(active.length,'Empty active set');
    const x=price.get(t+'/'+active[0]);
    const ok=!!x && x.call_iv>0 && x.put_iv>0 && x.call_key!==x.put_key &&
      x.spot>0 && x.atm>0 && x.received_ms>=t && x.received_ms<t+minute && x.symbol===symbol;
    const c=active.every(d=>chain.has(t+'/'+d));
    const b=[...active,'reference'].every(d=>book.has(t+'/'+d));
    counters.chains+=Number(c);
    counters.books+=Number(b);
    counters.front+=Number(ok);
    counters.full+=Number(b&&c&&ok);
    if(!(ok&&c&&b))counters.missing.push([clock(t),!ok,!c,!b]);
  }
  return counters;
}
export async function digest(bytes) {
  return Buffer.from(await crypto.subtle.digest('SHA-256',bytes)).toString('hex');
}
// One JSON header line, followed by the original gzip members in header order.
// Offsets are relative to the first byte following the newline.
export function frameParts(symbol,day,dates,times,cutoff,iv,chains,books) {
  const parts=[],entries=[];
  let offset=0;
  for (const [kind,rows] of [['chain',chains],['book',books]]) {
    for(const row of rows) {
      const {body,...meta}=row;
      check(meta.symbol===symbol && times.includes(meta.minute) && meta.minute<=meta.requested_ms &&
        meta.requested_ms<=meta.received_ms && meta.received_ms<meta.minute+minute);
      const bytes=Buffer.from(body,'hex');
      check(bytes.length*2===body.length && bytes[0]===31 && bytes[1]===139,'Invalid gzip');
      entries.push({...meta,kind,offset,size:bytes.length});
      parts.push(bytes);offset+=bytes.length;
    }
  }
  check(iv.every(r=>r.symbol===symbol && times.includes(r.minute)),'Invalid IV');
  const stats=quality(symbol,day,dates,times,cutoff,iv,chains,books);
  const header={schema:1,broker:'Upstox',via:'Cloudflare',symbol,day,times,dates,cutoff,stats,iv,entries};
  const first=Buffer.from(JSON.stringify(header)+'\n');
  const size=first.length+offset;
  check(size<4900000,'Oversized archive');
  return {segments:[first,...parts],size,stats};
}

// The exporter needs the complete file. Retention only needs its exact digest.
export async function frame(symbol,day,dates,times,cutoff,iv,chains,books) {
  const {segments,size,stats}=frameParts(symbol,day,dates,times,cutoff,iv,chains,books);
  const bytes=Buffer.concat(segments,size);
  return {bytes,hash:await digest(bytes),stats};
}
export async function block(env,symbol,day,dates,times,cutoff) {
  const db=env['EOD_'+symbol];
  const rows=async (source,columns,suffix)=>{
    const q=source.prepare('SELECT '+columns+' WHERE minute BETWEEN ? AND ? ORDER BY minute,'+suffix);
    const out=await q.bind(times[0],times.at(-1)).all();
    check(out.success,'D1 unavailable');
    return out.results.filter(r=>times.includes(r.minute));
  };
  const [iv,chains,books]=await Promise.all([
    rows(env[symbol],'* FROM iv','expiry'),
    rows(db,'minute,expiry,symbol,requested_ms,received_ms,hex(payload) AS body FROM chains','expiry'),
    rows(db,'minute,label,symbol,requested_ms,received_ms,expected,received,fresh,usable,hex(payload) AS body FROM books','label')
  ]);
  return frame(symbol,day,dates,times,cutoff,iv,chains,books);
}
