// Offline checks of the Apps Script API contract. No Google or broker requests.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {gzipSync, gunzipSync} = require('node:zlib');
const source = fs.readFileSync(process.env.COLLECTOR_SOURCE_PATH || path.join(__dirname, '../../volatility_lab/cloud/apps_script/Code.gs'), 'utf8').replace(/\r\n/g,'\n');
// Simulate the next normal invocation after a lost receipt. Never retry
// an uncertain write inside the same invocation or accept a short file.
{
  let writes=0, result;
  const save=vm.runInNewContext(source.slice(source.indexOf('function save_('),source.indexOf('function catalogue_('))+'\n;save_',{
    Utilities:{newBlob:value=>value,gzip:()=>({getBytes:()=>[1,2,3],setName(){}})},
    folder_:()=>({createFile(){
      writes++;
      if(result==='lost')throw Error('Drive reply lost');
      return {getSize:()=>result,getId:()=>'complete'};
    }})
  });
  for(result of ['lost',0,2]){
    const prior=writes;
    assert.throws(()=>save('fixture',{}),/reply lost|archive write incomplete/);
    assert.equal(writes,prior+1);
  }
  result=3;
  assert.equal(save('fixture',{}),'complete');
  assert.equal(writes,4);
}
const values = new Map();
const cached = new Map();
const cloud = vm.createContext({
  Date, console,
  PropertiesService: {getScriptProperties: () => ({
    getProperty: key => values.get(key),
    getProperties: () => Object.fromEntries(values),
    setProperty: (key, value) => values.set(key, value),
    deleteProperty: key => values.delete(key),
  })},
  CacheService: {getScriptCache: () => ({
    get: key => cached.get(key),
    put: (key, value, ttl) => { assert.equal(ttl, key.startsWith('owner_verified_') ? 300 : 55); cached.set(key, value); },
  })},
  ContentService: {
    MimeType: {JSON: 'json', JAVASCRIPT: 'javascript'},
    createTextOutput: text => ({setMimeType: mime => ({text, mime})}),
  },
  Utilities: {formatDate: date => date.toISOString().slice(0, 10)},
  LockService: {getUserLock:()=>({waitLock(){},releaseLock(){}}),
    getScriptLock: () => ({tryLock: () => true, releaseLock: () => {}})},
});
assert.doesNotMatch(source, /(?:\|\||&&|\?\?)=/, 'The Apps Script deployment parser rejects logical assignment');
vm.runInContext(source, cloud);
const get = parameter => cloud.doGet({parameter});
assert(!source.includes('recorded_replay'), 'Public Backtest proxy has been retired');
{
  const desk=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/expiry-chain.js'),'utf8')+';ExpiryChain');
  const day='2026-12-08', start=Date.parse(day+'T11:29:00+05:30');
  const props=cloud.PropertiesService.getScriptProperties();
  function record(at,iv,options={}) {
    const stamp=new Date(at).toISOString();
    const rec={label:'NIFTY|'+day,chain_retrieved_at:stamp,data:[25100,25050].map(k=>({
      strike_price:k,underlying_spot_price:25075,expiry:day,underlying_key:'NSE_INDEX|Nifty 50',
      call_options:{instrument_key:'NSE_FO|C'+k,option_greeks:{iv}},put_options:{instrument_key:'NSE_FO|P'+k,option_greeks:{iv:20}}}))};
    const report={mode:'snapshot',status:'complete',day,retrieved_at:stamp,catalogue:{indices:{NIFTY:{option_expiries:[day]}}},records:[rec],...options};
    const updates=cloud.expiryMinuteUpdates_(props,report);
    for (const [key,value] of Object.entries(updates)) values.set(key,value);
    return {snap:desk.capture(rec,'NIFTY',day,stamp),updates};
  }
  const first=record(start+1000,16).snap;
  record(start+120000,14);
  record(start+121000,0); // Later capture removes IV, retaining the observed ATM strike.
  record(start+120500,30);
  assert.deepEqual(Object.keys(record(start+180000,12,{status:'partial'}).updates),[]);
  assert.deepEqual(Object.keys(record(start+180000,12,{catalogue:{}}).updates),[]);
  const last=record(start+240000,12).snap;
  const history=through=>JSON.parse(JSON.stringify(cloud.expiryMinuteHistory_(Object.fromEntries(values),day,through).series));
  assert.deepEqual(history(start+240000),{NIFTY:[[first.at,first.atm,first.iv],[start+121000,25050,null],[last.at,last.atm,last.iv]]});
  assert.equal(history(start+100000).NIFTY.length,1);
  assert.deepEqual(Object.keys(cloud.expiryMinuteHistory_(Object.fromEntries(values),'2026-12-09',start+86400000).series),[]);
  assert.equal(Object.keys(history(start+240000)).length,1);
  for (const key of [...values.keys()]) if (key.startsWith('EXPIRY_IV_')) values.delete(key);
}
{
  // Reloaded 0DTE charts merge these compact tuples without seeing the raw
  // contracts. Neither collector may cache a neighbouring strike across a gap.
  const pilot=vm.createContext({Date,Utilities:cloud.Utilities});
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../../volatility_lab/cloud/index_pilot/Code.gs'),'utf8'),pilot);
  const symbols={NIFTY:'NSE_INDEX|Nifty 50',BANKNIFTY:'NSE_INDEX|Nifty Bank',SENSEX:'BSE_INDEX|SENSEX',
    FINNIFTY:'NSE_INDEX|Nifty Fin Service',MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
  const day='2026-12-08', stamp=day+'T10:10:00+05:30', at=Date.parse(stamp);
  for (const [symbol,key] of Object.entries(symbols)) {
    const collector=['NIFTY','BANKNIFTY'].includes(symbol)?cloud:pilot;
    const cache=(spot,grid,edit=()=>{})=>{
      const data=grid.map(k=>({underlying_key:key,underlying_spot_price:spot,expiry:day,strike_price:k,
        call_options:{instrument_key:'C'+k,option_greeks:{iv:16}},put_options:{instrument_key:'P'+k,option_greeks:{iv:18}}}));
      edit(data);
      const report={day,mode:'snapshot',status:'complete',retrieved_at:stamp,
        catalogue:{indices:{[symbol]:{option_expiries:[day]}}},records:[{label:symbol+'|'+day,retrieved_at:stamp,data}]};
      const before=JSON.stringify(report);
      const updates=collector.expiryMinuteUpdates_({getProperty:()=>null},report);
      assert.equal(JSON.stringify(report),before,'Raw observations stay unchanged');
      const value=updates['EXPIRY_IV_'+symbol+'_'+new Date(at).getUTCHours()];
      return value ? JSON.parse(value).rows[new Date(at).getUTCMinutes()] : null;
    };
    assert.equal(cache(25001,[25100,24950,25050,24900]),null,symbol+' missing ATM');
    assert.equal(cache(25001,[24900,24950]),null,symbol+' below spot only');
    assert.equal(cache(25001,[25050,25100]),null,symbol+' above spot only');
    assert.equal(cache(25000,[25000,25000]),null,symbol+' duplicate');
    assert.equal(cache(25000,[25000,25050],rows=>{rows[1].underlying_spot_price=25050;}),null,
      symbol+' raw and cached IV both reject conflicting chain spots');
    assert.deepEqual(cache(25000,[25000]),[at,25000,17],symbol+' exact strike');
    assert.deepEqual(cache(25050,[25100,25000,24900]),[at,25000,17],symbol+' use the listing grid and lower tie');
    for (const id of [undefined,'   ',' P25000 ']) {
      assert.deepEqual(cache(25000,[25000],rows=>{rows[0].call_options.instrument_key=id;}),[at,25000,null],symbol);
    }
  }
}
{
  const today = new Date('2026-11-25T05:00:00Z');
  const scope = {futures:[{expiry:'2026-11-23'},{expiry:'2026-12-29'}],
    option_expiries:['2026-11-23','2026-12-01','2026-12-29']};
  const saved = {day:'2026-11-23',indices:{NIFTY:scope,BANKNIFTY:scope}};
  values.set('CATALOGUE',JSON.stringify(saved));
  cloud.UrlFetchApp = {fetch:()=>({getResponseCode:()=>503})};
  const fallback = cloud.catalogue_(today);
  assert.equal(fallback.day,saved.day);
  assert.deepEqual(Array.from(fallback.indices.NIFTY.option_expiries),['2026-12-01','2026-12-29']);
  assert.equal(fallback.indices.BANKNIFTY.futures.length,1);
  assert.deepEqual(JSON.parse(values.get('CATALOGUE')),saved);
  values.delete('CATALOGUE');
  assert.throws(()=>cloud.catalogue_(today),/Instrument master unavailable/);
}
for (const action of ['ledger','forward_ledger']) {
  assert.equal(JSON.parse(get({action}).text).error, 'Unknown data action');
}
values.set('LATEST_SNAPSHOT_FILE_ID', 'fixture');
cached.set('DOGET_CAPTURE_DATA_V1_fixture', JSON.stringify({status: 'obsolete', file_id:'private'}));
cached.set('DOGET_CAPTURE_DATA_V2_fixture', JSON.stringify({status: 'complete'}));
assert.equal(JSON.parse(get({action: 'latest'}).text).status, 'complete');
const jsonp=get({action: 'latest',callback:'onSnapshot'});
assert.equal(jsonp.mime,'javascript');
let received;
vm.runInNewContext(jsonp.text,{onSnapshot: value=>{received=value;}});
assert.equal(received.status,'complete');
for (const callback of ['x);alert(1)//','obj.call','constructor.constructor','x[','a'.repeat(65)]) {
  assert.equal(JSON.parse(get({action:'latest',callback}).text).error,'Invalid callback');
}
for (const action of ['eod_backfill','backfill_eod','manual_download','download_muhurat','candles']) {
  assert.equal(JSON.parse(get({action}).text).error, 'Unknown data action');
}
values.set('LAST_SNAPSHOT',JSON.stringify({status:'complete',forward_test_ledger:{private:true}}));
const status = JSON.parse(get({action:'status'}).text);
assert.deepEqual(Object.keys(status).sort(), ['archive_storage','interval','last_snapshot_at_ms','mode',
  'runtime_limit_minutes','runtime_used_ms','triggers','watchdog_at_ms']);
assert.equal(cloud.runtimePolicy_(cloud.PropertiesService.getScriptProperties()).eod_reserve_minutes,0);
assert.deepEqual(cloud.marketFieldsOnly_(JSON.parse(values.get('LAST_SNAPSHOT'))),{status:'complete'});
assert.match(source,/capture_profile: 'minute_snapshots_only'/);
assert.throws(() => cloud.capture_('eod'), /Unsupported capture mode/);
// The expiry desk accepts only paired two-sided books at the fixed anchor and
// the nearest listed strike to spot; no LTP fallback and no distance synthesis.
vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/snapshot-metrics.js'),'utf8'),cloud);
// Apps Script and Pages deploy separately. Compare the shipped functions in isolated runtimes.
const pilotMetrics = {};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../volatility_lab/cloud/index_pilot/SnapshotMetrics.gs'),'utf8'),pilotMetrics);
for (const name of ['pairedBookMid_', 'dualStraddlePoint_', 'timestampMillis_', 'captureQuoteFresh_']) {
  assert.equal(String(pilotMetrics[name]).replaceAll('\r\n','\n'),String(cloud[name]).replaceAll('\r\n','\n'),
    name+' differs between the collector and dashboard');
}
const quoteAt = new Date().toISOString();
const leg = (bid, ask) => ({market_data: {quote_source: 'Upstox /v2/market-quote/quotes', quote_timestamp: quoteAt,
  bid_price: bid, ask_price: ask, bid_qty: 75, ask_qty: 75}, option_greeks: {iv: 24}});
const dualRec = {label: 'NIFTY|2026-11-17', retrieved_at: quoteAt, straddle_anchor_strike: 25000, data: [
  {underlying_spot_price: 25040, strike_price: 25000, call_options: leg(41, 43), put_options: leg(21, 23)},
  {underlying_spot_price: 25040, strike_price: 25050, call_options: leg(18, 20), put_options: leg(48, 50)}]};
const dual = cloud.dualStraddlePoint_(dualRec, quoteAt);
assert.equal(dual.rollAtm, 25050, 'Rolling strike is the nearest listed strike to spot');
assert.equal(dual.anchorK, 25000);
assert.equal(dual.rollStrad, 68);
assert.equal(dual.anchorStrad, 64);
assert.equal(cloud.dualStraddlePoint_({...dualRec, data: [
  {underlying_spot_price: 25040, strike_price: 25050, call_options: leg(18, 20),
    put_options: {market_data: {quote_source: 'rest', quote_timestamp: quoteAt,
      bid_price: 48, ask_price: 50, bid_qty: 75, ask_qty: 75}}}]}, quoteAt), null,
  'One recorded leg is not a straddle mark');

const book = overrides => ({market_data:{...leg(41,43).market_data,...overrides}});
const coverage = cloud.optionBookCoverage_({retrieved_at:quoteAt,data:[
  {call_options:book({}), put_options:book({bid_qty:64})},
  {call_options:book({quote_timestamp:new Date(Date.parse(quoteAt)+1).toISOString()}), put_options:book({quote_source:'chain'})},
  {call_options:book({ask_price:40}), put_options:book({quote_timestamp:new Date(Date.parse(quoteAt)-120001).toISOString()})},
  {call_options:book({}), put_options:null}
]},65);
assert.deepEqual({...coverage},{sides:8,fresh:4,oneLot:2});

// Drive can return empty intermediate pages. The order and date filter are
// applied by the server before pagination, just as they are on the real API.
values.set('ARCHIVE_FOLDER_ID', 'arch-folder');
cached.clear();
const stamp = '2026-11-25T10:10:00Z';
const latest = {schema: 1, day: '2026-11-25', mode: 'snapshot', status: 'complete',
  provider: 'Upstox', nfo_session_validated: true, records: [{label: 'quotes'}], retrieved_at: stamp};
const archives = [
  {id: 'empty', name: '2026-11-26_snapshot_154000_complete.json.gz', size: '0'},
  {id: 'partial', name: '2026-11-26_snapshot_153900_partial.json.gz', size: '78'},
  {id: 'new', name: '2026-11-25_snapshot_154000_complete.json.gz', size: '275', data: latest},
  {id: 'old', name: '2026-11-18_eod_154500_complete.json.gz', size: '45',
    data: {day: '2026-11-18', status: 'complete', records: [], forward_test_ledger: {secret: 1}}},
];
const calls = [];
const reads = [];
let blankPages = 0;
cloud.ScriptApp = {getOAuthToken: () => 'test-token'};
cloud.DriveApp = {
  Access:{PRIVATE:'private'},
  getRootFolder:()=>({getOwner:()=>({getEmail:()=>'owner@example.invalid'})}),
  getFolderById: id => ({getId: () => id, isTrashed:()=>false, getSharingAccess:()=>'private',
    getOwner:()=>({getEmail:()=>'owner@example.invalid'})}),
  getFileById: id => {
    const file = archives.find(row => row.id === id);
    if (!file) throw Error('Missing file');
    return {getSize: () => Number(file.size), getBlob: () => {
      reads.push(id);
      if (file.readError) throw file.readError;
      return file.bytes || gzipSync(JSON.stringify(file.data));
    }, getId: () => id};
  },
};
cloud.Utilities.ungzip = bytes => ({getDataAsString: () => gunzipSync(bytes).toString('utf8')});
cloud.UrlFetchApp = {
  fetch: url => {
    const params = new URL(url).searchParams;
    calls.push(params);
    const prefix = /name contains '([^']+)'/.exec(params.get('q'));
    const files = archives.filter(f => !prefix || f.name.startsWith(prefix[1]));
    const page = Number(params.get('pageToken') || 0);
    // The fixtures are in descending filename order. Within a requested
    // day their modification order matches their insertion order.
    const offset = page - blankPages;
    const listed = offset < 0 ? [] : files.slice(offset, offset + 1);
    const nextPageToken = offset + 1 < files.length ? String(page + 1) : undefined;
    return {getResponseCode: () => 200,
      getContentText: () => JSON.stringify({files: listed, nextPageToken})};
  },
};
const response = parameter => JSON.parse(get(parameter).text);
values.delete('ARCHIVE_FOLDER_ID');
assert.throws(()=>cloud.folder_(), /Set ARCHIVE_FOLDER_ID/);
values.set('ARCHIVE_FOLDER_ID','arch-folder');
const originalRoot = cloud.DriveApp.getRootFolder;
cloud.DriveApp.getRootFolder = ()=>({getOwner:()=>({getEmail:()=>'another@example.invalid'})});
assert.throws(()=>cloud.folder_(), /owner or sharing mismatch/);
cloud.DriveApp.getRootFolder = originalRoot;
cloud.DriveApp.getStorageUsed=()=>1e9;
cloud.DriveApp.getStorageLimit=()=>2e9;
assert.equal(cloud.archiveStorage_(),'low');
cloud.DriveApp.getStorageLimit=()=>40e9;
assert.equal(cloud.archiveStorage_(),'low');
cloud.DriveApp.getStorageLimit=()=>41e9;
assert.equal(cloud.archiveStorage_(),'ok');
blankPages = 21;
assert.deepEqual(response({action: 'list_days'}).days, ['2026-11-25', '2026-11-18']);
assert(calls.every(p => p.get('orderBy') === 'name desc' && p.get('fields').includes('size')));
calls.length = 0;
blankPages = 51;
assert.deepEqual(response({day: '2026-11-18'}), {day: '2026-11-18', status: 'complete', records: []});
assert.equal(calls.length, 52);
assert(calls.every(p => p.get('orderBy') === 'modifiedTime desc'
  && p.get('q').includes("name contains '2026-11-18_'")));
