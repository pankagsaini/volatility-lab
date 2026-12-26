import {Buffer} from 'node:buffer';
import {check,digest} from './archive.mjs';
const host='https://www.googleapis.com';
const fields='id,size,sha256Checksum,shared,ownedByMe,trashed';
// Only a real HTTP response from the Drive data endpoint qualifies.
// Token renewal, network exceptions and invalid receipts stay fail-fast.
export const temporaryDriveStatus=code=>[429,500,502,503,504].includes(code);
export class TemporaryDriveError extends Error {
  constructor(code){super('Drive '+code);this.code=code;}
}
// These labels describe the verified failure point. They never grant a retry.
export class DriveFailure extends Error {
  constructor(stage,message){super(message);this.stage=stage;}
}
export async function authorize(secret,request=(url,init)=>fetch(url,init),{readback=false}={}) {
  const {folder,client_id,client_secret,refresh_token}=JSON.parse(secret);
  check(/^[\w-]{12,128}$/.test(folder),'Bad folder');
  const r=await request('https://oauth2.googleapis.com/token',{method:'POST',redirect:'manual',
    body:new URLSearchParams({grant_type:'refresh_token',client_id,client_secret,refresh_token}),
    signal:AbortSignal.timeout(10000)});
  check(r.ok,'Drive renewal failed '+r.status);
  const session=await r.json(),scope='https://www.googleapis.com/auth/drive.file';
  const scopes=session.scope?.split(' ') || [];
  check(session.access_token && scopes.includes(scope) &&
    scopes.every(x=>[scope,'openid','email','https://www.googleapis.com/auth/userinfo.email'].includes(x)),
    'Unexpected Drive permission');
  const auth={folder,token:session.access_token};
  const info=await drive(auth,'/drive/v3/files/'+folder+'?fields=trashed,ownedByMe,shared,appProperties',{},request);
  check(info.shared===false&&info.ownedByMe===true&&(readback?info.trashed===false:!info.trashed)&&info.appProperties?.lab==='vl-d1-v1','Folder privacy');
  return auth;
}
async function drive(auth,path,init={},request=(url,init)=>fetch(url,init)) {
  const r=await request(host+path,{...init,headers:{...init.headers,Authorization:'Bearer '+auth.token},
    redirect:'manual',signal:AbortSignal.timeout(22000)});
  if(!r.ok && temporaryDriveStatus(r.status))throw new TemporaryDriveError(r.status);
  if(!r.ok)throw new DriveFailure(
    [401,403,404,408,409,413].includes(r.status)?'http_'+r.status:'http_other','Drive '+r.status);
  try{return await r.json();}
  catch{throw new DriveFailure('response','Invalid Drive response');}
}
export async function upload(auth,name,bytes,hash,request=(url,init)=>fetch(url,init)) {
  check(/^[A-Za-z0-9_.-]{1,160}$/.test(name)&&/^[\w-]{12,128}$/.test(auth.folder),'Invalid path');
  const q="'"+auth.folder+"' in parents and trashed = false and name = '"+name+"'";
  const listed=await drive(auth,'/drive/v3/files?'+new URLSearchParams({q,fields:'nextPageToken,incompleteSearch,files('+fields+')'}),{},request);
  if(!listed || listed.incompleteSearch || listed.nextPageToken || !Array.isArray(listed.files))
    throw new DriveFailure('listing','Incomplete listing');
  const files=listed.files;
  if(!files.length) {
    const boundary=crypto.randomUUID();
    const meta={name,parents:[auth.folder],appProperties:{sha256:hash}};
    const type=name.endsWith('.json')?'application/json':'application/octet-stream';
    const body=new Blob(['--'+boundary+'\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n'+JSON.stringify(meta)+
      '\r\n--'+boundary+'\r\nContent-Type: '+type+'\r\n\r\n',bytes,'\r\n--'+boundary+'--\r\n']);
    const file=await drive(auth,'/upload/drive/v3/files?uploadType=multipart&fields='+fields,
      {method:'POST',headers:{'Content-Type':'multipart/related; boundary='+boundary},body},request);
    files.push(file);
  }
  // Overlapping creates can both win after an empty listing. Every copy must
  // independently match the original bytes and privacy requirements.
  const ids=new Set();
  for(const file of files){
    if(typeof file?.id!=='string' || !file.id || ids.has(file.id) ||
      file.ownedByMe!==true || file.shared!==false || file.trashed!==false ||
      String(file.size)!==String(bytes.length) || file.sha256Checksum!==hash)
      throw new DriveFailure('receipt','Drive receipt mismatch');
    ids.add(file.id);
  }
  return {name,hash,size:bytes.length};
}
export async function manifest(auth,summary) {
  const bytes=Buffer.from(JSON.stringify(summary));
  const hash=await digest(bytes);
  return upload(auth,summary.day+'-'+summary.symbol+'-manifest-'+hash+'.json',bytes,hash);
}
