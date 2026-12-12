const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const crypto=require('node:crypto'),{zipSync,unzipSync}=require('fflate');
const os=require('node:os'), {gunzipSync}=require('node:zlib');
const {File}=require('node:buffer');
const dir=path.resolve(__dirname,'../../docs/scripts');
const ctx=vm.createContext({TextDecoder,Uint8Array,crypto:crypto.webcrypto,fflate:{unzipSync},importScripts(){},onmessage:null});
for (const name of ['trading-sessions.js','rolling-replay.js','rolling-worker.js']) vm.runInContext(fs.readFileSync(path.join(dir,name),'utf8'),ctx);
const engine=vm.runInContext('RollingReplay',ctx);
const c={symbol:'NIFTY',cycle:'WEEK',distance:0,loss:null,slip:.25,from:'2026-11-18',to:'2026-11-18',
  start:'09:25',exit:'09:30',hvMin:null,hvMax:null,spreadMin:null,spreadMax:null};
const review=vm.runInContext(fs.readFileSync(path.join(dir,'rolling-workspace.js'),'utf8')
  .split('function initRollingWorkspace()')[0]+';rollingReview',ctx);
{
  const closed=(day,hv,spread,net)=>({day,hv,spread,net,slippage:1,status:'Closed'});
  const source=[closed('2026-11-16',15,2,10),closed('2026-11-17',14,-1,-15),closed('2026-11-18',15,0,1)];
  const comparison=review(source,{...c,spreadMin:0},false);
  assert.equal(comparison.baseline.net,-4);
  assert.equal(comparison.baseline.drawdown,15);
  assert.equal(comparison.selected.net,11);
  assert.equal(comparison.selected.drawdown,0);
  assert.equal(comparison.selected.slippage,2);
  assert.equal(comparison.selected.worst.day,'2026-11-18');
  assert.equal(comparison.rows[1].net,undefined,'A skipped trade is never a fill');
  assert.equal(comparison.rows[1].status,'Filtered');
  assert.equal(source[1].status,'Closed');
  const missing=review([closed('2026-11-19',15,null,1)],{...c,spreadMax:0},false);
  assert.equal(missing.selected.incomplete,true);
  assert.equal(missing.baseline.net,1);
  assert.equal(missing.selected.drawdown,null);
  const noExit={day:'2026-11-19',status:'Unresolved',hv:22,spread:5,reason:'No exit'};
  const filtered=review([...source,noExit],{...c,hvMax:20},false);
  assert.equal(filtered.baseline.incomplete,true);
  assert.equal(filtered.selected.incomplete,false);
  const special=review([{day:'2026-11-08',status:'Incomplete'},...source],c,false);
  assert.equal(special.selected.outside,1);
  assert.equal(special.selected.missing,0);
  const open=review([{day:'2026-11-08',status:'Unresolved'}],c,false);
  assert.equal(open.selected.missing,1);
  assert.equal(review(source,c,true).selected.drawdown,null);
  assert.equal(review(source,c,false).baseline,null);
}
const bars=new Map();
for (let t=565;t<=570;t++) {
  const quotes=new Map();
  for (const side of ['CE','PE']) {
    quotes.set('100'+side,{close:t===565?99:t===566?10:t===570?(side==='CE'?13:15):15,iv:20});
    quotes.set((side==='CE'?150:50)+side,{close:t===568?(side==='CE'?3:4):t===570?(side==='CE'?7:6):22,iv:21});
  }
  bars.set(t,{spot:t<567?100:150,quotes});
}
const row=engine.trade(c.from,bars,15,c);
assert.equal(row.status,'Closed');assert.equal(row.legs.length,2);
assert.equal(row.legs[0].at,'09:26');assert.equal(row.net,-9);assert.equal(row.credit,20);assert.equal(row.spread,5);
assert.equal(row.slippage,1);
assert.throws(()=>engine.validate({...c,loss:25,width:2}),/Automatic adjustments/);
assert.equal(row.risk.shortCallPerUnit,100);
assert.equal(row.risk.shortPutPerUnit,100);
const noSpot=new Map(bars);
noSpot.set(566,{...bars.get(566),spot:null});
assert.equal(engine.trade(c.from,noSpot,15,c).risk.shortCallPerUnit,null);
assert.equal(engine.trade(c.from,bars,15,{...c,loss:null}).net,-9);
assert.equal(engine.trade(c.from,bars,15,{...c,spreadMin:5.1}).status,'Filtered');
assert.equal(engine.trade(c.from,bars,null,{...c,hvMax:20}).status,'Incomplete');
assert.equal(engine.trade(c.from,bars,15,{...c,distance:1,loss:null}).legs[0].strike,50);
const early=engine.trade(c.from,bars,15,{...c,exit:'09:28'});
assert.equal(early.legs.length,2);
bars.get(568).quotes.delete('150CE');
bars.delete(567);
assert.equal(engine.trade(c.from,bars,15,c).status,'Closed','Intervening bars are irrelevant to a fixed exit');
const missingPut=new Map(bars);
missingPut.set(570,{...bars.get(570),quotes:new Map(bars.get(570).quotes)});
missingPut.get(570).quotes.delete('100PE');
const oneExit=engine.trade(c.from,missingPut,15,c);
assert.equal(oneExit.status,'Unresolved');
assert.equal(oneExit.net,undefined);
assert.equal(oneExit.credit,20);
assert.equal(oneExit.legs[0].exit,undefined);
assert.equal(oneExit.legs[1].exit,13,'CSV retains the original call even if its paired put is missing');
assert.match(oneExit.reason,/Missing 100PE at 09:30/);
missingPut.get(570).quotes.delete('100CE');
assert.match(engine.trade(c.from,missingPut,15,c).reason,/100PE and 100CE/);
bars.get(570).quotes.delete('100CE');
assert.equal(engine.trade(c.from,bars,15,c).status,'Unresolved');
assert.throws(()=>engine.validate({...c,distance:11}));
const past=new Map(Array.from({length:31},(_,i)=>[i+1,100+i]));
const hv=engine.hv30(32,past,{previous:day=>day-1});
past.set(32,10000);assert.equal(engine.hv30(32,past,{previous:day=>day-1}),hv);
past.delete(12);assert.equal(engine.hv30(32,past,{previous:day=>day-1}),null);

