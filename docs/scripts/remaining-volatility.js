/* Remaining realized volatility of the cash index, in percent of spot. */
const RemainingVolatility = (() => {
  const minute = 60000, length = 375;
  const positive = v => Number.isFinite(v) && v > 0;
  const modes = {NIFTY:'expiry_profile', BANKNIFTY:'egarch', SENSEX:'expiry_profile',
    FINNIFTY:'egarch', MIDCPNIFTY:'egarch'};
  const clock = at => new Date(at + 19800000).toISOString().slice(11,16);

  function validModel(symbol, model) {
    if (!model || model.method !== modes[symbol] || !Object.hasOwn(modes,symbol) ||
        !/^\d{4}-\d{2}-\d{2}$/.test(model.through) || !Number.isInteger(model.sessions) ||
        typeof model.through !== 'string' || !Number.isFinite(Date.parse(model.through)) ||
        new Date(model.through).toISOString().slice(0,10) !== model.through ||
        !Array.isArray(model.variance) || model.variance.length !== length ||
        !model.variance.every(v => Number.isFinite(v) && v >= 0)) return false;
    if (model.method === 'expiry_profile') return model.sessions >= 12 && model.sessions <= 52 && model.variance.some(positive);
    const p = model.params;
    return model.sessions === 252 && model.variance.every(positive) && Array.isArray(p) && p.length === 4 &&
      p.every(Number.isFinite) && Math.abs(p[0]) <= 2 && p[1] >= .001 && p[1] <= .45 &&
      Math.abs(p[2]) <= .25 && p[3] >= .05 && p[3] <= .995 && positive(model.center) &&
      Array.isArray(model.log_adjustment) && model.log_adjustment.length === length && model.log_adjustment[0] === 0 &&
      model.log_adjustment.every(Number.isFinite);
  }

  function completedReturns(candles, start, count) {
    // Upstox stamps the start of each candle and normally returns newest first.
    if (!Array.isArray(candles) || candles.length > 1440) return null;
    const bars = Array(count);
    for (const bar of candles) {
      if (!Array.isArray(bar) || typeof bar[0] !== 'string' || !/(?:Z|[+-]\d\d:\d\d)$/.test(bar[0])) continue;
      const offset = (Date.parse(bar[0]) - start) / minute;
      if (!Number.isInteger(offset) || offset < 0 || offset >= count) continue;
      const [,open,high,low,close] = bar;
      if (bars[offset] || ![open,high,low,close].every(positive) ||
          high < Math.max(open,close) || low > Math.min(open,close)) return null;
      bars[offset] = [open,close];
    }
    const returns = [];
    for (let i=0; i<count; i++) {
      if (!bars[i]) return null;
      const previous = i ? bars[i-1][1] : bars[0][0];
      returns.push(10000 * Math.log(bars[i][1] / previous));
    }
    return returns;
  }

  function estimate(model, count, returns) {
    if (!Number.isInteger(count) || count < 30 || count >= length) return null;
    let variance = 0;
    if (model.method === 'expiry_profile') {
      for (let i=count; i<length; i++) variance += model.variance[i];
    } else {
      if (returns?.length !== count || !returns.every(Number.isFinite)) return null;
      const [mu,alpha,gamma,beta] = model.params;
      let h = mu;
      for (let i=0; i<count; i++) {
        const raw = returns[i] / Math.sqrt(model.variance[i]) * Math.exp(-.5*h);
        const z = Math.max(-8,Math.min(8,raw));
        h = mu + beta*(h-mu) + alpha*(Math.abs(z)-model.center) + gamma*z;
      }
      let persistence = 1;
      for (let i=count; i<length; i++) {
        variance += model.variance[i] * Math.exp(mu + persistence*(h-mu) + model.log_adjustment[i-count]);
        persistence *= beta;
      }
    }
    return Number.isFinite(variance) && variance >= 0 ? Math.sqrt(variance)/100 : null;
  }

  function createDesk(doc, keys, request = fetch, now = Date.now) {
    const value = doc.getElementById('remainingVolValue'), note = doc.getElementById('remainingVolNote');
    let active, models, movements, modelRequest, modelRetry = 0;
    const display = (v, text) => { value.textContent=v; note.textContent=text; };
    function loadModels() {
      if (modelRequest || now() < modelRetry) return;
      modelRetry=now()+minute;
      modelRequest=request('expiry-volatility-models.json',{cache:'no-cache',signal:AbortSignal.timeout(10000)})
        .then(async response => {
          if (!response.ok) throw Error('Calibration unavailable');
          const file=await response.json();
          if (file.schema!==1 || !Object.keys(modes).every(s=>validModel(s,file.indices?.[s]))) throw Error('Invalid calibration');
          models=file.indices;
          movements=file.movements;
        }).catch(()=>{}).finally(()=>{ modelRequest=null; if (active) tick(); });
    }
    function fetchCandles(state, count) {
      // Retry within the minute when the completed bar has not reached the broker yet.
      if (state.pending || now() < state.retry) return;
      state.retry = now()+15000;
      const key=encodeURIComponent(keys[state.symbol]);
      state.pending=true;
      request('https://api.upstox.com/v3/historical-candle/intraday/'+key+'/minutes/1',
        {cache:'no-store',credentials:'omit',signal:AbortSignal.timeout(10000)}).then(async response=>{
          if (!response.ok) throw Error('Index candles unavailable');
          const payload=await response.json();
          if (payload.status !== 'success') throw Error('Index candles unavailable');
          const returns=completedReturns(payload.data?.candles,state.start,count);
          if (returns) { state.count=count; state.returns=returns; }
        }).catch(()=>{}).finally(()=>{state.pending=false; if (active===state) tick();});
    }
    function tick() {
      const s=active;
      if (!s) return;
      if (!s.regular) return display('—','Available for regular 09:15–15:30 IST expiry sessions.');
      const count=Math.floor((now()-s.start)/minute);
      if (count>=length) return display('0.00%','Session closed · 15:30 IST');
      if (count<30) return display('—','First estimate at 09:45 IST.');
      if (!models) {
        display('—','Awaiting model calibration.');
        loadModels();
        return;
      }
      const model=models[s.symbol];
      if (!model || model.through>=s.day) return display('—','No calibration dated before this expiry.');
      const label = model.method==='expiry_profile' ? 'Historical expiry profile' : 'Expiry-adjusted EGARCH';
      const review = Date.parse(s.day)-Date.parse(model.through)>90*86400000;
      const details = (review?'Review calibration · ':'')+label+' · Trained through '+model.through;
      if (model.method==='egarch' && s.count!==count) {
        display('—','Awaiting complete Upstox index candles through '+clock(s.start+count*minute)+' IST · '+details);
        fetchCandles(s,count);
        return;
      }
      const vol=estimate(model,count,s.returns);
      display(vol===null ? '—' : vol.toFixed(2)+'%',clock(s.start+count*minute)+'–15:30 IST · '+details);
    }
    function show(symbol, day, start, end, session) {
      if (!Object.hasOwn(modes,symbol)) { clear(); return; }
      const regular = start===Date.parse(day+'T09:15:00+05:30') && end===start+length*minute &&
        !session?.label && session?.breakStart==null && session?.breakEnd==null;
      if (!active || active.symbol!==symbol || active.start!==start || active.end!==end || active.regular!==regular) {
        active={symbol,day,start,end,regular,retry:0};
      }
      tick();
    }
    function clear() { active=null; display('—','Awaiting a listed expiry session.'); }
    function history(symbol) {
      if (active?.symbol!==symbol || !active.regular) return null;
      if (!models) loadModels();
      return movements?.[symbol];
    }
    function replayHistory(symbol) {
      if (!models) loadModels();
      return movements?.[symbol];
    }
    return {show,clear,tick,history,replayHistory};
  }
  return {validModel,completedReturns,estimate,createDesk};
})();
