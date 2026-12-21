import {WorkerEntrypoint} from 'cloudflare:workers';
import {maintain,target} from './worker.mjs';

export class Maintenance extends WorkerEntrypoint {
  async run(event,lane) {
    return maintain(this.env,event,Date.now(),lane,Date.now);
  }
}

export default {
  async scheduled(event,env,ctx){
    event.noRetry();
    if(env.MODE!=='cleanup' || !target(event,Date.now()))return;
    const tick={scheduledTime:event.scheduledTime,cron:event.cron};
    const results=await Promise.allSettled([0,1].map(lane=>ctx.exports.Maintenance.run(tick,lane)));
    if(results.some(r=>r.status!=='fulfilled'||r.value==='held'))throw Error('Retention paused');
  },
  fetch(){return new Response(null,{status:404});}
};