assert.equal(response({day: '2026-11-26'}).error, 'No complete archive for 2026-11-26');
calls.length = 0;
assert.equal(response({day: "x'"}).error, 'Data temporarily unavailable');
assert.equal(calls.length, 0);

blankPages = 1;
for (const id of ['empty', 'deleted']) {
  values.set('LATEST_SNAPSHOT_FILE_ID', id);
  values.set('LAST_SNAPSHOT', JSON.stringify({status: 'complete', file_id: id, retrieved_at: stamp}));
  const recovered = response({since: stamp});
  assert.equal(recovered.retrieved_at, stamp);
  assert.deepEqual(recovered.records, latest.records);
  assert.equal(recovered.unchanged, undefined);
  assert.equal(cached.has('DOGET_CAPTURE_DATA_V1_' + id), false);
}
const badStamp = '2026-11-26T10:10:00Z';
const truncated = gzipSync(JSON.stringify(latest)).subarray(0, -8);
const broken = [
  {id: 'truncated', name: '2026-11-26_snapshot_154000_complete.json.gz', bytes: truncated},
  {id: 'malformed', name: '2026-11-26_snapshot_153900_complete.json.gz', bytes: gzipSync('{"records":')},
  {id: 'partial-body', name: '2026-11-26_snapshot_153800_complete.json.gz', data: {...latest, status: 'partial'}},
].map(file => ({size: '60', ...file}));
archives.unshift(...broken);
values.set('LATEST_SNAPSHOT_FILE_ID', 'truncated');
values.set('LAST_SNAPSHOT', JSON.stringify({status: 'complete', file_id: 'truncated', retrieved_at: badStamp}));
for (const parameter of [{since: badStamp}, {}]) {
  reads.length = 0;
  const recovered = response(parameter);
  assert.equal(recovered.retrieved_at, stamp, 'skip damaged archives, including on a conditional read');
  assert.deepEqual(recovered.records, latest.records);
  assert.deepEqual(reads, ['truncated', 'malformed', 'partial-body', 'new']);
  assert.equal(cached.has('DOGET_CAPTURE_DATA_V1_truncated'), false);
}
assert.equal(response({day: '2026-11-26'}).error, 'No complete archive for 2026-11-26');
const eod = {day: '2026-11-27', target_day: '2026-11-26', status: 'complete', records: []};
archives.push({id: 'eod', name: '2026-11-26_eod_153000_complete.json.gz', size: '70', data: eod});
assert.deepEqual(response({day: '2026-11-26'}), eod);
archives.unshift({id: 'unvalidated', name: '2026-11-27_snapshot_154000_complete.json.gz', size: '70',
  data: {...latest, nfo_session_validated: false, retrieved_at: badStamp}});
