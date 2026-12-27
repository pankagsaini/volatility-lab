import {archiveWarning,backlog} from './backlog.mjs';
import { WorkerEntrypoint } from 'cloudflare:workers';
import {clock,dailyRows,dateIST,get,minute,put,symbols} from './archive.mjs';
import {checkPublication,publication} from './publication.mjs';
import {archive,part,prefix,writeIndex} from './transfer.mjs';
import {DriveFailure,TemporaryDriveError,temporaryDriveStatus} from './drive.mjs';
import {captureStatus,heartbeat,inspect,checkDesk,siteAvailable,sessionDue} from './monitor.mjs';

import {verifyClose} from './health.mjs';

import {readback,readMedia} from './readback.mjs';

const safeReadbackStages=new Set([
  'validation','deadline','content_range','content_length','size','checksum',
  'listing','metadata','missing_file','token','folder','timeout',
  'http_401','http_403','http_404','http_429','http_500','http_502','http_503','http_504',
  'http_4xx','http_5xx','http_other','other'
]);
function readbackStage(error){
  if(error instanceof TemporaryDriveError)return 'http_'+error.code;
  if(error?.name==='TimeoutError' || error?.name==='AbortError')return 'timeout';
  const msg=String(error?.message||'');
  const tagged=msg.match(/readback_([a-z0-9_]+)/)?.[1];
  if(tagged && safeReadbackStages.has(tagged))return tagged;
  if(msg.startsWith('Drive renewal failed'))return 'token';
  if(msg==='Folder privacy' || msg==='Unexpected Drive permission' || msg==='Bad folder')return 'folder';
  if(error instanceof DriveFailure && safeReadbackStages.has(error.stage))return error.stage;
  return 'other';
}

// Bind only this entrypoint to maintenance. It cannot upload, choose a
// folder, return file contents or reveal the Drive session.
export class ArchiveReadback extends WorkerEntrypoint {
  async verify(bundle){
    try{
      return await readback(this.env.DRIVE,bundle,(...args)=>this.ctx.exports.Task.media(...args));
    }catch(error){
      console.warn(JSON.stringify({
        event:'archive_readback_failed',
        symbol:symbols.includes(bundle?.symbol)?bundle.symbol:'unknown',
        t:Number.isSafeInteger(bundle?.t)?bundle.t:null,
        stage:readbackStage(error)
      }));
      return null;
    }
  }
}

export class Task extends WorkerEntrypoint {
  async media(...args){return readMedia(...args);}
  async archive(symbol,day,hours,auth,now,limit) {
    // RPC exceptions lose their native class. Return a label across each
    // boundary but still reject the first bad part before any cursor update.
    const send=async(...args)=>{
      const value=await this.ctx.exports.Task.part(...args);
      if(value?.archiveFailure)throw new DriveFailure(value.archiveFailure,'Archive part failed');
      return value;
    };
    try{return await writeIndex(this.env[symbol],symbol,day,hours,auth,now,limit,send);}
    catch(error){
      if(error instanceof DriveFailure)return {archiveFailure:error.stage};
      throw error;
    }
  }
  async part(...args) {return part(this.env,...args);}
  async inspect(symbol,day,hours,now) {
    const rows=await dailyRows(this.env[symbol],['listed/'+day,prefix+day]);
    const {ok}=await inspect(this.env,symbol,day,hours,now,rows('listed/'+day));
    const state=rows(prefix+day);
    return {ok,cursor:state?{next:state.next,done:state.done}:null};
  }
  async desk(group,now) {
    const relay=group==='primary'?this.env.PRIMARY_STATUS:this.env.SECONDARY_STATUS;
    return checkDesk(relay,group,now,undefined,true);
  }
  async publication(...args) {return publication(...args);}
}

