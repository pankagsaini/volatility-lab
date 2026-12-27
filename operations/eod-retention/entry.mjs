import {WorkerEntrypoint} from 'cloudflare:workers';
import {maintain,target,loadProof,comparePart} from './worker.mjs';

export class Maintenance extends WorkerEntrypoint {
  async run(event,lane) {
    return maintain(this.env,event,Date.now(),lane,Date.now,this.ctx.exports.ArchiveProof);
  }
}

export class ArchiveProof extends WorkerEntrypoint {
  async load(symbol,day) {
    return loadProof(this.env,symbol,day);
  }
  async compare(info) {
    return comparePart(this.env,info);
  }
}

export default {
  async scheduled(event,env,ctx){
    event.noRetry();
    if(env.MODE!=='cleanup' || !target(event,Date.now()))return;
    const tick={scheduledTime:event.scheduledTime,cron:event.cron};
    // Run lanes sequentially so both do not burst OAuth and Drive reads together.
    const results=[];
    for(const lane of [0,1]){
      try{results.push({status:'fulfilled',value:await ctx.exports.Maintenance.run(tick,lane)});}
      catch(reason){results.push({status:'rejected',reason});}
    }
    if(results.some(r=>r.status!=='fulfilled'||r.value==='held'||r.value==='archive hold'))throw Error('Retention paused');
  },
  fetch(){return new Response(null,{status:404});}
};
