// Exercise the shipped calendar and both sides of the forecast receipt boundary.
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const script=name=>fs.readFileSync(path.join(__dirname,'../../docs/scripts',name+'.js'),'utf8');
{
  const calendar=new Function(script('trading-sessions')+';return TradingSessions')();
  assert.equal(calendar.forecastSessions('2027-10-28','2027-11-02'),3);
  // The date alone does not supply a settlement time.
  if (!calendar.session('2027-10-29')) assert(Number.isNaN(calendar.expiryMillis('2027-10-29')));
}
// Freeze the known calendar boundary used for these December 2026 releases.
const clock=script('trading-sessions').replace(/const annual = .*?; \/\/ verified annual schedules/,'const annual = {};');
const {api,archive}=new Function(clock+script('options-charts')+script('eod-desk')+
  ';return {api:OptionsCharts,archive:createEodDesk({})}')();
const training='2026-12-18', close=training+'T15:45:00+05:30', quote=training+'T15:15:00+05:30';
const generated=training+'T17:00:00+05:30', now=Date.parse('2026-12-19T10:00:00+05:30');
for(const [symbol,near,far,count,estimate] of [
  ['NIFTY','2026-12-22','2027-01-05',2,11],['SENSEX','2026-12-24','2027-01-07',4,13],
  ...['BANKNIFTY','FINNIFTY','MIDCPNIFTY'].map(s=>[s,'2026-12-29','2027-01-25',6,25])
]){
  const base={training_through:training,as_of:close};
  const fitted={...base,expiry:near,sessions:count,egarch:14};
  const weekday={...base,expiry:far,estimated_sessions:estimate,estimated_egarch:16,calendar_status:'Estimated weekday horizon'};
  const series={...base,generated_at:generated,expiries:[fitted,weekday]};
  const state={forecasts:{[symbol]:series}};
  const latest=(expiry,at=now)=>api.latestForecast(state,symbol,{expiry},at);
  assert.equal(latest(near).egarch,14);
  assert.equal(latest(far).egarch,16);
  assert.equal(latest(far).estimatedSessions,estimate);
  assert.equal(latest(near,Date.parse(generated)-1).reason,'Release time unverified');
  assert.equal(latest(near,Date.parse(near+'T15:30:00+05:30')).reason,'Expiry passed');
  assert.equal(latest(far,Date.parse('2026-12-21T15:45:00+05:30')).reason,'Latest close pending');
  assert.equal(api.forecast(state,symbol,weekday),null);
  for(const bad of [{estimated_sessions:estimate+1},{egarch:16},{sessions:estimate},{as_of:quote}]){
    series.expiries=[fitted,{...weekday,...bad}];
    assert(!latest(far).egarch);
    assert.equal(latest(near).egarch,14);
  }
  series.expiries=[weekday,{...fitted,sessions:count+1}];
  assert.equal(latest(near).reason,'Forecast horizon mismatch');
  const available='2026-12-21T09:30:00+05:30';
  const release={training,generated_at:generated,available_at:available,values:{[near]:14},
    estimates:{[far]:16},sessions:{[near]:count,[far]:estimate}};
  function at(stamp,override={}){
    archive.setChains({schema:1,indices:{},forecast_releases:{[symbol]:[{...release,...override}]}});
    return api.comparison(state,symbol,{expiry:far,brokerAtmIv:18,ivCapturedAt:stamp},archive);
  }
  assert.equal(at(quote).reason,'Generated after capture');
  assert.equal(at('2026-12-21T09:29:59+05:30').egarch,null);
  assert.equal(at(available).egarch,16);
  assert.equal(at(available).estimatedSessions,estimate);
  assert.equal(at(available).egarchGap,null);
  for(const bad of [{sessions:undefined},{sessions:{[far]:estimate-1}},{values:{[far]:16}},
    {training:'2026-12-17'},{generated_at:quote},{generated_at:'2026-12-18T17:00:00'}]){
    assert.equal(at(available,bad).egarch,null);
  }
}
// The 23 December NIFTY close gives opposite orderings for the full and
// interval forecasts. Exercise the displayed values with their actual dates.
const html=fs.readFileSync(path.join(__dirname,'../../docs/index.html'),'utf8');
function inline(name) {
  const i=html.indexOf('      function '+name+'(');
  assert(i>0,name);
  return html.slice(i,html.indexOf('\n      }',i)+8);
}
// Holiday weekend, with a catalogue-only contract between two captured rows.
const days=new Function('rows',inline('comparisonDay')+inline('displayExpiryDays')+
  "const deskSessionDay='2026-12-28', basis=comparisonDay(rows);return rows.map(row=>displayExpiryDays(row,basis));");