values.delete('LATEST_SNAPSHOT_FILE_ID');
assert.equal(response({}).retrieved_at, stamp, 'apply live validation to listed snapshots as well');

values.set('LATEST_SNAPSHOT_FILE_ID', 'new');
values.set('LAST_SNAPSHOT', JSON.stringify({status: 'complete', file_id: 'new', retrieved_at: badStamp}));
assert.equal(response({since: badStamp}).retrieved_at, stamp, 'use the timestamp inside the archive');
values.set('LAST_SNAPSHOT', JSON.stringify({status: 'complete', file_id: 'new', retrieved_at: stamp}));
cached.clear();
reads.length = 0;
assert.equal(response({since: stamp}).unchanged, true);
assert.equal(response({since: stamp}).unchanged, true);
assert.deepEqual(reads, ['new'], 'cache a validated timestamp across conditional reads');
broken[0].readError = Error('Drive quota exceeded');
assert.match(response({day: '2026-11-26'}).error, /^Data temporarily unavailable$/);

archives.splice(0, archives.length, ...Array.from({length: 65}, (_, i) => {
  const day = new Date(Date.UTC(2026, 10, 28 - i)).toISOString().slice(0, 10);
  return {id: day, name: day + '_snapshot_120000_complete.json.gz', size: '80'};
}));
blankPages = 0;
const days = response({action: 'list_days'}).days;
assert.deepEqual(days, archives.slice(0, 60).map(f => f.id));

