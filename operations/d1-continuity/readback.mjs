// Private read-only cross-check of a single retention visit. Drive credentials
// and media never leave this Worker. No D1 query, writes or network retries.
import {Buffer} from 'node:buffer';
import {createHash} from 'node:crypto';
import {authorize} from './drive.mjs';
import {check,dateIST,minute,symbols} from './archive.mjs';

const filesUrl='https://www.googleapis.com/drive/v3/files';
const idPattern=/^[\w-]{1,256}$/;
const dayMs=86400000;

const retryable=s=>[429,500,502,503,504].includes(s);
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const httpStage=s=>[401,403,404,429,500,502,503,504].includes(s)?'readback_http_'+s:
  s>=500?'readback_http_5xx':s>=400?'readback_http_4xx':'readback_http_other';

function bounded(t,now,send,sleep=pause){
  return async(url,init)=>{
    for(let attempt=0;attempt<2;attempt++){
      const remaining=t+45000-now();
      check(remaining>0,'readback_deadline');
      const response=await send(url,{...init,redirect:'manual',cache:'no-store',
        signal:AbortSignal.timeout(Math.min(10000,remaining))});
      if(!attempt && retryable(response.status) && t+45000-now()>3500){
        try{await response.body?.cancel?.();}catch{}
        await sleep(750);
        continue;
      }
      return response;
    }
  };
}

// The private Task loopback gives every media digest its own CPU budget.
// Stream the bytes rather than materialising up to four files together.
export async function readMedia(token,id,file,t,now=Date.now,send=fetch,sleep=pause){
  check(idPattern.test(id)&&file.size>0&&file.size<4900000,'readback_validation');
  const response=await bounded(t,now,send,sleep)(filesUrl+'/'+id+'?alt=media',{
    headers:{Authorization:'Bearer '+token,'Accept-Encoding':'identity'}});
  check(response.status===200,httpStage(response.status));
  check(response.body && !response.headers.has('content-range'),'readback_content_range');
  const length=response.headers.get('content-length');
  check(length===null||length===String(file.size),'readback_content_length');
  // Let workerd enforce the exact length and hash the stream in native
  // code. Never trust Content-Length or buffer a whole Drive response.
  if(typeof FixedLengthStream==='function' && typeof crypto.DigestStream==='function'){
    check(Number.isSafeInteger(file.size) && now()<t+45000,'readback_deadline');
    const limit=new FixedLengthStream(file.size);
    const sink=new crypto.DigestStream('SHA-256');
    const [, ,sum]=await Promise.all([response.body.pipeTo(limit.writable),
      limit.readable.pipeTo(sink),sink.digest]);
    check(now()<t+45000,'readback_deadline');
    check(Buffer.from(sum).toString('hex')===file.hash,'readback_checksum');
    return file.hash;
  }
  const hash=createHash('sha256');
  let bytes=0;
  for await(const chunk of response.body){
    bytes+=chunk.byteLength;
    check(bytes<=file.size,'readback_size');
    check(now()<t+45000,'readback_deadline');
    hash.update(chunk);
  }
  check(now()<t+45000,'readback_deadline');
  check(bytes===file.size && hash.digest('hex')===file.hash,'readback_checksum');
  return file.hash;
}

function validate({t,symbol,files},now){
  check(Number.isSafeInteger(t) && t%minute===0 && t<=now && now<t+45000 &&
    t%dayMs>=19*60*minute && t%dayMs<23*60*minute && symbols.includes(symbol));
  const day=dateIST(t-6*dayMs),prefix=day+'-'+symbol+'-';
  const wide=symbol==='NIFTY'||symbol==='SENSEX';
  check(day>='2026-12-17' && Array.isArray(files) && files.length>=2 && files.length<=(wide?3:4));
  for(const [i,file] of files.entries()){
    const kind=i?file.name.slice(prefix.length,prefix.length+4):'manifest';
    check((!i||/^(?:[01]\d|2[0-3])[0-5]\d$/.test(kind)) &&
      typeof file.hash==='string' && /^[\da-f]{64}$/.test(file.hash) &&
      file.name===prefix+kind+'-'+file.hash+(i?'.vl1':'.json') &&
      Number.isSafeInteger(file.size) && file.size>0 && file.size<(i?4900000:150000));
  }
  check(new Set(files.map(f=>f.name)).size===files.length);
}

export async function readback(secret,bundle,media,now=Date.now,send=fetch,sleep=pause){
  validate(bundle,now());
  const {t,symbol,files,nonce}=bundle,request=bounded(t,now,send,sleep);
  check(typeof nonce==='string' && /^[0-9a-f-]{36}$/.test(nonce),'readback_validation');
  const {folder,token}=await authorize(secret,request,{readback:true});
  const q="'"+folder+"' in parents and trashed = false and ("+
    files.map(file=>"name = '"+file.name+"'").join(' or ')+')';
  const fields='nextPageToken,incompleteSearch,files(id,name,size,sha256Checksum,ownedByMe,shared,trashed)';
  const reply=await request(filesUrl+'?'+new URLSearchParams({q,fields,pageSize:'16'}),{
    headers:{Authorization:'Bearer '+token}});
  check(reply.status===200,httpStage(reply.status));
  const listing=await reply.json(),items=listing.files;
  check(!listing.nextPageToken && listing.incompleteSearch===false &&
    Array.isArray(items) && items.length>=files.length && items.length<=16,'readback_listing');
  const ids=new Set(),matches=new Map();
  for(const item of items){
    const file=files.find(f=>f.name===item.name);
    check(file && typeof item.id==='string' && idPattern.test(item.id) && !ids.has(item.id) &&
      item.shared===false && item.trashed===false && item.ownedByMe===true &&
      item.sha256Checksum===file.hash && String(item.size)===String(file.size),'readback_metadata');
    ids.add(item.id);
    if(!matches.has(item.name)||matches.get(item.name)>item.id)matches.set(item.name,item.id);
  }
  check(matches.size===files.length,'readback_missing_file');
  const verify=async file=>{
    const hash=await media(token,matches.get(file.name),file,t);
    check(hash===file.hash,'readback_checksum');
    return hash;
  };
  // Verify sequentially to avoid concurrent Drive bursts on the same minute.
  // Any failure preserves the entire visit.
  const manifest=await verify(files[0]);
  const parts=[];
  for(const file of files.slice(1))parts.push(await verify(file));
  const at=now();
  check(at>=t&&at<t+45000,'readback_deadline');
  return {t,symbol,at,nonce,hashes:[manifest,...parts]};
}
