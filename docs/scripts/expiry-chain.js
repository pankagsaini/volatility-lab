/* The archive publisher and dashboard read the same Upstox chain fields. */
const ExpiryChain = (() => {
  const minute = 60000;
  const keys = {NIFTY:'NSE_INDEX|Nifty 50', BANKNIFTY:'NSE_INDEX|Nifty Bank', SENSEX:'BSE_INDEX|SENSEX',
    FINNIFTY:'NSE_INDEX|Nifty Fin Service', MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
  const positive = n => Number.isFinite(n) && n > 0;
  const dayAt = t => new Date(t + 19800000).toISOString().slice(0,10);
  const ist = t => new Date(t + 19800000).toISOString().slice(11,19);
  const field = n => Number.isFinite(n) ? n : null;

  function legValues(option) {
    const g = option?.option_greeks || {}, md = option?.chain_market_data || option?.market_data || {};
    return [positive(g.iv) ? g.iv : null, positive(md.ltp) ? md.ltp : null,
      Number.isFinite(md.oi) && md.oi >= 0 ? md.oi : null, field(g.theta), field(g.delta), field(g.gamma)];
  }
  function capture(rec, symbol, day, asOf) {
    if (!keys[symbol] || rec?.label !== symbol + '|' + day || !Array.isArray(rec.data) || !rec.data.length) return null;
    const at = Date.parse(rec.chain_retrieved_at || rec.retrieved_at);
    const reportAt = Date.parse(asOf);
    if (!Number.isFinite(at) || !(reportAt >= at && reportAt - at <= 120000) || dayAt(at) !== day) return null;
    const spot = rec.data[0]?.underlying_spot_price;
    if (!positive(spot)) return null;
    const chain = rec.data.slice().sort((a,b) => a.strike_price - b.strike_price);
    if (chain.some((r,i) => r.expiry !== day || r.underlying_key !== keys[symbol] ||
        !positive(r.strike_price) || (i && r.strike_price === chain[i-1].strike_price))) return null;
    let center = 0;
    for (let i=1; i<chain.length; i++) {
      if (Math.abs(chain[i].strike_price-spot) < Math.abs(chain[center].strike_price-spot)) center=i;
    }
    const atm = chain[center].strike_price;
    const rows = chain.slice(Math.max(0,center-10),center+11).map(r => ({
      k:r.strike_price, call:legValues(r.call_options), put:legValues(r.put_options)
    }));
    const {call,put} = rows.find(r => r.k === atm);
    return {at,spot,atm,iv:positive(call[0]) && positive(put[0]) ? (call[0]+put[0])/2 : null,rows};
  }

  function sessionMinutes(day, through, ...sources) {
    const slots = new Map();
    const start = Date.parse(day+'T00:00:00+05:30');
    for (const rows of sources) {
      if (!Array.isArray(rows) || rows.length > 1440) continue;
      for (const tuple of rows) {
        if (!Array.isArray(tuple) || tuple.length !== 3) continue;
        const [at,k,iv] = tuple;
        if (!(Number.isSafeInteger(at) && at >= start && at < start+86400000 && at <= through &&
            positive(k) && (iv === null || positive(iv)))) continue;
        const slot = Math.floor(at/minute);
        if (!slots.has(slot) || slots.get(slot)[0] <= at) slots.set(slot,tuple);
      }
    }
    return [...slots.values()].sort((a,b) => a[0]-b[0]);
  }

  // The last capture in each exchange minute wins, including a later missing IV.
  function minuteSeries(tuples, start, end, through, session) {
    const slots = new Map();
    for (const tuple of tuples) {
      if (!Array.isArray(tuple) || tuple.length !== 3) continue;
      const [at,k,iv] = tuple;
      if (!(Number.isSafeInteger(at) && at >= start && at < end && at <= through &&
          positive(k) && (iv === null || positive(iv)))) continue;
      const x = Math.floor(at/minute)*minute;
      if (!slots.has(x) || at >= slots.get(x).at) slots.set(x,{x,at,k,y:iv});
    }
    const points = [];
    for (let x=start; x<end && x<=through; x+=minute) {
      const mins = (x/minute+330)%1440;
      const paused = session && mins >= session.breakStart && mins < session.breakEnd;
      points.push(paused ? {x,y:null} : slots.get(x) || {x,y:null});
    }
    return points;
  }
  const formats = [2,2,0,2,4,6].map(n => new Intl.NumberFormat('en-IN',{maximumFractionDigits:n}));
  const thousands = new Intl.NumberFormat('en-US',{maximumFractionDigits:1});
  function openInterest(v) {
    return v >= 1000 ? thousands.format(v / 1000) + 'k' : formats[2].format(v);
  }

  function visibleRows(snap, width, order, ascending) {
    if (!snap) return [];
    const center = snap.rows.findIndex(row => row.k === snap.atm);
    const rows = snap.rows.slice(Math.max(0,center-width),center+width+1);
    const [side,i] = order.split('-');
    return rows.sort((a,b) => {
      const av = side === 'strike' ? a.k : a[side][i];
      const bv = side === 'strike' ? b.k : b[side][i];
      if (!Number.isFinite(av) || !Number.isFinite(bv)) {
        return Number.isFinite(bv) - Number.isFinite(av) || a.k-b.k;
      }
      return (ascending ? av-bv : bv-av) || a.k-b.k;
    });
  }

  function createDesk(doc, ChartClass, now = Date.now) {
    const el = id => doc.getElementById(id);
    const feeds = new Map();
    let current, chart, range, lastChain;
    let order = 'strike', ascending = true;
    const width = el('expiryWidth'), table = el('expiryTable');
    function redrawRows() {
      lastChain = undefined;
      if (current) draw();
    }
    function sortBy(key, asc) {
      order = key;
      ascending = asc;
      table.querySelector('th[aria-sort]')?.removeAttribute('aria-sort');
      table.querySelector('[data-order="'+key+'"]').parentElement.setAttribute('aria-sort',asc ? 'ascending' : 'descending');
      redrawRows();
    }
    table.tHead.addEventListener('click', event => {
      const button = event.target.closest('button[data-order]');
      if (button) sortBy(button.dataset.order, button.dataset.order === order ? !ascending : button.dataset.order === 'strike');
    });
    width.addEventListener('change', redrawRows);
    for (const [id,side] of [['expiryCalls','call'],['expiryPuts','put']]) {
      el(id).addEventListener('change',() => {
        if (order !== 'strike' && !order.startsWith(side+'-')) sortBy('strike',true);
      });
    }
    function draw() {
      const {symbol,expiryChain:snap} = current;
      const state = feeds.get(range.key);
      const time = now();
      const points = minuteSeries([...state.archive,...state.live.values()],range.start,range.end,time,range.session);
      const good = points.filter(p => positive(p.y));
      const count = good.length;
      el('expiryIvCoverage').textContent = count ? count + ' recorded minute' + (count === 1 ? '' : 's') +
        ' · Last IV ' + ist(good[count-1].at) + ' IST' : 'Awaiting paired call and put IV.';
      if (state.failed) el('expiryIvCoverage').textContent += ' · Earlier captures unavailable';
      el('expiryChainTime').textContent = snap ? 'Chain ' + ist(snap.at) + ' IST' +
        (time-snap.at > 120000 || time>=range.end ? ' · Last recorded capture' : '') : 'Awaiting expiry-session chain.';
      if (lastChain !== snap) {
        const body = el('expiryChainRows'), fragment = doc.createDocumentFragment();
        for (const row of visibleRows(snap, Number(width.value), order, ascending)) {
          const tr = doc.createElement('tr'), th = doc.createElement('th');
          th.scope = 'row';
          th.textContent = row.k.toLocaleString('en-IN') + (row.k === snap.atm ? ' ATM' : '');
          if (row.k === snap.atm) tr.className = 'atm-row';
          tr.appendChild(th);
          for (const side of ['call','put']) row[side].forEach((v,i) => {
            const td = doc.createElement('td');
            td.className = side;
            td.textContent = '—';
            if (Number.isFinite(v)) {
              td.textContent = i === 2 ? openInterest(v) : formats[i].format(v);
              if (i === 2) td.title = formats[2].format(v);
            }
            tr.appendChild(td);
          });
          fragment.appendChild(tr);
        }
        body.replaceChildren(fragment);
        lastChain = snap;
      }
      if (!ChartClass) return;
      const data = {datasets:[{label:symbol+' ATM IV (%)',data:points,borderColor:'#38bdf8',borderWidth:2,
        pointRadius:2,pointHoverRadius:4,spanGaps:false,tension:0}]};
      const limits = {min:range.start,max:Math.min(range.end,Math.max(range.start+minute,Math.ceil(time/minute)*minute))};
      if (chart) {
        chart.data=data;
        Object.assign(chart.options.scales.x,limits);
        chart.update('none');
      } else {
        chart = new ChartClass(el('expiryIvCanvas'),{type:'line',data,options:{
          animation:false,responsive:true,maintainAspectRatio:false,parsing:false,
          scales:{x:{type:'linear',...limits,ticks:{maxTicksLimit:7,callback:v=>ist(v).slice(0,5)}},
            y:{title:{display:true,text:'ATM IV (%)'}}},
          plugins:{legend:{display:false},tooltip:{callbacks:{
            title:items => items.length ? ist(items[0].raw.at)+' IST' : '',
            label:ctx => ctx.raw.y.toFixed(2)+'% · ATM '+ctx.raw.k.toLocaleString('en-IN')
          }}}
        }});
      }
    }
    function refresh(key, state, day, group) {
      if (state.busy || now()-state.checked < 60000) return;
      state.busy=true;
      state.checked=now();
      const url='https://raw.githubusercontent.com/pankagsaini/volatility-lab/expiry-iv-data/'+day+'-'+group+'.json';
      fetch(url,{cache:'no-cache',signal:AbortSignal.timeout(12000)}).then(async response => {
        if (!response.ok) throw Error('History unavailable');
        const file=await response.json();
        const rows=file.series?.[state.symbol];
        if (file.schema!==1 || file.day!==day || !Array.isArray(rows) || rows.length>1440) throw Error('Invalid IV history');
        state.archive=rows;
        state.failed=false;
      }).catch(()=>{state.failed=true;}).finally(()=>{
        state.busy=false;
        if (current && range.key===key) draw();
      });
    }
    function show(row, start, end, session) {
      const snap=row.expiryChain;
      if (!(end>start)) { clear(); return; }
      if (snap && !(snap.at>=start && snap.at<end && snap.at<=now())) row={symbol:row.symbol,expiry:row.expiry};
      const key=row.symbol+'/'+row.expiry;
      current=row;
      range={key,start,end,session};
      if (!feeds.has(key)) feeds.set(key,{symbol:row.symbol,archive:[],live:new Map(),checked:-Infinity});
      const state=feeds.get(key);
      const observed=row.expiryIvMinutes || [];
      for (const tuple of row.expiryChain ? [...observed,[snap.at,snap.atm,snap.iv]] : observed) {
        const m=Math.floor(tuple[0]/minute);
        if (!state.live.has(m) || state.live.get(m)[0]<=tuple[0]) state.live.set(m,tuple);
      }
      draw();
      refresh(key,state,row.expiry,['NIFTY','BANKNIFTY'].includes(row.symbol)?'primary':'secondary');
    }
    function clear() {
      current=null; lastChain=null;
      chart?.destroy(); chart=null;
      el('expiryChainRows').replaceChildren();
      el('expiryChainTime').textContent='Awaiting expiry-session chain.';
      el('expiryIvCoverage').textContent='Awaiting paired call and put IV.';
    }
    return {show,clear,tick() {
      if (current) {
        draw();
        refresh(range.key,feeds.get(range.key),current.expiry,['NIFTY','BANKNIFTY'].includes(current.symbol)?'primary':'secondary');
      }
    }};
  }
  return {capture,minuteSeries,sessionMinutes,createDesk,keys};
})();
