const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const {execFileSync} = require('node:child_process');
const {stage,loadSession,preserveSession,refreshPricing} = require('../../scripts/stage_backtest.cjs');
const assets = require('../../scripts/replay_assets.cjs');
const {gzipSync} = require('node:zlib');
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'vl-stage-test-'));
const destination = path.join(temp, 'site');
const archive = path.join(temp, 'baseline');
const overlay = path.join(temp, 'overlay');
const revision = '0123456789abcdef0123456789abcdef01234567';
const read = f => JSON.parse(fs.readFileSync(f));
const write = (f, data) => fs.writeFileSync(f, JSON.stringify(data));
function payload(day) {
  return {schema:1, symbol:'NIFTY', date:day, expiry:'2026-12-15', lot:65,
    rates:{opt_exch:.00035, ipft_opt:0, opt_stt:.0015, sebi:.000001, opt_stamp:.00003},
    points:[{at:day+'T09:20:00+05:30', spot:15500, atm:15500, source:'snapshot.json.gz',
      chain:[[15500,101,12,.5,300,null,100,13,-.5,300,null]]}]};
}
function publish(dir, sessions, extras={}) {
  fs.mkdirSync(path.join(dir,'replay'),{recursive:true});
  const entries = sessions.map(data => {
    const file=data.symbol+'-'+data.date+'.json';
    const bytes=Buffer.from(JSON.stringify(data));
    fs.writeFileSync(path.join(dir,'replay',file), bytes);
    return {symbol:data.symbol, date:data.date, file, sha256:crypto.createHash('sha256').update(bytes).digest('hex'),
      points:data.points.length, first:data.points[0].at, last:data.points.at(-1).at};
  });
  write(path.join(dir,'replay','manifest.json'), {schema:1,sessions:entries,...extras});
}
async function test() {
  // Shared with test_import_replay_sessions.py so imports and publication accept
  // exactly the same secondary correction, including nested alternate contracts.
  const {old:pilot,new:corrected}=read(path.join(__dirname,'../fixtures/recorded_trade_upgrade.json'));
  const checkUpgrade=(old,next)=>preserveSession(old,next,'secondary.json');
  checkUpgrade(pilot,corrected);
  const nested=contract=>({...pilot,expiry:'2026-12-17',otherExpiries:{[pilot.expiry]:contract}});
  checkUpgrade(nested(pilot),nested(corrected));
  checkUpgrade(corrected,corrected);
  for (const next of [structuredClone(pilot),structuredClone(corrected)]) {
    const legacy=structuredClone(pilot);
    const prior=legacy.points[0].quoteEvidence[100][1];
    const after=next.points[0].quoteEvidence[100][1];
    prior[1]-=133;
    after[0]=null;
    after[1]=prior[1];
    checkUpgrade(nested(legacy),nested(next));
    assert.equal(prior[0],prior[1]+133);
    for (const [i,value] of [prior[1],prior[1]-1,8,12,50,50].entries()) {
      const bad=structuredClone(next);
      bad.points[0].quoteEvidence[100][1][i]=value;
      assert.throws(()=>checkUpgrade(legacy,bad),/Recorded/);
    }
    prior[0]=prior[1];
    assert.throws(()=>checkUpgrade(legacy,next),/Recorded/);
  }
  for (const symbol of ['NIFTY','BANKNIFTY'])
    assert.throws(()=>checkUpgrade({...pilot,symbol},{...corrected,symbol}),/Recorded point/);
  const eventAt=Date.parse(pilot.points[0].at);
  for (const change of [
    p=>{delete p.chainLtp;}, p=>p.chainLtp[100][0]=14, p=>p.source='other',
    p=>p.chain[0][1]=0, p=>p.chain[0][2]=13, p=>p.spot=99,
    p=>p.quoteEvidence[100][0][0]=eventAt+1, p=>p.quoteEvidence[100][0][0]=eventAt-120001,
    p=>p.quoteEvidence[100][0][0]=null, p=>p.quoteEvidence[100][0][2]=8,
    p=>p.quoteEvidence[100][1][0]=eventAt-1, p=>p.quoteEvidence[100][1]=null,
    p=>p.chain[0][6]=9
  ]) {
    const bad=structuredClone(corrected);
    change(bad.points[0]);
    assert.throws(()=>checkUpgrade(nested(pilot),nested(bad)),/Recorded point/);
  }
  const dated=structuredClone(pilot);
  dated.points[0].quoteEvidence[100][0][0]=eventAt;
  assert.throws(()=>checkUpgrade(dated,corrected),/Recorded point/);
  const secondChange=structuredClone(corrected);
  secondChange.points[0].chain[0][1]=12;
  assert.throws(()=>checkUpgrade(corrected,secondChange),/Recorded point/);
  publish(archive,[pilot]);
  const upgradeDir=path.join(temp,'upgrade');
  publish(upgradeDir,[corrected]);
  for(const name of ['backtest-replay.js','ledger.json','research-v1-replay.csv']) fs.writeFileSync(path.join(archive,name),'baseline');
  write(path.join(archive,'historical-prices.json'),{});
  stage(archive,upgradeDir,destination,revision);
  assert.deepEqual(read(path.join(destination,'replay','SENSEX-2026-12-04.json')),corrected);
  const original=payload('2026-12-01');
  original.otherExpiries={'2026-12-22':{...payload(original.date),expiry:'2026-12-22'}};
  const unpriced={...payload(original.date),expiry:'2026-12-29'};
  unpriced.points[0].chain[0][1]=null;
  unpriced.points[0].chain[0][6]=0;
  original.otherExpiries[unpriced.expiry]=unpriced;
  original.otherExpiries['2026-12-22'].points[0].chain[0][1]=null; // A recorded put alone qualifies.
  publish(archive,[original],{geometry:{NIFTY:{S2:[]}}});
  write(path.join(archive,'historical-prices.json'),{NIFTY:{[original.date]:{marks:{'09:25':[15500,101,99]},indexClose:15501}}});
  stage(archive,overlay,destination);
  const manifest=()=>read(path.join(destination,'replay','manifest.json'));
  const pricing=path.join(temp,'receipts.json');
  const prior={checked_at:'2020-03-19T01:00:00Z',sha256:'f'.repeat(64),source:'https://www.rbi.org.in/',
    yield_percent:5,model_rate:Math.log1p(.05*91/365)*365/91};
  write(pricing,[{rate:prior}]);
  refreshPricing(destination,pricing);
  refreshPricing(destination,pricing);
  assert.deepEqual(manifest().pricingReceipts,read(pricing));
  assert.deepEqual(read(pricing).filter(b=>b.rate?.checked_at===prior.checked_at).map(b=>b.rate),[prior]);
  write(pricing,[{rate:{...prior,yield_percent:6}}]);
  assert.throws(()=>refreshPricing(destination,pricing),/Conflicting pricing receipts/);
  assert.deepEqual(manifest().sessions[0].expiries,['2026-12-15','2026-12-22']);
  assert.equal(manifest().archiveRevision,undefined);
  publish(overlay,[payload('2026-12-02')]);
  stage(archive,overlay,destination,revision);
  assert(manifest().sessions.every(item=>item.storage===undefined));
  assert.equal(manifest().archiveRevision,revision);

  const extra = structuredClone(original);
  const event=Date.parse(extra.points[0].at);
  extra.points[0].quoteEvidence={15500:[[event-1000,event,100,102,65,65],null]};
  extra.points.push({...extra.points[0],at:original.date+'T09:21:00+05:30'});
  extra.otherExpiries['2026-12-22'].points.push({...extra.points[1]});
  const older = payload('2026-12-02'), latest = payload('2026-12-03');
  const otherIndex = {...payload(older.date),symbol:'SENSEX'};
  publish(overlay,[latest,extra,older,otherIndex],{geometry:{NIFTY:{}}});
  write(path.join(overlay,'historical-prices.json'),{NIFTY:{[original.date]:{marks:{},atmIv:12},[latest.date]:{marks:{},indexClose:15499}}});
  fs.writeFileSync(path.join(overlay,'backtest-replay.js'),'data branch content');
  const stats=stage(archive,overlay,destination,revision);
  assert.equal(stats.sessions,4);
  const m=manifest();
  assert.equal(m.archiveRevision,revision);
  assert.deepEqual(read(path.join(destination,'replay',m.sessions[0].file)).points[0].quoteEvidence,
    extra.points[0].quoteEvidence);
  assert.deepEqual(m.geometry,{NIFTY:{S2:[]}});
  assert.deepEqual(m.sessions.map(s=>[s.symbol,s.date,s.storage]),[
    ['NIFTY',original.date,undefined],['NIFTY',older.date,'archive'],['SENSEX',older.date,undefined],['NIFTY',latest.date,undefined]]);
  const history=read(path.join(destination,'historical-prices.json'));
  assert.deepEqual(history.NIFTY[original.date],{marks:{'09:25':[15500,101,99]},indexClose:15501,atmIv:12});
  assert.equal(history.NIFTY[latest.date].indexClose,15499);
  assert.equal(fs.readFileSync(path.join(destination,'backtest-replay.js'),'utf8'),'baseline');
  const app=vm.createContext({crypto:crypto.webcrypto,TextDecoder,URLSearchParams,Blob,Response,atob,DecompressionStream});
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/backtest-workspace.js'),'utf8'),app);
  const cold=m.sessions[1];
  assert(!fs.existsSync(path.join(destination,'replay',cold.file)));
  for(const item of m.sessions) {
    const remote=item.storage==='archive';
    const location=(remote?'https://raw.githubusercontent.com/pankagsaini/volatility-lab/'+revision+'/':'')+'replay/'+item.file;
    const data=await app.readRecordedSession(item,revision,async url=>{
      assert.equal(url,location);
      const bytes=fs.readFileSync(path.join(remote?overlay:destination,'replay',item.file));
      return new Response(bytes);
    });
    assert.equal(data.date,item.date);
  }
  await assert.rejects(app.readRecordedSession(cold,'master',()=>assert.fail()),/Invalid archived session location/);
  await assert.rejects(app.readRecordedSession(cold,revision,()=>new Response('different prices')),/archive changed/);
  const released = {...cold,storage:'release'};
  const releasedBytes = fs.readFileSync(path.join(overlay,'replay',cold.file));
  const compressed = gzipSync(releasedBytes).toString('base64');
  const fromRelease = await app.readRecordedSession(released,revision,(url,follow)=>{
    assert.equal(follow,true);
    assert.equal(new URL(url).searchParams.get('sha256'),cold.sha256);
    return new Response(compressed);
  },'https://collector.example/exec');
  assert.equal(fromRelease.date,cold.date);
  await assert.rejects(app.readRecordedSession({...released,sha256:'0'.repeat(64)},revision,
    ()=>new Response(compressed),'https://collector.example/exec'),/archive changed/);
  // Compress only the final validated payload. Preserve original digest and source files.
  const fat=structuredClone(extra);
  fat.notes='A'.repeat(70000);
  publish(overlay,[fat,older,latest]);
  const packed=stage(archive,overlay,destination,revision);
  assert.equal(packed.compressed,1);
  assert.equal(manifest().pagesReplayBytes,packed.bytes);
  assert(packed.originalBytes-packed.bytes>60000);
  const local=manifest().sessions.find(row=>row.date===original.date);
  assert.equal(local.storage,'gzip');
  const file=path.join(destination,'replay',local.file);
  const raw=fs.readFileSync(path.join(overlay,'replay',local.file));
  const gz=fs.readFileSync(file+'.gz');
  assert(!fs.existsSync(file));
  assert.equal(crypto.createHash('sha256').update(raw).digest('hex'),local.sha256);
  for(const body of [gz,raw]) {
    const decoded=await app.readRecordedSession(local,revision,url=>{
      assert.equal(url,'replay/'+local.file+'.gz');
      return new Response(body);
    });
    assert.equal(decoded.notes,fat.notes);
  }
  await assert.rejects(app.readRecordedSession(local,revision,
    ()=>new Response(gzipSync(Buffer.from('{}')))),/archive changed/);
  await assert.rejects(app.readRecordedSession(local,revision,()=>new Response(gz.subarray(0,12))));
  publish(overlay,[latest,extra,older,otherIndex],{geometry:{NIFTY:{}}});
  const again=stage(archive,overlay,destination,revision);
  assert.deepEqual(again,stats);
  assert.deepEqual(manifest(),m);
  const future=structuredClone(extra);
  future.points[0].quoteEvidence[15500][0][0]=event+1;
  publish(overlay,[future,older,latest]);
  assert.throws(()=>stage(archive,overlay,destination,revision),/Invalid trade event/);
  assert.deepEqual(manifest(),m);
  const bad=structuredClone(extra);
  bad.otherExpiries['2026-12-22'].points[0].spot++;
  publish(overlay,[bad,older,latest]);
  assert.throws(()=>stage(archive,overlay,destination,revision),/Recorded point removed or changed/);
  assert.deepEqual(manifest(),m);
  publish(overlay,[extra,older,latest]);
  write(path.join(overlay,'historical-prices.json'),{NIFTY:{[original.date]:{marks:{},indexClose:15502}}});
  assert.throws(()=>stage(archive,overlay,destination,revision),/Historical prices changed/);
  fs.appendFileSync(path.join(overlay,'replay',cold.file),' ');
  assert.throws(()=>stage(archive,overlay,destination,revision),/Replay checksum mismatch/);
  assert.deepEqual(manifest(),m);

  const sparse=path.join(temp,'sparse');
  publish(sparse,[older, latest]);
  const git=(args, options={})=>execFileSync('git',['-C',sparse,...args],{encoding:'utf8',...options});
  git(['init','--quiet']);
  git(['config','core.autocrlf','false']);
  git(['config','user.name','Replay Test']);
  git(['config','user.email','replay@example.invalid']);
  git(['add','.']);
  git(['commit','-qm','Initial replay data']);
  const patterns=['/replay/manifest.json','/replay/verified-index.json'].join('\n')+'\n';
  const prune=()=>git(['sparse-checkout','set','--no-cone','--stdin'],{input:patterns});
  prune();
  {
    const stored = new Map();
    const mockSave = (row,bytes) => stored.set(row.sha256,bytes);
    const originalGet = assets.getAsset;
    assets.getAsset = row => stored.get(row.sha256);
    try {
      const paths = path.join(temp,'release-store');
      publish(paths,[older,latest]);
      const gitHere = args => execFileSync('git',['-C',paths,...args]);
      gitHere(['init','--quiet']);
      gitHere(['add','.']);
      gitHere(['-c','user.email=fixture@example.invalid','-c','user.name=Fixture','commit','-qm','Existing replays']);
      const validator = {validate:loadSession,preserve:preserveSession,baseline:new Set()};
      const empty = path.join(temp,'empty-release-store');
      publish(empty,[]);
      const initial = args => execFileSync('git',['-C',empty,...args]);
      initial(['init','--quiet']);
      initial(['add','.']);
      initial(['-c','user.email=fixture@example.invalid','-c','user.name=Fixture','commit','-qm','Empty replay archive']);
      assets.externalize(empty,validator,()=>assert.fail('Empty archives have nothing to upload'));
      publish(empty,[older]);
      assert.throws(()=>assets.externalize(empty,validator,()=>{throw Error('Upload unavailable');}),/Upload unavailable/);
      const pending = read(path.join(empty,'replay','manifest.json')).sessions[0];
      assert.equal(pending.releaseAsset,undefined);
      assert.equal(read(path.join(empty,'replay',pending.file)).symbol,pending.symbol);
      assets.externalize(empty,validator,()=>{});
      assert.equal(fs.readFileSync(path.join(empty,'replay',pending.file),'utf8'),assets.pointer(pending));
      assets.externalize(paths,validator,mockSave);
      const first = read(path.join(paths,'replay','manifest.json')).sessions.find(row=>row.releaseAsset);
      assert.equal(fs.readFileSync(path.join(paths,'replay',first.file),'utf8'),assets.pointer(first));
      assert.equal(stored.size,1);
      gitHere(['add','.']);
      gitHere(['-c','user.email=fixture@example.invalid','-c','user.name=Fixture','commit','-qm','Store one digest pointer']);
      stage(archive,paths,destination,undefined,true);
      assert.equal(manifest().sessions.find(row=>row.file===first.file).storage,'release');
      assert.equal(crypto.createHash('sha256').update(stored.get(first.sha256)).digest('hex'),first.sha256);
      const changed = structuredClone(latest);
      changed.points[0].chain[0][1] += 50;
      const oldIndex = read(path.join(paths,'replay','manifest.json'));
      const revisedBytes = Buffer.from(JSON.stringify(changed));
      const revised = oldIndex.sessions.find(row=>row.date===changed.date);
      revised.sha256 = crypto.createHash('sha256').update(revisedBytes).digest('hex');
      fs.writeFileSync(path.join(paths,'replay',revised.file),revisedBytes);
      write(path.join(paths,'replay','manifest.json'),oldIndex);
      assert.throws(()=>assets.externalize(paths,validator,()=>assert.fail('unverified upload')), /point removed or changed/);
    } finally { assets.getAsset = originalGet; }
  }
  stage(archive,sparse,destination,undefined,true);
  git(['add','replay/verified-index.json']);
  git(['commit','-qm','Verify initial replay data']);
  prune();
  const oldFile=path.join(sparse,'replay',cold.file);
  assert(!fs.existsSync(oldFile));
  stage(archive,sparse,destination);
  assert(!fs.existsSync(oldFile),'Cold verified replay must stay outside the checkout');
  const archived=manifest().sessions.find(s=>s.file===cold.file);
  assert.deepEqual([archived.storage,archived.sha256,archived.expiries],['archive',cold.sha256,[older.expiry]]);
  assert.equal(manifest().archiveRevision,git(['rev-parse','HEAD']).trim());
  // The writer can add a new session without deleting prior paths outside the sparse checkout.
  git(['sparse-checkout','add','--stdin'],{input:'/replay/NIFTY-2026-12-04.json\n'});
  const manifestPath=path.join(sparse,'replay','manifest.json');
  const next = payload('2026-12-04');
  const appended = read(manifestPath);
  const filename = 'NIFTY-2026-12-04.json';
  const encoded = Buffer.from(JSON.stringify(next));
  fs.writeFileSync(path.join(sparse,'replay',filename),encoded);
  appended.sessions.push({symbol:next.symbol, date:next.date, file:filename, points:1,
    first:next.points[0].at, last:next.points[0].at, sha256:crypto.createHash('sha256').update(encoded).digest('hex')});
  write(manifestPath,appended);
  git(['add','--','replay']);
  git(['commit','-qm','Append a trading day']);
  stage(archive,sparse,destination,undefined,true);
  assert(!fs.existsSync(oldFile));
  assert.equal(manifest().sessions.find(s=>s.date===latest.date).storage,'archive');
  git(['add','--','replay/verified-index.json']);
  git(['commit','-qm','Record the appended day']);
  assert(git(['ls-tree','-r','--name-only','HEAD']).includes('replay/'+cold.file));
  prune();
  const damaged=read(manifestPath);
  damaged.sessions.find(s=>s.file===cold.file).points++;
  write(manifestPath,damaged);
  git(['commit','-qam','Change a historical manifest row']);
  assert.throws(()=>stage(archive,sparse,destination),/Replay metadata mismatch/);
  assert(fs.existsSync(oldFile),'Changed metadata requires verification against the session');
  console.log('Archive staging passed: baseline and alternate expiries preserved, history merged, newest prices local, older prices verified by revision and digest.');
}
test().finally(()=>fs.rmSync(temp,{recursive:true,force:true})).catch(err=>{console.error(err);process.exitCode=1;});
