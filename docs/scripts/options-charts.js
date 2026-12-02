/* Captured broker observations used by the options desk charts. */
const OptionsCharts = (() => {
  const positive = value => typeof value === 'number' && Number.isFinite(value) && value > 0;
  function smile(row) {
    const chain = row.chain || [];
    const atm = chain.find(n => n.k === row.atm);
    const atmIv = atm && positive(atm.uCallIv) && positive(atm.uPutIv) ? (atm.uCallIv + atm.uPutIv) / 2 : null;
    function wing(call, target) {
      const deltaKey = call ? 'uCallDelta' : 'uPutDelta';
      const ivKey = call ? 'uCallIv' : 'uPutIv';
      const eligible = chain.filter(n => positive(row.spot) && (call ? n.k > row.spot : n.k < row.spot)
        && positive(n[ivKey]) && positive(call ? n[deltaKey] : -n[deltaKey]) && Math.abs(n[deltaKey]) <= 1);
      eligible.sort((a,b) => Math.abs(Math.abs(a[deltaKey]) - target) - Math.abs(Math.abs(b[deltaKey]) - target) || a.k - b.k);
      const n = eligible[0];
      if (!n || Math.abs(Math.abs(n[deltaKey]) - target) > .0250000001) return null;
      return {strike:n.k, iv:n[ivKey], delta:n[deltaKey]};
    }
    return [wing(false,.10), wing(false,.25), atmIv === null ? null : {strike:atm.k,iv:atmIv}, wing(true,.25), wing(true,.10)];
  }
  function straddleSeries(row) {
    const points = (row.intraday || []).filter(p => p.expiry === row.expiry && p.atm === (row.straddleStrike || row.atm) &&
      Number.isFinite(Date.parse(p.markAt || p.snapshotId)) && p.ivSource === 'Upstox option_greeks.iv')
      .sort((a,b) => Date.parse(a.markAt || a.snapshotId) - Date.parse(b.markAt || b.snapshotId));
    const day = stamp => Number.isFinite(Date.parse(stamp)) ? new Date(Date.parse(stamp) + 19800000).toISOString().slice(0,10) : '';
    const session = String(row.sessionDate || day(row.ivCapturedAt) || day(points.at(-1)?.snapshotId || points.at(-1)?.markAt)).slice(0,10);
    return points.filter(p => session && day(p.snapshotId || p.markAt) === session)
      .map(p => ({...p, strad:p.markSource === 'paired_book_mid' && p.cQuoteAt && p.pQuoteAt ? p.strad : null}));
  }
  function tooltipName(label) {
    const name = String(label || '');
    if (/EGARCH/i.test(name)) return 'EGARCH';
    if (/^(Captured |ATM IV)/.test(name)) return 'IV';
    if (/^Expiring front/.test(name)) return 'IV (0DTE)';
    if (/^VRP Spread/.test(name)) return 'IV − HV30';
    if (/^Spread:/.test(name)) return 'IV − HV10';
    if (/^Reference Threshold/.test(name)) return 'Threshold';
    if (/^Call \+ put/.test(name)) return 'Straddle';
    if (/^Theoretical/.test(name)) return '√t benchmark';
    if (/^OIData/.test(name)) return 'NSE median';
    if (/^Call-minus-put/.test(name)) return 'Net OI gamma';
    if (/^Underwater/.test(name)) return 'Drawdown';
    if (/^Cumulative/.test(name)) return /Net/.test(name) ? 'Cumulative net P&L' : 'Cumulative gross P&L';
    if (/^Net P&L After/.test(name)) return 'Net P&L';
    if (/^Expiry P&L/.test(name)) return 'Expiry P&L';
    return name.replace(/\s*\([^)]*\)/g, '').trim();
  }
  function heatStyle(value, maxAbs) {
    if (!Number.isFinite(value) || value === 0 || !(maxAbs > 0)) return 'background:#111b29;color:#dbe5f2';
    // One symmetric scale for all cells; retain signed numbers for accessibility.
    const intensity = Math.sqrt(Math.min(1, Math.abs(value) / maxAbs));
    const lightness = (90 - 66 * intensity).toFixed(1);
    const hue = value > 0 ? 153 : 355;
    const l = Number(lightness) / 100, a = .52 * Math.min(l, 1-l);
    const rgb = [0,8,4].map(n => {
      const k = (n + hue / 30) % 12;
      const channel = l - a * Math.max(-1, Math.min(k-3, 9-k, 1));
      return channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4;
    });
    const luminance = rgb[0]*.2126 + rgb[1]*.7152 + rgb[2]*.0722;
    return 'background:hsl(' + hue + ' 52% ' + lightness + '%);color:' +
      (luminance < .179 ? '#ffffff' : '#000000') + ';font-weight:600';
  }
  function forecast(state, symbol, row) {
    const record = state?.forecasts?.[symbol]?.expiries?.find(item => item.expiry === row.expiry);
    // Forecast context is never copied into broker IV or historical observations.
    return record && Number.isFinite(Date.parse(record.as_of)) && record.training_through ? record : null;
  }
  function auditedTrade(row) {
    const decision = Date.parse(row.decision_at), available = Date.parse(row.available_at);
    return row.provenance_status === 'VALIDATED_EVENT_TIME_TWO_SIDED_BOOK'
      && Number.isFinite(decision) && Number.isFinite(available) && available <= decision
      && row.entry_source && row.exit_source && positive(row.unitLegs)
      && [row.gross,row.charges,row.capital].every(Number.isFinite) && row.capital > 0;
  }
  function comparison(state, symbol, row) {
    const record = forecast(state, symbol, row);
    const captured = Date.parse(row.ivCapturedAt || row.archivedAsOf);
    const forecastAt = Date.parse(record?.as_of);
    const day = stamp => Number.isFinite(stamp) ? new Date(stamp + 19800000).toISOString().slice(0,10) : '';
    const generated = Date.parse(state?.forecast_update?.generated_at);
    const hasGeneration = !!record && Number.isFinite(generated) && forecastAt <= generated
      && record.training_through <= day(forecastAt);
    let context = 'Timing unverified';
    if (!record) context = 'Unavailable';
    else if (hasGeneration && generated > captured) context = 'Generated after capture';
    else if (hasGeneration && Number.isFinite(captured)) {
      const window = TradingSessions.session(day(captured));
      const minute = Math.floor((captured - Date.parse(day(captured) + 'T00:00:00+05:30')) / 60000);
      const expected = window && minute >= window.endMins ? day(captured) : TradingSessions.previous(day(captured));
      context = record.training_through === expected ? 'Generated by capture time' : 'Generated by capture time · stale training session';
    }
    const iv = positive(row.brokerAtmIv) ? row.brokerAtmIv : null;
    const egarch = positive(record?.egarch) ? record.egarch : null;
    return {iv, egarch, context, training:record?.training_through || null,
      egarchGap:null}; // Native broker IV annualization is unverified.
  }
  function mergeStraddleMarks(catalog, day, rows, asOf) {
    const through = Date.parse(asOf);
    for (const [symbol,items] of Object.entries(catalog)) {
      for (const item of items) {
        const points = rows[symbol+'|'+item.expiry];
        if (!Array.isArray(points) || item.sessionDate !== day) continue;
        const anchor = new Map((item.intraday || []).map(p => [Date.parse(p.markAt),p]));
        const dual = new Map((item.dualIntraday || []).map(p => [Date.parse(p.markAt),p]));
        for (const tuple of points) {
          if (!Array.isArray(tuple) || tuple.length !== 9) continue;
          const [k,ivAt,stamp,iv,mid,cAt,pAt,rollK,rollMid] = tuple;
          if (k !== item.straddleStrike || !Number.isSafeInteger(stamp) || !(stamp <= through)) continue;
          const local = new Date(stamp+19800000).toISOString();
          if (local.slice(0,10) !== day) continue;
          const fresh = value => Number.isSafeInteger(value) && stamp-value >= 0 && stamp-value <= 120000;
          const valid = positive(mid) && fresh(cAt) && fresh(pAt) && Math.abs(cAt-pAt) <= 30000;
          const markAt = new Date(stamp).toISOString(), t = local.slice(11,16);
          if (!anchor.has(stamp)) anchor.set(stamp,{expiry:item.expiry,atm:k,t,markAt,
            snapshotId:fresh(ivAt) ? new Date(ivAt).toISOString() : null,
            iv:fresh(ivAt) && positive(iv) ? iv : null,ivSource:'Upstox option_greeks.iv',
            strad:valid ? mid : null,markSource:valid ? 'paired_book_mid' : null,
            cQuoteAt:valid ? new Date(cAt).toISOString() : null,pQuoteAt:valid ? new Date(pAt).toISOString() : null});
          if (!dual.has(stamp) && (valid || (positive(rollK) && positive(rollMid)))) {
            dual.set(stamp,{markAt,t,anchorK:k,anchorStrad:valid ? mid : null,
              rollAtm:positive(rollK) ? rollK : null,rollStrad:positive(rollK) && positive(rollMid) ? rollMid : null,source:'paired_book_mid'});
          }
        }
        const ordered = map => Array.from(map.values()).sort((a,b) => Date.parse(a.markAt)-Date.parse(b.markAt));
        item.intraday = ordered(anchor); item.dualIntraday = ordered(dual);
      }
    }
  }
  function typicalRange(datasets) {
    const values = datasets.filter(ds => !ds.label?.startsWith('Reference Threshold'))
      .flatMap(ds => ds.data.filter(Number.isFinite)).sort((a,b) => a-b);
    if (values.length < 5) return null;
    // Tukey fences isolate outliers even in a short, ten-session view.
    const quantile = fraction => {
      const position = (values.length - 1) * fraction, lower = Math.floor(position);
      return values[lower] + (values[Math.ceil(position)] - values[lower]) * (position - lower);
    };
    const q1 = quantile(.25), q3 = quantile(.75), iqr = q3-q1;
    const typical = values.filter(value => value >= q1-1.5*iqr && value <= q3+1.5*iqr);
    const lo = typical[0], hi = typical.at(-1), pad = Math.max((hi-lo)*.08,.1);
    return {min:lo-pad,max:hi+pad,outside:values.filter(v => v < lo-pad || v > hi+pad).length};
  }

  function chartDataTable(canvas, data, options) {
    if (!canvas.parentElement) return;
    const id = canvas.id + 'Values';
    let details = document.getElementById(id);
    if (!details) {
      details = document.createElement('details');
      details.id = id;
      details.className = 'chart-values';
      const summary = document.createElement('summary');
      summary.textContent = 'View chart data';
      details.append(summary);
      (canvas.closest('.term-plot') || canvas.parentElement).after(details);
    }
    function populate() {
      if (!details.open) return;
      const table = document.createElement('table');
      const caption = table.createCaption();
      caption.textContent = canvas.getAttribute('aria-label');
      const header = table.createTHead().insertRow();
      for (const label of ['Observation','Series','Value']) {
        const cell = document.createElement('th');
        cell.scope = 'col'; cell.textContent = label; header.append(cell);
      }
      const body = table.createTBody();
      const unit = options.plugins?.directLabelsPlugin?.unit || '';
      for (const ds of data.datasets) {
        ds.data.forEach((point,index) => {
          const object = point && typeof point === 'object';
          const y = object ? point.y : point;
          let x = (object ? point.expiry || point.capturedAt || point.x : null) ?? data.labels?.[index] ?? index+1;
          if (point?.capturedAt) x = new Date(point.capturedAt).toLocaleString('en-GB',{timeZone:'Asia/Kolkata'}) + ' IST';
          else if (object && canvas.id === 'straddleMainCanvas' && options.scales?.x?.title?.text === 'Capture time (IST)')
            x = String(Math.floor(point.x/60)).padStart(2,'0') + ':' + String(point.x%60).padStart(2,'0') + ' IST';
          if (ds.strikes?.[index]) x += ' · strike ' + ds.strikes[index];
          const tr = body.insertRow();
          for (const value of [x,ds.label,Number.isFinite(y) ? (unit === '₹' ? '₹' : '') +
            y.toLocaleString('en-IN',{maximumFractionDigits:4}) + (unit === '₹' ? '' : unit) : 'Unavailable'])
            tr.insertCell().textContent = value;
        });
      }
      const region = document.createElement('div');
      region.className = 'chart-values-scroll'; region.tabIndex = 0;
      region.setAttribute('role','region'); region.setAttribute('aria-label',caption.textContent + ' data');
      if (body.rows.length) region.append(table);
      else region.textContent = 'No observations for this selection.';
      details.querySelector('div')?.remove();
      details.append(region);
    }
    details.ontoggle = populate;
    populate();
  }
  return {mergeStraddleMarks, typicalRange, chartDataTable, smile, straddleSeries, tooltipName, heatStyle, forecast, comparison, auditedTrade};
})();
