function initRollingWorkspace() {
  const el=id=>document.getElementById(id), form=el('rollingForm'), source=el('rollingSource');
  const folders=['history-v1_2021-11-27_2026-11-27','secondary-five-year_2021-12-05_2026-12-04'];
  const namePattern=/^(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.zip$/;
  let handle, files=[], worker, exportRows, rangeSymbol, selection=0;
  async function remember(value) {
    const db=await new Promise((ok,fail)=>{
      const request=indexedDB.open('volatility-lab-archive-folder',1);
      request.onupgradeneeded=()=>request.result.createObjectStore('folders');
      request.onsuccess=()=>ok(request.result);request.onerror=()=>fail(request.error);
    });
    try {
      return await new Promise((ok,fail)=>{
        const tx=db.transaction('folders',value?'readwrite':'readonly'), store=tx.objectStore('folders');
        const req=value?store.put(value,'dhan'):store.get('dhan');
        tx.oncomplete=()=>ok(req.result);tx.onerror=()=>fail(tx.error);tx.onabort=()=>fail(tx.error);
      });
    } finally {db.close();}
  }
  async function scan(dir) {
    const entries=[];
    for await (const h of dir.values()) {
      if (h.kind==='file' && namePattern.test(h.name)) entries.push(h);
      if (h.kind==='directory' && (folders.includes(h.name) || h.name==='Dhan minute history staging'))
        entries.push(...await scan(h));
    }
    return entries;
  }
  async function spotChunks(dir,symbol) {
    const result=[];
    for await (const h of dir.values()) {
      if (h.kind!=='directory') continue;
      if (h.name==='index-candles-1m') {
        try {
          const folder=await h.getDirectoryHandle(symbol);
          for await (const file of folder.values()) if (file.kind==='file' && /^\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}\.zip$/.test(file.name))
            result.push(await file.getFile());
        } catch(error) {if (error.name!=='NotFoundError') throw error;}
      } else if (h.name==='Dhan minute history staging' || h.name===folders[1]) result.push(...await spotChunks(h,symbol));
    }
    return result;
  }
  function clear() {
    worker?.terminate();worker=null;
    el('rollingResults').hidden=true; exportRows=null;el('rollingStatus').textContent='';
  }
  function coverage(reset=false) {
    const symbol=el('rollingIndex').value;
    const found=files.map(f=>namePattern.exec(f.name)).filter(m=>m?.[1]===symbol).sort((a,b)=>a[2].localeCompare(b[2]));
    if (found.length) {
      const first=found[0][2], last=new Date(Date.parse(found.at(-1)[3])-86400000).toISOString().slice(0,10);
      // A ZIP window can end on a weekend. Start with its most recent listed session.
      let day=last;
      while (day>first && TradingSessions.sourced(day) && !TradingSessions.session(day))
        day=new Date(Date.parse(day)-86400000).toISOString().slice(0,10);
      if (reset || symbol!==rangeSymbol || !el('rollingFrom').value) el('rollingFrom').value=el('rollingTo').value=day;
      source.textContent=found.length+' completed ZIP windows for '+symbol+' · '+first+' to '+last+'. Coverage varies by strike and day.';
    } else source.textContent=files.length?'No completed ZIP windows for '+symbol+' in this folder.':'Choose “Dhan minute history staging” on your historical Drive. ZIPs are read on this device.';
    rangeSymbol=symbol; el('rollingRun').disabled=!found.length;
  }
  function cycles() {
    const sym=el('rollingIndex').value, select=el('rollingCycle');
    select.replaceChildren(...(['NIFTY','SENSEX'].includes(sym)?['WEEK','MONTH']:['MONTH']).map(v=>new Option(v==='WEEK'?'Front weekly':'Front monthly',v)));
  }
  function mode(rolling) {
    el('rollingPanel').hidden=!rolling; el('recordedPanel').hidden=rolling;
    el('rollingMode').setAttribute('aria-pressed',String(rolling));el('recordedMode').setAttribute('aria-pressed',String(!rolling));
    if (!rolling) {selection++;clear();window.dispatchEvent(new Event('recorded-backtest-open'));}
  }
  el('rollingMode').onclick=()=>mode(true);el('recordedMode').onclick=()=>mode(false);
  const folderButton=el('rollingFolder');
  folderButton.onclick=async()=>{
    const token=++selection;clear();
    if (!window.showDirectoryPicker) {el('rollingFiles').click();return;}
    try {
      const dir=await window.showDirectoryPicker({id:'dhan-archive',mode:'read',...(handle?{startIn:handle}:{})});
      const found=await scan(dir);
      if (token!==selection) return;
      handle=dir;files=found;coverage(true);
      await remember(dir).catch(()=>{});  // The selected files also work without browser storage.
    } catch(e) {if (e.name!=='AbortError') source.textContent='Folder access unavailable. Choose window ZIPs below.';}
  };
  el('rollingFiles').onchange=e=>{selection++;clear();handle=null;files=Array.from(e.target.files);coverage(true);};
  el('rollingIndex').onchange=()=>{cycles();coverage(true);};
  const refresh=()=>{
    el('rollingDistance').disabled=el('rollingShape').value!=='strangle';
    const wings=el('rollingHedge').checked;
    el('rollingHedgeFields').hidden=!wings;
    el('rollingLoss').disabled=el('rollingWidth').disabled=!wings;
  };
  form.addEventListener('input',()=>{selection++;clear();refresh();});
  function config() {
    const value=id=>el(id).value, optional=id=>value(id)===''?null:Number(value(id));
    return {symbol:value('rollingIndex'),cycle:value('rollingCycle'),distance:value('rollingShape')==='straddle'?0:+value('rollingDistance'),
      loss:el('rollingHedge').checked?+value('rollingLoss'):null,width:+value('rollingWidth'),slip:+value('rollingSlip'),
      hvMin:optional('rollingHvMin'),hvMax:optional('rollingHvMax'),spreadMin:optional('rollingSpreadMin'),spreadMax:optional('rollingSpreadMax'),
      from:value('rollingFrom'),to:value('rollingTo'),start:value('rollingStart'),exit:value('rollingExit')};
  }
  function display(rows,c) {
    el('rollingResults').hidden=false;
    const closed=rows.filter(r=>r.status==='Closed'), issues=rows.filter(r=>['Incomplete','Unresolved'].includes(r.status));
    const filtered=rows.filter(r=>r.status==='Filtered').length;
    const fmt=n=>Number.isFinite(n)?n.toFixed(2):'';
    const amount=el('rollingAmount'), net=closed.reduce((n,r)=>n+r.net,0);
    amount.textContent=issues.length?'Total withheld — incomplete prices or rule inputs':closed.length?fmt(net)+' premium points':'No completed trades';
    el('rollingCounts').textContent=closed.length+' closed · '+filtered+' filtered · '+issues.length+' incomplete or unresolved · '+
      closed.filter(r=>r.legs.length===4).length+' hedged. One unit per leg, after modeled slippage, before brokerage and taxes.';
    const stats=el('rollingStats'), comparison=el('rollingComparison');
    stats.hidden=!closed.length || !!issues.length;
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
      comparison.textContent=issues.length || paired.length!==closed.length || !paired.length
        ? 'Full-period hedge comparison unavailable. The CSV includes both outcomes wherever priced.'
        : 'Same '+paired.length+' trades: without the adjustment '+fmt(without)+' points · with the adjustment '+
          fmt(withWings)+' points · difference '+fmt(withWings-without)+' points.';
    }
    const body=el('rollingLedger');body.replaceChildren();
    exportRows=rows.map(r=>{
      const legs=(r.legs || []).map(l=>(l.sign<0?'Sell ':'Buy ')+l.strike+l.side+' @ '+l.at+' ('+fmt(l.entry)+' → '+(fmt(l.exit)||'unpriced')+')').join(' / ');
      return {date:r.day,index:c.symbol,source_window:r.window||'',cycle:c.cycle,shape:c.distance?'Strangle':'Straddle',status:r.status,reason:r.reason||'',
        entry_credit_points:fmt(r.credit),hv30_pct:fmt(r.hv),atm_iv_pct:fmt(r.iv),iv_minus_hv30_pp:fmt(r.spread),signal_ist:c.start,trigger_ist:r.trigger||'',
        legs,scheduled_exit_ist:c.exit,gross_points:fmt(r.gross),slippage_points:fmt(r.slippage),net_points_before_fees:fmt(r.net),
        unhedged_status:r.unhedgedStatus||'',unhedged_points:fmt(r.unhedged),
        short_steps:c.distance,wing_steps:c.loss===null?'':c.width,loss_trigger_pct:c.loss??'',slippage_per_fill:c.slip,
        hv_min:c.hvMin??'',hv_max:c.hvMax??'',spread_min:c.spreadMin??'',spread_max:c.spreadMax??''};
    });
    for (const r of exportRows.slice(-100).reverse()) {
      const tr=body.insertRow();
      for (const cell of [r.date,r.status,r.legs,r.trigger_ist,r.net_points_before_fees,r.reason]) tr.insertCell().textContent=cell;
    }
    el('rollingStatus').textContent='Checked '+rows.length+' sessions. The table shows the latest 100.';
    el('rollingCsv').disabled=!rows.length;
  }
  form.onsubmit=async e=>{
    e.preventDefault();clear();const token=++selection;
    try {
      const c=config();RollingReplay.validate(c);
      if (handle) files=await scan(handle);
      if (token!==selection) return;
      const relevant=files.filter(f=>f.name.startsWith(c.symbol+'_'));
      if (!relevant.length) throw Error('Choose a folder containing completed '+c.symbol+' ZIPs.');
      el('rollingStatus').textContent='Opening the rolling archive…';
      const selected=await Promise.all(relevant.map(f=>f.kind==='file'?f.getFile():f));
      const wantsHV=[c.hvMin,c.hvMax,c.spreadMin,c.spreadMax].some(v=>v!==null);
      const spotFiles=handle && wantsHV?await spotChunks(handle,c.symbol):[];
      if (token!==selection) return;
      worker=new Worker('scripts/rolling-worker.js?v=1');
      worker.onmessage=({data})=>{
        if (data.status) {el('rollingStatus').textContent=data.status;return;}
        worker.terminate();worker=null;
        if (data.error) el('rollingStatus').textContent=data.error;
        else display(data.rows,c);
      };
      worker.onerror=e=>{clear();el('rollingStatus').textContent=e.message||'Could not read this archive.';};
      worker.postMessage({files:selected,config:c,spotFiles});
    } catch(error) {if (token===selection) el('rollingStatus').textContent=error.message;}
  };
  el('rollingCsv').onclick=()=>{
    if (!exportRows?.length) return;
    const keys=Object.keys(exportRows[0]), csv=[keys,...exportRows.map(row=>keys.map(k=>row[k]))];
    const data=csv.map(row=>row.map(v=>'"'+String(v).replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob([data],{type:'text/csv;charset=utf-8;'}));
    const a=document.createElement('a');a.href=url;a.download='rolling-options-replay.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  cycles();refresh();coverage();
  const token=selection;
  remember().then(async saved=>{
    if (!saved || token!==selection) return;
    if (await saved.queryPermission({mode:'read'})==='granted') {
      const found=await scan(saved);
      if (token===selection) {handle=saved;files=found;coverage(true);}
    } else if (token===selection) {handle=saved;source.textContent='Reconnect your saved Drive folder to read its latest ZIPs.';}
  }).catch(()=>{});
}
document.addEventListener('DOMContentLoaded',initRollingWorkspace);
