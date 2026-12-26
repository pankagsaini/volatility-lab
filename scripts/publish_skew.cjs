// Read immutable Drive exports. The reader never gets a repository write token.
// The separate writer accepts only the bounded, revalidated public schema.
'use strict';
const fs=require('node:fs'), path=require('node:path'), vm=require('node:vm');
const {createHash}=require('node:crypto'), {execFileSync}=require('node:child_process');
const {gzipSync,gunzipSync}=require('node:zlib');
const {TradingSessions,ExpiryChain,DeskSurface}=vm.runInNewContext(
  ['trading-sessions','expiry-chain','desk-surface'].map(name=>fs.readFileSync(
    path.join(__dirname,'../docs/scripts',name+'.js'),'utf8')).join('\n')+
  '\n;({TradingSessions,ExpiryChain,DeskSurface})');
const minute=60000, symbols=['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'];
const repo='pankagsaini/volatility-lab', ref='refs/heads/skew-minute-data';
const ist=t=>new Date(t+19800000).toISOString(), sha=x=>createHash('sha256').update(x).digest('hex');
const check=(ok,what='validation')=>{if(!ok)throw Error(what)};
const git=(args,input)=>execFileSync('git',args,{input,encoding:'utf8',maxBuffer:2000000,stdio:['pipe','pipe','pipe']}).trim();
function session(now) {
  const day=ist(now).slice(0,10), h=TradingSessions.session(day);
  if(!h)return null;
  const zero=Date.parse(day+'T00:00:00+05:30');
  return {day,open:zero+h.startMins*minute,end:zero+h.endMins*minute,now};
}

function summarize(grid,expiry,symbol,at,reference,counts) {
  check(Array.isArray(grid)&&grid.length>0&&grid.length<=4000);
  const day=ist(at).slice(0,10);
  check(ExpiryChain.activeIds(day,reference),'option directory');
  counts ??= ExpiryChain.legCounts(grid);
  const spot=grid[0].underlying_spot_price;
  check(Number.isFinite(spot)&&spot>0);
  const keys=new Set(), strikes=new Set();
  const chain=grid.map(row=>{
    const k=row.strike_price;
    check(row.expiry===expiry&&row.underlying_key===ExpiryChain.keys[symbol]&&
      row.underlying_spot_price===spot&&Number.isFinite(k)&&k>0&&!strikes.has(k));
    strikes.add(k);
    for(const id of [row.call_options?.instrument_key,row.put_options?.instrument_key])if(id){
      check(typeof id==='string'&&!keys.has(id)); keys.add(id);
    }
    const c=ExpiryChain.checkedLeg(row,'CE',symbol,expiry,day,counts,reference);
    const p=ExpiryChain.checkedLeg(row,'PE',symbol,expiry,day,counts,reference);
    return {k,cKey:c?.instrument_key,pKey:p?.instrument_key,uCallIv:c?.option_greeks?.iv,
      uPutIv:p?.option_greeks?.iv,uCallDelta:c?.option_greeks?.delta,uPutDelta:p?.option_greeks?.delta};
  }).sort((a,b)=>a.k-b.k);
  const atm=chain[ExpiryChain.atmIndex(chain.map(n=>n.k),spot,symbol,expiry,day,reference)]?.k;
  if (!atm) return null;
  const listedStrikes=ExpiryChain.listedStrikes(symbol,expiry,day,reference);
  const {marks}=DeskSurface.reading({spot,atm,chain,listedStrikes},true);
  if(!marks[2])return null;
  return [expiry,at,atm,marks.some(m=>m?.interpolated),Array.from(marks,m=>m?.iv??null)];
}

