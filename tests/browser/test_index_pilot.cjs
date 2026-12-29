// Run the pilot scheduler, capture path and public view with in-memory services.
const assert = require('node:assert/strict');
require('./test_secondary_archive.cjs');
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
let staleOptionTrades = false, monthlyTest = false, missingSensexExpiry = null;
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
    if (key===failedSymbol || (key===keys.SENSEX && p.searchParams.get('expiry_date')===missingSensexExpiry)) return [];
    queried.push([key,p.searchParams.get('expiry_date')]);
    const strike = monthlyTest && key===keys.MIDCPNIFTY ? 200 : 100;
    const segment=key===keys.SENSEX?'BSE_FO|':'NSE_FO|';
    return [{expiry:p.searchParams.get('expiry_date'),underlying_key:key,strike_price:strike,underlying_spot_price:strike,
      call_options:{instrument_key:segment+'call'+strike,market_data:{ltp:97,oi:42},option_greeks:{iv:monthlyTest && key===keys.FINNIFTY ? 18 : 14}},put_options:{instrument_key:segment+'put'+strike,market_data:{},option_greeks:{iv:16}}}];
  }
  assert(p.pathname.endsWith('/market-quote/quotes'));
  return Object.fromEntries(key.split(',').map(k=>[k,{instrument_token:k,
    timestamp:new Date(now-(stale || (staleCash && Object.values(keys).includes(k))?121000:0)).toISOString(),last_price:100,
    last_trade_time:new Date(now-(staleOptionTrades?180000:1000)).toISOString(),
    depth:{buy:[{price:10,quantity:25}],sell:[{price:lockedBooks?10:12,quantity:25}]}}]));
}
const owner = {getEmail:()=> 'owner@example.invalid'};
const folder = {isTrashed:()=>false,getOwner:()=>owner,getSharingAccess:()=>'PRIVATE',
  getEditors:()=>[],getViewers:()=>[],createFile(blob){assert(!stateLocked, 'Drive write inside state lock');files.push(blob.text);return {getId:()=>String(files.length),getSize:()=>blob.getBytes().length};}};
