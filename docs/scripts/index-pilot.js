// Market-data endpoint on the second account. The primary feed has its own request and clock.
window.IndexPilot = (() => {
  const url = 'https://script.google.com/macros/s/AKfycbxcpUyR41lDOZ-DzSyNg58aA_BUNXuBfzjTGnzToH5jvglG9tUE7ox3lUC3v5EM6h8M/exec';
  const keys = {SENSEX:'BSE_INDEX|SENSEX', FINNIFTY:'NSE_INDEX|Nifty Fin Service', MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
  const feed = {stamp:null, kind:'idle', verified:false};
  let handlers;
  let request = null;
  let history;
  let research, researchRequest;
  async function loadResearch() {
    if (researchRequest) return researchRequest;
    researchRequest = (async () => {
      const response = await fetch('index-research.json', {cache:'no-cache', signal:AbortSignal.timeout(10000)});
      if (!response.ok) return;
      const p = await response.json();
      const stamp = Date.parse(p.published_at);
      if (p.schema !== 1 || !Number.isFinite(stamp) || stamp > Date.now() || stamp <= Date.parse(research?.published_at)) return;
      for (const sym of Object.keys(keys)) {
        const e = p.indices?.[sym], forecast = e?.forecast;
        if (!Array.isArray(e?.series) || !e.series.length || !forecast?.expiries?.length ||
            e.series.at(-1)[0] !== forecast.training_through || !Number.isFinite(Date.parse(forecast.generated_at)) ||
            Date.parse(forecast.generated_at) > stamp || !forecast.expiries.every(r => e.contracts?.[r.expiry]?.lot_size > 0)) return;
      }
      research = p;
      history = {source:'Upstox daily index closes', series:{}, available_at:{}};
      for (const sym of Object.keys(keys)) {
        history.series[sym] = p.indices[sym].series;
        history.available_at[sym] = p.indices[sym].forecast.generated_at;
      }
      handlers.applyResearch(p, keys);
    })().catch(() => {}).finally(() => { researchRequest = null; });
    return researchRequest;
  }
  let lastPoll = -Infinity;
  function accept(payload) {
    if (payload.feed !== 'index-pilot' || payload.provider !== 'Upstox' || payload.schema !== 1 ||
        payload.mode !== 'snapshot' || payload.status !== 'complete' || !Array.isArray(payload.records)) return false;
    const stamp = Date.parse(payload.retrieved_at), session = payload.exchange_session;
    if (!(stamp <= Date.now() && stamp >= session?.start && stamp < session?.end + (payload.capture_slot === 'close' ? 60000 : 0) && session.day === payload.day)) return false;
    const indices = payload.catalogue?.indices;
    if (!indices || Object.keys(indices).length !== Object.keys(keys).length) return false;
    const scope = new Set();
    for (const symbol of Object.keys(keys)) {
      const meta = indices[symbol];
      if (!Array.isArray(meta?.option_expiries) || !meta.option_expiries.length) return false;
      for (const expiry of meta.option_expiries) {
        const spec = meta.contracts?.[expiry];
        if (!/^\d{4}-\d{2}-\d{2}$/.test(expiry) || !(spec?.lot_size > 0) || typeof spec.weekly !== 'boolean') return false;
        scope.add(symbol + '|' + expiry);
      }
    }
    for (const rec of payload.records) {
      if (rec.label === 'quotes') continue;
      if (!scope.delete(rec.label) || !rec.data?.length ||
          rec.data.some(row => row.underlying_key !== keys[rec.label.split('|')[0]])) return false;
    }
    if (scope.size || (feed.stamp && stamp <= Date.parse(feed.stamp))) return false;
    handlers.apply(payload, keys, history);
    feed.stamp = payload.retrieved_at;
    return true;
  }
  function refresh(force = false) {
    if (request) return request;
    if (!force && Date.now() - lastPoll < 30000) return;
    lastPoll = Date.now();
    request = (async () => {
      try {
        const r = await fetch(url + '?since=' + encodeURIComponent(feed.stamp || ''), {cache:'no-store',signal:AbortSignal.timeout(30000)});
        if (!r.ok) throw new Error('Pilot unavailable');
        const p = await r.json();
        if (p.feed === 'index-pilot' && p.status === 'awaiting_capture' && !feed.stamp) { feed.kind = 'waiting'; return; }
        if (p.feed === 'index-pilot' && p.unchanged === true && feed.stamp && p.retrieved_at === feed.stamp) {
          feed.kind = 'unchanged'; feed.verified = true; return;
        }
        if (!history) {
          try {
            const response = await fetch('index-pilot-history.json', {cache:'no-cache',signal:AbortSignal.timeout(4000)});
            if (response.ok) {
              const data = await response.json();
              if (data.schema === 1 && data.source === 'Upstox daily index closes' &&
                  Object.keys(keys).every(sym => Array.isArray(data.series?.[sym]) && Number.isFinite(Date.parse(data.available_at?.[sym])))) history = data;
            }
          } catch (_) { /* Broker observations remain available during a history outage. */ }
        }
        await handlers.loadPricingInputs();
        if (!accept(p)) throw new Error('Incomplete pilot capture');
        feed.kind = 'updated'; feed.verified = true;
      } catch (_) {
        feed.kind = 'unavailable'; feed.verified = false;
      } finally {
        request = null;
        handlers.afterRefresh();
      }
    })();
    return request;
  }
  return {keys, feed, refresh, loadResearch, get research() { return research; }, setHandlers(value) { handlers = value; }};
})();