function unpack(raw,{symbol,start,digest,size},clock) {
  check(raw.length===size&&size<5000000&&sha(raw)===digest,'archive digest');
  const cut=raw.indexOf(10);
  check(cut>0&&cut<200000);
  const h=JSON.parse(raw.subarray(0,cut)), data=raw.subarray(cut+1), items=[], seen=new Set();
  check(h.broker==='Upstox'&&h.via==='Cloudflare'&&h.schema===1&&h.symbol===symbol&&h.day===clock.day&&
    h.times[0]===start&&[1,2].includes(h.times.length)&&h.times.every((t,i)=>t===start+i*minute&&t<=clock.end)&&
    Array.isArray(h.dates)&&h.dates.length<=12&&Array.isArray(h.entries)&&h.entries.length<=64,'block identity');
  let offset=0;
  const chains=[], counts=new Map();
  for(const r of h.entries) {
    const t=r.minute, at=r.received_ms;
    check(r.symbol===symbol&&h.times.includes(t)&&Number.isSafeInteger(r.requested_ms)&&Number.isSafeInteger(at)&&
      t<=r.requested_ms&&r.requested_ms<=at&&at<t+minute&&at<=clock.now&&
      r.offset===offset&&Number.isInteger(r.size)&&r.size>0&&offset+r.size<=data.length,'block clock');
    offset+=r.size;
    if(r.kind==='book')continue;
    const key=t+'|'+r.expiry;
    check(r.kind==='chain'&&h.dates.includes(r.expiry)&&!seen.has(key),'block member');
    seen.add(key);
    if(t>=clock.end)continue;
    const grid=JSON.parse(gunzipSync(data.subarray(r.offset,offset),{maxOutputLength:8000000}));
    check(Array.isArray(grid)&&grid.length>0&&grid.length<=4000);
    if(!counts.has(t))counts.set(t,new Map());
    for(const [key,n] of ExpiryChain.legCounts(grid)){
      const receipt=counts.get(t);
      receipt.set(key,(receipt.get(key)||0)+n);
    }
    if(r.expiry>h.day)chains.push({grid,r});
  }
  check(offset===data.length);
  for(const {grid,r} of chains) {
    const item=summarize(grid,r.expiry,symbol,r.received_ms,clock.reference,counts.get(r.minute));
    if(item)items.push(item);
  }
  return [symbol,start,items];
}

function plan(files,clock,prior) {
  const {day,open,end,now}=clock;
  const retained=start=>start===open || start>=Math.min(now,end)-90*minute;
  const old=prior?.blocks.filter(b=>retained(b[1]))||[];
  const groups=new Map(), have=new Set(old.map(([s,t])=>s+'|'+t)), pending=[];
  for(const f of files) {
    const hit=/^(\d{4}-\d\d-\d\d)-([A-Z]+)-(\d{2})(\d{2})-([a-f0-9]{64})\.vl1$/.exec(f.name);
    if(!hit||hit[1]!==day||!symbols.includes(hit[2]))continue;
    const [, ,symbol,hh,mm,digest]=hit;
    const start=Date.parse(day+'T'+hh+':'+mm+':00+05:30');
    if(start<open||start>=end||start>=now||!retained(start))continue;
    const id=symbol+'|'+start;
    check(Number.isSafeInteger(start)&&f.ownedByMe===true&&f.shared===false&&f.trashed===false&&
      typeof f.id==='string'&&/^[\w-]+$/.test(f.id)&&f.sha256Checksum===digest&&
      Number.isInteger(+f.size)&&+f.size>0&&+f.size<5000000,'archive inventory');
    const part=groups.get(id)??{symbol,start,digest,size:+f.size,ids:new Set()};
    check(part.digest===digest&&part.size===+f.size,'conflicting archive copies');
    part.ids.add(f.id);
    groups.set(id,part);
  }
  // One logical file per slot. Keep one equivalent twin for a listing-to-read race.
  for(const [key,{ids,...part}] of groups){
    if(have.has(key))continue;
    const [id,alternate]=[...ids].sort();
    pending.push({...part,id,alternate});
  }
  check(pending.length<=240,'read budget');
  return {old,pending};
}

