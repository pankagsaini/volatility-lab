/* The archive publisher and dashboard read the same Upstox chain fields. */
const ExpiryChain = (() => {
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
  function quoteTime(value) {
    if (Number.isSafeInteger(value)) return value;
    if (typeof value !== 'string') return NaN;
    if (/^\d{13}$/.test(value)) return Number(value);
    return /(?:Z|[+-]\d\d:\d\d)$/.test(value) ? Date.parse(value) : NaN;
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
    // A collapsed table has no height. Center ATM once the user opens it.
    const panel = el(prefix+'ChainPanel');
    panel?.addEventListener?.('toggle', () => {
      if (panel.open && current) focusAtm(current);
    });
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
      for (const row of visibleRows(snap, Math.min(Number(width.value),20), order, ascending)) {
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

  return {atmIndex,legCounts,validLegKey,matchesContract,checkedLeg,datedIds,activeIds,listedStrikes,
    smileSnapshot,createTable,keys};
})();
