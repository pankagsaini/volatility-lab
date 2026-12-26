// Private read-only cross-check of a single retention visit. Drive credentials
// and media never leave this Worker. No D1 query, writes or network retries.
import {createHash} from 'node:crypto';
import {authorize} from './drive.mjs';
import {check,dateIST,minute,symbols} from './archive.mjs';

const filesUrl='https://www.googleapis.com/drive/v3/files';
const idPattern=/^[\w-]{1,256}$/;
const dayMs=86400000;

function bounded(t,now,send){
  return (url,init)=>{
    const remaining=t+45000-now();
    check(remaining>0,'Expired readback');
    return send(url,{...init,redirect:'manual',cache:'no-store',
      signal:AbortSignal.timeout(Math.min(10000,remaining))});
  };
}

// The private Task loopback gives every media digest its own CPU budget.
// Stream the bytes rather than materialising up to four files together.
export async function readMedia(token,id,file,t,now=Date.now,send=fetch){
  check(idPattern.test(id)&&file.size>0&&file.size<4900000);
  const response=await bounded(t,now,send)(filesUrl+'/'+id+'?alt=media',{
    headers:{Authorization:'Bearer '+token,'Accept-Encoding':'identity'}});
  check(response.status===200 && response.body && !response.headers.has('content-range'));
  const length=response.headers.get('content-length');
  check(length===null||length===String(file.size));
  const hash=createHash('sha256');
  let bytes=0;
  for await(const chunk of response.body){
    bytes+=chunk.byteLength;
    check(bytes<=file.size && now()<t+45000);
    hash.update(chunk);
  }
  check(bytes===file.size && hash.digest('hex')===file.hash,'Readback mismatch');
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

export async function readback(secret,bundle,media,now=Date.now,send=fetch){
  validate(bundle,now());
  const {t,symbol,files,nonce}=bundle,request=bounded(t,now,send);
  check(typeof nonce==='string' && /^[0-9a-f-]{36}$/.test(nonce));
  const {folder,token}=await authorize(secret,request,{readback:true});
  const q="'"+folder+"' in parents and trashed = false and ("+
    files.map(file=>"name = '"+file.name+"'").join(' or ')+')';
  const fields='nextPageToken,incompleteSearch,files(id,name,size,sha256Checksum,ownedByMe,shared,trashed)';
  const reply=await request(filesUrl+'?'+new URLSearchParams({q,fields,pageSize:'16'}),{
    headers:{Authorization:'Bearer '+token}});
  check(reply.status===200);
  const listing=await reply.json(),items=listing.files;
  check(!listing.nextPageToken && listing.incompleteSearch===false &&
    Array.isArray(items) && items.length>=files.length && items.length<=16);
  const ids=new Set(),matches=new Map();
  for(const item of items){
    const file=files.find(f=>f.name===item.name);
    check(file && typeof item.id==='string' && idPattern.test(item.id) && !ids.has(item.id) &&
      item.shared===false && item.trashed===false && item.ownedByMe===true &&
      item.sha256Checksum===file.hash && String(item.size)===String(file.size));
    ids.add(item.id);
    if(!matches.has(item.name)||matches.get(item.name)>item.id)matches.set(item.name,item.id);
  }
  check(matches.size===files.length);
  const verify=async file=>{
    const hash=await media(token,matches.get(file.name),file,t);
    check(hash===file.hash);
    return hash;
  };
  // Require the manifest first. Both lanes together then need at most five
  // concurrent downloads. A failure preserves the whole visit.
  const manifest=await verify(files[0]);
  const parts=await Promise.all(files.slice(1).map(verify));
  const at=now();
  check(at>=t&&at<t+45000);
  return {t,symbol,at,nonce,hashes:[manifest,...parts]};
}