async function collect(files,clock,prior,get) {
  if(prior)DeskSurface.parseMinutes(prior,clock.day,clock.now);
  const {old,pending}=plan(files,clock,prior);
  const blocks=old.slice(), queue=pending.slice();
  let spare=240-pending.length,stopped=false;
  // Three concurrent reads at most. On any error the previous file stays served.
  await Promise.all([1,2,3].map(async()=>{
    try{
      while(!stopped&&queue.length){
        const f=queue.shift();
        let raw;
        try{raw=await get(f);}
        catch(error){
          if(stopped||error.status!==404||!f.alternate||spare<=0)throw error;
          spare--;
          raw=await get({...f,id:f.alternate});
        }
        blocks.push(unpack(raw,f,clock));
      }
    }catch(error){
      // Promise.all does not cancel sibling loops. Stop starting requests on failure.
      stopped=true;
      throw error;
    }
  }));
  if(!pending.length)return null;
  blocks.sort((a,b)=>a[1]-b[1]||a[0].localeCompare(b[0]));
  const data={schema:1,broker:'Upstox',day:clock.day,blocks};
  const rows=DeskSurface.parseMinutes(data,clock.day,clock.now);
  check(rows.size>0);
  console.log('Validated blocks',blocks.length,'new reads',pending.length,'observations',rows.size);
  return data;
}

// Only Drive file metadata and media GETs are allowed after the OAuth exchange.
function readerForm(env) {
  const isolated=env.VL_DRIVE_MODE==='isolated';
  check(isolated||!env.VL_DRIVE_MODE||env.VL_DRIVE_MODE==='legacy','reader mode');
  check(!env.VL_ARCHIVE_WRITER && (isolated
    ? !(env.DHAN_DRIVE_CLIENT_ID||env.DHAN_DRIVE_CLIENT_SECRET||env.DHAN_DRIVE_REFRESH_TOKEN)
    : !env.VL_ARCHIVE_READER),'mixed reader mode');
  const creds=isolated?JSON.parse(env.VL_ARCHIVE_READER):{
    client_id:env.DHAN_DRIVE_CLIENT_ID,client_secret:env.DHAN_DRIVE_CLIENT_SECRET,refresh_token:env.DHAN_DRIVE_REFRESH_TOKEN};
  check(!isolated||creds.role==='reader','reader role');
  const form=new URLSearchParams({grant_type:'refresh_token'});
  for(const field of ['client_id','client_secret','refresh_token']){
    check(!!creds[field]?.trim(),'reader settings'); form.set(field,creds[field].trim());
  }
  const scope='https://www.googleapis.com/auth/drive.readonly';
  if(isolated)form.set('scope',scope);
  return {isolated,scope,form};
}
async function drive(day) {
  const env=process.env, folder=env.VL_D1_ARCHIVE_FOLDER;
  check(typeof folder==='string'&&/^[\w-]+$/.test(folder),'archive folder');
  const {isolated,scope,form}=readerForm(env);
  const auth=await fetch('https://oauth2.googleapis.com/token',{method:'POST',body:form,redirect:'error',signal:AbortSignal.timeout(15000)});
  check(auth.ok,'reader authorization');
  const grant=await auth.json();
  check(grant.access_token&&(!isolated||grant.scope===scope),'reader grant');
  let reads=0;
  async function read(route) {
    check(++reads<=245,'read budget');
    const res=await fetch('https://www.googleapis.com/drive/v3/files'+route,{redirect:'error',
      headers:{Authorization:'Bearer '+grant.access_token},signal:AbortSignal.timeout(20000)});
    if(!res.ok)throw Object.assign(new Error('archive read'),{status:res.status});
    return res;
  }
  const files=[];
  let token;
  do {
    check(reads<5,'listing budget');
    const query=new URLSearchParams({q:"'"+folder+"' in parents and trashed=false and name contains '"+day+"-'",
      pageSize:'1000',fields:'nextPageToken,incompleteSearch,files(id,name,ownedByMe,shared,trashed,size,sha256Checksum)'});
    if(token)query.set('pageToken',token);
    const page=await (await read('?'+query)).json();
    check(!page.incompleteSearch&&Array.isArray(page.files),'listing');
    files.push(...page.files);
    token=page.nextPageToken;
  } while(token);
  return {files,get:async f=>Buffer.from(await (await read('/'+f.id+'?alt=media')).arrayBuffer())};
}

