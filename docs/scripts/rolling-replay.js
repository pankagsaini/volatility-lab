// Intraday, one unit of each leg. Marks are completed bars from the same expiry series.
const RollingReplay = (() => {
  // Bump for any change to execution, filter, or aggregate calculations.
  const version = 'fixed-pair-3';
  const steps = {NIFTY:50, BANKNIFTY:100, SENSEX:100, FINNIFTY:50, MIDCPNIFTY:25};
  const minute = value => {
    if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value)) throw Error('Choose a valid time.');
    return +value.slice(0,2)*60 + +value.slice(3);
  };
  const fmt = t => [Math.floor(t/60),t%60].map(n=>String(n).padStart(2,'0')).join(':');
  const round = n => Math.round(n*10000)/10000;
  const positive = n => Number.isFinite(n) && n>0;
  function validate(c) {
    if (!Object.hasOwn(steps,c.symbol) || !['MONTH','WEEK'].includes(c.cycle) ||
        (c.cycle==='WEEK' && !['NIFTY','SENSEX'].includes(c.symbol))) throw Error('Choose an available expiry series.');
    if (!Number.isInteger(c.distance) || c.distance<0 || c.distance>10) throw Error('Short strikes must be 0–10 steps from ATM.');
    if (c.loss!=null) throw Error('Automatic adjustments are no longer supported. Reload the backtest.');
    if (!Number.isFinite(c.slip) || c.slip<0) throw Error('Slippage must be zero or positive.');
    for (const [lo,hi] of [[c.hvMin,c.hvMax],[c.spreadMin,c.spreadMax]]) {
      if ([lo,hi].some(n=>n!==null && !Number.isFinite(n)) || (lo!==null && hi!==null && lo>hi)) throw Error('Check the volatility bounds.');
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(c.from) || !/^\d{4}-\d{2}-\d{2}$/.test(c.to) || c.from>c.to ||
        minute(c.start)+1>=minute(c.exit)) throw Error('Choose a date range and leave a minute after the entry fill before exit.');
  }
  function hv30(day, closes, calendar) {
    const values=[];
    for (let i=0;i<31;i++) {
      day=calendar.previous(day);
      if (!day || !positive(closes.get(day))) return null;
      values.push(closes.get(day));
    }
    const returns=values.slice(1).map((v,i)=>Math.log(values[i]/v));
    const mean=returns.reduce((a,b)=>a+b,0)/30;
    return 100*Math.sqrt(245*returns.reduce((a,b)=>a+(b-mean)**2,0)/29);
  }
  function entryStatus(hv,spread,c) {
    const checks=[[hv,c.hvMin,c.hvMax],[spread,c.spreadMin,c.spreadMax]];
    if (checks.some(([v,lo,hi])=>Number.isFinite(v) && ((lo!==null && v<lo)||(hi!==null && v>hi))))
      return {status:'Filtered',reason:'Outside entry bounds'};
    if (checks.some(([v,lo,hi])=>!Number.isFinite(v) && (lo!==null || hi!==null)))
      return {status:'Incomplete',reason:'Missing prior HV30 or signal-minute ATM IV'};
    return null;
  }
  function trade(day, bars, hv, c) {
    const start=minute(c.start), end=minute(c.exit), step=steps[c.symbol];
    const why=(status,reason)=>({day,status,reason,hv});
    const signal=bars.get(start);
    if (!signal || !positive(signal.spot)) return why('Incomplete','Missing underlying at signal time');
    const atm=Math.floor(signal.spot/step+0.5)*step;
    const quote=(bar,strike,side)=>bar?.quotes.get(strike+side);
    const atmCall=quote(signal,atm,'CE')?.iv, atmPut=quote(signal,atm,'PE')?.iv;
    const iv=positive(atmCall)&&positive(atmPut)?(atmCall+atmPut)/2:null;
    const spread=iv!==null && hv!==null ? iv-hv : null;
    const excluded=entryStatus(hv,spread,c);
    if (excluded) return {day,hv,iv,spread,...excluded};
    const legs=['PE','CE'].map((side,i)=>{
      const strike=atm+(i?1:-1)*c.distance*step;
      return {side,strike,sign:-1,at:fmt(start+1),entry:quote(bars.get(start+1),strike,side)?.close};
    });
    if (legs.some(l=>!positive(l.entry) || l.entry<=c.slip))
      return {...why('Incomplete','Missing original short-leg fill at '+fmt(start+1)),iv,spread};
    const credit=legs[0].entry+legs[1].entry;
    const entrySpot=bars.get(start+1)?.spot;
    const risk={shortCallPerUnit:positive(entrySpot)?entrySpot:null,shortPutPerUnit:positive(entrySpot)?entrySpot:null};
    const exitBar=bars.get(end);
    for (const leg of legs) {
      const price=quote(exitBar,leg.strike,leg.side)?.close;
      if (positive(price)) leg.exit=price;
    }
    const missing=legs.filter(leg=>!positive(leg.exit)).map(leg=>leg.strike+leg.side);
    if (missing.length) return {...why('Unresolved','Missing '+missing.join(' and ')+' at '+fmt(end)),iv,spread,legs,risk,
      atm,credit:round(credit)};
    const gross=legs.reduce((sum,leg)=>sum+(leg.entry-leg.exit),0);
    const slippage=4*c.slip;
    return {day,status:'Closed',atm,iv,hv,spread,credit:round(credit),legs,risk,
      gross:round(gross),slippage:round(slippage),net:round(gross-slippage),exit:fmt(end)};
  }
  return {version,steps,minute,fmt,positive,validate,hv30,entryStatus,trade};
})();
