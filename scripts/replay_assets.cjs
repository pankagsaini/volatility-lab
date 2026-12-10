// Git tracks the verified session digest. The compressed session itself lives
// in the monthly public replay release, under a name that includes that digest.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {gzipSync, gunzipSync} = require('node:zlib');

const repository = 'pankagsaini/volatility-lab';
const maxCompressed = 20 * 1024 * 1024; // Also travels through Apps Script for browser CORS.
const maxUncompressed = 128 * 1024 * 1024;
const hash = data => createHash('sha256').update(data).digest('hex');
const pointer = row => 'volatility-lab-replay-release-v1 ' + row.sha256 + '\n';

function location(row) {
  assert(/^(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)$/.test(row.symbol) &&
    /^\d{4}-\d{2}-\d{2}$/.test(row.date) && /^[a-f0-9]{64}$/.test(row.sha256) &&
    row.file === row.symbol + '-' + row.date + '.json', 'Invalid release session');
  const tag = 'replay-' + row.date.slice(0,7);
  const name = row.file.slice(0,-5) + '-' + row.sha256 + '.json.gz';
  return {tag, name, url:'https://github.com/' + repository + '/releases/download/' + tag + '/' + name};
}

function getAsset(row) {
  const {url} = location(row);
  const zipped = execFileSync('curl', ['--proto','=https','--proto-redir','=https','--fail','--silent',
    '--show-error','--location','--retry','3','--max-time','100','--max-filesize',String(maxCompressed),url],
  {maxBuffer:maxCompressed + 1});
  const bytes = gunzipSync(zipped,{maxOutputLength:maxUncompressed});
  assert.equal(hash(bytes),row.sha256,'Release asset checksum mismatch for ' + row.file);
  return bytes;
}

function saveAsset(row, bytes, temp, ready) {
  const {tag, name} = location(row);
  const gh = args => execFileSync('gh', [...args, '--repo',repository], {stdio:['ignore','pipe','pipe']});
  if (!ready.has(tag)) {
    try { gh(['release','view',tag,'--json','tagName']); }
    catch {
      gh(['release','create',tag,'--target',process.env.GITHUB_SHA,'--latest=false','--prerelease',
        '--title','Recorded option sessions ' + row.date.slice(0,7),'--notes','Checksum-addressed public recorded sessions.']);
    }
    ready.add(tag);
  }
  assert(bytes.length <= maxUncompressed,'Replay exceeds uncompressed transfer limit');
  const zipped = gzipSync(bytes,{level:6});
  assert(zipped.length <= maxCompressed,'Replay exceeds compressed transfer limit');
  const file = path.join(temp,name);
  fs.writeFileSync(file,zipped);
  let uploadError;
  try { gh(['release','upload',tag,file]); }
  catch (error) { uploadError = error; } // A retry may already have uploaded the identical object.
  try { getAsset(row); }
  catch (error) { throw uploadError || error; }
}

function externalize(archive, validate, save = saveAsset) {
  const index = path.join(archive,'replay','manifest.json');
  const manifest = JSON.parse(fs.readFileSync(index,'utf8'));
  const changed = execFileSync('git',['-C',archive,'status','--porcelain=v1','-z','--untracked-files=all','--','replay'],
    {encoding:'utf8'}).split('\0').filter(Boolean).map(line=>line.slice(3));
  const paths = new Set(changed);
  // Exercise the cold reader on the first deployment, even on a closed day.
  if (manifest.sessions.length && !manifest.sessions.some(row => row.releaseAsset)) {
    const first = manifest.sessions.slice().sort((a,b)=>a.date.localeCompare(b.date))[0];
    location(first);
    const relative = 'replay/' + first.file;
    if (!fs.existsSync(path.join(archive,relative))) {
      execFileSync('git',['-C',archive,'sparse-checkout','add','--stdin'],{input:'/' + relative + '\n'});
    }
    paths.add(relative);
  }
  const updates = [];
  const ready = new Set();
  const temp = fs.mkdtempSync(path.join(os.tmpdir(),'replay-upload-'));
  try {
    for (const row of manifest.sessions) {
      if (!paths.has('replay/' + row.file)) continue;
      location(row);
      if (row.releaseAsset === true && fs.readFileSync(path.join(archive,'replay',row.file),'utf8').replace(/\r\n$/, '\n') === pointer(row)) continue;
      const {bytes} = validate(archive,row);
      save(row,bytes,temp,ready);
      updates.push(row);
    }
    for (const row of updates) {
      fs.writeFileSync(path.join(archive,'replay',row.file),pointer(row));
      row.releaseAsset = true;
    }
    if (updates.length) fs.writeFileSync(index,JSON.stringify(manifest) + '\n');
    console.log('Verified ' + updates.length + ' replay release assets.');
  } finally {
    fs.rmSync(temp,{recursive:true,force:true});
  }
}

module.exports = {externalize,getAsset,pointer,location};
