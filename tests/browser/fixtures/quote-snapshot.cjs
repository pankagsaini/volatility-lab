const ist=(time,day='2026-12-23')=>Date.parse(day+'T'+time+'+05:30');
const iso=t=>new Date(t).toISOString();
const names={NIFTY:'NSE_INDEX|Nifty 50',BANKNIFTY:'NSE_INDEX|Nifty Bank',SENSEX:'BSE_INDEX|SENSEX',
  FINNIFTY:'NSE_INDEX|Nifty Fin Service',MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
module.exports = function quoteSnapshot(now,pilot=false,expiring=null,close='15:45:00') {
  const day=iso(now+19800000).slice(0,10),stamp=iso(now-1000),event=iso(now-2000);
  const start=ist('09:15:00',day),end=ist(close,day),hours={start,end,windows:[{start,end}]};
  const indices={},data={},records=[{label:'quotes',retrieved_at:stamp,data}];
  const symbols=Object.keys(names);
  for (const sym of pilot ? symbols.slice(2) : symbols.slice(0,2)) {
    const key=names[sym],segment=sym==='SENSEX'?'BSE_FO|':'NSE_FO|';
    data[key]={instrument_token:key,last_price:25000,timestamp:event};
    const meta=indices[sym]={futures:[],option_expiries:['2026-12-29'],contracts:{},option_lot_sizes:{}};
    if (sym===expiring) meta.option_expiries.unshift(day);
    for (const expiry of meta.option_expiries) {
      meta.contracts[expiry]={weekly:true,lot_size:10};
      meta.option_lot_sizes[expiry]=10;
      const leg=(k,side)=>({instrument_key:segment+sym+expiry+k+side,option_greeks:{iv:side==='C'?12:14},
        market_data:{quote_timestamp:event,quote_source:'Upstox /v2/market-quote/quotes',ltp:20}});
      records.push({label:sym+'|'+expiry,retrieved_at:stamp,chain_retrieved_at:event,
        data:[24950,25000,25050].map(k=>({expiry,strike_price:k,underlying_key:key,underlying_spot_price:25000,
          call_options:leg(k,'C'),put_options:leg(k,'P')}))});
    }
  }
  return {day,schema:1,provider:'Upstox',status:'complete',mode:'snapshot',nfo_session_validated:true,
    capture_integrity:{age_seconds:1},catalogue:{day,indices},records,retrieved_at:stamp,
    exchange_session:{day,start,end,exchanges:{NFO:hours,BFO:hours}},feed:pilot?'index-pilot':undefined};
};