const dates=[{expiry:'2027-02-04',sessionDate:'2026-12-24'}, {expiry:'2027-02-11'},
  {expiry:'2027-02-25',sessionDate:'2026-12-24'}];
assert.deepEqual(days(dates),[42,49,63]);
assert.deepEqual(days(dates.slice().reverse()),[63,49,42]);
assert.deepEqual(days([dates[1]]),[45],'Without any quotes the desk uses its research session');
const asOf='2026-12-23', captured=asOf+'T15:45:37+05:30', releaseAt=asOf+'T23:49:48+05:30';
const currentTime=Date.parse('2026-12-24T02:30:00+05:30');
const expires=['2026-12-29','2027-01-05','2027-01-12'];
const expiries=expires.map((expiry,i)=>({expiry,training_through:asOf,as_of:asOf+'T15:45:00+05:30',
  sessions:[3,8,13][i],egarch:[11.2151219,12.2044319,12.7485087][i]}));
const state={forecasts:{NIFTY:{training_through:asOf,generated_at:releaseAt,expiries}}};
const charts=new Function(script('trading-sessions')+script('options-charts')+';return OptionsCharts')();
const release=state.forecasts.NIFTY;
assert(charts.validPublication(release,currentTime));
assert(!charts.validPublication({...release,expiries:expiries.slice(1)},currentTime,release));
const withdrawn=structuredClone(release);
Object.assign(withdrawn.expiries[0],{status:'Calendar revised; forecast refresh required',egarch:null,sessions:null});
assert(charts.validPublication(withdrawn,currentTime,release),'Explicit withdrawal must not be replaced by a prior value');
assert.equal(charts.forecast({forecasts:{NIFTY:withdrawn}},'NIFTY',expiries[0]),null);
const [,near,far]=expiries.map(item=>charts.latestForecast(state,'NIFTY',item,currentTime));
const matched=charts.intervalForecast(near,far);
assert.equal(matched.sessions,5);
assert(Math.abs(matched.egarch-13.573745974842637)<1e-10);
assert.equal(charts.intervalForecast(undefined,far),null);
assert.equal(charts.intervalForecast(near,undefined),null);
for(const bad of [{sessions:8},{sessions:7},{sessions:null},{estimatedSessions:13},{egarch:null},{egarch:5},
  {generated:far.generated+1},{generated:null},{available:releaseAt},{training:'2026-12-22'},{reason:'Timing unverified'}]){
  assert.equal(charts.intervalForecast(near,{...far,...bad}),null,JSON.stringify(bad));
}
// Historical quote-time receipts can have the same training date but
// different release times. An older receipt without counts remains usable
// for its published cumulative value only.
const receipt={training:asOf,generated_at:releaseAt,available_at:'2026-12-24T09:30:00+05:30',
  values:{[expires[1]]:near.egarch,[expires[2]]:far.egarch},sessions:{[expires[1]]:8,[expires[2]]:13}};
const received=(expiry,release)=>charts.comparison({},'NIFTY',{expiry,ivCapturedAt:'2026-12-24T10:00:00+05:30'},
  {forecastAt:()=>release});
const first=received(expires[1],receipt);
assert.deepEqual(charts.intervalForecast(first,received(expires[2],receipt)),matched);
for(const changes of [{sessions:undefined},{generated_at:asOf+'T23:49:49+05:30'},{available_at:'2026-12-24T09:31:00+05:30'}]) {
  const second=received(expires[2],{...receipt,...changes});
  assert.equal(second.egarch,far.egarch);
  assert.equal(charts.intervalForecast(first,second),null);
}

const node={k:25550,cLtp:100,pLtp:100,cBid:99,pBid:99,cAsk:101,pAsk:101,cBidQty:50,pBidQty:50,
  cAskQty:50,pAskQty:50,cTradeAt:captured,pTradeAt:captured,cQuoteAt:captured,pQuoteAt:captured};
function quality(changes,centerFlag=false) {
  return charts.termQuality({atm:25500,chain:[{k:25500},{...node,...changes}]},{strike:25550,centerFlag});
}
assert.equal(quality({}),'');
assert.equal(quality({},true),'Indicative');
assert.equal(quality({cBid:98.5,cAsk:101.5}),'');
assert.match(quality({pAsk:104}),/Wide spread >3%/);
assert.match(quality({cTradeAt:null}),/Undated LTP/);
assert.match(quality({pSmileIssue:'Old trade',pTradeAt:null}),/Old LTP/);
assert.match(quality({pQuoteAt:null}),/Book unverified/);
assert.match(quality({cBid:90,cLtp:103}),/Wide spread >3% · LTP outside book/);
assert.match(quality({pSmileIssue:'Outside book',pTradeAt:null}),/LTP time unverified/);

