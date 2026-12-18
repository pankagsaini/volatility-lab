import {dateIST,get,minute,put,symbols} from './archive.mjs';

// Keep diagnostic counts only. Never persist a live Nubra message.
export function streamTest(symbol,day){
  let spot=0,call=0,put=0,front,strike,spots=0,pairs=0;
  return (frame,now)=>{
    if(frame){
      const fresh=t=>Number.isSafeInteger(t)&&t<=now+1000&&now-t<=6000&&dateIST(t)===day;
      if(frame.symbol!==symbol||frame.source!=='Nubra'||frame.day!==day||frame.mode!=='live'||
        !fresh(frame.asof)||!fresh(frame.spotAt)||!(frame.spot>0&&frame.front>day))return;
      const row=frame.rows?.find(r=>r.expiry===frame.front);
      if(!Number.isFinite(row?.atm)||row.atm<=0)return;
      if(front!==frame.front||strike!==row.atm){
        front=frame.front;strike=row.atm;spots=pairs=spot=call=put=0;
      }
      const atm=row?.chain?.find(([k])=>k===row.atm);
      const c=atm?.[1],p=atm?.[2];
      if(!(c?.iv>0&&p?.iv>0&&fresh(c.statsAt)&&fresh(p.statsAt)&&
        Math.abs((c.iv+p.iv)/2-row.iv)<1e-6))return;
      const times=[frame.spotAt,c.statsAt,p.statsAt];
      if(Math.max(...times)-Math.min(...times)>3000)return;
      // Both sides must advance. A repeated websocket frame is not a tick.
      if(frame.spotAt>spot&&c.statsAt>call&&p.statsAt>put){
        spot=frame.spotAt;call=c.statsAt;put=p.statsAt;spots++;pairs++;
      }
      if(spots<2||pairs<2)return;
    }
    return {spots,pairs,ok:spots>=2&&pairs>=2};
  };
}

export function closeQuality(data,symbol,day,dates,end){
  const expected=dates.filter(d=>d>day);
  const valid=data?.source==='Nubra'&&data.kind==='capture'&&data.symbol===symbol&&data.day===day&&data.close===end;
  const missing=expected.filter(d=>{
    const r=valid&&data.rows?.[d];
    const atm=r?.chain?.find(([k])=>k===r.atm);
    return !(r?.spot>0&&r.at>=end-5*minute&&r.at<=end&&atm?.[1]?.[0]>0&&atm?.[2]?.[0]>0);
  });
  return {ok:expected.length>0&&!missing.length,expected:expected.length,missing};
}

export async function closing(env,symbol,day,end){
  const dates=await get(env[symbol],'listed/'+day);
  const resp=await fetch('https://live.volatilitylab.in/close?symbol='+symbol+'&day='+day,
    {redirect:'manual',signal:AbortSignal.timeout(8000)});
  return closeQuality(resp.ok?await resp.json():null,symbol,day,dates,end);
}

export function modelReview(models,day){
  return symbols.filter(s=>{
    const m=models?.indices?.[s],age=(Date.parse(day)-Date.parse(m?.through))/86400000;
    return !(age>=0&&age<=90&&m.variance?.length===375&&m.variance.every(v=>Number.isFinite(v)&&v>0));
  });
}

export async function verifyClose(db,day,hours,now,runner){
  const key='close-check/'+day;
  const end=s=>hours[s==='SENSEX'?'BFO':'NFO']?.at(-1)?.[1];
  if(!symbols.every(s=>end(s)+10*minute<=now))return [];
  const saved=await get(db,key);
  if(saved&&(!saved.bad.length||now-saved.at<30*minute))return saved.bad;
  const result=await Promise.allSettled(symbols.map(s=>runner.closing(s,day,end(s))));
  const quality=Object.fromEntries(symbols.map((s,i)=>[s,result[i].value||{ok:false}]));
  const bad=symbols.filter(s=>!quality[s].ok).map(s=>'Nubra close '+s);
  try{
    const r=await fetch('https://volatilitylab.in/expiry-volatility-models.json',{signal:AbortSignal.timeout(8000)});
    if(!r.ok)throw Error();
    bad.push(...modelReview(await r.json(),day).map(s=>'0DTE profile '+s));
  }catch{bad.push('model review unavailable');}
  await put(db,key,{at:now,quality,bad});
  return bad;
}

export async function opening(db,day,hours,now,runner){
  // Check publisher connectivity separately from live quotes. No pre-open
  // prices are required. Confirm advancing ticks two minutes after open.
  const start=s=>hours[s==='SENSEX'?'BFO':'NFO']?.[0]?.[0];
  const key='opening/'+day;
  const state=await get(db,key)||{checks:{}};
  const first=Math.min(...symbols.map(start).filter(Number.isFinite));
  if(now<first-2*minute)return [];
  if(now<first){
    if(!state.connected){
      const s=symbols.find(x=>start(x)===first);
      const result=await runner.probe(s,day,true).catch(()=>null);
      state.connected=result?.connected===true;
      state.at=now;
      await put(db,key,state);
    }
    return now===first-minute&&!state.connected?['Nubra publisher absent']:[];
  }
  const due=symbols.filter(s=>now>=start(s)+2*minute&&now<hours[s==='SENSEX'?'BFO':'NFO'].at(-1)[1]);
  const pending=due.filter(s=>!state.checks[s]?.ok&&(!state.checks[s]||now-state.checks[s].at>=5*minute));
  if(pending.length){
    const probes=await Promise.allSettled(pending.map(s=>runner.probe(s,day,false)));
    pending.forEach((s,i)=>{
      const prior=state.checks[s];
      state.checks[s]={at:now,attempts:(prior?.attempts||0)+1,first:prior?.first??now,
        ...(probes[i].value||{ok:false,reason:'unavailable'})};
    });
    await put(db,key,state);
  }
  return due.filter(s=>!state.checks[s]?.ok).map(s=>'Nubra startup '+s);
}