function previous(day) {
  const head=git(['ls-remote','--heads','origin',ref]);
  if(!head)return {base:null,data:null};
  const [base,name]=head.split(/\s+/);
  check(name===ref&&/^[a-f0-9]{40}$/.test(base));
  git(['fetch','--no-tags','--depth=1','origin',ref]);
  check(git(['rev-parse','FETCH_HEAD'])===base,'concurrent update');
  const file=day+'.json';
  const data=git(['ls-tree','--name-only',base,'--',file])?JSON.parse(git(['show',base+':'+file])):null;
  return {base,data};
}

function prepare(data,base) {
  const bytes=gzipSync(JSON.stringify({data,base}));
  const payload=bytes.toString('base64');
  check(payload.length<350000,'output budget');
  return {digest:sha(bytes),parts:[0,1,2,3].map(i=>payload.slice(90000*i,90000*(i+1)))};
}

function decode(digest,parts,clock) {
  const raw=Buffer.from(parts.join(''),'base64');
  check(sha(raw)===digest,'handoff');
  const {data,base}=JSON.parse(gunzipSync(raw,{maxOutputLength:800000}));
  check(base===null||/^[a-f0-9]{40}$/.test(base));
  check(DeskSurface.parseMinutes(data,clock.day,clock.now).size>0);
  return {data,base};
}

function write(data,base,clock) {
  const prior=previous(clock.day);
  check(base===prior.base,'stale writer');
  if(prior.data) {
    DeskSurface.parseMinutes(prior.data,clock.day,clock.now);
    const map=new Map(data.blocks.map(b=>[b[0]+'|'+b[1],JSON.stringify(b)]));
    for(const b of prior.data.blocks)if(b[1]===clock.open||b[1]>=Math.min(clock.now,clock.end)-90*minute)
      check(map.get(b[0]+'|'+b[1])===JSON.stringify(b),'lost observation');
  }
  git(base?['read-tree',base]:['read-tree','--empty']);
  const hash=git(['hash-object','-w','--stdin'],JSON.stringify(data)+'\n');
  git(['update-index','--add','--cacheinfo','100644',hash,clock.day+'.json']);
  const tree=git(['write-tree']);
  const commit=git(['-c','user.name=github-actions[bot]','-c','user.email=41898282+github-actions[bot]@users.noreply.github.com',
    'commit-tree',tree,...(base?['-p',base]:[]),'-m','Publish Upstox Smile observations for '+clock.day]);
  git(['-c','credential.helper=!gh auth git-credential','push','origin',commit+':'+ref]);
  console.log('Published',clock.day,commit);
}

// All triggers spend the same weekday slots. Use the run creation time so a
// queued run cannot take a later slot. A failed reader also consumes its slot.
function due(clock,listing,id,event,attempt) {
  if(!clock||attempt!==1)return false;
  const start=Date.parse(clock.day+'T09:17:00+05:30');
  const index=Math.floor((clock.now-start)/(6*minute));
  if(index<0||index>=68||clock.now<clock.open||clock.now>clock.end+35*minute)return false;
  const boundary=start+index*6*minute;
  check(Array.isArray(listing.workflow_runs),'run history');
  const list=listing.workflow_runs;
  const self=list.find(r=>r.id===id);
  check(self&&self.event===event&&Number.isSafeInteger(self.run_number),'missing run');
  if(!(Date.parse(self.created_at)>=boundary&&Date.parse(self.created_at)<=clock.now))return false;
  check(list.length<50||list.some(r=>Date.parse(r.created_at)<boundary),'busy slot');
  return !list.some(r=>r.run_number<self.run_number&&r.conclusion!=='skipped'&&
    Date.parse(r.created_at)>=boundary);
}
function quoteTimes(clock,data) {
  const latest=new Map();
  if(data)for(const row of DeskSurface.parseMinutes(data,clock.day,clock.now).values()){
    latest.set(row.symbol,Math.max(latest.get(row.symbol)||0,row.at));
  }
  return latest;
}
function overdue(clock,prior) {
  const latest=quoteTimes(clock,prior);
  // A fresh symbol cannot conceal four stalled ones. The same shared slot
  // and read limits still apply, including to incomplete opening exports.
  return symbols.some(s=>!latest.has(s)||latest.get(s)<=clock.now-6*minute);
}
function reportAge(clock,data) {
  const latest=quoteTimes(clock,data);
  const ages=symbols.map(symbol=>{
    const at=latest.get(symbol);
    const seconds=at?Math.ceil((clock.now-at)/1000):null;
    return {symbol,seconds,late:!at||at<=Math.min(clock.end,clock.now)-6*minute};
  });
  console.log('Latest Upstox quote age in seconds',JSON.stringify(ages));
  if(clock.now>=clock.open+6*minute){
    const late=ages.filter(a=>a.late).map(a=>a.symbol);
    if(late.length)console.warn('::warning::Upstox quotes missing or six minutes behind for '+late.join(', '));
  }
  return ages;
}
function guard(clock,env) {
  if(!clock||clock.now<clock.open||clock.now>clock.end+35*minute)return;
  const route='repos/'+repo+'/actions/workflows/skew-minute.yml/runs?branch=master&per_page=50';
  const listing=JSON.parse(execFileSync('gh',['api',route],
    {encoding:'utf8',maxBuffer:3000000,timeout:20000,stdio:['ignore','pipe','pipe']}));
  if(!due(clock,listing,+env.GITHUB_RUN_ID,env.GITHUB_EVENT_NAME,+env.GITHUB_RUN_ATTEMPT)){
    console.log('Outside the current slot or already attempted. No Drive read.');
    return;
  }
  if(env.GITHUB_EVENT_NAME==='workflow_run'&&!overdue(clock,previous(clock.day).data)){
    console.log('All five references are under six minutes old. No Drive read.');
    return;
  }
  fs.appendFileSync(env.GITHUB_OUTPUT,'due=true\n');
}