// Run the primary capture handler on either side of the December expiry cutoff.
{
  const day='2026-12-08', next='2026-12-15';
  let now;
  class Clock extends Date {
    constructor(...args) { super(...(args.length ? args : [now])); }
    static now() { return now; }
  }
  const collector=vm.createContext({Date:Clock,console:{log(){}},Utilities:{formatDate:()=>'154500'}});
  vm.runInContext(source,collector);
  collector.day_=()=>day;
  collector.marketClosed_=()=>false;
  collector.marketWindow_=()=>({special:false});
  collector.props_=()=>({getProperty:()=>null,setProperty(){}});
  collector.save_=()=>'archive';
  collector.attachStraddleAnchors_=()=>{};
  collector.enrichSnapshotInputs_=report=>{report.input_diagnostics=[];};
  collector.catalogue_=()=>({day,indices:{NIFTY:{option_expiries:[day,next],option_lot_sizes:{[day]:65,[next]:65},
    futures:[{expiry:day,instrument_key:'old'},{expiry:next,instrument_key:'later'}]}}});
  collector.apiAll_=requests=>requests.map(req=>({...req,data:req.label==='quotes'
    ? Object.fromEntries(req.params.instrument_key.split(',').map(k=>[k,{instrument_token:k}]))
    : [{expiry:req.params.expiry_date,underlying_key:req.params.instrument_key,underlying_spot_price:100}]}));
  for (const [clock,expired] of [['15:29:59',false],['15:30:00',true],['15:45:02',true]]) {
    now=Date.parse(day+'T'+clock+'+05:30');
    const report=collector.capture_('snapshot');
    assert.equal(report.status,'complete');
    assert(report.records.some(r=>r.label==='NIFTY|'+next));
    assert.equal(report.records.some(r=>r.label==='NIFTY|'+day),!expired);
    assert.equal(Object.hasOwn(report.records[0].data,'old'),!expired);
    assert.equal(Object.hasOwn(report.catalogue.indices.NIFTY.option_lot_sizes,day),!expired);
  }
}

