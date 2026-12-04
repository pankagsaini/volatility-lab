// Load recorded prices when the Backtest tab is opened.
function initBacktestWorkspace(chartOpts, drawChart) {
  const el = id => document.getElementById(id);
  const dayLabel = day => new Intl.DateTimeFormat('en-IN', {day:'numeric',month:'short',year:'numeric',timeZone:'Asia/Kolkata'}).format(new Date(day+'T12:00:00Z'));
  const money = value => new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR',maximumFractionDigits:2}).format(value);
  const root = new URL('backtest-data/',document.baseURI);
  let manifest, history, loading, lastRun, curve, version=0, legNumber=0;
  const cache = new Map();

  async function read(path) {
    const response=await fetch(new URL(path,root),{cache:'no-cache'});
    if (!response.ok) throw new Error('Could not load the recorded prices. Please try again.');
    return response;
  }
  function recordings() {
    return manifest.sessions.filter(s=>s.symbol===el('btSymbolSelect').value);
  }
  function invalidate() {
    version++;
    lastRun=null;
    el('btResults').hidden=true;
    el('cxReplayStatus').textContent='';
    el('runBacktestBtn').disabled=!el('btLegs').childElementCount;
  }
  function priceDay() {
    const item=history?.[el('btSymbolSelect').value]?.[el('btPriceDate').value];
    if (!item) return;
    const readings=[];
    for (const clock of ['09:25','15:15']) {
      const mark=item.marks[clock];
      if (mark) readings.push(clock+' IST · strike '+mark[0]+' · call '+money(mark[1])+' · put '+money(mark[2]));
    }
    el('btPricePair').textContent=readings.join(' | ') || 'Daily readings only for this date.';
    const facts=[];
    if (item.indexClose) facts.push('Index close '+item.indexClose.toLocaleString('en-IN'));
    if (item.atmIv) facts.push('ATM volatility '+item.atmIv.toFixed(2)+'%');
    if (item.expiry) facts.push('Dhan minute closes for expiry '+dayLabel(item.expiry));
    el('btPriceResult').textContent=facts.join(' · ');
  }
  function selectIndex() {
    const days=recordings(), latest=days.at(-1);
    const symbol=el('btSymbolSelect').value;
    for (const id of ['cxFrom','cxTo']) {
      el(id).min=days[0]?.date||''; el(id).max=latest?.date||''; el(id).value=latest?.date||'';
    }
    el('cxStart').value=latest?.first.slice(11,16)||'09:20';
    el('cxExit').value=latest?.last.slice(11,16)||'15:15';
    el('cxEnd').value='';
    el('btLatest').textContent=latest ? days.length+' trading days with prices from '+dayLabel(days[0].date)+' through '+dayLabel(latest.date)+
      (latest.candlePoints ? '. Latest day: '+latest.capturePoints+' live snapshots through '+latest.lastSnapshot.slice(11,16)+
        ' IST, then '+latest.candlePoints+' recovered minute closes through '+latest.last.slice(11,16)+' IST.'
        : '. Latest recording '+latest.first.slice(11,16)+'–'+latest.last.slice(11,16)+' IST ('+latest.points+' price records).')
      : 'No recorded prices for this index.';
    const older=history[symbol];
    el('btPriceHistory').hidden=!older;
    el('btPriceDate').replaceChildren(...Object.keys(older||{}).sort().reverse().map(d=>new Option(dayLabel(d),d)));
    priceDay(); invalidate();
  }
  function newLeg() {
    const row=document.createElement('div');
    row.className='bt-leg'; row.dataset.leg='true';
    const n=++legNumber;
    row.innerHTML='<label>Action<select class="desk-select" data-field="side"><option value="1">Buy</option><option value="-1">Sell</option></select></label>'+
      '<label>Option<select class="desk-select" data-field="kind"><option value="CE">Call</option><option value="PE">Put</option></select></label>'+
      '<label>Strike offset (points)<input class="desk-input" type="number" step="1" value="0" required data-field="offset"></label>'+
      '<label>Quantity (lots)<input class="desk-input" type="number" min="1" step="1" value="1" required data-field="ratio"></label>'+
      '<button class="seg-btn" type="button">Remove</button>';
    const remove=row.querySelector('button');
    remove.setAttribute('aria-label','Remove option '+n);
    remove.addEventListener('click',()=>{row.remove();invalidate();el('btAddLeg').focus();});
    el('btLegs').append(row); invalidate(); row.querySelector('select').focus();
  }
  function config() {
    const value=id=>el(id).value, optional=id=>value(id)===''?null:Number(value(id));
    const criteria=Array.from(document.querySelectorAll('#btAdvanced input[id^="cx_on_"]:checked'),input=>{
      const key=input.id.slice('cx_on_'.length);
      return {key,min:optional('cx_min_'+key),max:optional('cx_max_'+key)};
    });
    const legs=Array.from(el('btLegs').children,row=>{
      const get=k=>row.querySelector('[data-field="'+k+'"]').value;
      return [Number(get('side')),get('kind'),Number(get('offset')),Number(get('ratio'))];
    });
    return {symbol:value('btSymbolSelect'),structure:'CUSTOM',legs,criteria,logic:value('cxLogic'),
      from:value('cxFrom'),to:value('cxTo'),weekday:value('cxWeekday'),start:value('cxStart'),end:value('cxEnd')||value('cxStart'),exit:value('cxExit'),
      lots:Number(value('btLotsInput')),slip:Number(value('btSlippageTicks')),stop:optional('cxStop'),target:optional('cxTarget'),
      trail:optional('cxTrail'),hold:optional('cxHold'),spotMove:optional('cxSpotMove'),ivMove:optional('cxIvMove')};
  }
  function appendCells(tableRow,values) {
    for (const value of values) tableRow.insertCell().textContent=value;
  }
  function drawEquity() {
    const rows=lastRun?.rows || [];
    const visible=rows.length && document.querySelector('.bt-trade-details').open && typeof Chart!=='undefined';
    el('btChartFrame').hidden=!visible;
    if(!visible)return;
    let net=0;
    const values=[0,...rows.map(r=>Math.round((net+=r.net)*100)/100)];
    const data={labels:['Start',...rows.map(r=>dayLabel(r.date))],
      datasets:[{label:'After costs (₹)',data:values,borderColor:'#38bdf8',pointRadius:2}]};
    curve=drawChart(curve,el('btEquity'),'line',data,chartOpts('₹',true));
  }
  function show(result,selected) {
    const rows=result.rows, net=rows.reduce((v,r)=>v+r.net,0), wins=rows.filter(r=>r.net>0).length;
    el('btResults').hidden=false;
    el('btSimpleAmount').textContent=rows.length ? money(Math.abs(net))+' '+(net<0?'loss':net>0?'profit':'change') : 'No completed trades';
    el('btSimpleAmount').className=rows.length && net ? (net>0?'text-emerald-400':'text-rose-400') : '';
    el('btSimpleTrades').textContent=rows.length ? wins+' of '+rows.length+' trades made money after estimated costs.' :
      selected.length ? 'The recorded prices and rules did not give a complete entry and exit.' : 'There are no recordings for the dates and weekday you chose.';
    const recent=el('btRecent'); recent.replaceChildren();
    if (rows.length) {
      const table=document.createElement('table'); table.className='bt-days';
      table.innerHTML='<thead><tr><th scope="col">Latest trades</th><th scope="col">After costs</th></tr></thead>';
      const body=table.createTBody();
      for(const r of rows.slice(-3).reverse()) appendCells(body.insertRow(),[dayLabel(r.date),money(r.net)]);
      recent.append(table);
    }
    const log=el('btLedgerBody'); log.replaceChildren();
    for(const r of rows) appendCells(log.insertRow(),[dayLabel(r.date),r.legs,r.entryAt+' / '+r.exitAt,money(r.cost),money(r.net)]);
    el('cxSkipped').replaceChildren(...result.skips.map(r=>{
      const li=document.createElement('li');li.textContent=dayLabel(r.date)+' · '+r.reason;return li;
    }));
    const gross=rows.reduce((a,r)=>a+r.gross,0), fees=rows.reduce((a,r)=>a+r.cost,0);
    el('btTotals').textContent=rows.length ? 'Before costs '+money(gross)+' · estimated costs '+money(fees)+' · after costs '+money(net) : '';
    el('downloadBtCsvBtn').disabled=!rows.length;
    drawEquity();
  }
  async function run(event) {
    event.preventDefault();invalidate();
    const current=version, status=el('cxReplayStatus');
    try {
      const c=config(); RecordedReplay.validate(c);
      const selected=recordings().filter(s=>s.date>=c.from && s.date<=c.to &&
        (c.weekday==='ALL'||new Date(s.date+'T12:00:00Z').getUTCDay()===Number(c.weekday)));
      el('runBacktestBtn').disabled=true; status.textContent='Loading recorded prices…';
      let next=0,done=0; const sessions=new Array(selected.length);
      const workers=await Promise.allSettled(Array.from({length:Math.min(4,selected.length)},async()=>{
        while(next<selected.length && version===current) {
          const i=next++, item=selected[i];
          let session=cache.get(item.sha256);
          if (!session) {
            const bytes=await (await read('replay/'+item.file)).arrayBuffer();
            const digest=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),n=>n.toString(16).padStart(2,'0')).join('');
            if(digest!==item.sha256) throw new Error('The archive changed. Reload the page to use the new prices.');
            session=JSON.parse(new TextDecoder().decode(bytes));
            if(cache.size>=40) cache.delete(cache.keys().next().value);
            cache.set(item.sha256,session);
          }
          sessions[i]=session;
          if(current===version)status.textContent='Loaded '+(++done)+' of '+selected.length+' trading days…';
        }
      }));
      if(current!==version)return;
      const failure=workers.find(r=>r.status==='rejected'); if(failure)throw failure.reason;
      lastRun=RecordedReplay.replay(sessions,manifest,c);
      show(lastRun,selected);
      status.textContent='Checked '+selected.length+' trading '+(selected.length===1?'day':'days')+' · '+lastRun.skips.length+' skipped.';
    } catch(error) {
      if(current===version)status.textContent=error.message;
    } finally {if(current===version)el('runBacktestBtn').disabled=!el('btLegs').childElementCount;}
  }
  function download() {
    if(!lastRun?.rows.length)return;
    const keys=['date','sym','exp','legs','entryAt','exitAt','gross','cost','net','capital','exitReason','source','entrySource','exitSource'];
    const esc=value=>'"'+String(value??'').replaceAll('"','""')+'"';
    const csv=[keys.join(','),...lastRun.rows.map(r=>keys.map(k=>esc(r[k])).join(','))].join('\r\n');
    const a=document.createElement('a');
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8;'}));
    a.href=url; a.download='volatility_lab_'+el('btSymbolSelect').value.toLowerCase()+'_custom_backtest.csv';
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  async function workspace() {
    const active=location.hash==='#backtest';
    el('workspaceOptions').hidden=active;el('workspaceOptions').classList.toggle('hidden',active);
    el('workspaceBacktest').hidden=!active;
    for (const [id,selected] of [['wsOptionsBtn',!active],['wsBacktestBtn',active]]) {
      el(id).classList.toggle('active',selected);
      if (selected)el(id).setAttribute('aria-current','page');else el(id).removeAttribute('aria-current');
    }
    el('workspaceTitle').textContent=active?'Backtest archive':'Volatility research';
    el('workspaceDescription').textContent=active?'Build a trade and see how it did on past trading days.':'Indian index option volatility by expiry.';
    if(!active || manifest || loading)return;
    loading=true;el('btRetry').hidden=true;el('btLoadStatus').textContent='Loading the archive…';
    try {
      const [,m,h]=await Promise.all([import(new URL('backtest-replay.js?v=custom',root).href),
        read('replay/manifest.json').then(r=>r.json()),read('historical-prices.json').then(r=>r.json())]);
      if(m.schema!==1 || !Array.isArray(m.sessions))throw new Error('The archive could not be opened.');
      manifest=m;history=h;selectIndex();el('btContent').hidden=false;el('btLoadStatus').textContent='';
    } catch(error){manifest=null;el('btLoadStatus').textContent=error.message;el('btRetry').hidden=false;}
    finally{loading=false;}
  }
  document.querySelector('.bt-trade-details').addEventListener('toggle',drawEquity);
  el('btForm').addEventListener('submit',run);
  el('btForm').addEventListener('input',invalidate);
  el('btForm').addEventListener('change',invalidate);
  el('btSymbolSelect').addEventListener('change',selectIndex);
  el('btAddLeg').addEventListener('click',newLeg);
  el('btPriceDate').addEventListener('change',priceDay);
  el('downloadBtCsvBtn').addEventListener('click',download);
  el('btRetry').addEventListener('click',workspace);
  window.addEventListener('hashchange',workspace);
  workspace();
}
