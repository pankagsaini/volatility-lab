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
    if (/^VRP\((10|30)\)/.test(name)) return name.split(' · ')[0];
    if (/^VRP Spread/.test(name)) return 'IV − HV30';
    if (/^Spread:/.test(name)) return 'IV − HV10';
    if (/^Theoretical/.test(name)) return '√t benchmark';
    if (/^OIData/.test(name)) return 'NSE median';
    if (/^Call-minus-put/.test(name)) return 'Net OI gamma';
    return name.replace(/\s*\([^)]*\)/g, '').trim();
  }
  function resolveForecast(state, symbol, row) {
    return resolveSeries(state?.forecasts?.[symbol], row);
  }
  function resolveSeries(series, {expiry}) {
    const matches = (series?.expiries || []).filter(item => item.expiry === expiry);
    const record = matches[0];
    const sourced = TradingSessions.annualSourced(expiry);
    const estimated = !sourced && record?.calendar_status === 'Estimated weekday horizon';
    if ((!sourced && !estimated) || record?.calendar_status === 'Provisional future holidays')
      return {reason:String(expiry).slice(0,4) + ' calendar pending'};
    if (sourced && record?.calendar_status === 'Estimated weekday horizon') return {reason:'Forecast refresh pending'};
    if ((!estimated && !Number.isFinite(TradingSessions.expiryMillis(expiry))) || record?.calendar_status === 'Closed or unverified session')
      return {reason:'Expiry session unverified'};
    if (!record) return {reason:'Forecast pending'};
    if (matches.length !== 1) return {reason:'Duplicate forecasts'};
    const anchor = stamp(record.as_of);
    const trainingSession = record.training_through && TradingSessions.session(record.training_through);
    const trainingClose = trainingSession && Date.parse(record.training_through+'T00:00:00+05:30') + trainingSession.endMins*60000;
    if (!Number.isFinite(anchor) || anchor !== trainingClose || record.training_through >= expiry ||
        record.training_through !== day(anchor) || (series.training_through && series.training_through !== record.training_through))
      return {reason:'Training date unverified'};
    if (estimated ? record.egarch != null || record.sessions != null
                  : record.estimated_egarch != null || record.estimated_sessions != null)
      return {reason:'Forecast refresh pending'};
    if (!positive(estimated ? record.estimated_egarch : record.egarch) ||
        !['Ready', 'PerformanceWarning'].includes(record.status === undefined ? 'Ready' : record.status))
      return {reason:'Model unavailable'};
    const count = TradingSessions.forecastSessions(record.training_through, expiry);
    if (!count || count !== (estimated ? record.estimated_sessions : record.sessions))
      return {reason:'Forecast horizon mismatch'};
    return {record, estimated};
  }
  const day = ms => Number.isFinite(ms) ? new Date(ms + 19800000).toISOString().slice(0,10) : '';
  const stamp = iso => /(Z|[+-]\d\d:\d\d)$/.test(iso) ? Date.parse(iso) : NaN;
  // Validate before installing a release, using the same calendar and model checks as the chart.
  function validPublication(series, generated, prior) {
    const rows = series?.expiries, training = series?.training_through;
    if (!Array.isArray(rows) || !rows.length || !Number.isFinite(generated) ||
        !/^\d{4}-\d{2}-\d{2}$/.test(training) || !TradingSessions.session(training)) return false;
    const seen = new Set();
    for (const row of rows) {
      const expiry = row?.expiry;
      if (row?.training_through !== training || !(stamp(row.as_of) <= generated) ||
          !(expiry > training) || !/^\d{4}-\d{2}-\d{2}$/.test(expiry) ||
          seen.has(expiry)) return false;
      seen.add(expiry);
      if (resolveSeries(series, row).record) continue;
      if (!TradingSessions.forecastSessions(training, expiry)) return false;
      // Preserve explicit withdrawals. Older calendar estimates can still supply listings,
      // but can never replace an eligible forecast or be promoted to a verified value.
      const withdrawn = row.egarch == null && row.estimated_egarch == null &&
        ['Awaiting sourced exchange calendar','Expiry is not a verified trading session.',
         'Calendar revised; forecast refresh required','Official calendar available; forecast refresh required'].includes(row.status);
      const superseded = row.calendar_status === 'Provisional future holidays' ||
        (row.calendar_status === 'Estimated weekday horizon' && TradingSessions.annualSourced(expiry));
      if (!withdrawn && !(superseded && !resolveSeries(prior, row).record)) return false;
    }
    // A truncated same-session publication must not silently lose a previously good expiry.
    return prior?.training_through !== training || !Array.isArray(prior.expiries) ||
      prior.expiries.every(row => !row || seen.has(row.expiry) || !resolveSeries(prior, row).record);
  }
  function forecastChanged(before, after) {
    // Compare the displayed horizon and values, not file clocks, key order or refresh metadata.
    const signature = series => JSON.stringify((series?.expiries || []).map(r => [
      r.expiry, r.training_through, r.sessions, r.egarch, r.estimated_sessions, r.estimated_egarch,
      r.status, r.calendar_status
    ]).sort((a,b) => a[0].localeCompare(b[0])));
    return signature(before) !== signature(after);
  }
  function generatedAt(state, symbol) {
    return stamp(state?.forecasts?.[symbol]?.generated_at ??
      (['NIFTY','BANKNIFTY'].includes(symbol) ? state?.forecast_update?.generated_at : null));
  }
  function forecast(state, symbol, row) {
    const {record, estimated} = resolveForecast(state, symbol, row);
    return estimated ? null : record || null;
  }
  // These projections belong to the latest completed close. Never copy them
  // into a captured row or use them to fill a historical quote-time comparison.
  function latestForecast(state, symbol, row, now = Date.now()) {
    const {record, reason, estimated} = resolveForecast(state, symbol, row);
    if (reason) return {reason};
    const today = day(now), hours = TradingSessions.session(today);
    const completed = hours && now >= Date.parse(today+'T00:00:00+05:30') + hours.endMins*60000
      ? today : TradingSessions.previous(today);
    if (!completed) return {reason:'Session calendar unverified'};
    if (row.expiry < today || (row.expiry === today && !(now < TradingSessions.expiryMillis(today))))
      return {reason:'Expiry passed'};
    if (record.training_through !== completed || state.forecasts[symbol].training_through !== completed)
      return {reason:'Latest close pending'};
    const generated = generatedAt(state, symbol);
    if (!(stamp(record.as_of) <= generated && generated <= now)) return {reason:'Release time unverified'};
    return {training:completed, generated, sessions:record.sessions, egarch:estimated ? record.estimated_egarch : record.egarch,
      estimatedSessions:estimated ? record.estimated_sessions : null};
  }
  function comparison(state, symbol, row, archive, verifiedAt = Date.now()) {
    const captured = stamp(row.ivCapturedAt || row.archivedAsOf);
    const iv = positive(row.brokerAtmIv) ? row.brokerAtmIv : null;
    const standalone = !row.ivCapturedAt && !row.archivedAsOf && iv === null;
    const reference = standalone ? verifiedAt : captured;
    const sessionDay = day(reference);
    const context = iv === null ? 'Forecast only' : 'Available at capture';
    const expired = sessionDay && (row.expiry < sessionDay ||
      (row.expiry === sessionDay && !(reference < TradingSessions.expiryMillis(row.expiry))));
    if (expired) return {iv,egarch:null,egarchGap:null,reason:'Expiry passed',context:'Expiry passed'};
    const release = !standalone && archive?.forecastAt(symbol, row.expiry, sessionDay, captured);
    if (release) return {iv, egarch:release.values?.[row.expiry] ?? release.estimates[row.expiry], context,
      training:release.training, generated:stamp(release.generated_at), available:release.available_at, egarchGap:null,
      sessions:release.values?.[row.expiry] ? release.sessions?.[row.expiry] : null,
      estimatedSessions:release.estimates?.[row.expiry] ? release.sessions[row.expiry] : null};
    const seen = state?.forecasts?.[symbol]?.observed_at ?? state?.forecastObservedAt;
    if (standalone) {
      const latest = latestForecast(state,symbol,row,verifiedAt);
      if (latest.egarch && !(generatedAt(state,symbol) <= seen && seen <= verifiedAt))
        return {iv,egarch:null,egarchGap:null,reason:'Timing unverified',context:'Timing unverified'};
      return {iv,egarch:null,egarchGap:null,context:latest.reason || context,...latest};
    }
    const {record, reason, estimated} = resolveForecast(state, symbol, row);
    const generated = generatedAt(state, symbol);
    const session = sessionDay && TradingSessions.session(sessionDay);
    const cutoff = session && Math.min(captured, Date.parse(sessionDay+'T00:00:00+05:30') + session.endMins*60000);
    let blocked = reason;
    if (record) {
      if (generated > captured) blocked = 'Generated after capture';
      else if (!cutoff || !(stamp(record.as_of) <= generated && generated <= seen && seen <= cutoff)) blocked = 'Timing unverified';
      else if (record.training_through !== TradingSessions.previous(sessionDay)) blocked = 'Training session mismatch';
    }
    const egarch = blocked ? null : estimated ? record.estimated_egarch : record.egarch;
    return {iv, egarch, reason:blocked, context:blocked || context, estimatedSessions:!blocked && estimated ? record.estimated_sessions : null,
      training:!blocked ? record.training_through : null, generated:!blocked ? generated : null,
      sessions:!blocked ? record.sessions : null, egarchGap:null}; // Broker annualization is unverified.
  }
  // Subtract cumulative variance only within one verified release. The caller
  // supplies adjacent listed expiries, never the next nonempty observation.
  function intervalForecast(near, far) {
    if (!near?.training || near.training !== far?.training || !Number.isFinite(near.generated) ||
        near.generated !== far.generated || near.available !== far.available ||
        ![near,far].every(c => !c.reason && !c.estimatedSessions && positive(c.egarch) &&
          Number.isInteger(c.sessions) && c.sessions > 0)) return null;
    const sessions = far.sessions - near.sessions;
    const variance = far.sessions * far.egarch ** 2 - near.sessions * near.egarch ** 2;
    return sessions > 0 && positive(variance) ? {egarch:Math.sqrt(variance / sessions), sessions} : null;
  }

  // Inspect the displayed strike, which can differ from the chain's spot ATM.
  // A trade or book warning does not replace the captured pair of broker IVs.
  function termQuality(row, view) {
    const node = row.chain?.find(n => n.k === (view.strike ?? row.atm));
    if (!node) return 'Quotes unverified';
    const issues = new Set();
    for (const p of ['c','p']) {
      const bid = node[p+'Bid'], ask = node[p+'Ask'], price = node[p+'Ltp'];
      const book = positive(bid) && positive(ask) && ask > bid;
      const issue = node[p+'SmileIssue'];
      if (node[p+'Wide'] || (book && 200*(ask-bid)/(ask+bid) > 3)) issues.add('Wide spread >3%');
      if (issue === 'Outside book' || (book && positive(price) && (price < bid || price > ask))) issues.add('LTP outside book');
      if (!book || !node[p+'QuoteAt'] || !positive(node[p+'BidQty']) || !positive(node[p+'AskQty'])) issues.add('Book unverified');
      if (!positive(price) || issue === 'No trade') issues.add('No trade');
      else if (issue === 'Old trade') issues.add('Old LTP');
      // The parser can reject an old timestamp while giving an outside-book
      // warning precedence. Do not claim that the source omitted a timestamp.
      else if (!node[p+'TradeAt']) issues.add(issue === 'Outside book' ? 'LTP time unverified' : 'Undated LTP');
    }
    if (!issues.size && (view.centerFlag || view.marks?.[2]?.flag)) issues.add('Indicative');
    return [...issues].join(' · ');
  }
  return {smile, strikeSmile, straddleSeries, validPublication, forecastChanged, latestForecast, tooltipName, forecast, comparison, intervalForecast, termQuality};
})();
