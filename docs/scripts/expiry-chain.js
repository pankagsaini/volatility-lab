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

  // Unpriced legs sometimes contain sentinel Greeks, including a unit
  // delta. Suppress only the sentinel pattern when rendering the tables.
  function shownGreeks(iv,theta,delta,gamma) {
    if (!positive(iv) && !theta && !gamma && (!delta || Math.abs(delta)===1))
      return [null,null,null];
    return [theta,delta,gamma].map(field);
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
        const stamp = n[p+'TradeAt'];
        const trade = /^\d{10}$/.test(String(stamp)) ? Number(stamp)*1000 : quoteTime(stamp);
        const asOf = quoteTime(n.snapshotId ?? item.snapshotId);
        const dated = positive(price) && (!issue || issue === 'Outside book') &&
          trade >= 1e12 && trade < 1e13 && trade <= asOf &&
          asOf - trade <= (item.nubra ? 5000 : 120000) && dayAt(trade) === dayAt(asOf);
        row[side+'Flag'] = observed && (issue || n[p+'Wide']) ? issue || 'Wide spread' : '';
        row[side] = [observed ? iv : null, dated ? price : null,
          Number.isFinite(oi) && oi >= 0 && identified ? Math.round(oi*1000) : null,
          ...shownGreeks(iv,...greeks).map(v => identified ? v : null)];
        row[side+'Note'] = issue || (positive(price) ? [
          dated ? '' : 'undated', n[p+'Wide'] ? 'wide' : ''
        ].filter(Boolean).join(' · ') : '');
        if (dated) row[side+'Trade'] = 'Last trade ' + ist(trade) + ' IST';
      }
      return row;
    }).sort((a,b) => a.k-b.k);
    return {atm,rows,symbol:item.symbol,expiry:item.expiry};
  }

  function createTable(doc, prefix) {
    const el = id => doc.getElementById(id);
    let current, viewportKey, contract;
    function focusAtm(snap) {
      const key=snap && [contract,width.value].join('/');
      if (viewportKey===key) return;
      const wrap=table.parentElement, atm=body.querySelector?.('.atm-row');
      if (!snap) { viewportKey=null; return; }
      if (!atm || !wrap?.clientHeight) return;
      viewportKey=key;
      const box=atm.getBoundingClientRect(), head=table.tHead?.offsetHeight || 0;
      wrap.scrollTop+=box.top-wrap.getBoundingClientRect().top+(box.height-wrap.clientHeight-head)/2;
    }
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
        const values=side=>{
          const raw=row[side];
          return [...raw.slice(0,3),...shownGreeks(raw[0],...raw.slice(3))];
        };
        for (const side of ['call','put']) values(side).forEach((v,i) => {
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
      focusAtm(snap);
    }
    return {show(snap, key=[snap?.symbol,snap?.expiry].join('/')) {
      if (snap===current && contract===key) return;
      contract=key;
      render(snap);
    }, clear() { render(null); }};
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
      chainTable.show(snap,range.key);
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
            label:ctx => DeskSurface.fixed(ctx.raw.y)+'% · ATM '+ctx.raw.k.toLocaleString('en-IN')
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

// Fixed contracts only. All inputs are local copies of the same normalized Upstox
// capture. No sampling, price history or portfolio state is sent to a service.
const PositionStudy = (() => {
  const year = 365 * 86400000, finite = Number.isFinite;
  const pos = n => finite(n) && n > 0;
  const instant = value => typeof value === 'number' ? value :
    /^\d{13}$/.test(value) ? Number(value) : Date.parse(value);
  const ist = time => new Date(time + 19800000).toISOString();
  const total = (legs, fn) => legs.reduce((sum,l) => sum + l.qty * fn(l), 0);
  const mid = l => (l.bid+l.ask)/2;
  const width = s => s.legs.reduce((n,l)=>n+Math.abs(l.qty)*(l.ask-l.bid)/2,0);
  const debit = s => total(s.legs,l=>l.qty>0 ? l.ask : l.bid);
  const liquidation = s => total(s.legs,l=>l.qty>0 ? l.bid : l.ask);
  const contract = (s,i) => [s.symbol,s.expiry,s.lot,s.legs[i].k,s.legs[i].side,
    s.legs[i].qty,s.legs[i].key].join('/');
  const supported = ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'];
  const fail = text => { throw new Error(text); };
  const validQty = n => Number.isSafeInteger(n) && Math.abs(n)>=1 && Math.abs(n)<=100;
  function identified(symbol, key) {
    return typeof key==='string' && key.startsWith(symbol==='SENSEX'?'BSE_FO|':'NSE_FO|') &&
      /^(NSE|BSE)_FO\|[A-Za-z0-9_-]+$/.test(key);
  }
  function valid(s) {
    return !!s && s.schema===1 && supported.includes(s.symbol) && Number.isSafeInteger(s.lot) &&
      s.lot>0 && s.lot<=100000 && Number.isSafeInteger(s.at) && s.at>=1e12 && s.at<1e13 &&
      Number.isSafeInteger(s.end) && s.end>s.at && /^\d{4}-\d\d-\d\d$/.test(s.expiry) &&
      ist(s.end).slice(0,10)===s.expiry && typeof s.closed==='boolean' &&
      pos(s.f) && pos(s.rate) && s.rate<0.3 &&
      ((s.source==='Future' && identified(s.symbol,s.future)) || (s.source==='Parity' && s.future===null)) &&
      Array.isArray(s.legs) && s.legs.length>0 && s.legs.length<=6 &&
      s.legs.every(l=>l && pos(l.k) && ['c','p'].includes(l.side) && validQty(l.qty) &&
        identified(s.symbol,l.key) && l.key!==s.future && pos(l.iv) && l.iv<=500 &&
        pos(l.bid) && pos(l.ask) && l.ask>l.bid && 200*(l.ask-l.bid)/(l.ask+l.bid)<3 &&
        Number.isSafeInteger(l.book) && Math.abs(l.book-s.at)<=5000 &&
        Number.isSafeInteger(l.size) && l.size>=Math.abs(l.qty)*s.lot) &&
      new Set(s.legs.map(l=>l.key)).size===s.legs.length &&
      new Set(s.legs.map(l=>l.k+l.side)).size===s.legs.length &&
      Math.max(s.at,...s.legs.map(l=>l.book))-Math.min(s.at,...s.legs.map(l=>l.book))<=5000;
  }
  function capture(row, choices, now) {
    if (!row?.chain?.length || row.eod || row.catalogueOnly || !supported.includes(row.symbol))
      fail('Waiting for a dated Upstox snapshot.');
    const {symbol,expiry,lotSize:lot,rate} = row;
    const at=instant(row.greeksAt), stamp=instant(row.snapshotId), receipt=DeskSurface.pricingStamp(row);
    const session=TradingSessions.expirySession(expiry,symbol,row.exchangeWindow);
    const end=session?.end, close=DeskSurface.closeWindow(row,now);
    if (!finite(at) || !finite(stamp) || !finite(receipt) || at>receipt || stamp>now || receipt-at>5000 ||
        at!==instant(row.ivCapturedAt) || ist(at).slice(0,10)!==row.sessionDate ||
        (close ? !close.eligible : now-at>=60000)) fail('Waiting for a fresh or verified closing snapshot.');
    const hours=TradingSessions.session(row.sessionDate);
    const m=(at-Date.parse(row.sessionDate+'T00:00:00+05:30'))/60000;
    if (!hours || m<hours.startMins || m>=hours.endMins+1 ||
        (hours.breakStart!=null && m>=hours.breakStart && m<hours.breakEnd))
      fail('Outside the verified session.');
    if (!Number.isSafeInteger(lot) || lot<1) fail('Lot size unavailable.');
    if (!choices.length || choices.length>6) fail('Select one to six legs.');
    const unique = new Set();
    let quoteIssue='';
    const legs=choices.map(({k,side,qty,key})=>{
      if (!pos(k) || !['c','p'].includes(side) || !validQty(qty)) fail('Check strikes and whole lots.');
      const node=row.chain.find(n=>n.k===k), id=node?.[side+'Key'];
      const label=side==='c'?'Call':'Put';
      if (!identified(symbol,id) || (key && key!==id) ||
          row.chain.filter(n=>n.cKey===id || n.pKey===id).length!==1 || node.cKey===node.pKey ||
          (node.expiry!=null && node.expiry!==expiry) ||
          (node.snapshotId!=null && instant(node.snapshotId)!==stamp))
        fail('Contract missing or changed. No substitution.');
      if (unique.has(id)) fail('Combine duplicate contracts using lots.');
      unique.add(id);
      const iv=node['u'+label+'Iv'], bid=node[side+'Bid'], ask=node[side+'Ask'];
      const book=instant(node[side+'QuoteAt']);
      const sizes=[node[side+'BidQty'],node[side+'AskQty']];
      const size=sizes.every(Number.isSafeInteger) ? Math.min(...sizes) : 0;
      if (node[side+'BookSource']!=='Upstox /v2/market-quote/quotes' ||
          !finite(book) || book>receipt || receipt-book>5000 || !(pos(bid)&&pos(ask)&&ask>bid) ||
          200*(ask-bid)/(ask+bid)>=3 || size<lot*Math.abs(qty))
        quoteIssue='Need synchronized, two-sided depth for every lot and spreads below 3%.';
      return {k,side,qty,key:id,iv,bid,ask,book,size,delta:node['u'+label+'Delta'],
        gamma:node['broker'+label+'Gamma'],vega:node['broker'+label+'Vega'],
        theta:node['broker'+label+'Theta'],flag:node[side+'SmileIssue'] || node[side+'Wide']};
    });
    const base={schema:1,symbol,expiry,lot,at,end,rate,closed:!!close,legs};
    const missing=reason=>({...base,reason});
    if (!legs.every(l=>pos(l.iv)&&l.iv<=500)) return missing('Missing or invalid broker IV.');
    if (quoteIssue) return missing(quoteIssue);
    if (!(end>stamp)) return missing('Verified expiry clock unavailable or contract expired.');
    if (!(pos(rate)&&rate<.3)) return missing('Waiting for the RBI rate available at capture.');
    const mark=DeskSurface.forwardMark({...row,tCal:(end-at)/year});
    if (!mark?.value || (row.kind==='Weekly' && mark.source!=='Parity') ||
        (row.kind==='Monthly' && mark.source!=='Future'))
      return missing(row.kind==='Weekly'?'Need consistent weekly put–call parity.':'Need a fresh expiry-matched future.');
    const oldest=Math.min(at,mark.oldest,instant(row.spotQuoteAt),...legs.map(l=>l.book));
    if (!close && !(now-oldest<60000)) return missing('Quote expired. Waiting for the next snapshot.');
    const s={...base,oldest,f:mark.value,source:mark.source,estimated:!!mark.estimated,
      future:mark.source==='Future'?row.futureBook?.key:null};
    return valid(s) ? s : missing('Check contract identity and synchronized inputs.');
  }

  function greeks(legs) {
    const clean=legs.every(l=>pos(l.iv) && [l.delta,l.gamma,l.theta,l.vega].every(finite) &&
      l.gamma>=0 && l.vega>=0 && Math.abs(l.delta)<=1 && (l.side==='c'?l.delta>=0:l.delta<=0) &&
      [l.delta,l.gamma,l.theta,l.vega].some(v=>v!==0));
    return clean ? ['delta','gamma','theta','vega'].map(k=>total(legs,l=>l[k])) : null;
  }
  function payoff(s,f) {
    return total(s.legs,l=>Math.max(0,(l.side==='c'?1:-1)*(f-l.k)));
  }
  function maxLoss(s,fees) {
    if (total(s.legs,l=>l.side==='c'?1:0)<0) return Infinity;
    const worst = Math.min(...[0,...s.legs.map(l=>l.k)].map(f=>payoff(s,f)));
    return Math.max(0,(debit(s)-worst)*s.lot+fees);
  }
  // Model on the entry rate. A change of rate or forward basis is left in
  // the measured residual. Never use the midpoint as a simulated fill.
  function value(s,black,f,at,vols) {
    if (at===s.end) return payoff(s,f);
    const t=(s.end-at)/year;
    if (!(pos(f)&&t>0)) fail('Invalid forward or horizon.');
    return s.legs.reduce((sum,l,i)=>{
      const v=vols[i];
      if (!pos(v) || v>500) fail('Each exit IV must be above 0% and at most 500%.');
      const price=black(f,l.k,t,s.rate,v/100,l.side==='c').price;
      if (!(finite(price)&&price>=0)) fail('No reliable model price.');
      return sum+l.qty*price;
    },0);
  }
  function scenarios(s,black,{at,move,iv,shift,fees}) {
    const f=s.f+move;
    if (!valid(s) || !finite(move) || !pos(f) || !(finite(fees)&&fees>=0) ||
        !(at>s.at && at<=s.end)) fail('Check the exit time, forward move and costs.');
    const settlement=at===s.end;
    if (!settlement) {
      const day=ist(at).slice(0,10), clock=TradingSessions.expirySession(day,s.symbol);
      const m=(at-Date.parse(day+'T00:00:00+05:30'))/60000;
      const h=clock?.hours;
      if (!h || !(clock.start<=at && at<clock.segmentEnd) ||
          (h.windows && !h.windows.some(w=>m>=w.startMins && m<w.endMins)) ||
          (h.breakStart!=null && m>=h.breakStart && m<h.breakEnd))
        fail('Choose an exit inside an exchange session.');
    }
    const vols=s.legs.map(l=>shift?l.iv+iv:iv);
    const cost=debit(s)+(settlement?0:width(s))+fees/s.lot;
    const pnl=(level,volatilities=vols)=>value(s,black,level,at,volatilities)-cost;
    const net=pnl(f);
    if (!finite(net*s.lot)) fail('Scenario outside the supported range.');
    // Sign-changing roots only. Do not assume monotonicity for spreads.
    function crossings(fn,grid) {
      let a=grid[0], last=fn(a);
      const roots=[];
      for (const x of grid.slice(1)) {
        const v=fn(x);
        if (v*last<0) {
          let lo=a,hi=x;
          for (let i=0;i<36;i++) {
            const m=(lo+hi)/2;
            if (fn(m)*last>0) lo=m;
            else hi=m;
          }
          roots.push((lo+hi)/2);
        } else if (v===0 && last!==0) roots.push(x);
        a=x;last=v;
      }
      return roots;
    }
    const ivRoots=settlement?[]:crossings(v=>pnl(f,s.legs.map(()=>v)),
      [.01,...Array.from({length:200},(_,i)=>i+1)]);
    const grid=Array.from({length:241},(_,i)=>s.f*(.70+.0025*i));
    for (const l of s.legs) if (l.k>=.7*s.f && l.k<=1.3*s.f) grid.push(l.k);
    const moves=crossings(x=>pnl(x),[...new Set(grid)].sort((a,b)=>a-b)).map(x=>x-s.f);
    return {net,rupees:net*s.lot,ivRoots,moves,settlement,f};
  }
  function explain(s,x,black,fees) {
    if (!valid(s) || !valid(x) || x.at<=s.at || x.end!==s.end || x.source!==s.source ||
        s.future!==x.future || x.legs.length!==s.legs.length ||
        !s.legs.every((l,i)=>contract(s,i)===contract(x,i) && x.legs[i].book>l.book) ||
        !finite(fees) || fees<0) fail('Waiting for a later matching capture of every saved contract.');
    const iv=s.legs.map(l=>l.iv), d=x.f-s.f;
    const start=value(s,black,s.f,s.at,iv), moved=value(s,black,x.f,s.at,iv);
    const rolled=value(s,black,x.f,x.at,iv), end=value(s,black,x.f,x.at,x.legs.map(l=>l.iv));
    const model=l=>black(s.f,l.k,(s.end-s.at)/year,s.rate,l.iv/100,l.side==='c');
    const delta=total(s.legs,l=>model(l).delta)*d;
    const gamma=total(s.legs,l=>model(l).gamma)*d*d/2;
    const result={delta,gamma,time:rolled-moved,iv:end-rolled,higher:moved-start-delta-gamma,
      residual:total(x.legs,mid)-total(s.legs,mid)-(end-start),
      spread:-width(s)-width(x),fees:-fees/s.lot};
    const net=liquidation(x)-debit(s)-fees/s.lot;
    if (!(Math.abs(Object.values(result).reduce((a,b)=>a+b,0)-net)<1e-6)) fail('Attribution does not reconcile.');
    return {result,net,rupees:net*s.lot};
  }
  return {capture,valid,greeks,debit,liquidation,width,maxLoss,scenarios,explain,ist};
})();

// One editable draft and at most one pinned, immutable entry per symbol/expiry.
// Panels are lazy. A disabled browser store only affects persistence.
const PositionPanel = (() => {
  const P=PositionStudy, panels=new WeakMap(), drafts=new Map();
  const fmt=(v,n=2)=>Number.isFinite(v)?v.toLocaleString('en-IN',{minimumFractionDigits:n,maximumFractionDigits:n}):'—';
  const signed=(v,n=2)=>Number.isFinite(v)?(v>0?'+':v<0?'−':'')+fmt(Math.abs(v),n):'—';
  const money=v=>!Number.isFinite(v)?'—':(v<0?'−':'')+'₹'+fmt(Math.abs(v));
  const time=t=>P.ist(t).slice(0,19).replace('T',' ')+' IST';
  const pair=k=>['c','p'].map(side=>({k,side,qty:1}));
  function choices(s) {return s.legs.map(({key,k,qty,side})=>({key,k,qty,side}));}
  function initial(key,row,k) {
    if (!drafts.has(key)) {
      let pin=null,notice='';
      try {
        const raw=localStorage.getItem(key);
        if (raw) {
          const p=JSON.parse(raw);
          if (!P.valid(p) || p.symbol!==row.symbol || p.expiry!==row.expiry) notice='Saved entry unavailable.';
          else pin=p;
        }
      } catch {notice='Session only · browser storage unavailable';}
      drafts.set(key,{pin,legs:pin?choices(pin):pair(k),notice,fees:'0',move:'0',iv:'0',mode:'shift'});
    }
    return drafts.get(key);
  }
  function windows(day,s) {
    const clock=TradingSessions.expirySession(day,s.symbol);
    if (!clock || day>s.expiry) return [];
    const base=Date.parse(day+'T00:00:00+05:30'), h=clock.hours;
    const spans=h.windows || (h.breakStart!=null ?
      [{startMins:h.startMins,endMins:h.breakStart},{startMins:h.breakEnd,endMins:h.endMins}] : [h]);
    return spans.map(w=>[base+w.startMins*60000,Math.min(base+w.endMins*60000,s.end)]);
  }
  function exits(s) {
    const options=[];
    for (let i=0;i<=370;i++) {
      const d=P.ist(s.at+i*86400000).slice(0,10);
      if (d>s.expiry) break;
      for (const [start,end] of windows(d,s)) {
        if (i===0) for (const minutes of [15,60]) {
          const t=s.at+minutes*60000;
          if (t>=start && t<end) options.push([t,'+'+minutes+' min']);
        }
        if (start>s.at) options.push([start,d.slice(5)+' · '+P.ist(start).slice(11,16)]);
        const near=end-60000;
        if (near>s.at && near>start) options.push([near,d.slice(5)+' · '+P.ist(near).slice(11,16)]);
      }
    }
    options.push([s.end,'Expiry payoff']);
    return options;
  }
  function attach(host,black) {
    host.innerHTML=`
      <button type="button" class="ps-toggle" aria-expanded="false">
        <strong>Position lab</strong><span>Greeks · Scenarios · P&amp;L</span><b aria-hidden="true">＋</b>
      </button>
      <div class="ps-body" hidden>
        <div class="ps-line"><strong class="ps-name"></strong><span class="ps-clock"></span></div>
        <div class="ps-legs"></div>
        <div class="ps-line ps-actions">
          <button type="button" data-act="pair">ATM straddle</button>
          <button type="button" data-act="add">+ Leg</button>
          <button type="button" data-act="pin">Save entry</button>
          <button type="button" data-act="clear" hidden>Clear entry</button>
        </div>
        <p class="ps-warning" role="status"></p>
        <div class="ps-quote"></div>
        <div class="ps-stats"></div>
        <div class="ps-plan" hidden>
          <div class="ps-line"><strong>Exit scenario</strong><span>Black-76 · IST</span></div>
          <div class="ps-inputs">
            <label>Exit time<select name="when"></select></label>
            <label>Forward Δ, pts<input type="number" step="any" name="move"></label>
            <label>IV assumption<select name="mode"><option value="shift">Shift each, pp</option><option value="flat">Flat IV, %</option></select></label>
            <label>IV input<input type="number" step="any" name="iv"></label>
            <label>Total costs, ₹<input name="fees" type="number" min="0" step="any"></label>
          </div>
          <div class="ps-outcome" aria-live="polite"></div>
          <div class="ps-change"></div>
          <p class="ps-note">Buy at ask · Sell at bid · Include fees and slippage. No orders.</p>
          <details class="ps-method"><summary>Exit assumptions &amp; saved entries</summary>
            <p class="ps-note">Exit uses the entry half-spread, zero at settlement.</p>
            <p class="ps-note">Save one entry per expiry on this browser and site. Reopen the same expiry for the latest comparison. No missing quotes are filled.</p>
          </details>
        </div>
      </div>`;
    const el=q=>host.querySelector(q), control=n=>el('[name="'+n+'"]'), act=n=>el('[data-act="'+n+'"]');
    const text=(q,v)=>{el(q).textContent=v};
    const line=(a,b)=>'<div><span>'+a+'</span><b>'+b+'</b></div>';
    const tile=(label,v)=>'<div><span>'+label+'</span><strong>'+v+'</strong></div>';
    const num=name=>control(name).valueAsNumber;
    let row,k,key,draft,observed,anchor,timer,open=false,layout='',optionsId='';
    function message(msg) {text('.ps-warning',msg);}
    function inputs() {
      const locked=!!draft.pin;
      const strikes=[...new Set(row.chain.map(n=>n.k).filter(n=>Number.isFinite(n)&&n>0))].sort((a,b)=>a-b);
      const signature=JSON.stringify([key,locked,draft.legs,strikes]);
      if (signature===layout) return;
      layout=signature;
      const disabled=locked?' disabled':'';
      const menu=(field,name,i,items,value)=>'<select aria-label="'+name+' '+(i+1)+'" data-field="'+field+'"'+disabled+'>'+
        items.map(([x,l])=>'<option value="'+x+'"'+(x===value?' selected':'')+'>'+l+'</option>').join('')+'</select>';
      el('.ps-legs').innerHTML=draft.legs.map((l,i)=>
        '<div data-leg="'+i+'">'+menu('direction','Action',i,[[1,'Buy'],[-1,'Sell']],Math.sign(l.qty))+
        menu('k','Strike',i,(strikes.includes(l.k)?strikes:[l.k,...strikes]).map(x=>[x,fmt(x,0)]),l.k)+
        menu('side','Option',i,[['c','Call'],['p','Put']],l.side)+
        '<input data-field="qty" type="number" min="1" max="100" step="1" aria-label="Lots '+(i+1)+'" value="'+Math.abs(l.qty)+'"'+disabled+'>'+
        '<button type="button" aria-label="Remove leg '+(i+1)+'" data-act="remove"'+(locked||draft.legs.length===1?' disabled':'')+'>×</button>'+
        '<small></small></div>').join('');
      act('add').disabled=locked || draft.legs.length>=6;
      act('pair').disabled=locked || !Number.isFinite(k);
      act('pin').hidden=locked;
      act('clear').hidden=!locked;
      for (const name of ['fees','move','iv','mode']) control(name).value=draft[name];
    }
    function plan() {
      if (!anchor) return;
      const id=[key,anchor.at,anchor.end].join('/');
      if (id!==optionsId) {
        optionsId=id;
        const list=exits(anchor);
        control('when').replaceChildren(...list.map(([t,label])=>new Option(label,String(t))));
        if (list.some(([t])=>t===draft.when)) control('when').value=String(draft.when);
      }
      const at=Number(control('when').value), fees=num('fees'), box=el('.ps-outcome');
      const expires=at===anchor.end;
      control('iv').disabled=control('mode').disabled=expires;
      const change=el('.ps-change');
      change.textContent='';
      if (!(fees>=0 && Number.isFinite(fees))) {box.textContent='Enter total non-negative costs in rupees.';return;}
      if (draft.pin) {
        change.textContent='Entry saved locally · waiting for a later matching quote.';
        if (observed && observed.at>anchor.at) {
          try {
            const result=P.explain(anchor,observed,black,fees);
            const labels={delta:'Direction · Δ',gamma:'Curvature · Γ',time:'Time · Θ',iv:'IV · Vega',higher:'Higher order',residual:'Model gap',spread:'Spread',fees:'Costs'};
            const scale=Math.max(.0001,...Object.values(result.result).map(Math.abs));
            change.innerHTML='<div class="ps-line"><strong>Quoted P&amp;L · '+money(result.rupees)+'</strong><span>'+signed(result.net)+' pts</span></div>'+
              '<p>'+time(anchor.at)+' → '+time(observed.at)+'</p>'+
              '<p>Entry '+fmt(P.debit(anchor))+' → Exit '+fmt(P.liquidation(observed))+' pts · Forward '+fmt(anchor.f)+' → '+fmt(observed.f)+'</p>'+
              Object.entries(result.result).map(([name,v])=>'<div class="ps-bar"><span>'+labels[name]+'</span><i><em class="'+(v<0?'ps-down':'ps-up')+'" style="width:'+Math.abs(v)/scale*50+'%"></em></i><b>'+signed(v,3)+'</b></div>').join('')+
              '<p>Entry rate held fixed. Repriced in order of forward, time and IV. Model gap reconciles book midpoints. Includes spread and costs.</p>';
          } catch(e) {change.textContent=e.message;}
        }
      }
      try {
        const r=P.scenarios(anchor,black,{at,fees,move:num('move'),iv:num('iv'),shift:draft.mode==='shift'});
        const roots=(vs,suffix,format)=>vs.length?vs.map(x=>format(x,2)+suffix).join(' / '):'None found';
        const loss=P.maxLoss(anchor,fees);
        box.innerHTML='<div class="ps-summary">'+tile('Estimated P&amp;L',money(r.rupees))+
          tile('Max expiry loss',loss===Infinity?'Unlimited':money(loss))+tile('Net points',signed(r.net))+'</div>'+
          line('Exit forward · '+time(at).slice(0,16),fmt(r.f))+
          (expires?'':line('Break-even flat IV',roots(r.ivRoots,'%',fmt)))+
          line('Break-even move',roots(r.moves,' pts',signed))+
          '<p>Estimated crossings within ±30% of the entry forward'+(expires?'.':' and 0.01–200% flat IV.')+' Narrow or touching levels can be missed.</p>';
      } catch(e) {box.textContent=e.message;}
    }
    function render() {
      clearTimeout(timer);
      if (!open) return;
      observed=anchor=null;
      const has=!!row?.chain?.length && (Number.isFinite(k) && k>0 || drafts.get('vl.position.1.'+row.symbol+'.'+row.expiry)?.pin);
      el('.ps-plan').hidden=true;
      act('pin').disabled=true;
      for(const q of ['.ps-legs','.ps-actions']) el(q).hidden=!has;
      for(const q of ['.ps-name','.ps-clock','.ps-stats','.ps-quote']) text(q,'');
      if (!has) {message('Waiting for an identified option chain.');return;}
      key='vl.position.1.'+row.symbol+'.'+row.expiry;
      draft=initial(key,row,k);
      text('.ps-name',row.symbol+' · '+row.expiry+' · Lots');
      inputs();
      for(const small of host.querySelectorAll('[data-leg] small')) small.textContent='';
      let mark,issue='';
      try {
        mark=P.capture(row,draft.legs,Date.now());
        issue=mark.reason || '';
        if (!issue) observed=mark;
        text('.ps-clock','Upstox · '+(mark.closed?'Close · indicative · ':'')+time(mark.at));
        if (!mark.closed && (mark.oldest??mark.at)+60000>Date.now())
          timer=setTimeout(render,Math.max(1,(mark.oldest??mark.at)+60000-Date.now()));
        mark.legs.forEach((l,i)=>{
          const info='IV '+(l.iv>0?fmt(l.iv)+'%':'—')+'   ·   Bid '+(l.bid>0?fmt(l.bid):'—')+'   Ask '+(l.ask>0?fmt(l.ask):'—')+
            (P.greeks([l]) ? '   ·   Δ '+fmt(l.delta,4)+'   Γ '+fmt(l.gamma,5)+'   Θ '+fmt(l.theta)+'   Vega '+fmt(l.vega) : ' · Greeks unavailable');
          text('[data-leg="'+i+'"] small',info);
        });
        const g=P.greeks(mark.legs);
        el('.ps-stats').innerHTML=['Delta','Gamma','Theta / day','Vega / pp'].map((l,i)=>tile(l,fmt(g?.[i],[4,5,2,2][i]))).join('');
        if (!g) issue+=' Incomplete Upstox Greeks.';
        if (mark.legs.some(l=>l.flag)) issue+=' Indicative broker marks.';
      } catch(e) {issue=e.message;}
      anchor=draft.pin || observed;
      message([draft.notice,issue].filter(Boolean).join(' · '));
      act('pin').disabled=!observed;
      if (!anchor) return;
      const cost=P.debit(anchor);
      text('.ps-quote',(draft.pin?'Saved '+time(anchor.at)+(anchor.closed?' · close':'')+' · ':'')+
        (cost>=0?'Debit ':'Credit ')+fmt(Math.abs(cost))+' pts · '+money(Math.abs(cost)*anchor.lot)+
        ' · '+anchor.source+' '+fmt(anchor.f)+(anchor.estimated?' (one pair)':'')+
        ' · '+anchor.lot+' units/lot');
      el('.ps-plan').hidden=false;
      plan();
    }
    el('.ps-toggle').onclick=()=>{
      open=!open;
      el('.ps-toggle').setAttribute('aria-expanded',String(open));
      text('.ps-toggle b',open?'−':'＋');
      el('.ps-body').hidden=!open;
      render();
    };
    host.addEventListener('click',e=>{
      const a=e.target.dataset.act;
      if (!a || !draft) return;
      if (a==='clear') {
        try {localStorage.removeItem(key);draft.notice='';}
        catch {draft.notice='Unable to clear browser storage.';}
        draft.pin=null;
        draft.legs=draft.legs.map(({side,k,qty})=>({side,k,qty}));
      } else if (!draft.pin) {
        if (a==='pin') {
          render();
          if (!observed) return;
          draft.pin=observed;draft.legs=choices(observed);
          try {localStorage.setItem(key,JSON.stringify(observed));draft.notice='';}
          catch {draft.notice='Session only · browser storage unavailable';}
        } else if (a==='pair') draft.legs=pair(k);
        else if (a==='remove') draft.legs.splice(Number(e.target.closest('[data-leg]').dataset.leg),1);
        else if (a==='add') {
          const strikes=row.chain.map(n=>n.k).filter(n=>Number.isFinite(n)&&n>0).sort((a,b)=>Math.abs(a-k)-Math.abs(b-k));
          const next=strikes.flatMap(pair).find(n=>!draft.legs.some(l=>l.side===n.side && l.k===n.k));
          if (next) draft.legs.push(next);
        }
      }
      render();
    });
    host.addEventListener('change',e=>{
      const field=e.target.dataset.field;
      if (field && !draft.pin) {
        if (field==='qty' && (!e.target.value || !e.target.validity.valid)) {layout='';render();message('Use 1–100 whole lots per leg. Restored the previous size.');return;}
        const l=draft.legs[Number(e.target.closest('[data-leg]').dataset.leg)], v=e.target.value;
        if (field==='direction') l.qty=Number(v)*Math.abs(l.qty);
        else if (field==='qty') l.qty=(l.qty<0?-1:1)*Number(v);
        else if (field==='k') l.k=Number(v);
        else l.side=v;
        render();
      }
      if (e.target.name==='mode') {
        draft.mode=e.target.value;
        control('iv').value=draft.iv=draft.mode==='shift'?'0':String(anchor.legs[0].iv);
        plan();
      }
      if (e.target.name==='when') {draft.when=Number(e.target.value);plan();}
    });
    host.addEventListener('input',e=>{
      if (['move','iv','fees'].includes(e.target.name)) {draft[e.target.name]=e.target.value;plan();}
    });
    return (next,strike)=>{row=next;k=strike;render();};
  }
  return {show(host,row,k,black) {
    if (!host?.querySelector || !host.addEventListener) return;
    try {
      if (!panels.has(host)) panels.set(host,attach(host,black));
      panels.get(host)(row,k);
    } catch {
      panels.delete(host);
      host.textContent='Position analysis unavailable.';
    }
  }};
})();
