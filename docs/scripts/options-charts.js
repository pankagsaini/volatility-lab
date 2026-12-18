/* Captured broker observations used by the options desk charts. */
const OptionsCharts = (() => {
  const positive = value => typeof value === 'number' && Number.isFinite(value) && value > 0;
  function smile(row) {
    const chain = row.chain || [];
    const atm = chain.find(n => n.k === row.atm);
    const prefix = row.eod ? 'close' : 'u';
    const callIv = atm?.[prefix+'CallIv'], putIv = atm?.[prefix+'PutIv'];
    const atmIv = row.atmEvidence !== false && positive(callIv) && positive(putIv) ? (callIv+putIv)/2 : null;
    function wing(call, target) {
      const deltaKey = prefix+(call?'CallDelta':'PutDelta');
      const ivKey = prefix+(call?'CallIv':'PutIv');
      const eligible = chain.filter(n => positive(row.spot) && (call ? n.k > row.spot : n.k < row.spot)
        && (row.eod || (!n[call?'cSmileIssue':'pSmileIssue'] && !n[call?'cWide':'pWide']))
        && positive(n[ivKey]) && positive(call ? n[deltaKey] : -n[deltaKey]) && Math.abs(n[deltaKey]) <= 1);
      eligible.sort((a,b) => Math.abs(Math.abs(a[deltaKey]) - target) - Math.abs(Math.abs(b[deltaKey]) - target) || a.k - b.k);
      const n = eligible[0];
      if (!n || Math.abs(Math.abs(n[deltaKey]) - target) > .0250000001) return null;
      return {strike:n.k, iv:n[ivKey], delta:n[deltaKey]};
    }
    return [wing(false,.10), wing(false,.25), atmIv === null ? null : {strike:atm.k,iv:atmIv}, wing(true,.25), wing(true,.10)];
  }
  // Work on the original strike grid. Taking a slice before checking IV keeps
  // absent legs as gaps and prevents a thin chain from pulling in distant tails.
  function strikeSmile(snap, atmMark, width) {
    if (!snap) return [];
    const mid = snap.rows.findIndex(r => r.k === snap.atm);
    if (mid < 0) return [];
    const radius = [3,5,10,20].includes(width) ? width : 20;
    return snap.rows.slice(Math.max(0,mid-radius),mid+radius+1).map(row => {
      const x = row.k;
      const atm = x === snap.atm;
      const leg = x < snap.atm ? 'put' : 'call';
      const value = atm ? atmMark?.iv : row[leg][0];
      const flag = atm ? row.callFlag || row.putFlag : row[leg+'Flag'];
      return {x, y:positive(value) ? value : null, side:atm ? 'ATM' : leg, flag:flag || ''};
    });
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
    if (/^Theoretical/.test(name)) return '√t benchmark';
    if (/^OIData/.test(name)) return 'NSE median';
    if (/^Call-minus-put/.test(name)) return 'Net OI gamma';
    return name.replace(/\s*\([^)]*\)/g, '').trim();
  }
  function resolveForecast(state, symbol, {expiry}) {
    const series = state?.forecasts?.[symbol];
    const matches = (series?.expiries || []).filter(item => item.expiry === expiry);
    const record = matches[0];
    const sourced = TradingSessions.annualSourced(expiry);
    const estimated = !sourced && record?.calendar_status === 'Estimated weekday horizon' &&
      TradingSessions.sourced(record.training_through) && Number.isInteger(record.estimated_sessions) &&
      record.estimated_sessions > 0 && record.estimated_sessions <= 265 && record.egarch == null;
    if ((!sourced && !estimated) || record?.calendar_status === 'Provisional future holidays')
      return {reason:String(expiry).slice(0,4) + ' calendar pending'};
    if (sourced && record?.calendar_status === 'Estimated weekday horizon') return {reason:'Forecast refresh pending'};
    if ((!estimated && !Number.isFinite(TradingSessions.expiryMillis(expiry))) || record?.calendar_status === 'Closed or unverified session')
      return {reason:'Expiry session unverified'};
    if (!record) return {reason:'Forecast pending'};
    if (matches.length !== 1) return {reason:'Duplicate forecasts'};
    const anchor = Date.parse(record.as_of);
    const trainingSession = record.training_through && TradingSessions.session(record.training_through);
    const trainingClose = trainingSession && Date.parse(record.training_through+'T00:00:00+05:30') + trainingSession.endMins*60000;
    if (!Number.isFinite(anchor) || anchor !== trainingClose || !/(Z|[+-]\d\d:\d\d)$/.test(record.as_of) ||
        record.training_through >= expiry ||
        record.training_through !== new Date(anchor + 19800000).toISOString().slice(0,10) ||
        (series.training_through && series.training_through !== record.training_through))
      return {reason:'Training date unverified'};
    if ((estimated && record.egarch != null) || (!estimated && record.estimated_egarch != null))
      return {reason:'Forecast refresh pending'};
    if (!positive(estimated ? record.estimated_egarch : record.egarch) || !['Ready', 'PerformanceWarning'].includes(record.status === undefined ? 'Ready' : record.status))
      return {reason:'Model unavailable'};
    return {record, estimated};
  }
  function forecast(state, symbol, row) {
    const {record, estimated} = resolveForecast(state, symbol, row);
    return estimated ? null : record || null;
  }
  function comparison(state, symbol, row, archive) {
    const captured = Date.parse(row.ivCapturedAt || row.archivedAsOf);
    const day = stamp => Number.isFinite(stamp) ? new Date(stamp + 19800000).toISOString().slice(0,10) : '';
    const iv = positive(row.brokerAtmIv) ? row.brokerAtmIv : null;
    const sessionDay = day(captured);
    const release = archive?.forecastAt(symbol, row.expiry, sessionDay, captured);
    if (release) return {iv, egarch:release.values[row.expiry], context:iv === null ? 'Forecast only' : 'Available at capture',
      training:release.training, available:release.available_at, estimatedSessions:null, egarchGap:null};
    const {record, reason, estimated} = resolveForecast(state, symbol, row);
    const forecastAt = Date.parse(record?.as_of);
    const generated = Date.parse(state?.forecasts?.[symbol]?.generated_at || state?.forecast_update?.generated_at);
    const seen = state?.forecasts?.[symbol]?.observed_at ?? state?.forecastObservedAt;
    // First observation is a conservative upper bound on when this release became available.
    const hasGeneration = !!record && Number.isFinite(generated) && forecastAt <= generated
      && record.training_through <= day(forecastAt);
    // An expiry with no broker observation may show a labelled standalone forecast.
    // Never draw a later, stale or undated release beside a captured IV.
    const standalone = !row.ivCapturedAt && !row.archivedAsOf && iv === null;
    const session = sessionDay && TradingSessions.session(sessionDay);
    const cutoff = session && Math.min(captured, Date.parse(sessionDay+'T00:00:00+05:30') + session.endMins*60000);
    let blocked = reason;
    if (record && !standalone) {
      if (hasGeneration && generated > captured) blocked = 'Generated after capture';
      else if (!cutoff || !hasGeneration || !(generated <= seen && seen <= cutoff)) blocked = 'Timing unverified';
      else if (record.training_through !== TradingSessions.previous(sessionDay)) blocked = 'Training session mismatch';
    }
    const context = blocked || (iv === null ? 'Forecast only' : 'Available at capture');
    const egarch = blocked ? null : estimated ? record.estimated_egarch : record.egarch;
    return {iv, egarch, reason:blocked, context, estimatedSessions:!blocked && estimated ? record.estimated_sessions : null,
      training:!blocked ? record.training_through : null, egarchGap:null}; // Broker annualization is unverified.
  }
  return {smile, strikeSmile, straddleSeries, tooltipName, forecast, comparison};
})();
