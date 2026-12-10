/* Compare two observed books for one contract. Premium contributions are points per unit. */
const OptionMove = (() => {
  const yearMs = 365*86400000;
  const clock = value => new Date(value).toLocaleTimeString('en-GB',{timeZone:'Asia/Kolkata',hour12:false});
  function earlier(current, previous) {
    if (!previous || current.symbol!==previous.symbol || current.expiry!==previous.expiry ||
        current.sessionDate!==previous.sessionDate || current.lotSize!==previous.lotSize) return null;
    const currentAt = Date.parse(current.snapshotId), previousAt = Date.parse(previous.snapshotId);
    const gap = currentAt-previousAt;
    if (gap===0) return previous.movePrior || null;
    if (!(gap>0) || Math.floor(currentAt/60000)-Math.floor(previousAt/60000)>15) return null;
    const {symbol,expiry,snapshotId,chain,catalogueDay,sessionDate,lotSize,futureBook,greeksAt,exchangeWindow}=previous;
    return {symbol,expiry,snapshotId,chain,catalogueDay,sessionDate,lotSize,futureBook,greeksAt,exchangeWindow};
  }
  function observation(row, strike, side) {
    const node=row.chain?.find(n=>n.k===strike), future=row.futureBook, lot=row.lotSize;
    if (!node || !future || future.expiry!==row.expiry || row.catalogueDay!==row.sessionDate ||
        !Number.isInteger(lot) || lot<1) return null;
    const at=ForwardBands.liveTimestamp(row.snapshotId);
    if (ForwardBands.bookIssue(node,side,at,lot) || ForwardBands.bookIssue(future,'f',at,lot)) return null;
    const [book,forward,greeks]=[node[side+'QuoteAt'],future.fQuoteAt,row.greeksAt].map(ForwardBands.liveTimestamp);
    const key=node[side+'Key'], iv=node[side==='c'?'uCallIv':'uPutIv'];
    const exchange=row.symbol==='SENSEX'?'BSE_FO|':'NSE_FO|';
    if (typeof key!=='string' || !key.startsWith(exchange) || typeof future.key!=='string' ||
        !future.key.startsWith(exchange) || key===future.key || !Number.isFinite(iv) || iv<=0 ||
        ![book,forward,greeks].every(t=>t<=at && at-t<=60000) ||
        Math.max(book,forward,greeks)-Math.min(book,forward,greeks)>5000) return null;
    return {key,futureKey:future.key,at:book,iv,mid:(node[side+'Ask']+node[side+'Bid'])/2,
      forward:(future.fAsk+future.fBid)/2};
  }
  function compare(row, strike, side, receipts, pricer) {
    if (!row?.movePrior) return {reason:'Waiting for two captures of this expiry within 15 clock minutes.'};
    const previous=row.movePrior;
    if (side!=='c' && side!=='p') return {reason:'Choose a call or put.'};
    const start=observation(previous,strike,side), end=observation(row,strike,side);
    if (!start || !end || start.key!==end.key || start.futureKey!==end.futureKey || !(end.at>start.at))
      return {reason:'This comparison needs two fresh one-lot option and matching futures books, with recorded IV within five seconds.'};
    const expiry=TradingSessions.expirySession(row.expiry,row.symbol,row.exchangeWindow)?.end;
    const rate=receipts.filter(r=>ForwardBands.rateAtCapture(r,start.at)!==null)
      .sort((a,b)=>Date.parse(b.checked_at)-Date.parse(a.checked_at))[0]?.model_rate;
    if (!(expiry>end.at) || !Number.isFinite(rate)) return {reason:'Waiting for a verified expiry time and RBI rate available at the first quote.'};
    const model=p=>pricer(p.forward,strike,(expiry-p.at)/yearMs,rate,p.iv/100,side==='c');
    const a=model(start), b=model(end), df=end.forward-start.forward;
    const actual=end.mid-start.mid, delta=a.delta*df, gamma=.5*a.gamma*df*df, vega=a.vega*(end.iv-start.iv);
    const theta=a.thetaDaily*(end.at-start.at)/86400000, residual=actual-delta-gamma-vega-theta;
    const exact=b.price-a.price;
    if (![actual,delta,gamma,vega,theta,residual,exact].every(Number.isFinite)) return {reason:'The model could not price both observations.'};
    return {start,end,actual,delta,gamma,vega,theta,residual,exact};
  }
  function render(doc,row,receipts,pricer) {
    const panel=doc.getElementById('optionMovePanel');
    if (!panel || !panel.open) return;
    const strike=doc.getElementById('moveStrike'), side=doc.getElementById('moveSide');
    const values=(row?.chain || []).map(n=>String(n.k));
    const identity=[row?.symbol,row?.expiry,values.join(',')].join('/');
    if (strike.dataset.scope!==identity) {
      const saved=strike.dataset.expiry===row?.expiry && strike.dataset.symbol===row?.symbol ? strike.value : '';
      strike.replaceChildren(...values.map(value=>new Option(value,value)));
      strike.value=values.includes(saved)?saved:String(row?.atm);
      strike.dataset.scope=identity; strike.dataset.expiry=row?.expiry || ''; strike.dataset.symbol=row?.symbol || '';
    }
    const result=compare(row,Number(strike.value),side.value,receipts,pricer);
    const body=doc.getElementById('moveRows'), status=doc.getElementById('moveStatus');
    body.replaceChildren();
    doc.getElementById('moveTable').hidden=!!result.reason;
    if (result.reason) {status.textContent=result.reason;return;}
    const fmt=n=>(n>0?'+':'')+n.toFixed(2);
    const {start,end}=result;
    status.textContent=row.symbol+' '+row.expiry+' · '+strike.value+' '+(side.value==='c'?'call':'put')+
      ' · '+row.sessionDate+' · '+clock(start.at)+'–'+clock(end.at)+' IST. Midpoint '+start.mid.toFixed(2)+' → '+end.mid.toFixed(2)+
      ' ('+fmt(result.actual)+' points). Future '+start.forward.toFixed(2)+' → '+end.forward.toFixed(2)+
      '. IV '+start.iv.toFixed(2)+'% → '+end.iv.toFixed(2)+'%.';
    for(const [label,value] of [['Future move · delta',result.delta],['Curvature · gamma',result.gamma],['IV move · vega',result.vega],
      ['Elapsed time · theta',result.theta],['Unexplained difference',result.residual],['Full model repricing (cross-check)',result.exact]]) {
      const tr=body.insertRow(); tr.insertCell().textContent=label; tr.insertCell().textContent=fmt(value);
    }
  }
  return {earlier,compare,render};
})();
