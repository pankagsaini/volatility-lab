import {WorkerEntrypoint} from 'cloudflare:workers';
import {chainAt,latest,route} from './latest.mjs';

export class Chain extends WorkerEntrypoint {
  async serve(...args){return chainAt(this.env,...args);}
}
export default {
  async fetch(request,env,ctx){
    const symbol=route(request);
    if(!symbol)return new Response(null,{status:404});
    const headers={'access-control-allow-origin':'https://volatilitylab.in',
      'content-type':'application/json','x-content-type-options':'nosniff','x-robots-tag':'noindex'};
    try {
      const cache=caches.default;
      const cached=await cache.match(request.url);
      if(cached)return cached;
      const text=await latest(env,symbol,(...args)=>ctx.exports.Chain.serve(...args));
      // Coalesce viewers within a POP until just before the next normal
      // receipt. Avoid repeated decompression for a completed minute.
      const age=Math.max(0,Math.floor((Date.now()-Number(/"slot":(\d+)/.exec(text)?.[1]))/1000));
      const ttl=age>=120 ? 30 : Math.min(45,Math.max(5,85-age));
      const response=new Response(text,{headers:{...headers,'cache-control':'public, max-age='+ttl}});
      ctx.waitUntil(cache.put(request.url,response.clone()));
      return response;
    } catch {
      return new Response(null,{status:503,headers:{...headers,'cache-control':'no-store'}});
    }
  }
};
