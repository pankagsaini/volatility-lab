const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const {stage} = require('../../scripts/stage_backtest.cjs');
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
  const original=payload('2026-12-01');
  original.otherExpiries={'2026-12-22':{...payload(original.date),expiry:'2026-12-22'}};
  const unpriced={...payload(original.date),expiry:'2026-12-29'};
  unpriced.points[0].chain[0][1]=null;
  unpriced.points[0].chain[0][6]=0;
  original.otherExpiries[unpriced.expiry]=unpriced;
  original.otherExpiries['2026-12-22'].points[0].chain[0][1]=null; // A recorded put alone qualifies.
  publish(archive,[original],{geometry:{NIFTY:{S2:[]}}});
  for(const name of ['backtest-replay.js','ledger.json','research-v1-replay.csv']) fs.writeFileSync(path.join(archive,name),'baseline');
  write(path.join(archive,'historical-prices.json'),{NIFTY:{[original.date]:{marks:{'09:25':[15500,101,99]},indexClose:15501}}});
  stage(archive,overlay,destination);
  const manifest=()=>read(path.join(destination,'replay','manifest.json'));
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
  const app=vm.createContext({crypto:crypto.webcrypto,TextDecoder});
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
  console.log('Archive staging passed: baseline and alternate expiries preserved, history merged, newest prices local, older prices verified by revision and digest.');
}
test().finally(()=>fs.rmSync(temp,{recursive:true,force:true})).catch(err=>{console.error(err);process.exitCode=1;});