let stateLocked = false;
const context = vm.createContext({
  console, Date:Clock, LockService:{
    getUserLock:()=>({waitLock(){},tryLock:()=>true,releaseLock(){}}),
    getScriptLock:()=>({tryLock(){if (stateLocked) return false;stateLocked=true;return true;},
      releaseLock(){assert(stateLocked);stateLocked=false;}})
  },
  PropertiesService:{getScriptProperties:()=>({getProperty:k=>props.get(k),getProperties:()=>Object.fromEntries(props),setProperty:(k,v)=>props.set(k,v),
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
  UrlFetchApp:{fetchAll(requests){assert(!stateLocked, 'broker call inside state lock');return requests.map(req=>{assert(req.url.startsWith('https://api.upstox.com/v2/'));
    assert.equal(req.headers.Authorization,'Bearer fixture');return {getResponseCode:()=>200,
      getContentText:()=>JSON.stringify({status:'success',data:reply(req.url)})};});}}
});
const project = path.join(__dirname,'../../volatility_lab/cloud/index_pilot');
for (const file of fs.readdirSync(project).filter(name=>name.endsWith('.gs')).sort()) {
  const source = fs.readFileSync(path.join(project,file),'utf8');
  assert.doesNotMatch(source, /(?:\|\||&&|\?\?)=/, 'Apps Script rejects logical assignment');
  vm.runInContext(source,context,{filename:file});
}
// Faults between receiving the broker chain and completing the separate quote request.
{
  const request = context.UrlFetchApp.fetchAll, saved = new Map(props), initial = now;
  function attempt(when, delay, failure) {
    props.clear();
    for (const [k,v] of saved) props.set(k,v);
    files.length=0;
    expiryToday='2026-12-17';
    now=Date.parse(expiryToday+'T'+when+'+05:30');
    context.UrlFetchApp.fetchAll=req=>{
      if(req[0].url.includes('option/chain')) now+=delay;
      if(req[0].url.includes('market-quote/quotes')) {
        if (failure==='throw') throw Error('must never appear in an archive');
        if ([401,403,503].includes(failure)) return req.map(()=>({getResponseCode:()=>failure}));
      }
      return request(req);
    };
    if (failure) assert.throws(()=>context.captureSessionMinute());
    else context.captureSessionMinute();
    assert.equal(files.length,1);
    const raw=JSON.parse(files[0]);
    assert(!files[0].includes('must never appear'));
    return raw;
  }
  for (const failure of ['throw',503,401,403]) {
    const bad=attempt('10:00:00',0,failure);
    assert.equal(bad.archive_only.records.length,4);
    assert(!props.has('LATEST_PILOT'));
    const denied = failure===401 || failure===403;
    const reason = denied?'broker_authorization':failure==='throw'?'quote_transport':'stale_or_missing_index';
    assert(bad.archive_only.records.every(r=>r.reason===reason));
    assert.equal(JSON.parse(props.get('LAST_PILOT_ERROR')).reason,
      denied?'broker_authorization':failure==='throw'?'broker_unavailable':'stale_quotes');
    context.UrlFetchApp.fetchAll=request;
    now+=18000;
    context.captureSessionMinute();
    assert(props.has('LATEST_PILOT'));
  }
  // A simultaneous timing failure must not disguise a broker outage as a generic capture error.
  for (const [when,ms] of [['15:39:59',2000],['10:02:00',55001]]) {
    for (const failure of [401,403,'throw']) {
      const held=attempt(when,ms,failure);
      const denied=failure!=='throw';
      assert.equal(JSON.parse(props.get('LAST_PILOT_ERROR')).reason,
        denied?'broker_authorization':'broker_unavailable');
      assert(!props.has('LATEST_PILOT'));
      assert(held.archive_only.records.length>0);
      assert(held.archive_only.records.every(r=>r.reason===(denied?'broker_authorization':'quote_transport')));
      assert.deepEqual(held.catalogue.indices,{});
      assert(!context.publicPilotArchive_(held,false).archive_only);
    }
  }
  for (const delay of [999,1000,1001]) {
    const file=attempt('15:29:59',delay);
    const visible=file.catalogue.indices.SENSEX;
    assert.equal(visible.option_expiries.includes(expiryToday),delay<1000);
    assert.equal(file.records.some(r=>r.label==='SENSEX|'+expiryToday),delay<1000);
    assert(visible.option_expiries.some(d=>d>expiryToday));
    if (delay>=1000) {
      assert(!visible.contracts[expiryToday]);
      assert(!props.has('EXPIRY_IV_SENSEX_10'));
      assert.equal(file.archive_only.records[0].reason,'expiry_cutoff');
      assert(!context.publicPilotArchive_(file,false).archive_only);
    }
  }
  for (const [when,ms] of [['15:39:59',2000],['10:02:00',55001]]) {
    const held=attempt(when,ms,'window');
    assert(!props.has('LATEST_PILOT'));
    assert(held.archive_only.records.length>0 && held.archive_only.records.every(r=>r.reason==='session_boundary'));
  }
  context.UrlFetchApp.fetchAll=request;
  now=initial;expiryToday=null;files.length=0;props.clear();
  for (const [k,v] of saved) props.set(k,v);
}

// New-format archives can outlive the writer during a rollback. Every reader
// must suppress the private envelope and books from the discarded symbol.
{
  const day='2026-12-04', stamp=day+'T15:15:03+05:30';
  const cash=keys.FINNIFTY, spot='NSE_FO|accepted', raw='BSE_FO|discarded', future='NSE_FO|future';
  const chain={label:'FINNIFTY|'+expiry,data:[{call_options:{instrument_key:spot}}]};
  const packet={day,status:'partial',retrieved_at:stamp,
    catalogue:{indices:{FINNIFTY:{option_expiries:[expiry],futures:[{instrument_key:future}]}}},
    archive_only:{records:[{label:'SENSEX|'+day,data:[{call_options:{instrument_key:raw}}]}]},
    records:[chain,{label:'quotes',data:Object.fromEntries(
      [cash,spot,future,keys.SENSEX,raw].map((k,i)=>['quote'+i,{instrument_token:k}]))}]};
  const start=files.length, pointer=JSON.stringify({id:''+(start+1),stamp});
  const saved=new Map(props);
  try {
    files.push(JSON.stringify(packet));
    for(const key of ['LATEST_PILOT','LATEST_FINNIFTY','RESEARCH_MARK_'+day+'_1515']) props.set(key,pointer);
    for(const parameter of [{},{action:'latest'},{action:'last',symbol:'FINNIFTY'},{action:'mark',key:day+'_1515'},{action:'other'}]){
      const row=context.doGet({parameter});
      assert(!Object.hasOwn(row,'archive_only'));
      assert.deepEqual(row.records[0],chain);
      assert.deepEqual(Object.values(row.records[1].data).map(q=>q.instrument_token),[cash,spot,future]);
    }
    assert.deepEqual(JSON.parse(files.at(-1)),packet);
  } finally {
    props.clear();
    for(const [k,v] of saved) props.set(k,v);
    files.length=start;
  }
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
const stored = key => JSON.parse(props.get(key));
assert.deepEqual(Object.values(stored('PILOT_RUN').slots).sort((a,b)=>a-b),[...triggers.values()]);
for (const field of ['scheduled','observations','last_error','last_budget_skip','research_mark_count','preflight'])
  assert.equal(Object.hasOwn(status(),field),false);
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
assert.equal(files.length,5,'Stale quotes keep the private raw chains without a successful observation');
const excluded=JSON.parse(files[2]);
assert.equal(excluded.status,'partial');
assert.equal(excluded.archive_only.records.length,4);
assert.deepEqual(excluded.records.map(r=>r.label),['quotes']);
assert.equal(excluded.archive_only.records[0].data[0].call_options.option_greeks.iv,14);
assert.deepEqual(stored('PILOT_RUN').observations.map(o=>o.status),['complete','complete','failed','complete','complete']);
const latest = context.doGet({});
assert.deepEqual(Object.keys(latest.catalogue.indices).sort(),Object.keys(keys).sort());
assert.equal(latest.catalogue.indices.SENSEX.option_expiries.length,2);
assert.equal(latest.catalogue.indices.FINNIFTY.option_expiries.length,1);
assert.equal(latest.records.length,5);
const currentCall = latest.records[0].data[0].call_options;
assert.deepEqual(currentCall.chain_market_data, {ltp:97,oi:42});
assert.equal(currentCall.market_data.ltp,100);
assert.equal(currentCall.market_data.oi,42);
assert.equal(currentCall.market_data.last_trade_time,new Date(now-1000).toISOString());
staleOptionTrades=true;
const oldCall=context.pilotSnapshot_(latest.exchange_session).records[0].data[0].call_options;
assert.equal(oldCall.market_data.ltp,97);
assert.equal(oldCall.market_data.last_trade_time,null);
assert.equal(oldCall.market_data.bid_price,10);
staleOptionTrades=false;
assert.equal(context.pilotTrade_({last_price:12,last_trade_time:now,timestamp:now-1},now),null);
assert.equal(context.pilotTrade_({last_price:12,last_trade_time:now,timestamp:now+1},now),null);
assert.equal(context.doGet({parameter:{since:latest.retrieved_at}}).unchanged,true);
assert(!JSON.stringify(status()).includes('trigger-'));
assert.equal(status().minute_schedule,'enabled');
assert.equal(status().watchdog_installed,true);
assert.equal([...triggers.values()].filter(t=>t==='recurring').length,1);
for (const time of ['15:15:03','15:40:03']) {
  now=Date.parse('2026-12-04T'+time+'+05:30');
  context.captureSessionMinute(); context.captureSessionMinute();
}
assert.equal(files.length,7);
assert.deepEqual(Object.keys(context.doGet({parameter:{action:'marks'}}).marks),['2026-12-04_1515','2026-12-04_close']);
now+=120000; context.captureSessionMinute(); assert.equal(files.length,7);
const nextDay='2026-12-07';
props.set('RESEARCH_MARK_2026-06-01_close','old');
now=Date.parse(nextDay+'T15:22:08+05:30');
folder.getSharingAccess=()=>'ANYONE';
assert.throws(()=>context.captureSessionMinute(),/folder unavailable/);
assert.equal(stored('LAST_PILOT_ERROR').reason,'archive_folder');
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
    const raw=JSON.parse(files.at(-1)).archive_only.records;
    assert.equal(raw.length,4);
    assert(raw.every(r=>r.reason==='stale_or_missing_index' && r.data[0].put_options.option_greeks.iv===16));
    assert(!Object.hasOwn(archived,'archive_only'));
    assert(archived.option_only.records.every(r=>r.data.every(row=>row.underlying_spot_price===undefined
      && row.call_options.market_data.ltp===100 && row.call_options.market_data.quote_timestamp===archived.retrieved_at)));
  }
}
assert.equal(files.length,25);
assert.equal(status().last_success.at,new Date(now).toISOString());
assert.deepEqual(stored('LAST_PILOT_SUCCESS').option_only.sort(),Object.keys(keys).sort());
assert.equal(Object.hasOwn(status().last_success,'option_only'),false);
assert.equal(context.doGet({parameter:{action:'marks'}}).marks[nextDay+'_close'],new Date(now).toISOString());
staleCash=false;
expiryToday='2026-12-10'; shorterBfo=true;
{
  // Missing only the back contract must retain the observed front chain, privately.
  now=Date.parse(expiryToday+'T15:15:03+05:30');
  const before=props.get('LATEST_SENSEX');
  missingSensexExpiry=expiry;
  context.captureSessionMinute();
  missingSensexExpiry=null;
  const file=JSON.parse(files.at(-1)), kept=file.archive_only.records;
    require('./test_secondary_archive.cjs')(file);
  assert.equal(file.status,'partial');
  assert.deepEqual(kept.map(r=>r.label),['SENSEX|'+expiryToday]);
  assert.equal(kept[0].reason,'incomplete_expiries');
  assert.equal(kept[0].chain_retrieved_at,new Date(now).toISOString());
  assert.deepEqual(kept[0].data.map(r=>[r.call_options.option_greeks.iv,r.put_options.option_greeks.iv]),[[14,16]]);
  assert.deepEqual(file.archive_only.indices.SENSEX.option_expiries,[expiryToday,expiry]);
  assert.deepEqual(file.records.map(r=>r.label),['FINNIFTY|'+expiry,'MIDCPNIFTY|'+expiry,'quotes']);
  assert.equal(props.get('LATEST_SENSEX'),before);
  for(const parameter of [{},{action:'last',symbol:'FINNIFTY'},{action:'mark',key:expiryToday+'_1515'}]){
    const visible=context.doGet({parameter});
    assert.equal(visible.retrieved_at,file.retrieved_at);
    assert(!visible.archive_only && !visible.catalogue.indices.SENSEX);
    assert(!visible.expiry_iv_history?.series?.SENSEX);
  }
}
failedSymbol=keys.FINNIFTY;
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
assert.deepEqual(partial.expiry_iv_history,{day:expiryToday,series:{SENSEX:[[now-60000,100,15],[now,100,15]]}});
assert(!JSON.parse(files.at(-1)).expiry_iv_history,'The original capture stays separate from accumulated history');
const locked = partial.records.find(r=>r.label===expiring);
assert.equal(locked.straddle_history.at(-1)[3],null,'Locked quotes with positive depth cannot mark the straddle');
assert.deepEqual(locked.dual_straddle_history.at(-1),straddle,'The last good point retains its original timestamp');
assert.equal(partial.status,'partial');
assert.deepEqual(Object.keys(partial.catalogue.indices),['SENSEX','MIDCPNIFTY']);
assert(queried.some(([key,expiry])=>key===keys.SENSEX && expiry===expiryToday));
queried.length=0; failedSymbol=null; lockedBooks=false;
now=Date.parse(expiryToday+'T15:30:03+05:30'); context.captureSessionMinute();
assert.equal(context.doGet({}).status,'complete');
assert.deepEqual(context.doGet({}).expiry_iv_history.series,{},'The expired series stops at its trading cutoff');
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
assert.equal(stored('LAST_PILOT_ERROR').reason,'archive_write');
assert.deepEqual(status().last_success,lastSuccess);
folder.createFile=create;
context.captureSessionMinute();
assert.equal(status().last_success.at,new Date(now).toISOString());
assert.equal(stored('LAST_PILOT_ERROR').reason,'archive_write','a past error retains its own time');
assert.equal([...props.keys()].filter(k=>/^RESEARCH_MARK_/.test(k)).length,Object.keys(context.doGet({parameter:{action:'marks'}}).marks).length);
now+=60000; staleCash=true; staleOptionTrades=true;
context.captureSessionMinute();
const quoteOnly=context.doGet({}).option_only.records[0].data[0].call_options.market_data;
assert.equal(quoteOnly.ltp,null,'A current book cannot give yesterday or an earlier trade a new timestamp');
assert.deepEqual([quoteOnly.bid_price,quoteOnly.ask_price],[10,12]);
now+=60000; lockedBooks=true;
const previousPointer=props.get('LATEST_PILOT');
assert.throws(()=>context.captureSessionMinute(),/fresh index quote or option quote/);
assert.equal(props.get('LATEST_PILOT'),previousPointer);
assert.equal(JSON.parse(files.at(-1)).archive_only.records.length,3);
assert.equal(stored('LAST_PILOT_ERROR').reason,'stale_quotes');
{
  const savedBatch=context.UrlFetchApp.fetchAll;
  for(const [code,reason] of [[429,'broker_throttled'],[503,'broker_unavailable']]){
    let batches=0;
    context.UrlFetchApp.fetchAll=rs=>{
      batches++;
      assert(rs.every(r=>r.url.includes('/option/chain')));
      return rs.map(()=>({getResponseCode:()=>code}));
    };
    now+=60000;
    assert.throws(()=>context.captureSessionMinute(),new RegExp('HTTP '+code));
    assert.equal(stored('LAST_PILOT_ERROR').reason,reason);
    assert.equal(props.get('LATEST_PILOT'),previousPointer);
    assert.equal(batches,1);
  }
  context.UrlFetchApp.fetchAll=savedBatch;
}
for (const [id,type] of triggers) if (type==='recurring') triggers.delete(id);
assert.equal(status().minute_schedule,'missing_trigger');
context.recoverPilotSchedule(); context.recoverPilotSchedule();
assert.equal(Number(status().watchdog_at_ms),now);
assert.equal(status().minute_schedule,'enabled');
assert.equal([...triggers.values()].filter(t=>t==='recurring').length,1);
console.log('Pilot passed: five market-session slots, all three indices, private archives, duplicate and stale-quote handling.');

// No real outages or messages. A failed probe is debounced, then a recovery re-arms it.
{
  const data = new Map();
  const state = {getProperty:k=>data.get(k), setProperties:items=>Object.entries(items).forEach(([k,v])=>data.set(k,v))};
  const savedFetch = context.UrlFetchApp.fetchAll;
  const minute = 60000;
  let at = Date.parse('2026-12-14T10:00:00+05:30'), outage = true, holiday = false, healthStatus = 200;
  context.UrlFetchApp.fetchAll=reqs=>{
    const stamp = new Date(at).toISOString();
    const receipt = {actor:{login:'volatility-lab-scheduler[bot]'}, run_attempt:1,event:'workflow_dispatch',
      created_at:stamp, conclusion:'success',display_title:'Cloudflare backup'};
    const replies = [
      {checked_at:outage ? '2025-12-12T00:00:00Z' : stamp},
      {watchdog_at_ms:outage ? null : at, last_snapshot_at_ms:outage || holiday ? 0 : at, archive_storage:outage?'low':'ok'},
      {status:'success',data:holiday?[]:[{exchange:'NFO',start_time:at-60*minute,end_time:at+120*minute}]},
      {workflow_runs:[outage ? {...receipt,actor:{login:'personal'}} : receipt]},
    ];
    assert(!reqs.some(req=>req.url.includes("rolling-drive.yml")));
    return reqs.map((req,i)=>{
      assert.equal(req.headers,undefined);
      return {getResponseCode:()=>i===3?healthStatus:200,getContentText:()=>JSON.stringify(replies[i])};
    });
  };
  const check = () => context.checkPilotContinuity_(state,at);
  check();
  at+=30*minute;
  assert.throws(check,/website.*primary watchdog.*storage.*primary capture.*secondary capture.*Cloudflare.*automated health/);
  at+=30*minute;
  check();
  outage=false;
  holiday=true;
  check();
  assert.equal(data.get('CONTINUITY_WATCH'),'{}');
  holiday=false;
  data.set('LAST_ARCHIVE_WRITER',JSON.stringify({at:new Date(at).toISOString(),writer:'primary'}));
  check();
  assert.equal(data.get('CONTINUITY_WATCH'),'{}');
  holiday=true;
  for(const [day,code] of [403,429,503].entries()){
    at=Date.parse('2026-12-'+(14+day)+'T10:00:00+05:30');
    healthStatus=code;
    check();
    at+=30*minute;
    assert.throws(check,/Check GitHub health status unavailable\.$/);
    assert.equal(data.get('GITHUB_HEALTH_READ'),'HTTP '+code);
    healthStatus=200;
    check();
    assert(JSON.parse(data.get('CONTINUITY_WATCH'))['GitHub health status unavailable']);
    // A separate outage still alerts while the GitHub alert is latched.
    holiday=false;
    outage=true;
    data.delete('LAST_ARCHIVE_WRITER');
    healthStatus=code;
    at+=30*minute;
    check();
    at+=30*minute;
    assert.throws(check,err=>/primary capture.*secondary capture/.test(err.message) &&
      !/GitHub health status unavailable/.test(err.message));
    outage=false;
    holiday=true;
    for (const status of [code,code,200,code,code,200,200]){
      at+=30*minute;
      healthStatus=status;
      check();
    }
    assert.equal(data.get('CONTINUITY_WATCH'),'{}');
    assert.equal(data.get('GITHUB_HEALTH_OK_MS'),String(at));
  }
  context.UrlFetchApp.fetchAll=()=>{throw new Error('private response details');};
  check();
  at+=30*minute;
  assert.throws(check,/Check external heartbeat unavailable\.$/);
  context.UrlFetchApp.fetchAll=savedFetch;
}

// Charge watchdog failures, successes and early returns exactly once through the shared lock.
{
  const check=context.checkPilotContinuity_, worker=context.captureSessionWorker_;
  now=Date.parse('2026-12-15T06:00:00+05:30');
  props.delete('MINUTE_RUNTIME');
  context.checkPilotContinuity_=()=>{assert(!stateLocked);now+=4500;};
  context.recoverPilotSchedule();
  assert.equal(status().runtime_used_ms,4500);
  context.checkPilotContinuity_=()=>{now+=1750;throw Error('watchdog failed');};
  const warn=context.warnBrokerRenewal_;
  let reminders=0;
  context.warnBrokerRenewal_=()=>{reminders++;};
  assert.throws(()=>context.recoverPilotSchedule(),/watchdog failed/);
  assert.equal(reminders,1);
  context.warnBrokerRenewal_=warn;
  assert.equal(status().runtime_used_ms,6250);
  context.checkPilotContinuity_=check;
  context.captureSessionWorker_=(p,t)=>{now+=100;return worker(p,t);};
  context.captureSessionMinute();
  context.captureSessionWorker_=worker;
  assert.equal(status().runtime_used_ms,6350);
  assert(!stateLocked);
}

// Avoid a redundant schedule property read after the daily trigger check.
// Split weekend hours and the shared runtime ledger remain in force.
{
  const savedTime=now, day='2026-12-19', at=t=>Date.parse(day+'T'+t+'+05:30');
  const windows=[{start:at('07:00:00'),end:at('07:01:00')},{start:at('19:30:00'),end:at('19:33:00')}];
  const bfo={start:windows[0].start,end:windows[1].end,windows};
  const nfo={start:at('21:59:00'),end:at('22:00:00')};
  const session={day,start:bfo.start,end:nfo.end,exchanges:{BFO:bfo,NFO:nfo}};
  const values=new Map([['PILOT_TRIGGER_CHECK_DAY',day],['MINUTE_TIMING',JSON.stringify({day,session})]]);
  const calls=[], captured=[], p={
    getProperty:k=>{calls.push(k);return values.get(k);},
    setProperty:(k,v)=>values.set(k,v)
  };
  const save=context.saveSessionCapture_;
  context.saveSessionCapture_=(q,s,started)=>captured.push(started);
  try {
    for(const t of ['00:00:00','06:59:59','22:01:00','23:59:59']) {
      calls.length=0;
      context.captureSessionWorker_(p,now=at(t));
      assert.equal(calls.length,0);
    }
    for(const t of ['07:02:00','09:15:00','19:34:00','21:58:59']) {
      calls.length=0;
      context.captureSessionWorker_(p,now=at(t));
      assert.deepEqual(calls,['PILOT_RUN','PILOT_TRIGGER_CHECK_DAY','MINUTE_TIMING']);
    }
    assert.equal(captured.length,0);
    const regular=['07:00:00','07:01:59','19:30:00','19:33:59','21:59:00','22:00:59'];
    for(const t of regular) context.captureSessionWorker_(p,now=at(t));
    assert.deepEqual(captured,regular.map(at));
    values.set('PILOT_RUN',JSON.stringify({first:at('19:31:00')}));
    context.captureSessionWorker_(p,now=at('19:31:20'));
    assert.equal(captured.length,regular.length);
  } finally {
    context.saveSessionCapture_=save;
    now=savedTime;
  }
}

// Preserve the full rolling charge through every minute, without double-billing
// the elapsed part of the oldest quarter-hour when detail can be verified.
{
  const savedTime=now, day=86400000, origin=Date.parse('2026-12-22T09:15:00+05:30');
  let value=null, reads=0, writes=0;
  const p={getProperty(k){assert.equal(k,'MINUTE_RUNTIME');reads++;return value;},
    setProperty(k,v){assert.equal(k,'MINUTE_RUNTIME');writes++;assert(Buffer.byteLength(v)<9000);value=v;}};
  const bill=ms=>{
    const r=reads,w=writes;
    context.chargeRuntime_(p,now-ms);
    assert.equal(reads,r+1);
    assert.equal(writes,w+1);
  };
  const usage=()=>context.runtimeWindow_(p,now).ms;
  now=origin+55000;bill(5500);
  now=origin+65000;bill(14000);
  now=origin+day+59999;assert.equal(usage(),19500);
  now++;assert.equal(usage(),14000);
  // A legacy writer can append to the aggregate without updating detail.
  const coarse=JSON.parse(value);
  coarse.buckets[0][1]+=125;
  value=JSON.stringify(coarse);
  assert.equal(usage(),19625);
  now=origin+day+900000;assert.equal(usage(),0);
  value=null;
  let paid=0,first=0;
  const finished=[];
  for (let i=0;i<2880;i++) {
    const minute=i%1440, active=minute>=555 && minute<=945;
    now=origin-555*60000+i*60000+3000;
    while (finished[first] && finished[first][0]<now-day) paid-=finished[first++][1];
    const current=usage();
    assert(current>=paid,'A completed trigger inside the last 24 hours is missing');
    if (active) assert(current<82*60000,'An expired charge blocked admission');
    for (const ms of [active?10410:600,...(minute%30===0?[4500]:[])]) {
      now+=ms;bill(ms);paid+=ms;finished.push([now,ms]);
    }
  }
  now=savedTime;
}

// Simulate simultaneous monthly expiries and open the desk after the UTC hour changes.
{
  const desk=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/expiry-chain.js'),'utf8')+';ExpiryChain');
  staleCash=false; staleOptionTrades=false; lockedBooks=false; failedSymbol=null;
  monthlyTest=true;
  const opening=Date.parse(expiry+'T11:29:03+05:30');
  const session={day:expiry,start:opening-3600000,end:opening+3600000};
  const store=context.PropertiesService.getScriptProperties();
  for (const offset of [0,1,3]) {
    now=opening+offset*60000;
    failedSymbol=offset===1 ? keys.FINNIFTY : null;
    context.saveSessionCapture_(store,session,now);
    if (offset===1) {
      assert(!context.doGet({}).expiry_iv_history.series.FINNIFTY);
      const recovered=context.doGet({parameter:{action:'last',symbol:'FINNIFTY'}});
      assert.deepEqual(recovered.expiry_iv_history.series,{FINNIFTY:[[opening,100,17]]});
    }
  }
  const fresh=context.doGet({});
  assert.equal(fresh.expiry_iv_history.day,expiry);
  for (const sym of Object.keys(keys)) {
    const rec=fresh.records.find(r=>r.label===sym+'|'+expiry);
    const snap=desk.capture(rec,sym,expiry,fresh.retrieved_at);
    const minutes=desk.sessionMinutes(expiry,now,fresh.expiry_iv_history.series[sym],[[snap.at,snap.atm,snap.iv]]);
    const start=opening-3000;
    const chart=desk.minuteSeries(minutes,start,start+240000,now);
    assert.deepEqual(Array.from(chart,p=>p.y),sym==='FINNIFTY'?[17,null,null,17]:[15,15,null,15],sym);
    assert.equal(chart[0].k,sym==='MIDCPNIFTY'?200:100);
    assert.deepEqual(Object.keys(context.doGet({parameter:{action:'last',symbol:sym}}).expiry_iv_history.series),[sym]);
    rec.data[0].put_options.option_greeks.iv=0;
  }
  store.setProperties(context.expiryMinuteUpdates_(store,fresh));
  for (const rows of Object.values(context.doGet({}).expiry_iv_history.series)) assert.equal(rows.at(-1)[2],null);
  assert.deepEqual(Object.keys(context.expiryMinuteHistory_(store.getProperties(),{...fresh,day:'2026-12-30'}).series),[]);
}

{
  // Simulate a blocked 15:15 upload, a duplicate trigger and the next
  // minute completing first. Only the corresponding IV bucket may be amended.
  const start = Date.parse(expiry+'T15:15:03+05:30');
  now=start;
  expiryToday=expiry;
  shorterBfo=false;
  const before=files.length, upload=context.writePilotArchive_;
  props.delete('MINUTE_RUNTIME');
  let calls=0;
  context.writePilotArchive_=(...args)=>{
    assert(!stateLocked);
    if (++calls===1) {
      context.captureSessionMinute();
      assert.equal(calls,1,'same minute already claimed');
      now+=60000;
      context.captureSessionMinute();
      assert.equal(status().last_success.at,new Date(start+60000).toISOString());
    }
    now+=2000;
    return upload(...args);
  };
  context.captureSessionMinute();
  context.writePilotArchive_=upload;
  assert(!stateLocked);
  assert.equal(calls,2);
  assert.equal(files.length,before+2);
  const result=context.doGet({}), latestStamp=new Date(start+60000).toISOString();
  assert.equal(result.retrieved_at,latestStamp);
  assert.equal(status().last_archive_writer.at,latestStamp);
  assert.equal(status().runtime_used_ms,66000,'both overlapping invocations are charged exactly once');
  for (const sym of Object.keys(keys)) {
    assert.equal(context.doGet({parameter:{action:'last',symbol:sym}}).retrieved_at,latestStamp);
    assert.deepEqual(result.expiry_iv_history.series[sym].slice(-2).map(r=>r[0]),[start,start+60000]);
  }
  assert.equal(JSON.parse(props.get('RESEARCH_MARK_'+expiry+'_1515')).stamp,new Date(start).toISOString());
  // Simulate an unclean stop with no finally block, followed by a new trigger.
  now=start+120000;
  props.set('PILOT_CLAIM_MINUTE',String(Math.floor(now/60000)));
  context.captureSessionMinute();
  assert.equal(files.length,before+2);
  now+=60000;
  context.captureSessionMinute();
  assert.equal(files.length,before+3);
  assert.equal(context.doGet({}).retrieved_at,new Date(now).toISOString());
  // A timing transport failure must not suppress the next four minutes.
  now+=60000;
  props.delete('MINUTE_TIMING');
  const fetch=context.UrlFetchApp.fetchAll;
  context.UrlFetchApp.fetchAll=()=>{throw new Error('market/timings unavailable');};
  assert.throws(()=>context.captureSessionMinute(),/timings unavailable/);
  context.UrlFetchApp.fetchAll=fetch;
  now+=60000;
  context.captureSessionMinute();
  assert.equal(files.length,before+4);
  assert.equal(status().last_success.at,new Date(now).toISOString());

  // A failed upload returning after the next success cannot clear its claim.
  now+=60000;
  let first=true;
  context.writePilotArchive_=(...args)=>{
    if (!first) return upload(...args);
    first=false;
    now+=60000;
    context.captureSessionMinute();
    throw new Error('late upload failure');
  };
  assert.throws(()=>context.captureSessionMinute(),/archive write/);
  context.writePilotArchive_=upload;
  assert.equal(props.get('PILOT_CLAIM_MINUTE'),String(Math.floor(now/60000)));
  assert.equal(stored('LAST_PILOT_ERROR').slot,Math.floor(now/60000)-1);
  assert.equal(status().last_success.at,new Date(now).toISOString());
  assert.equal(files.length,before+5);
  now+=60000;
  props.set('MINUTE_RUNTIME',JSON.stringify({buckets:[[Math.floor(now/900000)*900000,84*60000]]}));
  context.captureSessionMinute();
  assert.equal(stored('LAST_PILOT_BUDGET_SKIP').limit_ms,85*60000-90000,'protect the close');
  assert.equal(files.length,before+5);
  assert(!stateLocked);
}

{
  const day='2026-12-07', t=hm=>Date.parse(day+'T'+hm+':00+05:30');
  const row=(exchange,start,end)=>({exchange,start_time:t(start),end_time:t(end)});
  const hours=context.commonSession_([row('BFO','09:15','15:45'),row('NFO','11:30','12:30'),row('NFO','09:15','10:00')],day);
  assert.equal(hours.exchanges.NFO.windows.length,2);
  assert.equal(context.pilotPeriod_(hours.exchanges.NFO,t('10:30')),undefined);
  assert.equal(context.pilotPeriod_(hours.exchanges.NFO,t('11:30')).end,t('12:30'));
  assert.equal(context.pilotPeriod_(hours.exchanges.BFO,t('10:30')).end,t('15:45'));
  assert.throws(()=>context.commonSession_([row('NFO','09:15','10:00'),row('NFO','09:30','11:45')],day),/Overlapping/);
}

// Exercise the deployed client with concurrent published, direct and per-index receipts.
async function testPilotRecovery() {
  const day = '2026-12-07';
  now = Date.parse(day+'T12:00:00+05:30');
  const start = now-3600000, end = now+7200000, names = Object.keys(keys);
  const report = (at, symbols) => {
    const stamp = new Date(at).toISOString();
    return {feed:'index-pilot',schema:1,provider:'Upstox',status:symbols.length===3?'complete':'partial',mode:'snapshot',
      day,retrieved_at:stamp,exchange_session:{day,start,end},catalogue:{day,indices:Object.fromEntries(symbols.map(sym=>
        [sym,{option_expiries:[expiry],contracts:{[expiry]:{lot_size:30,weekly:false}}}]))},
      records:[{label:'quotes',retrieved_at:stamp,data:Object.fromEntries(symbols.map(sym=>[sym,{instrument_token:keys[sym],last_price:100,timestamp:stamp}]))},
        ...symbols.map(sym=>({label:sym+'|'+expiry,data:[{underlying_key:keys[sym],expiry}]}))]};
  };
  const full=report(now-60000,names), partial=report(now,[names[0]]), recovered=report(now-10000,[names[1]]);
  let published=full, direct=null, retryOK=false;
  const lastCalls={}, applied={};
  const client=vm.createContext({window:{},Date:Clock,AbortSignal,URL,fetch:async url=>{
    let value;
    if (url==='secondary-latest-snapshot.json') value=published;
    else if (url.startsWith('https:')) {
      const sym=new URL(url).searchParams.get('symbol');
      if (sym) { lastCalls[sym]=(lastCalls[sym] || 0)+1; value=retryOK && sym===names[1] ? recovered : null; }
      else value=direct;
    }
    return {ok:!!value,json:async()=>value};
  }});
  for (const file of ['snapshot-metrics.js','index-pilot.js'])
    vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts',file),'utf8'),client);
  const pilot=client.window.IndexPilot;
  pilot.setHandlers({loadPricingInputs:async()=>{},afterRefresh(){},apply(p,scoped){
    for (const sym of Object.keys(scoped)) applied[sym]=p.retrieved_at;
  }});
  await Promise.all([pilot.refresh(true),pilot.loadPublishedSnapshot()]);
  for (const sym of names) {
    assert.equal(applied[sym],full.retrieved_at,'Cold start recovers all three indices during a direct-feed outage');
    assert.equal(pilot.statusFor(sym).verified,false,'A published copy cannot assert a live connection');
  }
  direct=partial;
  await pilot.refresh(true);
  assert(pilot.statusFor(names[0]).verified);
  assert(!pilot.statusFor(names[1]).verified);
  assert.equal(lastCalls[names[1]],1,'A partial capture prompts recovery even with an older published receipt');
  direct={feed:'index-pilot',unchanged:true,retrieved_at:partial.retrieved_at};
  retryOK=true;
  await pilot.refresh(true);
  assert.equal(lastCalls[names[1]],1,'Throttle repeated requests for the retained archive');
  now+=300000;
  await pilot.refresh(true);
  assert.equal(lastCalls[names[1]],2);
  assert.equal(applied[names[1]],recovered.retrieved_at,'An unchanged response retries missing symbols after an outage');
  assert(!pilot.statusFor(names[1]).verified);
  await pilot.loadPublishedSnapshot();
  assert.equal(applied[names[0]],partial.retrieved_at);
  assert.equal(applied[names[1]],recovered.retrieved_at);
  published=report(now-1000,names);
  await pilot.loadPublishedSnapshot();
  assert(!pilot.statusFor(names[0]).verified);
  direct=report(now-2000,names);
  await pilot.refresh(true);
  assert.equal(applied[names[0]],published.retrieved_at,'An older direct capture cannot roll the display back');
  assert(!pilot.statusFor(names[0]).verified);
  direct={...published,expiry_iv_history:{day,series:{SENSEX:[[now-60000,100,15]]}}};
  delete applied.SENSEX;
  await pilot.refresh(true);
  assert.equal(applied.SENSEX,published.retrieved_at,'Equal-time live response restores the missing minute history');
  assert(pilot.statusFor(names[0]).verified,'An equal direct observation can confirm the published receipt');
}
testPilotRecovery().then(testPilotResilience).catch(error=>{console.error(error);process.exitCode=1;});

// All retries run under the original minute claim. No live URL or Drive access.
function testPilotResilience(){
  const day='2026-12-29', open=Date.parse(day+'T09:15:00+05:30'), key='NSE_INDEX|Nifty Fin Service';
  const window={start:open,end:open+390*60000};
  const session={day,...window,exchanges:{NFO:window}};
  const p=context.PropertiesService.getScriptProperties(), chains=[{sym:'FINNIFTY',expiry:day}];
  function reset(ms=29000){
    now=open+ms;
    props.set('PILOT_CLAIM_MINUTE',String(Math.floor(now/60000)));
    for(const k of ['PILOT_RETRY_ADDRESS','PILOT_RETRY_FIN_OPEN','MINUTE_RUNTIME','LATEST_FINNIFTY','LATEST_PILOT'])props.delete(k);
  }
  const mock=(iv=0,call=29.27)=>[28350,28400,28450].map((strike,i)=>({
    expiry:day,underlying_key:key,strike_price:strike,underlying_spot_price:28414,
    call_options:{instrument_key:'NSE_FO|'+(21+i),market_data:{},option_greeks:{iv:call}},
    put_options:{instrument_key:'NSE_FO|'+(41+i),market_data:{},option_greeks:{iv}}
  }));
  const sleep=ms=>{assert(!stateLocked);now+=ms;};
  context.Utilities.sleep=sleep;
  for(const mode of ['good','later','duplicate','differentATM','differentID','wrongExpiry','noPut',
    'noCall','partial','swapped','timeout','late','budget','alreadyGood','noClaim','wrongDay']){
    reset(mode==='late'?48000:mode==='later'?88000:29000);
    const old=mock(mode==='alreadyGood'?19:0), rows=[old], fresh=mock(24.6,33.26);
    if(mode==='duplicate')fresh[2].strike_price=28400;
    if(mode==='differentATM')fresh.forEach(x=>x.underlying_spot_price=28432);
    if(mode==='differentID')fresh[1].call_options.instrument_key='NSE_FO|888';
    if(mode==='swapped')fresh.reverse().forEach(r=>[r.put_options.instrument_key,r.call_options.instrument_key]=[r.call_options.instrument_key,r.put_options.instrument_key]);
    if(mode==='wrongExpiry')fresh[1].expiry='2027-01-25';
    if(mode==='noPut')fresh[1].put_options.option_greeks.iv=0;
    if(mode==='noCall')fresh[1].call_options.option_greeks.iv=null;
    if(mode==='partial')fresh.pop();
    if(mode==='budget')props.set('MINUTE_RUNTIME',JSON.stringify({start:open,ms:79*60000}));
    if(mode==='noClaim')props.delete('PILOT_CLAIM_MINUTE');
    if(mode==='wrongDay')session.exchanges.NFO.start+=60000;
    let calls=0;
    context.UrlFetchApp.fetchAll=req=>{
      assert.equal(req.length,1);assert.equal(req[0].timeoutSeconds,4);assert(!stateLocked);
      calls++;if(mode==='timeout')throw Error('timeout');
      now+=600;
      return [{getResponseCode:()=>200,getContentText:()=>JSON.stringify({status:'success',data:fresh})}];
    };
    const start=now, run=()=>context.pilotOpeningRetry_(session,start,p,chains,rows,new Date(start).toISOString());
    const value=run();
    assert.equal(!!value,mode==='good',mode);
    if(value){
      assert.equal(value.data[1].call_options.option_greeks.iv,33.26);
      assert.equal(value.data[1].put_options.option_greeks.iv,24.6);
      assert.equal(Date.parse(value.stamp),start+5100);
    }
    assert.equal(old[1].call_options.option_greeks.iv,29.27);
    assert.equal(run(),null);
    assert.equal(calls,Number(!['late','later','budget','alreadyGood','noClaim','wrongDay'].includes(mode)),mode);
    session.exchanges.NFO.start=open;
  }
  reset();
  const problem='Address unavailable: https://api.upstox.com/v2/option/chain?instrument_key=fixture';
  for(const message of ['Broker HTTP 429','Broker HTTP 401','timeout',problem.replace('upstox','example'),problem]){
    let attempts=0;
    context.UrlFetchApp.fetchAll=items=>{
      assert(!stateLocked);
      if(++attempts===1)throw new Error(message);
      assert.equal(items[0].timeoutSeconds,4);
      return [{getResponseCode:()=>200,getContentText:()=>JSON.stringify({status:'success',data:mock()})}];
    };
    if(message===problem)assert.equal(context.pilotChains_(chains,p,session,now)[0].length,3);
    else assert.throws(()=>context.pilotChains_(chains,p,session,now));
    assert.equal(attempts,message===problem?2:1);
  }
  context.UrlFetchApp.fetchAll=()=>{throw Error(problem);};
  const before=now;
  assert.throws(()=>context.pilotChains_(chains,p,session,now));
  assert.equal(now,before);
  reset();
  const state=new Map(), epoch=new Date(now).toISOString();
  const entry={label:'FINNIFTY|'+day,straddle_anchor_strike:28400,straddle_history:[[now,1]],dual_straddle_history:[[now,2]]};
  context.Utilities.DigestAlgorithm={SHA_256:1};context.Utilities.Charset={UTF_8:1};
  context.Utilities.computeDigest=(_,txt)=>require('node:crypto').createHash('sha256').update(txt).digest();
  context.Utilities.base64EncodeWebSafe=buf=>buf.toString('base64url');
  context.CacheService={getScriptCache:()=>({put:(k,v,n)=>{assert.equal(n,180);state.set(k,v);},get:k=>state.get(k)})};
  const keep=()=>context.rememberPilotHistory_({day,retrieved_at:epoch,records:[entry]},'fixture');
  const latest={id:'fixture',stamp:epoch,history:keep()};
  const read=arg=>context.recalledPilotHistory_(arg,entry.label);
  assert.equal(read(latest).straddle_anchor_strike,28400);
  assert.equal(read({...latest,id:'other'}),null);
  assert.equal(read({...latest,stamp:'old'}),null);
  for(const [k,v] of state)state.set(k,v.replace('28400','28450'));
  assert.equal(read(latest),null);
  state.clear();assert.equal(read(latest),null);
  entry.straddle_history=['x'.repeat(98000)];assert.equal(keep(),undefined);
  context.CacheService.getScriptCache=()=>{throw Error('unavailable');};
  assert.equal(read(latest),null);
  console.log('Opening chain, address failure, minute budget and receipt-bound history passed');
}
