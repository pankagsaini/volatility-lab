import {WorkerEntrypoint} from 'cloudflare:workers';
import {captureChain,captureIndex,runMinute} from './capture.mjs';

// Private loopback calls isolate a slow index or a large chain from its peers.
export class Reader extends WorkerEntrypoint {
  async capture(symbol,slot,session) {
    return captureIndex(this.env,symbol,slot,session,(...args)=>this.ctx.exports.Reader.chain(...args));
  }
  async chain(symbol,expiry,slot,session) {
    return captureChain(this.env,symbol,expiry,slot,session);
  }
}

export default {
  async scheduled(event,env,ctx) {
    event.noRetry();
    await runMinute(env,event.scheduledTime,(...args)=>ctx.exports.Reader.capture(...args));
  },
  fetch() { return new Response(null,{status:404}); }
};