function fixture({badHash=false,conflict=false,spotGap=false}={}) {
  const day='2026-11-18',end='2026-11-19',name='NIFTY_'+day+'_'+end+'.zip', members={}, manifest={sha256:{},plan_hash:'a'.repeat(64)};
  function add(k,endpoint,request,response) {
    const bytes=Buffer.from(JSON.stringify({provider:'Dhan',endpoint,request,response}));
    members[k+'.json']=bytes;manifest.sha256[k]=crypto.createHash('sha256').update(bytes).digest('hex');
  }
  const stamp=clock=>Date.parse(day+'T'+clock+':00+05:30')/1000;
  const ts=['09:24','09:25','09:29'].map(stamp);
  add('spot','charts/intraday',{securityId:'13',exchangeSegment:'IDX_I',instrument:'INDEX',interval:'1',
    fromDate:day+' 00:00:00',toDate:day+' 23:59:59'},{timestamp:spotGap?ts.slice(0,1):ts,close:spotGap?[100]:[100,100,150]});
  for(const cycle of ['WEEK','MONTH']) for(let o=-10;o<=10;o++) for(const kind of ['CALL','PUT']) {
    const strike='ATM'+(o>0?'+'+o:o<0?o:''),side=kind==='CALL'?'ce':'pe';
    const tsHere=o===0?ts:o===-1||conflict&&o===1?[ts[2]]:[];
    const d={timestamp:tsHere,strike:tsHere.map((_,i)=>o===0&&i===2?150:100),iv:tsHere.map(()=>20),
      volume:tsHere.map(()=>1),low:tsHere.map(()=>1), high:tsHere.map(()=>110),
      close:tsHere.map((_,i)=>o===0?(i===0?99:10):o===1?2:cycle==='WEEK'?13:12)};
    add(cycle+'_1_'+strike+'_'+kind,'charts/rollingoption',{securityId:13,exchangeSegment:'NSE_FNO',instrument:'OPTIDX',
      interval:'1',fromDate:day,toDate:end,expiryFlag:cycle,expiryCode:1,drvOptionType:kind,strike},{data:{[side]:d}});
  }
  if (badHash) manifest.sha256.WEEK_1_ATM_CALL='0'.repeat(64);
  members['manifest.json']=Buffer.from(JSON.stringify(manifest));
  return new File([zipSync(members)],name);
}
// The real converter and Apps Script gateway share only their Drive and Utilities adapters with this fixture.
async function driveFixture(file=fixture()) {
  const {build}=require('../../scripts/build_rolling_drive_pack.cjs');
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),'vl-rolling-'));
  let packs, range;
  try {
    const source=path.join(temp,file.name);
    fs.writeFileSync(source,Buffer.from(await file.arrayBuffer()));
    range=await build(source,temp);
    packs=Object.fromEntries(range.cycles.map(cycle=>[cycle,fs.readFileSync(path.join(temp,cycle+'.zip'))]));
  } finally { fs.rmSync(temp,{recursive:true,force:true}); }
  const revision=crypto.createHash('md5').update(new Uint8Array(await file.arrayBuffer())).digest('hex');
  const cycles=Object.fromEntries(range.cycles.map(cycle=>[cycle,{id:cycle,sha256:crypto.createHash('sha256').update(packs[cycle]).digest('hex')}]));
  const record={name:file.name,symbol:'NIFTY',revision,sourceSha:'a'.repeat(64),cycles,first:range.first,last:range.last};
  const catalog={schema:1,windows:{[file.name]:record},closes:{NIFTY:{'2026-11-17':25000}},
    closeSources:{NIFTY:['c'.repeat(64),'d'.repeat(32)]}};
  function blob(bytes,name) {return {getBytes:()=>bytes,getName:()=>name,setContentType(){return this;},
    getDataAsString:()=>Buffer.from(bytes).toString('utf8')};}
  function iterator(item) {let available=true;return {hasNext:()=>available,next:()=>{available=false;return item;}};}
  const folder={getFilesByName:name=>{assert.equal(name,'catalog.json');return iterator({
    getBlob:()=>blob(Buffer.from(JSON.stringify(catalog)),name)
  });}};
  const drive={
    getFolderById:()=>({getFoldersByName:()=>iterator(folder)}),
    getFileById:id=>({getBlob:()=>blob(packs[id],id)})
  };
  const utilities={
    Charset:{UTF_8:'UTF-8'},DigestAlgorithm:{SHA_256:'sha256'},
    computeDigest:(algorithm,bytes)=>Array.from(crypto.createHash(algorithm).update(bytes).digest()),
    unzip:item=>Object.entries(unzipSync(item.getBytes())).map(([name,bytes])=>blob(bytes,name)),
    ungzip:item=>blob(gunzipSync(item.getBytes()),item.getName())
  };
  const gas=vm.createContext({DriveApp:drive,Utilities:utilities});
  for (const filename of ['trading-sessions.js','rolling-replay.js','../../volatility_lab/cloud/rolling_backtest/Gateway.gs'])
    vm.runInContext(fs.readFileSync(path.resolve(dir,filename),'utf8'),gas);
  return {file,packs,catalog,revision,bars:gas.rollingBars_,reader:vm.runInContext('RollingReplay',gas),
    calendar:vm.runInContext('TradingSessions',gas),reply:params=>JSON.parse(JSON.stringify(gas.rollingReply_(params)))};
}
async function verify() {
  const options={...c,loss:null,slip:0};
  const [r]=await ctx.run([fixture()],options,()=>{});
  assert.equal(r.net,-6,'Original strike recovered from another selector after ATM moved');
  const [gap]=await ctx.run([fixture({spotGap:true})],options,()=>{});
  assert.equal(gap.net,-6,'The spot mark is only needed for selecting strikes at the signal');
  const [missing]=await ctx.run([fixture({conflict:true})],options,()=>{});
  assert.equal(missing.status,'Unresolved');
  await assert.rejects(ctx.run([fixture({badHash:true})],options,()=>{}),/Checksum/);
  await assert.rejects(ctx.run([fixture(),fixture()],options,()=>{}),/Overlapping/);
  await assert.rejects(ctx.run([fixture()],{...options,loss:5},()=>{}),/Automatic adjustments/);
  const chunks=unzipSync(new Uint8Array(await fixture().arrayBuffer())),spot=JSON.parse(Buffer.from(chunks['spot.json']));
  spot.response={timestamp:[Date.parse(c.from+'T15:29:00+05:30')/1000],close:[130]};
  const raw=Buffer.from(JSON.stringify(spot)), hash=crypto.createHash('sha256').update(raw).digest('hex');
  const spotFile=new File([zipSync({'spot.json':raw,'manifest.json':Buffer.from(JSON.stringify({index_schema:2,raw_sha256:hash}))})],c.from+'_2026-11-19.zip');
  const daily=new Map();await ctx.readSpotChunk(spotFile,'NIFTY',daily);
  assert.equal(daily.get(c.from),130);
  await assert.rejects(ctx.readSpotChunk(spotFile,'BANKNIFTY',daily),/Unexpected underlying/);
  const drive=await driveFixture();
  let decodes=0;
  const counted={map(fn){decodes++;return [['100CE',11,13]].map(fn);}};
  const loaded=drive.bars([[565,100,counted],[566,100,counted]]);
  assert.equal(decodes,0);
  assert.equal(loaded.get(565).quotes.get('100CE').close,11);
  assert.equal(loaded.get(565).quotes.get('100CE').iv,13);
  assert.equal(loaded.get(567),undefined);
  assert.equal(decodes,1);
  assert.throws(()=>drive.bars([[565,100,[]],[565,101,[]]]),/Duplicate replay minute/);
  const summary=drive.reply({action:'catalog'});
  assert.equal(summary.schema,2);
  assert.equal(summary.calculation,engine.version);
  assert.match(summary.generation,/^[a-f0-9]{64}$/);
  const calendar=ctx.rollingCalendarSnapshot(summary.calendar);
  assert.equal(calendar.session('2026-11-08').startMins,860);
  assert.equal(calendar.session('2026-11-10'),null);
  assert.equal(calendar.sourced('2026-11-10'),true);
  assert.equal(calendar.sourced('2021-11-10'),false);
  assert.throws(()=>ctx.rollingCalendarSnapshot({'2026-11-18':[930,555]}),/calendar/);
  assert.deepEqual(summary.windows,[{name:drive.file.name,revision:drive.revision,cycles:['WEEK','MONTH'],first:c.from,last:c.to}]);
  for (const [cycle,net] of [['WEEK',-6],['MONTH',-4]]) {
    const config={...options,cycle};
    const expected=await ctx.run([drive.file],config,()=>{});
    const params={action:'replay',window:drive.file.name,revision:drive.revision,generation:summary.generation,config:JSON.stringify(config)};
    const answer=drive.reply(params);
    assert.equal(answer.generation,summary.generation);
    assert.equal(answer.calculation,engine.version);
    assert.deepEqual(answer.rows,JSON.parse(JSON.stringify(expected)));
    assert.equal(answer.rows[0].net,net);
    assert.throws(()=>drive.reply({...params,revision:'f'.repeat(32)}),/archive changed/);
  }
  const repeated=await driveFixture(drive.file);
  assert.deepEqual(repeated.packs,drive.packs,'An unchanged source must keep its content-addressed pack names on retry');
  assert.equal(repeated.reply({action:'catalog'}).generation,summary.generation);
  const params={action:'replay',window:drive.file.name,revision:drive.revision,config:JSON.stringify(options)};
  assert.throws(()=>drive.reply(params),/archive changed/,'Older clients must not bypass the generation check');
  const oldRequest={...params,generation:summary.generation};
  const changed=()=>{
    const after=repeated.reply({action:'catalog'});
    assert.notEqual(after.generation,summary.generation);
    assert.throws(()=>repeated.reply(oldRequest),/archive changed/);
    return after;
  };
  const inputs=repeated.catalog, receipt=inputs.closeSources.NIFTY;
  delete inputs.closeSources.NIFTY;
  assert.deepEqual(changed().windows,[],'Missing close verification revokes coverage');
  inputs.closeSources.NIFTY=['e'.repeat(64),receipt[1]];
  changed();
  inputs.closeSources.NIFTY=receipt;
  const ref=inputs.windows[drive.file.name].cycles.WEEK, prior=ref.sha256;
  ref.sha256='f'.repeat(64);changed();ref.sha256=prior;
  repeated.reader.version='future-version';changed();repeated.reader.version=engine.version;
  assert.equal(repeated.reply({action:'catalog'}).generation,summary.generation);
  let next=c.from;
  for(let j=0;j<31;j++) {
    next=repeated.calendar.previous(next);
    inputs.closes.NIFTY[next]=25000+j*5;
  }
  const original={...params,generation:changed().generation};
  const first=repeated.reply(original).rows[0];
  inputs.closes.NIFTY['2026-11-17']=27000;
  assert.throws(()=>repeated.reply(original),/archive changed/,'A corrected close must invalidate an in-flight run');
  const corrected={...params,generation:changed().generation};
  const second=repeated.reply(corrected).rows[0];
  assert(first.spread>0 && second.spread<0);
  repeated.calendar.apply({year:2026,closed:['2026-11-17']});
  assert.throws(()=>repeated.reply(corrected),/archive changed/,'A calendar change must invalidate an in-flight run');
  const damaged=drive.packs.WEEK;
  damaged[0]^=1;
  assert.throws(()=>drive.reply(oldRequest),/checksum/i);
  console.log('Rolling replay and private ZIP regressions passed.');
}
if (require.main===module) verify().catch(err=>{console.error(err);process.exitCode=1;});
module.exports={fixture,driveFixture,verify};