async function run(mode) {
  const env=process.env;
  check(env.GITHUB_REF==='refs/heads/master'&&env.GITHUB_REPOSITORY===repo&&
    git(['remote','get-url','--push','origin']).replace(/\.git$/,'')==='https://github.com/'+repo,'repository');
  const clock=session(Date.now());
  if(!clock||clock.now<clock.open||clock.now>clock.end+35*minute)return;
  if(mode==='guard')return guard(clock,env);
  if(mode==='publish'){
    const {base,data}=decode(env.DIGEST,[env.PART0,env.PART1,env.PART2,env.PART3],clock);
    return write(data,base,clock);
  }
  check(mode==='read');
  check(env.VL_CONTRACT_REFERENCE && fs.existsSync(env.VL_CONTRACT_REFERENCE),'option directory');
  clock.reference=JSON.parse(fs.readFileSync(env.VL_CONTRACT_REFERENCE,'utf8'));
  check(ExpiryChain.activeIds(clock.day,clock.reference),'option directory');
  const {base,data:prior}=previous(clock.day);
  const {files,get}=await drive(clock.day);
  const data=await collect(files,clock,prior,get);
  // Empty blocks can prove export progress but cannot prove quote freshness.
  reportAge(clock,data||prior);
  const latest=new Map();
  for(const [symbol,start] of (data||prior)?.blocks||[])
    latest.set(symbol,Math.max(latest.get(symbol)||0,start));
  if(clock.now>clock.open+15*minute){
    const lagging=symbols.filter(s=>(latest.get(s)||0)<Math.min(clock.now,clock.end)-15*minute);
    if(lagging.length)console.warn('::warning::Upstox export lag for '+lagging.join(', '));
    check(lagging.length<symbols.length,'export lag');
  }
  if(!data){console.log('No new blocks');return;}
  const {digest,parts}=prepare(data,base);
  fs.appendFileSync(env.GITHUB_OUTPUT,'digest='+digest+'\n'+parts.map((p,i)=>'part'+i+'='+p+'\n').join(''));
}
if(require.main===module)run(process.argv[2]).catch(error=>{
  // Never emit the file name, token endpoint response, environment or private payload.
  const message=/^[a-z ]{1,30}$/.test(error.message)?error.message:'validation';
  console.error('Minute publication stopped at '+message);
  process.exitCode=1;
});
module.exports={due,overdue,session,unpack,collect,plan,prepare,decode,summarize,write,reportAge,readerForm};