export default {
  async scheduled(event,env,ctx) {
    event.noRetry();
    const now=Math.floor(event.scheduledTime/minute)*minute,day=dateIST(now),hhmm=clock(now),runner=ctx.exports.Task;
    // A delayed invocation must not claim a new lease, publish a stale OK,
    // or begin a catch-up request after the safe window has closed.
    const actual=Date.now();
    if(!Number.isSafeInteger(now)||actual<now||actual>=now+minute)return;
    const findings=[];
    const cursors=new Map();
    const evening=hhmm>='1930'||hhmm<'0830';
    const targetDay=hhmm>='1930'?day:dateIST(now-86400000);
    const keys=['hours/'+day,'partial-hours/'+day,'continuity/backlog'];
    if(evening){
      if(targetDay!==day)keys.push('hours/'+targetDay);
      keys.push('model-check/'+targetDay,'publication/'+targetDay);
    }
    let active=[],window,read;
    try {
      try{
        read=await dailyRows(env.NIFTY,keys);
        window=read('hours/'+day)||read('partial-hours/'+day);
      }catch{
        // Keep the source checks and independent export alive on a failed
        // grouped lookup. A recovered clock must not hide the read failure.
        read=undefined;
        findings.push('status unavailable');
        window=await get(env.NIFTY,'hours/'+day)||await get(env.NIFTY,'partial-hours/'+day);
      }
      if(window){
        for(const k of ['NFO','BFO'])if(!window[k]?.length)findings.push(k+' hours absent');
        const target=now-2*minute;
        active=symbols.filter(s=>window[s==='SENSEX'?'BFO':'NFO']?.some(([a,b],i,list)=>target>=a&&
          (target<b || target===b&&i===list.length-1)));
        const records=await Promise.allSettled(active.map(s=>runner.inspect(s,day,window,now)));
        for(const [i,r] of records.entries()) {
          if(r.status!=='fulfilled'||!r.value.ok)findings.push(active[i]+' capture');
          if(r.status==='fulfilled' && r.value.cursor!==undefined)cursors.set(active[i],r.value.cursor);
        }
        if(active.length && now/minute%3===0){
          const checks=['primary','secondary','pankagsaini.github.io/lab'];
          const results=await Promise.allSettled(checks.map((k,i)=>i<2?runner.desk(k,Date.now()):siteAvailable(k)));
          const bad=checks.flatMap((k,i)=>results[i].value===true?[]:[k+(results[i].value==='runtime'?' runtime':'')]);
          await put(env.NIFTY,'desk/'+day,{at:now,bad});
          if(bad.length)findings.push('check '+bad.join(','));
        }else if(active.length){
          const desk=await get(env.NIFTY,'desk/'+day);
          if(desk?.bad?.length && now-desk.at<=4*minute)findings.push('check '+desk.bad.join(','));
        }
      } else if(hhmm>='0917' && hhmm<'1548' && await sessionDue(day)){
        findings.push('exchange clock absent');
      }
    }catch{findings.push('schedule or status unavailable');}
    let outcome='idle',retry=false;
    try{
      // Never spend the recovery budget during a current capture window.
      const afterHours=!active.length && (hhmm<'0830'||hhmm>='1600') &&
        !Object.values(window||{}).some(periods=>periods.some(([a,b])=>a<=now&&now<=b+2*minute));
      if(afterHours && day>=env.START_DAY){
        const {snapshot,job}=await backlog(env,day,now,read);
        const warning=archiveWarning(snapshot);
        if(warning)findings.push(warning);
        // Reserve a check slot every 15 minutes for delayed publication and
        // closing evidence even if a provider remains down for many days.
        const reserve=(hhmm>='1930'||hhmm<'0830') && now/minute%15===0;
        if(job&&!reserve)outcome=await archive(env,runner,job.day,job.hours,now,true);
        else if(job&&!warning)findings.push('archive pending');
      }else{
        if(window&&day>=env.START_DAY){
          const catchUp=!active.length && ['BFO','NFO'].every(k=>now>window[k]?.at(-1)?.[1]+2*minute);
          outcome=await archive(env,runner,day,window,now,catchUp,cursors);
        }
        const warning=archiveWarning(read?read('continuity/backlog'):await get(env.NIFTY,'continuity/backlog'));
        if(warning)findings.push(warning);
      }
    }catch(error){
      const safe=/^(?:Drive [0-9]{3}|Drive renewal failed [0-9]{3}|Drive archive failed|Folder privacy|Unexpected Drive permission|Invalid cursor|Missing segment|Drive absent|Bad folder|Invalid evidence)$/;
      const reason=safe.test(error?.message)?error.message:{type:error.name,frames:[...String(error.stack).matchAll(/(?:worker\.js|\.mjs):(\d+):(\d+)/g)].slice(0,5).map(m=>m[1]+':'+m[2]),
        hints:['JSON','property','binding','fetch','undefined','Illegal invocation','not a function','network','D1','abort','timeout','timed out','request','parse','redirect','SSL','quota','memory'].filter(k=>String(error.message).includes(k))};
      outcome='failed';
      try{await put(env.NIFTY,'continuity/last-reason',{at:now,reason});}catch{findings.push('status unavailable');}
      // The next market tick already retries uncommitted blocks. Only defer a
      // first isolated Drive response between healthy, consecutive checks.
      if(error instanceof TemporaryDriveError && temporaryDriveStatus(error.code) &&
        env.HEARTBEAT && active.length && !captureStatus({findings}).findings.length && Date.now()<now+minute &&
        ['NFO','BFO'].every(k=>window[k]?.some(([a,b])=>a<=now && now+minute<=b))){
        try{
          const previous=await get(env.NIFTY,'continuity/status');
          const warning=archiveWarning(await get(env.NIFTY,'continuity/backlog'));
          if(warning)findings.push(warning);
          retry=!warning && previous?.at===now-minute && !previous.retryAt &&
            ['current','exported'].includes(previous.archive) &&
            Array.isArray(previous.findings) && !previous.findings.length;
        }catch{findings.push('status unavailable');}
      }
      findings.push('archive pending');
    }
    if(!active.length && outcome!=='exported' && outcome!=='failed' && evening){
      try{
        const hours=targetDay===day?window:read?read('hours/'+targetDay):await get(env.NIFTY,'hours/'+targetDay);
        if(hours && targetDay>=env.START_DAY){
          findings.push(...await verifyClose(env.NIFTY,targetDay,hours,now,read));
          const bad=await checkPublication(env.NIFTY,targetDay,hours,now,runner,read);
          if(bad.length)findings.push('publication behind '+bad.join(','));
        }
      }catch{findings.push('publication unavailable');}
    }
    const status=captureStatus({at:now,active:active.length,archive:outcome,findings});
    if(!env.HEARTBEAT)status.findings.push('monitor unconfigured');
    if(retry && status.findings.length===1 && status.findings[0]==='archive pending')status.retryAt=now+minute;
    try{
      const saved=await put(env.NIFTY,'continuity/status',status);
      // Never send OK while a block is outstanding. Missing heartbeat
      // supervision stays independent if the next scheduled tick disappears.
      if(status.retryAt && saved?.meta?.changes===1 && Date.now()<status.retryAt)return;
    }catch{status.findings.push('status unavailable');}
    await heartbeat(env,status);
    if(status.findings.length)throw Error('Review daily status');
  },
  fetch(){return new Response(null,{status:404});}
};
