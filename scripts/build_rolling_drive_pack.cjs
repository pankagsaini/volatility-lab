// Use the same checked Dhan reader as the offline replay. Only front-expiry marks enter a private pack.
const fs=require('node:fs'), path=require('node:path'), vm=require('node:vm');
const crypto=require('node:crypto'), {gzipSync}=require('node:zlib');
const docs=path.resolve(__dirname,'../docs');
const context=vm.createContext({TextDecoder,Uint8Array,crypto:crypto.webcrypto,importScripts(){},onmessage:null});
for (const file of ['vendor/fflate.js','scripts/trading-sessions.js','scripts/rolling-replay.js','scripts/rolling-worker.js'])
  vm.runInContext(fs.readFileSync(path.join(docs,file),'utf8'),context);
function dailyCloses(input) {
  const files=context.fflate.unzipSync(fs.readFileSync(input));
  const names=Object.keys(files);
  if (names.length!==1 || names[0]!==path.basename(input,'.zip')) throw Error('Unexpected index CSV');
  const lines=Buffer.from(files[names[0]]).toString('utf8').trimEnd().split('\n');
  if (!lines.shift().startsWith('timestamp_ist,epoch_seconds,open,high,low,close,')) throw Error('Unexpected index columns');
  const closes={}, ends=new Map(), calendar=vm.runInContext('TradingSessions',context);
  for (const line of lines) {
    const [stamp,epoch,,,,raw]=line.split(','), day=stamp.slice(0,10);
    if (!ends.has(day)) {
      const session=calendar.session(day);
      ends.set(day, (session?.label ? session.endMins : 930)-1);
    }
    if (+stamp.slice(11,13)*60 + +stamp.slice(14,16)!==ends.get(day)) continue;
    const price=Number(raw);
    if (!Number.isFinite(price) || price<=0 || Date.parse(stamp)!==Number(epoch)*1000) continue;
    if (!Object.hasOwn(closes,day)) closes[day]=price;
    else if (closes[day]!==price) closes[day]=null;
  }
  return closes;
}
async function build(input,output) {
  const name=path.basename(input), [,symbol,from,to]=vm.runInContext('windowName',context).exec(name);
  const cycles=['NIFTY','SENSEX'].includes(symbol)?['WEEK','MONTH']:['MONTH'];
  const bytes=fs.readFileSync(input);
  const dates=new Set();
  for (const cycle of cycles) {
    const days=new Map(),members={};
    await context.readWindow({name,arrayBuffer:async()=>bytes},{symbol,cycle,from,to,start:'00:00',exit:'23:59',allMinutes:true},new Map(),days,false);
    for (const [day,bars] of days) {
      const encoded=[];
      for (const [t,bar] of bars) {
        const quotes=[];
        for (const [key,q] of bar.quotes) if (q) quotes.push([key,q.close,q.iv]);
        if (bar.spot || quotes.length) encoded.push([t,bar.spot,quotes]);
      }
      dates.add(day);
      members[day+'.json.gz']=new Uint8Array(gzipSync(JSON.stringify(encoded)));
    }
    const pack=context.fflate.zipSync(members,{level:0,mtime:new Date('2020-01-01T00:00:00Z')});
    fs.writeFileSync(path.join(output,cycle+'.zip'),pack);
  }
  const sorted=[...dates].sort();
  return {cycles,first:sorted[0]||null,last:sorted.at(-1)||null};
}
if (require.main===module) {
  const [mode,input,output]=process.argv.slice(2);
  Promise.resolve().then(()=>mode==='closes'?dailyCloses(input):build(input,output))
    .then(result=>process.stdout.write(JSON.stringify(result))).catch(e=>{console.error(e.message);process.exitCode=1;});
}
module.exports={build,dailyCloses};
