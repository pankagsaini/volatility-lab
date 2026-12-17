import {dateIST,get,minute,put,symbols} from './archive.mjs';

const forecasts=['live_state.json','index-research.json'];
const snapshots=['latest-snapshot.json','secondary-latest-snapshot.json'];
const closing='eod-chains.json';
const host='https://volatilitylab.in/';

export async function publication(file,day,hours,now,request=(url,init)=>fetch(url,init)) {
  if(![...forecasts,...snapshots,closing].includes(file))return false;
  const response=await request(host+file,{redirect:'manual',signal:AbortSignal.timeout(12000)});
  if(!response.ok)return false;
  const index=snapshots.indexOf(file);
  if(index>=0) {
    // Large chains follow the metadata. Read just the dated header, never archive it here.
    const reader=response.body.getReader();
    const decoder=new TextDecoder();
    let header='';
    try {
      while(header.length<8192) {
        const {done,value}=await reader.read();
        if(done)break;
        header+=decoder.decode(value.subarray(0,8192-header.length),{stream:true});
        if(/"retrieved_at"\s*:\s*"[^"]+"/.test(header))break;
      }
    }finally{await reader.cancel();}
    const field=k=>new RegExp('"'+k+'"\\s*:\\s*"([^"]+)"').exec(header)?.[1];
    const at=Date.parse(field('retrieved_at'));
    const end=index===0?hours.NFO.at(-1)[1]:Math.min(hours.NFO.at(-1)[1],hours.BFO.at(-1)[1]);
    return field('provider')==='Upstox' && field('mode')==='snapshot' && field('status')==='complete' &&
      field('day')===day && at>=end-30*minute && at<=now && dateIST(at)===day;
  }
  const data=await response.json();
  if(file===closing)return symbols.every(s=>data.indices?.[s]?.day===day && Object.keys(data.indices[s].contracts||{}).length>0);
  if(file===forecasts[0])return symbols.slice(0,2).every(s=>data.forecasts?.[s]?.training_through===day);
  return symbols.slice(2).every(s=>data.indices?.[s]?.forecast?.training_through===day);
}

export async function checkPublication(db,day,hours,now,runner){
  // Allow the two routine evening builds to finish. Check the exchange file
  // later as NSE can publish after the first successful Pages deployment.
  const close=Math.max(hours.NFO.at(-1)[1],hours.BFO.at(-1)[1]);
  const due=Math.max(Date.parse(day+'T19:30:00+05:30'),close+3*60*minute);
  const final=Math.max(Date.parse(day+'T22:30:00+05:30'),due);
  if(now<due)return [];
  const key='publication/'+day;
  const previous=await get(db,key);
  const all=now>=final;
  if(previous&&previous.all===all&&(!previous.bad.length||now-previous.at<15*minute))return previous.bad;
  const files=[...forecasts,...snapshots,...(all?[closing]:[])];
  const result=await Promise.allSettled(files.map(file=>runner.publication(file,day,hours,now)));
  const bad=files.filter((_,i)=>!result[i].value);
  await put(db,key,{at:now,bad,all});
  return bad;
}
