function initRollingWorkspace() {
  const el=id=>document.getElementById(id), form=el('rollingForm'), source=el('rollingSource');
  const endpoint='https://script.google.com/macros/s/AKfycbyKPzm7zMINuVxQzkDbF0JUtBvWuVAUWgsD_pHYDp9VWYsRYeY0OOFFQyo3m0I0gQRBoQ/exec';
  const namePattern=/^(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.zip$/;
  let windows=[], exportRows, rangeSymbol, activeRun, catalogRequest, completedRun;
  let datesEdited=false;
  const matchingWindows=c=>windows.filter(w=>w.symbol===c.symbol && w.cycles.includes(c.cycle) && w.from<=c.to && w.to>c.from);
  const revisions=list=>JSON.stringify(list.map(w=>[w.name,w.revision]));
  function checkResultRevision() {
    if (completedRun && completedRun.revisions!==revisions(matchingWindows(completedRun.config)))
      el('rollingStatus').textContent='The archive changed for these dates. Run the backtest again for updated results.';
  }
  async function request(params, signal) {
    const url=new URL(endpoint);
    for (const [key,value] of Object.entries(params)) url.searchParams.set(key,value);
    const timeout=AbortSignal.timeout(90000);
    const response=await fetch(url,{credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',
      signal:signal?AbortSignal.any([timeout,signal]):timeout});
    if (!response.ok) throw Error('Drive replay request failed. Please retry.');
    const data=await response.json();
    if (data.error || data.schema!==1) throw Error(data.error || 'Unexpected replay response.');
    return data;
  }
  function clear() {
    activeRun?.abort();activeRun=null;completedRun=null;
    el('rollingResults').hidden=true;exportRows=null;el('rollingStatus').textContent='';
  }
  function coverage() {
    const symbol=el('rollingIndex').value,cycle=el('rollingCycle').value;
    const selected=windows.filter(w=>w.symbol===symbol && w.cycles.includes(cycle));
    const first=selected.map(w=>w.first).filter(Boolean).sort()[0];
    const last=selected.map(w=>w.last).filter(Boolean).sort().at(-1);
    if (rangeSymbol!==symbol) datesEdited=false;
    if (!datesEdited && !activeRun && !completedRun) el('rollingFrom').value=el('rollingTo').value=last || '';
    rangeSymbol=symbol;
    source.textContent=last ? 'First Drive · '+selected.length+' verified windows for '+symbol+' · '+first+' to '+last+'.'
      : 'No verified recordings for this index and expiry series yet.';
    el('rollingRun').disabled=!last;
  }
  async function catalog() {
    if (!catalogRequest) catalogRequest=request({action:'catalog'}).then(data=>{
      if (!Array.isArray(data.windows)) throw Error('Invalid Drive catalogue.');
      const seen=new Set();
      windows=data.windows.map(w=>{
        const m=namePattern.exec(w.name);
        if (!m || m[2]>=m[3] || seen.has(w.name) || !/^[a-f0-9]{32}$/.test(w.revision) ||
            !Array.isArray(w.cycles) || !w.cycles.every(v=>['WEEK','MONTH'].includes(v)) ||
            [w.first,w.last].some(d=>d!==null && !(d>=m[2] && d<m[3]))) throw Error('Invalid Drive window.');
        seen.add(w.name);return {...w,symbol:m[1],from:m[2],to:m[3]};
      }).sort((a,b)=>a.name.localeCompare(b.name));
      coverage();
      checkResultRevision();
    }).finally(()=>{catalogRequest=null;});
    return catalogRequest;
  }
  function load() {
    if (location.hash!=='#backtest' || el('rollingPanel').hidden) return;
    catalog().catch(()=>{source.textContent='Could not read the first Drive catalogue. Use Refresh coverage to retry.';});
  }
  function cycles() {
    const sym=el('rollingIndex').value, select=el('rollingCycle');
    select.replaceChildren(...(['NIFTY','SENSEX'].includes(sym)?['WEEK','MONTH']:['MONTH']).map(v=>new Option(v==='WEEK'?'Front weekly':'Front monthly',v)));
  }
  function mode(rolling) {
    el('rollingPanel').hidden=!rolling; el('recordedPanel').hidden=rolling;
    el('rollingMode').setAttribute('aria-pressed',String(rolling));el('recordedMode').setAttribute('aria-pressed',String(!rolling));
    if (!rolling) {clear();window.dispatchEvent(new Event('recorded-backtest-open'));} else load();
  }
  function route() {
    if (location.hash==='#backtest' || location.hash==='#backtest/recorded') mode(location.hash==='#backtest');
  }
  el('rollingMode').onclick=()=>{location.hash='backtest';};
  el('recordedMode').onclick=()=>{location.hash='backtest/recorded';};
  el('rollingRefresh').onclick=load;
  el('rollingIndex').onchange=()=>{cycles();coverage();};
  el('rollingCycle').onchange=coverage;
  const refresh=()=>{
    el('rollingDistance').disabled=el('rollingShape').value!=='strangle';
    const wings=el('rollingHedge').checked;
    el('rollingHedgeFields').hidden=!wings;
    el('rollingLoss').disabled=el('rollingWidth').disabled=!wings;
  };
  form.addEventListener('input',event=>{
    if (event.target.id==='rollingFrom' || event.target.id==='rollingTo') datesEdited=true;
    clear();refresh();
  });
  function config() {
    const value=id=>el(id).value, optional=id=>value(id)===''?null:Number(value(id));
    return {symbol:value('rollingIndex'),cycle:value('rollingCycle'),distance:value('rollingShape')==='straddle'?0:+value('rollingDistance'),
      loss:el('rollingHedge').checked?+value('rollingLoss'):null,width:+value('rollingWidth'),slip:+value('rollingSlip'),
      hvMin:optional('rollingHvMin'),hvMax:optional('rollingHvMax'),spreadMin:optional('rollingSpreadMin'),spreadMax:optional('rollingSpreadMax'),
      from:value('rollingFrom'),to:value('rollingTo'),start:value('rollingStart'),exit:value('rollingExit')};
  }
  function display(rows,c,failedWindows) {
    el('rollingResults').hidden=false;
    const closed=rows.filter(r=>r.status==='Closed'), issues=rows.filter(r=>['Incomplete','Unresolved'].includes(r.status));
    const filtered=rows.filter(r=>r.status==='Filtered').length;
    const fmt=n=>Number.isFinite(n)?n.toFixed(2):'';
    const amount=el('rollingAmount'), net=closed.reduce((n,r)=>n+r.net,0);
    const partial=issues.length>0 || failedWindows.length>0;
    amount.textContent=closed.length ? fmt(net)+' premium points'+(partial?' on completed trades only':'') : 'No completed trades';
    el('rollingCounts').textContent=closed.length+' closed · '+filtered+' filtered · '+issues.length+' incomplete or unresolved · '+
      closed.filter(r=>r.legs.length===4).length+' hedged. One unit per leg, after modeled slippage, before brokerage and taxes.'+
      ' Cash exposure and full repricing are unavailable because rolling packs lack verified contract dates, lots and Greeks.'+
      (partial?' Full-period P&L is unavailable.':'');
    const stats=el('rollingStats'), comparison=el('rollingComparison');
    stats.hidden=!closed.length || partial;
    if (!stats.hidden) {
      let balance=0,peak=0,drawdown=0;
      for (const r of closed) {
        balance+=r.net; peak=Math.max(peak,balance); drawdown=Math.max(drawdown,peak-balance);
      }
      stats.textContent='Win rate '+fmt(100*closed.filter(r=>r.net>0).length/closed.length)+'% · average '+
        fmt(net/closed.length)+' points · maximum drawdown at trade close '+fmt(drawdown)+' points.';
    }
    comparison.hidden=c.loss===null;
    if (!comparison.hidden) {
      const paired=closed.filter(r=>Number.isFinite(r.unhedged));
      const without=paired.reduce((n,r)=>n+r.unhedged,0), withWings=paired.reduce((n,r)=>n+r.net,0);
      comparison.textContent=partial || paired.length!==closed.length || !paired.length
        ? 'Full-period hedge comparison unavailable. The CSV includes both outcomes wherever priced.'
        : 'Same '+paired.length+' trades: without the adjustment '+fmt(without)+' points · with the adjustment '+
          fmt(withWings)+' points · difference '+fmt(withWings-without)+' points.';
    }
    const body=el('rollingLedger');body.replaceChildren();
    exportRows=rows.map(r=>{
      const legs=(r.legs || []).map(l=>(l.sign<0?'Sell ':'Buy ')+l.strike+l.side+' @ '+l.at+' ('+fmt(l.entry)+' → '+(fmt(l.exit)||'unpriced')+')').join(' / ');
      return {date:r.day,index:c.symbol,source_window:r.window||'',cycle:c.cycle,shape:c.distance?'Strangle':'Straddle',status:r.status,reason:r.reason||'',
        entry_credit_points:fmt(r.credit),hv30_pct:fmt(r.hv),atm_iv_pct:fmt(r.iv),iv_minus_hv30_pp:fmt(r.spread),signal_ist:c.start,trigger_ist:r.trigger||'',
        short_call_exposure_per_unit:fmt(r.risk?.shortCallPerUnit),short_put_exposure_per_unit:fmt(r.risk?.shortPutPerUnit),
        hedge_threshold_loss_points:fmt(r.hedgeEvidence?.thresholdLoss),hedge_observed_loss_points:fmt(r.hedgeEvidence?.observedLoss),
        next_pair_close_ist:r.hedgeEvidence?.nextClose?.at??'',next_pair_loss_points:fmt(r.hedgeEvidence?.nextClose?.loss),
        legs,scheduled_exit_ist:c.exit,gross_points:fmt(r.gross),slippage_points:fmt(r.slippage),net_points_before_fees:fmt(r.net),
        unhedged_status:r.unhedgedStatus||'',unhedged_points:fmt(r.unhedged),
        short_steps:c.distance,wing_steps:c.loss===null?'':c.width,loss_trigger_pct:c.loss??'',slippage_per_fill:c.slip,
        hv_min:c.hvMin??'',hv_max:c.hvMax??'',spread_min:c.spreadMin??'',spread_max:c.spreadMax??''};
    });
    for (const r of exportRows.slice(-100).reverse()) {
      const tr=body.insertRow();
      const hedge=r.trigger_ist?r.trigger_ist+' IST · '+(r.hedge_observed_loss_points?
        'loss '+r.hedge_observed_loss_points+' points against '+r.hedge_threshold_loss_points+' threshold. First later short-pair close '+
          (r.next_pair_close_ist?r.next_pair_close_ist+' IST, loss '+r.next_pair_loss_points+' points':'unavailable by scheduled exit'):
        'trigger prices unavailable')+'. Executable book unavailable.':'';
      const exposure=r.short_call_exposure_per_unit?' · entry spot × one short unit per side (call '+r.short_call_exposure_per_unit+
        ', put '+r.short_put_exposure_per_unit+' index points)':'';
      for (const cell of [r.date,r.status,r.legs+exposure,hedge,r.net_points_before_fees,r.reason]) tr.insertCell().textContent=cell;
    }
    el('rollingStatus').textContent='Checked '+rows.length+' sessions. The table shows the latest 100.'+
      (failedWindows.length?' '+failedWindows.length+' archive window(s) could not be verified. Run again to retry.':'');
    el('rollingCsv').disabled=!rows.length;
    if (location.hash==='#backtest' && !el('rollingPanel').hidden) amount.focus();
  }
  form.onsubmit=async e=>{
    e.preventDefault();clear();
    const controller=new AbortController();activeRun=controller;
    try {
      const c=config();RollingReplay.validate(c);
      el('rollingStatus').textContent='Checking the latest Drive windows…';
      await catalog();
      if (controller.signal.aborted) return;
      const selected=matchingWindows(c);
      const rows=new Map(), failedWindows=[];let next=0,done=0;
      for (let i=1;i<selected.length;i++) if (selected[i].from<selected[i-1].to) throw Error('Overlapping Drive windows.');
      async function consume() {
        while (next<selected.length && !controller.signal.aborted) {
          const w=selected[next++];
          try {
            const result=await request({action:'replay',window:w.name,revision:w.revision,config:JSON.stringify(c)},controller.signal);
            if (result.window!==w.name || result.revision!==w.revision || !Array.isArray(result.rows)) throw Error('Drive replay revision changed.');
            const days=new Set();
            for (const r of result.rows) {
              if (!/^\d{4}-\d{2}-\d{2}$/.test(r.day) || r.day<w.from || r.day>=w.to || r.day<c.from || r.day>c.to || days.has(r.day) || r.window!==w.name ||
                  !['Closed','Filtered','Incomplete','Unresolved'].includes(r.status) ||
                  (r.status==='Closed' && (!Number.isFinite(r.net) || !Array.isArray(r.legs)))) throw Error('Invalid rolling replay result.');
              days.add(r.day);
            }
            for (const r of result.rows) rows.set(r.day,r);
          } catch(error) {
            if (controller.signal.aborted) return;
            failedWindows.push({...w,reason:'Archive window unavailable. '+error.message});
          }
          if (!controller.signal.aborted) el('rollingStatus').textContent='Checked '+(++done)+' of '+selected.length+' Drive windows.';
        }
      }
      await Promise.all(Array.from({length:Math.min(3,selected.length)},consume));
      if (controller.signal.aborted) return;
      for (let ms=Date.parse(c.from);ms<=Date.parse(c.to);ms+=86400000) {
        const day=new Date(ms).toISOString().slice(0,10);
        if (!rows.has(day) && (TradingSessions.session(day) || (!TradingSessions.sourced(day) && ![0,6].includes(new Date(ms).getUTCDay())))) {
          const failed=failedWindows.find(w=>day>=w.from && day<w.to);
          rows.set(day,{day,status:'Incomplete',reason:failed?.reason || 'No verified Drive recording for this session',window:failed?.name});
        }
      }
      display([...rows.values()].sort((a,b)=>a.day.localeCompare(b.day)),c,failedWindows);
      completedRun={config:c,revisions:revisions(selected)};
      checkResultRevision();
    } catch(error) {
      if (!controller.signal.aborted) {controller.abort();el('rollingStatus').textContent=error.message;}
    } finally {if (activeRun===controller) activeRun=null;}
  };
  el('rollingCsv').onclick=()=>{
    if (!exportRows?.length) return;
    const keys=Object.keys(exportRows[0]), csv=[keys,...exportRows.map(row=>keys.map(k=>row[k]))];
    const data=csv.map(row=>row.map(v=>'"'+String(v).replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob([data],{type:'text/csv;charset=utf-8;'}));
    const a=document.createElement('a');a.href=url;a.download='rolling-options-replay.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  cycles();refresh();
  window.addEventListener('hashchange',route);
  window.addEventListener('focus',load);
  window.addEventListener('online',load);
  document.addEventListener('visibilitychange',()=>{if (!document.hidden) load();});
  setInterval(()=>{if (!document.hidden) load();},300000);
  route();
}
document.addEventListener('DOMContentLoaded',initRollingWorkspace);
