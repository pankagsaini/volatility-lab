/* Read private ZIPs locally, one window and one verified member at a time. */
importScripts('../vendor/fflate.js','trading-sessions.js','rolling-replay.js');
const ids={NIFTY:13,BANKNIFTY:25,SENSEX:51,FINNIFTY:27,MIDCPNIFTY:442};
const positive=RollingReplay.positive;
const decoder=new TextDecoder();
const windowName=/^(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.zip$/;
function unpack(bytes,name) {
  let count=0;
  const files=fflate.unzipSync(bytes,{filter:item=>{
    if (item.name!==name) return false;
    if (++count>1 || item.originalSize>100_000_000) throw Error('Invalid archive member '+name);
    return true;
  }});
  if (!files[name]) throw Error('Missing archive member '+name);
  return files[name];
}
async function member(bytes,manifest,key) {
  const raw=unpack(bytes,key+'.json');
  const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw)),b=>b.toString(16).padStart(2,'0')).join('');
  if (sha!==manifest.sha256[key]) throw Error('Checksum mismatch for '+key);
  return JSON.parse(decoder.decode(raw));
}
function timestamp(raw) {
  const sec=typeof raw==='number' && raw>=1e12 ? raw/1000 : raw;
  if (!Number.isSafeInteger(sec) || sec<=0 || sec%60!==0) throw Error('Invalid archive minute');
  return sec;
}
function unique(map,key,value,equal) {
  if (!map.has(key)) map.set(key,value);
  else if (!equal(map.get(key),value)) map.set(key,null);
}
function readSpot(spot,symbol,from,to,closes,visit) {
  const req=spot.request, endDay=new Date(Date.parse(to)-86400000).toISOString().slice(0,10);
  if (spot.provider!=='Dhan' || spot.endpoint!=='charts/intraday' || +req.securityId!==ids[symbol] ||
      req.exchangeSegment!=='IDX_I' || req.instrument!=='INDEX' || String(req.interval)!=='1' ||
      req.fromDate!==from+' 00:00:00' || req.toDate!==endDay+' 23:59:59') throw Error('Unexpected underlying contract or dates');
  const data=spot.response;
  if (!Array.isArray(data.timestamp) || !Array.isArray(data.close) || data.timestamp.length!==data.close.length) throw Error('Malformed underlying candles');
  const sessionEnds=new Map();
  for (let i=0;i<data.timestamp.length;i++) {
    const sec=timestamp(data.timestamp[i]), local=new Date((sec+19800)*1000).toISOString();
    const day=local.slice(0,10), t=RollingReplay.minute(local.slice(11,16))+1;
    if (day<from || day>=to || !positive(data.close[i])) continue;
    if (!sessionEnds.has(day)) {
      const session=TradingSessions.session(day);
      // The regular cash index stops at 15:30 even when derivatives trade longer.
      sessionEnds.set(day,session?.label ? session.endMins : 930);
    }
    if (t===sessionEnds.get(day)) unique(closes,day,data.close[i],(a,b)=>a===b);
    if (visit) visit(day,t,sec,data.close[i]);
  }
}
async function readSpotChunk(file,symbol,closes) {
  const dates=/^(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.zip$/.exec(file.name);
  const bytes=new Uint8Array(await file.arrayBuffer());
  const manifest=JSON.parse(decoder.decode(unpack(bytes,'manifest.json')));
  if (manifest.index_schema!==2) throw Error('Unsupported index-candle ZIP');
  const spot=await member(bytes,{sha256:{spot:manifest.raw_sha256}},'spot');
  readSpot(spot,symbol,dates[1],dates[2],closes);
}
async function readWindow(file,c,closes,days,spotOnly) {
  const [,symbol,from,to]=windowName.exec(file.name);
  const bytes=new Uint8Array(await file.arrayBuffer());
  const manifest=JSON.parse(decoder.decode(unpack(bytes,'manifest.json')));
  if (!manifest.sha256 || !/^[0-9a-f]{64}$/.test(manifest.plan_hash)) throw Error('Missing Dhan bundle manifest');
  const stamps=new Map();
  const first=RollingReplay.minute(c.start),last=RollingReplay.minute(c.exit);
  const spot=await member(bytes,manifest,'spot');
  readSpot(spot,symbol,from,to,closes,(day,t,sec,price)=>{
    if (spotOnly || day<c.from || day>c.to) return;
    if (!days.has(day)) days.set(day,new Map());
    if (t<first || t>last || (c.loss===null && t!==first && t!==first+1 && t!==last)) return;
    const bars=days.get(day);
    if (!bars.has(t)) bars.set(t,{spot:price,quotes:new Map()});
    else if (bars.get(t).spot!==price) bars.get(t).spot=null;
    stamps.set(sec,bars.get(t));
  });
  // Only the signal needs an index candle. Option fills can trade even during a spot gap.
  for (const [day,bars] of days) {
    const midnight=Date.parse(day+'T00:00:00+05:30')/1000;
    for (let t=first;t<=last;t++) {
      if (c.loss===null && t!==first && t!==first+1 && t!==last) continue;
      if (!bars.has(t)) bars.set(t,{spot:null,quotes:new Map()});
      stamps.set(midnight+(t-1)*60,bars.get(t));
    }
  }
  if (!stamps.size) return;
  for (let offset=-10;offset<=10;offset++) {
    const strike='ATM'+(offset>0?'+'+offset:offset<0?offset:'');
    for (const kind of ['CALL','PUT']) {
      const key=c.cycle+'_1_'+strike+'_'+kind, side=kind==='CALL'?'CE':'PE';
      const record=await member(bytes,manifest,key), r=record.request;
      if (record.provider!=='Dhan' || record.endpoint!=='charts/rollingoption' || +r.securityId!==ids[symbol] ||
          r.exchangeSegment!==(symbol==='SENSEX'?'BSE_FNO':'NSE_FNO') || r.instrument!=='OPTIDX' ||
          +r.expiryCode!==1 || r.expiryFlag!==c.cycle || r.strike!==strike || r.drvOptionType!==kind ||
          String(r.interval)!=='1' || r.fromDate!==from || r.toDate!==to) throw Error('Unexpected contract for '+key);
      const d=record.response?.data?.[side.toLowerCase()];
      if (!Array.isArray(d?.timestamp) || !['strike','close','low','high','volume','iv'].every(k=>
          Array.isArray(d[k]) && d[k].length===d.timestamp.length)) throw Error('Malformed option candles for '+key);
      for (let i=0;i<d.timestamp.length;i++) {
        const bar=stamps.get(timestamp(d.timestamp[i]));
        if (!bar || !positive(d.volume[i]) || !positive(d.strike[i]) || !positive(d.close[i]) ||
            !positive(d.low[i]) || !positive(d.high[i]) || d.low[i]>d.close[i] || d.close[i]>d.high[i]) continue;
        const contract=d.strike[i]+side, value={close:d.close[i],iv:positive(d.iv[i])?d.iv[i]:null};
        // A moving selector may duplicate a contract. Never choose a convenient conflicting price.
        if (!bar.quotes.has(contract)) bar.quotes.set(contract,value);
        else {
          const old=bar.quotes.get(contract);
          if (old && old.close!==value.close) bar.quotes.set(contract,null);
          else if (old && old.iv!==value.iv) old.iv=null;
        }
      }
    }
  }
}
async function run(files,c,notify,spotFiles=[]) {
  RollingReplay.validate(c);
  const windows=files.filter(f=>windowName.exec(f.name)?.[1]===c.symbol).sort((a,b)=>a.name.localeCompare(b.name));
  const needsHV=[c.hvMin,c.hvMax,c.spreadMin,c.spreadMax].some(x=>x!==null);
  let lookback=c.from;
  if (needsHV) for (let i=0;i<31;i++) lookback=TradingSessions.previous(lookback) || lookback;
  const closes=new Map(), results=new Map();
  if (needsHV) for (const file of spotFiles) {
    const dates=/^(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.zip$/.exec(file.name);
    if (!dates || dates[2]<=lookback || dates[1]>c.to) continue;
    notify('Reading underlying closes '+file.name);
    await readSpotChunk(file,c.symbol,closes);
  }
  let priorEnd='';
  for (const file of windows) {
    const [, ,from,to]=windowName.exec(file.name);
    if (to<=lookback || from>c.to) continue;
    if (from<priorEnd || from>=to) throw Error('Overlapping or invalid ZIP windows for '+c.symbol);
    priorEnd=to;
    notify('Reading '+file.name);
    const days=new Map();
    await readWindow(file,c,closes,days,to<=c.from);
    for (const [day,bars] of days) {
      const hv=RollingReplay.hv30(day,closes,TradingSessions);
      const row=RollingReplay.trade(day,bars,hv,c);
      row.window=file.name;
      if (c.loss!==null) {
        const hold=RollingReplay.trade(day,bars,hv,{...c,loss:null});
        row.unhedged=hold.net ?? null;
        row.unhedgedStatus=hold.status;
      }
      results.set(day,row);
    }
  }
  for (let ms=Date.parse(c.from);ms<=Date.parse(c.to);ms+=86400000) {
    const day=new Date(ms).toISOString().slice(0,10);
    if (!results.has(day) && (TradingSessions.session(day) || (!TradingSessions.sourced(day) && ![0,6].includes(new Date(ms).getUTCDay()))))
      results.set(day,{day,status:'Incomplete',reason:'No underlying recording or verified trading calendar for this day'});
  }
  return [...results.values()].sort((a,b)=>a.day.localeCompare(b.day));
}
onmessage=async ({data})=>{
  try {
    const rows=await run(data.files,data.config,status=>postMessage({status}),data.spotFiles);
    postMessage({rows});
  } catch (e) {postMessage({error:e.message});}
};
