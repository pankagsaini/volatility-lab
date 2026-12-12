// Evaluate the two sets of entry rules on one download. Only the prior HV
// and the signal-minute spread can decide whether to include a session.
function rollingReview(source, config, windowFailed, calendar=TradingSessions) {
  const active=['hvMin','hvMax','spreadMin','spreadMax'].some(k=>config[k]!==null);
  const time=RollingReplay.minute(config.start);
  const universe=source.map(r=>{
    // An exchange-confirmed late open (e.g. Muhurat) rules out the signal.
    // Never excuse a missing price after a pair has opened.
    if (r.status!=='Incomplete') return r;
    const h=calendar.session(r.day);
    if (h && (time<h.startMins || time>=h.endMins || (time>=h.breakStart && time<h.breakEnd)))
      return {...r,status:'Outside hours',reason:'Signal outside the confirmed session'};
    return r;
  });
  const rows=universe.map(r=>{
    if (r.status==='Outside hours') return r;
    if (!active) return r;
    const excluded=RollingReplay.entryStatus(r.hv,r.spread,config);
    if (!excluded) return r;
    if (excluded.status==='Incomplete' && r.status!=='Closed') return r;
    return {day:r.day,window:r.window,iv:r.iv,hv:r.hv,spread:r.spread,...excluded};
  });
  function totals(list) {
    let net=0,peak=0,drawdown=0,worst=null,wins=0,slippage=0,closed=0,filtered=0,outside=0;
    const reasons=new Map();
    for (const r of list) {
      if (r.status==='Outside hours') {outside++;continue;}
      if (r.status==='Filtered') {filtered++;continue;}
      if (r.status!=='Closed') {
        const why=r.status==='Unresolved' ? 'Missing fixed-strike exit price' :
          r.reason?.startsWith('Missing original short-leg') ? 'Missing short-pair entry price' :
          r.reason || 'Missing data';
        reasons.set(why,(reasons.get(why)||0)+1);
        continue;
      }
      closed++; net+=r.net; slippage+=r.slippage;
      if (r.net>0) wins++;
      if (!worst || r.net<worst.net) worst=r;
      peak=Math.max(peak,net);
      drawdown=Math.max(drawdown,peak-net);
    }
    const missing=list.length-closed-filtered-outside;
    const incomplete=missing>0 || windowFailed;
    return {closed,filtered,outside,missing,incomplete,net,wins,worst,slippage,
      reasons:[...reasons].sort((a,b)=>b[1]-a[1]),
      drawdown:incomplete || !closed ? null : drawdown};
  }
  return {rows,selected:totals(rows),baseline:active?totals(universe):null};
}

function rollingCalendarSnapshot(days) {
  if (!days || Array.isArray(days) || typeof days!=='object' || !Object.keys(days).length)
    throw Error('Missing rolling session calendar.');
  const sessions=new Map();
  for (const [day,h] of Object.entries(days)) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || (h!==null &&
        (!Array.isArray(h) || ![2,4].includes(h.length) || !h.every(n=>Number.isInteger(n) && n>=0 && n<1440) ||
        h[0]>=h[1] || (h.length===4 && !(h[0]<h[2] && h[2]<h[3] && h[3]<h[1])))))
      throw Error('Invalid rolling session calendar.');
    sessions.set(day,h && {startMins:h[0],endMins:h[1],breakStart:h[2],breakEnd:h[3]});
  }
  return {session:day=>sessions.get(day),sourced:day=>sessions.has(day)};
}

