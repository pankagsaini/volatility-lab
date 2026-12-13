// Verify every file before its prices can reach a replay, from either location.
async function readRecordedSession(item, revision, read, collectorUrl) {
  const name = item.file;
  if (!/^(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)-\d{4}-\d{2}-\d{2}\.json$/.test(name) ||
      name !== item.symbol + '-' + item.date + '.json') throw new Error('Invalid archived session name.');
  let location = 'replay/' + name;
  let bytes;
  if (item.storage === 'release') {
    if (!/^[0-9a-f]{64}$/.test(item.sha256)) throw new Error('Invalid archived session digest.');
    const params = new URLSearchParams({action:'recorded_replay',symbol:item.symbol,day:item.date,sha256:item.sha256});
    const response = await read(collectorUrl + '?' + params, true);
    const encoded = await response.text();
    if (encoded.length > 28 * 1024 * 1024) throw new Error('Recorded session exceeds the transfer limit.');
    const zipped = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
    const uncompressed = new Blob([zipped]).stream().pipeThrough(new DecompressionStream('gzip'));
    bytes = await new Response(uncompressed).arrayBuffer();
  } else if (item.storage === 'gzip') {
    const body = await (await read(location + '.gz')).arrayBuffer();
    // Some hosts set Content-Encoding and the browser already decoded the body.
    const header = new Uint8Array(body, 0, Math.min(2, body.byteLength));
    bytes = header[0] === 31 && header[1] === 139
      ? await new Response(new Blob([body]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer()
      : body;
  } else if (item.storage !== undefined) {
    if (item.storage !== 'archive' || !/^[a-f0-9]{40}$/.test(revision)) throw new Error('Invalid archived session location.');
    location = 'https://raw.githubusercontent.com/pankagsaini/volatility-lab/' + revision + '/' + location;
  }
  if (!bytes) bytes = await (await read(location)).arrayBuffer();
  const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)), n => n.toString(16).padStart(2,'0')).join('');
  if (digest !== item.sha256) throw new Error('The archive changed. Reload the page to use the new prices.');
  return JSON.parse(new TextDecoder().decode(bytes));
}

function recordedCoverageSummary(items, expiry) {
  if (!items.length) return '';
  const reports=items.map(item=>{
    const contract=item.coverageByExpiry?.[expiry || item.expiry];
    return {stats:contract || item.coverage,contract:!!contract,defaultExpiry:!expiry || expiry===item.expiry};
  }).filter(r=>r.stats);
  if (!reports.length) return '';
  const allContracts=reports.every(r=>r.contract);
  const scope=allContracts ? ((expiry || items.length===1) ? 'Expiry '+(expiry || items[0].expiry) : 'Daily default expiries')
    : 'Includes coverage across all expiries';
  const recordings=n=>n+(n===1?' recording':' recordings');
  const count=(rows,key)=>rows.reduce((sum,r)=>sum+r.stats[key],0);
  const measured=(rows,keys)=>rows.filter(r=>keys.every(k=>Number.isInteger(r.stats[k]) && r.stats[k]>=0));
  const facts=[scope+(items.length>1?' · coverage for '+reports.length+' of '+items.length+' selected recordings':'')];
  const minutes=measured(reports,['nativeMinutes','expectedMinutes','bookMinutes']);
  if (minutes.length===reports.length) facts.push(count(minutes,'nativeMinutes')+'/'+count(minutes,'expectedMinutes')+
    ' minutes captured, '+count(minutes,'bookMinutes')+' with a two-sided book at any strike');
  const recovered=measured(reports,['candleOnlyMinutes']);
  if (recovered.length===reports.length) facts.push(count(recovered,'candleOnlyMinutes')+' candle-only minutes');
  const gaps=measured(reports,['unresolvedMinutes']);
  if (gaps.length) facts.push(count(gaps,'unresolvedMinutes')+' unresolved minutes'+
    (gaps.length<reports.length?' across '+recordings(gaps.length):''));
  const pairs=measured(reports.filter(r=>r.contract || r.defaultExpiry),['nativePoints','atmTradePairs','atmBookPairs']);
  if (pairs.length) {
    const n=count(pairs,'nativePoints');
    if (n) facts.push('Moving ATM across '+recordings(pairs.length)+(expiry?'':' at daily default expiry')+' · '+
      count(pairs,'atmTradePairs')+'/'+n+' snapshots with recent trades on both legs, '+count(pairs,'atmBookPairs')+'/'+n+
      ' with synchronized one-lot books on both legs');
    const opening=measured(pairs,['atmTradePairsAt0922']);
    if (opening.length) facts.push('Recent ATM trades on both legs at 09:22 IST · '+
      opening.filter(r=>r.stats.atmTradePairsAt0922>0).length+'/'+recordings(opening.length));
  }
  if (items.length===1) {
    const row=reports[0].stats;
    if (typeof row.nativeClose==='boolean' && typeof row.bookAtClose==='boolean')
      facts.push('Closing minute · capture '+(row.nativeClose?'present':'missing')+', book '+(row.bookAtClose?'present':'missing'));
    if (row.missingNativeRanges?.length) facts.push('Missing capture times '+row.missingNativeRanges.join(', '));
  }
  facts.push('Run the strategy to check your selected strikes and times. Book coverage alone cannot establish a recent trade or a fill');
  return facts.join('. ')+'.';
}

function recordedPriceTimes(row) {
  const captures='Observations '+row.entryAt+' / '+row.exitAt+' IST';
  if (!row.priceEvents) return captures+' · historical marks, trade times unverified';
  const time=event=>event.basis+' '+new Date(event.ms+330*60000).toISOString().slice(11,23);
  return captures+' · '+row.priceEvents.map(leg=>leg.contract+' '+time(leg.entry)+' → '+time(leg.exit)).join(' · ');
}

function recordedSelectionCounts(result) {
  const outside=result.skips.filter(s=>s.outside).length;
  const incomplete=result.skips.filter(s=>s.incomplete).length;
  const unclosed=result.skips.filter(s=>s.unclosed).length;
  const noEntry=result.skips.length-incomplete-outside;
  const closed=result.rows.length, eligible=closed+noEntry+incomplete;
  return {outside,incomplete,unclosed,noEntry,closed,eligible,entered:closed+unclosed};
}

