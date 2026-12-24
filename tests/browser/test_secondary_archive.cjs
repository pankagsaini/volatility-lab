// Exercise both deployed scripts against the same private in-memory folder.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const zlib = require('node:zlib');
const project = path.join(__dirname, '../../volatility_lab/cloud');
const identity = email => ({getEmail:()=>email});
const primary = identity('main@example.invalid'), secondary = identity('pilot@example.invalid');
const files = [], secret = 'only-a-fixture-'.repeat(3), url = 'https://script.google.com/macros/s/test/exec';
const props = data => ({getProperty:key=>data[key]});
const pilot = props({SECONDARY_ARCHIVE_SECRET:secret, PRIMARY_ARCHIVE_URL:url});
const original = '2026-12-09_snapshot_154527_complete.json.gz';
let publicFolder = false, wrongUser = false, mode = 'ok', lastRequest;
const blob = (bytes, type, name) => ({getBytes:()=>Buffer.from(bytes), getName:()=>name});
function folderAs(account) {
  return {
    getId:()=>'shared', isTrashed:()=>false, getOwner:()=>secondary,
    getSharingAccess:()=>publicFolder ? 'public' : 'private',
    getEditors:()=>[primary], getViewers:()=>[],
    getFilesByName(name) {
      const found = files.filter(f => f.name === name);
      return {hasNext:()=>found.length>0, next:()=>found.shift()};
    },
    createFile(b) {
      const f = {name:b.getName(), getOwner:()=>account, getSize:()=>b.getBytes().length,
        getBlob:()=>b, getId:()=>id};
      const id = 'capture_'+files.push(f);
      return f;
    }
  };
}
const utilities = {
  DigestAlgorithm:{SHA_256:'sha256'}, computeDigest:(alg,bytes)=>Array.from(crypto.createHash(alg).update(bytes).digest()),
  computeHmacSha256Signature:(message,key)=>crypto.createHmac('sha256',key).update(message).digest(),
  base64EncodeWebSafe:v=>Buffer.from(v).toString('base64url'), base64Encode:v=>Buffer.from(v).toString('base64'),
  base64Decode:s=>Buffer.from(s,'base64'), newBlob:blob
};
const main = vm.createContext({Date,Utilities:utilities,
  PropertiesService:{getScriptProperties:()=>props({SECONDARY_ARCHIVE_SECRET:secret, SECONDARY_CAPTURE_FOLDER_ID:'shared', SECONDARY_ARCHIVE_OWNER:secondary.getEmail()})},
  LockService:{getUserLock:()=>({tryLock:()=>true,releaseLock(){}})}, DriveApp:{Access:{PRIVATE:'private'},
    getRootFolder:()=>({getOwner:()=>wrongUser ? secondary : primary}), getFolderById:()=>folderAs(primary)},
  archiveStorage_:()=>'ok',ContentService:{MimeType:{JSON:'json'},createTextOutput:s=>({setMimeType:()=>JSON.parse(s)})}});
vm.runInContext(fs.readFileSync(path.join(project,'apps_script/SecondaryArchive.gs'),'utf8'),main);
const call = r => { const contents=JSON.stringify(r); return main.doPost({postData:{length:contents.length, contents}}); };
const sender = vm.createContext({Date, Utilities:utilities, DEPLOYED_ARCHIVE_COLLABORATOR:primary.getEmail(), archiveStorage_:()=>'low', UrlFetchApp:{fetch(endpoint, options) {
  assert.equal(endpoint,url);
  if (mode==='offline') throw Error('offline');
  lastRequest=JSON.parse(options.payload);
  const result=call(lastRequest);
  if (mode==='lost_response') throw Error('response unavailable after write');
  return {getResponseCode:()=>200,getContentText:()=>JSON.stringify(result)};
}}});
vm.runInContext(fs.readFileSync(path.join(project,'index_pilot/PrimaryArchive.gs'),'utf8'),sender);
const folder=folderAs(secondary), bytes=zlib.gzipSync(Buffer.from('{"feed":"index-pilot"}'));
const upload = (name=original, data=bytes) => sender.writePilotArchive_(pilot,folder,name,blob(data,'application/gzip',name));
const probe = () => sender.requestPrimaryArchive_(pilot,folder,'',null);
assert.equal(probe().writer,'primary'); assert.equal(files.length,0);
publicFolder = true; assert.throws(probe); publicFolder = false;
wrongUser = true; assert.throws(probe); wrongUser = false;
const first = upload();
assert.equal(first.writer,'primary'); assert.equal(first.storage,'ok'); assert.equal(files.length,1);
assert.equal(first.id,upload().id); assert.equal(files.length,1);
for (const changes of [{mac:''},{at:Date.now()-300000},{body:Buffer.alloc(bytes.length).toString('base64')},{folder_id:'other'}]) {
  assert.equal(call({...lastRequest,...changes}).ok,false);
}
assert.equal(files.length,1);
mode='lost_response';
const recovered=upload(original.replace('154527','154528'));
assert.equal(recovered.writer,'primary'); assert.equal(recovered.recovered,true); assert.equal(files.length,2);
mode='offline';
const fallback=upload(original.replace('154527','154529'));
assert.equal(fallback.writer,'secondary_fallback'); assert.equal(fallback.storage,'low');
assert.equal(files.length,3); assert.equal(upload(original.replace('154527','154529')).id,fallback.id);
mode='ok';
assert.equal(upload(original.replace('154527','154529')).id,fallback.id);
assert.throws(()=>upload(original, zlib.gzipSync(Buffer.from('different'))), /Conflicting capture archive/);
assert.equal(files.length,3);
console.log('Secondary capture archive verified: primary ownership, private folder, integrity, retries and fallback.');

// Also exercise real partial snapshots supplied by the collector replay.
module.exports = function verifyPartial(packet) {
  assert.equal(packet.status,'partial');
  assert(packet.archive_only.records.length);
  const data=zlib.gzipSync(Buffer.from(JSON.stringify(packet)));
  for(const failure of ['lost_response','offline']) {
    const count=files.length;
    mode=failure;
    const name=packet.day+'_snapshot_1515'+String(count).padStart(2,'0')+'_partial.json.gz';
    const result=upload(name,data);
    assert.equal(result.writer,failure==='offline'?'secondary_fallback':'primary');
    mode='ok';
    assert.equal(upload(name,data).id,result.id);
    assert.equal(files.length,count+1);
    assert.deepEqual(JSON.parse(zlib.gunzipSync(files.at(-1).getBlob().getBytes())),packet);
  }
  return JSON.parse(zlib.gunzipSync(files.at(-1).getBlob().getBytes()));
};