function initRollingWorkspace() {
  class ChangedArchive extends Error {}
  const el=id=>document.getElementById(id), form=el('rollingForm'), source=el('rollingSource');
  const endpoint='https://script.google.com/macros/s/AKfycbyKPzm7zMINuVxQzkDbF0JUtBvWuVAUWgsD_pHYDp9VWYsRYeY0OOFFQyo3m0I0gQRBoQ/exec';
  const namePattern=/^(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.zip$/;
  let windows=[], generation, exportRows, rangeSymbol, activeRun, catalogRequest, completedRun;
  let datesEdited=false;
  const matchingWindows=c=>windows.filter(w=>w.symbol===c.symbol && w.cycles.includes(c.cycle) && w.from<=c.to && w.to>c.from);
  const revisions=list=>JSON.stringify(list.map(w=>[w.name,w.revision]));
  function checkResultRevision() {
    if (completedRun && (generation!==completedRun.generation ||
        completedRun.revisions!==revisions(matchingWindows(completedRun.config)))) {
      clear();
      el('rollingStatus').textContent='The archive changed for these dates. Run the backtest again for updated results.';
    }
  }
  async function request(params, signal) {
    const url=new URL(endpoint);
    for (const [key,value] of Object.entries(params)) url.searchParams.set(key,value);
    const timeout=AbortSignal.timeout(90000);
    const response=await fetch(url,{credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',
      signal:signal?AbortSignal.any([timeout,signal]):timeout});
    if (!response.ok) throw Error('Drive replay request failed. Please retry.');
    const data=await response.json();
    if (data.error && !data.changed) throw Error(data.error);
    if (data.changed || data.schema!==2 || data.calculation!==RollingReplay.version ||
        !/^[a-f0-9]{64}$/.test(data.generation) || (params.generation && params.generation!==data.generation))
      throw new ChangedArchive(data.error || 'The archive or replay version changed. Refresh coverage and run again.');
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
    if (!datesEdited && !activeRun && !completedRun) {
      const start=last && new Date(Date.parse(last)-29*86400000).toISOString().slice(0,10);
      el('rollingFrom').value=last ? (first>start?first:start) : '';
      el('rollingTo').value=last || '';
    }
    rangeSymbol=symbol;
    source.textContent=last ? 'First Drive · '+selected.length+' verified windows for '+symbol+' · '+first+' to '+last+'.'
      : 'No verified recordings for this index and expiry series yet.';
    el('rollingRun').disabled=!last;
  }
  async function catalog() {
    if (!catalogRequest) catalogRequest=request({action:'catalog'}).then(data=>{
      if (!Array.isArray(data.windows)) throw Error('Invalid Drive catalogue.');
      const seen=new Set();
      const calendar=rollingCalendarSnapshot(data.calendar);
      windows=data.windows.map(w=>{
        const m=namePattern.exec(w.name);
        if (!m || m[2]>=m[3] || seen.has(w.name) || !/^[a-f0-9]{32}$/.test(w.revision) ||
            !Array.isArray(w.cycles) || !w.cycles.length || !w.cycles.every(v=>['WEEK','MONTH'].includes(v)) ||
            [w.first,w.last].some(d=>d!==null && !(d>=m[2] && d<m[3]))) throw Error('Invalid Drive window.');
        seen.add(w.name);return {...w,symbol:m[1],from:m[2],to:m[3]};
      }).sort((a,b)=>a.name.localeCompare(b.name));
      generation=data.generation;
      coverage();
      checkResultRevision();
      return {calendar,generation};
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
  };
  form.addEventListener('input',event=>{
    if (event.target.id==='rollingFrom' || event.target.id==='rollingTo') datesEdited=true;
    clear();refresh();
  });
  function config() {
    const value=id=>el(id).value, optional=id=>value(id)===''?null:Number(value(id));
    return {symbol:value('rollingIndex'),cycle:value('rollingCycle'),distance:value('rollingShape')==='straddle'?0:+value('rollingDistance'),
      loss:null,slip:+value('rollingSlip'),
      hvMin:optional('rollingHvMin'),hvMax:optional('rollingHvMax'),spreadMin:optional('rollingSpreadMin'),spreadMax:optional('rollingSpreadMax'),
      from:value('rollingFrom'),to:value('rollingTo'),start:value('rollingStart'),exit:value('rollingExit')};
  }
  function display(sourceRows,c,failedWindows,snapshot) {
    const {rows,selected:s,baseline}=rollingReview(sourceRows,c,failedWindows.length>0,snapshot.calendar);
    el('rollingResults').hidden=false;
    const fmt=n=>Number.isFinite(n)?n.toFixed(2):'';
    const amount=el('rollingAmount');
    amount.textContent=s.closed ? fmt(s.net)+' premium points'+(s.incomplete?' on completed trades only':'') : 'No completed trades';
    amount.className=s.closed && s.net ? (s.net>0?'text-emerald-400':'text-rose-400') : '';
    el('rollingCounts').textContent=s.closed+' closed · '+s.filtered+' filtered · '+s.missing+' incomplete or unresolved. '+
      (s.outside?s.outside+' outside session hours. ':'')+
      (s.incomplete?'Full-period profit, win rate and drawdown are unavailable. ':'')+
      'One unit per leg. Brokerage and taxes are excluded.';
    const issues=el('rollingIssues');
    issues.hidden=!s.reasons.length;
    issues.textContent=s.reasons.slice(0,3).map(([why,n])=>n+' × '+why).join(' · ');
    el('rollingStats').hidden=!s.closed || s.incomplete;
    if (s.closed && !s.incomplete) {
      el('rollingAverage').textContent=fmt(s.net/s.closed)+' pts';
      el('rollingWins').textContent=fmt(100*s.wins/s.closed)+'%';
      el('rollingWorst').textContent=fmt(s.worst.net)+' pts · '+s.worst.day;
      el('rollingDrawdown').textContent=fmt(s.drawdown)+' pts';
    }
    const costs=el('rollingCosts');
    costs.hidden=!s.closed;
    if (s.closed) {
      costs.textContent=(s.incomplete?'Completed trades only. ':'')+'Slippage cost '+fmt(s.slippage)+' points across '+s.closed+' trades. '+
        (s.net>0?'Another '+(s.net/(4*s.closed)).toFixed(3)+' points of cost per fill would erase this profit (four fills per pair).':
          'No profit remains before fees.')+
        (s.incomplete?' Worst completed trade '+fmt(s.worst.net)+' points on '+s.worst.day+'.':'');
    }
    el('rollingComparison').hidden=!baseline;
    const comparison=el('rollingComparisonRows');comparison.replaceChildren();
    if (baseline) {
      for (const [label,run] of [['On',s],['Off',baseline]]) {
        const tr=comparison.insertRow();
        for (const v of [label,run.closed,run.missing,run.incomplete?'Unavailable':fmt(run.net),fmt(run.drawdown)||'—'])
          tr.insertCell().textContent=v;
      }
      el('rollingChange').textContent=s.incomplete || baseline.incomplete
        ? 'A full comparison needs prices and signals for all eligible days. Missing trades can change the result.'
        : !s.filtered ? 'The filters excluded no sessions.' :
          'The filters skipped '+s.filtered+' sessions. Change in total points after slippage '+fmt(s.net-baseline.net)+'.';
    }
    const body=el('rollingLedger');body.replaceChildren();
    exportRows=rows.map((r,i)=>{
      const legs=(r.legs || []).map(l=>(l.sign<0?'Sell ':'Buy ')+l.strike+l.side+' @ '+l.at+' ('+fmt(l.entry)+' → '+(fmt(l.exit)||'unpriced')+')').join(' / ');
      return {date:r.day,index:c.symbol,source_window:r.window||'',archive_generation:snapshot.generation,
        calculation_version:RollingReplay.version,cycle:c.cycle,shape:c.distance?'Strangle':'Straddle',status:r.status,reason:r.reason||'',
        entry_credit_points:fmt(r.credit),hv30_pct:fmt(r.hv),atm_iv_pct:fmt(r.iv),iv_minus_hv30_pp:fmt(r.spread),signal_ist:c.start,
        short_call_exposure_per_unit:fmt(r.risk?.shortCallPerUnit),short_put_exposure_per_unit:fmt(r.risk?.shortPutPerUnit),
        legs,scheduled_exit_ist:c.exit,gross_points:fmt(r.gross),slippage_points:fmt(r.slippage),net_points_before_fees:fmt(r.net),
        ...(baseline?{without_filters_status:r.status==='Outside hours'?r.status:sourceRows[i].status,without_filters_points:fmt(sourceRows[i].net)}:{}),
        short_steps:c.distance,slippage_per_fill:c.slip,
        hv_min:c.hvMin??'',hv_max:c.hvMax??'',spread_min:c.spreadMin??'',spread_max:c.spreadMax??''};
    });
    for (const r of exportRows.slice(-100).reverse()) {
      const tr=body.insertRow();
      for (const cell of [r.date,r.status,r.legs,r.net_points_before_fees,r.reason]) tr.insertCell().textContent=cell;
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
      const unfiltered={...c,hvMin:null,hvMax:null,spreadMin:null,spreadMax:null};
      el('rollingStatus').textContent='Checking the latest Drive windows…';
      const snapshot=await catalog();
      if (controller.signal.aborted) return;
      const selected=matchingWindows(c);
      const rows=new Map(), failedWindows=[];let next=0,done=0;
      for (let i=1;i<selected.length;i++) if (selected[i].from<selected[i-1].to) throw Error('Overlapping Drive windows.');
      async function consume() {
        while (next<selected.length && !controller.signal.aborted) {
          const w=selected[next++];
          try {
            const result=await request({action:'replay',window:w.name,revision:w.revision,generation:snapshot.generation,
              config:JSON.stringify(unfiltered)},controller.signal);
            if (result.window!==w.name || result.revision!==w.revision || !Array.isArray(result.rows)) throw new ChangedArchive('Drive replay revision changed.');
            const days=new Set();
            for (const r of result.rows) {
              if (!/^\d{4}-\d{2}-\d{2}$/.test(r.day) || r.day<w.from || r.day>=w.to || r.day<c.from || r.day>c.to || days.has(r.day) || r.window!==w.name ||
                  !['Closed','Incomplete','Unresolved'].includes(r.status) ||
                  (r.status==='Closed' && (!Number.isFinite(r.net) || !Number.isFinite(r.slippage) ||
                   !Array.isArray(r.legs) || r.legs.length!==2 || r.legs.some(leg=>leg.sign!==-1)))) throw Error('Invalid rolling replay result.');
              days.add(r.day);
            }
            for (const r of result.rows) rows.set(r.day,r);
          } catch(error) {
            if (controller.signal.aborted) return;
            if (error instanceof ChangedArchive) throw error;
            failedWindows.push({...w,reason:'Archive window unavailable. '+error.message});
          }
          if (!controller.signal.aborted) el('rollingStatus').textContent='Checked '+(++done)+' of '+selected.length+' Drive windows.';
        }
      }
      await Promise.all(Array.from({length:Math.min(3,selected.length)},consume));
      if (controller.signal.aborted) return;
      if (snapshot.generation!==generation) throw Error('The archive changed. Run the backtest again.');
      const calendar=snapshot.calendar;
      for (let ms=Date.parse(c.from);ms<=Date.parse(c.to);ms+=86400000) {
        const day=new Date(ms).toISOString().slice(0,10);
        if (!rows.has(day) && (calendar.session(day) || (!calendar.sourced(day) && ![0,6].includes(new Date(ms).getUTCDay())))) {
          const failed=failedWindows.find(w=>day>=w.from && day<w.to);
          rows.set(day,{day,status:'Incomplete',reason:failed?.reason || 'No verified Drive recording for this session',window:failed?.name});
        }
      }
      display([...rows.values()].sort((a,b)=>a.day.localeCompare(b.day)),c,failedWindows,snapshot);
      completedRun={config:c,generation:snapshot.generation,revisions:revisions(selected)};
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
