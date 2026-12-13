/* Chronological replay of recorded marks. No inferred intrabar fills or IV. */
(function(root) {
  'use strict';
  const finite = x => typeof x === 'number' && Number.isFinite(x);
  const round = x => Math.round(x * 100) / 100;
  const minute = at => Number(at.slice(11,13))*60 + Number(at.slice(14,16)) + Number(at.slice(17,-6))/60;
  const clock = v => /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(v || '') ? Number(v.slice(0,2))*60+Number(v.slice(3,5)) : NaN;
  const structures = Object.freeze(['S1','S2']);
  function validate(c) {
    if (c.equity != null && !(finite(c.equity) && c.equity > 0)) throw new Error('Enter a positive reference equity or leave it blank.');
    if (!['verified','marks'].includes(c.priceMode ?? 'verified')) throw new Error('Choose a recorded price mode.');
    if (c.structure === 'CUSTOM') {
      if (!Array.isArray(c.legs) || !c.legs.length) throw new Error('Add an option to build your trade.');
      const contracts=new Set();
      for (const leg of c.legs) {
        if (!Array.isArray(leg) || leg.length<4 || leg.length>6) throw new Error('Check each option.');
        const [side,kind,value,ratio,mode='offset',stopPct=null]=leg, key=[kind,mode,value].join('|');
        if (stopPct!==null && (!finite(stopPct) || stopPct<=0 || (side===1 && stopPct>=100)))
          throw new Error('Use a positive leg stop. A bought option needs a stop below 100% to trigger at a traded premium.');
        const validStrike = mode==='offset' ? Number.isSafeInteger(value)
          : mode==='fixed' || mode==='premium' ? finite(value) && value>0
          : mode==='delta' && finite(value) && value>0 && value<=1;
        if (!validStrike) throw new Error('Check the strike rule and its value for each option.');
        if (![1,-1].includes(side) || !['CE','PE'].includes(kind) ||
            !Number.isSafeInteger(ratio) || ratio<1) throw new Error('Check the side, strike and quantity for each option.');
        if (contracts.has(key)) throw new Error('Use the quantity field for repeated options at the same strike.');
        contracts.add(key);
      }
    } else if (c.structure !== 'ANY' && !structures.includes(c.structure)) throw new Error('Unsupported backtest structure.');
    if (!finite(clock(c.start)) || !finite(clock(c.end)) || !finite(clock(c.exit)) ||
        clock(c.start)>clock(c.end) || clock(c.end)>=clock(c.exit) || clock(c.exit)>1439)
      throw new Error('Use a valid entry window ending before the time exit.');
    for (const key of ['stop','target','trail','hold','spotMove','ivMove'])
      if (c[key] !== null && (!finite(c[key]) || c[key]<=0)) throw new Error('Exit limits must be positive or left blank.');
    if (!['cash','premiumPercent'].includes(c.exitUnit ?? 'cash')) throw new Error('Choose a unit for the price exits.');
    for (const f of c.criteria || []) if ((f.min!==null && !finite(f.min)) || (f.max!==null && !finite(f.max)) ||
      (f.min!==null && f.max!==null && f.min>f.max)) throw new Error('Check the minimum and maximum entry bounds.');
    if (!Number.isInteger(c.lots) || c.lots<1 || c.lots>50) throw new Error('Use 1–50 lots.');
    if (!['ticks','percent'].includes(c.slipUnit ?? 'ticks')) throw new Error('Choose a slippage unit.');
    if (c.slipUnit==='percent') {
      if (!finite(c.slip) || c.slip<0 || c.slip>=100) throw new Error('Slippage must be at least 0% and below 100%.');
    } else if (!finite(c.slip) || c.slip<0 || c.slip>10) throw new Error('Use 0–10 slippage ticks.');
    if (c.from && c.to && c.from>c.to) throw new Error('Start date must be before end date.');
  }
  function fees(price,quantity,buy,r) {
    const turnover=price*quantity, exch=turnover*r.opt_exch, ipft=turnover*r.ipft_opt;
    return 20 + (buy?0:turnover*r.opt_stt) + exch + ipft + turnover*r.sebi
      + (buy?turnover*r.opt_stamp:0) + .18*(20+exch+ipft);
  }
  function capital(legs,spot,sym) {
    const shift=sym==='NIFTY'?.08:.10;
    const credit=legs.reduce((s,l)=>s-l.side*l.entry*l.quantity,0);
    const levels=[-.15,-shift,-shift/2,0,shift/2,shift,.15].map(x=>spot*(1+x)).concat(legs.map(l=>l.strike));
    let worst=0;
    for (const s of levels) {
      const payoff=legs.reduce((v,l)=>v+l.side*l.quantity*Math.max(l.kind==='CE'?s-l.strike:l.strike-s,0),0);
      worst=Math.max(worst,-payoff-credit);
    }
    const qty=kind=>legs.filter(l=>l.kind===kind).reduce((s,l)=>s+l.side*l.quantity,0);
    const short=kind=>legs.filter(l=>l.kind===kind&&l.side<0).reduce((s,l)=>s+l.quantity,0);
    const shortQty=Math.max(short('CE'),short('PE'));
    return Math.round(qty('CE')<0||qty('PE')<0 ? Math.max(worst+.02*spot*shortQty,.05*spot*shortQty)
      : shortQty===0 ? Math.max(0,-credit) : Math.max(worst,.015*spot*shortQty));
  }
  function datedCarry(receipts, symbol, at) {
    const dayMs=86400000, capture=Date.parse(at);
    const stamped=r=>r && /^[0-9a-f]{64}$/.test(r.sha256) && /(?:Z|[+-]\d{2}:\d{2})$/.test(r.checked_at) &&
      Date.parse(r.checked_at)<=capture;
    const records=Array.isArray(receipts)?receipts:[];
    const rate=records.map(r=>r?.rate).filter(r=>stamped(r) && r.source==='https://www.rbi.org.in/' &&
      capture-Date.parse(r.checked_at)<=7*dayMs && finite(r.yield_percent) && r.yield_percent>0 && r.yield_percent<30 &&
      finite(r.model_rate) && Math.abs(r.model_rate-Math.log1p(r.yield_percent/100*91/365)*365/91)<1e-10)
      .sort((a,b)=>Date.parse(b.checked_at)-Date.parse(a.checked_at))[0];
    const pdf={NIFTY:'ind_nifty50.pdf',BANKNIFTY:'ind_nifty_bank.pdf',FINNIFTY:'ind_Nifty_Financial_Services.pdf',MIDCPNIFTY:'Factsheet_NiftyMidcapSelect.pdf'}[symbol];
    const dividend=records.map(r=>r?.dividends?.[symbol]).filter(d=>{
      if (!stamped(d) || !finite(d.model_yield) || d.model_yield<0 || d.model_yield>.15 ||
          !finite(d.yield_percent) || Math.abs(d.model_yield-d.yield_percent/100)>1e-10) return false;
      const date=new Date(d.as_of+'T00:00:00Z');
      const published=Date.parse(d.as_of+'T00:00:00+05:30');
      if (!Number.isFinite(+date) || date.toISOString().slice(0,10)!==d.as_of ||
          !(published<=Date.parse(d.checked_at) && capture-published<=62*dayMs)) return false;
      const source=pdf?'https://www.niftyindices.com/Factsheet/'+pdf:
        symbol==='SENSEX'?'https://www.bseindices.com/Downloads/Factsheet/Factsheet_BSESENSEX_'+date.toLocaleString('en-US',{month:'short',timeZone:'UTC'})+date.getUTCFullYear()+'.pdf':null;
      return source && d.source===source;
    }).sort((a,b)=>b.as_of.localeCompare(a.as_of) || Date.parse(b.checked_at)-Date.parse(a.checked_at))[0];
    return rate && dividend ? {rate:rate.model_rate,rateCheckedAt:rate.checked_at,rateSource:rate.source,rateSha256:rate.sha256,
      dividend:dividend.model_yield,dividendAsOf:dividend.as_of,dividendCheckedAt:dividend.checked_at,
      dividendSource:dividend.source,dividendSha256:dividend.sha256} : null;
  }
  function entryRisk(s,p,legs,c,receipts) {
    const chain=new Map(p.chain.map(row=>[row[0],row]));
    const positions=legs.map(l=>{
      const col=l.kind==='CE'?2:7, row=chain.get(l.strike);
      return {kind:l.kind,strike:l.strike,units:l.side*l.quantity*c.lots,iv:row?.[col],delta:row?.[col+1]};
    });
    const shortValue=kind=>p.spot*positions.reduce((n,l)=>n+(l.kind===kind?Math.max(0,-l.units):0),0);
    const hasDelta=positions.every(l=>finite(l.delta) && (l.kind==='CE'?l.delta:-l.delta)>=0 && Math.abs(l.delta)<=1);
    const delta=hasDelta?p.spot*positions.reduce((n,l)=>n+l.units*l.delta,0):null;
    const risk={entryAt:p.at,spot:p.spot,positions,shortCall:round(shortValue('CE')),shortPut:round(shortValue('PE')),
      signedDelta:hasDelta?round(delta):null,equity:c.equity??null,scenarios:[]};
    if (positions.some(l=>!(finite(l.iv) && l.iv>0))) return {...risk,reason:'Missing entry IV for a selected option side'};
    const carry=datedCarry(receipts,s.symbol,p.at);
    if (!carry) return {...risk,reason:'Missing dated RBI rate or index dividend yield at entry'};
    const close=typeof TradingSessions!=='undefined'?TradingSessions.expirySession(s.expiry,s.symbol)?.end:NaN;
    const years=(close-Date.parse(p.at))/(365*86400000);
    if (!(years>0) || typeof root.black76Price!=='function') return {...risk,reason:'Expiry clock or option pricer unavailable'};
    const modelValue=(spotPct,ivPp)=>{
      const forward=p.spot*(1+spotPct/100)*Math.exp((carry.rate-carry.dividend)*years);
      return positions.reduce((sum,l)=>sum+l.units*root.black76Price(forward,l.strike,years,carry.rate,(l.iv+ivPp)/100,l.kind==='CE'),0);
    };
    const base=modelValue(0,0);
    for (const spotPct of [-10,-5,0,5,10]) for (const ivPp of [0,10,20]) {
      const pnl=round(modelValue(spotPct,ivPp)-base);
      if (!finite(pnl)) return {...risk,scenarios:[],reason:'The option pricer could not value every leg'};
      risk.scenarios.push({spotPct,ivPp,pnl});
    }
    return {...risk,carry};
  }
  function closingBars(s) {
    const closes=new Map();
    if (s.backfill?.priceTime!=='bar end' || s.backfill.expiry!==s.expiry) return closes;
    for (const instrument of s.backfill.instruments || []) {
      if (!['CE','PE'].includes(instrument.kind) || !/^[0-9a-f]{64}$/.test(instrument.sha256)) continue;
      for (const [start,price,volume] of instrument.bars) {
        if (price>0 && volume>0) {
          const available=Date.parse(s.date+'T'+start+':00+05:30')+60000;
          closes.set([available,instrument.strike,instrument.kind].join('|'),price);
        }
      }
    }
    return closes;
  }
  function priceEvent(p,leg,s) {
    const close=s.source==='Dhan traded minute close' || p.source==='Upstox 1-minute candle close';
    return {basis:close?'bar end':'trade',ms:close ? Date.parse(p.at) : p.quoteEvidence?.[leg.strike]?.[leg.kind==='CE'?0:1]?.[0]};
  }
  function observedPrice(p,row,kind,mode,s,closes) {
    if (!row) return null;
    const side=kind==='CE'?0:1, price=row[side?6:1];
    if (!(finite(price) && price>0)) return null;
    if (mode==='marks') return price;
    const at=Date.parse(p.at);
    if (s.source==='Dhan traded minute close' && p.source.endsWith('.zip') && row[0]===p.atm &&
        p.chain.length===1 && p.at.slice(17,19)==='00') return price;
    if (p.source==='Upstox 1-minute candle close')
      return closes.get([at,row[0],kind].join('|'))===price ? price : null;
    const evidence=p.quoteEvidence?.[row[0]]?.[side], event=evidence?.[0];
    if (evidence?.length===6 && !(event<=evidence[1] && evidence[1]<=at)) return null;
    return Number.isSafeInteger(event) && event<=at && at-event<=120000 ? price : null;
  }
  function marks(p,chain,legs,mode,s,closes) {
    const values=legs.map(l=>observedPrice(p,chain.get(l.strike),l.kind,mode,s,closes));
    return values.every(x=>x!==null)?values:null;
  }
  function entryStrike(point,kind,target,mode='offset',priceMode,s,closes) {
    if (mode==='offset') return point.atm+target;
    if (mode==='fixed') return target;
    const premiumColumn=kind==='CE'?1:6;
    let below=false, above=false, best=null, bestError=Infinity;
    for (const row of point.chain) {
      const strike=row[0], price=observedPrice(point,row,kind,priceMode,s,closes);
      if (!(finite(strike) && strike>0 && finite(price) && price>0)) continue;
      const delta=row[premiumColumn+2];
      if (mode==='delta' && !finite(delta)) continue;
      const value=mode==='delta' ? delta*(kind==='CE'?1:-1) : price;
      if (!finite(value) || value<=0 || (mode==='delta' && value>1)) continue;
      below ||= value<=target;
      above ||= value>=target;
      // Round floating-point noise away when two recorded values are equidistant.
      const error=Math.round(Math.abs(value-target)*1e9)/1e9;
      if (error<bestError || (error===bestError &&
          (Math.abs(strike-point.atm)<Math.abs(best-point.atm) ||
          (Math.abs(strike-point.atm)===Math.abs(best-point.atm) && strike<best)))) {
        best=strike;
        bestError=error;
      }
    }
    return below && above ? best : null;
  }
  function atmIv(chain,strike) {
    const atm=chain.get(strike);
    return atm&&atm[2]>0&&atm[7]>0?(atm[2]+atm[7])/2:null;
  }
  function metrics(session,p,legs,chain) {
    const iv=atmIv(chain,p.atm);
    const deltas=legs.map(l=>chain.get(l.strike)?.[l.kind==='CE'?3:8]);
    const oi=legs.map(l=>chain.get(l.strike)?.[l.kind==='CE'?4:9]);
    const spreads=legs.map(l=>chain.get(l.strike)?.[l.kind==='CE'?5:10]);
    return {iv,hv10:session.hv10,hv30:session.hv30,rr25:p.rr25,bf25:p.bf25,
      dte:Math.round((Date.parse(session.expiry)-Date.parse(session.date))/86400000),
      vrp:finite(iv)&&finite(session.hv30)?iv-session.hv30:null,
      ivhv10:finite(iv)&&finite(session.hv10)?iv-session.hv10:null,
      entryMin:minute(p.at)-555,
      ivhvRatio:finite(iv)&&session.hv30>0?iv/session.hv30:null,
      spotChange:p.spot>0&&session.previousClose>0?100*(p.spot/session.previousClose-1):null,
      netDelta:deltas.every(finite)?Math.abs(deltas.reduce((s,d,i)=>s+d*legs[i].side*legs[i].ratio,0)):null,
      minOi:oi.every(x=>finite(x)&&x>=0)?Math.min(...oi):null,
      maxSpread:spreads.every(x=>finite(x)&&x>=0)?Math.max(...spreads):null};
  }
  function matches(m,c) {
    const results=(c.criteria||[]).map(f=>finite(m[f.key])
      ? (f.min===null||m[f.key]>=f.min)&&(f.max===null||m[f.key]<=f.max)
      : null);
    if (!results.length) return true;
    const decisive=c.logic==='OR';
    if (results.includes(decisive)) return decisive;
    return results.includes(null)?null:!decisive;
  }
  function pnl(session,legs,exit,c) {
    let gross=0,cost=0;
    legs.forEach((l,i)=>{
      const quantity=l.quantity*c.lots;
      const buy=l.side>0, entryFill=l.entryFill, exitFill=legExitFill(l,exit[i],c);
      const raw=l.side*(exit[i]-l.entry)*quantity;
      const filled=l.side*(exitFill-entryFill)*quantity;
      gross+=raw;cost+=raw-filled+fees(entryFill,quantity,buy,session.rates)+fees(exitFill,quantity,!buy,session.rates);
    });
    return {gross:round(gross),cost:round(cost),net:round(gross-cost)};
  }
  function adverseFill(mark,side,c) {
    const adjustment=c.slipUnit==='percent' ? mark*c.slip/100 : c.slip/20;
    return mark+side*adjustment;
  }
  function legExitFill(leg,mark,c) {
    return adverseFill(mark,-leg.side,c);
  }
  // Post-trigger observations are counterfactual diagnostics. They do not drive replay exits.
  function stopEvidence(s,points,index,legs,triggerMarks,rule,threshold,observed,unit,c,closes) {
    const trigger=points[index], triggered=Date.parse(trigger.at);
    const contracts=legs.map(l=>l.strike+l.kind);
    const triggerChain=new Map(trigger.chain.map(row=>[row[0],row]));
    const verified=c.priceMode!=='marks' && legs.every(l=>observedPrice(trigger,triggerChain.get(l.strike),l.kind,'verified',s,closes)!==null);
    const result={rule,unit,threshold,observed,at:trigger.at,contracts,triggerMarks,
      triggerBasis:verified?'Recorded trade or bar close':'Historical mark',nextClose:null,nextBook:null,nextSnapshot:null};
    function outcome(at,prices) {
      const change=legs.reduce((n,l,j)=>n+l.side*l.quantity*c.lots*(prices[j]-triggerMarks[j]),0);
      return {at,prices,change:round(change)};
    }
    for (let i=index+1;i<points.length && !(result.nextClose && result.nextBook && result.nextSnapshot);i++) {
      const q=points[i], at=Date.parse(q.at);
      if (!(at>triggered) || q.at.slice(0,10)!==s.date) continue;
      const bar=s.source==='Dhan traded minute close' || q.source==='Upstox 1-minute candle close';
      if ((bar && !result.nextClose) || (!bar && !result.nextSnapshot)) {
        const chain=new Map(q.chain.map(row=>[row[0],row]));
        const prices=legs.map(l=>observedPrice(q,chain.get(l.strike),l.kind,bar?'verified':'marks',s,closes));
        if (prices.every(finite)) result[bar?'nextClose':'nextSnapshot']=outcome(q.at,prices);
      }
      if (!bar && !result.nextBook && q.quoteEvidence) {
        const books=legs.map(l=>q.quoteEvidence[l.strike]?.[l.kind==='CE'?0:1]);
        if (!books.every((b,j)=>b?.length===6 && Number.isSafeInteger(b[1]) && b[1]>triggered && b[1]<=at &&
            at-b[1]<=120000 && b.slice(2).every(v=>finite(v) && v>0) && b[3]>b[2] &&
            b.slice(4).every(Number.isSafeInteger) && b[legs[j].side>0?4:5]>=legs[j].quantity*c.lots)) continue;
        const times=books.map(b=>b[1]);
        if (Math.max(...times)-Math.min(...times)>2000) continue;
        result.nextBook={...outcome(q.at,books.map((b,j)=>b[legs[j].side>0?2:3])),quoteTimes:times};
      }
    }
    return result;
  }
  function fillLabel(price) {
    return Math.abs(price-round(price))<1e-8 ? price.toFixed(2) : String(Math.round(price*1e6)/1e6);
  }
  // Net P&L is recorded in paise. A fractional-paise limit needs the next whole
  // paise, while an exact boundary must survive binary floating-point arithmetic.
  function limitPaise(value,scale) {
    if (value===null) return Infinity;
    const amount=value*scale, nearest=Math.round(amount);
    const isWhole=Math.abs(amount-nearest)<=Number.EPSILON*Math.max(1,amount)*2;
    return Math.max(1,isWhole ? nearest : Math.ceil(amount));
  }
  function sessionTrade(s,code,geometry,c,receipts=[]) {
    if (code!=='CUSTOM' && !structures.includes(code)) throw new Error('Unsupported backtest structure.');
    if (s.hvAsOf && s.hvAsOf>=s.date) throw new Error('Historical volatility must precede the entry session.');
    if (!Number.isSafeInteger(s.lot) || s.lot<=0 ||
      !['opt_exch','ipft_opt','opt_stt','sebi','opt_stamp'].every(k=>finite(s.rates?.[k]) && s.rates[k]>=0))
      throw new Error('The session has an invalid contract size or fee schedule.');
    if (s.date>s.expiry) return {skip:'The contract has already expired',incomplete:true};
    let points=s.points;
    if (s.date===s.expiry) {
      const hours=typeof TradingSessions!=='undefined' && TradingSessions.expirySession(s.expiry,s.symbol);
      if (!finite(hours?.end)) return {skip:'The expiry cutoff could not be verified',incomplete:true};
      // Keep the five-minute grace and post-stop diagnostics inside the contract's life.
      points=points.filter(p=>Date.parse(p.at)<hours.end);
    }
    points=points.slice().sort((a,b)=>Date.parse(a.at)-Date.parse(b.at));
    const priceMode=c.priceMode ?? 'verified', closes=closingBars(s);
    const first=clock(c.start), last=clock(c.end);
    let previousSlot=first-1;
    let unknownEntry=false;
    let strikeIssue='';
    let entry=null;
    for (let i=0;i<points.length;i++) {
      const p=points[i],t=minute(p.at);
      if (t<first) continue;
      if (t>=last+1) break;
      const slot=Math.floor(t);
      if (slot>previousSlot+1) unknownEntry=true;
      previousSlot=slot;
      if (!(p.atm>0 && p.spot>0)) { unknownEntry=true; continue; }
      const legs=geometry.map(([side,kind,value,ratio,mode,stopPct=null])=>({
        side,kind,strike:entryStrike(p,kind,value,mode,priceMode,s,closes),ratio,quantity:s.lot*ratio,stopPct
      }));
      const chain=new Map(p.chain.map(x=>[x[0],x]));
      const m=metrics(s,p,legs,chain);
      const rule=matches(m,c);
      if (rule===false) continue;
      if (legs.some(l=>l.strike===null) || new Set(legs.map(l=>l.kind+'|'+l.strike)).size!==legs.length) {
        unknownEntry=true;
        strikeIssue=legs.some(l=>l.strike===null) ? 'The recorded option chain does not cover the requested premium or delta'
          : 'Two strike rules picked the same option. Use one leg with the combined quantity';
        continue;
      }
      const prices=marks(p,chain,legs,priceMode,s,closes);
      if (!prices && priceMode==='verified') strikeIssue='A selected option lacks a recent trade timestamp or a traded minute close';
      if (rule===null || !prices) { unknownEntry=true; continue; }
      const selections=[];
      legs.forEach((leg,j)=>{
        leg.entry=prices[j];
        leg.entryFill=adverseFill(leg.entry,leg.side,c);
        const mode=geometry[j][4], requested=geometry[j][2];
        if (mode==='premium' || mode==='delta') {
          const actual=mode==='premium' ? leg.entry : Math.abs(chain.get(leg.strike)[leg.kind==='CE'?3:8]);
          selections.push(leg.strike+leg.kind+' '+mode+' '+requested+' → '+actual);
        }
      });
      entry={i,p,legs,m,selections};break;
    }
    if (!entry) {
      if (unknownEntry || previousSlot<last) return {skip:strikeIssue || 'Entry times, prices or rule inputs are missing',incomplete:true};
      return {skip:'No qualifying entry'};
    }
    if (unknownEntry) return {skip:'An earlier entry could not be evaluated from the recorded data',incomplete:true};
    if (entry.legs.some(leg=>!(leg.entryFill>0)))
      return {skip:'Slippage leaves no positive sale price at entry',incomplete:true};
    const {i,p,legs,m}=entry,cap=capital(legs,p.spot,s.symbol)*c.lots;
    if (!(cap>0)) return {skip:'Capital unavailable',incomplete:true};
    const risk=entryRisk(s,p,legs,c,receipts), stops=[];
    const unresolved=skip=>({skip,open:true,risk,stops});
    const legStops=legs.some(leg=>leg.stopPct!==null);
    let scalePaise=c.lots*100, premiumBasis=0;
    const percentExit=c.exitUnit==='premiumPercent' && [c.stop,c.target,c.trail].some(v=>v!==null);
    if (percentExit) {
      premiumBasis=round(Math.abs(legs.reduce((sum,l)=>sum+l.side*l.entryFill*l.quantity,0)*c.lots));
      if (premiumBasis===0) return {skip:'The entry premium is zero. A percentage exit is undefined',incomplete:true};
      // One percent of a rupee amount expressed in paise has the same numeric value.
      scalePaise=premiumBasis;
    }
    const stopPaise=limitPaise(c.stop,scalePaise), targetPaise=limitPaise(c.target,scalePaise);
    const trailPaise=limitPaise(c.trail,scalePaise);
    const enteredAt=Date.parse(p.at), scheduledAt=Date.parse(s.date+'T'+c.exit+':00+05:30');
    const deadlineAt=Math.min(scheduledAt,c.hold===null ? Infinity : enteredAt+c.hold*60000);
    const conditional=[c.stop,c.target,c.trail,c.spotMove,c.ivMove].some(v=>v!==null);
    let peak=0,low=0,high=0,used=0,total=0,maxGap=0,lastTime=Date.parse(p.at);
    let previousMinute=Math.floor(lastTime/60000);
    for (let qi=i+1;qi<points.length;qi++) {
      const q=points[qi];
      const at=Date.parse(q.at), slot=Math.floor(at/60000);
      if (at>deadlineAt+300000) break;
      const watchingLeg=legStops && legs.some(leg=>leg.stopPct!==null && !leg.closed);
      if ((conditional || watchingLeg) && slot-previousMinute>1)
        return unresolved('Missing observation minutes while a conditional exit was active');
      previousMinute=slot;
      total++;
      const chain=new Map(q.chain.map(x=>[x[0],x]));
      // A later snapshot may repeat an earlier trade. A scheduled exit needs a
      // price event at or after its deadline, even inside the five-minute grace.
      const values=legs.map(leg=>{
        if (leg.closed) return leg.closed.mark;
        const mark=observedPrice(q,chain.get(leg.strike),leg.kind,priceMode,s,closes);
        if (mark===null || priceMode==='marks') return mark;
        const {ms}=priceEvent(q,leg,s);
        return ms>enteredAt && (at<deadlineAt || ms>=deadlineAt) ? mark : null;
      });
      if (watchingLeg) {
        for (const [j,leg] of legs.entries()) {
          if (leg.stopPct===null || leg.closed) continue;
          const mark=values[j];
          if (mark===null) return unresolved('Missing contract price while a leg premium stop was active');
          const loss=(leg.entryFill-mark)*leg.side*100, trigger=leg.entryFill*leg.stopPct;
          if (loss>0 && (loss>=trigger || Math.abs(loss-trigger)<=Number.EPSILON*Math.max(1,leg.entryFill*100)*2)) {
            if (!(legExitFill(leg,mark,c)>0)) return unresolved('Slippage leaves no positive sale price at the leg stop');
            leg.closed={mark,at:q.at,source:q.source,event:priceEvent(q,leg,s),reason:leg.stopPct+'% leg stop'};
            const threshold=leg.entryFill*(1-leg.side*leg.stopPct/100);
            stops.push(stopEvidence(s,points,qi,[leg],[mark],leg.closed.reason,threshold,mark,'premium',c,closes));
          }
        }
      }
      // Do not invent a zero-price sale or wait for a more favourable exit mark.
      // Unused intermediate observations need no simulated fill.
      if (legs.some((leg,j)=>values[j]!==null && !(legExitFill(leg,values[j],c)>0))) {
        if (conditional || at>=deadlineAt)
          return unresolved('Slippage leaves no positive sale price at exit');
        continue;
      }
      if (values.includes(null)) {
        if (conditional)
          return unresolved('Missing contract prices while a conditional exit was active');
        continue;
      }
      used++;maxGap=Math.max(maxGap,(at-lastTime)/60000);lastTime=at;
      const result=pnl(s,legs,values,c);
      peak=Math.max(peak,result.net);low=Math.min(low,result.net);high=Math.max(high,result.net);
      // All rules act on this same observed mark. Never fill at a threshold or
      // infer which unseen intrabar level was touched first.
      const reasons=[];
      const netPaise=Math.round(result.net*100);
      if (-netPaise>=stopPaise) reasons.push('Stop loss');
      if (netPaise>=targetPaise) reasons.push('Profit target');
      if (peak>0 && Math.round(peak*100)-netPaise>=trailPaise) reasons.push('Trailing stop');
      if (c.spotMove!==null && q.spot>0 && 100*Math.abs(q.spot/p.spot-1)>=c.spotMove) reasons.push('Spot move');
      const iv=c.ivMove!==null?atmIv(chain,q.atm):null;
      if (c.ivMove!==null && finite(iv)&&finite(m.iv)&&Math.abs(iv-m.iv)>=c.ivMove) reasons.push('ATM IV change');
      if (at>=deadlineAt) reasons.push(deadlineAt<scheduledAt?'Maximum holding time':'Time exit');
      const allStopped=legStops && legs.every(leg=>leg.closed);
      if (allStopped) reasons.push('All legs stopped');
      if (!reasons.length && ((c.spotMove!==null && !(q.spot>0)) || (c.ivMove!==null && !(finite(iv) && finite(m.iv)))))
        return unresolved('Missing spot or volatility required to test the exit');
      if (!reasons.length) continue;
      // Leg and strategy stops act on the same observation. Include legs that just stopped.
      const active=legs.filter(l=>!l.closed || l.closed.at===q.at);
      if (active.length) {
        const activeMarks=values.filter((v,j)=>!legs[j].closed || legs[j].closed.at===q.at);
        for (const rule of reasons.filter(r=>r==='Stop loss' || r==='Trailing stop')) {
          const threshold=rule==='Stop loss'?-stopPaise/100:(Math.round(peak*100)-trailPaise)/100;
          stops.push(stopEvidence(s,points,qi,active,activeMarks,rule,threshold,result.net,'net',c,closes));
        }
      }
      const legText=legs.map((l,j)=>{
        const label=(l.side>0?'Buy ':'Sell ')+l.ratio+'× '+l.strike+l.kind;
        if (!legStops && !c.slip && c.slipUnit!=='percent') return label+' ('+l.entry.toFixed(2)+'→'+values[j].toFixed(2)+')';
        const when=(l.closed?.at ?? q.at).slice(11,-6);
        return label+' (fills '+fillLabel(l.entryFill)+'→'+fillLabel(legExitFill(l,values[j],c))+
          ' at '+when+' IST, '+(l.closed?.reason ?? reasons.join(' + '))+')';
      }).join(' / ');
      if (!allStopped && legStops && legs.some(leg=>leg.closed)) reasons.unshift('Leg premium stop');
      const candle='Upstox 1-minute candle close';
      const exitSources=legs.map(l=>l.closed?.source ?? q.source);
      const priceEvents=priceMode==='marks' ? null : legs.map(l=>({
        contract:l.strike+l.kind,entry:priceEvent(p,l,s),exit:l.closed?.event ?? priceEvent(q,l,s)
      }));
      const usedCandle=p.source===candle || exitSources.includes(candle);
      return {row:{...m,...result,risk,stops,date:s.date,exp:s.expiry,strat:code,sym:s.symbol,priceMode,priceEvents,
        ...(entry.selections.length ? {strikeSelection:entry.selections.join(' / ')} : {}),
        ...(percentExit ? {entryPremiumBasis:premiumBasis} : {}),
        capital:cap,roc:100*result.net/cap,lotSize:s.lot,lots:c.lots,
        ...(c.slipUnit==='percent' ? {slipPercent:c.slip} : {slipTicks:c.slip}),
        entryAt:p.at.slice(11,19),exitAt:q.at.slice(11,19),
        holdMin:round((at-Date.parse(p.at))/60000),entrySpot:p.spot,hvAsOf:s.hvAsOf,
        pathN:used,pathTotal:total,maePct:round(-low/cap*100),mfePct:round(high/cap*100),
        exitReason:reasons.join(' + '),maxGap:round(maxGap),entrySource:p.source,exitSource:q.source,
        rulePass:true,ruleFail:'',sig:'Custom entry rules',sigCalc:'Custom entry rules',legs:legText,
        dteBand:null,dteInBand:true,expiryKind:'listed',source:usedCandle
          ? (p.source===candle && exitSources.every(src=>src===candle)?'upstox_minute_close':'upstox_snapshot_and_minute_close')
          : s.source==='Dhan traded minute close'?'dhan_minute_close':'recorded_ltp_replay'}};
    }
    return unresolved(priceMode==='marks' ? 'No complete exit capture within five minutes of the exit deadline' :
      'Missing post-deadline trades or traded closes for every open leg within five minutes');
  }
  function replay(sessions,manifest,c) {
    validate(c);const rows=[],skips=[];
    for (const s of sessions) {
      if (s.symbol!==c.symbol || (c.from&&s.date<c.from)||(c.to&&s.date>c.to)) continue;
      const day=new Date(s.date+'T12:00:00Z').getUTCDay();
      if (c.weekday!=='ALL'&&day!==Number(c.weekday)) continue;
      const codes=c.structure==='ANY'?Object.keys(manifest.geometry[s.symbol]).filter(code=>structures.includes(code)):[c.structure];
      for (const code of codes) {
        const g=code==='CUSTOM'?c.legs:manifest.geometry[s.symbol]?.[code];if(!g) throw new Error('Unknown structure');
        const out=sessionTrade(s,code,g,c,manifest.pricingReceipts);
        if(out.row)rows.push(out.row);else skips.push({date:s.date,strat:code,reason:out.skip,unclosed:!!out.open,incomplete:!!(out.incomplete||out.open),
          ...(out.risk?{exp:s.expiry,risk:out.risk,stops:out.stops}:{})});
      }
    }
    rows.sort((a,b)=>a.date.localeCompare(b.date)||a.exitAt.localeCompare(b.exitAt)||a.strat.localeCompare(b.strat));
    return {rows,skips};
  }
  // Rows are in exit order. Drawdown starts at zero and uses only closed trades.
  function performance(rows) {
    let balance=0,peak=0,drawdown=0,gains=0,losses=0,wins=0;
    for (const row of rows) {
      const cents=Math.round(row.net*100);
      balance+=cents;
      peak=Math.max(peak,balance);
      drawdown=Math.max(drawdown,peak-balance);
      gains+=Math.max(cents,0);
      losses+=Math.max(-cents,0);
      if (cents>0) wins++;
    }
    return {net:balance/100,wins,average:rows.length ? balance/100/rows.length : null,
      drawdown:drawdown/100,profitFactor:losses ? gains/losses : null};
  }
  root.RecordedReplay={structures,replay,sessionTrade,validate,fees,capital,performance};
  if (typeof module!=='undefined') module.exports=root.RecordedReplay;
})(typeof globalThis!=='undefined'?globalThis:this);
