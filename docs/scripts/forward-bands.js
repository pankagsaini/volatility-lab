/* One-lot put-call parity at a single broker capture, in index points. */
const ForwardBands = (() => {
  const fullQuote = 'Upstox /v2/market-quote/quotes';
  const maxAge = 120000, maxSkew = 5000;
  function liveTimestamp(value) {
    if (/^\d{10,13}$/.test(String(value))) return Number(value) * (Number(value) < 1e11 ? 1000 : 1);
    return Date.parse(value || '');
  }

  function bookIssue(node, side, captured, lot) {
    const stamp = liveTimestamp(node[side+'QuoteAt']);
    if ((side !== 'f' && node[side+'BookSource'] !== fullQuote) || !Number.isFinite(stamp))
      return 'Missing timestamped full quote';
    if (stamp > captured || captured-stamp > maxAge) return 'Stale or future-dated quote';
    const bid = node[side+'Bid'], ask = node[side+'Ask'];
    if (!(Number.isFinite(bid) && Number.isFinite(ask) && bid > 0 && ask > bid))
      return 'Missing, locked or crossed book';
    const sizes = [node[side+'BidQty'], node[side+'AskQty']];
    if (!sizes.every(n => Number.isInteger(n) && n >= lot)) return 'Less than one lot or missing size';
    return null;
  }

  function rateAtCapture(receipt, captured) {
    const yieldPct = receipt?.yield_percent;
    if (!(Number.isFinite(yieldPct) && yieldPct > 0 && yieldPct < 30)) return null;
    const expected = Math.log1p(yieldPct/100*91/365)*365/91;
    const age = captured - liveTimestamp(receipt?.checked_at);
    const rate = receipt?.model_rate;
    return receipt?.source === 'https://www.rbi.org.in/' && /^[a-f0-9]{64}$/i.test(receipt.sha256) &&
      /(?:Z|[+-]\d\d:\d\d)$/.test(receipt.checked_at) && age >= 0 && age <= 7*86400000 &&
      Number.isFinite(rate) && Math.abs(rate-expected) <= 1e-9*expected ? rate : null;
  }

  function compare(left, right) {
    if (Math.max(left.last,right.last)-Math.min(left.first,right.first) > maxSkew) return 'Asynchronous';
    return left.lower > right.upper || right.lower > left.upper ? 'Disjoint' : 'Overlaps';
  }

  // The snapshot normalizer verifies underlying, expiry and unique strike before pairing sides.
  function inspect(row, receipts = [row?.forwardRateReceipt]) {
    const result = {reasons:[], excluded:{}, bands:[], count:row?.chain?.length || 0, paired:0, lot:null,
      comparisons:0, conflicts:0, common:null, future:null, futureIssue:null};
    const captured = liveTimestamp(row?.snapshotId);
    if (!result.count || !Number.isFinite(captured) || row.catalogueOnly || row.eod) {
      result.reasons.push('Awaiting a timestamped option chain for this expiry');
      return result;
    }
    const day = new Date(captured + 19800000).toISOString().slice(0,10);
    const lot = row.lotSize;
    if (row.catalogueDay !== day || !Number.isInteger(lot) || lot < 1) {
      result.reasons.push('No verified contract lot for the capture date and expiry');
      return result;
    }
    result.lot = lot;
    const expiry = TradingSessions.expirySession(row.expiry,row.symbol,row.exchangeWindow)?.end;
    const years = (expiry-captured)/(365*86400000);
    let rate = null;
    for (const receipt of receipts) {
      const validRate = rateAtCapture(receipt, captured);
      if (validRate !== null && (!result.receipt || liveTimestamp(receipt.checked_at) > liveTimestamp(result.receipt.checked_at))) {
        result.receipt = receipt;
        rate = validRate;
      }
    }
    result.cutoff = expiry;
    result.rate = rate;
    if (!(years > 0)) result.reasons.push('Positive time to a verified expiry cutoff unavailable');
    if (rate === null) result.reasons.push('No verified RBI rate as of capture');
    const carry = !result.reasons.length ? Math.exp(rate*years) : null;
    const future = row.futureBook;
    result.futureIssue = !future || future.expiry !== row.expiry ? 'No matching-expiry future book' :
      bookIssue(future,'f',captured,lot);
    if (!result.futureIssue) {
      const at = liveTimestamp(future.fQuoteAt);
      result.future = {lower:future.fBid,upper:future.fAsk,first:at,last:at};
    }
    for (const node of row.chain) {
      const call = liveTimestamp(node.cQuoteAt), put = liveTimestamp(node.pQuoteAt);
      const reason = bookIssue(node,'c',captured,lot) || bookIssue(node,'p',captured,lot) ||
        (Math.abs(call-put) > maxSkew ? 'Call and put more than 5 s apart' : null);
      if (reason) {
        result.excluded[reason] = (result.excluded[reason] || 0) + 1;
        continue;
      }
      result.paired++;
      if (carry === null) continue;
      const band = {strike:node.k, lower:node.k+carry*(node.cBid-node.pAsk),
        upper:node.k+carry*(node.cAsk-node.pBid), first:Math.min(call,put),last:Math.max(call,put),
        compared:0,conflicts:0};
      band.future = result.future ? compare(band,result.future) : null;
      for (const prior of result.bands) {
        const status = compare(band,prior);
        if (status === 'Asynchronous') continue;
        result.comparisons++;
        band.compared++;
        prior.compared++;
        if (status === 'Disjoint') {
          result.conflicts++;
          band.conflicts++;
          prior.conflicts++;
          band.conflictingStrike ??= prior.strike;
          prior.conflictingStrike ??= band.strike;
        }
      }
      result.bands.push(band);
    }
    const n = result.bands.length;
    if (n >= 2 && !result.conflicts && result.comparisons === n*(n-1)/2)
      result.common = [Math.max(...result.bands.map(b=>b.lower)),Math.min(...result.bands.map(b=>b.upper))];
    return result;
  }

  const fmt = n => n.toLocaleString('en-IN',{maximumFractionDigits:3});
  const ist = ms => new Date(ms).toLocaleString('en-GB',{timeZone:'Asia/Kolkata',hour12:false})+' IST';
  function summary(check) {
    const parts = [...check.reasons];
    if (check.lot)
      parts.push(check.paired+' of '+check.count+' strikes have a synchronized one-lot call and put book');
    if (check.conflicts) parts.push('Quote-quality flag · '+check.conflicts+' disjoint strike pair'+(check.conflicts===1?'':'s'));
    else if (check.common) parts.push('Common forward interval '+check.common.map(fmt).join('–')+' pts');
    else if (check.comparisons) parts.push('Compared strike pairs overlap · other books are asynchronous');
    else if (check.bands.length === 1) {
      const band = check.bands[0];
      parts.push('Strike '+fmt(band.strike)+' forward '+fmt(band.lower)+'–'+fmt(band.upper)+' pts');
      parts.push('Awaiting a second synchronized strike');
    } else if (check.bands.length > 1) parts.push('No two strikes are synchronized');
    if (check.bands.some(b=>b.future === 'Disjoint')) parts.push('Quote-quality flag · disjoint from matched future');
    return parts.join(' · ');
  }

  function render(doc, row, receipts) {
    const check = inspect(row,receipts), stamp = liveTimestamp(row?.snapshotId);
    const at = Number.isFinite(stamp) ? ist(stamp) : '';
    doc.getElementById('forwardBandSummary').textContent = [row?.symbol,row?.expiry,at,summary(check)].filter(Boolean).join(' · ');
    const future = check.future ? 'Matched future bid–ask '+fmt(check.future.lower)+'–'+fmt(check.future.upper)+' pts' :
      check.futureIssue && 'Matched future · '+check.futureIssue;
    doc.getElementById('forwardBandCoverage').textContent = [
      check.lot && 'Dated lot '+fmt(check.lot),
      Number.isFinite(check.rate) && 'RBI rate '+fmt(check.rate*100)+'% checked '+ist(liveTimestamp(check.receipt.checked_at)),
      Number.isFinite(check.cutoff) && 'Expiry cutoff '+ist(check.cutoff),
      ...Object.entries(check.excluded).map(([reason,count])=>reason+' ('+count+')'),future
    ].filter(Boolean).join(' · ');
    doc.getElementById('forwardBandRows').innerHTML = check.bands.map(b => {
      const peers = b.conflicts ? 'Disjoint with '+fmt(b.conflictingStrike)+(b.conflicts > 1 ? ' and '+(b.conflicts-1)+' more' : '') :
        b.compared ? 'Overlaps '+b.compared+' strike'+(b.compared===1?'':'s') : 'Awaiting peer';
      const cells = [fmt(b.strike),fmt(b.lower),fmt(b.upper),peers,b.future || '—'];
      return '<tr>'+cells.map(v=>'<td class="px-3 py-2">'+v+'</td>').join('')+'</tr>';
    }).join('');
    doc.getElementById('forwardBandTable').hidden = !check.bands.length;
  }
  return {inspect, summary, render, bookIssue, rateAtCapture, liveTimestamp};
})();
