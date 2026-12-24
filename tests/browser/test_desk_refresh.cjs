const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const root=path.resolve(__dirname,'../..'),html=fs.readFileSync(path.join(root,'docs/index.html'),'utf8');
const start=html.indexOf('      async function refreshDesk() {');
assert(start>=0);
const elements=new Map();
const element=id=>{if(!elements.has(id))elements.set(id,{textContent:'',disabled:false,attributes:{},setAttribute(k,v){this.attributes[k]=v;}});return elements.get(id);};
const context=vm.createContext({Date,console,document:{getElementById:element},manualRefreshInFlight:false,lastCloudRefresh:{kind:'idle'}});
vm.runInContext(html.slice(start,html.indexOf('\n      }',start)+8),context);
async function verify(kind,forecastKind,expected) {
  context.syncLiveCloudSnapshot=async()=>{context.lastCloudRefresh={kind};return kind==='updated';};
  context.refreshPublications=async()=>[{kind:forecastKind}];
  context.activeSymbol='NIFTY';
  await context.refreshDesk();
  assert.match(element('refreshStatus').textContent,expected);
  assert.equal(element('syncDesk').disabled,false);
  assert.equal(element('syncDesk').attributes['aria-busy'],'false');
  assert.equal(element('refreshButtonLabel').textContent,'Refresh');
}
(async()=>{
 await verify('updated','unchanged',/Market data updated/);
 await verify('unchanged','unchanged',/No newer market capture available/);
 await verify('older','unchanged',/latest accepted snapshot retained/);
 await verify('unavailable','unchanged',/Market refresh failed/);
 await verify('unchanged','unavailable',/Forecast refresh unavailable/);
 await verify('unchanged','updated',/Forecasts updated/);
 // A retained forecast can coexist with a freshly published 15:15 history.
 const original = {NIFTY:{source:'upstox_live',through:'2026-11-12',observations:[],norms:{}}};
 const published = {surface_history:original,surface_published_at:'2026-11-12T18:00:00+05:30'};
 const live = vm.createContext({window:{VL_PUBLIC_STATE:published},document:{hidden:false},Date,AbortSignal,
   renderActiveOptionsTab:()=>{},fetch:async()=>({ok:true,json:async()=>incoming})});
 const fn=html.indexOf('      async function refreshPublishedForecasts() {');
 vm.runInContext(html.slice(fn,html.indexOf('\n      }',fn)+8),live);
 let incoming={};
 assert.equal((await live.refreshPublishedForecasts()).kind,'unchanged');
 assert.equal(published.surface_history,original,'Missing optional publication retains the previous dated history');
 const newer={surface_published_at:'2026-11-13T18:00:00+05:30',
   surface_history:{NIFTY:{...original.NIFTY,through:'2026-11-13'}}};
 incoming=newer;
 assert.equal((await live.refreshPublishedForecasts()).surfaceUpdated,true);
 assert.equal(published.surface_history.NIFTY.through,'2026-11-13');
 incoming={surface_published_at:'2026-11-11T18:00:00+05:30',surface_history:original};
 await live.refreshPublishedForecasts();
 assert.equal(published.surface_history.NIFTY.through,'2026-11-13');
 let release,calls=0;
 context.syncLiveCloudSnapshot=()=>{calls++;return new Promise(resolve=>{release=resolve;});};
 const first=context.refreshDesk();
 assert.equal(element('syncDesk').disabled,true);
 assert.equal(element('syncDesk').attributes['aria-busy'],'true');
 assert.match(element('refreshStatus').textContent,/Checking/);
 await context.refreshDesk();assert.equal(calls,1,'Double clicks share one manual refresh');
 context.lastCloudRefresh={kind:'unavailable',timedOut:true};release(false);await first;
 assert.match(element('refreshStatus').textContent,/timed out/);
 context.syncLiveCloudSnapshot=async()=>{throw new Error('network failure');};
 await context.refreshDesk();assert.equal(element('syncDesk').disabled,false,'Rejected requests cannot leave the button stuck');
 assert.match(element('refreshStatus').textContent,/refresh (failed|timed out)/);
 let hiddenPanel=true,now=100000,marketCalls=0,closingCalls=0;
 const poll=vm.createContext({Date:{now:()=>now},document:{hidden:false,getElementById:()=>({classList:{contains:()=>hiddenPanel}})},
   getMarketSessionState:()=>({isOpen:true,day:'2026-11-19',mins:560}),TradingSessions:{session:()=>({endMins:930})},
   loadedCloudCapture:true,liveSnapshotRequest:null,loadPricingInputs:async()=>{},syncLiveCloudSnapshot:()=>marketCalls++,
   refreshClosingRisk:()=>closingCalls++});
 const pollStart=html.indexOf('      let lastMarketPoll');
 assert(pollStart>0);vm.runInContext(html.slice(pollStart,html.indexOf('      function initVolatilityLabDesk()',pollStart)),poll);
 for(let i=0;i<4;i++){now+=30000;poll.pollMarketDesk();}
 assert.equal(marketCalls,0);hiddenPanel=false;poll.document.hidden=true;poll.pollMarketDesk(true);await Promise.resolve();assert.equal(marketCalls,0);
 poll.document.hidden=false;poll.pollMarketDesk(true);poll.pollMarketDesk();await new Promise(r=>setImmediate(r));assert.equal(marketCalls,1);
 now+=30000;poll.liveSnapshotRequest={};poll.pollMarketDesk(true);await Promise.resolve();assert.equal(marketCalls,1);
 poll.liveSnapshotRequest=null;poll.pollMarketDesk();await new Promise(r=>setImmediate(r));assert.equal(marketCalls,2);
 poll.getMarketSessionState=()=>({isOpen:false,day:'2026-11-19',mins:940});hiddenPanel=true;poll.pollMarketDesk();assert.equal(closingCalls,0);
 hiddenPanel=false;poll.pollMarketDesk(true);poll.pollMarketDesk();assert.equal(closingCalls,1);
 now+=30000;poll.pollMarketDesk(true);assert.equal(marketCalls,3,'Returning after close fetches the final capture even after an intraday capture was loaded');
 now+=120000;poll.document.hidden=true;poll.pollMarketDesk();assert.equal(closingCalls,1);
 // Replay a visible tab opened at arbitrary seconds. The publisher becomes
 // readable around :52, before a :35 quote reaches its 60-second age limit.
 assert(html.includes('setInterval(pollPublicationWindow, 2000)'));
 poll.document.hidden=false;
 poll.getMarketSessionState=()=>({isOpen:true,day:'2026-11-19',mins:560});
 let seed=1;
 for(let phase=0;phase<60000;phase+=500){
   const primary=[],secondary=[];
   let last=-Infinity;
   poll.IndexPilot={refresh(){if(now-last>=30000){last=now;secondary.push(now);}}};
   poll.syncLiveCloudSnapshot=()=>primary.push(now);
   const base=(Math.ceil(now/60000)+1)*60000;
   now=base+phase;poll.pollMarketDesk(true);
   for(let i=1;i<1800;i++){
     seed=seed*16807%2147483647;
     now=base+phase+2000*i+(seed%301);
     poll.pollPublicationWindow();
   }
   for(const stamps of [primary,secondary]){
     assert(stamps.every((t,i)=>!i||t-stamps[i-1]>=30000),'Respect the existing throttle');
     for(let i=2;i<=59;i++){
       const minute=base+i*60000;
       assert(stamps.some(t=>t>=minute+52000&&t<minute+60000),'Read the new minute after publication');
     }
   }
   poll.document.hidden=true;now=base+61*60000+55000;
   const before=primary.length+secondary.length;poll.pollPublicationWindow();
   assert.equal(primary.length+secondary.length,before);
   poll.document.hidden=false;
 }
 console.log('Refresh UI passed: updated, unchanged, failure, timeout, forecast status and concurrent clicks.');
})().catch(error=>{console.error(error);process.exitCode=1;});
