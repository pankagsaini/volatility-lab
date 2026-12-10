// Intraday, one unit of each leg. Marks are completed bars from the same expiry series.
const RollingReplay = (() => {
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
    if (c.loss!==null && (!positive(c.loss) || !Number.isInteger(c.width) || c.width<1 || c.width+c.distance>10))
      throw Error('Enter a positive loss trigger and keep both wings within 10 steps of the opening ATM.');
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
    const checks=[[hv,c.hvMin,c.hvMax],[spread,c.spreadMin,c.spreadMax]];
    if (checks.some(([v,lo,hi])=>v!==null && ((lo!==null && v<lo)||(hi!==null && v>hi))))
      return {...why('Filtered','Outside entry bounds'),iv,spread};
    if (checks.some(([v,lo,hi])=>v===null && (lo!==null || hi!==null)))
      return {...why('Incomplete','Missing prior HV30 or signal-minute ATM IV'),iv,spread};
    const legs=[];
    function openPair(t,sign,offset) {
      const pair=['PE','CE'].map((side,i)=>{
        const strike=atm+(i?1:-1)*offset*step, price=quote(bars.get(t),strike,side)?.close;
        return {side,strike,sign,at:fmt(t),entry:price};
      });
      if (pair.some(l=>!positive(l.entry) || (sign<0 && l.entry<=c.slip))) return false;
      legs.push(...pair);
      return true;
    }
    if (!openPair(start+1,-1,c.distance)) return why('Incomplete','Missing original short-leg fill at '+fmt(start+1));
    const credit=legs[0].entry+legs[1].entry;
    const entrySpot=bars.get(start+1)?.spot;
    const risk={shortCallPerUnit:positive(entrySpot)?entrySpot:null,shortPutPerUnit:positive(entrySpot)?entrySpot:null};
    let trigger=null, hedgeEvidence=null;
    const unresolved=reason=>({...why('Unresolved',reason),iv,spread,legs,risk,trigger,hedgeEvidence});
    if (c.loss!==null) {
      for (let t=start+2;t<end;t++) {
        const prices=legs.map(l=>quote(bars.get(t),l.strike,l.side)?.close);
        if (!prices.every(positive)) return unresolved('Cannot evaluate the loss trigger at '+fmt(t));
        if ((prices[0]+prices[1]-credit)*100+1e-9<credit*c.loss) continue;
        trigger=fmt(t);
        hedgeEvidence={thresholdLoss:round(credit*c.loss/100),observedLoss:round(prices[0]+prices[1]-credit),nextClose:null};
        for (let later=t+1;later<=end;later++) {
          const pair=legs.map(l=>quote(bars.get(later),l.strike,l.side)?.close);
          if (!pair.every(positive)) continue;
          hedgeEvidence.nextClose={at:fmt(later),loss:round(pair[0]+pair[1]-credit)};
          break;
        }
        // A scheduled exit takes precedence over an adjustment due on the same bar.
        if (t+1<end && !openPair(t+1,1,c.distance+c.width))
          return {...unresolved('Missing protective wing fill at '+fmt(t+1)),trigger};
        break;
      }
    }
    let gross=0,slippage=0;
    for (const leg of legs) {
      leg.exit=quote(bars.get(end),leg.strike,leg.side)?.close;
      if (!positive(leg.exit)) return {...unresolved('Missing '+leg.strike+leg.side+' at '+fmt(end)),trigger};
      gross+=leg.sign*(leg.exit-leg.entry);
      slippage+=c.slip+(leg.sign>0?Math.min(leg.exit,c.slip):c.slip);
    }
    return {day,status:'Closed',atm,iv,hv,spread,credit:round(credit),trigger,legs,risk,hedgeEvidence,
      gross:round(gross),slippage:round(slippage),net:round(gross-slippage),exit:fmt(end)};
  }
  return {steps,minute,fmt,positive,validate,hv30,trade};
})();
