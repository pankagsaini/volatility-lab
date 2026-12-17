// This reader has no secrets, broker connection, write queries or caller-selected timestamps.
import {gunzipSync} from 'node:zlib';
import {Buffer} from 'node:buffer';
import {check, dateIST, get, minute, schedule, symbols} from '../d1-continuity/archive.mjs';
import {indices} from '../iv-backup/capture.mjs';

const iso=t=>new Date(t).toISOString();
const vix='NSE_INDEX|India VIX';
const fields=(obj,names)=>Object.fromEntries(names.filter(k=>Object.hasOwn(obj,k)).map(k=>[k,obj[k]]));
function price({ltp,volume,oi,prev_oi,close_price,bid_price,ask_price,bid_qty,ask_qty}){
  return {ltp,volume,oi,prev_oi,close_price,bid_price,ask_price,bid_qty,ask_qty};
}
function greeks({iv,delta,gamma,theta,vega,rho,pop}){return {iv,delta,gamma,theta,vega,rho,pop};}
const parse=row=>JSON.parse(gunzipSync(Buffer.from(row.body,'hex'),{maxOutputLength:8000000}).toString());
const event=t=>/^\d{13}$/.test(t)?Number(t):Date.parse(t);

export function cleanChain(rows,book,symbol,expiry,slot) {
  const exchange=symbol==='SENSEX'?'BSE_FO|':'NSE_FO|';
  const byKey=new Map();
  for(const [token,kind,date,k] of book.contracts){
    check(!byKey.has(token) && date===expiry && token.startsWith(exchange));
    byKey.set(token,[kind,k]);
  }
  const output=rows.map(r=>{
    check(r.underlying_key===indices[symbol] && r.expiry===expiry && r.underlying_spot_price>0);
    const {underlying_key,strike_price,underlying_spot_price,pcr}=r;
    const result={underlying_key,expiry,strike_price,underlying_spot_price,pcr};
    for(const side of ['call_options','put_options']){
      const opt=r[side];
      if(!opt)continue;
      const id=opt.instrument_key;
      check(id?.startsWith(exchange));
      const md=price(opt.market_data||{});
      const contract=byKey.get(id);
      if(contract){
        check(contract[0]===(side==='call_options'?'CE':'PE') && contract[1]===r.strike_price);
        byKey.delete(id);
        const q=book.quotes[id];
        if(q && q.instrument_token===id && event(q.timestamp)>=slot && event(q.timestamp)<=book.at){
          const b=q.depth?.buy?.[0],a=q.depth?.sell?.[0];
          Object.assign(md,{quote_timestamp:q.timestamp,quote_source:'Upstox /v2/market-quote/quotes',
            bid_price:b?.price,ask_price:a?.price,bid_qty:b?.quantity,ask_qty:a?.quantity,
            last_trade_time:q.last_trade_time});
        }
      }
      result[side]={instrument_key:id,market_data:md,option_greeks:greeks(opt.option_greeks||{})};
    }
    return result;
  });
  check(!byKey.size);
  return output;
}

async function bookAt(db,t,label,symbol){
  const row=await db.prepare('SELECT symbol,received_ms,hex(payload) AS body FROM books WHERE minute=? AND label=?')
    .bind(t,label).first();
  check(row?.symbol===symbol);
  const data=parse(row);
  data.at=data.batches.at(-1)[3]??row.received_ms;
  check(row.received_ms>=t && row.received_ms<=data.at && data.at<t+minute);
  return data;
}

