// Run the pilot scheduler, capture path and public view with in-memory services.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
let now = Date.parse('2026-12-03T17:00:00+05:30');
class Clock extends Date {
  constructor(...args) { super(...(args.length ? args : [now])); }
  static now() { return now; }
}
const props = new Map([['CAPTURE_FOLDER_ID','secondary'], ['UPSTOX_TOKEN','fixture']]);
const triggers = new Map();
let nextTrigger = 0;
const files = [];
const keys = {SENSEX:'BSE_INDEX|SENSEX', FINNIFTY:'NSE_INDEX|Nifty Fin Service', MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
let stale = false, staleCash = false, lockedBooks = false, failedSymbol = null, expiryToday = null, shorterBfo = false;
let staleOptionTrades = false;
const queried = [];
let timingExchanges = ['BFO','NFO'], timingReads = 0;
const expiry = '2026-12-29';
function reply(url) {
  const p = new URL(url), key = p.searchParams.get('instrument_key');
  const day = p.pathname.split('/').at(-1);
  if (p.pathname.includes('/market/timings/')) {
    timingReads++;
    return timingExchanges.map(exchange=>({exchange,start_time:Date.parse(day+'T09:15:00+05:30'),end_time:Date.parse(day+(shorterBfo && exchange==='BFO'?'T15:35:00':'T15:40:00')+'+05:30')}));
  }
  if (p.pathname.endsWith('/option/contract')) {
    const monthly = {underlying_key:key,instrument_type:'CE',expiry,lot_size:25,weekly:false};
    return [monthly,{...monthly,expiry:expiryToday || '2026-12-10',weekly:true}];
  }
  if (p.pathname.endsWith('/instruments/search')) return [];
  if (p.pathname.endsWith('/option/chain')) {
    if (key===failedSymbol) return [];
    queried.push([key,p.searchParams.get('expiry_date')]);
    return [{expiry:p.searchParams.get('expiry_date'),underlying_key:key,strike_price:100,underlying_spot_price:100,
      call_options:{instrument_key:'call-'+key,market_data:{},option_greeks:{iv:14}},put_options:{instrument_key:'put-'+key,market_data:{},option_greeks:{iv:16}}}];
  }
  assert(p.pathname.endsWith('/market-quote/quotes'));
  return Object.fromEntries(key.split(',').map(k=>[k,{instrument_token:k,
    timestamp:new Date(now-(stale || (staleCash && Object.values(keys).includes(k))?121000:0)).toISOString(),last_price:100,
    last_trade_time:new Date(now-(staleOptionTrades?180000:1000)).toISOString(),
    depth:{buy:[{price:10,quantity:25}],sell:[{price:lockedBooks?10:12,quantity:25}]}}]));
}
const owner = {getEmail:()=> 'owner@example.invalid'};
const folder = {isTrashed:()=>false,getOwner:()=>owner,getSharingAccess:()=>'PRIVATE',
  getEditors:()=>[],getViewers:()=>[],createFile(blob){files.push(blob.text);return {getId:()=>String(files.length),getSize:()=>blob.getBytes().length};}};
const context = vm.createContext({
  console, Date:Clock, LockService:{getScriptLock:()=>({waitLock(){},tryLock:()=>true,releaseLock(){}})},
  PropertiesService:{getScriptProperties:()=>({getProperty:k=>props.get(k),setProperty:(k,v)=>props.set(k,v),
    setProperties:entries=>Object.entries(entries).forEach(([k,v])=>props.set(k,v)),deleteProperty:k=>props.delete(k),getKeys:()=>[...props.keys()]})},
  Session:{getEffectiveUser:()=>owner}, DriveApp:{Access:{PRIVATE:'PRIVATE'},
    getFolderById(id){assert.equal(id,'secondary');return folder;},getFileById:id=>({getBlob:()=>files[Number(id)-1]})},
  ScriptApp:{getProjectTriggers:()=>[...triggers].map(([id,t])=>({getUniqueId:()=>id,getHandlerFunction:()=>
    t==='recurring'?'captureSessionMinute':t==='watchdog'?'recoverPilotSchedule':'capturePilotMinute'})),
    deleteTrigger:t=>triggers.delete(t.getUniqueId()),
    newTrigger(name){assert(['captureSessionMinute','capturePilotMinute','recoverPilotSchedule'].includes(name));
      return {timeBased(){return this;},everyMinutes(n){assert.equal(n,name==='recoverPilotSchedule'?30:1);
        this.time=n===1?'recurring':'watchdog';return this;},at(d){this.time=+d;return this;},
      create(){const id='trigger-'+nextTrigger++;triggers.set(id,this.time);return {getUniqueId:()=>id};}};}},
  ContentService:{MimeType:{JSON:'json'},createTextOutput:text=>({setMimeType:()=>JSON.parse(text)})},
  Utilities:{formatDate(d,zone,format){assert.equal(zone,'Asia/Kolkata');const iso=new Date(+d+19800000).toISOString();
    return format==='yyyy-MM-dd'?iso.slice(0,10):iso.slice(11,19).replaceAll(':','');},
    newBlob:text=>text,gzip:text=>({text,getBytes:()=>Buffer.from(text)}),ungzip:text=>({getDataAsString:()=>text})},
  UrlFetchApp:{fetchAll(requests){return requests.map(req=>{assert(req.url.startsWith('https://api.upstox.com/v2/'));
    assert.equal(req.headers.Authorization,'Bearer fixture');return {getResponseCode:()=>200,
      getContentText:()=>JSON.stringify({status:'success',data:reply(req.url)})};});}}
});
const project = path.join(__dirname,'../../volatility_lab/cloud/index_pilot');
for (const file of fs.readdirSync(project).filter(name=>name.endsWith('.gs')).sort()) {
  vm.runInContext(fs.readFileSync(path.join(project,file),'utf8'),context,{filename:file});
}
const status = ()=>context.doGet({parameter:{action:'status'}});
const editor = {getEmail:()=> 'Named.Editor@Example.Invalid'};
folder.getEditors=()=>[editor];
assert.equal(status().archive_folder_ready,false);
context.DEPLOYED_ARCHIVE_COLLABORATOR='named.editor@example.invalid';
assert.equal(status().archive_folder_ready,true);
folder.getViewers=()=>[{getEmail:()=> 'unknown@example.invalid'}];
assert.equal(status().archive_folder_ready,false);
folder.getViewers=()=>[];
folder.getSharingAccess=()=>'ANYONE_WITH_LINK';
assert.equal(status().archive_folder_ready,false);
folder.getSharingAccess=()=>'PRIVATE';
const first = context.armPilot();
assert.equal(first,Date.parse('2026-12-04T09:16:00+05:30'));
assert.equal(context.armPilot(),first);
assert.deepEqual([...triggers.values()],Array.from({length:5},(_,i)=>first+i*60000));
assert.deepEqual(status().scheduled,[...triggers.values()]);
assert.equal(files.length,0);
assert.equal(context.doGet({}).status,'awaiting_capture');
for (const [id,time] of [...triggers]) {
  now = time+2000;
  stale = id==='trigger-2';
  const capture = ()=>context.capturePilotMinute({triggerUid:id});
  if (stale) assert.throws(capture,/fresh index quote/);
  else capture();
  capture(); // Redelivery never duplicates the observation or private archive.
}
assert.equal(files.length,4);
assert.deepEqual(status().observations.map(o=>o.status),['complete','complete','failed','complete','complete']);
const latest = context.doGet({});
assert.deepEqual(Object.keys(latest.catalogue.indices).sort(),Object.keys(keys).sort());
assert.equal(latest.catalogue.indices.SENSEX.option_expiries.length,2);
assert.equal(latest.catalogue.indices.FINNIFTY.option_expiries.length,1);
assert.equal(latest.records.length,5);
assert.equal(context.doGet({parameter:{since:latest.retrieved_at}}).unchanged,true);
assert(!JSON.stringify(status()).includes('trigger-'));
assert.equal(status().minute_schedule,'enabled');
assert.equal(status().watchdog_installed,true);
assert.equal([...triggers.values()].filter(t=>t==='recurring').length,1);
for (const time of ['15:15:03','15:40:03']) {
  now=Date.parse('2026-12-04T'+time+'+05:30');
  context.captureSessionMinute(); context.captureSessionMinute();
}
assert.equal(files.length,6);
assert.deepEqual(Object.keys(context.doGet({parameter:{action:'marks'}}).marks),['2026-12-04_1515','2026-12-04_close']);
now+=120000; context.captureSessionMinute(); assert.equal(files.length,6);
const nextDay='2026-12-07';
props.set('RESEARCH_MARK_2026-06-01_close','old');
now=Date.parse(nextDay+'T15:22:08+05:30');
folder.getSharingAccess=()=>'ANYONE';
assert.throws(()=>context.captureSessionMinute(),/folder unavailable/);
assert.equal(status().last_error.reason,'archive_folder');
assert.equal(props.has('RESEARCH_MARK_2026-06-01_close'),false);
folder.getSharingAccess=()=>'PRIVATE';
for (let m=23;m<=40;m++) {
  now=Date.parse(nextDay+'T15:'+m+':08+05:30');
  staleCash = m>=32;
  context.captureSessionMinute(); context.captureSessionMinute();
  const archived=context.doGet({});
  assert.deepEqual(status().last_archived_symbols.sort(),Object.keys(keys).sort());
  assert.equal(archived.retrieved_at,new Date(now).toISOString());
  if (staleCash) {
    assert.deepEqual(Object.keys(archived.catalogue.indices),[]);
    assert.equal(archived.option_only.records.length,4);
    assert(archived.option_only.records.every(r=>r.data.every(row=>row.underlying_spot_price===undefined
      && row.call_options.market_data.ltp===100 && row.call_options.market_data.quote_timestamp===archived.retrieved_at)));
  }
}
assert.equal(files.length,24);
assert.equal(status().last_success.at,new Date(now).toISOString());
assert.deepEqual(status().last_success.option_only.sort(),Object.keys(keys).sort());
assert.equal(context.doGet({parameter:{action:'marks'}}).marks[nextDay+'_close'],new Date(now).toISOString());
staleCash=false;
failedSymbol=keys.FINNIFTY; expiryToday='2026-12-10'; shorterBfo=true;
now=Date.parse(expiryToday+'T15:28:03+05:30'); context.captureSessionMinute();
const expiring = 'SENSEX|'+expiryToday;
const goodCapture = context.doGet({});
const fileLookup = context.DriveApp.getFileById;
context.DriveApp.getFileById = ()=>{throw Error('Prior archive temporarily unavailable');};
const withoutPrior = context.pilotSnapshot_(goodCapture.exchange_session).records.find(r=>r.label===expiring);
assert(withoutPrior?.data.length && withoutPrior.anchor_history_unavailable && withoutPrior.straddle_anchor_strike===null);
context.DriveApp.getFileById=fileLookup;
const straddle = goodCapture.records.find(r=>r.label===expiring).dual_straddle_history.at(-1);
assert.equal(straddle.rollStrad,22);
assert.equal(straddle.anchorStrad,22);
lockedBooks=true;
now=Date.parse(expiryToday+'T15:29:03+05:30'); context.captureSessionMinute();
const partial=context.doGet({});
const locked = partial.records.find(r=>r.label===expiring);
assert.equal(locked.straddle_history.at(-1)[3],null,'Locked quotes with positive depth cannot mark the straddle');
assert.deepEqual(locked.dual_straddle_history.at(-1),straddle,'The last good point retains its original timestamp');
assert.equal(partial.status,'partial');
assert.deepEqual(Object.keys(partial.catalogue.indices),['SENSEX','MIDCPNIFTY']);
assert(queried.some(([key,expiry])=>key===keys.SENSEX && expiry===expiryToday));
queried.length=0; failedSymbol=null; lockedBooks=false;
now=Date.parse(expiryToday+'T15:30:03+05:30'); context.captureSessionMinute();
assert.equal(context.doGet({}).status,'complete');
assert(!queried.some(([,expiry])=>expiry===expiryToday));
for (const t of ['15:35:02','15:40:02']) {now=Date.parse(expiryToday+'T'+t+'+05:30'); context.captureSessionMinute();}
const clockMarks=context.doGet({parameter:{action:'marks'}}).marks;
assert(clockMarks[expiryToday+'_close_BFO'] && clockMarks[expiryToday+'_close_NFO']);
assert(!context.doGet({}).catalogue.indices.SENSEX);
const retained=context.doGet({parameter:{action:'last',symbol:'SENSEX'}});
assert.deepEqual(Object.keys(retained.catalogue.indices),['SENSEX']);
assert(retained.retrieved_at < context.doGet({}).retrieved_at);
const prior=now-23*3600000;
props.set('MINUTE_RUNTIME',JSON.stringify({buckets:[[prior,30000],[now-25*3600000,90000]]}));
assert.equal(status().runtime_used_ms,30000);
// An empty pre-open response can recover in the same day.
timingExchanges=[];
now=Date.parse('2026-12-11T09:15:04+05:30');
const readsBefore=timingReads, sizeBefore=files.length;
context.captureSessionMinute();
timingExchanges=['BFO','NFO'];
now+=60000; context.captureSessionMinute();
assert.equal(timingReads,readsBefore+1);
assert.equal(files.length,sizeBefore);
now+=4*60000; context.captureSessionMinute();
assert.equal(timingReads,readsBefore+2);
assert.equal(files.length,sizeBefore+1);
assert.deepEqual(status().last_success.missing_symbols,[]);
// An incomplete Drive write must preserve every last-success pointer.
const create=folder.createFile, lastSuccess=status().last_success;
folder.createFile=blob=>({getId:()=>'incomplete',getSize:()=>blob.getBytes().length-1});
now+=60000;
assert.throws(()=>context.captureSessionMinute(),/archive write/);
assert.equal(status().last_error.reason,'archive_write');
assert.deepEqual(status().last_success,lastSuccess);
folder.createFile=create;
context.captureSessionMinute();
assert.equal(status().last_success.at,new Date(now).toISOString());
assert.equal(status().last_error.reason,'archive_write','a past error retains its own time');
assert.equal(status().research_mark_count,Object.keys(context.doGet({parameter:{action:'marks'}}).marks).length);
now+=60000; staleCash=true; staleOptionTrades=true;
context.captureSessionMinute();
const quoteOnly=context.doGet({}).option_only.records[0].data[0].call_options.market_data;
assert.equal(quoteOnly.ltp,null,'A current book cannot give yesterday or an earlier trade a new timestamp');
assert.deepEqual([quoteOnly.bid_price,quoteOnly.ask_price],[10,12]);
now+=60000; lockedBooks=true;
assert.throws(()=>context.captureSessionMinute(),/fresh index quote or option quote/);
assert.equal(status().last_error.reason,'stale_quotes');
for (const [id,type] of triggers) if (type==='recurring') triggers.delete(id);
assert.equal(status().minute_schedule,'missing_trigger');
context.recoverPilotSchedule(); context.recoverPilotSchedule();
assert.equal(status().minute_schedule,'enabled');
assert.equal([...triggers.values()].filter(t=>t==='recurring').length,1);
console.log('Pilot passed: five market-session slots, all three indices, private archives, duplicate and stale-quote handling.');
