/* Quote-only display. Do not modify the captured ATM row or its historical statistics. */
const DeskSurface = (() => {
  const positive = x => Number.isFinite(x) && x > 0;
  const labels = ['10Δ put','25Δ put','ATM','25Δ call','10Δ call'];
  const samples = new Map();
  const ms = t => /^\d{10,13}$/.test(String(t)) ?
    Number(t)*(String(t).length === 10 ? 1000 : 1) : typeof t === 'number' ? t : Date.parse(t);
  const same = (times, ref, lag) => Number.isFinite(ref) &&
    times.every(t=> Number.isFinite(t) && t <= ref && ref-t <= lag) &&
    Math.max(...times) - Math.min(...times) <= lag;
  const day = t => new Date(t + 19800000).toISOString().slice(0,10);
  const median = a => {
    const ordered = a.slice().sort((a,b)=>a-b), i = ordered.length >> 1;
    return ordered.length%2 ? ordered[i] : (ordered[i-1]+ordered[i])/2;
  };
  function book(node,p,lot,width) {
    const bid=node?.[p+'Bid'], ask=node?.[p+'Ask'];
    return Number.isInteger(lot) && lot>0 && positive(bid) && positive(ask) && ask>bid &&
      200*(ask-bid)/(ask+bid)<width && [p+'BidQty',p+'AskQty'].every(k=>positive(node[k]) && node[k]>=lot);
  }

  // Use the expiry-matched book for monthly contracts. For weekly parity,
  // discount at the validated rate and intersect executable bid/ask bounds.
  function forward(r,grid) {
    const stamp=ms(r.snapshotId), spot=ms(r.spotQuoteAt), lag=r.streamQuality?3000:5000;
    if (r.eod || r.closeLabel || r.catalogueOnly || !positive(r.spot) || !same([spot],stamp,lag) ||
        day(stamp)!==r.sessionDate || !(r.expiry>r.sessionDate || (r.expiry===r.sessionDate && positive(r.tCal)))) return null;
    const f=r.futureBook;
    if (r.kind==='Monthly') {
      if (!f?.key || f.expiry!==r.expiry || !same([spot,ms(f.fQuoteAt)],stamp,lag) ||
          !book(f,'f',f.lotSize??r.lotSize,.1) || (r.streamQuality&&!r.streamQuality.usableFuture)) return null;
      return {value:(f.fBid+f.fAsk)/2,low:f.fBid,high:f.fAsk,source:'Future'};
    }
    if (!positive(r.tCal) || !Number.isFinite(r.rate) || r.kind!=='Weekly') return null;
    const factor=Math.exp(r.rate*r.tCal);
    const pairs=[];
    for (const n of grid.slice().sort((a,b)=>Math.abs(a.k-r.spot)-Math.abs(b.k-r.spot)).slice(0,7)) {
      if (!n.cKey || !n.pKey || n.cKey===n.pKey ||
          !same([spot,ms(n.cQuoteAt),ms(n.pQuoteAt)],stamp,lag) ||
          !book(n,'c',r.lotSize,3) || !book(n,'p',r.lotSize,3)) continue;
      const low=n.k+factor*(n.cBid-n.pAsk), high=n.k+factor*(n.cAsk-n.pBid);
      if (positive(low) && positive(high)) pairs.push({low,high,mid:(low+high)/2});
    }
    if (!pairs.length) return null;
    const value=median(pairs.map(x=>x.mid)), low=Math.max(...pairs.map(x=>x.low)),
      high=Math.min(...pairs.map(x=>x.high));
    if (low>high) return null;
    return {value:Math.max(low,Math.min(high,value)), low,high,source:'Parity',pairs:pairs.length};
  }

  function anchor(r,grid) {
    const f=forward(r,grid);
    // Only identify a unique nearest listed strike when the entire
    // admissible forward interval resolves to the same strike.
    if (f && f.low>=grid[0].k && f.high<=grid.at(-1).k) {
      const i=grid.findIndex((n,j)=>(!j || f.low>(grid[j-1].k+n.k)/2) &&
        (j===grid.length-1 || f.high<(n.k+grid[j+1].k)/2));
      if (i>=0) return {node:grid[i],level:f.value,source:f.source,forward:f};
    }
    return {node:grid.find(n=>n.k===r.atm),level:r.spot,source:'Spot',forward:null};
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
    return {iv:(a+b)/2,strike:n.k,flag:!!(n.cSmileIssue || n.pSmileIssue || n.cWide || n.pWide)};
  }

  function wing(row,grid,level,p,target) {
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
      const w=(a.delta-target)/(a.delta-b.delta);
      choices.push({iv:a.iv+(b.iv-a.iv)*w,delta:target,interpolated:true,flag:a.flag||b.flag});
    }
    return choices.length===1 ? choices[0] : null;
  }

  function reading(row,spotOnly=false) {
    const grid=(row.chain||[]).slice().sort((a,b)=>a.k-b.k);
    const invalid={source:'Spot',marks:Array(5).fill(null),forward:null,rr:null,bf:null,strike:null};
    if (row.eod || row.catalogueOnly || !grid.length || grid.some((n,i)=>!positive(n.k) || i && n.k===grid[i-1].k)) return invalid;
    const a=spotOnly ? {node:grid.find(n=>n.k===row.atm),level:row.spot,source:'Spot',forward:null} : anchor(row,grid);
    const atm=center(row,a);
    const marks=[wing(row,grid,a.level,'p',-.10),wing(row,grid,a.level,'p',-.25),atm,
                 wing(row,grid,a.level,'c',.25),wing(row,grid,a.level,'c',.10)];
    const put=marks[1],call=marks[3], pair=put && call;
    const rr=pair ? put.iv-call.iv : null, bf=pair && atm ? (put.iv+call.iv)/2-atm.iv : null;
    return {marks,strike:a.node?.k,source:a.source,forward:a.forward,rr,bf,
      indicative:!!(put?.flag || call?.flag || (bf!==null && atm?.flag)),interpolated:!!(put?.interpolated || call?.interpolated)};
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

  function display(row,now=Date.now()) {
    const window=closeWindow(row,now);
    const view=reading(row,!!window);
    const grid=(row.chain||[]).slice().sort((a,b)=>a.k-b.k);
    const alternative=window && view.strike ? anchor(row,grid) : null;
    const forward=window ? alternative?.forward : view.forward;
    const other=window ? alternative : {node:grid.find(n=>n.k===row.atm)};
    const otherIv=other?.node && other.node.k!==view.strike ? center(row,other)?.iv : null;
    const stale=!!window && !window.eligible;
    const raw=view.marks[2]?.iv ?? null;
    const stamp=ms(row.ivCapturedAt||row.snapshotId);
    const time=Number.isFinite(stamp) ? new Date(stamp+19800000).toISOString().slice(11,19)+' IST' : '';
    const note=window ? (stale?'Outside close window · ':'')+time : '';
    const i=grid.findIndex(n=>n.k===row.atm);
    const oiCount=i<0 ? null : grid.slice(Math.max(0,i-20),i+21).reduce((count,n)=>
      count+[n.cOi,n.pOi].filter(x=>Number.isFinite(x)&&x>=0).length,0);
    const meta={window,stale,note,raw,oiCount,verifiedForward:forward,otherStrike:other?.node?.k,otherIv};
    if (stale) return {...view,...meta,marks:Array(5).fill(null),rr:null,bf:null,pcr:null};
    return {...view,...meta,indicative:!!window || view.indicative,
      pcr:view.strike ? spotPcr(grid,row.atm) : null};
  }

  // In memory only. One last observed frame per completed minute, same
  // instrument, expiry, source and ATM basis. Redraws do not add samples.
  function reference(r,symbol,view) {
    const at=ms(r.ivCapturedAt||r.snapshotId);
    if (view.window || !Number.isFinite(at) || at>Date.now() || r.eod || r.catalogueOnly || !r.expiry || !symbol) return null;
    const minute=Math.floor(at/60000);
    const key=[symbol,r.expiry,r.streamQuality||r.closeLabel?'stream':'snapshot',view.source,day(at)].join('|');
    const history=samples.get(key)||new Map();
    const values=view.marks.map(m=>m?.iv??null);
    if (!history.has(minute) || history.get(minute).at<at) history.set(minute,{at,values});
    for (const t of history.keys()) if (t<minute-10) history.delete(t);
    samples.set(key,history);
    if (samples.size>60) samples.delete(samples.keys().next().value);
    const past=[...history].filter(([t,s])=>t<minute && t>=minute-10 && s.values.some(positive)).map(([,row])=>row.values);
    if (!past.length) return null;
    const counts=[];
    const mean=labels.map((_,i)=>{
      const valid=past.map(a=>a[i]).filter(positive);
      counts.push(valid.length);
      return valid.length ? valid.reduce((x,y)=>x+y,0)/valid.length : null;
    });
    return mean.some(positive)?{mean,counts,minutes:past.length}:null;
  }

  // One dated close for the selected contract. Never stitch missing wings
  // from different sessions, contracts, brokers or the live sample.
  function previousClose(r,symbol,view,history,broker) {
    const at=ms(r.ivCapturedAt||r.snapshotId);
    if (!history || !Number.isFinite(at) || at>Date.now() || day(at)!==r.sessionDate ||
        view.stale || r.eod || r.catalogueOnly || !view.marks.some(m=>positive(m?.iv)) ||
        typeof TradingSessions==='undefined') return null;
    let date=r.sessionDate;
    for (let age=1;age<=2;age++) {
      date=TradingSessions.previous(date);
      if (!date || date>=r.sessionDate) return null;
      const row=history.get([symbol,r.expiry,date].join('|'));
      if (!row || row.broker!==broker || !Array.isArray(row.values) || row.values.length!==5 ||
          !row.values.every(v=>v===null || positive(v)) || !row.values.some(positive)) continue;
      const stamp=ms(row.at);
      if (!(stamp<at) || !closeWindow({sessionDate:date,ivCapturedAt:stamp})?.eligible) continue;
      const dateLabel=new Date(stamp).toLocaleDateString('en-GB',{day:'numeric',month:'short',timeZone:'Asia/Kolkata'});
      return {mean:row.values.slice(),label:'Reference · '+dateLabel,caption:broker+' · '+date+' close · Spot ATM',dated:true};
    }
    return null;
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
          points.push({x:p.x,y:p.y,text:ds.data[i].toFixed(2)+'%',color:ds.borderColor});
      });
      points.sort((a,b)=>a.y-b.y).forEach((p,j)=>{
        const y=Math.max(area.top+8,Math.min(area.bottom-8,p.y+(j?16:-16)));
        ctx.fillStyle=p.color;
        ctx.strokeText(p.text,p.x,y,cell-2);
        ctx.fillText(p.text,p.x,y,cell-2);
      });
    });
    ctx.restore();
  }

  function plot(r,symbol,view,opts,history,broker) {
    const recent=reference(r,symbol,view);
    const baseline=view.marks.some(m=>positive(m?.iv)) ?
      previousClose(r,symbol,view,history,broker) || recent : null;
    const blue='#65d9ff', gold='#ffbf59';
    const datasets=[{label:'Actual IV',data:view.marks.map(m=>m?.iv??null),borderColor:blue,
      pointBackgroundColor:view.marks.map(m=>m?.flag?'#0c1322':blue),
      pointBorderColor:blue,pointBorderWidth:2,pointRadius:4,order:0,
      borderWidth:2.5,spanGaps:false,cubicInterpolationMode:'monotone',hidePointValues:true}];
    if (baseline) datasets.push({label:baseline.label||'Reference · 10m avg',data:baseline.mean,
      borderColor:gold,pointBackgroundColor:gold,pointStyle:'rectRot',pointRadius:4,order:1,
      borderDash:[6,4],borderWidth:2,spanGaps:false,cubicInterpolationMode:'monotone',hidePointValues:true});
    opts.plugins.legend.display=true;
    opts.plugins.legend.align='center';
    opts.plugins.legend.labels={...opts.plugins.legend.labels,usePointStyle:true,pointStyleWidth:12};
    opts.interaction={mode:'index',intersect:false};
    opts.scales.x.offset=true;
    Object.assign(opts.scales.x.ticks,{autoSkip:false,maxTicksLimit:5,maxRotation:0,minRotation:0,
      callback:function(v){return this.chart.width<460 ? ['10Δ P','25Δ P','ATM','25Δ C','10Δ C'][v] : labels[v];}});
    if (opts.scales.y) opts.scales.y.grace='25%';
    opts.plugins.tooltip.callbacks.afterLabel=it=>{
      const m=view.marks[it.dataIndex];
      if (it.datasetIndex) return baseline.caption || baseline.counts[it.dataIndex]+' prior minute(s)';
      return [m?.interpolated?'Interpolated':null,m?.flag?'Indicative':null].filter(Boolean).join(' · ');
    };
    return {data:{labels,datasets},opts,baseline};
  }
  const forwardMark = r => forward(r,r.chain || []);
  return {reading,labels,reference,plot,previousClose,drawValues,forwardMark,display,closeWindow};
})();