// Every response in a successful batch keeps its receipt even when an earlier
// slot needs a serial retry. A broker throttle applies to the entire invocation.
{
  const day='2026-12-29', ms=t=>Date.parse(day+'T'+t+'+05:30');
  let now, codes, singles, batches, retryCode, scheduled;
  class Clock extends Date {
    constructor(...args) {super(...(args.length ? args : [now]));}
    static now() {return now;}
  }
  const values=new Map([['UPSTOX_TOKEN','fixture']]);
  const props={getProperty:k=>values.get(k),setProperty:(k,v)=>values.set(k,v)};
  const ctx=vm.createContext({Date:Clock,console:{log(){}},PropertiesService:{getScriptProperties:()=>props},
    Utilities:{sleep:n=>now+=n,formatDate:()=>day},UrlFetchApp:{
      fetchAll(requests){
        batches++;
        now+=1000;
        return requests.map(({url},i)=>response(url,batches===1 ? codes[i] : 200));
      },
      fetch(url){singles++;now+=8000;return response(url,retryCode);}
    }});
  vm.runInContext(source,ctx);
  function response(url,code) {
    const key=new URL(url).searchParams.get('instrument_key');
    const data=url.includes('/option/chain') ? [{underlying_key:key,expiry:day,strike_price:100,underlying_spot_price:100,
      call_options:{instrument_key:'NSE_FO|1',option_greeks:{iv:14}},put_options:{instrument_key:'NSE_FO|2',option_greeks:{iv:16}}}]
      : Object.fromEntries(key.split(',').map(k=>[k,{instrument_token:k,timestamp:now}]));
    return {getResponseCode:()=>code,getContentText:()=>{now+=100;return JSON.stringify({status:'success',data});}};
  }
  ctx.save_=()=>'fixture';
  ctx.minute_=()=>620;
  ctx.marketWindow_=()=>scheduled || {closed:false};
  ctx.catalogue_=()=>({day,indices:{NIFTY:{option_expiries:[day],futures:[]},BANKNIFTY:{option_expiries:[day],futures:[]}}});
  function run(time,statuses,retry=200){
    now=ms(time); codes=statuses; retryCode=retry; singles=batches=0;
    return ctx.capture_('snapshot',true);
  }
  for(const [start,received] of [['10:14:54','10:14:55'],['15:29:54','15:29:55']]) {
    const result=run(start,[503,200,200]);
    assert.equal(result.status,'complete');
    assert.equal(singles,1);
    assert(Date.parse(result.records[0].retrieved_at)>=ms(received)+8000);
    for(const rec of result.records.slice(1)) assert.equal(Date.parse(rec.chain_retrieved_at),ms(received));
    const rows=Object.values(ctx.expiryMinuteUpdates_(props,result));
    assert.equal(rows.length,2);
    for(const value of rows) assert.deepEqual(JSON.parse(value).rows.find(Boolean),[ms(received),100,15]);
  }
  for(const [responses,expectedRetries] of [[[429,429,429],0],[[503,429,200],0],[[503,503,200],1]]){
    const result=run('10:14:54',responses,429);
    assert.equal(result.status,'partial');
    assert.deepEqual([singles,batches],[expectedRetries,1]);
    assert.equal(result.records.length,responses.filter(c=>c===200).length);
  }
  const outage=run('10:14:02',[503,503,503],503);
  assert.equal(outage.status,'partial');
  assert.deepEqual([singles,batches,outage.records.length],[1,1,0]);
  assert.equal(run('10:15:02',[200,200,200]).status,'complete');
  scheduled={dated:true,special:true,startMins:555,endMins:960};
  assert.equal(run('15:30:00',[200]).records.length,1,'extended dated trading keeps the regular expiry cutoff');
  scheduled.endMins=840;
  assert.equal(run('14:00:00',[200]).records.length,1,'an early close also shortens the expiry');
}

