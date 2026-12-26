/* The archive publisher and dashboard read the same Upstox chain fields. */
const ExpiryChain = (() => {
  const minute = 60000;
  const keys = {NIFTY:'NSE_INDEX|Nifty 50', BANKNIFTY:'NSE_INDEX|Nifty Bank', SENSEX:'BSE_INDEX|SENSEX',
    FINNIFTY:'NSE_INDEX|Nifty Fin Service', MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
  const positive = n => Number.isFinite(n) && n > 0;
  const dayAt = t => new Date(t + 19800000).toISOString().slice(0,10);
  const ist = t => new Date(t + 19800000).toISOString().slice(11,19);
  const field = n => Number.isFinite(n) ? n : null;
  // Filled once per Pages build from independent Upstox instrument files.
  // This never uses a chain to certify its own expiry.
  const contractReference = null;
  // Never use a later listing to reconstruct an earlier receipt. Previous
  // sessions are carried only while their dated snapshots are still served.
  function datedIds(day,reference=contractReference) {
    return reference && (reference.day===day ? reference.ids : reference.previous?.[day]);
  }
  function activeIds(day,reference=contractReference) {
    return datedIds(day,reference) || (reference && day>reference.day ? reference.ids : null);
  }
  const directories=new WeakMap();
  function listedStrikes(symbol,expiry,day,reference=contractReference) {
    const ids=activeIds(day,reference);
    if (!ids) return null;
    if (!directories.has(ids)) {
      const listings=new Map();
      for (const [s,e,k] of Object.values(ids)) {
        const name=s+'|'+e;
        if (!listings.has(name)) listings.set(name,new Set());
        listings.get(name).add(k);
      }
      for (const [name,ks] of listings) listings.set(name,[...ks].sort((a,b)=>a-b));
      directories.set(ids,listings);
    }
    return directories.get(ids).get(symbol+'|'+expiry);
  }
  function matchesContract(leg,symbol,expiry,strike,side,day,reference=contractReference) {
    if (!leg || (leg.instrument_type!=null && leg.instrument_type!==side) ||
        (leg.expiry!=null && leg.expiry!==expiry) ||
        (leg.strike_price!=null && leg.strike_price!==strike) ||
        (leg.underlying_key!=null && leg.underlying_key!==keys[symbol])) return false;
    if (!reference) return true;
    const ids=activeIds(day,reference);
    const match=ids?.[leg.instrument_key];
    // A delayed directory can still verify continuing listings. A missing
    // or recycled ID needs a new directory before it can support an IV.
    if (!Array.isArray(match) || match[1]<day) return false;
    return !!match && match[0]===symbol && match[1]===expiry && match[2]===strike && match[3]===side;
  }

  function legValues(option) {
    const g = option?.option_greeks || {}, md = option?.chain_market_data || option?.market_data || {};
    return [positive(g.iv) ? g.iv : null, positive(md.ltp) ? md.ltp : null,
      Number.isFinite(md.oi) && md.oi >= 0 ? md.oi : null, field(g.theta), field(g.delta), field(g.gamma)];
  }
  // Sorted, unique strikes. A hole around spot must not silently move ATM
  // to another contract. An exact strike needs no interpolation or bracket.
  function atmIndex(strikes,spot,symbol,expiry,day,reference=contractReference) {
    if (!positive(spot) || strikes.some((k,i)=>!positive(k) || i && k<=strikes[i-1])) return -1;
    if (reference) {
      // An evenly thinned chain can look continuous. Only the dated listing
      // determines the nearest strike, including legitimately coarse grids.
      const grid=listedStrikes(symbol,expiry,day,reference);
      if (!grid || spot<grid[0] || spot>grid.at(-1)) return -1;
      const hi=grid.findIndex(k=>k>=spot);
      const expected=hi && spot-grid[hi-1]<=grid[hi]-spot ? grid[hi-1] : grid[hi];
      // A page left open overnight may corroborate a continuing listing
      // only if the received chain independently agrees on the same ATM.
      // A new strike or expiry must wait for its own verified listing.
      const i=strikes.indexOf(expected);
      if (i<0 || strikes.some(k=>Math.abs(k-spot)<Math.abs(expected-spot) ||
          (k<expected && Math.abs(k-spot)===Math.abs(expected-spot)))) return -1;
      if (day>reference.day && atmIndex(strikes,spot,symbol,expiry,day,null)!==i) return -1;
      return i;
    }
    // Legacy archive reads without a directory retain the bracket checks.
    const hi = strikes.findIndex(k => k >= spot);
    if (hi < 0 || strikes[hi] === spot) return hi;
    if (!hi) return -1;
    const lo = hi-1, gap = strikes[hi]-strikes[lo];
    if (strikes.some((k,i) => i > 0 && k-strikes[i-1] < gap)) return -1;
    return spot-strikes[lo] <= strikes[hi]-spot ? lo : hi;
  }
  // Interpret the exact record that supplied this LTP. Do not borrow a
  // timestamp from an enriched quote and do not rewrite the broker's prices.
  function tradeInfo(option, side, at) {
    const md=option?.chain_market_data || option?.market_data;
    if (!positive(md?.ltp)) return {};
    const raw=md.last_trade_time;
    const trade=/^\d{10}$/.test(String(raw)) ? Number(raw)*1000 : quoteTime(raw);
    const dated=Number.isFinite(trade) && trade>0 && trade<=at;
    const bid=md.bid_price, ask=md.ask_price;
    const book=positive(bid) && positive(ask) && bid<ask;
    const flag=!dated ? 'Undated' : dayAt(trade)!==dayAt(at) || at-trade>120000 ? 'Old trade' : '';
    const quote=!book ? 'No book' : md.ltp<bid || md.ltp>ask ? 'Outside book' :
      200*(ask-bid)/(ask+bid)>=3 ? 'Wide spread' : '';
    return {[side+'Note']:[flag,quote].filter(Boolean).join(' · '),
      [side+'Trade']:dated ? 'Last trade '+dayAt(trade)+' '+ist(trade)+' IST' : 'Trade time unverified'};
  }
  // Both the archive reader and the live desk require unique keys on the right exchange.
  function legCounts(rows) {
    const counts = new Map();
    for (const row of rows) for (const leg of [row?.call_options,row?.put_options]) {
      const key = leg?.instrument_key;
      if (typeof key === 'string') counts.set(key, (counts.get(key) || 0) + 1);
    }
    return counts;
  }
  function validLegKey(token,symbol,counts) {
    const segment = symbol === 'SENSEX' ? 'BSE_FO|' : 'NSE_FO|';
    return counts.get(token) === 1 && token.startsWith(segment) && /^[^|\s]+$/.test(token.slice(segment.length));
  }
  function checkedLeg(row,side,symbol,expiry,day,counts,reference=contractReference) {
    const leg=side==='CE' ? row.call_options : row.put_options;
    return validLegKey(leg?.instrument_key,symbol,counts) &&
      matchesContract(leg,symbol,expiry,row.strike_price,side,day,reference) ? leg : null;
  }
  function capture(rec, symbol, day, asOf, displayQuality=false,receiptCounts) {
    if (!keys[symbol] || rec?.label !== symbol + '|' + day || !Array.isArray(rec.data) || !rec.data.length) return null;
    const at = Date.parse(rec.chain_retrieved_at || rec.retrieved_at);
    const reportAt = Date.parse(asOf);
    if (!Number.isFinite(at) || !(reportAt >= at && reportAt - at <= 120000) || dayAt(at) !== day) return null;
    const spot = rec.data[0]?.underlying_spot_price;
    if (!positive(spot)) return null;
    const chain = rec.data.slice().sort((a,b) => a.strike_price - b.strike_price);
    if (chain.some((r,i) => r.expiry !== day || r.underlying_key !== keys[symbol] ||
        r.underlying_spot_price !== spot ||
        !positive(r.strike_price) || (i && r.strike_price === chain[i-1].strike_price))) return null;
    const center = atmIndex(chain.map(r => r.strike_price),spot,symbol,day,day);
    if (center < 0) return null;
    const atm = chain[center].strike_price;
    const counts = receiptCounts || legCounts(chain);
    const checked = chain.slice(Math.max(0,center-10),center+11).map(r => ({...r,
      call_options:checkedLeg(r,'CE',symbol,day,day,counts),
      put_options:checkedLeg(r,'PE',symbol,day,day,counts)
    }));
    const rows = checked.map(r => ({
      k:r.strike_price, call:legValues(r.call_options), put:legValues(r.put_options),
      ...(displayQuality ? tradeInfo(r.call_options,'call',at) : {}),
      ...(displayQuality ? tradeInfo(r.put_options,'put',at) : {})
    }));
    const {call,put} = rows.find(r => r.k === atm);
    return {at,spot,atm,iv:positive(call[0]) && positive(put[0]) ? (call[0]+put[0])/2 : null,rows};
  }

  function quoteTime(value) {
    if (Number.isSafeInteger(value)) return value;
    if (typeof value !== 'string') return NaN;
    if (/^\d{13}$/.test(value)) return Number(value);
    return /(?:Z|[+-]\d\d:\d\d)$/.test(value) ? Date.parse(value) : NaN;
  }

  // A listed mark stores [receipt, event time, level, source, spot time, spot].
  // A parity observation retains K and Cmid − Pmid for a separately dated rate.
  function basisQuote(report, symbol, day) {
    const spec = report?.catalogue?.indices?.[symbol];
    if (!Object.hasOwn(keys,symbol) || report.day !== day || report.catalogue?.day !== day ||
        !spec?.option_expiries?.includes(day) || !Array.isArray(spec.futures) || !Array.isArray(report.records)) return null;
    const futures = spec.futures.filter(f => f?.expiry === day);
    const records = report.records.filter(r => r.label === 'quotes');
    if (futures.length > 1 || records.length !== 1) return null;
    const prefix = symbol==='SENSEX' ? 'BSE_FO|' : 'NSE_FO|';
    const quotes = Object.values(records[0].data || {});
    const byKey = k => {
      const matches = quotes.filter(q => q?.instrument_token === k);
      return matches.length===1 ? matches[0] : null;
    };
    const spot = byKey(keys[symbol]), st = quoteTime(spot?.timestamp);
    const at = quoteTime(report.retrieved_at), received = quoteTime(records[0].retrieved_at);
    const fresh = (t, receipt) => Number.isSafeInteger(t) && t <= receipt && at-t <= 120000 && dayAt(t)===day;
    if (!Number.isSafeInteger(at) || dayAt(at)!==day || !fresh(received,at)) return null;
    const spotValid = fresh(st,received) && positive(spot?.last_price);
    if (!futures.length) {
      // Only a dated weekly listing can supply a synthetic mark. The underlying quote
      // fixes the ATM strike, and both sides must carry the original full-quote evidence.
      if (!['NIFTY','SENSEX'].includes(symbol) || !spotValid) return null;
      const contract = spec.contracts?.[day], lot = spec.option_lot_sizes?.[day] ?? contract?.lot_size;
      if (contract?.weekly === false || (!spec.futures.length && contract?.weekly !== true) ||
          !Number.isInteger(lot) || lot < 1) return null;
      const chains = report.records.filter(r => r.label===symbol+'|'+day);
      const chain = chains[0], chainAt = quoteTime(chain?.retrieved_at);
      if (chains.length!==1 || !fresh(chainAt,at) || !Array.isArray(chain.data) || !chain.data.length) return null;
      const strikes = new Set();
      let atm;
      for (const r of chain.data) {
        if (r?.expiry!==day || r.underlying_key!==keys[symbol] || !positive(r.strike_price) || strikes.has(r.strike_price)) return null;
        strikes.add(r.strike_price);
        const d = Math.abs(r.strike_price-spot.last_price);
        if (!atm || d<Math.abs(atm.strike_price-spot.last_price) ||
            (d===Math.abs(atm.strike_price-spot.last_price) && r.strike_price<atm.strike_price)) atm=r;
      }
      if (contractReference) {
        const grid=[...strikes].sort((a,b)=>a-b);
        if (grid[atmIndex(grid,spot.last_price,symbol,day,day)]!==atm.strike_price) return null;
      }
      const counts=legCounts(report.records.flatMap(r=>Array.isArray(r.data)?r.data:[]));
      const sides = ['CE','PE'].map(side=>checkedLeg(atm,side,symbol,day,day,counts));
      if (sides.some(o=>typeof o?.instrument_key!=='string' || !o.instrument_key.startsWith(prefix)) ||
          sides[0].instrument_key===sides[1].instrument_key) return null;
      const books = sides.map(o=>o.market_data);
      const times = books.map(b=>quoteTime(b?.quote_timestamp));
      if (!times.every(t=>fresh(t,chainAt) && Math.floor(t/minute)===Math.floor(st/minute)) ||
          Math.abs(times[0]-times[1])>5000) return null;
      for (const b of books) {
        if (b.quote_source!=='Upstox /v2/market-quote/quotes' || !positive(b.bid_price) ||
            !positive(b.ask_price) || b.ask_price<=b.bid_price ||
            ![b.bid_qty,b.ask_qty].every(n=>Number.isInteger(n) && n>=lot) ||
            2*(b.ask_price-b.bid_price)/(b.bid_price+b.ask_price)>=0.03) return null;
      }
      const [call,put] = books.map(b=>(b.bid_price+b.ask_price)/2);
      return [at,Math.max(...times),atm.strike_price,'parity',st,spot.last_price,call-put];
    }
    const key = futures[0].instrument_key;
    if (typeof key !== 'string' || !key.startsWith(prefix)) return null;
    const future = byKey(key);
    if (!future) return null;
    let ft = quoteTime(future.timestamp), price, mark;
    const bid = future.depth?.buy?.[0], ask = future.depth?.sell?.[0];
    if (fresh(ft,received) && positive(bid?.price) && positive(ask?.price) && bid.price < ask.price &&
        positive(bid.quantity) && positive(ask.quantity)) {
      price = (bid.price+ask.price)/2;
      mark = 'mid';
    } else {
      ft = quoteTime(future.last_trade_time);
      if (!fresh(ft,received) || !positive(future.last_price)) return null;
      price = future.last_price;
      mark = 'trade';
    }
    const paired = spotValid && Math.floor(st/minute)===Math.floor(ft/minute);
    return [at,ft,price,mark,paired ? st : null,paired ? spot.last_price : null];
  }

  const archiveRequests = new Map();
  function archiveFile(day, symbol) {
    const group = ['NIFTY','BANKNIFTY'].includes(symbol) ? 'primary' : 'secondary';
    const key = day+'-'+group, prior = archiveRequests.get(key), time = Date.now();
    if (prior && time-prior.time < minute) return prior.request;
    const url='https://raw.githubusercontent.com/pankagsaini/volatility-lab/expiry-iv-data/'+key+'.json';
    const request = fetch(url,{cache:'no-cache',signal:AbortSignal.timeout(12000)}).then(async response => {
      if (!response.ok) throw Error('Expiry archive unavailable');
      const file = await response.json();
      if (file.schema!==1 || file.day!==day) throw Error('Invalid expiry archive');
      return file;
    });
    if (archiveRequests.size >= 16) archiveRequests.delete(archiveRequests.keys().next().value);
    archiveRequests.set(key,{time,request});
    return request;
  }

  // A rejected chain has neither an ATM nor an IV. Keep that explicit gap
  // through subsequent live merges and archive loads, without inventing a strike.
  const validMinute = (k,iv) => (k === null && iv === null) || (positive(k) && (iv === null || positive(iv)));

  function sessionMinutes(day, through, ...sources) {
    const slots = new Map();
    const start = Date.parse(day+'T00:00:00+05:30');
    for (const rows of sources) {
      if (!Array.isArray(rows) || rows.length > 1440) continue;
      for (const tuple of rows) {
        if (!Array.isArray(tuple) || tuple.length !== 3) continue;
        const [at,k,iv] = tuple;
        if (!(Number.isSafeInteger(at) && at >= start && at < start+86400000 && at <= through &&
            validMinute(k,iv))) continue;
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
          validMinute(k,iv))) continue;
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
    if (center < 0) return [];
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

  // These are separate observations. A last trade outside its book does not
  // invalidate a broker's measured IV, OI or Greeks on the same leg.
  function smileSnapshot(item) {
    const atm = item?.atm;
    if (!positive(atm) || !item.chain?.some(n => n.k === atm)) return null;
    const rows = item.chain.map(n => {
      const row = {k:n.k};
      for (const [side,p,label] of [['call','c','Call'],['put','p','Put']]) {
        const issue = n[p+'SmileIssue'], price = n[p+'Ltp'], oi = n[p+'Oi'];
        const iv = n['u'+label+'Iv'];
        const identified = !['Missing leg','Duplicate leg'].includes(issue);
        const observed = identified && positive(iv);
        const greeks = [n['broker'+label+'Theta'], n['u'+label+'Delta'], n['broker'+label+'Gamma']];
        // Some unpriced legs carry a full all-zero placeholder triple.
        const blank = !observed && greeks.every(v => v === 0);
        const stamp = n[p+'TradeAt'];
        const trade = /^\d{10}$/.test(String(stamp)) ? Number(stamp)*1000 : quoteTime(stamp);
        const asOf = quoteTime(n.snapshotId ?? item.snapshotId);
        const dated = positive(price) && (!issue || issue === 'Outside book') &&
          trade >= 1e12 && trade < 1e13 && trade <= asOf &&
          asOf - trade <= (item.nubra ? 5000 : 120000) && dayAt(trade) === dayAt(asOf);
        row[side+'Flag'] = observed && (issue || n[p+'Wide']) ? issue || 'Wide spread' : '';
        row[side] = [observed ? iv : null, dated ? price : null,
          Number.isFinite(oi) && oi >= 0 && identified ? Math.round(oi*1000) : null,
          ...greeks.map(v => identified && !blank ? field(v) : null)];
        row[side+'Note'] = issue || (positive(price) ? [
          dated ? '' : 'undated', n[p+'Wide'] ? 'wide' : ''
        ].filter(Boolean).join(' · ') : '');
        if (dated) row[side+'Trade'] = 'Last trade ' + ist(trade) + ' IST';
      }
      return row;
    }).sort((a,b) => a.k-b.k);
    return {atm,rows};
  }

  function createTable(doc, prefix) {
    const el = id => doc.getElementById(id);
    let current;
    let order = 'strike', ascending = true;
    const width = el(prefix+'Width'), table = el(prefix+'Table');
    const body = table.tBodies[0];
    if (!table.tHead) table.prepend(el('expiryTable').tHead.cloneNode(true));
    function redrawRows() {
      if (current) render(current);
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
    for (const [id,side] of [[prefix+'Calls','call'],[prefix+'Puts','put']]) {
      el(id).addEventListener('change',() => {
        if (order !== 'strike' && !order.startsWith(side+'-')) sortBy('strike',true);
      });
    }
    function render(snap) {
      current = snap;
      const fragment = doc.createDocumentFragment();
      for (const row of visibleRows(snap, Math.min(Number(width.value),prefix === 'smile' ? 20 : 10), order, ascending)) {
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
            if (i === 0 && row[side+'Flag']) {
              td.textContent = '○ ' + td.textContent;
              td.title = 'Indicative broker IV · ' + row[side+'Flag'];
            }
            if (i === 2) td.title = formats[2].format(v);
            if (i === 1 && row[side+'Trade']) td.title = row[side+'Trade'];
          }
          if (i === 1 && row[side+'Note']) {
            if (Number.isFinite(v)) td.textContent += ' · ';
            else td.textContent = '';
            td.textContent += row[side+'Note'];
          }
          tr.appendChild(td);
        });
        fragment.appendChild(tr);
      }
      body.replaceChildren(fragment);
    }
    return {show(snap) { if (snap !== current) render(snap); }, clear() { render(null); }};
  }

  function createDesk(doc, ChartClass, now = Date.now) {
    const el = id => doc.getElementById(id);
    const feeds = new Map();
    const chainTable = createTable(doc,'expiry');
    let current, chart, range;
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
      chainTable.show(snap);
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
          scales:{x:{type:'linear',...limits,ticks:{
              color:'#cbd5e1',maxTicksLimit:7,
              callback:(v,i,ticks) => {
                const label=ist(v).slice(0,5);
                return i && label===ist(ticks[i-1].value).slice(0,5) ? null : label;
              }
            }},
            y:{ticks:{color:'#cbd5e1'},title:{display:true,color:'#cbd5e1',text:'ATM IV (%)'}}},
          plugins:{legend:{display:false},tooltip:{callbacks:{
            title:items => items.length ? ist(items[0].raw.at)+' IST' : '',
            label:ctx => ctx.raw.y.toFixed(2)+'% · ATM '+ctx.raw.k.toLocaleString('en-IN')
          }}}
        }});
      }
    }
    function refresh(key, state, day) {
      if (state.busy || now()-state.checked < 60000) return;
      if (now() >= range.end && state.checked !== -Infinity) {
        if (!state.failed || state.retriedAfterClose) return;
        state.retriedAfterClose=true;
      }
      state.busy=true;
      state.checked=now();
      archiveFile(day,state.symbol).then(file => {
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
      refresh(key,state,row.expiry);
    }
    function clear() {
      current=null;
      chart?.destroy(); chart=null;
      chainTable.clear();
      el('expiryChainTime').textContent='Awaiting expiry-session chain.';
      el('expiryIvCoverage').textContent='Awaiting paired call and put IV.';
    }
    return {show,clear,redraw() { if (current) draw(); },tick() {
      if (current) {
        draw();
        refresh(range.key,feeds.get(range.key),current.expiry);
      }
    }};
  }
  return {atmIndex,legCounts,validLegKey,matchesContract,checkedLeg,datedIds,activeIds,listedStrikes,capture,smileSnapshot,createTable,minuteSeries,sessionMinutes,basisQuote,archiveFile,createDesk,keys};
})();
