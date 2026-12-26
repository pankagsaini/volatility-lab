// Only the private cron can reach this publisher. The destination has no fetch handler,
// service bindings, D1, or user script. A visitor can never cause a refresh.
import {Buffer} from 'node:buffer';
export const names = ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'];
export const target = 'vl-desk-static';
const routes = [['/v1/', 'https://volatilitylab.in'], ['/github/v1/', 'https://pankagsaini.github.io']];
export const headers = routes.map(([prefix, site]) =>
  prefix+'*\n  Access-Control-Allow-Origin: '+site+'\n  Cache-Control: public, max-age=5, must-revalidate\n  X-Content-Type-Options: nosniff\n  X-Robots-Tag: noindex\n'
).join('');
const minute = 60000;
const dateIST = t => new Date(t+19800000).toISOString().slice(0,10);
const requireThat = (ok,reason) => { if(!ok) throw Error(reason); };
const digest = async bytes => Array.from(
  new Uint8Array(await crypto.subtle.digest('SHA-256',bytes),0,16),
  b => b.toString(16).padStart(2,'0')).join('');

// Only the trusted reader constructs these response bytes. Check its fixed header
// without decoding and re-serializing the option chains or changing quote clocks.
export async function project(reader,symbol,scheduled,seed=false) {
  requireThat(names.includes(symbol),'symbol');
  const res=await reader.fetch('https://reader.internal/v1/'+symbol,{redirect:'manual',signal:AbortSignal.timeout(12000)});
  // The private reader returns an empty no-store 503 while a book is absent.
  // Preserve its actual status across the loopback. Never parse exception text.
  if(res.status===503)return {readerStatus:503};
  requireThat(res.status===200 && res.headers.get('content-type')?.startsWith('application/json'),'reader '+symbol);
  const bytes=await res.arrayBuffer();
  requireThat(bytes.byteLength>150 && bytes.byteLength<=8000000,'size');
  const head=new TextDecoder().decode(new Uint8Array(bytes,0,Math.min(300,bytes.byteLength)));
  const match=/^\{"schema":1,"via":"Cloudflare","symbol":"([A-Z]+)","day":"([0-9-]+)","slot":(\d{13}),"session":\{"start":(\d{13}),"end":(\d{13}),/.exec(head);
  requireThat(match && match[1]===symbol,'provenance');
  const slot=+match[3],start=+match[4],end=+match[5];
  requireThat(slot%minute===0 && start<=slot && slot<=end && slot<=scheduled &&
    dateIST(slot)===match[2] && dateIST(start)===match[2] && dateIST(end)===match[2],'clock');
  const current=slot===scheduled;
  const close=slot===end && (scheduled-slot<=2*minute || (seed && scheduled-slot<=4*86400000));
  if(!current && !close)return null;
  return {symbol,slot,hash:await digest(bytes),bytes};
}

async function request(send,url,method,token,body,json=false) {
  const res=await send(url,{method,body,headers:{Authorization:'Bearer '+token,
    ...(json?{'content-type':'application/json'}:{})},redirect:'manual',signal:AbortSignal.timeout(8000)});
  // Never forward an API body, an upload receipt, credentials or source bytes to logs.
  const reply=await res.json().catch(()=>null);
  const stage=method==='PUT'?'publish':json?'manifest':'upload';
  const code=Number(reply?.errors?.[0]?.code)||0;
  requireThat(res.ok && reply?.success===true,stage+' '+res.status+' '+code);
  return reply.result;
}

// Keep the cost of encoding each upload separate from the cron coordinator.
export async function uploadBucket(url,token,entries,send=fetch) {
  const body=new FormData();
  for(const [hash,bytes] of entries){
    const encoded=Buffer.from(bytes).toString('base64');
    body.append(hash,new Blob([encoded],{type:'application/json'}),hash);
  }
  const done=await request(send,url,'POST',token,body);
  return done?.jwt;
}

// One complete manifest and one atomic switch. No individual file is live before commit.
export async function publish(env,files,scheduled,send=fetch,clock=Date.now,upload=uploadBucket) {
  requireThat(typeof env.STATIC_EDITOR==='string' && env.STATIC_EDITOR.length>0 &&
    /^[0-9a-f]{32}$/.test(env.ACCOUNT),'configuration');
  requireThat(files.length===names.length && files.every((f,i)=>f?.symbol===names[i] &&
    f.slot===files[0].slot && f.slot<=scheduled),'incomplete projection');
  // The next reader pass is not due until +104s. Leave room for one timed
  // HTTP request to finish before any later minute can replace this release.
  const stop=scheduled+70000;
  const within=()=>requireThat(clock()>=scheduled && clock()<stop,'late publisher');
  within();
  const root='https://api.cloudflare.com/client/v4/accounts/'+env.ACCOUNT+'/workers';
  const script=root+'/scripts/'+target;
  // Two names for each digest, one upload per file, one atomic version.
  const manifest=Object.fromEntries(routes.flatMap(([prefix])=>files.map(f=>
    [prefix+f.symbol,{hash:f.hash,size:f.bytes.byteLength}])));
  const byHash=new Map(files.map(f=>[f.hash,f.bytes]));
  requireThat(byHash.size===names.length,'duplicate payload');
  const session=await request(send,script+'/assets-upload-session','POST',env.STATIC_EDITOR,
    JSON.stringify({manifest}),true);
  requireThat(session?.jwt && Array.isArray(session.buckets) && session.buckets.length<=5,'asset session');
  let receipt=session.jwt;
  const seen=new Set();
  for(const bucket of session.buckets){
    within();
    requireThat(Array.isArray(bucket)&&bucket.length>0,'empty bucket');
    const entries=bucket.map(hash=>{
      requireThat(byHash.has(hash)&&!seen.has(hash),'unknown asset');
      seen.add(hash);
      return [hash,byHash.get(hash)];
    });
    receipt=await upload(root+'/assets/upload?base64=true',session.jwt,entries,send);
  }
  requireThat(typeof receipt==='string' && receipt.length>0,'missing receipt');
  within();
  const form=new FormData();
  form.set('metadata',JSON.stringify({compatibility_date:'2026-12-01',
    assets:{jwt:receipt,config:{html_handling:'none',not_found_handling:'none',_headers:headers}}}));
  const release=await request(send,script,'PUT',env.STATIC_EDITOR,form);
  requireThat(release?.id===target && release.has_assets && !release.has_modules,'release');
  return files[0].slot;
}

export async function refresh(env,scheduled,seed=false,commit=publish,read=project,
  clock=Date.now,pause=ms=>new Promise(resolve=>setTimeout(resolve,ms))){
  const files=await Promise.all(names.map(s=>read(env.READER,s,scheduled,seed)));
  if(files.every(x=>!x))return null;
  const i=files.findIndex(f=>f?.readerStatus===503);
  if(i>=0){
    const reason='reader '+names[i],start=clock();
    // One miss, four current projections. Keep the first pass untouched and
    // never retry a close carried into another minute or an upload operation.
    requireThat(!seed && start>=scheduled+44000 && start<scheduled+51000 &&
      files.every((f,j)=>j===i || (f?.symbol===names[j] && f.slot===scheduled)),reason);
    await pause(Math.max(500,scheduled+49500-start));
    requireThat(clock()>=scheduled+49500 && clock()<scheduled+52000,reason);
    const result=await read(env.READER,names[i],scheduled,false);
    requireThat(result?.symbol===names[i] && result.slot===scheduled &&
      clock()>=scheduled+49500 && clock()<scheduled+55000,reason);
    files[i]=result;
  }
  return commit(env,files,scheduled);
}

export default {
  async scheduled(event,env,ctx){
    event.noRetry();
    const scheduled=Math.floor(event.scheduledTime/minute)*minute;
    const delay=scheduled+44000-Date.now();
    if(delay>0)await new Promise(resolve=>setTimeout(resolve,delay));
    if(Date.now()>=scheduled+55000)throw Error('late trigger');
    const seed=scheduled===Number(env.SEED_MINUTE);
    const upload=(url,token,entries)=>ctx.exports.AssetUpload.send(url,token,entries);
    const read=(_,symbol,t,seedClose)=>ctx.exports.Projection.read(symbol,t,seedClose);
    const slot=await refresh(env,scheduled,seed,(e,f,t)=>publish(e,f,t,fetch,Date.now,upload),read);
    if(slot)console.log('Static projection',slot);
  }
};