const elements={};
const display=new Function('OptionsCharts','state','elements','Date','fixed',
  ['escapeHtml','shortDeskDate','formatLiveNumber','chartNumber','formatIv','fmtIstClockMin','istDayAndMinute',
    'liveTimestamp','comparisonDay','displayExpiryDays','forwardInterval','termNote','termForwardMark','renderTab2Term'].map(inline).join('\n')+`
  const window={innerWidth:390,VL_PUBLIC_STATE:state},activeSymbol='NIFTY',eod=null;
  const document={getElementById:id=>elements[id]??={}};
  const DeskSurface={fixed,display:r=>({strike:r.atm,raw:r.brokerAtmIv,forward:r.forward}),forwardMark:r=>r.verified};
  const currentRow=()=>rows[0],researchExpiries=()=>rows,snapshotRow=r=>r;
  const displayedClosingRisk=()=>({}), observedSpread=()=>null;
  const chartOpts=()=>({scales:{x:{ticks:{}},y:{}},plugins:{tooltip:{}}}),updateOrCreateChart=()=>null;
  const missingAtmIv=()=>'IV pair unavailable';
  let termChart,rows;
  return {mark:termForwardMark,render(items){rows=items;renderTab2Term();return elements.expiryComparisonBody.innerHTML;}};`
)(charts,state,elements,class extends Date {static now(){return currentTime;}},new Function(script("desk-surface")+";return DeskSurface.fixed")());
const rows=expires.map((expiry,i)=>({expiry,ivCapturedAt:captured,sessionDate:asOf,snapshotId:captured,
  atm:node.k,chain:[{...node}],brokerAtmIv:[9.93,11.22,11.845][i],dte:[6,13,20][i]-.010852083333333}));
const table=()=>Array.from(display.render(rows).matchAll(/<tr[^>]*>(.*?)<\/tr>/g),
  tr=>Array.from(tr[1].matchAll(/<td[^>]*>(.*?)<\/td>/g),td=>td[1].replace(/<[^>]+>/g,' ')));
assert.match(html,/Broker IV annualization is unverified/);
assert.match(display.mark({...rows[0],verified:{source:'Future',value:25681.55}}),/^25681\.6/);
let rendered=table();
assert.equal(elements.termStrikeHeading.textContent,'Spot ATM');
assert.doesNotMatch(rendered[0][5], /Spot/);
assert.equal(rendered[2].length,7);
assert.match(rendered[2][2],/12\.75%.*13 sessions.*23 Dec – 12 Jan/);
assert.match(rendered[2][3],/12\.92%.*\/.*13\.57%.*5 Jan – 12 Jan.*5 sessions/);
assert.doesNotMatch(rendered[2][3],/Indicative|premium|discount/i);
rows[1].chain[0].cLtp=105;
rendered=table();
assert.match(rendered[1][1],/11\.22%.*LTP outside book/);
for(const i of [1,2]) assert.match(rendered[i][3],/Indicative/);
rows[1].forward={estimated:true};
rows[1].chain[0].pAsk=105;
rendered=table();
assert.equal(elements.termStrikeHeading.textContent,'ATM strike');
assert.match(rendered[0][5],/Spot/);
assert.match(rendered[1][5],/Est\. fwd/);
assert.match(rendered[1][1],/LTP outside book \(\+1\).*LTP outside book · Wide spread &gt;3%/);
delete rows[1].forward;
rows[1].chain[0].pAsk=101;
rows[1].brokerAtmIv=null;
rendered=table();
assert.equal(rendered[1][3],'—');
assert.equal(rendered[2][3],'—');
assert.match(rendered[2][2],/12\.75%/);
rows[1].brokerAtmIv=11.22;
rows[1].ivCapturedAt=asOf+'T15:44:37+05:30';
assert.match(table()[2][3],/^—.*Unmatched quotes/);
rows[1].ivCapturedAt=captured;
rows[1].snapshotId=asOf+'T15:45:38+05:30';
assert.match(table()[2][3],/^—.*Unmatched quotes/);
rows[1].snapshotId=captured;
expiries[1].sessions++;
assert.match(table()[2][3],/12\.92%.*\/.*—/);
console.log('Term horizons, release boundaries, quote warnings, rounding and gaps verified.');