// Reinstallation preserves the existing collector, removes legacy and duplicate
// jobs, and a surviving watchdog restores a lost minute worker exactly once.
{
  const trigger=name=>({getHandlerFunction:()=>name});
  const worker=trigger('scheduledCapture'), unrelated=trigger('unrelated');
  const jobs=new Set([worker,trigger('scheduledCapture'),trigger('weeklyCleanup'),unrelated]);
  const created=[];
  cloud.ScriptApp={getProjectTriggers:()=>[...jobs],deleteTrigger:t=>jobs.delete(t),
    newTrigger(handler){let interval;return {timeBased(){return this;},everyMinutes(n){interval=n;return this;},
      create(){created.push([handler,interval]);jobs.add(trigger(handler));}};}};
  cloud.ensureCaptureTriggers_(); cloud.ensureCaptureTriggers_();
  assert(jobs.has(worker) && jobs.has(unrelated));
  assert.equal(jobs.size,3);
  assert.deepEqual(created,[['scheduledWatchdog',30]]);
  jobs.delete(worker);
  values.set('SCHEDULE_MODE','intraday');
  cloud.minute_=()=>570;
  cloud.marketWindow_=()=>({closed:false,startMins:555,endMins:945});
  cloud.scheduledWatchdog(); cloud.scheduledWatchdog();
  assert(Number(values.get('WATCHDOG_AT_MS'))>0);
  assert.deepEqual(created,[['scheduledWatchdog',30],['scheduledCapture',1]]);
  assert.match(values.get('COLLECTOR_STATUS'),/stale/,'a day without any successful capture produces an alert');
}

// Alert when the independent GitHub scheduler stalls and re-arm after recovery.
{
  const state = new Map();
  const props = {getProperty:k=>state.get(k), setProperty:(k,v)=>state.set(k,v), deleteProperty:k=>state.delete(k)};
  const start = Date.parse('2027-01-04T12:37:00Z');
  let created;
  const context = vm.createContext({Date, UrlFetchApp:{fetch:url=>{
    assert.match(url, /status=completed&per_page=20/);
    return {getResponseCode:()=>200, getContentText:()=>JSON.stringify({
      workflow_runs: [{event:'workflow_run', conclusion:'success', created_at:new Date(start+3*3600000).toISOString()},
        {event:'schedule', conclusion:'cancelled', created_at:new Date(start+3*3600000).toISOString()},
        {event:'schedule', conclusion:'failure', created_at:new Date(start+3*3600000).toISOString()},
        {event:'workflow_dispatch', conclusion:'success', display_title:'Cloudflare backup', actor:{login:'manual'},
          run_attempt:1,created_at:new Date(start+3*3600000).toISOString()},
        ...(created ? [{event:'workflow_dispatch', conclusion:'success', display_title:'Cloudflare backup',
          actor:{login:'volatility-lab-scheduler[bot]'},run_attempt:1,
          created_at:new Date(created).toISOString()}] : [])]
    })};
  }}});
  vm.runInContext(source,context);
  const check = t => context.checkHostedMonitor_(props,new Date(t));
  check(start);
  assert.throws(()=>check(start+3*3600000), /no recent scheduled/);
  check(start+4*3600000);
  created = start+4*3600000;
  check(created);
  assert.equal(state.size,0);
  assert.throws(()=>check(created+4*3600000), /no recent scheduled/);
}