function recordedPeriodStats(result, grouping) {
  const periods = new Map();
  function periodFor(date) {
    // ISO weekdays keep special Saturday and Sunday sessions in trading-week order.
    const key = grouping === 'month' ? date.slice(0, 7) : String(new Date(date + 'T12:00:00Z').getUTCDay() || 7);
    if (!periods.has(key)) periods.set(key, {key, date, trades: [], noEntry: 0, incomplete: 0});
    return periods.get(key);
  }
  for (const trade of result.rows) periodFor(trade.date).trades.push(trade);
  for (const skip of result.skips) {
    if (skip.outside) continue;
    const period = periodFor(skip.date);
    if (skip.incomplete) period.incomplete++;
    else period.noEntry++;
  }
  return [...periods.values()].sort((a, b) => a.key.localeCompare(b.key)).map(period => {
    const {date, trades, noEntry, incomplete} = period;
    const summary = {date, closed: trades.length, noEntry, incomplete, net: null, winRate: null, worst: null};
    if (trades.length || !incomplete) {
      const {net, wins} = RecordedReplay.performance(trades);
      summary.net = net;
      if (trades.length) {
        summary.winRate = 100 * wins / trades.length;
        summary.worst = trades.reduce((worst, trade) => Math.min(worst, trade.net), trades[0].net);
      }
    }
    return summary;
  });
}

