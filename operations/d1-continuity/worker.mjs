import { WorkerEntrypoint } from 'cloudflare:workers';
import {clock,dateIST,get,minute,put,schedule,symbols} from './archive.mjs';
import {checkPublication,publication} from './publication.mjs';
import {archive,part,writeIndex} from './transfer.mjs';
import {heartbeat,inspect,compare,checkDesk,siteAvailable,sessionDue} from './monitor.mjs';

import {opening,closing,verifyClose} from './health.mjs';

export class Task extends WorkerEntrypoint {
  async archive(symbol,day,hours,auth,now,limit) {
    return writeIndex(this.env[symbol],symbol,day,hours,auth,now,limit,(...args)=>this.ctx.exports.Task.part(...args));
  }
  async part(...args) {return part(this.env,...args);}
  async inspect(symbol,day,hours,now) {
    return inspect(this.env,symbol,day,hours,now);
  }
  async desk(group,now) {
    const relay=group==='primary'?this.env.PRIMARY_STATUS:this.env.SECONDARY_STATUS;
    return checkDesk(relay,group,now,undefined,true);
  }
  async publication(...args) {return publication(...args);}
  async probe(symbol,day,connect) {return compare(this.env,symbol,day,connect?'connect':'ticks');}
  async closing(symbol,day,end) {return closing(this.env,symbol,day,end);}
  async compare(symbol,day) {return compare(this.env,symbol,day);}
}

export default {
  async scheduled(event,env,ctx) {
    event.noRetry();
    const now=Math.floor(event.scheduledTime/minute)*minute,day=dateIST(now),hhmm=clock(now),runner=ctx.exports.Task;
    const findings=[];
    let active=[],window;
    try {
      window=await get(env.NIFTY,'hours/'+day);
      window ||= await get(env.NIFTY,'partial-hours/'+day);
      if(window){
        for(const k of ['NFO','BFO'])if(!window[k]?.length)findings.push(k+' hours absent');
        const target=now-2*minute;
        active=symbols.filter(s=>window[s==='SENSEX'?'BFO':'NFO']?.some(([a,b],i,list)=>target>=a&&
          (target<b || target===b&&i===list.length-1)));
        const records=await Promise.allSettled(active.map(s=>runner.inspect(s,day,window,now)));
        for(const [i,r] of records.entries()) {
          if(r.status!=='fulfilled'||!r.value.ok)findings.push(active[i]+' capture');
        }
        if(active.length && now/minute%3===0){
          const checks=['primary','secondary','volatilitylab.in','live.volatilitylab.in'];
          const results=await Promise.allSettled(checks.map((k,i)=>i<2?runner.desk(k,Date.now()):siteAvailable(k)));
          const bad=checks.flatMap((k,i)=>results[i].value===true?[]:[k+(results[i].value==='runtime'?' runtime':'')]);
          await put(env.NIFTY,'desk/'+day,{at:now,bad});
        }
        const desk=await get(env.NIFTY,'desk/'+day);
        if(active.length && desk?.bad?.length && now-desk.at<=4*minute)findings.push('check '+desk.bad.join(','));
        if(Object.values(window).some(periods=>periods.some(([a,b])=>now>=a-2*minute&&now<b))){
          findings.push(...await opening(env.NIFTY,day,window,now,runner));
        }
        // Only compare in memory, after the two source clocks have advanced.
        const streaming=active.filter(s=>{
          const {cutoff,slots}=schedule(window,day,s);
          return now<cutoff && slots.includes(now);
        });
        if(streaming.length && now/minute%5===0){
          await new Promise(r=>setTimeout(r,7000));
          const probe=await Promise.allSettled(streaming.map(s=>runner.compare(s,day)));
          const bad=streaming.filter((_,i)=>probe[i].status!=='fulfilled'||probe[i].value!=='matched');
          await put(env.NIFTY,'comparison/'+day,{at:now,checked:streaming.length,unverified:bad});
        }
        const prior=await get(env.NIFTY,'comparison/'+day);
        if(streaming.length && prior?.unverified?.length && now-prior.at<=6*minute)findings.push('Nubra '+prior.unverified.join(','));
      } else if(hhmm>='0917' && hhmm<'1548' && await sessionDue(day)){
        findings.push('exchange clock absent');
      }
    }catch{findings.push('schedule or status unavailable');}
    let outcome='idle';
    try{
      if(window&&day>=env.START_DAY) {
        const catchUp=!active.length && ['BFO','NFO'].every(k=>now>window[k]?.at(-1)?.[1]+2*minute);
        outcome=await archive(env,runner,day,window,now,catchUp);
      }
      // Catch up only outside the capture window and while D1 retains
      // raw payloads. A missed overnight run gets another chance.
      if(!active.length && outcome!=='exported' && (hhmm<'0830'||hhmm>='1600')){
        for(let offset=4;offset>0;offset--){
          const priorDay=dateIST(now-offset*86400000);
          if(priorDay<env.START_DAY)continue;
          const prior=await get(env.NIFTY,'hours/'+priorDay);
          if(!prior)continue;
          const result=await archive(env,runner,priorDay,prior,now,true);
          if(result==='exported'){outcome=result;break;}
        }
      }
    }catch(error){
      const safe=/^(?:Drive [0-9]{3}|Drive renewal failed [0-9]{3}|Drive archive failed|Folder privacy|Unexpected Drive permission|Invalid cursor|Missing segment|Drive absent|Bad folder|Invalid evidence)$/;
      const reason=safe.test(error?.message)?error.message:{type:error.name,frames:[...String(error.stack).matchAll(/(?:worker\.js|\.mjs):(\d+):(\d+)/g)].slice(0,5).map(m=>m[1]+':'+m[2]),
        hints:['JSON','property','binding','fetch','undefined','Illegal invocation','not a function','network','D1','abort','timeout','timed out','request','parse','redirect','SSL','quota','memory'].filter(k=>String(error.message).includes(k))};
      await put(env.NIFTY,'continuity/last-reason',{at:now,reason});
      findings.push('archive pending');
    }
    if(!active.length && outcome!=='exported' && (hhmm>='1930'||hhmm<'0830')){
      try{
        const target=hhmm>='1930'?day:dateIST(now-86400000);
        const hours=target===day?window:await get(env.NIFTY,'hours/'+target);
        if(hours && target>=env.START_DAY){
          findings.push(...await verifyClose(env.NIFTY,target,hours,now,runner));
          const bad=await checkPublication(env.NIFTY,target,hours,now,runner);
          if(bad.length)findings.push('publication behind '+bad.join(','));
        }
      }catch{findings.push('publication unavailable');}
    }
    const status={at:now,active:active.length,archive:outcome,findings};
    await put(env.NIFTY,'continuity/status',status);
    await heartbeat(env,status);
    if(findings.length)throw Error('Review daily status');
  },
  fetch(){return new Response(null,{status:404});}
};