// A prior-year holiday response cannot verify a weekday in an unsourced new year.
{
  const calendar=vm.createContext({Date,Utilities:{formatDate:(d,z,f)=>f==='u'?'1':'2027-01-04'},
    UrlFetchApp:{fetch:()=>({getResponseCode:()=>200,getContentText:()=>JSON.stringify({status:'success',
      data:[{date:'2026-12-25',holiday_type:'TRADING_HOLIDAY',closed_exchanges:['NFO']}]})})}});
  vm.runInContext(source,calendar);
  const data=new Map();
  calendar.props_=()=>({getProperty:k=>data.get(k),setProperty:(k,v)=>data.set(k,v)});
  assert.equal(calendar.marketWindow_(new Date('2027-01-04T09:15:00+05:30')).label,'Market calendar unavailable');
  assert(!data.has('MARKET_CALENDAR'));
}

// Prior-year calendars cannot authorize a new-year capture. The dated fallback
// verifies the current NFO row, and keeps the separate 15:30 expiry cutoff.
{
  const day = '2027-01-04', ms = time => Date.parse(day+'T'+time+':00+05:30');
  const state = new Map([['MARKET_CALENDAR',JSON.stringify({year:'2026',checked:'2026-12-31',closed:[],special:{}})]]);
  const props = {getProperty:k=>state.get(k),setProperty:(k,v)=>state.set(k,v),deleteProperty:k=>state.delete(k)};
  let timing = [{exchange:'NFO', start_time:ms('09:15'), end_time:ms('15:45')}], queries=0;
  const context=vm.createContext({Date,PropertiesService:{getScriptProperties:()=>props},
    Utilities:{formatDate:(d,z,f)=>{
      const ist=new Date(d.getTime()+19800000);
      return f==='u'?'1':f==='H'?String(ist.getUTCHours()):f==='m'?String(ist.getUTCMinutes()):day;
    }},
    UrlFetchApp:{fetch:url=>{
      if (!url.endsWith('/market/timings/'+day)) return {getResponseCode:()=>503};
      queries++;
      return {getResponseCode:()=>200,getContentText:()=>JSON.stringify({status:'success',data:timing})};
    }}});
  vm.runInContext(source,context);
  const window=context.marketWindow_(new Date(ms('10:00')));
  assert.deepEqual([window.closed, window.dated, window.startMins, window.endMins],[false,true,555,945]);
  assert.equal(context.indexExpiryMillis_(day),ms('15:30'));
  context.marketWindow_(new Date(ms('11:00')));
  assert.equal(queries,1);
  state.delete('DATED_NFO_TIMING');
  timing=[{exchange:'BFO',start_time:ms('09:15'),end_time:ms('15:45')}];
  assert.equal(context.marketWindow_(new Date(ms('11:01'))).closed,true);
  assert.equal(context.marketWindow_(new Date(ms('11:02'))).closed,true);
  assert.equal(queries,2);
  state.delete('DATED_NFO_TIMING');
  timing=[{exchange:'NFO',start_time:ms('11:30'),end_time:ms('12:30')},
          {exchange:'NFO',start_time:ms('09:15'),end_time:ms('10:00')}];
  const split=context.marketWindow_(new Date(ms('11:30')));
  assert.equal(split.windows.length,2);
  assert.deepEqual([555,600,601,689,690,750,751].map(min=>context.nfoSlot_(split,min)),[0,45,-1,-1,46,106,-1]);
}

// An annual holiday calendar cannot override a verified one-window early close.
{
  const day='2026-12-24', ms=t=>Date.parse(day+'T'+t+':00+05:30');
  let now=ms('13:59'), queries=0;
  class Clock extends Date {
    constructor(...args) {super(...(args.length ? args : [now]));}
    static now() {return now;}
  }
  const state=new Map([['MARKET_CALENDAR',JSON.stringify({year:'2026',closed:[],checked:day,special:{}})],
    ['SCHEDULE_MODE','intraday'],['TRIGGER_CHECK_DAY',day]]);
  const props={getProperty:k=>state.get(k),setProperty:(k,v)=>state.set(k,v),deleteProperty:k=>state.delete(k),
    setProperties:obj=>Object.entries(obj).forEach(([k,v])=>state.set(k,v))};
  const attempts=[],lock={waitLock(){},tryLock:()=>true,releaseLock(){}};
  const ctx=vm.createContext({Date:Clock,PropertiesService:{getScriptProperties:()=>props},
    LockService:{getScriptLock:()=>lock,getUserLock:()=>lock},
    Utilities:{formatDate:(d,z,f)=>({u:'4',H:new Date(+d+19800000).getUTCHours(),m:new Date(+d+19800000).getUTCMinutes()})[f]??day},
    UrlFetchApp:{fetch:url=>{
      queries++;
      assert(url.endsWith('/market/timings/'+day));
      return {getResponseCode:()=>200,getContentText:()=>JSON.stringify({status:'success',data:[
        {exchange:'NFO',start_time:ms('09:15'),end_time:ms('14:00')}]})};
    }}});
  vm.runInContext(source,ctx);
  ctx.capture_=()=>{attempts.push(now);return {status:'complete'};};
  for(const time of ['13:59','14:00','14:01','15:45']){now=ms(time);ctx.scheduledCapture();}
  assert.equal(queries,1);
  assert.equal(ctx.marketWindow_(new Date(now)).endMins,840);
  assert.deepEqual(attempts,[ms('13:59'),ms('14:00')]);
}