// Load recorded prices when the Backtest tab is opened.
function initBacktestWorkspace(chartOpts, drawChart, collectorUrl) {
  const asset=document.querySelector('script[src*="scripts/backtest-workspace.js"]');
  const replayVersion=asset ? new URL(asset.src).search : '';
  const el = id => document.getElementById(id);
  const dayLabel = day => new Intl.DateTimeFormat('en-IN', {day:'numeric',month:'short',year:'numeric',timeZone:'Asia/Kolkata'}).format(new Date(day+'T12:00:00Z'));
  const money = value => new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR',maximumFractionDigits:2}).format(value);
  const root = new URL('backtest-data/',document.baseURI);
  let manifest, history={}, loading, lastRun, curve, version=0, legNumber=0;
  const cache = new Map();

  async function read(path, collectorRedirect = false) {
    const response=await fetch(new URL(path,root),{cache:'no-cache',redirect:collectorRedirect?'follow':'error',credentials:'omit',signal:AbortSignal.timeout(45000)});
    if (!response.ok) throw new Error('Could not load the recorded prices. Please try again.');
    return response;
  }
  function recordings() {
    return manifest.sessions.filter(s=>s.symbol===el('btSymbolSelect').value);
  }
  function inRange(date, from=el('cxFrom').value, to=el('cxTo').value, weekday=el('cxWeekday').value) {
    return date>=from && date<=to &&
      (weekday==='ALL'||new Date(date+'T12:00:00Z').getUTCDay()===Number(weekday));
  }
  function refreshExpiries() {
    if (!manifest) return;
    const select=el('btExpirySelect');
    const previous=select.value;
    const recorded=new Set(recordings().filter(s=>inRange(s.date)).flatMap(s=>s.expiries || []));
    select.replaceChildren(new Option('Automatic (each trading day)',''),
      ...[...recorded].sort().map(expiry=>new Option(dayLabel(expiry),expiry)));
    select.value=recorded.has(previous)?previous:'';
    select.disabled=recorded.size===0;
    if (select.value!==previous) { priceDay(); invalidate(); }
  }
  function selectedDays() {
    const expiry=el('btExpirySelect').value;
    return recordings().filter(s=>inRange(s.date) && (!expiry || s.expiries?.includes(expiry)));
  }
  function invalidate() {
    version++;
    lastRun=null;
    el('btResults').hidden=true;
    const compare=el('btCompareRules');
    compare.disabled=!el('btAdvanced').querySelector('input[id^="cx_on_"]:checked');
    if (compare.disabled) compare.checked=false;
    updateCoverage();
    el('cxReplayStatus').textContent='';
    if (manifest && selectedDays().some(s=>s.source==='Dhan traded minute close'))
      el('cxReplayStatus').textContent='Older Dhan recordings follow the nearest strike. Other strikes, spreads and skew are unavailable. An open trade can lose its recorded price when the nearest strike changes.';
    if (el('btExpirySelect').value && !selectedDays().length)
      el('cxReplayStatus').textContent='No recorded prices for this expiry in the selected dates.';
    el('runBacktestBtn').disabled=!el('btLegs').childElementCount;
  }
  function updateCoverage() {
    const selected=manifest ? selectedDays() : [];
    const report=el('btCaptureCoverage');
    const summary=recordedCoverageSummary(selected,el('btExpirySelect').value);
    report.hidden=!summary;
    report.textContent=summary && (selected.length===1 ? dayLabel(selected[0].date)+' · ' : '')+summary;
  }
  function priceDay() {
    const item=history?.[el('btSymbolSelect').value]?.[el('btPriceDate').value];
    if (!item) {
      el('btPricePair').textContent='';el('btPriceResult').textContent='';
      return;
    }
    const requested=el('btExpirySelect').value;
    if (requested && requested!==item.expiry) {
      el('btPricePair').textContent='No closing readings for this expiry on the selected day.';
      el('btPriceResult').textContent=item.indexClose ? 'Index close '+item.indexClose.toLocaleString('en-IN') : '';
      return;
    }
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
  function selectIndex(preserve = false) {
    const keep = preserve === true;
    const priceDate = el('btPriceDate').value;
    const days=recordings(), latest=days.at(-1);
    const symbol=el('btSymbolSelect').value;
    for (const id of ['cxFrom','cxTo']) {
      el(id).min=days[0]?.date||''; el(id).max=latest?.date||'';
      if (!keep || !el(id).value) el(id).value=latest?.date||'';
    }
    const first=latest?.first.slice(11,16), last=latest?.last.slice(11,16);
    const fullSession=first && first<='09:22' && last>='15:15';
    if (!keep) {
      el('cxStart').value=fullSession?'09:22':first || '09:22';
      el('cxExit').value=fullSession?'15:15':last || '15:15';
      el('cxEnd').value='';
    }
    el('btLatest').textContent=latest ? days.length+' trading days with prices from '+dayLabel(days[0].date)+' through '+dayLabel(latest.date)+
      (latest.candlePoints ? '. Latest day: '+latest.capturePoints+' live snapshots through '+latest.lastSnapshot.slice(11,16)+
        ' IST, then '+latest.candlePoints+' recovered minute closes through '+latest.last.slice(11,16)+' IST.'
        : '. Latest recording '+latest.first.slice(11,16)+'–'+latest.last.slice(11,16)+' IST ('+latest.points+' price records).')
      : 'No recorded prices for this index.';
    const older=history[symbol];
    el('btPriceHistory').hidden=!older;
    el('btPriceDate').replaceChildren(...Object.keys(older||{}).sort().reverse().map(d=>new Option(dayLabel(d),d)));
    if (keep && older?.[priceDate]) el('btPriceDate').value=priceDate;
    refreshExpiries(); priceDay();
    if (keep) updateCoverage(); else invalidate();
  }
  function newLeg([side,kind,value,ratio,strikeMode='offset',stopPct=null]=[1,'CE',0,1]) {
    const row=document.createElement('div');
    row.className='bt-leg'; row.dataset.leg='true';
    const n=++legNumber;
    row.innerHTML='<label>Action<select class="desk-select" data-field="side"><option value="1">Buy</option><option value="-1">Sell</option></select></label>'+
      '<label>Option<select class="desk-select" data-field="kind"><option value="CE">Call</option><option value="PE">Put</option></select></label>'+
      '<label>Choose strike by<select class="desk-select" data-field="strikeMode"><option value="offset">Distance from ATM</option><option value="fixed">Exact strike</option><option value="premium">Closest premium</option><option value="delta">Closest delta</option></select></label>'+
      '<label><span data-strike-label>Offset in points</span><input class="desk-input" type="number" step="1" value="0" required data-field="offset"></label>'+
      '<label>Quantity (lots)<input class="desk-input" type="number" min="1" step="1" value="1" required data-field="ratio"></label>'+
      '<label>Leg stop (%)<input class="desk-input" type="number" min="0" step="any" data-field="stopPct" placeholder="Optional"></label>'+
      '<button class="seg-btn" type="button">Remove</button>';
    const remove=row.querySelector('button');
    const mode=row.querySelector('[data-field="strikeMode"]'), target=row.querySelector('[data-field="offset"]');
    function setStrikeMode() {
      const labels={offset:'Offset in points',fixed:'Strike price',premium:'Premium per unit (₹)',delta:'Absolute delta (0–1)'};
      row.querySelector('[data-strike-label]').textContent=labels[mode.value];
      target.step=mode.value==='offset'?'1':'any';
      target.min=mode.value==='offset'?'':'0';
      target.max=mode.value==='delta'?'1':'';
      target.value=mode.value==='offset'?'0':'';
    }
    mode.addEventListener('change',setStrikeMode);
    mode.value=strikeMode;
    setStrikeMode();
    target.value=value;
    row.querySelector('[data-field="side"]').value=String(side);
    row.querySelector('[data-field="kind"]').value=kind;
    row.querySelector('[data-field="ratio"]').value=ratio;
    row.querySelector('[data-field="stopPct"]').value=stopPct ?? '';
    remove.setAttribute('aria-label','Remove option '+n);
    remove.addEventListener('click',()=>{row.remove();invalidate();el('btAddLeg').focus();});
    el('btLegs').append(row);
    return row;
  }
  function replaceLegs(legs) {
    el('btLegs').replaceChildren();
    for (const leg of legs) newLeg(leg);
    invalidate();
  }
  function applyTemplate() {
    const step=RollingReplay.steps[el('btSymbolSelect').value];
    const legs={
      shortStraddle:[[-1,'CE',0,1],[-1,'PE',0,1]],
      stoppedStraddle:[[-1,'CE',0,1,'offset',25],[-1,'PE',0,1,'offset',25]],
      longStraddle:[[1,'CE',0,1],[1,'PE',0,1]],
      shortStrangle:[[-1,'CE',step,1],[-1,'PE',-step,1]],
      bullCall:[[1,'CE',0,1],[-1,'CE',step,1]]
    };
    replaceLegs(legs[el('btTemplate').value]);
  }
  function config() {
    const legs=Array.from(el('btLegs').children,row=>{
      const get=k=>row.querySelector('[data-field="'+k+'"]').value;
      const leg=[Number(get('side')),get('kind'),Number(get('offset')),Number(get('ratio')),get('strikeMode')];
      if (get('stopPct')!=='') leg.push(Number(get('stopPct')));
      return leg;
    });
    return setupConfig(currentFields(),legs);
  }
  function setupConfig(fields,legs) {
    const value=id=>fields[id], optional=id=>value(id)===''?null:Number(value(id));
    const criteria=[];
    for (const input of el('btAdvanced').querySelectorAll('input[id^="cx_on_"]')) {
      if (!fields[input.id]) continue;
      const key=input.id.slice('cx_on_'.length);
      criteria.push({key,min:optional('cx_min_'+key),max:optional('cx_max_'+key)});
    }
    return {symbol:value('btSymbolSelect'),structure:'CUSTOM',legs,criteria,logic:value('cxLogic'),priceMode:value('btPriceMode'),equity:optional('btReferenceEquity'),
      from:value('cxFrom'),to:value('cxTo'),weekday:value('cxWeekday'),start:value('cxStart'),end:value('cxEnd')||value('cxStart'),exit:value('cxExit'),
      lots:Number(value('btLotsInput')),slipUnit:value('btSlipUnit'),slip:Number(value('btSlippageTicks')),stop:optional('cxStop'),target:optional('cxTarget'),
      trail:optional('cxTrail'),exitUnit:value('btExitUnit'),hold:optional('cxHold'),spotMove:optional('cxSpotMove'),ivMove:optional('cxIvMove')};
  }
  const setupPrefix='volatilitylab.recordedSetup.v1.';
  const setupPicker=el('btSetupPicker'), setupName=el('btSetupName'), setupStatus=el('btSetupStatus');
  function setupFields() {
    return [...el('btForm').querySelectorAll('input[id], select[id]')].filter(field=>field.id!=='btTemplate');
  }
  function currentFields() {
    return Object.fromEntries(setupFields().map(field=>[
      field.id,field.type==='checkbox'?field.checked:field.value
    ]));
  }
  function setupButtons() {
    const name=setupName.value.trim();
    const exists=[...setupPicker.options].some(option=>option.value && option.value===name);
    el('btSaveSetup').textContent=exists?'Update saved setup':'Save current setup';
    el('btSaveSetup').disabled=!name;
    el('btLoadSetup').disabled=el('btDeleteSetup').disabled=!setupPicker.value;
  }
  function listSetups(selected=setupPicker.value) {
    setupPicker.replaceChildren(new Option('Choose a setup',''));
    try {
      const names=Object.keys(localStorage).filter(key=>key.startsWith(setupPrefix))
        .map(key=>key.slice(setupPrefix.length)).sort((a,b)=>a.localeCompare(b));
      for (const name of names) setupPicker.add(new Option(name,name));
      setupPicker.value=names.includes(selected)?selected:'';
    } catch {
      setupStatus.textContent='This browser could not access saved setups on this device.';
    }
    setupButtons();
  }
  function saveSetup() {
    const name=setupName.value.trim();
    if (!name || !el('btForm').reportValidity()) return;
    const c=config();
    try { RecordedReplay.validate(c); } catch(error) { setupStatus.textContent=error.message; return; }
    const fields=currentFields();
    try {
      localStorage.setItem(setupPrefix+name,JSON.stringify({fields,legs:c.legs}));
      listSetups(name);
      setupStatus.textContent='Saved “'+name+'” on this device.';
    } catch {
      setupStatus.textContent='This browser could not save the setup. Check device storage or browser settings.';
    }
  }
  function loadSetup() {
    const name=setupPicker.value;
    let fields, legs;
    try {
      ({fields,legs}=JSON.parse(localStorage.getItem(setupPrefix+name)));
      // Earlier setups used tick slippage and had no comparison checkbox.
      if (!Object.hasOwn(fields,'btSlipUnit')) fields.btSlipUnit='ticks';
      if (!Object.hasOwn(fields,'btCompareRules')) fields.btCompareRules=false;
      if (!Object.hasOwn(fields,'btReferenceEquity')) fields.btReferenceEquity='';
      // Validate before applying any saved field. A malformed value assigned to
      // a number input or select can silently become an empty field.
      for (const field of setupFields()) {
        const stored=fields[field.id];
        if (field.type==='checkbox') {
          if (typeof stored!=='boolean') throw Error();
          continue;
        }
        if (typeof stored!=='string') throw Error();
        if (field.id==='btExpirySelect') continue;
        const input=field.cloneNode(true);
        if (input.type==='date' || input.id==='btSlippageTicks') {
          // The eligible dates and slippage limits depend on other saved fields.
          input.removeAttribute('min');
          input.removeAttribute('max');
          input.step='any';
        }
        input.value=stored;
        if (input.value!==stored || !input.checkValidity()) throw Error();
      }
      const candidate=setupConfig(fields,legs);
      RecordedReplay.validate(candidate);
      if (candidate.slipUnit==='ticks' && !Number.isInteger(candidate.slip*2)) throw Error();
    } catch {
      setupStatus.textContent='This saved setup could not be read.';
      return;
    }
    const days=manifest.sessions.filter(day=>day.symbol===fields.btSymbolSelect);
    const eligible=days.filter(day=>inRange(day.date,fields.cxFrom,fields.cxTo,fields.cxWeekday));
    if (!days.length || fields.cxFrom<days[0].date || fields.cxTo>days.at(-1).date ||
        (fields.btExpirySelect && !eligible.some(day=>day.expiries?.includes(fields.btExpirySelect)))) {
      setupStatus.textContent='The saved index, date range or expiry is unavailable in this archive.';
      return;
    }
    el('btSymbolSelect').value=fields.btSymbolSelect;
    selectIndex();
    for (const field of setupFields()) {
      if (field.id==='btExpirySelect') continue;
      if (field.type==='checkbox') field.checked=fields[field.id];
      else field.value=fields[field.id];
    }
    refreshExpiries();
    el('btExpirySelect').value=fields.btExpirySelect;
    updateExitUnit();
    updateSlipUnit();
    replaceLegs(legs);
    priceDay();
    setupName.value=name;
    setupButtons();
    setupStatus.textContent='Loaded “'+name+'”. Review the settings or run the backtest.';
  }
  function deleteSetup() {
    const name=setupPicker.value;
    try {
      localStorage.removeItem(setupPrefix+name);
      listSetups();
      setupStatus.textContent='Deleted “'+name+'” from this device.';
    } catch {
      setupStatus.textContent='This browser could not delete the saved setup.';
    }
  }
  function appendCells(tableRow,values) {
    for (const value of values) tableRow.insertCell().textContent=value;
  }
  function drawEquity() {
    const rows=lastRun?.rows || [];
    const visible=rows.length>1 && !lastRun.skips.some(s=>s.incomplete) && typeof Chart!=='undefined';
    el('btChartFrame').hidden=!visible;
    if(!visible)return;
    let net=0;
    const values=[0,...rows.map(r=>Math.round((net+=r.net)*100)/100)];
    const data={labels:['Start',...rows.map(r=>dayLabel(r.date))],
      datasets:[{label:'After costs (₹)',data:values,borderColor:'#38bdf8',pointRadius:2}]};
    curve=drawChart(curve,el('btEquity'),'line',data,chartOpts('₹',true));
  }
  function showPeriods() {
    if (!lastRun) return;
    const grouping = el('btGroupBy').value;
    const periods = recordedPeriodStats(lastRun, grouping);
    el('btPeriods').hidden = !periods.length;
    const body = el('btPeriodRows');
    body.replaceChildren();
    const format = new Intl.DateTimeFormat('en-IN', grouping === 'month'
      ? {month: 'short', year: 'numeric', timeZone: 'UTC'} : {weekday: 'long', timeZone: 'UTC'});
    for (const period of periods) {
      const row = body.insertRow();
      const heading = document.createElement('th');
      heading.scope = 'row';
      heading.textContent = format.format(new Date(period.date + 'T12:00:00Z'));
      row.append(heading);
      const coverage = [];
      if (period.incomplete) coverage.push(period.incomplete + ' incomplete');
      if (period.noEntry) coverage.push(period.noEntry + ' with no entry');
      appendCells(row, [period.closed, period.net === null ? '—' : money(period.net),
        period.winRate === null ? '—' : period.winRate.toLocaleString('en-IN', {maximumFractionDigits: 1}) + '%',
        period.worst === null ? '—' : money(period.worst), coverage.join(' · ') || 'Complete']);
    }
  }
  const signalFields = ['iv','hv10','hv30','vrp','ivhv10','ivhvRatio','rr25','bf25','dte','spotChange','netDelta','minOi','maxSpread'];
  function entryReadings(trade) {
    const details=document.createElement('details');
    const summary=document.createElement('summary');
    summary.textContent='Entry readings';
    const values=document.createElement('dl');
    values.className='bt-signals';
    for (const key of signalFields) {
      const checkbox=el('cx_on_'+key);
      const term=document.createElement('dt'), value=document.createElement('dd');
      term.textContent=checkbox.closest('label').textContent.trim();
      value.textContent=Number.isFinite(trade[key]) ? trade[key].toLocaleString('en-IN',{maximumFractionDigits:4}) : 'Unavailable';
      if (checkbox.checked) {
        const low=el('cx_min_'+key).value, high=el('cx_max_'+key).value;
        term.textContent+=' ('+[low && '≥ '+low,high && '≤ '+high].filter(Boolean).join(', ')+')';
        term.className='text-sky-300';
      }
      values.append(term,value);
    }
    details.append(summary,values);
    if (trade.hvAsOf) details.append('HV through '+dayLabel(trade.hvAsOf));
    return details;
  }
  function riskDetails(trade) {
    const {risk,stops}=trade;
    const details=document.createElement('details'), summary=document.createElement('summary');
    summary.textContent='Entry exposure, stress and stops';
    details.append(summary);
    function line(value) {
      const p=document.createElement('p');
      p.textContent=value;details.append(p);
    }
    const amount=value=>Number.isFinite(value)?money(value)+(risk.equity?' ('+(100*value/risk.equity).toFixed(2)+'% of equity)':''):'Unavailable';
    details.addEventListener('toggle',()=>{
      if (!details.open || details.childElementCount>1) return;
      line('At '+risk.entryAt.slice(11,-6)+' IST · spot '+risk.spot.toLocaleString('en-IN')+
        (risk.equity?' · reference equity '+money(risk.equity):' · reference equity unavailable'));
      line('Short calls '+amount(risk.shortCall)+' · short puts '+amount(risk.shortPut)+' · signed delta notional '+amount(risk.signedDelta));
      if (risk.scenarios.length) {
        const table=document.createElement('table');
        table.className='bt-days';
        table.createCaption().textContent='Instantaneous change from entry model value';
        const head=table.createTHead().insertRow();
        for (const label of ['Spot move','IV unchanged','IV +10 pp','IV +20 pp']) {
          const cell=document.createElement('th');cell.scope='col';cell.textContent=label;head.append(cell);
        }
        const body=table.createTBody();
        for (const spotPct of [-10,-5,0,5,10]) {
          appendCells(body.insertRow(),[(spotPct>0?'+':'')+spotPct+'%',
            ...risk.scenarios.filter(s=>s.spotPct===spotPct).map(s=>amount(s.pnl))]);
        }
        details.append(table);
        line('European spot model, entry strikes and time to expiry held fixed. Each IV shock adds percentage points to every leg’s recorded IV. RBI rate '+
          (100*risk.carry.rate).toFixed(3)+'% checked '+risk.carry.rateCheckedAt.slice(0,10)+' · dividend yield '+
          (100*risk.carry.dividend).toFixed(3)+'% as of '+risk.carry.dividendAsOf+'. Changes exclude costs.');
      } else line('Full repricing unavailable. '+risk.reason+'.');
      for (const stop of stops) {
        line(stop.rule+' · '+stop.contracts.join(' / ')+' · '+stop.at.slice(11,-6)+' IST · '+stop.triggerBasis+
          ' · '+(stop.unit==='net'?'after-cost P&L':'premium')+' threshold '+money(stop.threshold)+' · observed '+money(stop.observed)+'.');
        for (const [name,observation] of [['First later captured LTP (may repeat an earlier trade)',stop.nextSnapshot],
          ['First later traded minute close',stop.nextClose],['First later sized exit book',stop.nextBook]]) {
          line(name+' · '+(observation?observation.at.slice(11,-6)+' IST · '+observation.prices.map(money).join(' / ')+
            ' · gross change from trigger marks '+money(observation.change):'Unavailable in the remaining session'));
        }
        line('Subsequent closes and displayed book prices are comparisons. The replay P&L uses the modeled exit at the trigger.');
      }
    });
    return details;
  }
  function show(result) {
    const rows=result.rows, {net,wins,average,drawdown,profitFactor}=RecordedReplay.performance(rows);
    const {incomplete,unclosed,noEntry,outside}=recordedSelectionCounts(result);
    el('btResults').hidden=false;
    el('btSimpleAmount').textContent=rows.length ? money(Math.abs(net))+' '+(net<0?'loss':net>0?'profit':'change')+
      (incomplete?' on completed trades only':'') : 'No completed trades';
    el('btSimpleAmount').className=rows.length && net ? (net>0?'text-emerald-400':'text-rose-400') : '';
    el('btSimpleTrades').textContent=incomplete ? 'Completed trades: '+rows.length+'. Unresolved exits: '+unclosed+
      '. Days with incomplete entry data: '+(incomplete-unclosed)+'. Total profit and win rate are unavailable.' : rows.length ? wins+' of '+rows.length+' trades made money after estimated costs.' :
      noEntry ? 'No entries qualified for these settings.' : outside ? 'The entry window was outside trading hours.' :
        'There are no recordings for the dates and weekday you chose.';
    if (noEntry) el('btSimpleTrades').textContent+=' '+noEntry+(noEntry===1?' day':' days')+' with no entry.';
    if (outside) el('btSimpleTrades').textContent+=' '+outside+' outside trading hours.';
    if (result.priceMode==='marks') el('btSimpleTrades').textContent+=' Historical marks only. Trade times and liquidity may be unknown.';
    const issues=new Map();
    for (const skip of result.skips) {
      if (skip.incomplete) issues.set(skip.reason,(issues.get(skip.reason) || 0)+1);
    }
    const reason=el('btCoverageReason');
    reason.hidden=!issues.size;
    reason.textContent=[...issues].sort((a,b)=>b[1]-a[1]).slice(0,3)
      .map(([message,n])=>n+' '+(n===1?'day':'days')+' · '+message).join('. ');
    el('btRetryMarks').hidden=result.priceMode!=='verified' || !result.skips.some(s=>s.canRetryMarks);
    const recent=el('btRecent'); recent.replaceChildren();
    if (rows.length) {
      const table=document.createElement('table'); table.className='bt-days';
      table.innerHTML='<thead><tr><th scope="col">Latest trades</th><th scope="col">After costs</th></tr></thead>';
      const body=table.createTBody();
      for(const r of rows.slice(-3).reverse()) appendCells(body.insertRow(),[dayLabel(r.date),money(r.net)]);
      recent.append(table);
    }
    const log=el('btLedgerBody'); log.replaceChildren();
    const sources={recorded_ltp_replay:'Upstox captured prices',dhan_minute_close:'Dhan minute closes',
      upstox_minute_close:'Upstox minute closes',upstox_snapshot_and_minute_close:'Upstox capture and minute close'};
    for (const r of rows) {
      const row=log.insertRow();
      appendCells(row,[dayLabel(r.date),
      r.legs+' · expiry '+dayLabel(r.exp)+' · '+r.lotSize+' units per lot · trade multiplier '+r.lots+
        (r.strikeSelection?' · '+r.strikeSelection:''),
      recordedPriceTimes(r)+' · '+sources[r.source],r.exitReason,money(r.cost),money(r.net)]);
      row.cells[1].append(entryReadings(r));
      if (r.risk) row.cells[1].append(riskDetails(r));
    }
    el('cxSkipped').replaceChildren(...result.skips.map(r=>{
      const li=document.createElement('li');li.textContent=dayLabel(r.date)+' · '+r.reason;
      if (r.risk) li.append(riskDetails(r));
      return li;
    }));
    const gross=rows.reduce((a,r)=>a+r.gross,0), fees=rows.reduce((a,r)=>a+r.cost,0);
    el('btTotals').textContent=rows.length ? (incomplete?'Completed trades only · ':'')+
      'Before costs '+money(gross)+' · estimated costs '+money(fees)+' · after costs '+money(net) : '';
    const stats=el('btPerformance');
    stats.hidden=!rows.length || incomplete>0;
    if (!stats.hidden) {
      let winsInRow=0, lossesInRow=0, maxWins=0, maxLosses=0;
      for (const trade of rows) {
        winsInRow=trade.net>0 ? winsInRow+1 : 0;
        lossesInRow=trade.net<0 ? lossesInRow+1 : 0;
        maxWins=Math.max(maxWins,winsInRow);
        maxLosses=Math.max(maxLosses,lossesInRow);
      }
      el('btStreaks').textContent=maxWins+' / '+maxLosses;
      el('btBestTrade').textContent=money(Math.max(...rows.map(r=>r.net)));
      el('btWorstTrade').textContent=money(Math.min(...rows.map(r=>r.net)));
      el('btAvgTrade').textContent=money(average);
      el('btDrawdown').textContent=money(drawdown);
      el('btProfitFactor').textContent=profitFactor!==null ? profitFactor.toFixed(2) : wins ? 'No losing trades' : '—';
    }
    el('downloadBtCsvBtn').disabled=!rows.length && !result.skips.length;
    showPeriods();
    drawEquity();
  }
  function showRuleComparison(filtered, baseline) {
    const panel=el('btRuleComparison');
    panel.hidden=!baseline || !(filtered.rows.length || filtered.skips.length);
    if (panel.hidden) return;
    const body=el('btComparisonRows');
    body.replaceChildren();
    const totals=[filtered,baseline].map((result,i)=>{
      const {incomplete,noEntry}=recordedSelectionCounts(result);
      const net=incomplete ? null : RecordedReplay.performance(result.rows).net;
      appendCells(body.insertRow(),[i===0?'On':'Off',result.rows.length,noEntry,incomplete,
        net===null?'Unavailable':money(net)]);
      return net;
    });
    el('btComparisonChange').textContent=totals.includes(null)
      ? 'The difference is unavailable because at least one run has incomplete price or signal data.'
      : 'Switching on the entry conditions changed net P&L by '+money(totals[0]-totals[1])+'.';
  }
  async function run(event) {
    event.preventDefault();invalidate();
    const current=version, archive=manifest, prices=history, status=el('cxReplayStatus');
    try {
      const expiry=el('btExpirySelect').value;
      const c=config(); RecordedReplay.validate(c);
      const baseline=el('btCompareRules').checked && c.criteria.length ? {...c,criteria:[]} : null;
      const selected=selectedDays();
      const outsideSession=date=>{
        const session=TradingSessions.session(date);
        if (!session) return false;
        const minutes=time=>Number(time.slice(0,2))*60+Number(time.slice(3));
        return minutes(c.end)<session.startMins || minutes(c.start)>session.endMins ||
          (minutes(c.start)>=session.breakStart && minutes(c.end)<session.breakEnd);
      };
      const noSessionEntry=date=>({date,strat:c.structure,incomplete:false,unclosed:false,outside:true,
        reason:'The entry window falls outside exchange trading hours'});
      const recorded=new Set(selected.map(s=>s.date));
      const knownDays = new Set(recordings().map(item => item.date));
      // Bound iteration to the selected, supported archive range.
      const days = [...knownDays].sort();
      const first = c.from > days[0] ? c.from : days[0];
      const last = c.to < days.at(-1) ? c.to : days.at(-1);
      for (let t=Date.parse(first+'T00:00:00Z'); t<=Date.parse(last+'T00:00:00Z'); t+=86400000) {
        const day = new Date(t).toISOString().slice(0,10);
        if (TradingSessions.session(day)) knownDays.add(day);
      }
      for (const [date, day] of Object.entries(prices[c.symbol] || {})) {
        if (day.indexClose > 0) knownDays.add(date);
      }
      const missing = [...knownDays].filter(date => inRange(date) && (!expiry || date <= expiry) && !recorded.has(date))
        .map(date => outsideSession(date)?noSessionEntry(date):({date, strat:c.structure, incomplete:true, unclosed:false,
          exp:expiry || undefined,reason:'The index traded, but this option recording is missing'+(expiry?' for expiry '+expiry:'')}));
      el('runBacktestBtn').disabled=true; status.textContent='Loading recorded prices…';
      let next=0,done=0; const outcomes=new Array(selected.length);
      const baselineOutcomes=baseline ? new Array(selected.length) : null;
      const workers=await Promise.allSettled(Array.from({length:Math.min(4,selected.length)},async()=>{
        while(next<selected.length && version===current) {
          const i=next++, item=selected[i];
          if (outsideSession(item.date)) {
            outcomes[i]={rows:[],skips:[noSessionEntry(item.date)]};
            if (baseline) baselineOutcomes[i]=outcomes[i];
            continue;
          }
          try {
            let session=cache.get(item.sha256);
            if (!session) {
              session=await readRecordedSession(item,archive.archiveRevision,read,collectorUrl);
              if (session.schema!==1 || session.symbol!==item.symbol || session.date!==item.date || session.expiry<session.date ||
                  session.points?.length!==item.points || session.points[0]?.at!==item.first || session.points.at(-1)?.at!==item.last)
                throw new Error('The archived session does not match the index and recording listed.');
              if(cache.size>=8) cache.delete(cache.keys().next().value);
              cache.set(item.sha256,session);
            }
            const contract=expiry && expiry!==session.expiry ? session.otherExpiries?.[expiry] : session;
            if (!contract || (expiry && contract.expiry!==expiry)) throw new Error('Expiry does not match the recorded contract.');
            outcomes[i]=RecordedReplay.replay([contract],archive,c);
            const skip=outcomes[i].skips[0];
            if (skip) {
              skip.exp=contract.expiry;
              // Offer the weaker mode only when it can actually close this skipped trade.
              if (skip.incomplete && c.priceMode==='verified' && contract.source!=='Dhan traded minute close')
                skip.canRetryMarks=RecordedReplay.replay([contract],archive,{...c,priceMode:'marks'}).rows.length>0;
            }
            if (baseline) baselineOutcomes[i]=RecordedReplay.replay([contract],archive,baseline);
          } catch (error) {
            const failed={rows:[],skips:[{date:item.date,strat:c.structure,incomplete:true,unavailable:true,
              reason:'Recording unavailable. '+error.message}]};
            outcomes[i]=failed;
            if (baseline) baselineOutcomes[i]=failed;
          }
          if(current===version)status.textContent='Loaded '+(++done)+' of '+selected.length+' trading days…';
        }
      }));
      if(current!==version)return;
      const failure=workers.find(r=>r.status==='rejected'); if(failure)throw failure.reason;
      lastRun={archive,prices,priceMode:c.priceMode,expiry,slippage:c.slipUnit==='percent' ? {slipPercent:c.slip} : {slipTicks:c.slip},
        rows:outcomes.flatMap(r=>r.rows).sort((a,b)=>a.date.localeCompare(b.date)||a.exitAt.localeCompare(b.exitAt)),
        skips:outcomes.flatMap(r=>r.skips).concat(missing).sort((a,b)=>a.date.localeCompare(b.date))};
      if (manifest !== archive || history !== prices) el('btLoadStatus').textContent='Archive updated. Run the strategy again for the latest results.';
      show(lastRun);
      showRuleComparison(lastRun,baseline && {
        rows:baselineOutcomes.flatMap(r=>r.rows),skips:baselineOutcomes.flatMap(r=>r.skips).concat(missing)
      });
      const counts=recordedSelectionCounts(lastRun);
      status.textContent='Selected legs · '+counts.eligible+' eligible '+(counts.eligible===1?'day':'days')+
        ', '+counts.entered+' '+(counts.entered===1?'entry':'entries')+', '+counts.closed+' closed.'+
        (counts.incomplete?' Missing price or signal data can change the result.':'');
      if (!el('workspaceBacktest').hidden && !el('recordedPanel').hidden) el('btSimpleAmount').focus();
    } catch(error) {
      if(current===version)status.textContent=error.message;
    } finally {if(current===version)el('runBacktestBtn').disabled=!el('btLegs').childElementCount;}
  }
  function download() {
    if(!lastRun || (!lastRun.rows.length && !lastRun.skips.length))return;
    const keys=['date','sym','exp','legs','lotSize','lots','slipTicks','entryAt','exitAt','gross','cost','net','capital','exitReason','source','entrySource','exitSource','outcome','reason','strikeSelection','entryPremiumBasis','priceMode','entrySpot','hvAsOf',...signalFields,'slipPercent'];
    keys.push('shortCallNotional','shortPutNotional','signedDeltaNotional','referenceEquity','deltaPctEquity','stressModel','entryPositions','scenarioPnlInr','stressUnavailable','stopEvidence',
      'requestedExpiry','eligibleDay','archiveRevision','recordingSha256','priceTimesIST');
    const esc=value=>{
      const safe=typeof value==='string' && /^[=+@\-\t\r]/.test(value) ? "'"+value : value;
      return '"'+String(safe??'').replaceAll('"','""')+'"';
    };
    const outcomes=lastRun.rows.map(r=>({...r,priceTimesIST:recordedPriceTimes(r),outcome:'Completed'})).concat(lastRun.skips.map(s=>({
      date:s.date,sym:el('btSymbolSelect').value,priceMode:lastRun.priceMode,...lastRun.slippage,
      exp:s.exp,risk:s.risk,stops:s.stops,outcome:s.outside?'Outside hours':s.unclosed?'Unresolved exit':s.incomplete?'Incomplete entry':'No entry',reason:s.reason})));
    const hashes=new Map(lastRun.archive.sessions.filter(s=>s.symbol===el('btSymbolSelect').value).map(s=>[s.date,s.sha256]));
    for (const row of outcomes) Object.assign(row,{requestedExpiry:lastRun.expiry || 'Automatic',eligibleDay:row.outcome!=='Outside hours',
      archiveRevision:lastRun.archive.archiveRevision,recordingSha256:hashes.get(row.date)});
    for (const row of outcomes) if (row.risk) {
      const r=row.risk;
      Object.assign(row,{shortCallNotional:r.shortCall,shortPutNotional:r.shortPut,signedDeltaNotional:r.signedDelta,referenceEquity:r.equity,
        deltaPctEquity:r.equity && Number.isFinite(r.signedDelta)?100*r.signedDelta/r.equity:null,entryPositions:JSON.stringify(r.positions),
        stressModel:r.carry?JSON.stringify({model:'Spot BSM, fixed entry time and strikes',...r.carry}):null,
        scenarioPnlInr:r.scenarios.length?JSON.stringify(r.scenarios):null,stressUnavailable:r.reason,stopEvidence:JSON.stringify(row.stops)});
    }
    const csv=[keys.join(','),...outcomes.sort((a,b)=>a.date.localeCompare(b.date)).map(r=>keys.map(k=>esc(r[k])).join(','))].join('\r\n');
    const a=document.createElement('a');
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8;'}));
    a.href=url; a.download='volatility_lab_'+el('btSymbolSelect').value.toLowerCase()+'_custom_backtest.csv';
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  async function workspace() {
    const active=location.hash==='#backtest' || location.hash==='#backtest/recorded';
    el('workspaceOptions').hidden=active;el('workspaceOptions').classList.toggle('hidden',active);
    el('workspaceBacktest').hidden=!active;
    for (const [id,selected] of [['wsOptionsBtn',!active],['wsBacktestBtn',active]]) {
      el(id).classList.toggle('active',selected);
      if (selected)el(id).setAttribute('aria-current','page');else el(id).removeAttribute('aria-current');
    }
    el('workspaceTitle').textContent=active?'Backtest archive':'Volatility research';
    el('workspaceDescription').textContent=active?'Build a trade and see how it did on past trading days.':'Indian index option volatility by expiry.';
    if(!active || el('recordedPanel').hidden || document.hidden || loading)return;
    loading=true;el('btRetry').hidden=true;
    if (!manifest) el('btLoadStatus').textContent='Loading the archive…';
    try {
      // Each replay verifies its own recording. The older-price explorer can load independently.
      const dailyPrices=read('historical-prices.json').then(r=>r.json()).catch(()=>null);
      const [,m]=await Promise.all([import(new URL('backtest-replay.js'+replayVersion,root).href),
        read('replay/manifest.json').then(r=>r.json())]);
      if(m.schema!==1 || !Array.isArray(m.sessions))throw new Error('The archive could not be opened.');
      const initial=!manifest;
      if (initial || JSON.stringify(m)!==JSON.stringify(manifest)) {
        manifest=m;selectIndex(!initial);
        if (initial) applyTemplate();
      }
      el('btContent').hidden=false;
      el('btLoadStatus').textContent='';
      const h=await dailyPrices;
      const havePrices=h && typeof h==='object' && !Array.isArray(h) && Object.keys(h).length>0;
      if (havePrices && JSON.stringify(h)!==JSON.stringify(history)) {
        history=h;selectIndex(true);
      }
      const notice=[];
      if (!havePrices) {
        notice.push(Object.keys(history).length ? 'Older daily prices could not refresh. Showing the last loaded daily readings.' : 'Older daily prices are unavailable.');
        el('btRetry').hidden=false;
      }
      if (lastRun && (lastRun.archive !== manifest || lastRun.prices !== history))
        notice.push('Archive updated. Run the strategy again for the latest results.');
      el('btLoadStatus').textContent=notice.join(' ');
    } catch(error){el('btLoadStatus').textContent=manifest?'Archive refresh failed. Showing the last loaded recordings.':error.message;el('btRetry').hidden=false;}
    finally{loading=false;}
  }
  el('btGroupBy').addEventListener('change', showPeriods);
  el('btForm').addEventListener('submit',run);
  el('btRetryMarks').addEventListener('click',()=>{
    el('btPriceMode').value='marks';
    invalidate();
    el('btForm').requestSubmit();
  });
  function formEdited(event) {
    if (event.target.id!=='btTemplate') invalidate();
  }
  el('btForm').addEventListener('input',formEdited);
  el('btForm').addEventListener('change',formEdited);
  function updateExitUnit() {
    const unit=el('btExitUnit').value==='cash'?'₹ per lot':'% of entry premium';
    for (const label of el('btAdvanced').querySelectorAll('[data-exit-unit]')) label.textContent=unit;
  }
  el('btExitUnit').addEventListener('change',updateExitUnit);
  function updateSlipUnit() {
    const percent=el('btSlipUnit').value==='percent', amount=el('btSlippageTicks');
    el('btSlipLabel').textContent=percent?'%':'ticks';
    amount.max=percent?'100':'10';
    amount.step=percent?'any':'0.5';
  }
  el('btSlipUnit').addEventListener('change',updateSlipUnit);
  el('btSymbolSelect').addEventListener('change',selectIndex);
  for (const id of ['cxFrom','cxTo','cxWeekday']) el(id).addEventListener('change',refreshExpiries);
  el('btAddLeg').addEventListener('click',()=>{newLeg().querySelector('select').focus();invalidate();});
  el('btApplyTemplate').addEventListener('click',applyTemplate);
  el('btSaveSetup').addEventListener('click',saveSetup);
  el('btLoadSetup').addEventListener('click',loadSetup);
  el('btDeleteSetup').addEventListener('click',deleteSetup);
  setupPicker.addEventListener('change',setupButtons);
  setupName.addEventListener('input',setupButtons);
  el('btSavedSetups').addEventListener('toggle',()=>{if (el('btSavedSetups').open) listSetups();});
  window.addEventListener('storage',event=>{if (event.key===null || event.key.startsWith(setupPrefix)) listSetups();});
  el('btPriceDate').addEventListener('change',priceDay);
  el('btExpirySelect').addEventListener('change',priceDay);
  el('downloadBtCsvBtn').addEventListener('click',download);
  el('btRetry').addEventListener('click',workspace);
  window.addEventListener('recorded-backtest-open',workspace);
  const refreshRecorded=()=>{ if (!document.hidden && location.hash==='#backtest/recorded') workspace(); };
  document.addEventListener('visibilitychange',refreshRecorded);
  window.addEventListener('online',refreshRecorded);
  setInterval(refreshRecorded,300000);
  window.addEventListener('hashchange',workspace);
  workspace();
}
