/* Quote-only display. Do not modify the captured ATM row or its historical statistics. */
const DeskSurface = (() => {
  const positive = x => Number.isFinite(x) && x > 0;
  const labels = ['10Δ put','25Δ put','ATM','25Δ call','10Δ call'];
  const ms = t => /^\d{10,13}$/.test(String(t)) ?
    Number(t)*(String(t).length === 10 ? 1000 : 1) : typeof t === 'number' ? t : Date.parse(t);
  const same = (times, ref, lag) => Number.isFinite(ref) &&
    times.every(t=> Number.isFinite(t) && t <= ref && ref-t <= lag) &&
    Math.max(...times) - Math.min(...times) <= lag;
  const day = t => new Date(t + 19800000).toISOString().slice(0,10);

  // The retained spot Smile and the live chain share one event clock and
  // one quality decision. A valid book can support a missing trade time,
  // but it cannot make an explicitly stale trade current.
  function validEvent(at,received,captured,actual,localHours,midnight) {
    if (!(captured-120000<=at && at<=received && received<=captured)) return false;
    if (actual) return (actual.windows || [actual]).some(w=>at>=w.start && captured<w.end+60000);
    if (!localHours) return false;
    const periods=localHours.windows || (localHours.breakStart!=null
      ? [{startMins:localHours.startMins,endMins:localHours.breakStart},
         {startMins:localHours.breakEnd,endMins:localHours.endMins}] : [localHours]);
    return periods.some(w=>at>=midnight+w.startMins*60000 && captured<midnight+(w.endMins+1)*60000);
  }

  function legQuality(node,p,md) {
    const price=node[p+'Ltp'], bid=node[p+'Bid'], ask=node[p+'Ask'];
    const inBook=node[p+'QuoteAt']!=null && bid>0 && ask>bid && price>=bid && price<=ask &&
      node[p+'BidQty']>0 && node[p+'AskQty']>0;
    node[p+'Wide']=bid>0 && ask>bid && 200*(ask-bid)/(ask+bid)>3;
    node[p+'SmileIssue']=!node[p+'Key'] ? 'Missing leg'
      : !(price>0) || md.volume===0 ? 'No trade'
      : bid>0 && ask>bid && (price<bid || price>ask) ? 'Outside book'
      : md.last_trade_time!=null && !node[p+'TradeAt'] ? 'Old trade'
      : !node[p+'TradeAt'] && !inBook ? 'Unverified' : null;
  }

  // Absent or malformed provenance never implies an unflagged observation.
  function closeQuality(row) {
    const q=row.quality;
    if (!Array.isArray(q) || q.length!==5 || !row.values.every((v,i)=>v===null ? q[i]===null :
        typeof q[i]?.indicative==='boolean' && typeof q[i]?.interpolated==='boolean' &&
        Object.keys(q[i]).length===2 && !(i===2 && q[i].interpolated))) return null;
    return q;
  }
  const median = a => {
    const ordered = a.slice().sort((a,b)=>a-b), i = ordered.length >> 1;
    return ordered.length%2 ? ordered[i] : (ordered[i-1]+ordered[i])/2;
  };
  function book(node,p,lot,width) {
    const bid=node?.[p+'Bid'], ask=node?.[p+'Ask'];
    return Number.isInteger(lot) && lot>0 && positive(bid) && positive(ask) && ask>bid &&
      200*(ask-bid)/(ask+bid)<width && [p+'BidQty',p+'AskQty'].every(k=>Number.isSafeInteger(node[k]) && node[k]>=lot);
  }

  const maxLag=r=>r.streamQuality?3000:5000;
  // The envelope identifies the batch. Its last expiry can arrive seconds
  // after this expiry's chain and its own index quote were both in hand.
  function pricingStamp(row) {
    const batch=ms(row.snapshotId);
    if (row.streamQuality || row.pricingReceiptAt===undefined) return batch;
    const local=ms(row.pricingReceiptAt);
    return same([local],batch,120000) && day(local)===day(batch) ? local : NaN;
  }

  // Decimal half-up for display only, including the mean of two broker IVs.
  function fixed(value,digits=2) {
    const scale=10**digits, n=Math.abs(value);
    const result=Math.round((n+Number.EPSILON*n)*scale)/scale;
    return (value<0 && result ? '-' : '')+result.toFixed(digits);
  }
  function signalTimes(r) {
    const times=[ms(r.spotQuoteAt),ms(r.ivCapturedAt)];
    if (r.greeksAt!=null) times.push(ms(r.greeksAt));
    return times;
  }

  const fullQuote='Upstox /v2/market-quote/quotes';
  function validPair(r,n) {
    return n.cKey && n.pKey && n.cKey!==n.pKey &&
      (n.snapshotId==null || ms(n.snapshotId)===ms(r.snapshotId)) &&
      (r.streamQuality || (n.cBookSource===fullQuote && n.pBookSource===fullQuote)) &&
      same([ms(n.cQuoteAt),ms(n.pQuoteAt)],pricingStamp(r),maxLag(r)) &&
      book(n,'c',r.lotSize,3) && book(n,'p',r.lotSize,3);
  }

  // Price the selected expiry only. The normalizer validates the underlying,
  // expiry, strike and unique leg IDs before assigning event times and depth.
  function forward(r,grid) {
    const stamp=pricingStamp(r), lag=maxLag(r);
    if (r.eod || r.closeLabel || r.catalogueOnly || !positive(r.spot) || !same(signalTimes(r),stamp,lag) ||
        day(stamp)!==r.sessionDate) return {reason:'Missing or stale capture'};
    if ((r.catalogueDay!=null && r.catalogueDay!==r.sessionDate) ||
        !(r.expiry>r.sessionDate || (r.expiry===r.sessionDate && positive(r.tCal)))) return {reason:'Check expiry or catalogue'};
    const f=r.futureBook;
    if (r.kind==='Monthly') {
      if (!f?.key || f.expiry!==r.expiry) return {reason:'No matching future'};
      if (!same([ms(f.fQuoteAt)],stamp,lag) || !book(f,'f',f.lotSize??r.lotSize,.1) ||
          (r.streamQuality&&!r.streamQuality.usableFuture)) return {reason:'Future book unverified'};
      return {value:(f.fBid+f.fAsk)/2,low:f.fBid,high:f.fAsk,source:'Future',oldest:ms(f.fQuoteAt)};
    }
    if (r.kind!=='Weekly') return {reason:'Expiry type unknown'};
    if (!positive(r.tCal) || !Number.isFinite(r.rate)) return {reason:'Rate or expiry time missing'};
    if (!Number.isSafeInteger(r.lotSize) || r.lotSize<=0) return {reason:'Lot size unavailable'};
    const factor=Math.exp(r.rate*r.tCal);
    const pairs=[];
    const nearby=grid.slice().sort((a,b)=>Math.abs(a.k-r.spot)-Math.abs(b.k-r.spot) || a.k-b.k).slice(0,7);
    for (const n of nearby) {
      if (!validPair(r,n)) continue;
      const low=n.k+factor*(n.cBid-n.pAsk), high=n.k+factor*(n.cAsk-n.pBid);
      if (positive(low) && positive(high) && low<high)
        pairs.push({low,high,mid:(low+high)/2,oldest:Math.min(ms(n.cQuoteAt),ms(n.pQuoteAt))});
    }
    if (!pairs.length) return {reason:'No valid call/put books'};
    const value=median(pairs.map(x=>x.mid)), low=Math.max(...pairs.map(x=>x.low)),
      high=Math.min(...pairs.map(x=>x.high));
    const basis={source:'Parity',pairs:pairs.length,oldest:Math.min(...pairs.map(x=>x.oldest))};
    if (low<=high) return {...basis,value:Math.max(low,Math.min(high,value)),low,high,
      estimated:pairs.length===1};

    // No common executable price. Only the header may test whether the
    // entire envelope still identifies a single listed strike.
    return {reason:'Conflicting parity quotes', envelope:{...basis,estimated:true,value,
      low:Math.min(...pairs.map(x=>x.low)), high:Math.max(...pairs.map(x=>x.high))}};
  }

  // Two missing alternate strikes also produce equal adjacent gaps.
  // A wider run bounded by finer strikes is ambiguous. At a transition
  // to a coarser outer grid require at least three matching intervals.
  function continuous(grid,low,high) {
    if (grid.length<3) return false;
    const steps=grid.slice(1).map((n,i)=>n.k-grid[i].k);
    const eps=1e-6;
    // Check all narrower steps on both sides in linear time. Multi-tier
    // grids can have more than one legitimate change of strike spacing.
    const rightMin=steps.slice();
    for (let j=steps.length-2;j>=0;j--) rightMin[j]=Math.min(steps[j],rightMin[j+1]);
    let leftMin=Infinity;
    for (let i=0;i<steps.length;) {
      const step=steps[i];
      let end=i+1;
      while (end<steps.length && Math.abs(steps[end]-step)<eps) end++;
      if (low<grid[end].k && high>grid[i].k) {
        const finerLeft=leftMin<step-eps, finerRight=end<steps.length && rightMin[end]<step-eps;
        if (finerLeft && finerRight) return false;
        if (end-i<(finerLeft || finerRight ? 3 : 2)) return false;
      }
      leftMin=Math.min(leftMin,step);
      i=end;
    }
    return true;
  }

  function anchor(r,grid,f=forward(r,grid)) {
    const spot={node:grid.find(n=>n.k===r.atm),level:r.spot,source:'Spot',forward:null};
    // Only identify a unique nearest listed strike when the entire
    // admissible forward interval resolves to the same strike.
    if (r.atm===null) return {...spot,gridGap:true,forwardReason:'Strike gap'};
    if (f.reason) return {...spot,forwardReason:f.reason};
    if (f.low<grid[0].k || f.high>grid.at(-1).k) return {...spot,forwardReason:'Outside strike grid'};
    if (!continuous(grid,f.low,f.high)) return {...spot,gridGap:true,forwardReason:'Strike gap'};
    const i=grid.findIndex((n,j)=>(!j || f.low>(grid[j-1].k+n.k)/2) &&
      (j===grid.length-1 || f.high<(n.k+grid[j+1].k)/2));
    if (i<0) return {...spot,forwardReason:'Ambiguous ATM strike'};
    if (r.listedStrikes) {
      const ks=r.listedStrikes, k=grid[i].k, j=ks.indexOf(k);
      if (j<0 || (j>0 && f.low<=(ks[j-1]+k)/2) || (j+1<ks.length && f.high>=(k+ks[j+1])/2))
        return {...spot,gridGap:true,forwardReason:'Strike gap'};
    }
    return {node:grid[i],level:f.value,source:f.source,forward:f};
  }

  // Older verified history embeds a paired broker average and per-leg
  // fields, but no instrument IDs or book times. Never apply it to live rows.
  function recorded(r) {
    return r.archiveFile && r.archivedAsOf && !r.snapshotId && r.ivSource==='Upstox option_greeks.iv';
  }

  function center(r,mark) {
    const n=mark.node;
    if (!n || (n.k===r.atm && r.atmEvidence===false)) return null;
    if (!recorded(r) && !r.closeLabel && (!n.cKey || !n.pKey || n.cKey===n.pKey)) return null;
    const a=n.uCallIv, b=n.uPutIv;
    if (!positive(a) || !positive(b)) return null;
    if (recorded(r) && (!positive(r.brokerAtmIv) || Math.abs((a+b)/2-r.brokerAtmIv)>1e-6)) return null;
    if (r.streamQuality && !r.closeLabel && n.k!==r.atm) {
      const t=ms(r.snapshotId), stamps=[ms(n.cStatsAt),ms(n.pStatsAt),ms(r.spotQuoteAt)];
      if (!same(stamps,t,3000) || stamps.some(s=>Math.floor(s/60000)!==Math.floor(t/60000))) return null;
    }
    return {iv:(a+b)/2,strike:n.k,flag:!!(n.cSmileIssue || n.pSmileIssue || n.cWide || n.pWide ||
      mark.forward && (mark.forward.estimated || !validPair(r,n)))};
  }

  function wing(row,grid,level,p,target,missing) {
    const call=p==='c', side=call?'uCall':'uPut';
    const points=grid.map(n=>{
      const iv=n[side+'Iv'],delta=n[side+'Delta'];
      if (!positive(level) || !(call?n.k>level:n.k<level) || !positive(iv) ||
          !positive(call?delta:-delta) || Math.abs(delta)>1) return null;
      if (!recorded(row) && !row.closeLabel && (!n[p+'Key'] || n.cKey && n.cKey===n.pKey)) return null;
      const issue=n[p+'SmileIssue'];
      if (row.streamQuality && !row.closeLabel && !same([ms(n[p+'StatsAt']),ms(row.spotQuoteAt)],ms(row.snapshotId),3000)) return null;
      if (issue==='Duplicate leg' || issue==='Missing leg') return null;
      // A broker IV/delta observation has its own provenance. An old last trade
      // cannot validate a book; keep this observation explicitly indicative.
      return {iv,delta,strike:n.k,flag:!!(row.closeLabel || issue || n[p+'Wide'] || recorded(row))};
    });
    const choices=[];
    const step=Math.min(...grid.slice(1).map((n,i)=>n.k-grid[i].k));
    for (let i=0;i<points.length;i++) {
      const a=points[i], b=points[i+1];
      if (!a) continue;
      if (a.delta===target) choices.push(a);
      if (!b || b.strike-a.strike>step+1e-6 || !(a.delta>target && b.delta<target) || a.delta-b.delta>.100000001) continue;
      if (row.listedStrikes?.some(k=>a.strike<k && k<b.strike)) continue;
      const w=(a.delta-target)/(a.delta-b.delta);
      choices.push({iv:a.iv+(b.iv-a.iv)*w,delta:target,interpolated:true,flag:a.flag||b.flag});
    }
    if (choices.length===1) return choices[0];
    const valid=points.filter(Boolean);
    missing.add(choices.length ? 'Conflicting deltas' :
      !valid.length ? 'Missing IV or delta' :
      valid.every(v=>Math.abs(v.delta)>Math.abs(target)) ? 'Delta outside quotes' : 'Quote gap');
    return null;
  }

  function strikeGrid(row) {
    const grid=(row.chain||[]).slice().sort((a,b)=>a.k-b.k);
    return grid.some((n,i)=>!positive(n.k) || i && n.k===grid[i-1].k || n.expiry!=null && n.expiry!==row.expiry) ? [] : grid;
  }

  function reading(row,spotOnly=false,grid=strikeGrid(row),price) {
    const invalid={source:'Spot',marks:Array(5).fill(null),forward:null,rr:null,bf:null,strike:null};
    if (row.eod || row.catalogueOnly || !grid.length) return invalid;
    const a=spotOnly ? {node:grid.find(n=>n.k===row.atm),level:row.spot,source:'Spot',forward:null} : anchor(row,grid,price);
    const atm=center(row,a);
    const missing=new Set();
    const pick=(p,target)=>wing(row,grid,a.level,p,target,missing);
    const marks=[pick('p',-.10),pick('p',-.25),atm,pick('c',.25),pick('c',.10)];
    const put=marks[1],call=marks[3], pair=put && call;
    const rr=pair ? put.iv-call.iv : null, bf=pair && atm ? (put.iv+call.iv)/2-atm.iv : null;
    return {marks,missing:[...missing],strike:a.node?.k,source:a.source,forward:a.forward,forwardReason:a.forwardReason,gridGap:!!a.gridGap,rr,bf,
      indicative:!!(a.forward?.estimated || put?.flag || call?.flag || (bf!==null && atm?.flag)),interpolated:!!(put?.interpolated || call?.interpolated)};
  }

  // The reference clock is the exchange session, never the browser's local
  // midnight. A closing comparison accepts the last stream minute and the
  // first post-close snapshot minute. Keep the exact quote time either way.
  function closeWindow(row, now=Date.now()) {
    if (row.catalogueOnly || !row.sessionDate || typeof TradingSessions==='undefined') return null;
    const session=TradingSessions.session(row.sessionDate);
    const at=ms(row.ivCapturedAt||row.snapshotId);
    if (!session || !Number.isFinite(at) || day(at)!==row.sessionDate || at>now) return null;
    const close=Date.parse(row.sessionDate+'T00:00:00+05:30')+session.endMins*60000;
    if (now<close || !Number.isFinite(close)) return null;
    const offset=at-close;
    return {close,offset,eligible:Math.abs(offset)<=60000};
  }

  // OI ratios must use the same universe even when a full chain is available.
  // Missing, duplicate or irregular strikes and missing OI are not zeros.
  function spotPcr(grid,atm) {
    const i=grid.findIndex(n=>n.k===atm);
    if (i<20 || i+20>=grid.length) return null;
    const rows=grid.slice(i-20,i+21), step=rows[1].k-rows[0].k;
    let calls=0,puts=0;
    for (let j=0;j<rows.length;j++) {
      const {k,cOi,pOi}=rows[j];
      if (!positive(step) || Math.abs(k-atm-(j-20)*step)>1e-6 ||
          ![cOi,pOi].every(x=>Number.isFinite(x)&&x>=0)) return null;
      calls+=cOi;
      puts+=pOi;
    }
    return calls>0 && Number.isFinite(puts/calls) ? puts/calls : null;
  }

  // Broker IV remains an observation even if a book timestamp is missing.
  // Live status additionally requires every contributing event clock,
  // including the recorded spot pair when a forward selects another strike.
  function aligned(row,grid,selected,forward,now) {
    const stamp=pricingStamp(row), times=signalTimes(row);
    if (!positive(row.spot) || row.atmEvidence!==true || !Number.isFinite(stamp) ||
        ms(row.snapshotId)>now || day(stamp)!==row.sessionDate) return false;
    for (const strike of new Set([row.atm,selected])) {
      const node=grid.find(n=>n.k===strike);
      if (!center(row,{node})) return false;
      times.push(ms(node.cQuoteAt),ms(node.pQuoteAt));
      if (row.streamQuality) times.push(ms(node.cStatsAt),ms(node.pStatsAt));
    }
    if (forward) times.push(forward.oldest);
    return same(times,stamp,maxLag(row)) && now-Math.min(...times)<60000;
  }

  // A directional strike screen is independent of the two-leg parity
  // model. Each leg uses its own signed broker delta and the spot embedded
  // in that same chain. No premium, missing IV or other expiry can fill it.
  function buyerStrikes(row,grid,now,window) {
    const at=ms(row.ivCapturedAt), stamp=ms(row.snapshotId), spot=row.chainSpot;
    if (row.eod || row.catalogueOnly || row.closeLabel || row.streamQuality ||
        !positive(spot) || !positive(row.atm) || !grid.some(n=>n.k===row.atm) ||
        !Number.isFinite(at) || !Number.isFinite(stamp) || stamp>now || at>stamp ||
        stamp-at>120000 || day(at)!==row.sessionDate || day(stamp)!==row.sessionDate ||
        ms(row.greeksAt)!==at || row.catalogueDay!==row.sessionDate ||
        !(row.expiry>=row.sessionDate) || (window ? !window.eligible : day(now)!==row.sessionDate)) return null;
    const strikes=row.listedStrikes ? new Set(row.listedStrikes) : null;
    const pick=(prefix,side,sign)=>{
      let best=null;
      for(const n of grid){
        const delta=n['u'+side+'Delta'], key=n[prefix+'Key'];
        if (!key || n.cKey===n.pKey || (strikes && !strikes.has(n.k)) ||
            (n.snapshotId!=null && ms(n.snapshotId)!==stamp) ||
            !positive(n['u'+side+'Iv']) || !Number.isFinite(delta) ||
            sign*delta<.5 || sign*delta>.6 || sign*(spot-n.k)<0 ||
            (positive(row.cashSpot) && sign*(row.cashSpot-n.k)<0)) continue;
        // All eligible absolute deltas are at least 0.50. Use the raw
        // distance from that lower bound, before rounding for display.
        const distance=sign*delta-.50;
        if (!best || distance<best.distance ||
            (distance===best.distance && Math.abs(n.k-spot)<Math.abs(best.strike-spot)))
          best={strike:n.k,delta,distance,wide:!!n[prefix+'Wide']};
      }
      return best;
    };
    const until=at+60000;
    return {call:pick('c','Call',1),put:pick('p','Put',-1),at,
      delayed:!window && now>=until,until:!window && now<until ? until : Infinity};
  }

  // Only the reference label may round a usable midpoint at a boundary.
  // A gap, an exact tie or a wider disagreement leaves just the spot guide.
  function referenceStrike(row,grid,price) {
    const band=price?.envelope || price;
    if (!band || band.reason) return null;
    const full=anchor(row,grid,band);
    if (full.forward) return full;
    if (full.forwardReason!=='Ambiguous ATM strike') return null;
    const at=x=>anchor(row,grid,{...band,low:x,high:x,estimated:true});
    const left=at(band.low), right=at(band.high), middle=at(band.value);
    if (!left.forward || !right.forward || !middle.forward ||
        grid.indexOf(right.node)!==grid.indexOf(left.node)+1 ||
        band.high-band.low>right.node.k-left.node.k) return null;
    return {...middle,rounded:true};
  }

  function display(row,now=Date.now()) {
    const window=closeWindow(row,now);
    const grid=strikeGrid(row);
    const price=grid.length ? forward(row,grid) : undefined;
    let view=reading(row,!!window,grid,price);
    // An intraday forward ages out with its oldest input, even if a refresh
    // fails. A dated close has its own eligibility window.
    const expires=f=>!window && f ? Math.min(...signalTimes(row),f.oldest)+60000 : Infinity;
    const deadline=expires(view.forward);
    // The header estimate can expire independently of the live spot badge.
    const headerDeadline=expires(price?.envelope);
    const expiredCapture=!window && (ms(row.snapshotId)>now || now>=deadline);
    if (expiredCapture) view=reading(row,true,grid);
    const alternative=window && view.strike ? anchor(row,grid,price) : null;
    const validated=window ? alternative?.forward : view.forward;
    const other=window ? alternative : {node:grid.find(n=>n.k===row.atm)};
    const alternate=other?.node && other.node.k!==view.strike ? center(row,other) : null;
    const stale=!!window && !window.eligible;
    const raw=view.marks[2]?.iv ?? null;
    const stamp=ms(row.ivCapturedAt||row.snapshotId);
    const time=Number.isFinite(stamp) ? new Date(stamp+19800000).toISOString().slice(11,19)+' IST' : '';
    const note=window ? (stale?'Outside close window · ':'')+time : '';
    const i=grid.findIndex(n=>n.k===row.atm);
    const oiCount=i<0 ? null : grid.slice(Math.max(0,i-20),i+21).reduce((count,n)=>
      count+[n.cOi,n.pOi].filter(x=>Number.isFinite(x)&&x>=0).length,0);
    const gridGap=!!(view.gridGap || alternative?.gridGap);
    // Keep the two header quotes independent of the analytical ATM. In
    // particular, never pass the envelope median to pricing or live status.
    const spotNode=!row.eod && !row.catalogueOnly && grid.find(n=>n.k===row.atm);
    const spotMark=center(row,{node:spotNode});
    const spotAtm={strike:spotNode?.k,iv:spotMark?.iv??null,flag:!!spotMark?.flag};
    const option=!stale && !expiredCapture && now<headerDeadline && view.strike && price
      ? anchor(row,grid,price.envelope || price) : null;
    const mark=option?.forward ? center(row,option) : null;
    const optionsAtm=option?.forward ? {strike:option.node.k,iv:mark?.iv??null,flag:!!mark?.flag,
      level:option.level,source:option.source,estimated:!!option.forward.estimated,
      pairs:option.forward.pairs,low:option.forward.low,high:option.forward.high,
      consensus:!!price.envelope} : null;
    const buyer=buyerStrikes(row,grid,now,window);
    const hint=buyer && !optionsAtm ? referenceStrike(row,grid,price) : null;
    const hintMark=hint && center(row,hint);
    const referenceAtm=hint ? {strike:hint.node.k,iv:hintMark?.iv??null,estimated:true,
      rounded:!!hint.rounded,level:hint.level,source:hint.source,pairs:hint.forward.pairs,
      low:(price.envelope||price).low,high:(price.envelope||price).high} : null;
    const validUntil=Math.min(buyer?.until??Infinity,
      expiredCapture ? Infinity : Math.min(deadline,now<headerDeadline ? headerDeadline : Infinity));
    const meta={window,stale,note,raw,oiCount,expiredCapture,validUntil,
      buyer,referenceAtm,spotAtm,optionsAtm,optionsReason:now>=headerDeadline ? 'Stale capture' : option?.forwardReason,
      verifiedForward:stale || validated?.estimated ? null : validated ?? null,
      estimatedForward:!stale && validated?.estimated ? validated : null,
      forwardReason:expiredCapture ? 'Stale capture' : (alternative || view).forwardReason,
      otherStrike:other?.node?.k,
      otherIv:alternate?.iv??null,otherFlag:!!alternate?.flag,centerFlag:!!view.marks[2]?.flag,gridGap,
      aligned:!stale && !expiredCapture && !gridGap && positive(raw) &&
        aligned(row,grid,validated && window ? other?.node?.k : view.strike,validated,now)};
    if (stale) return {...view,...meta,marks:Array(5).fill(null),rr:null,bf:null,pcr:null};
    return {...view,...meta,indicative:!!window || view.indicative,
      pcr:view.strike ? spotPcr(grid,row.atm) : null};
  }

  // Compare listed calendar days to expiry, not estimated settlement hours.
  // Keep the final two DTEs separate and never use an expiry-day close.
  function calendarDte(date,expiry) {
    const valid=d=>typeof d==='string' && /^\d{4}-\d\d-\d\d$/.test(d) &&
      Number.isFinite(Date.parse(d)) && new Date(d).toISOString().slice(0,10)===d;
    return valid(date) && valid(expiry) ? (Date.parse(expiry)-Date.parse(date))/86400000 : NaN;
  }

  function smileRange(days) {
    const width=days<=2 ? 0 : days<=7 ? 1 : days<=21 ? 2 : days<=45 ? 3 : 5;
    return [days<=2 ? days : Math.max(3,days-width),days+width];
  }

  // Each historical shape uses its own paired spot ATM. Count a session
  // once, selecting the nearest maturity before examining its wing values.
  // Never copy a sparse wing from another contract on the same date.
  function comparison(r,symbol,view,history,broker) {
    const at=ms(r.ivCapturedAt||r.snapshotId), atm=view.marks[2]?.iv;
    if (!history || !positive(atm) || view.stale || (view.source && view.source!=='Spot') || r.eod || r.catalogueOnly ||
        !['Weekly','Monthly'].includes(r.kind) || !Number.isFinite(at) || at>Date.now() ||
        day(at)!==r.sessionDate || typeof TradingSessions==='undefined') return null;
    const target=calendarDte(r.sessionDate,r.expiry);
    if (!(target>0)) return null;
    const [lo,hi]=smileRange(target), dates=new Map();
    for (const [key,row] of history) {
      if (row?.broker!==broker || row.symbol!==symbol || row.kind!==r.kind ||
          !(row.day<r.sessionDate) || key!==[symbol,row.expiry,row.day].join('|') ||
          !Array.isArray(row.values) || row.values.length!==5 ||
          !row.values.every(x=>x===null || positive(x)) || !positive(row.values[2])) continue;
      const d=calendarDte(row.day,row.expiry);
      if (!(d>=lo && d<=hi) || !(ms(row.at)<at) ||
          !closeWindow({sessionDate:row.day,ivCapturedAt:row.at})?.eligible) continue;
      const gap=Math.abs(d-target), prev=dates.get(row.day);
      if (!prev || gap<prev.gap || (gap===prev.gap && row.expiry<prev.row.expiry))
        dates.set(row.day,{row,gap});
    }
    const closes=[...dates.keys()].sort().reverse().map(date=>{
      const {row}=dates.get(date);
      return {expiry:row.expiry,metrics:skewMetrics(row.values),quality:closeQuality(row)};
    });
    const counts=[0,0,0,0,0], mean=[null,null,atm,null,null], samples=[];
    const metrics=[null,null,null,null,null];
    // The raw ATM row has its own close history. At each delta the chart
    // and both table statistics share the same most recent paired closes.
    function coverage(rows,indices) {
      const known=rows.filter(x=>x.quality);
      const count=field=>known.filter(x=>indices.some(j=>x.quality[j][field])).length;
      return [count('indicative')+' indicative',count('interpolated')+' interpolated',
        (rows.length-known.length)+' unknown'].join(' / ');
    }
    if (closes.length>=10) metrics[0]=median(closes.slice(0,20).map(x=>x.metrics[0]));
    for (const [delta,p,c,i] of [[25,1,3,1],[10,0,4,3]]) {
      const paired=closes.filter(x=>Number.isFinite(x.metrics[i]) && Number.isFinite(x.metrics[i+1])).slice(0,20);
      counts[p]=counts[c]=paired.length;
      if (paired.length<10) continue;
      const skew=median(paired.map(x=>x.metrics[i])), bf=median(paired.map(x=>x.metrics[i+1]));
      metrics[i]=skew;
      metrics[i+1]=bf;
      // Solve the two definitions for a reference curve at today's spot
      // ATM. These are derived levels, never independent observed wing IVs.
      const put=atm+bf+skew/2, call=atm+bf-skew/2;
      if (positive(put) && positive(call)) { mean[p]=put; mean[c]=call; }
      const contracts=new Set(paired.map(x=>x.expiry)).size;
      samples.push(delta+'Δ '+paired.length+' closes / '+contracts+(contracts===1?' expiry':' expiries')+
        ' · '+coverage(paired,[p,2,c]));
    }
    if (!samples.length) return {broker,counts,best:Math.max(...counts)};
    const centers=closes.slice(0,20);
    samples.unshift('ATM '+centers.length+' closes · '+coverage(centers,[2]));
    const range=lo===hi?String(lo):lo+'–'+hi;
    const sizes=[counts[0],counts[1]].filter(n=>n>=10);
    const low=Math.min(...sizes), high=Math.max(...sizes);
    const shortNote=(low===high?low:low+'–'+high)+' paired closes · '+range+' DTE';
    return {mean,counts,broker,metrics,shortNote,label:broker+' paired median',adjusted:true,
      caption:['Curve from paired skew and BF medians','Spot ATM',range+' calendar DTE',...samples].join(' · ')};
  }

  function typical(r,symbol,view,history,broker) {
    const result=comparison(r,symbol,view,history,broker);
    return result?.adjusted ? result : null;
  }

  // Use one history for the entire curve. A qualifying native median
  // takes precedence even when individual native wings still have gaps.
  function reference(r,symbol,view,history,broker,upstox) {
    const native=comparison(r,symbol,view,history,broker);
    if (native?.mean) return native;
    const other=broker==='Nubra' && upstox ? comparison(r,symbol,view,upstox,'Upstox') : null;
    if (other?.mean) return other;
    // Before either history qualifies, break ties by total wing coverage.
    const total=x=>x.counts.reduce((n,v)=>n+v,0);
    const pending=other && (!native || other.best>native.best ||
      (other.best===native.best && total(other)>total(native))) ? other : native;
    if (!pending) return null;
    if (!history?.size && !upstox?.size) return {caption:'Waiting for reference history'};
    return {...pending,caption:pending.broker+' median pending · '+pending.best+'/10 paired closes at best delta'};
  }

  // One history request per session across all symbols. Keep this map
  // separate from native live quotes, browser caches and recorded closes.
  function upstoxHistory() {
    const rows=new Map();
    let session='', attempts=0, retryAt=0;
    async function load(day,url,redraw) {
      if (!day || typeof window.fetch!=='function') return;
      if (day!==session) { session=day; attempts=0; retryAt=0; }
      if (attempts>=2 || Date.now()<retryAt) return;
      attempts++;
      retryAt=Infinity;
      try {
        const res=await window.fetch(url,{cache:'no-cache',credentials:'omit',referrerPolicy:'no-referrer',
          redirect:'error',signal:AbortSignal.timeout(8000)});
        if (!res.ok) throw Error('Smile history unavailable');
        const data=await res.json();
        if (session!==day) return;
        if (!Array.isArray(data) || !data.length || data.length>260*5*32) throw Error('Invalid history');
        const incoming=new Map();
        for (const row of data) {
          if (row?.broker!=='Upstox') continue;
          const key=[row.symbol,row.expiry,row.day].join('|');
          if (incoming.has(key)) throw Error('Duplicate close');
          incoming.set(key,row);
        }
        if (!incoming.size) throw Error('No Upstox history');
        rows.clear();
        for (const [key,row] of incoming) rows.set(key,row);
      } catch {
        if (session===day) retryAt=Date.now()+60000;
        return;
      }
      redraw();
    }
    return {rows,load};
  }

  // Follow the category scale, including the offset and the width of the y-axis.
  function drawAnchor({ctx,chartArea:area,scales}) {
    if (!area || area.width<1) return;
    const x=scales.x.getPixelForValue(labels.indexOf('ATM'));
    if (!Number.isFinite(x) || x<area.left || x>area.right) return;
    ctx.save();
    ctx.strokeStyle='#839dbc';
    ctx.lineWidth=1.25;
    ctx.setLineDash([5,5]);
    ctx.beginPath();
    ctx.moveTo(x,area.top);
    ctx.lineTo(x,area.bottom);
    ctx.stroke();
    ctx.restore();
  }

  // Put the upper value above the pair and the lower one below it. This
  // also separates identical marks and crossings, including on narrow screens.
  function drawValues(chart) {
    const {ctx,chartArea:area,data}=chart;
    const cell=area.width/labels.length;
    ctx.save();
    ctx.textAlign='center';
    ctx.textBaseline='middle';
    ctx.font='bold '+(cell<65?11:13)+'px Arial, sans-serif';
    ctx.lineJoin='round';
    ctx.lineWidth=4;
    ctx.strokeStyle='#080d16';
    labels.forEach((_,i)=>{
      const points=[];
      data.datasets.forEach((ds,j)=>{
        if (!chart.isDatasetVisible(j) || !positive(ds.data[i])) return;
        const p=chart.getDatasetMeta(j).data[i];
        if (p && !p.skip && Number.isFinite(p.x) && Number.isFinite(p.y))
          points.push({x:p.x,y:p.y,text:fixed(ds.data[i])+'%',color:ds.borderColor});
      });
      // The adjusted reference is anchored to today's ATM. Draw it once.
      if (i===2 && points.length===2 && data.datasets[0].data[i]===data.datasets[1].data[i]) points.pop();
      points.sort((a,b)=>a.y-b.y).forEach((p,j)=>{
        const y=Math.max(area.top+8,Math.min(area.bottom-8,p.y+(j?16:-16)));
        ctx.fillStyle=p.color;
        ctx.strokeText(p.text,p.x,y,cell-2);
        ctx.fillText(p.text,p.x,y,cell-2);
      });
    });
    ctx.restore();
  }

  const minuteMs=60000;
  const positiveCurve=v=>Array.isArray(v) && v.length===5 && positive(v[2]) &&
    v.every(x=>x===null || positive(x));
  const timeLabel=t=>new Date(t+19800000).toISOString().slice(11,19);
  const dayLabel=t=>new Date(t+19800000).toISOString().slice(0,10);
  const minuteOf=t=>Math.floor(t/minuteMs);
  function marketMinutes(date) {
    if (typeof TradingSessions==='undefined' || !TradingSessions.sourced(date)) return null;
    const h=TradingSessions.session(date);
    if (!h) return null;
    const zero=minuteOf(Date.parse(date+'T00:00:00+05:30'));
    const start=zero+h.startMins, end=zero+h.endMins;
    if (!Number.isInteger(start) || !Number.isInteger(end) || end<=start) return null;
    return {start,end,contains:m=>m>=start && m<end &&
      !(m>=zero+h.breakStart && m<zero+h.breakEnd)};
  }
  // Only the validated Upstox reference enters this map. Never merge it
  // into a broker catalog, a close series or the percentile history.
  const indices=['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'];
  function parseMinutes(data,date,now=Date.now()) {
    const hours=marketMinutes(date), rows=new Map(), seen=new Set();
    const check=ok=>{if(!ok)throw Error('Invalid Upstox minute history');};
    check(hours && data?.schema===1 && data.day===date && data.broker==='Upstox' &&
      Object.keys(data).length===4 && Array.isArray(data.blocks) && data.blocks.length<=250);
    for(const block of data.blocks) {
      check(Array.isArray(block) && block.length===3);
      const [symbol,start,items]=block;
      const id=symbol+'|'+start, first=minuteOf(start);
      check(indices.includes(symbol) && Number.isSafeInteger(start) && start%minuteMs===0 &&
        hours.contains(first) && start<=now && !seen.has(id) && Array.isArray(items) && items.length<=18);
      seen.add(id);
      for(const item of items) {
        check(Array.isArray(item) && item.length===5);
        const [expiry,at,strike,interpolated,values]=item;
        const slot=minuteOf(at), key=[symbol,expiry,slot].join('|');
        check(typeof expiry==='string' && /^\d{4}-\d\d-\d\d$/.test(expiry) && expiry>date &&
          calendarDte(date,expiry)>0 && new Date(expiry).toISOString().slice(0,10)===expiry &&
          Number.isSafeInteger(at) && at<=now && hours.contains(slot) && slot>=first && slot<first+2 &&
          Number.isSafeInteger(strike) && strike>0 && strike<=10000000 && typeof interpolated==='boolean' &&
          positiveCurve(values) && values.every(x=>x===null||x<=10000) && !rows.has(key));
        rows.set(key,{symbol,expiry,day:date,at,strike,source:'Spot',interpolated,indicative:true,values});
      }
    }
    return rows;
  }

  let archive={day:'',rows:new Map()};
  async function loadMinutes(date,redraw) {
    if(typeof window==='undefined' || typeof window.fetch!=='function' ||
        !/^\d{4}-\d\d-\d\d$/.test(date) || !marketMinutes(date))return;
    if(archive.day!==date) archive={day:date,rows:new Map(),next:0};
    const state=archive;
    if(Date.now()<state.next)return;
    state.next=Infinity;
    try {
      const url='https://raw.githubusercontent.com/pankagsaini/volatility-lab/skew-minute-data/'+date+'.json';
      const res=await window.fetch(url,{credentials:'omit',cache:'no-cache',redirect:'error',
        referrerPolicy:'no-referrer',signal:AbortSignal.timeout(8000)});
      if(!res.ok)throw Error('Archive unavailable');
      const text=await res.text();
      if(text.length>800000)throw Error('Oversized archive');
      const rows=parseMinutes(JSON.parse(text),date);
      if(state!==archive)return;
      // A lagging CDN response must not remove more recent accepted rows.
      for(const [key,row] of rows)if(!state.rows.has(key))state.rows.set(key,row);
      state.failed=false;
    } catch { state.failed=true; }
    state.next=Date.now()+minuteMs;
    if(state===archive)redraw();
  }


  const skewNames=['ATM IV','25Δ Put skew','25Δ BF','10Δ Put skew','10Δ BF'];
  function skewMetrics(v) {
    const out=[positive(v?.[2])?v[2]:null];
    for (const [p,c] of [[1,3],[0,4]]) {
      const pair=positive(v?.[p]) && positive(v?.[c]);
      out.push(pair?v[p]-v[c]:null,pair && positive(v[2])?(v[p]+v[c])/2-v[2]:null);
    }
    return out;
  }

  // Minute and closing archives both use spot ATM. Keep this comparison
  // independent of a verified forward displayed separately in the header.
  function smileView(row,period,now=Date.now()) {
    const view=display(row,now);
    if (view.stale || view.source==='Spot') return view;
    return {...reading(row,true),stale:false};
  }

  function timeComparison(r,symbol,view,history,period,now=Date.now()) {
    const broker='Upstox';
    const at=ms(r.ivCapturedAt||r.snapshotId), current=view.marks[2]?.iv;
    const missing=caption=>({caption});
    if (view.stale || !positive(current) || r.eod || r.catalogueOnly || !Number.isFinite(at) ||
        at>now || dayLabel(at)!==r.sessionDate || !(calendarDte(r.sessionDate,r.expiry)>0) ||
        r.symbol && r.symbol!==symbol) return missing('Waiting for paired ATM');
    const hours=marketMinutes(r.sessionDate);
    if (!hours) return missing('Session time unavailable');
    // Compare only the same index, expiry and session. The latest available
    // timestamp is a freshness diagnostic, never a replacement for the target.
    const timed=period!=='close';
    let latest=0, tail=0;
    if(timed && archive.day===r.sessionDate){
      for(const row of archive.rows.values()){
        if(row.symbol===symbol && row.expiry===r.expiry){
          // Later metadata can explain retention, never supply a comparison quote.
          tail=Math.max(tail,row.at);
          if(row.at<=at)latest=Math.max(latest,row.at);
        }
      }
    }
    const lag=latest ? minuteOf(at)-minuteOf(latest) : 0;
    const age=lag>6 ? 'History to '+timeLabel(latest).slice(0,5)+' IST ('+lag+'m behind)' : '';
    let mark,label;
    if (period==='close') {
      const prior=TradingSessions.previous(r.sessionDate);
      const row=prior && history?.get([symbol,r.expiry,prior].join('|'));
      if (!prior) return missing('Previous session unavailable');
      if (row?.broker!==broker || row.symbol!==symbol || row.expiry!==r.expiry || row.day!==prior ||
          !positiveCurve(row.values) || !(ms(row.at)<at) ||
          !closeWindow({sessionDate:prior,ivCapturedAt:row.at},now)?.eligible)
        return missing('No '+broker+' close · '+prior+' · same expiry');
      const quality=closeQuality(row);
      mark={values:row.values,at:ms(row.at),source:'Spot',quality,
        indicative:quality?.some(m=>m?.indicative),interpolated:quality?.some(m=>m?.interpolated)};
      label='Previous close';
    } else {
      if (!['open','15','30','60'].includes(period)) return missing('Unknown interval');
      const minute=minuteOf(at), opening=period==='open';
      const target=opening ? hours.start : minute-Number(period);
      label=opening?'Market open':period+'m ago';
      if (target<hours.start || target>=minute) return missing(label+' · insufficient elapsed time');
      if (!hours.contains(target)) return missing(label+' · outside session');
      mark=archive.day===r.sessionDate && archive.rows.get([symbol,r.expiry,target].join('|'));
      if (!mark || mark.at>=at) {
        const when=timeLabel(target*minuteMs).slice(0,5)+' IST';
        const outside=!opening && tail && target<minuteOf(tail)-90;
        const status=archive.next===Infinity?'Loading':archive.failed?'Unavailable':
          outside?'Outside retained window':latest && target>minuteOf(latest)?'Awaiting publication':'No observation';
        return missing(['Upstox',when,status,age].filter(Boolean).join(' · '));
      }
    }
    const values=mark.values, mean=values.map(x=>{
      if (!positive(x)) return null;
      const result=current+(x-values[2]);
      return positive(result)?result:null;
    });
    const missingWings=['10Δ P','25Δ P','ATM','25Δ C','10Δ C'].filter((_,i)=>!positive(values[i]));
    const markInfo=[dayLabel(mark.at),timeLabel(mark.at)+' IST',
      mark.source+' ATM'+(mark.strike?' '+mark.strike.toLocaleString('en-IN'):'')];
    const flags=[mark.interpolated && 'Interpolated',mark.indicative && 'Indicative',
      period==='close' && !mark.quality && 'Quality unknown',
      missingWings.length && 'Missing '+missingWings.join(', '),age].filter(Boolean);
    const caption=[broker,...markInfo,'ATM-adjusted',...flags].join(' · ');
    const quoteNote=['Ref',...markInfo,...flags].join(' · ');
    return {label:broker+' · '+label,mean,raw:values,quality:mark.quality,metrics:skewMetrics(values),caption,quoteNote,adjusted:true,at:mark.at};
  }

  function showChanges(view,result,isMedian,actualBroker='Upstox') {
    const host=document.getElementById('skewRows');
    if (!host) return;
    const actual=skewMetrics(view?.marks.map(m=>m?.iv??null));
    const ref=result?.metrics || [];
    const fmt=(n,unit,sign=false)=>!Number.isFinite(n)?'—':
      (sign && n>=.005?'+':'')+fixed(n)+unit;
    document.getElementById('skewColumn').textContent=isMedian?'Historical median':result?.label?.split(' · ').pop() || 'Reference';
    document.getElementById('skewNote').textContent=[
      !isMedian && actualBroker==='Nubra' && 'Nubra − Upstox',
      !isMedian && (view?.source==='Future'||view?.source==='Parity') && 'Forward vs spot ATM',
      isMedian ? 'Raw spot ATM IV · Paired skew and BF medians' : 'Raw IV',
      'Put skew = put − call', 'BF = average wing IV − ATM IV'
    ].filter(Boolean).join(' · ');
    host.innerHTML=skewNames.map((name,i)=>{
      const a=actual[i], b=ref[i], unit=i?'':'%';
      const d=Number.isFinite(a)&&Number.isFinite(b)?a-b:null;
      return '<tr><th scope="row">'+name+'</th><td>'+fmt(a,unit,!!i)+'</td><td>'+
        fmt(b,unit,!!i)+'</td><td class="'+(d>=.005?'sk-up':d<=-.005?'sk-down':'')+'">'+fmt(d,'',true)+'</td></tr>';
    }).join('');
  }

  function plot(r,symbol,view,opts,history,broker,upstox,period='median') {
    const result=period==='median' ? reference(r,symbol,view,history,broker,upstox) :
      timeComparison(r,symbol,view,broker==='Upstox'?history:upstox,period);
    const baseline=result?.mean ? result : null;
    const blue='#65d9ff', gold='#ffbf59';
    const datasets=[{label:period==='median'?'Current IV':broker+' IV',data:view.marks.map(m=>m?.iv??null),borderColor:blue,
      pointBackgroundColor:view.marks.map(m=>m?.flag?'#0c1322':blue),
      pointBorderColor:blue,pointBorderWidth:2,pointRadius:4,order:0,
      borderWidth:2.5,spanGaps:false,cubicInterpolationMode:'monotone',hidePointValues:true}];
    if (baseline) datasets.push({label:period==='median'?'Typical shape':baseline.label,data:baseline.mean,
      borderColor:gold,pointBackgroundColor:gold,pointStyle:'rectRot',pointRadius:4,order:1,
      borderDash:[6,4],borderWidth:2,spanGaps:false,cubicInterpolationMode:'monotone',hidePointValues:true});
    opts.plugins.legend.display=true;
    opts.plugins.legend.align='center';
    opts.plugins.legend.labels={...opts.plugins.legend.labels,usePointStyle:true,pointStyleWidth:12,
      generateLabels(chart) {
        return Chart.defaults.plugins.legend.labels.generateLabels(chart).map(item=>
          item.datasetIndex===1 && baseline?.adjusted ? {...item,text:item.text+' · ATM-adjusted'} : item);
      }};
    opts.interaction={mode:'index',intersect:false};
    opts.scales.x.offset=true;
    Object.assign(opts.scales.x.ticks,{autoSkip:false,maxTicksLimit:5,maxRotation:0,minRotation:0,
      callback:function(v){return this.chart.width<460 ? ['10Δ P','25Δ P','ATM','25Δ C','10Δ C'][v] : labels[v];}});
    if (opts.scales.y) opts.scales.y.grace='25%';
    opts.plugins.tooltip.callbacks.afterLabel=it=>{
      const m=view.marks[it.dataIndex];
      if (it.datasetIndex) {
        if (baseline.raw) {
          const n=baseline.raw[it.dataIndex];
          const q=baseline.quality?.[it.dataIndex];
          return [timeLabel(baseline.at)+' IST',baseline.adjusted && positive(n) && 'raw '+fixed(n)+'%',
            q?.interpolated && 'Interpolated',q?.indicative && 'Indicative',
            period==='close' && !q && positive(n) && 'Quality unknown'].filter(Boolean).join(' · ');
        }
        return it.dataIndex===2 ? 'Current ATM anchor' :
          'Derived from '+baseline.counts[it.dataIndex]+' paired closes';
      }
      return [m?.interpolated?'Interpolated':null,m?.flag?'Indicative':null].filter(Boolean).join(' · ');
    };
    const count=view.marks.filter(Boolean).length;
    const coverage=count && count<5 && !view.stale ?
      [count+'/5 actual',...(view.missing||[]),!view.marks[2] && 'Reference needs paired ATM'].filter(Boolean).join(' · ') : '';
    const caption=[coverage,result?.caption].filter(Boolean).join(' · ');
    const progress=result?.counts && [0,1,3,4].some(i=>result.counts[i]<10) ? result.counts : null;
    const referenceNote=result?.quoteNote || result?.caption || '';
    return {data:{labels,datasets},opts,baseline,caption,coverage,referenceNote,progress};
  }
  function forwardMark(r) {
    const grid=strikeGrid(r);
    if (!grid.length) return null;
    const f=forward(r,grid);
    if (f.reason) return null;
    // A quoted future still has a price across a grid gap. Only publish
    // an estimated parity price when the strike itself is unambiguous.
    return f.estimated ? anchor(r,grid,f).forward : f;
  }
  function directional(row,now) {
    return buyerStrikes(row,strikeGrid(row),now,null);
  }
  return {directional,pricingStamp,fixed,reading,labels,typical,plot,upstoxHistory,drawValues,drawAnchor,forwardMark,validPair,display,closeWindow,
    parseMinutes,loadMinutes,skewMetrics,timeComparison,showChanges,smileView,validEvent,legQuality,closeQuality};
})();
