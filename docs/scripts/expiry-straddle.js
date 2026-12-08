/* Expiry-session straddle book and one-lot risk. */
const ExpiryStraddle = (() => {
  'use strict';
  const fullQuote = 'Upstox /v2/market-quote/quotes';
  const clock = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', second: '2-digit'
  });
  const number = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 });
  const points = n => Number.isFinite(n) ? n.toFixed(2) : '—';
  const money = n => Number.isFinite(n) ? '₹' + number.format(n) : '—';
  const positive = n => Number.isFinite(n) && n > 0;
  const lotKnown = lot => Number.isSafeInteger(lot) && lot > 0;
  const timely = (at, reference) => Number.isFinite(at) && at <= reference && reference - at <= 120000;
  function book(row, strike, now, api) {
    const node = row.chain?.find(n => n.k === strike);
    const captured = api.time(row.snapshotId);
    const result = { node, fresh: false, reason: 'Strike absent from capture' };
    if (!node) return result;
    const callAt = api.time(node.cQuoteAt), putAt = api.time(node.pQuoteAt);
    Object.assign(result, { callAt, putAt });
    if (node.cBookSource !== fullQuote || node.pBookSource !== fullQuote) {
      result.reason = 'Timestamped depth unavailable';
      return result;
    }
    const start = api.start(row.expiry), end = api.end(row.expiry);
    if (!(start <= captured && captured < end && captured <= now && callAt >= start && putAt >= start &&
        api.open(captured, row.symbol)) ||
        !['c','p'].every(p => api.valid(node, p, row.snapshotId))) {
      result.reason = 'Book incomplete, crossed, or outside the quote-time limits';
      return result;
    }
    if (Math.abs(callAt - putAt) > 5000) {
      result.reason = 'Leg timestamps more than 5s apart';
      return result;
    }
    const bid = node.cBid + node.pBid, ask = node.cAsk + node.pAsk;
    const bidQty = Math.min(node.cBidQty, node.pBidQty), askQty = Math.min(node.cAskQty, node.pAskQty);
    const fresh = timely(callAt, now) && timely(putAt, now) && now < end && api.open(now, row.symbol);
    return { node, callAt, putAt, bid, ask, mid: (bid + ask) / 2, spread: ask - bid,
      bidQty, askQty, fresh, reason: fresh ? 'Fresh two-sided book' : 'Recorded book · stale' };
  }
  function exitPnl(pair, side, entry, lot) {
    if (!pair.fresh || !positive(entry) || !lotKnown(lot)) return null;
    if (side === 'long' && pair.bidQty >= lot) return (pair.bid - entry) * lot;
    if (side === 'short' && pair.askQty >= lot) return (entry - pair.ask) * lot;
    return null;
  }
  function payoff(strike, side, entry, lot, settlement) {
    if (!positive(strike) || !positive(entry) || !lotKnown(lot) || !positive(settlement)) return null;
    return (side === 'long' ? 1 : -1) * (Math.abs(settlement - strike) - entry) * lot;
  }
  function history(row, strike, observed, api) {
    const fixed = new Map(), rolling = new Map();
    const asOf = api.time(row.snapshotId), start = api.start(row.expiry), end = api.end(row.expiry);
    for (const point of row.dualIntraday || []) {
      const x = api.time(point.markAt);
      if (!(x >= start && x < end && x <= asOf) || point.source !== 'paired_book_mid') continue;
      if (positive(point.rollStrad) && positive(point.rollAtm)) {
        rolling.set(x, { x, y:point.rollStrad, k:point.rollAtm });
        if (point.rollAtm === strike) fixed.set(x, { x, y:point.rollStrad, k:strike });
      }
      if (point.anchorK === strike && positive(point.anchorStrad)) fixed.set(x, { x, y:point.anchorStrad, k:strike });
    }
    for (const [x, mid] of observed || []) {
      if (x >= start && x < end && x <= asOf) {
        if (positive(mid)) fixed.set(x, { x, y:mid, k:strike });
        else if (!fixed.has(x)) fixed.set(x, { x, y:null, k:strike });
      }
    }
    const sorted = data => [...data.values()].sort((a,b) => a.x - b.x);
    const roll = sorted(rolling);
    for (let i = 1; i < roll.length; i++) roll[i].changed = roll[i].k !== roll[i-1].k;
    return { fixed:sorted(fixed), rolling:roll };
  }
  function createDesk(api) {
    const doc = api.document, el = id => doc.getElementById('zRisk' + id);
    const states = new Map(), strikeInput = el('Strike'), sideInput = el('Side'), entryInput = el('Entry');
    const overlay = el('Overlay'), chartCanvas = el('Chart');
    let row, state, chart, optionsKey;
    const say = (id, value) => { el(id).textContent = value; };
    function cells(parent, rows) {
      parent.replaceChildren(...rows.map(values => {
        const tr = doc.createElement('tr');
        for (const value of values) {
          const td = doc.createElement('td');
          td.className = 'py-2 px-3 text-right mono';
          td.textContent = value;
          tr.appendChild(td);
        }
        return tr;
      }));
    }
    function clear() {
      row = null;
      state = null;
      optionsKey = null;
      chart?.destroy();
      chart = null;
    }
    function storageKey() { return 'vl.expiryRisk.' + row.symbol + '/' + row.expiry; }
    function saveInputs() {
      try {
        api.storage()?.setItem(storageKey(), JSON.stringify({strike:state.strike, side:state.side,
          entries:[...state.entries]}));
      } catch (_) { /* Inputs remain available in memory when browser storage is disabled. */ }
    }
    function initialState() {
      let saved;
      try { saved = JSON.parse(api.storage()?.getItem(storageKey()) || 'null'); } catch (_) {}
      const entries = Array.isArray(saved?.entries) ? saved.entries.filter(e =>
        Array.isArray(e) && typeof e[0] === 'string' && typeof e[1] === 'string' && positive(Number(e[1]))) : [];
      return {strike:positive(saved?.strike) ? saved.strike : positive(row.straddleStrike) ? row.straddleStrike : row.atm,
        side:saved?.side === 'short' ? 'short' : 'long', entries:new Map(entries), observed:new Map()};
    }
    function entryKey() { return state.strike + '/' + sideInput.value; }
    function displayEntry() { entryInput.value = state.entries.get(entryKey()) || ''; }
    function legClock(at, now) {
      if (!Number.isFinite(at)) return '—';
      const age = Math.floor((now - at) / 1000);
      return clock.format(at) + ' IST · ' + (age >= 0 ? age + 's' : 'future');
    }
    function renderQuote() {
      if (!row) return;
      const now = api.now(), pair = book(row, state.strike, now, api), lot = row.lotSize;
      const quoted = Number.isFinite(pair.mid);
      const node = pair.node || {};
      function leg(prefix, label, at) {
        const depth = node[prefix+'BookSource'] === fullQuote;
        return [label, ...['Bid','Ask','BidQty','AskQty'].map(field =>
          depth && positive(node[prefix+field]) ? number.format(node[prefix+field]) : '—'), legClock(at, now)];
      }
      cells(el('Book'), [leg('c','Call',pair.callAt), leg('p','Put',pair.putAt),
        ['Straddle',points(pair.bid),points(pair.ask),pair.bidQty ?? '—',pair.askQty ?? '—','—']]);
      say('Bid', points(pair.bid));
      say('Ask', points(pair.ask));
      say('Spread', points(pair.spread));
      say('Status', pair.reason);
      el('Status').dataset.fresh = String(pair.fresh);
      say('Age', quoted ? ' · Older leg ' + legClock(Math.min(pair.callAt, pair.putAt), now) : '');
      const lotText = lotKnown(lot) ? lot + ' units per lot' : 'Lot size unavailable';
      say('Depth', quoted ? 'Spread ' + points(pair.spread) + ' pts · Mid ' + points(pair.mid) +
        ' pts · ' + lotText + (lotKnown(lot) ? ' · Bid ' + Math.floor(pair.bidQty/lot) +
        ' lots / Ask ' + Math.floor(pair.askQty/lot) + ' lots' : '') : lotText);
      const entry = Number(entryInput.value), side = sideInput.value;
      const pnl = exitPnl(pair, side, entry, lot);
      say('PnlSummary', positive(entry) ? ' · ' + (Number.isFinite(pnl) ? money(pnl) + ' gross' : 'Exit estimate unavailable') : '');
      el('Settlement').hidden = !positive(entry);
      say('Exit', Number.isFinite(pnl) ? money(pnl) + ' at ' + points(side === 'long' ? pair.bid : pair.ask) +
        ' pts (' + (side === 'long' ? 'sell at bids' : 'buy at asks') + ')' :
        !positive(entry) ? 'Enter the combined entry premium' : !pair.fresh ? pair.reason :
        !lotKnown(lot) ? lotText : 'Displayed exit depth below one lot');
      say('Breaks', positive(entry) ? [state.strike - entry, state.strike + entry].filter(x => x >= 0).map(points).join(' / ') : '—');
      const spotAt = api.time(row.spotQuoteAt), captured = api.time(row.snapshotId);
      const spotOK = positive(row.spot) && captured <= now && timely(spotAt, captured) && spotAt >= api.start(row.expiry);
      say('Reference', spotOK ? 'From captured spot ' + number.format(row.spot) + ' at ' +
        clock.format(spotAt) + ' IST' : 'Timestamped spot unavailable');
      const moves = [-1,-0.5,-0.25,0,0.25,0.5,1];
      cells(el('Scenarios'), moves.map(move => {
        const settlement = spotOK ? row.spot * (1 + move / 100) : NaN;
        return [(move > 0 ? '+' : '') + move + '%', points(settlement),
          money(payoff(state.strike, side, entry, lot, settlement))];
      }));
    }
    function renderChart() {
      const observed = state.observed;
      const data = history(row, state.strike, observed.get(state.strike), api);
      const datasets = [{
        label:'Fixed ' + state.strike, data:data.fixed, borderColor:'#38bdf8', pointRadius:2
      }];
      if (overlay.checked) datasets.push({
        label:'Rolling ATM', data:data.rolling, borderColor:'#f59e0b', borderDash:[4,3],
        pointRadius:ctx => ctx.raw?.changed ? 6 : 2,
        pointStyle:ctx => ctx.raw?.changed ? 'rectRot' : 'circle'
      });
      say('ChartNote', data.fixed.some(p => positive(p.y)) ? (overlay.checked ? 'Diamonds mark rolling strike changes.' : '') :
        'No recorded two-sided midpoint for this strike.');
      if (!api.Chart) return;
      const times = datasets.flatMap(series => series.data.map(p => p.x));
      const min = times.length ? Math.min(...times) - 30000 : api.start(row.expiry);
      const max = times.length ? Math.max(...times) + 30000 : api.end(row.expiry);
      if (chart) {
        Object.assign(chart.options.scales.x, {min,max});
        chart.data.datasets = datasets;
        chart.update('none');
        return;
      }
      chart = new api.Chart(chartCanvas, { type:'line', data:{datasets}, options:{
        animation:false, parsing:false, responsive:true, maintainAspectRatio:false,
        spanGaps:90000, scales:{ x:{ type:'linear', min, max, ticks:{
          maxTicksLimit:6, callback:v => clock.format(v).slice(0,5) }, title:{display:true,text:'IST'} },
          y:{title:{ display:true, text:'Premium (points)' }} },
        plugins:{ tooltip:{callbacks:{
          title:items => items.length ? clock.format(items[0].parsed.x) + ' IST' : '',
          label:ctx => ctx.dataset.label + ' · strike ' + ctx.raw.k + ' · ' + points(ctx.parsed.y) + ' pts'
        }}}
      }});
    }
    function observe() {
      const pair = book(row, state.strike, api.now(), api);
      if (!state.observed.has(state.strike)) state.observed.set(state.strike, new Map());
      const time = api.time(row.snapshotId);
      if (Number.isFinite(time) && time <= api.now()) state.observed.get(state.strike).set(time, pair.mid ?? null);
    }
    function show(next) {
      row = next;
      const key = row.symbol + '/' + row.expiry;
      if (!states.has(key)) states.set(key, initialState());
      const nextState = states.get(key), switched = state !== nextState;
      state = nextState;
      const strikes = [...new Set([state.strike, ...(row.chain || []).map(n => n.k)])].filter(positive).sort((a,b) => a-b);
      const signature = key + '/' + strikes.join(',');
      if (signature !== optionsKey) {
        const options = strikes.map(k => {
          const option = doc.createElement('option');
          option.value = k;
          option.textContent = number.format(k);
          return option;
        });
        strikeInput.replaceChildren(...options);
        optionsKey = signature;
      }
      strikeInput.value = String(state.strike);
      if (switched) {
        sideInput.value = state.side;
        displayEntry();
      }
      observe();
      renderQuote();
      renderChart();
    }
    strikeInput.addEventListener('change', () => {
      if (!row) return;
      state.strike = Number(strikeInput.value);
      saveInputs();
      displayEntry();
      show(row);
    });
    sideInput.addEventListener('change', () => {
      if (!row) return;
      state.side = sideInput.value;
      saveInputs();
      displayEntry();
      renderQuote();
    });
    entryInput.addEventListener('input', () => {
      if (!row) return;
      state.entries.set(entryKey(), entryInput.value);
      saveInputs();
      renderQuote();
    });
    overlay.addEventListener('change', () => { if (row) renderChart(); });
    return { show, clear, tick:renderQuote };
  }
  return { book, exitPnl, payoff, history, createDesk };
})();
