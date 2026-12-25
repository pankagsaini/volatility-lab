// Replay the shipped page with a controlled clock, storage and transport.
// Keep the real normalization, source selection, badge and 0DTE desks.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const read=file=>fs.readFileSync(path.join(__dirname,'../../docs',file),'utf8');
const html=read('index.html');
const ist=(time,day='2026-12-23')=>Date.parse(day+'T'+time+'+05:30');
const iso=t=>new Date(t).toISOString();
const wait=()=>new Promise(resolve=>setImmediate(resolve));
const quoteSnapshot=require('./fixtures/quote-snapshot.cjs');
let now;
const report=(...args)=>quoteSnapshot(now,...args);
function d1(report) {
  return Object.fromEntries(Object.entries(report.catalogue.indices).map(([symbol,meta])=>[symbol,{
    schema:1,via:'Cloudflare',day:report.day,slot:Math.floor(now/60000)*60000,symbol,session:report.exchange_session.exchanges.NFO,
    expiries:meta.option_expiries,futures:[],records:report.records.filter(r=>r.label.startsWith(symbol+'|')),quotes:report.records[0]
  }]));
}
async function boot(feed,storage=new Map()) {
  const nodes={},events={},ticks={},alarms=new Map(),requests=[];
  const models=JSON.parse(read('expiry-volatility-models.json'));
  // Exercise the profile UI independently of later monthly calibrations.
  for (const model of Object.values(models.indices)) model.through='2026-12-21';
  const el=id=>nodes[id]??={textContent:'',value:'10',options:[],dataset:{},style:{},classList:{contains:()=>false,toggle(){}},
    addEventListener(name,f){events[id+name]=f;},setAttribute(){},appendChild(){},replaceChildren(){},
    tHead:{addEventListener(){}},tBodies:[{replaceChildren(){}}],
    set innerHTML(value){this.options=Array.from(value.matchAll(/<option/g),()=>({removeAttribute(){}}));}};
  el('deskPublicState').textContent=html.match(/id="deskPublicState">(.*?)<\/script>/s)[1];
  const tabs=['regime','term','smile','zerodte'].map(tab=>
    Object.assign(el(tab),{dataset:{tab},getAttribute:key=>key==='data-tab'?tab:null,
      active:tab==='regime',classList:{toggle(key,on){if(key==='active') el(tab).active=on;}}}));
  const document={getElementById:el,querySelector:el,querySelectorAll:s=>s==='.res-tab-btn'?tabs:[],hidden:false,createElement:el,
    createDocumentFragment:()=>el('fragment'),addEventListener(k,v){events[k]=v;}};
  const ctx=vm.createContext({Date:class extends Date{constructor(...a){super(...(a.length?a:[now]));}static now(){return now;}},
    document,console,matchMedia:()=>el('match'),setTimeout(f,t){alarms.set(f,now+t);return f;},clearTimeout(f){alarms.delete(f);},
    addEventListener(k,v){events[k]=v;},setInterval(f,t){ticks[t]=f;},AbortSignal,
    localStorage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)},
    Chart:class {static register(){} static defaults={}; constructor(canvas,config){this.options=config.options;} destroy(){} update(){}},
    fetch:async url=>{
      requests.push(url);
      const value=url.includes('/v1/')?feed.d1?.[url.split('/').at(-1)]:url.includes('?_cb=')?feed.primary:
        url.includes('?since=')?feed.secondary:url==='expiry-volatility-models.json'?models:feed[url];
      return {ok:!!value,json:async()=>structuredClone(value),text:async()=>JSON.stringify(value)};
    }});
  if(feed.noChart) delete ctx.Chart;
  ctx.window=ctx;
  for (const [,file] of html.matchAll(/<script src="(scripts\/[^?]+)\?/g)) vm.runInContext(read(file),ctx,{filename:file});
  vm.runInContext(html.slice(html.lastIndexOf('<script>')+8,html.lastIndexOf('</script>')),ctx,{filename:'index.html'});
  await wait();
  return {ctx,events,ticks,alarms,requests,storage,text:id=>el(id).textContent,badge:()=>el('marketClockText').textContent,
    activeTab:()=>tabs.filter(t=>t.active).map(t=>t.dataset.tab).join(),
    selectTab:tab=>events[tab+'click'].call(el(tab)),
    change:sym=>events.symbolSegmentedclick({target:{closest:()=>({dataset:{sym}})}}),
    current:sym=>ctx.marketCatalog[sym][0],refresh:()=>ctx.syncLiveCloudSnapshot(true)};
}
async function check() {
  // Keep the same contract when futures discovery goes missing. Never
  // borrow a cached price, even if the prior catalogue is authoritative.
  now=ist('09:48:35');
  {
    const base=report();
    const meta=base.catalogue.indices.NIFTY, expiry=meta.option_expiries[0];
    delete meta.contracts;
    meta.futures=[{expiry,instrument_key:'NSE_FO|123'}];
    const data={primary:base};
    const desk=await boot(data);
    assert.equal(desk.current('NIFTY').kind,'Monthly');
    now+=60000;
    data.d1=d1(report());
    await desk.refresh();
    const kept=desk.current('NIFTY');
    assert.equal(kept.kind,'Monthly');
    assert.equal(kept.futureBook,null);
    assert.equal(kept.brokerAtmIv,13);
    assert.equal(kept.modelAtmIv,null);
    const cold=await boot({d1:data.d1});
    assert.equal(cold.current('NIFTY').kind,'Listed');
    assert.equal(cold.current('NIFTY').modelAtmIv,null);
    assert(!cold.requests.some(u=>u.includes('?_cb=')),'Healthy spot data needs no extra request');
  }
  // Replay real group selection, including the 60 s display boundary,
  // missing ATM inputs and a newer envelope hiding a regressing chain.
  for (const secondary of [false,true]) {
    const symbol=secondary?'SENSEX':'NIFTY', channel=secondary?'secondary':'primary';
    const count=desk=>desk.requests.filter(u=>u.includes(secondary?'?since=':'?_cb=')).length;
    for (const fault of ['healthy','59s','60s','70s','120s','zero','stale','partial','same','older','scope','unavailable']) {
      now=ist('09:54:35');
      const data={[channel]:report(secondary)};
      const desk=await boot(data);
      desk.change(symbol);
      desk.requests.length=0;
      now+=60000;
      const old=report(secondary), bad=old.records[1].data[1].call_options;
      const date=old.records[1].label.split('|')[1];
      if (fault==='stale') bad.market_data.quote_timestamp=iso(now-9000);
      else if (!fault.endsWith('s') && fault!=='healthy') bad.option_greeks.iv=0;
      data.d1=d1(old);
      now+=fault.endsWith('s')?parseInt(fault)*1000-2000:fault==='same'?0:1000;
      const alt=report(secondary);
      alt.records[1].data[1].call_options.option_greeks.iv=16;
      if(fault==='partial') alt.status='partial';
      if(fault==='older') alt.records[2].chain_retrieved_at=iso(Date.parse(old.records[2].chain_retrieved_at)-1);
      if(fault==='scope') {
        const meta=alt.catalogue.indices[symbol];
        const other='2026-12-30', rec=alt.records[1];
        meta.option_expiries=[other];
        meta.contracts[other]=meta.contracts[date];
        rec.label=symbol+'|'+other;
        for(const row of rec.data)row.expiry=other;
      }
      data[channel]=fault==='unavailable'?null:alt;
      if (secondary) await desk.ctx.IndexPilot.refresh(true);
      else await desk.refresh();
      const healthy=['healthy','59s'].includes(fault);
      const useBackup=['60s','70s','120s','zero','stale'].includes(fault);
      assert.equal(count(desk),healthy?0:1,channel+' '+fault);
      assert.equal(desk.current(symbol).expiry,date);
      assert.equal(desk.current(symbol).brokerAtmIv,healthy?13:useBackup?15:null,channel+' '+fault);
      assert.equal(desk.badge()==='Live quotes',healthy||useBackup,channel+' '+fault);
      if (!healthy && !useBackup) {
        if (secondary) await desk.ctx.IndexPilot.refresh(true);
        else await desk.refresh();
        assert.equal(count(desk),1,'No repeated comparison within one minute');
      }
    }
  }
  now=ist('10:00:34');
  const feed={primary:report(),secondary:report(true)};
  const ui=await boot(feed),live='Live quotes';
  assert.equal(ui.badge(),live);
  const first=ui.current('NIFTY');
  for(const [sec,chain] of [[37,31],[42,30],[48,29],[56,28]]) {
    now=ist('10:00:'+sec);
    feed.primary=report();
    const rec=feed.primary.records[1];
    rec.chain_retrieved_at=iso(ist('10:00:'+chain));
    rec.data[1].put_options.option_greeks.iv=50;
    assert.equal(await ui.refresh(),false);
    assert.equal(ui.current('NIFTY'),first);
    assert.equal(first.brokerAtmIv,13);
    assert.match(ui.text('liveCaptureIntegrity'),/Older snapshot rejected/);
    assert.notEqual(ui.badge(),live);
  }
  now=ist('10:01:58');
  const skew=report();
  skew.records[1].chain_retrieved_at=iso(now-57000);
  feed.d1=d1(skew); feed.primary=null;
  assert.equal(await ui.refresh(),true);
  assert.equal(ui.current('NIFTY').ivCapturedAt,skew.records[1].chain_retrieved_at);
  assert.notEqual(ui.badge(),live);
  now=ist('10:02:10');
  feed.d1=d1(report());
  assert.equal(await ui.refresh(),true);
  assert.equal(ui.badge(),live);
  const saved=ui.current('NIFTY').ivCapturedAt;
  now=ist('10:03:10');
  feed.d1=null;feed.primary=report();
  feed.primary.records[1].chain_retrieved_at=iso(Date.parse(saved)-1);
  assert.equal(await ui.refresh(),false,'Fallback must respect D1 timestamps');
  const restarted=await boot(feed,ui.storage);
  assert.equal(restarted.current('NIFTY').ivCapturedAt,saved);
  assert.notEqual(restarted.badge(),live);
  feed.primary=report();
  delete feed.primary.records[1].data[1].put_options.option_greeks.iv;
  assert.equal(await ui.refresh(),true);
  assert.equal(ui.current('NIFTY').brokerAtmIv,null);
  assert.notEqual(ui.badge(),live);
  now+=3000;
  feed.primary=report();
  feed.primary.records[1].data[1].call_options.market_data.quote_timestamp=iso(now-6001);
  assert.equal(await ui.refresh(),true);
  assert.notEqual(ui.badge(),live);
  assert.equal(ui.current('NIFTY').brokerAtmIv,13);
  now+=3000;
  feed.primary=report();
  await ui.refresh();
  now+=57999;ui.ticks[1000]();assert.equal(ui.badge(),live);
  now+=1;ui.ticks[1000]();assert.notEqual(ui.badge(),live);
  ui.change('SENSEX');
  feed.secondary=report(true);
  await ui.ctx.IndexPilot.refresh(true);
  assert.equal(ui.badge(),live);
  const sensex=ui.current('SENSEX');
  now+=1000;
  feed.secondary=report(true);
  feed.secondary.records[1].chain_retrieved_at=iso(now-4000);
  await ui.ctx.IndexPilot.refresh(true);
  assert.equal(ui.current('SENSEX'),sensex);
  assert.notEqual(ui.badge(),live);
  const secondaryRestart=await boot(feed,ui.storage);
  assert(!secondaryRestart.ctx.IndexPilot.statusFor('SENSEX').verified);
  now+=1000;
  feed.secondary=report(true);
  await ui.ctx.IndexPilot.refresh(true);
  assert.equal(ui.badge(),live);
  // Publication can arrive before the direct response with the same report
  // timestamp. Confirm the chain itself before confirming that publication.
  now+=3000;
  const publication=report(true);
  const cold=await boot({'secondary-latest-snapshot.json':publication,secondary:structuredClone(publication)});
  assert(cold.ctx.IndexPilot.statusFor('SENSEX').verified);
  const duplicate=structuredClone(publication);
  duplicate.records[1].chain_retrieved_at=iso(now-3000);
  const conflict=await boot({'secondary-latest-snapshot.json':publication,secondary:duplicate},cold.storage);
  assert(!conflict.ctx.IndexPilot.statusFor('SENSEX').verified);
  assert.equal(conflict.current('SENSEX').ivCapturedAt,publication.records[1].chain_retrieved_at);
  now=ist('09:15:04','2026-12-24');
  feed.primary=report();
  const newSession=await boot(feed,ui.storage);
  assert.equal(newSession.badge(),live);
  const key='vl.market.chainTimes.v1.NIFTY';
  const clocks=JSON.parse(ui.storage.get(key));
  assert.equal(clocks.day,'2026-12-24');
  clocks.times['2026-12-29']=now+60000;
  ui.storage.set(key,JSON.stringify(clocks));
  assert.equal((await boot(feed,ui.storage)).badge(),live,'A future storage value cannot block a real quote');
  // Refreshing the selected primary index must still update every non-chart reading.
  const plain={primary:report(),noChart:true};
  const plainDesk=await boot(plain);
  plainDesk.change('NIFTY');
  assert.equal(plainDesk.text('kpiAtmIv'),'13.00%');
  now+=60000;
  plain.primary=report();
  plain.primary.records[1].data[1].call_options.option_greeks.iv=18;
  assert.equal(await plainDesk.refresh(),true);
  assert.equal(plainDesk.badge(),live);
  assert.equal(plainDesk.text('kpiAtmIv'),'16.00%');
  now+=60000;
  plain.primary=report();
  const pending=plainDesk.events.syncDeskclick();
  plainDesk.change('SENSEX');
  await pending;
  assert.equal(plainDesk.text('refreshStatus'),'','A late response cannot describe another index');
  // Transport failures belong to the selected feed and clear on successful automatic recovery.
  for (const [symbol,key] of [['NIFTY','primary'],['SENSEX','secondary']]) {
    const transport={primary:report(),secondary:report(true)};
    const test=await boot(transport);
    test.change(symbol);
    const transportFetch = test.ctx.fetch;
    test.ctx.fetch = async url => {
      if (url.includes('/exec?')) throw Object.assign(new Error('timeout'),{name:'TimeoutError'});
      return transportFetch(url);
    };
    await test.events.syncDeskclick();
    assert.match(test.text('liveCaptureIntegrity'),/Market refresh timed out/);
    test.ctx.fetch=transportFetch;
    transport[key]=null;
    await test.events.syncDeskclick();
    assert.match(test.text('liveCaptureIntegrity'),/Market refresh failed/);
    assert.doesNotMatch(test.text('refreshStatus'),/updated/i);
    now+=60000;
    transport[key]=report(key==='secondary');
    if(key==='secondary') await test.ctx.IndexPilot.refresh(true);
    else await test.refresh();
    assert.equal(test.badge(),live);
    assert.doesNotMatch(test.text('refreshStatus')+test.text('liveCaptureIntegrity'),/Market refresh failed/);
    assert.match(test.text('refreshStatus'),/Forecast refresh unavailable/,'Quote recovery cannot clear a research failure');
    test.change(key==='secondary'?'NIFTY':'SENSEX');
    assert.equal(test.text('refreshStatus'),'');
  }
  // The 0DTE listing can arrive after the index switch, before any tab click.
  const delayed={primary:report(),secondary:report(true)};
  const navigation=await boot(delayed);
  navigation.selectTab('smile');
  navigation.change('SENSEX');
  assert.equal(navigation.activeTab(),'regime');
  assert.equal(navigation.text('expiryActivity'),'');
  now+=60000;
  delayed.secondary=report(true,'SENSEX');
  await navigation.ctx.IndexPilot.refresh(true);
  assert.match(navigation.text('expiryActivity'),/24 Dec/);
  assert.equal(navigation.activeTab(),'regime');
  navigation.change('NIFTY');
  assert.equal(navigation.activeTab(),'smile');
  navigation.change('SENSEX');
  assert.equal(navigation.activeTab(),'regime');
  // EOD listings can reintroduce an expired contract without a chain after the feed rolls.
  now=ist('15:29:40','2026-12-24');
  const listed={secondary:report(true,'SENSEX'),'eod-chains.json':{schema:1,indices:{SENSEX:{
    day:'2026-12-23',as_of:'2026-12-23T15:45:00+05:30',spot:25000,contracts:{'2026-12-24':{}}
  }}}};
  const expired=await boot(listed);
  expired.change('SENSEX');
  expired.selectTab('zerodte');
  assert.equal(expired.badge(),live);
  now+=52000;
  listed.secondary=report(true);
  await expired.ctx.IndexPilot.refresh(true);
  assert(expired.current('SENSEX').catalogueOnly);
  assert.equal(expired.badge(),'Contract expired');
  assert.match(expired.text('expiryChainTime'),/15:29:38 IST .*Last recorded capture/);
  assert.match(expired.text('expiryIvCoverage'),/1 recorded minute/);
  assert.equal(expired.text('remainingVolValue'),'0.00%');
  expired.change('FINNIFTY');
  assert.equal(expired.badge(),live);
  expired.change('SENSEX');
  assert.match(expired.text('snapshotAsOf'),/Snapshot .*15:29:38 IST/);
  now=ist('15:45:01','2026-12-24');
  expired.ticks[15000]();
  assert.notEqual(expired.badge(),'Contract expired');
  assert.equal(expired.activeTab(),'regime','A new session clears the manual 0DTE choice');
  for (const [sym,day,end,trigger] of [
    ['NIFTY','2026-12-22','15:30:00','alarm'],['SENSEX','2026-12-24','15:30:00','wake'],
    ['SENSEX','2026-12-24','12:30:00','late'],['NIFTY','2026-12-22','15:30:00','stale']
  ]) {
    const cutoff=ist(end,day);
    now=cutoff-(trigger==='stale'?90000:20000);
    const pilot=sym==='SENSEX';
    const data={primary:report(false,sym),secondary:report(true,sym)};
    const desk=await boot(data);
    if(pilot) { desk.change(sym); desk.selectTab('zerodte'); await wait(); }
    assert.equal(desk.badge(),live,sym+' '+trigger);
    assert(parseFloat(desk.text('remainingVolValue'))>0);
    if (trigger==='late') {
      // A revised exchange window must reach the chart and timer together.
      now+=1000;
      data.secondary=report(true,sym,end);
      await desk.ctx.IndexPilot.refresh(true);
      assert.equal(desk.badge(),live);
      assert.equal(desk.text('remainingVolValue'),'—');
    }
    if (trigger==='stale') {
      now=cutoff-10000;
      desk.ticks[1000]();
      assert.notEqual(desk.badge(),live);
    }
    const requests=desk.requests.length;
    now=cutoff+(trigger==='late'?14000:0);
    if(trigger==='alarm') {
      const alarm=[...desk.alarms].find(([,at])=>at===cutoff);
      assert(alarm);alarm[0]();
    } else if(trigger==='wake') desk.events.visibilitychange();
    else desk.ticks[1000]();
    assert.equal(desk.badge(),'Contract expired',trigger);
    assert.match(desk.text('expiryChainTime'),/Last recorded capture/);
    if (trigger!=='late') assert.equal(desk.text('remainingVolValue'),'0.00%');
    else assert.equal(desk.text('remainingVolValue'),'—');
    if (trigger!=='wake') assert.equal(desk.requests.length,requests,'No extra polling at expiry');
    if (trigger==='alarm') {
      data.primary=report(false,sym);
      assert.equal(await desk.refresh(),true);
      assert.equal(desk.badge(),'Contract expired','A delayed pre-cutoff report remains expired');
      now+=2000;
      data.primary=report(false,sym);
      assert.equal(await desk.refresh(),true);
      assert.equal(desk.current(sym).expiry,'2026-12-29');
      assert.equal(desk.badge(),live,'A later contract remains eligible');
    }
  }
  console.log('Quote ordering, reload, two feeds, clock skew, missing legs, expiry cutoff and wake passed.');
}
module.exports=check;
if (require.main===module) check().catch(error=>{console.error(error);process.exitCode=1;});