// Retry an interrupted batch once inside its minute. Do not multiply successful,
// rate-limited, auth-failed or late calls.
{
  const start = Date.parse('2026-12-14T09:15:42+05:30');
  let clock = start, calls = 0, naps = 0;
  const local = vm.createContext({
    Date:class extends Date {static now(){return clock;}},
    Utilities:{sleep(ms){clock+=ms; naps++;}}
  });
  vm.runInContext(source,local);
  local.apiAll_=()=>{if (++calls === 1) throw Error('Network error'); return ['ok'];};
  assert.deepEqual(local.snapshotBatch_([],start),['ok']);
  assert.equal(calls,2);
  assert.equal(naps,1);
  for (const failure of ['Broker HTTP 401','quota exceeded','network error 429','Permission denied']) {
    calls=0;
    local.apiAll_=()=>{calls++;throw Error(failure);};
    assert.throws(()=>local.snapshotBatch_([],start));
    assert.equal(calls,1);
  }
  calls=0;
  local.apiAll_=()=>{calls++;throw Error('Network error');};
  clock=start+4000;
  assert.throws(()=>local.snapshotBatch_([],start));
  assert.equal(calls,1);
  clock=start;
  calls=0;
  assert.throws(()=>local.snapshotBatch_([],start));
  assert.equal(calls,2);
  assert.equal(local.snapshotError_(Error('Network error with sensitive details')),'Service unavailable');
}

// Prepare the catalogue at most once on an open morning, never on a holiday,
// and leave the actual minute trigger available after a failed preparation.
{
  const day='2026-12-14';
  const state = new Map([['SCHEDULE_MODE','intraday'],['TRIGGER_CHECK_DAY',day],
    ['MARKET_CALENDAR',JSON.stringify({year:'2026',checked:day,closed:[],special:{}})]]);
  const props={getProperty:k=>state.get(k),setProperty:(k,v)=>state.set(k,v)};
  let open=false, loads=0, minute=549, locked=false;
  const prep=vm.createContext({Date, console:{warn(){}}, Utilities:{formatDate:()=>1},
    LockService:{getUserLock:()=>({waitLock(){},releaseLock(){}}),
      getScriptLock:()=>({tryLock:()=>{locked=true;return true;},releaseLock:()=>{locked=false;}})}});
  vm.runInContext(source,prep);
  prep.props_=()=>props;
  prep.day_=()=>day;
  prep.minute_=()=>minute;
  prep.marketClosed_=()=>!open;
  prep.catalogue_=()=>{loads++;throw Error('timeout');};
  prep.scheduledCapture();
  assert.equal(loads,0);
  open=true;
  for (minute of [549,550,551,552]) prep.scheduledCapture();
  assert.equal(loads,1);
  assert(!locked);
  assert(!state.has('LAST_SNAPSHOT_SLOT'));
}

// Independent notification, expiry hint only, no external calls or token output.
for (const script of [source,fs.readFileSync(path.join(__dirname,'../../volatility_lab/cloud/index_pilot/Code.gs'),'utf8')]) {
  const start=Date.parse('2027-01-02T00:00:00Z'), day=86400000;
  const ctx=vm.createContext({Date,Utilities:{
    base64DecodeWebSafe:s=>Buffer.from(s,'base64url'),newBlob:bytes=>({getDataAsString:()=>bytes.toString()})}});
  vm.runInContext(script,ctx);
  const values=new Map();
  const props={getProperty:k=>values.get(k),setProperty:(k,v)=>values.set(k,v)};
  values.set('UPSTOX_TOKEN','private.'+Buffer.from(JSON.stringify({exp:(start+36*day)/1000})).toString('base64url')+'.private');
  ctx.warnBrokerRenewal_(props,start);
  assert.throws(()=>ctx.warnBrokerRenewal_(props,start+day), /renew Upstox Analytics access by 2027-02-07/);
  ctx.warnBrokerRenewal_(props,start+2*day);
  assert.throws(()=>ctx.warnBrokerRenewal_(props,start+8*day), /renew Upstox/);
  values.set('UPSTOX_TOKEN','opaque');
  ctx.warnBrokerRenewal_(props,start+16*day);
  values.set('UPSTOX_EXPIRES_ON','2027-02-01');
  assert.throws(()=>ctx.warnBrokerRenewal_(props,start+17*day), /renew Upstox Analytics access by 2027-02-01 IST/);
  values.set('UPSTOX_EXPIRES_ON','2027-02-03');
  assert.throws(()=>ctx.warnBrokerRenewal_(props,start+18*day), /renew Upstox Analytics access by 2027-02-03 IST/);
  ctx.warnBrokerRenewal_(props,start+18*day+60000);
}
