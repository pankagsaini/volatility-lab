// Read-only projection of completed private Drive windows. The API accepts strategy inputs, never file IDs.
const ROLLING_ROOT = '1sauTXWOxaVR-Rxssv5cwGzYcnwJOsJiy';
const ROLLING_DIRECTORY = 'verified-rolling-replay-v1';
function rollingFolder_() {
  const folders=DriveApp.getFolderById(ROLLING_ROOT).getFoldersByName(ROLLING_DIRECTORY);
  if (!folders.hasNext()) throw Error('The rolling archive is being prepared.');
  const folder=folders.next();
  if (folders.hasNext()) throw Error('Ambiguous rolling archive.');
  return folder;
}
function rollingCatalogue_() {
  const files=rollingFolder_().getFilesByName('catalog.json');
  if (!files.hasNext()) throw Error('The rolling catalogue is being prepared.');
  const file=files.next();
  if (files.hasNext()) throw Error('Ambiguous rolling catalogue.');
  const data=JSON.parse(file.getBlob().getDataAsString());
  if (data.schema!==1) throw Error('Unsupported rolling catalogue.');
  return data;
}
function rollingHash_(blob) {
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256,blob.getBytes())
    .map(b=>('0'+(b&255).toString(16)).slice(-2)).join('');
}
// The no-hedge replay consumes only three minutes. Build maps on first access so
// the hedged replay and its baseline share the same verified quotes.
function rollingBars_(encoded) {
  const minutes=new Map();
  for (const [t,spot,quotes] of encoded) {
    if (minutes.has(t)) throw Error('Duplicate replay minute.');
    minutes.set(t,{spot,raw:quotes});
  }
  return {get(t) {
    const bar=minutes.get(t);
    if (bar && !bar.quotes) {
      bar.quotes=new Map(bar.raw.map(([key,close,iv])=>[key,{close,iv}]));
      delete bar.raw;
    }
    return bar;
  }};
}
function rollingReply_(p) {
  const catalog=rollingCatalogue_();
  if (p.action==='catalog') return {schema:1,windows:Object.values(catalog.windows).map(w=>({
    name:w.name,revision:w.revision,cycles:Object.keys(w.cycles),first:w.first,last:w.last
  }))};
  if (p.action!=='replay' || typeof p.config!=='string' || p.config.length>1800) throw Error('Invalid rolling replay request.');
  const c=JSON.parse(p.config);
  RollingReplay.validate(c);
  const w=catalog.windows[p.window];
  if (!w || w.name!==p.window || w.symbol!==c.symbol || w.revision!==p.revision ||
      !Object.prototype.hasOwnProperty.call(w.cycles,c.cycle)) throw Error('The archive changed. Run the backtest again.');
  const start=w.name.split('_')[1], end=w.name.split('_')[2].slice(0,10);
  if (c.to<start || c.from>=end) throw Error('Dates do not overlap the window.');
  const pack=w.cycles[c.cycle], blob=DriveApp.getFileById(pack.id).getBlob();
  if (rollingHash_(blob)!==pack.sha256) throw Error('Replay pack checksum changed.');
  const closes=new Map(Object.entries(catalog.closes[c.symbol] || {})), rows=[];
  for (const item of Utilities.unzip(blob.setContentType('application/zip'))) {
    const day=item.getName().slice(0,10);
    if (item.getName()!==day+'.json.gz' || day<c.from || day>c.to) continue;
    const encoded=JSON.parse(Utilities.ungzip(item.setContentType('application/x-gzip')).getDataAsString());
    const bars=rollingBars_(encoded);
    const hv=RollingReplay.hv30(day,closes,TradingSessions);
    const row=RollingReplay.trade(day,bars,hv,c);
    row.window=w.name;
    if (c.loss!==null) {
      const baseline=RollingReplay.trade(day,bars,hv,Object.assign({},c,{loss:null}));
      row.unhedged=baseline.net ?? null;row.unhedgedStatus=baseline.status;
    }
    rows.push(row);
  }
  return {schema:1,window:w.name,revision:w.revision,rows};
}
function doGet(e) {
  let result;
  try {result=rollingReply_(e.parameter);}
  catch(error) {console.warn(String(error));result={error:'Rolling replay unavailable. Refresh the archive and try again.'};}
  return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}