export async function chainAt(env,symbol,expiry,slot,cutoff) {
  const db=env['EOD_'+symbol];
  const [row,book]=await Promise.all([
    db.prepare('SELECT symbol,requested_ms,received_ms,hex(payload) AS body FROM chains WHERE minute=? AND expiry=?')
      .bind(slot,expiry).first(),bookAt(db,slot,expiry,symbol)]);
  check(row?.symbol===symbol && row.requested_ms>=slot && row.received_ms<slot+minute);
  const rows=parse(row);
  // The private writer already validated the ATM bracket before storing
  // the envelope. Verify the public projection without re-sorting the chain.
  check(rows.length && (expiry>dateIST(slot) || (expiry===dateIST(slot) && row.received_ms<cutoff)));
  const strikes=new Set();
  for(const r of rows){
    check(r.strike_price>0 && !strikes.has(r.strike_price));
    strikes.add(r.strike_price);
  }
  const data=cleanChain(rows,book,symbol,expiry,slot);
  return JSON.stringify({label:symbol+'|'+expiry,chain_retrieved_at:iso(row.received_ms),
    retrieved_at:iso(Math.max(row.received_ms,book.at)),data});
}

export function reference(book,symbol,futures,slot) {
  const data={};
  for(const id of [indices[symbol],vix,...futures.map(f=>f.instrument_key)]){
    const q=book.quotes[id];
    if(!q || q.instrument_token!==id || !(event(q.timestamp)>=slot && event(q.timestamp)<=book.at))continue;
    const quote=fields(q,['instrument_token','timestamp','last_price','last_trade_time','oi','volume']);
    if(q.depth)quote.depth=Object.fromEntries(['buy','sell'].map(k=>[k,(q.depth[k]||[]).slice(0,1)
      .map(x=>fields(x,['quantity','price']))]));
    data[id]=quote;
  }
  check(data[indices[symbol]]?.last_price>0);
  return {label:'quotes',retrieved_at:iso(book.at),data};
}

export async function latest(env,symbol,read,now=Date.now()){
  check(symbols.includes(symbol));
  const db=env['EOD_'+symbol],meta=env[symbol];
  const slot=await db.prepare('SELECT minute FROM chains ORDER BY minute DESC LIMIT 1').first('minute');
  check(Number.isSafeInteger(slot) && slot<=now);
  const day=dateIST(slot);
  const [hours,dates,catalogue,book]=await Promise.all([
    get(env.NIFTY,'hours/'+day),get(meta,'listed/'+day),get(meta,'futures/'+day),bookAt(db,slot,'reference',symbol)]);
  const {slots,cutoff}=schedule(hours,day,symbol);
  check(slots.includes(slot));
  const eligible=d=>d>day || (d===day && slot<cutoff);
  const expiries=dates.filter(eligible);
  check(expiries.length && expiries.length<=9);
  const futures=catalogue.filter(([,type,d])=>type==='FUT'&&eligible(d))
    .map(([instrument_key,,expiry])=>({instrument_key,expiry}));
  const quotes=reference(book,symbol,futures,slot);
  const records=await Promise.all(expiries.map(d=>read(symbol,d,slot,cutoff)));
  const series=[];
  if(expiries[0]===day){
    const rows=await meta.prepare('SELECT minute,received_ms,atm,call_iv,put_iv FROM iv WHERE minute BETWEEN ? AND ? AND expiry=? ORDER BY minute')
      .bind(slots[0],slot,day).all();
    for(const r of rows.results)if(r.received_ms>=r.minute && r.received_ms<r.minute+minute && r.atm>0)
      series.push([r.received_ms,r.atm,r.call_iv>0&&r.put_iv>0?(r.call_iv+r.put_iv)/2:null]);
  }
  const periods=hours[symbol==='SENSEX'?'BFO':'NFO'].map(([start,end])=>({start,end}));
  const session={start:slots[0],end:slots.at(-1),windows:periods};
  const header=JSON.stringify({schema:1,via:'Cloudflare',symbol,day,slot,session,expiries,futures,quotes,series});
  return header.slice(0,-1)+',"records":['+records.join(',')+']}';
}

export function route(request){
  const u=new URL(request.url);
  const s=u.pathname.slice(4);
  return request.method==='GET' && !u.search && u.pathname==='/v1/'+s && symbols.includes(s)?s:null;
}
