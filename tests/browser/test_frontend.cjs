// Execute the shipped browser functions; no copied chart/calculation implementation.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
require('./test_expiry_chain.cjs');
require('./test_term_forecasts.cjs');
require('./test_smile_fields.cjs');
require('./test_desk_surface.cjs');
require('./test_forward_bands.cjs');
require('./test_option_move.cjs');
const html = fs.readFileSync(path.join(__dirname, '../../docs/index.html'), 'utf8');
const elements = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id, {style:{},setAttribute(k,v){this[k]=v;},getAttribute(k){return this[k]??null;},value:'', textContent:'', innerHTML:'', classList:{toggle(){}}});
  return elements.get(id);
};
const web = vm.createContext({console, window:{innerWidth:390,_simulatedNowIST:'2026-12-05T12:00:00+05:30'}, document:{getElementById:element},
  expiryCaptures:new Map(),deskSessionDay:'2026-11-12', activeSymbol:'NIFTY', activeExpiryIdx:0, activeRange:'1M', activeMetric:'levels',
  B76_RISK_FREE_RATE:.066, B76_INV_SQRT_2PI:1/Math.sqrt(2*Math.PI),
  pricingInputs:null, regimeChart:null, termChart:null});
const optionsAsset = fs.readFileSync(path.join(__dirname, '../../docs/scripts/options-charts.js'), 'utf8');
vm.runInContext(optionsAsset,web);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/desk-surface.js'),'utf8'),web);
const calendarSource = fs.readFileSync(path.join(__dirname,'../../docs/scripts/trading-sessions.js'),'utf8');
// The dated fixtures reproduce the desk before the 2027 calendar was published.
vm.runInContext(calendarSource.replace(/const annual = .*?; \/\/ verified annual schedules/, 'const annual = {};'),web);
for (const name of ['escapeHtml','chartNumber','observedIv','observedSpread','observedMean','distribution','formatLiveNumber',
  'forwardInterval','termNote','termForwardMark','black76Price','black76Greeks','black76IvDec','normCdf','normPdf','currentRow','snapshotRow','chartOpts',
  'formatIv','deskIv','missingAtmIv','displayedClosingRisk','tableVolatilityReading','renderVolatilityDistribution','renderRealizedVolatility','shortDeskDate','renderCloseComparison','regimePlotRows','regimeLookback','recordedDistributionRows','renderTab1Regime','renderTab2Term','renderTab3Smile',
  'liveNumber','liveTimestamp','istDayAndMinute','getMarketSessionState','nextTradingDay','expiryClock','researchSessionDay','selectableExpiry','researchExpiries',
  'syncDeskExpiry','comparisonDay','displayExpiryDays','populateExpiryDropdown','deskExpirySession','expiryDeskRow','renderTab6ZeroDteDesk','fmtIstClockMin']) {
  const start = html.indexOf('      function '+name+'(');
  assert(start>=0, name);
  vm.runInContext(html.slice(start, html.indexOf('\n      }',start)+8),web);
}
vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/eod-desk.js'),'utf8'),web);
vm.runInContext(html.slice(html.indexOf('      const upstoxSmiles='),html.indexOf('      function renderTab3Smile(')),web);
const schedule = vm.runInContext('TradingSessions', web);
for (const d of ['2024-03-02','2024-05-18']) {
  for (const [time, status] of [['09:15','LIVE'],['10:00','MARKET CLOSED'],['11:29','MARKET CLOSED'],['11:30','LIVE'],['12:30','MARKET CLOSED']]) {
    assert.equal(web.getMarketSessionState(d+'T'+time+':00+05:30').status,status);
  }
  assert.equal(schedule.expiryMillis(d), Date.parse(d+'T12:30:00+05:30'));
}
assert.equal(web.getMarketSessionState('2023-11-12T18:30:00+05:30').status,'LIVE');
assert.equal(web.getMarketSessionState('2024-11-01T18:30:00+05:30').status,'LIVE');
assert.equal(web.getMarketSessionState('2027-01-04T10:00:00+05:30').status,'CALENDAR UNAVAILABLE');
for (const day of ['2026-12-12','2026-12-25','2026-02-31','2027-01-04']) {
  assert(Number.isNaN(schedule.expiryMillis(day)));
}
web.eod=vm.runInContext('createEodDesk({clock:expiryClock,black:black76Greeks,blackIv:black76IvDec})',web);
web.updateOrCreateChart = (prior, ctx, type, data, options) => ({data, options, update(){}});
for(const missing of [null,undefined,'', '  ',false,NaN,Infinity]) assert.equal(web.chartNumber(missing),null);
assert.equal(web.chartNumber(0),0);
assert.equal(web.escapeHtml('A & B <close>'), 'A &amp; B &lt;close&gt;');
assert.equal(web.observedSpread(15,null),null);
assert.equal(web.observedMean([null,NaN]),null);
// A capture can be opened days later. Select HV by the exchange session of its IV.
const day = '2026-12-02', prior = '2026-12-01';
const riskItem = {sessionDate:day, ivCapturedAt:day+'T13:53:00+05:30'};
const close = (d,h10,h30) => ({d,hvCloseDate:d,h10,h30});
web.REAL_HISTORICAL_1Y = {NIFTY:[close(day,98,99),close(prior,20.6,16.54)],BANKNIFTY:[]};
const bankClose = {as_of:prior,units:'annualized_percent',source:'Lab daily close history',hv10:29.07,hv30:21.96};
web.window.VL_PUBLIC_STATE = {forecasts:{BANKNIFTY:{closing_risk:bankClose}},forecastObservedAt:Date.parse(day+'T14:00:00+05:30')};
const display = (sym, item=riskItem) => ({...web.displayedClosingRisk(sym,item)});
assert.deepEqual(display('NIFTY'), {asOf:prior,h10:20.6,h30:16.54});
assert.deepEqual(display('NIFTY',{...riskItem,ivCapturedAt:day+'T15:40:00+05:30'}), {asOf:day,h10:98,h30:99});
assert.deepEqual(display('BANKNIFTY'), {asOf:prior,h10:29.07,h30:21.96});
for (const invalid of [{units:'decimal'},{as_of:'2026-11-30'},{source:'unknown'}]) {
  web.window.VL_PUBLIC_STATE.forecasts.BANKNIFTY.closing_risk = {...bankClose,...invalid};
  assert.deepEqual(display('BANKNIFTY'), {});
}
web.REAL_HISTORICAL_1Y.NIFTY = [{...close(prior,80,90),hvCloseDate:day},close('2026-11-30',80,90)];
assert.deepEqual(display('NIFTY'), {});
assert.deepEqual(display('NIFTY',{...riskItem,riskAsOf:prior,hv10:0,hv30:-1}), {asOf:prior,h10:0,h30:undefined});
assert.deepEqual(display('NIFTY',{...riskItem,sessionDate:prior}), {});
web.REAL_HISTORICAL_1Y.NIFTY = [close('2026-12-24',12,13)];
assert.equal(display('NIFTY',{sessionDate:'2026-12-28',snapshotId:'2026-12-28T09:15:00+05:30'}).asOf,'2026-12-24');
// Compare the two closing paths without backdating the new daily return.
{
  const Original=vm.runInContext('Date',web);
  const end=Date.parse('2026-12-18T15:45:00+05:30');
  let now=end-1;
  web.Date=class extends Date {static now(){return now;}};
  const old=web.REAL_HISTORICAL_1Y.NIFTY;
  web.REAL_HISTORICAL_1Y.NIFTY=[close('2026-12-17',9.24,15.82),close('2026-12-18',9.29,14.49)];
  const item={sessionDate:'2026-12-18',ivCapturedAt:new Date(end-162).toISOString()};
  assert.equal(display('NIFTY',item).h30,15.82);
  now=end+36000;
  assert.equal(display('NIFTY',item).h30,14.49);
  assert.equal(display('NIFTY',{...item,ivCapturedAt:new Date(end+35048).toISOString()}).h30,14.49);
  assert.equal(web.displayedClosingRisk('NIFTY',item,true).h30,15.82);
  const current=web.REAL_HISTORICAL_1Y.NIFTY.pop();
  const previous={asOf:'2026-12-17',h10:9.24,h30:15.82};
  assert.deepEqual(display('NIFTY',item),previous);
  const after={...item,snapshotId:new Date(end+35048).toISOString(),ivCapturedAt:new Date(end+35048).toISOString()};
  assert.deepEqual(display('NIFTY',after),previous);
  web.REAL_HISTORICAL_1Y.NIFTY=[close('2026-12-16',80,90)];
  assert.deepEqual(display('NIFTY',after),{});
  web.REAL_HISTORICAL_1Y.NIFTY.push(current);
  assert.deepEqual(display('NIFTY',after),{asOf:'2026-12-18',h10:9.29,h30:14.49});
  web.REAL_HISTORICAL_1Y.NIFTY=old;
  web.Date=Original;
}
// A newly listed expiry has no option capture yet. Its published daily HV remains independent.
web.window._simulatedNowIST = day+'T09:15:00+05:30';
web.REAL_HISTORICAL_1Y.NIFTY = [close(prior,14.5,16),close(day,99,98)];
assert.deepEqual(display('NIFTY',{catalogueOnly:true}), {asOf:prior,h10:14.5,h30:16});
web.window.VL_PUBLIC_STATE.forecasts.BANKNIFTY.closing_risk = {...bankClose,as_of:day};
assert.deepEqual(display('BANKNIFTY',{catalogueOnly:true}), {});
web.window.VL_PUBLIC_STATE.forecasts.BANKNIFTY.closing_risk = {...bankClose,units:'decimal'};
assert.deepEqual(display('BANKNIFTY',{catalogueOnly:true}), {});
web.window._simulatedNowIST = '2026-12-05T12:00:00+05:30';
assert.equal(web.missingAtmIv({catalogueOnly:true}),'Awaiting broker capture');
assert.equal(web.missingAtmIv({catalogueOnly:true},null,true),'Awaiting capture');
{
  const node={k:28150,cKey:'c',pKey:'p',uCallIv:0,uPutIv:13.47,cNoTradeReported:true};
  const gap=change=>web.missingAtmIv({atm:28150,chain:[{...node,...change}]},28150,true);
  assert.equal(gap({}),'No CE trade');
  for(const change of [{cKey:''},{pKey:'c'},{uCallIv:null},{uCallIv:NaN},{uPutIv:null},
    {uPutIv:0},{cNoTradeReported:false},{cNoTradeReported:undefined}])
    assert.equal(gap(change),'IV unavailable');
  assert.equal(web.missingAtmIv({atm:28150,chain:[{...node,uCallIv:12.9}]}),'');
}
assert.equal(web.missingAtmIv({atm:50000,chain:[{k:50000,uPutIv:21.17,uCallIv:0}]}),'ATM call IV unavailable');
assert.equal(web.missingAtmIv({atm:50000,chain:[{k:50000}]}),'No positive ATM call or put IV');
// Pair one selected expiry with completed HV and anchor both means at that close.
const previousRisk = {...close(prior,21.278,16.365),h20:18.173};
web.REAL_HISTORICAL_1Y.NIFTY = [previousRisk, close(day,98,99)];
const days = [close('2026-11-30',19,12), previousRisk, close(day,98,99)];
const selectedRisk = {...riskItem, expiry:'2026-12-08',brokerAtmIv:14.55};
const riskCells = () => Array.from(element('regimeHorizonTableBody').innerHTML.matchAll(/text-right">([^<]+)<\/td><\/tr>/g), m=>m[1]);
const renderRisk = (item, rows) => web.renderRealizedVolatility(rows,web.tableVolatilityReading(item,rows));
renderRisk(selectedRisk, days);
assert.deepEqual(riskCells(), ['-6.73 pp','-3.62 pp','-1.81 pp','0.37 pp','0.37 pp']);
assert.equal(element('regimeRiskAsOf').textContent,'HV through 1 Dec');
assert.equal(element('regimeRiskCapture').textContent,'8 Dec expiry · IV 14.55% at 13:53 IST, 2 Dec');
for (const partial of [{brokerAtmIv:null}, {sessionDate:prior}, {ivCapturedAt:null}]) {
  renderRisk({...selectedRisk,...partial}, days);
  assert.deepEqual(riskCells(), Array(5).fill('—'));
}
web.REAL_HISTORICAL_1Y.NIFTY = [];
web.window.VL_PUBLIC_STATE.forecasts.NIFTY = {closing_risk:{...bankClose,hv20:22}};
web.window.VL_PUBLIC_STATE.forecast_update = {generated_at:day+'T14:00:00+05:30'};
renderRisk(selectedRisk, []);
assert.deepEqual(riskCells(), Array(5).fill('—'), 'a later publication cannot supply an earlier comparison');
web.window.VL_PUBLIC_STATE.forecast_update.generated_at = day+'T12:00:00+05:30';
renderRisk(selectedRisk, []);
assert.equal(riskCells()[1], '-7.45 pp');
delete web.window.VL_PUBLIC_STATE;
const observation={iv:20,ivSource:'Upstox option_greeks.iv',snapshotId:'2026-11-12T09:30:00Z',expiry:'2026-11-17',atm:25000,markSource:'paired_book_mid',markAt:'2026-11-12T09:30:00Z',cQuoteAt:'2026-11-12T09:30:00Z',pQuoteAt:'2026-11-12T09:30:00Z'};
assert.equal(web.observedIv(observation),20);
for(const field of ['ivSource','snapshotId','expiry','atm']) assert.equal(web.observedIv({...observation,[field]:null}),null);
assert.equal(web.observedIv({...observation,ivSource:'realized-volatility proxy'}),null);
assert.equal(web.observedIv({...observation,snapshotId:'not-a-date'}),null);
let stats=web.distribution([null,10,20,30,40,NaN],5,'%');
assert.equal(stats.count,4); assert.equal(stats.med,'25.00%'); assert.equal(stats.mean,'25.00%'); assert.equal(stats.p,'0%');
assert.equal(web.distribution([10,10],10,'%').z,'—');
assert.equal(web.distribution([],10,'%').p,'—');

assert.equal(web.forwardInterval(null,{iv:20,dte:7}).vol,null);
assert.equal(web.forwardInterval({iv:20,dte:7},{iv:20,dte:14}).vol,20);
assert.equal(web.forwardInterval({iv:20,dte:7},{iv:10,dte:14}).slope,'Inverted');
assert.equal(web.forwardInterval({iv:20,dte:1},{iv:10,dte:4}).vol,0);
for(const bad of [{iv:null,dte:14},{iv:0,dte:14},{iv:20,dte:7}])
  assert.equal(web.forwardInterval({iv:20,dte:7},bad).vol,null);

const lastObservation = {sessionDate:'2026-11-12',ivCapturedAt:'2026-11-12T15:40:05+05:30'};
const chain=Array.from({length:21},(_,i)=>({k:24500+50*i,cKey:"C"+i,pKey:"P"+i,cLtp:100,pLtp:100,uCallIv:i===10?21:20,uPutIv:i===10?23:20}));
web.marketCatalog={NIFTY:[{...lastObservation,atm:25000,spot:25000,syn:25000,dte:1,expiry:'2026-11-17',chain,iv:20,brokerAtmIv:22,
  hv10:null,hv20:15,hv30:15,intraday:[{...observation,t:'09:15',strad:200,snapshotId:'2026-11-12T03:45:00Z'},{...observation,t:'11:30',iv:null,strad:null,snapshotId:'2026-11-12T06:00:00Z'},{...observation,t:'13:30',iv:19,strad:160,snapshotId:'2026-11-12T08:00:00Z'}]}]};
// A year boundary changes neither the three-month window nor the identity of a live row.
{
  const desk = vm.runInContext('createEodDesk({})',web);
  desk.setChains({schema:1,indices:{NIFTY:{spot:100,day:'2025-12-01',as_of:'2025-12-01T15:30:00+05:30',
    contracts:Object.fromEntries(['2025-12-09','2025-12-30','2026-01-27','2026-02-24','2026-03-31'].map(d=>[d,{}]))}}});
  const quoted={expiry:'2025-12-30',brokerAtmIv:15};
  const rows=desk.withContractMonths('NIFTY',[quoted],'2025-12-02');
  assert.deepEqual(Array.from(rows,r=>r.expiry),['2025-12-09','2025-12-30','2026-01-27','2026-02-24']);
  assert.equal(rows[1],quoted);
  assert(rows[3].catalogueOnly);
}
const eodFixture = {NIFTY:[
  ['2022-11-14',16,'dhan_historical'],['2026-11-09',20,'upstox_live'],['2026-11-12',22,'upstox_live']
], BANKNIFTY:[['2026-11-11',11,'upstox_live']]};
web.window.VL_PUBLIC_STATE = {};
web.eod.setHistory({schema:1,source:'Dhan closing-minute IV',series:eodFixture,
  listed:{NIFTY:['2026-11-17','2025-01-02','2026-11-10'],BANKNIFTY:['2026-11-17'],FINNIFTY:['2026-11-24']}});
web.REAL_HISTORICAL_1Y={NIFTY:[{...observation,d:'2026-11-09',l:'09 Nov',hvCloseDate:'2026-11-09',h10:12,h30:14},
  {d:'2026-11-11',l:'11 Nov',iv:null,hvCloseDate:'2026-11-09',h10:12,h30:14},
  {...observation,d:'2026-11-12',l:'12 Nov',hvCloseDate:'2026-11-12',iv:22,h10:13,h30:15}]};
web.renderTab1Regime();
assert.deepEqual(Array.from(web.regimeChart.data.datasets[0].data).slice(-3),[20,null,22]);
const holidayRows = [{d:'2026-10-19',hvCloseDate:'2026-10-19'},{d:'2026-10-20',iv:12},
  {d:'2026-10-21',hvCloseDate:'2026-10-21'},{d:'2026-10-22',iv:16,h30:12,hvCloseDate:'2026-10-21'}];
assert.deepEqual(Array.from(web.regimePlotRows(holidayRows,[]),row=>row.d),['2026-10-19','2026-10-21']);
assert.deepEqual(Array.from(web.regimeChart.data.datasets[1].data).slice(-3),[12,null,13]);
assert.equal(web.regimeChart.data.datasets[0].spanGaps,true);
assert(web.regimeChart.data.datasets.slice(1).every(ds => ds.spanGaps === false));
assert.match(element('regimeCoverage').textContent,/IV gaps/);
assert(element('regimeRankTableBody').innerHTML.includes('22.00%'),'Latest recorded IV comes from history, not an older selected snapshot');
assert.doesNotMatch(element('regimeRankTableBody').innerHTML,/\d{4}-\d{2}-\d{2}|\d{2}:\d{2} IST/);
assert.match(element('regimeHistoryDates').textContent,/2026-11-12$/);
const historyRows = web.REAL_HISTORICAL_1Y.NIFTY;
assert(!html.includes('Calibrated ATM IV observations'));
assert(!html.includes('id="surfaceChart"'));
const auditRow = name => element('regimeRankTableBody').innerHTML.split('<tr').find(row=>row.includes(name));
assert.match(auditRow('ATM IV'), /22\.00%/);
assert.match(element('regimeSampleDetail').textContent,/ATM IV uses 1 prior closes/);
{
  const capture = {date:'2026-11-11', expiry:'2026-11-17', atm_iv_pct:14.16,
    chain_at:'2026-11-11T15:39:43+05:30', available_at:'2026-11-11T15:39:45+05:30'};
  const surface = {final_minute_observations:[capture]};
  web.window.VL_PUBLIC_STATE.surface_history = {NIFTY:surface};
  const closingStats = element('regimeRankTableBody').innerHTML;
  web.renderTab1Regime();
  assert.deepEqual(Array.from(web.regimeChart.data.datasets, ds => ds.label), ['ATM IV (%)','HV10 (%)','HV30 (%)']);
  assert(!web.regimeChart.data.datasets[0].data.includes(14.16));
  assert(!element('regimeCoverage').textContent.includes('Diamonds'));
  assert.equal(element('regimeRankTableBody').innerHTML,closingStats);
  surface.eod_observations = [{...capture, atm_iv_pct:15}];
  web.renderTab1Regime();
  assert.equal(web.regimeChart.data.datasets.length,3);
  assert(web.regimeChart.data.datasets[0].data.includes(15));
  delete web.window.VL_PUBLIC_STATE.surface_history;
  web.renderTab1Regime();
}
const ivHistory = eodFixture.NIFTY;
function addDay(day, iv, h10, h30) {
  ivHistory.push([day,iv,'dhan_historical']);
  historyRows.push({d:day,hvCloseDate:day,h10,h30});
}
addDay('2024-12-31',90,80,70);
addDay('2025-01-01',10,8,9);
web.renderTab1Regime();
assert.equal(element('regimeHistoryDates').textContent,'2025-01-01 – 2026-11-12');
for (const [metric, median] of [['ATM IV','15.00%'],['HV10','10.00%'],['HV30','11.50%'],['IV − HV30','3.50 pp']]) {
  const cells = Array.from(auditRow(metric).matchAll(/<td[^>]*>(.*?)<\/td>/g), match => match[1]);
  assert.deepEqual(cells.slice(2),['100%',median],metric+' displays only the percentile and median after the latest value');
}
historyRows.splice(-2); ivHistory.splice(-2); web.renderTab1Regime();
const dated = d => ({d, dailyIv:15,ivExpiry:'2027-03-02'});
{
  const row={d:'2026-11-26',h30:12.34,dailyIv:15,rollingClose:true};
  for (const ivExpiry of [undefined,null,'','2026-11-25','2026-11-26','2026-11-31','invalid']) {
    const [sample]=web.recordedDistributionRows([{...row,ivExpiry}],null);
    assert.equal(sample.dailyIv,null);
    assert.equal(sample.h30,12.34);
    assert.equal(row.dailyIv,15);
  }
  assert.equal(web.recordedDistributionRows([{...row,ivExpiry:'2026-12-29'}],null)[0].dailyIv,15);
  const seed=vm.runInContext('createEodDesk({})',web);
  seed.setHistory({schema:1,source:'Dhan closing-minute IV',series:{NIFTY:[['2026-11-26',15]]},
    listed:{NIFTY:['2026-12-29','2026-11-31','2026-12-01']}});
  assert.equal(seed.history('NIFTY')[0][3],'2026-12-01');
}
const boundary = ['2025-02-27','2025-02-28','2027-02-28'].map(dated);
assert.deepEqual(Array.from(web.recordedDistributionRows(boundary,null),r=>r.d),['2025-02-28','2027-02-28']);
assert.deepEqual(Array.from(web.recordedDistributionRows(boundary,'2027-03-01'),r=>r.d),['2027-02-28']);
assert.equal(web.recordedDistributionRows([dated('2024-12-31')],null).length,0);
const archived = {...observation, d:'2026-11-12', archiveFile:'2026-11-12_snapshot_150000_complete.json.gz'};
const priorClose = {d:'2026-11-11', hvCloseDate:'2026-11-11', h30:13};
const fallback = web.regimePlotRows([priorClose,archived],[]).at(-1);
assert.equal(fallback.dailyIv,20);
assert.equal(fallback.spreadRisk.h30,13);
assert.match(fallback.archiveLabel,/15:00 IST/);
assert.equal(web.regimePlotRows([archived],[[archived.d,22,'upstox_close']]).at(-1).dailyIv,22);
// Freeze the calendar universe before looking at the available broker marks.
// Reproduce the 24 December 2026 public MIDCPNIFTY sensitivity, without
// changing the front distribution or estimating any missing observation.
{
  const original=web.Date;
  web.Date=class extends Date {static now(){return Date.parse('2026-12-26T12:00:00+05:30');}};
  const broker=vm.runInContext('createEodDesk({})',web);
  const seed=require('../../docs/eod-iv-history.json');
  broker.setHistory(seed);
  const window=schedule.history([{d:'2025-12-04'},{d:'2026-11-22'}]);
  assert.equal(window.length,239);
  const dte=(d,e)=>(Date.parse(e)-Date.parse(d))/86400000;
  for (const [sym,count] of Object.entries({NIFTY:238,BANKNIFTY:239,SENSEX:237,FINNIFTY:134,MIDCPNIFTY:205})) {
    const observations=new Map(broker.history(sym).map(x=>[x[0],x]));
    const dates=window.map(({d})=>({d,days:dte(d,seed.listed[sym].find(e=>e>d))}));
    assert(dates.every(r=>r.days>0));
    assert.equal(dates.filter(r=>observations.has(r.d)).length,count);
    if (sym==='FINNIFTY'||sym==='MIDCPNIFTY') {
      const counts=[[1,7],[8,14],[15,21],[22,40]].map(([lo,hi])=>{
        const eligible=dates.filter(r=>lo<=r.days&&r.days<=hi);
        return [eligible.filter(r=>observations.has(r.d)).length,eligible.length];
      });
      assert.deepEqual(counts,sym==='FINNIFTY'?[[46,55],[34,57],[27,60],[27,67]]:[[53,55],[53,57],[54,60],[45,67]]);
    }
  }
  // Public index-research.json, 24 December release. Availability times
  // are preserved separately from the dates of the completed daily closes.
  const recent=[
    ['07',18.045,13.7003,'10:15:33.077000+00:00'],['08',17.555,13.6313,'10:15:30.077000+00:00'],
    ['09',17.34,13.6897,'10:15:29.496000+00:00'],['10',17.240000000000002,14.032,'10:15:29.963000+00:00'],
    ['11',17.72,13.9871,'10:15:29.106000+00:00'],['14',18.215,13.1576,'10:15:28.994000+00:00'],
    ['15',17.37,12.7837,'10:15:30.091000+00:00'],['16',17.155,12.4418,'10:15:29.376000+00:00'],
    ['17',16.14,12.1578,'15:45:39.096000+05:30'],['18',14.11,11.4054,'15:45:38.531000+05:30'],
    ['21',14.725000000000001,12.2842,'15:45:38.273000+05:30'],['22',13.649999999999999,12.608,'15:45:38.444000+05:30'],
    ['23',12.15,12.6008,'15:45:37.279000+05:30'],['24',11.07,12.5419,'15:45:39.324000+05:30']
  ];
  const sym='MIDCPNIFTY', day='2026-12-24';
  const eod_observations=recent.map(([d,atm_iv_pct,,time])=>({date:'2026-12-'+d,expiry:'2026-12-29',
    atm_iv_pct,available_at:'2026-12-'+d+'T'+time}));
  const native=require('../../docs/index-research.json').indices[sym].series.filter(x=>x[0]<='2026-12-03')
    .map(([d,,,,h30])=>close(d,null,h30)).concat(recent.map(([d,,h30])=>close('2026-12-'+d,null,h30)));
  const series=web.regimePlotRows(native,broker.history(sym,{eod_observations}));
  const reading={market:{day,isOpen:false},quoteDay:day,riskDay:day,risk:{h30:12.5419},recordedIv:11.07,spreadIv:11.07};
  const prior=web.recordedDistributionRows(series,null).filter(pt=>pt.d<day&&Number.isFinite(pt.dailyIv));
  const near=prior.filter(pt=>dte(pt.d,pt.ivExpiry)<=7);
  for(const [rows,n,pct] of [[prior,218,23.3945],[near,55,34.5455]]){
    const spreads=rows.map(pt=>web.observedSpread(pt.dailyIv,pt.h30));
    assert.equal(spreads.length,n);
    assert(spreads.every(Number.isFinite));
    const current=web.observedSpread(reading.recordedIv,reading.risk.h30);
    const rank=100*spreads.reduce((r,x)=>r+(x<current?1:x===current?.5:0),0)/n;
    assert.equal(+rank.toFixed(4),pct);
    assert.equal(web.distribution(spreads,current,' pp').p,Math.round(pct)+'%');
  }
  web.renderVolatilityDistribution(series,reading);
  const caption=element('regimeSample');
  assert.match(caption.title,/IV and spread · Dhan 205 · Upstox 13/);
  assert.match(caption.title,/218 prior closes from 2025-12-04 to 2026-12-23 .*55 had 1–7 calendar days/);
  assert.equal(element('regimeSampleDetail').textContent,caption.title);
  assert.match(html,/aria-describedby="regimeSampleDetail"/);
  assert.match(auditRow('IV − HV30'),/>23%</);
  // Overlap takes Upstox once. A missing HV30 affects only the spread.
  const overlap={...eod_observations[0],date:'2025-12-04',expiry:'2025-12-30'};
  const marks=broker.history(sym,{eod_observations:[overlap,...eod_observations]});
  assert.equal(marks.filter(x=>x[0]===overlap.date).length,1);
  assert.equal(marks.find(x=>x[0]===overlap.date)[2],'upstox_close');
  marks.push(['2026-12-04',99,'NSE closing prices (Black-76)','2026-12-29']);
  const partial=web.regimePlotRows(native.filter(r=>r.d!==overlap.date),marks);
  web.renderVolatilityDistribution(partial,reading);
  assert.match(caption.title,/IV · Dhan 204 · Upstox 14 .*Spread · Dhan 204 · Upstox 13/);
  assert.match(caption.title,/Spread uses 217 prior closes/);
  web.renderVolatilityDistribution(partial,{...reading,vsFront:true});
  assert.doesNotMatch(caption.title,/Dhan|Upstox/);
  assert.equal(element('regimeRankTableBody').innerHTML.match(/No front rank/g).length,2);
  web.Date=original;
}
// During trading the selected contract drives both tables. Each capture uses the same prior closes.
{
  const originalClock=vm.runInContext('Date',web), originalDay=web.window._simulatedNowIST, originalCatalogue=web.marketCatalog;
  const today='2026-11-13', stamp=today+'T11:05:00+05:30';
  web.window._simulatedNowIST=stamp;
  web.Date=class extends Date {static now(){return Date.parse(stamp)}};
  const front={expiry:'2026-11-17',sessionDate:today,ivCapturedAt:stamp,brokerAtmIv:17.42};
  const second={...front,expiry:'2026-11-24',brokerAtmIv:25};
  web.marketCatalog={NIFTY:[front,second]};
  function cells(name) {
    return Array.from(auditRow(name).matchAll(/<td[^>]*>(.*?)<\/td>/g),m=>m[1]);
  }
  web.renderTab1Regime();
  const live=cells('ATM IV');
  assert.equal(live[1],'17.42%');
  assert.match(element('regimeRiskCapture').textContent,/11:05 IST, 13 Nov/);
  assert.doesNotMatch(element('regimeRankTableBody').innerHTML,/11:05 IST|13 Nov|2026-11-/);
  assert.deepEqual(live.slice(2),['0%','21.00%']);
  assert.match(cells('IV − HV30')[1],/2\.42 pp/);
  assert.equal(riskCells()[2],'2.42 pp');
  assert.equal(cells('HV30')[1],'15.00%');
  assert.match(element('regimeRiskAsOf').textContent,/12 Nov/);
  assert.equal(web.regimeChart.data.datasets[0].data.at(-1),17.42);
  assert.equal(web.regimeChart.data.datasets[1].data.at(-1),null);
  web.activeExpiryIdx=1;web.renderTab1Regime();
  assert.match(cells('ATM IV')[1],/25\.00%/);
  assert.deepEqual(cells('ATM IV').slice(2),['No front rank','—']);
  assert.match(cells('IV − HV30')[1],/10\.00 pp/);
  assert.equal(riskCells()[2],'10.00 pp');
  second.brokerAtmIv=24;web.renderTab1Regime();
  assert.match(cells('IV − HV30')[1],/9\.00 pp/);
  web.window._simulatedNowIST=today+'T17:00:00+05:30';web.renderTab1Regime();
  assert.equal(cells('ATM IV')[1],'24.00%');
  assert.match(element('regimeRiskCapture').textContent,/24 Nov expiry .*11:05 IST/);
  assert.equal(web.regimeChart.data.datasets[0].data.at(-1),22,'Do not join a deferred expiry to front history');
  web.activeMetric='spread';web.renderTab1Regime();
  assert.notEqual(web.regimeChart.data.datasets[0].data.at(-1),9);
  assert.deepEqual(cells('IV − HV30').slice(2),['No front rank','—']);
  web.activeMetric='levels';web.window._simulatedNowIST=stamp;
  for(const invalid of [{eod:true,eodAtmIv:19},{brokerAtmIv:null},{ivCapturedAt:'2026-11-12T15:40:00+05:30',sessionDate:'2026-11-12'},
      {ivCapturedAt:today+'T11:06:00+05:30'}]){
    web.marketCatalog.NIFTY[1]={...second,...invalid};web.renderTab1Regime();
    assert.equal(cells('ATM IV')[1],'—');
    assert.match(element('regimeRiskCapture').textContent,/Awaiting broker IV/);
    assert.match(cells('IV − HV30')[1],/—/);
    assert.equal(riskCells()[2],'—');
    assert.deepEqual(cells('ATM IV').slice(2),['No front rank','—']);
  }
  // The auto-rolled first selectable contract can differ from the
  // historical front, even though no manual selection was made.
  const previousSurface=web.window.VL_PUBLIC_STATE.surface_history;
  web.window.VL_PUBLIC_STATE.surface_history={NIFTY:{eod_observations:[{
    date:today,expiry:front.expiry,atm_iv_pct:16.25,available_at:stamp,quote_at:stamp
  }]}};
  web.window._simulatedNowIST=today+'T17:00:00+05:30';
  web.Date=class extends Date {static now(){return Date.parse(today+'T17:00:00+05:30')}};
  web.marketCatalog={NIFTY:[{...second,ivCapturedAt:today+'T15:40:00+05:30',brokerAtmIv:14.5}]};
  web.activeExpiryIdx=0;
  web.renderTab1Regime();
  assert.equal(web.regimeChart.data.datasets[0].data.at(-1),16.25);
  assert.equal(cells('ATM IV')[1],'14.50%');
  assert.equal(cells('ATM IV')[2],'No front rank');
  assert.equal(cells('IV − HV30')[2],'No front rank');
  assert.notEqual(cells('HV30')[2],'No front rank');
  assert.match(element('regimeCoverage').textContent,/History · 17 Nov .*Selected · 24 Nov/);
  web.window.VL_PUBLIC_STATE.surface_history=previousSurface;
  web.activeExpiryIdx=0;web.marketCatalog=originalCatalogue;web.Date=originalClock;
  web.window._simulatedNowIST=originalDay;web.renderTab1Regime();
}
const ranks = element('regimeRankTableBody').innerHTML;
for (const [range, expected] of [['1Y',[20,22]],['10D',[20,22]]]) {
  web.activeRange=range;web.renderTab1Regime();
  const sets = web.regimeChart.data.datasets;
  assert.deepEqual(Array.from(sets,ds=>ds.label),['ATM IV (%)','HV10 (%)','HV30 (%)']);
  assert.deepEqual(Array.from(sets[0].data).filter(Number.isFinite),expected);
  if (range === '10D') assert.equal(sets[0].data.length,10);
  assert(!/Dhan|Upstox/.test(element('regimeCoverage').textContent));
  assert.equal(element('regimeRankTableBody').innerHTML,ranks);
}
{
  const original=web.Date;
  web.Date=class extends Date {static now(){return Date.parse('2026-12-17T20:00:00+05:30')}};
  const desk=vm.runInContext('createEodDesk({clock:expiryClock,black:black76Greeks,blackIv:black76IvDec})',web);
  for(const [symbol,date,expiry,iv,next,rolled] of [
    ['NIFTY','2026-12-14','2026-12-15',18.66,'2026-12-22',14.71],
    ['SENSEX','2026-12-16','2026-12-17',16.19,'2026-12-24',14.80]]){
    const stamp=date+'T15:45:00+05:30';
    const marks=desk.history(symbol,{eod_observations:[{date,expiry,quote_at:stamp,available_at:stamp,atm_iv_pct:iv}]});
    const pt=web.regimePlotRows([],marks).at(-1);
    assert.deepEqual([pt.ivExpiry,pt.markAt,pt.dailyIv],[expiry,stamp,iv]);
    assert.notEqual(pt.dailyIv,rolled);
    assert.notEqual(pt.ivExpiry,next);
  }
  web.Date=original;
}
const beforeRollHistory = web.regimePlotRows([], [['2026-10-26',16,'dhan_historical'], ['2026-11-12',22,'upstox_live']]);
const beforeRolledQuote = web.regimeLookback(beforeRollHistory, '10D', '2026-11-16');
assert.equal(beforeRolledQuote.length,9);
assert.equal(beforeRolledQuote.at(-1).d,'2026-11-13');
assert.equal(beforeRolledQuote.at(-1).dailyIv,undefined,'Missing session before the rolled quote stays empty');
web.activeRange='1M';
eodFixture.NIFTY = [['2026-11-09',20,'upstox_live']];
historyRows[2].iv=99;
web.renderTab1Regime();
assert.deepEqual(Array.from(web.regimeChart.data.datasets[0].data),[20,null,22]);
assert(element('regimeCoverage').textContent.includes('IV gaps'));
assert(!auditRow('ATM IV').includes('99.00%'));
web.window.VL_PUBLIC_STATE.surface_history = {NIFTY:{close_history:{
  observed_at:'2026-11-12T15:40:07+05:30',calculated_at:'2026-12-01T12:00:00+05:30',expiry:'2026-11-17',
  norms:{'5y':{iv_minus_egarch_pp:{value:1.75,n:2,status:'insufficient_history'}}}
}}};
web.renderCloseComparison();
assert.match(element('closeForecastNorms').innerHTML,/1.75 pp/);
web.activeSymbol='BANKNIFTY';web.renderTab1Regime();
assert.deepEqual(Array.from(web.regimeChart.data.datasets[0].data),[11]);
eodFixture.FINNIFTY = [['2026-11-09',12],['2026-11-11',14],['2026-11-12',13]];
web.window.VL_PUBLIC_STATE.atm_iv_history = {FINNIFTY:['2026-11-09','2026-11-10','2026-11-11','2026-11-12']
  .map(day=>[day,20,'dhan_historical'])};
web.marketCatalog.FINNIFTY=[{...lastObservation,expiry:'2026-11-24',brokerAtmIv:13}];
web.activeSymbol='FINNIFTY';web.renderTab1Regime();
const finCells = Array.from(auditRow('ATM IV').matchAll(/<td[^>]*>(.*?)<\/td>/g), m=>m[1]);
assert.deepEqual(finCells.slice(2),['50%','13.00%'],'FINNIFTY percentile uses strictly prior closing IV observations');
web.activeSymbol='NIFTY';web.activeMetric='spread';web.renderTab1Regime();
assert.deepEqual(Array.from(web.regimeChart.data.datasets[0].data),[6,null,7]);
assert(web.regimeChart.data.datasets.slice(0,2).every(ds => ds.spanGaps === true));
assert(!auditRow('IV − HV30').includes('84.00'));
web.marketCatalog.NIFTY.push({...web.marketCatalog.NIFTY[0],expiry:'2026-12-29',dte:43,iv:25,brokerAtmIv:null,
  atm:25000,chain:[{k:25000,uCallIv:0,uPutIv:21.17}]});
web.renderTab2Term();
assert.equal(web.termChart.options.scales.x.type,'linear');
assert.equal(web.termChart.data.datasets.length,2);
assert.equal(web.termChart.data.datasets[0].pointValueLabels,'iv');
assert.equal(web.termChart.options.scales.x.ticks.callback(47),'2026-12-29');
assert.equal(web.termChart.data.datasets[0].data[1].y,null,'model IV cannot replace missing broker ATM IV');
assert.equal(web.termChart.data.datasets[0].data[1].x,47);
assert.equal(web.termChart.data.datasets[1].data[0].y,null,'Missing forecast cannot be replaced by broker IV');
web.window.VL_PUBLIC_STATE = {forecastObservedAt:Date.parse('2026-11-11T16:20:00+05:30'),
  forecast_update:{generated_at:'2026-11-11T16:00:00+05:30'},
  forecasts:{NIFTY:{expiries:[{expiry:'2026-11-17',as_of:'2026-11-11T15:40:00+05:30',training_through:'2026-11-11',sessions:4,egarch:17,ewma:16}]}}};
web.renderTab2Term();
assert.equal(web.termChart.data.datasets[1].data[0].y,17);
const comparisonBody = element('expiryComparisonBody');
assert.equal((comparisonBody.innerHTML.match(/<td/g) || []).length,14);
assert.equal((comparisonBody.innerHTML.match(/data-compare-expiry=/g) || []).length,2);
assert.equal((comparisonBody.innerHTML.match(/aria-current="true"/g) || []).length,1);
assert.match(comparisonBody.innerHTML,/17.00%/);
assert.match(comparisonBody.innerHTML,/Forecast pending/);
assert.match(element('termForecastSource').textContent,/1\/2 ATM IVs .*1\/2 forecasts .*single point/);
assert.equal(element('termVintage').textContent,'EGARCH at quote · Trained through 2026-11-11');
web.marketCatalog.NIFTY.push({...web.marketCatalog.NIFTY[1],expiry:'2027-01-05',sessionDate:'2026-11-12',dte:null});
web.renderTab2Term();
assert.match(element('termForecastSource').textContent,/1\/3 forecasts .*2027 calendar pending/);
assert.match(comparisonBody.innerHTML,/54d.*2027 calendar pending/);
assert.equal(web.termChart.data.datasets[1].data[2].y,null);
const references = web.window.VL_PUBLIC_STATE.forecasts.NIFTY.expiries;
references.push({expiry:'2027-01-05',as_of:'2026-11-11T15:40:00+05:30',training_through:'2026-11-11',
  status:'Ready',calendar_status:'Estimated weekday horizon',estimated_egarch:16.25,estimated_sessions:37});
web.renderTab2Term();
assert.match(comparisonBody.innerHTML,/16\.25%.*37 est\. sessions/);
assert.match(element('termForecastSource').textContent,/2\/3 forecasts .*1 with estimated sessions/);
assert.equal(web.termChart.data.datasets[1].data[2].y,16.25);
assert.equal(web.termChart.data.datasets[1].pointStyle[2],'triangle');
assert.equal(web.termChart.data.datasets[0].data[2].y,null);
references.pop();
web.marketCatalog.NIFTY.pop();
web.renderTab2Term();
assert.match(comparisonBody.innerHTML,/2026-12-29[\s\S]*?ATM call IV unavailable/);
assert.match(comparisonBody.innerHTML,/22\.00%/);
assert.equal(element('termQuoteTime').textContent,'IV marks · 12 Nov 2026 · 15:40:05 IST');
assert.doesNotMatch(comparisonBody.innerHTML,/15:40:05/);
{
  const second = web.marketCatalog.NIFTY[1];
  const checkCapture = (ivCapturedAt, sessionDate = second.sessionDate) => {
    web.marketCatalog.NIFTY[1] = {...second,sessionDate,ivCapturedAt};
    web.renderTab2Term();
    return element('termQuoteTime').textContent;
  };
  assert.equal(checkCapture('2026-11-12T10:10:08Z'),'IV marks · 12 Nov 2026 IST');
  assert.match(comparisonBody.innerHTML,/22\.00%.*15:40:05.*15:40:08/);
  assert.equal(checkCapture('2026-11-11T15:40:05+05:30','2026-11-11'),'');
  assert.match(comparisonBody.innerHTML,/15:40:05 IST, 12 Nov 2026.*15:40:05 IST, 11 Nov 2026/);
  assert.equal(checkCapture('2026-11-11T15:40:05+05:30'),'');
  assert.match(comparisonBody.innerHTML,/Awaiting capture/,'Reject a quote that contradicts the recorded session date');
  assert.equal(checkCapture(null),'');
  assert.match(comparisonBody.innerHTML,/15:40:05 IST, 12 Nov 2026.*Awaiting capture/);
  web.marketCatalog.NIFTY[1] = second;
  web.renderTab2Term();
}
assert(!html.includes('id="termMainTableBody"'));
assert.doesNotMatch(comparisonBody.innerHTML,/0\.000133/);
const listedMark = {fut:24012.5, syn:24001.25, modelDecision:{source:'listed_future'},
  futureBook:{fQuoteAt:'2026-11-12T15:39:58+05:30'}};
assert.match(web.termForwardMark(listedMark),/^24012\.5.*Listed · 15:39 IST/);
assert.match(web.termForwardMark({...listedMark,modelDecision:{source:'synthetic_forward'}}),/^24001\.3.*Synthetic/);
assert.equal(web.termForwardMark({fut:24999, syn:NaN, modelDecision:{source:'unavailable'}}),'—');
assert.match(web.termForwardMark({fut:24999, closeLabel:'Last capture', kind:'Monthly'}),/^24999\.0.*Listed LTP/);
assert.equal(web.termForwardMark({fut:24999, closeLabel:'Last capture', kind:'Weekly'}),'—');

// Phase 1/2: minute-accurate 0DTE clock, expiry roll window and positional gate.
const minutesClock = web.expiryClock('2026-11-17','2026-11-17T08:35:00Z'); // 14:05 IST
assert.equal(minutesClock.is0Dte,true);
assert.equal(minutesClock.rawCalendarDays,0);
assert.equal(minutesClock.minsLeft,95);
assert.equal(minutesClock.tCal,95/525600);
assert.equal(minutesClock.tVol,95/(245*375));
assert.equal(minutesClock.closeMins,940,'Close must come from the exchange calendar');
assert.equal(web.expiryClock('2026-11-17','2026-11-16T09:30:00Z').is0Dte,false);
assert.equal(web.expiryClock('2026-11-17','2026-11-16T09:30:00Z').rawCalendarDays,1);
assert.equal(web.expiryClock('2026-11-17','2026-11-16T09:30:00Z').tCal,(1480/1440)/365);
for (const [asOf, session] of [
  ['2026-12-02T15:39:59+05:30','2026-12-02'], ['2026-12-02T15:40:00+05:30','2026-12-03'],
  ['2026-12-07T15:44:59+05:30','2026-12-07'], ['2026-12-07T15:45:00+05:30','2026-12-08'],
  ['2026-11-06T15:40:00+05:30','2026-11-08'], ['2026-11-07T12:00:00+05:30','2026-11-08'],
  ['2026-11-08T15:39:59+05:30','2026-11-08'], ['2026-11-08T15:40:00+05:30','2026-11-09'],
  ['2026-11-10T12:00:00+05:30','2026-11-11'],
]) assert.equal(web.researchSessionDay(asOf),session);
assert.equal(web.expiryClock('2026-12-29','2026-12-29T15:30:01+05:30').tVol,0);
web.deskSessionDay='2026-11-17';
web.Date = class extends Date {static now(){return Date.parse('2026-11-17T10:00:00+05:30')}};

// The dedicated expiry desk keeps the current contract. Research has already rolled.
web.window.VL_PUBLIC_STATE={forecasts:{}};
web.marketCatalog={NIFTY:[
  {expiry:'2026-11-17',kind:'Weekly',sessionDate:'2026-11-17',ivCapturedAt:'2026-11-17T09:16:00+05:30',dte:.05,spot:25000,atm:25000,syn:25000,
    brokerAtmIv:24,chain:[],iv:24},
  {expiry:'2026-11-24',kind:'Weekly',sessionDate:'2026-11-17',ivCapturedAt:'2026-11-17T09:16:00+05:30',dte:6,spot:25000,atm:25000,syn:25000,
    brokerAtmIv:14,chain:[],iv:14}]};
web.renderTab2Term();
assert.deepEqual(Array.from(web.termChart.data.datasets[0].data,p=>p.y),[14]);
assert.equal(web.termChart.data.datasets.length,2);
assert(!comparisonBody.innerHTML.includes('2026-11-17'));
assert(comparisonBody.innerHTML.includes('2026-11-24'));
assert.match(comparisonBody.innerHTML,/Weekly · 7d.*25000\.0.*Synthetic/);

// A verified mark in the rolled contract drives the chart endpoint and the latest IV row.
web.marketCatalog.NIFTY[0].sessionDate='2026-11-16';
web.marketCatalog.NIFTY[0].expiry='2026-11-16';
const rolledRow = web.marketCatalog.NIFTY[1];
web.Date = class extends Date {static now(){return Date.parse('2026-11-17T09:15:00+05:30')}};
rolledRow.sessionDate='2026-11-16';
rolledRow.spotQuoteAt=rolledRow.ivCapturedAt = '2026-11-16T15:40:04+05:30';
web.activeExpiryIdx=1;web.activeMetric='levels';
web.renderTab1Regime();
assert.match(web.regimeChart.data.labels.at(-1),/16 Nov/);
assert.equal(web.regimeChart.data.datasets[0].data.at(-1),14);
assert.match(auditRow('ATM IV'),/14.00%/);
assert.match(auditRow('IV − HV30'),/—/);
rolledRow.ivCapturedAt = '2026-11-13T15:15:00+05:30';
// The 8 December contract is active after Monday's close and before Tuesday's first quote.
const decFront = {expiry:'2026-12-08',sessionDate:'2026-12-07',ivCapturedAt:'2026-12-07T15:45:20+05:30',brokerAtmIv:13.7};
web.activeSymbol='NIFTY';
web.marketCatalog={NIFTY:[decFront]};
for (const now of ['2026-12-07T16:00','2026-12-08T00:30','2026-12-08T09:14','2026-12-08T09:17']) {
  web.Date = class extends Date {static now(){return Date.parse(now+':00+05:30')}};
  web.deskSessionDay=web.researchSessionDay();
  web.renderTab6ZeroDteDesk();
  assert.equal(element('zerodtePreview').hidden,false);
  assert.equal(element('zerodteContractBadge').textContent,'NIFTY · 2026-12-08');
  assert.equal(element('zerodteSubtitle').textContent,'Awaiting quotes');
  assert.match(element('zerodteSessionHours').textContent,/09:15–15:30 IST/);
  assert.match(element('zerodtePriorCapture').textContent,/13.70% · 7 Dec · 15:45 IST/);
}
decFront.sessionDate='2026-12-08';
decFront.ivCapturedAt='2026-12-08T08:30:00+05:30';
web.renderTab6ZeroDteDesk();
assert.equal(element('zerodtePreview').hidden,false);
assert.equal(element('zerodtePriorCapture').textContent,'');
web.activeSymbol='BANKNIFTY';
web.marketCatalog.BANKNIFTY=[];
web.renderTab6ZeroDteDesk();
assert.match(element('zerodteContractBadge').textContent,/No listed expiry/);
web.activeSymbol='NIFTY';

// The shipped history may contain IV only with provenance; pre-capture years stay empty.
const charts = vm.runInContext('OptionsCharts',web);
const comparisonState = {forecast_update:{generated_at:'2026-11-11T15:42:00+05:30'},
  forecastObservedAt:Date.parse('2026-11-11T15:44:00+05:30'), forecasts:{NIFTY:{expiries:[{expiry:'2026-11-17',as_of:'2026-11-11T15:40:00+05:30',training_through:'2026-11-11',sessions:4,egarch:17,ewma:null}]}}};
for(const as_of of ['2026-11-11T15:39:59+05:30','2026-11-11T15:40:00','2026-11-11T15:40:01+05:30']){
  const copy=structuredClone(comparisonState);
  copy.forecasts.NIFTY.expiries[0].as_of=as_of;
  assert.equal(charts.forecast(copy,'NIFTY',{expiry:'2026-11-17'}),null);
}
const comparisonRow = {expiry:'2026-11-17',ivCapturedAt:'2026-11-11T15:45:00+05:30',brokerAtmIv:20};
assert.equal(charts.comparison(comparisonState,'NIFTY',comparisonRow).egarchGap,null);
assert.equal(charts.comparison(comparisonState,'NIFTY',{...comparisonRow,ivCapturedAt:'2026-11-12T15:45:00+05:30'}).egarchGap,null);
for (const stamp of ['2026-11-11T15:30:00+05:30','invalid']) {
  const result = charts.comparison(comparisonState,'NIFTY',{...comparisonRow,ivCapturedAt:stamp});
  assert.equal(result.egarch,null,'Unverified or post-capture forecasts cannot be plotted');
  assert.equal(result.egarchGap,null,'Future or undated forecasts cannot yield a current comparison gap');
}
assert.equal(charts.comparison(comparisonState,'NIFTY',{...comparisonRow,brokerAtmIv:null,iv:22}).egarchGap,null,'Model IV cannot fill comparison');
assert.equal(charts.comparison({},'NIFTY',comparisonRow).egarch,null);
const point = comparisonState.forecasts.NIFTY.expiries[0];
const slowFit = {...comparisonState,forecasts:{NIFTY:{expiries:[{...point,status:'PerformanceWarning'}]}}};
assert.equal(charts.comparison(slowFit,'NIFTY',{...comparisonRow,ivCapturedAt:'2026-11-12T09:30:00+05:30'}).egarch,17);
for (const [expiries,reason] of [
  [[point,point],'Duplicate forecasts'],
  [[{...point,egarch:-1}],'Model unavailable'],
  [[{...point,status:'Failed'}],'Model unavailable'],
  [[{...point,training_through:'2026-11-10'}],'Training date unverified'],
  [[{...point,calendar_status:'Provisional future holidays'}],'2026 calendar pending']
]) {
  const state = {forecasts:{NIFTY:{expiries}}};
  assert.equal(charts.comparison(state,'NIFTY',comparisonRow).reason,reason);
  assert.equal(charts.forecast(state,'NIFTY',comparisonRow),null);
}
const afterClose = {...comparisonState, forecast_update:{generated_at:'2026-11-11T17:07:00+05:30'},
  forecastObservedAt:Date.parse('2026-11-11T17:08:00+05:30')};
const atClose = {...comparisonRow, ivCapturedAt:'2026-11-11T15:40:44+05:30'};
assert.equal(charts.comparison(afterClose,'NIFTY',atClose).context,'Generated after capture');
for (const state of [afterClose, {...comparisonState, forecast_update:{}},
    {...comparisonState, forecastObservedAt:undefined},
    {...comparisonState, forecastObservedAt:Date.parse('2026-11-11T15:46:00+05:30')}]) {
  assert.equal(charts.comparison(state,'NIFTY',comparisonRow).egarchGap,null);
  assert.equal(charts.comparison(state,'NIFTY',comparisonRow).egarch,null);
}
assert.equal(charts.comparison(afterClose,'NIFTY',{...comparisonRow,ivCapturedAt:'2026-11-11T17:08:00+05:30'}).egarchGap,null);
// Friday's close must not inherit Saturday's newly generated forecast.
{
  const expiry='2026-12-29', day='2026-12-11';
  const release={training:'2026-12-10',generated_at:'2026-12-10T16:40:00+05:30',
    available_at:'2026-12-10T16:45:09+05:30',values:{[expiry]:15.3533176}};
  const archive = vm.runInContext('createEodDesk({})',web);
  archive.setChains({schema:1,indices:{},forecast_releases:{FINNIFTY:[release,
    {...release,available_at:day+'T15:46:00+05:30',values:{[expiry]:23}}]}});
  const state={forecasts:{FINNIFTY:{generated_at:'2026-12-12T08:00:00+05:30',
    expiries:[{expiry,as_of:day+'T15:45:00+05:30',training_through:day,sessions:11,egarch:16.5929225}]}}};
  const row={expiry,brokerAtmIv:18.22,ivCapturedAt:day+'T15:45:29+05:30'};
  assert.equal(charts.comparison(state,'FINNIFTY',row).egarch,null);
  const match=charts.comparison(state,'FINNIFTY',row,archive);
  assert.equal(match.egarch,15.3533176);
  assert.equal(match.training,'2026-12-10');
  assert.equal(match.context,'Available at capture');
  release.available_at=day+'T13:30:00+05:30';
  assert.equal(charts.comparison(state,'FINNIFTY',{...row,ivCapturedAt:day+'T13:29:59+05:30'},archive).egarch,null);
  assert.equal(charts.comparison(state,'FINNIFTY',{...row,ivCapturedAt:day+'T13:30:00+05:30'},archive).egarch,15.3533176);
  // On Sunday 13 December the next research session is Monday 14 December.
  // Both selectors must still use Friday's captured chain, including an
  // expiry beyond the verified calendar where a pricing DTE is unavailable.
  web.Date = class extends Date {static now(){return Date.parse('2026-12-13T10:00:00+05:30')}};
  web.deskSessionDay=web.researchSessionDay();
  web.marketCatalog.NIFTY=[{...row,expiry:'2027-01-05',kind:'Weekly',sessionDate:day,dte:NaN}];
  web.activeExpiryIdx=0;
  web.activeResTab=web.lastResearchTab='term';
  web.researchTabChoices=new Map();
  web.document.querySelector=()=>({});
  web.syncPhoneSelectors=()=>{};
  web.populateExpiryDropdown();
  web.renderTab2Term();
  assert.match(element('activeExpirySelect').innerHTML,/25 DTE/);
  assert.match(element('activeExpirySelect').innerHTML,/25D"/);
  assert.match(element('expiryComparisonBody').innerHTML,/Weekly · 25d/);
  assert.equal(web.termChart.data.datasets[0].data[0].x,25);
  web.smileChart=null;
  const leg={k:29650,cLtp:114.6,uCallIv:12.87,uCallDelta:.2383,brokerCallTheta:-7.1441,
    riskCallTheta:-11.47,cSmileIssue:'Outside book'};
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../../docs/scripts/expiry-chain.js'),'utf8'),web);
  let displayed;
  web.window.smileChainDesk={show:snap=>{displayed=snap;}};
  web.marketCatalog.NIFTY[0].atm=leg.k;
  web.marketCatalog.NIFTY[0].chain=[leg];
  web.renderTab3Smile();
  assert.equal(displayed.rows[0].callNote,'Outside book');
  assert.deepEqual([...displayed.rows[0].call],[12.87,null,null,-7.1441,.2383,null]);
  assert.equal(displayed.rows[0].callFlag,'Outside book');
  assert.equal(web.smileChart.data.datasets[0].data[2],null,'No single-leg ATM');
  leg.cSmileIssue=null;
  leg.cOi=105.25;
  leg.brokerCallGamma=.000162;
  web.renderTab3Smile();
  assert.deepEqual([...displayed.rows[0].call],[12.87,null,105250,-7.1441,.2383,.000162]);
  assert.equal(displayed.rows[0].callNote,'undated');
  leg.cTradeAt='2026-12-18T15:29:58+05:30';
  leg.snapshotId='2026-12-18T15:29:59+05:30';
  web.renderTab3Smile();
  assert.equal(displayed.rows[0].call[1],114.6);
  assert.equal(displayed.rows[0].callTrade,'Last trade 15:29:58 IST');
  Object.assign(web.marketCatalog.NIFTY[0],{spot:29650,atmEvidence:true});
  web.marketCatalog.NIFTY[0].chain=[
    {k:29500,pKey:'p0',uPutIv:19,pSmileIssue:'Old trade',uPutDelta:-.10},
    {k:29550,uPutIv:18,pSmileIssue:'Duplicate leg'},
    {k:29600,uPutIv:14,pWide:true},
    {...leg,uPutIv:13.13,cKey:'c',pKey:'p'},
    {k:29700,uCallIv:16,cSmileIssue:'Missing leg'},
    {k:29750,uCallIv:15,cSmileIssue:'No trade'},
    {k:29800,uCallIv:0,modelCallIv:14},
    {k:29850,uCallIv:12.5}
  ];
  web.renderTab3Smile();
  const series=web.smileChart.data.datasets[0];
  assert.equal(series.spanGaps,false);
  assert.deepEqual(Array.from(series.data),[19,null,13,null,null]);
  assert.equal(series.pointBackgroundColor[0],'#0c1322');
  assert.match(element('smileSource').textContent,/Indicative/);
  assert.equal(charts.smile({...web.marketCatalog.NIFTY[0],spot:29650})[0],null);
  element('smileWidth').value='3';
  web.renderTab3Smile();
  assert.equal(web.smileChart.data.datasets[0].data.length,5,'Chain window is independent of delta points');
  web.marketCatalog.NIFTY[0].atm=null;
  web.renderTab3Smile();
  assert.equal(displayed,null,'Missing ATM clears the prior strike window');
  web.Date=Date;
}
const smile = charts.smile({spot:100,atm:100,chain:[
  {k:90,uPutIv:22,uPutDelta:-.11}, {k:95,uPutIv:19,uPutDelta:-.20},
  {k:100,uCallIv:16,uPutIv:18}, {k:105,uCallIv:15,uCallDelta:.25},
  {k:110,modelCallIv:12,uCallDelta:.10}
]});
assert.deepEqual(Array.from(smile,pt=>pt?.iv ?? null),[22,null,17,15,null]);
assert.equal(smile[0].delta,-.11);
assert.equal(charts.smile({chain:[{k:100,uCallIv:13}],atm:100,spot:100})[2],null);
const base = {...observation,strad:200};
const stable = charts.straddleSeries({atm:25000,expiry:base.expiry,sessionDate:'2026-11-12',
  intraday:[base,{...base,atm:25100},{...base,expiry:'2026-11-24'},{...base,snapshotId:'2026-11-11T10:00:00Z'}]});
assert.equal(stable.length,1); assert.equal(stable[0].strad,200);
assert.equal(charts.straddleSeries({atm:25000,expiry:base.expiry,intraday:[{...base,markSource:null} ]})[0].strad,null);
assert.equal(charts.straddleSeries({atm:25000,expiry:base.expiry,intraday:[{...base,snapshotId:'invalid'}]}).length,0,'Malformed timestamp cannot crash chart');
assert.equal(charts.straddleSeries({atm:25000,expiry:base.expiry,intraday:[]}).length,0);
const sessions = vm.runInContext('TradingSessions',web);
for (const day of ['2022-01-26','2023-06-29','2024-11-20']) assert.equal(sessions.session(day),null);
for (const day of ['2024-01-20','2025-02-01']) assert.equal(sessions.session(day).endMins,930);
assert.deepEqual(Array.from(sessions.history([{d:'2026-11-06'},{d:'2026-11-12'}]),r=>r.d),
  ['2026-11-06','2026-11-08','2026-11-09','2026-11-11','2026-11-12']);
assert.equal(sessions.session('2026-11-13').endMins,940);
assert.equal(sessions.session('2027-01-05'),null);
assert(Number.isNaN(sessions.expiryMillis('2027-01-05')));
assert.equal(sessions.expiryMillis('2026-12-29'),Date.parse('2026-12-29T15:30:00+05:30'));

// Closing IV and the prior-close forecast cover different horizons.
const closeDesk = vm.runInContext('createEodDesk({})',web);
const closingItem = {expiry:'2026-11-17',sessionDate:'2026-11-13',brokerAtmIv:17,
  ivCapturedAt:'2026-11-13T15:40:22+05:30',spotQuoteAt:'2026-11-13T15:40:02+05:30'};
const receipt = {training:'2026-11-12',generated_at:'2026-11-12T19:00:00+05:30',
  available_at:'2026-11-13T09:00:00+05:30',values:{'2026-11-17':15.5}};
function checkRelease(change, row=closingItem) {
  closeDesk.setChains({schema:1,indices:{},forecast_releases:{NIFTY:[{...receipt,...change}]}});
  const result=closeDesk.comparison('NIFTY',row);
  assert(!Object.hasOwn(result,'gap'));
  return result.egarch;
}
assert.equal(checkRelease({}),15.5);
assert.equal(checkRelease({available_at:'2026-11-13T15:40:10+05:30'}),null);
assert.equal(checkRelease({training:'2026-11-11'}),null);
assert.equal(closeDesk.comparison('NIFTY',closingItem,{forecasts:{NIFTY:{expiries:[{
  expiry:closingItem.expiry, training_through:'2026-11-13', as_of:closingItem.ivCapturedAt, egarch:99
}]}}}).egarch,null,'An older close cannot borrow an unpublished or later forecast');
assert.equal(checkRelease({values:{'2026-11-24':14}}),null);
assert.equal(checkRelease({}, {...closingItem,spotQuoteAt:'2026-11-13T15:15:00+05:30'}),null);

const embedded=JSON.parse(html.match(/var REAL_HISTORICAL_1Y = (.*);/)[1]);
for(const rows of Object.values(embedded)) for(const row of rows) {
  if(row.iv!==null) {assert.equal(web.observedIv(row),row.iv);assert(row.archiveFile);}
  if(row.d<'2026-10-20') assert.equal(row.iv,null);
}
console.log('Frontend regressions passed: missing data, sourced IV, statistics, forward variance, expiry-day curves and capture times.');

require('./test_backtest_replay.cjs');
require('./test_desk_refresh.cjs');

assert.equal(charts.surface,undefined);
assert(!element('regimeHorizonTableBody').innerHTML.includes('Yang–Zhang'));
assert(!html.includes('plotly.min.js'));
assert.equal(charts.tooltipName('DTE-matched EGARCH RV (%)'),'EGARCH');
assert.equal(charts.tooltipName('Captured ATM IV · term baseline'),'IV');
const historicalCloses = JSON.parse(fs.readFileSync(path.join(__dirname,'../../docs/eod-chains.json'))).historical_atm_closes;
// 2026-11-27 close. K=25600, CE=140.55, PE=151.55, T=4/365, F=25588.992955514477.
const repairedIv = {NIFTY:13.66617335336, BANKNIFTY:16.9861869422};
const verifiedCloseIv = new Map();
{
  const previousClock = web.Date;
  web.Date = class extends Date {static now(){return Date.parse('2026-12-08T00:00:00+05:30')}};
  const desk = vm.runInContext('createEodDesk({clock:expiryClock,black:black76Greeks,blackIv:black76IvDec})',web);
  desk.setChains({schema:1,indices:{},historical_atm_closes:historicalCloses});
  for (const [symbol,expected] of Object.entries(repairedIv)) {
    const [day,iv,source] = desk.history(symbol).find(row=>row[0]==='2026-11-27');
    assert.equal(day,'2026-11-27');
    // The solver stops at a 1e-8 interval in decimal IV. The chart reports percent.
    assert(Math.abs(iv-expected)<5.1e-7,symbol+" "+iv+" vs "+expected);
    verifiedCloseIv.set(symbol,iv);
    assert(source.includes('Black-76'));
    const capture = {date:day,expiry:Object.keys(historicalCloses[symbol][0].contracts)[0],
      atm_iv_pct:19,available_at:day+'T15:41:00+05:30'};
    assert.equal(desk.history(symbol,{eod_observations:[capture]}).find(row=>row[0]===day)[2],'upstox_close');
  }
  web.Date=previousClock;
}
{
  const desk = vm.runInContext('createEodDesk({clock:()=>({tCal:1/365}),blackIv:()=>NaN})',web);
  const expiry = '2026-11-24';
  desk.setChains({schema:1,indices:{NIFTY:{day:'2026-11-13',as_of:'2026-11-13T15:40:00+05:30',
    rate:.06,spot:25000,contracts:{[expiry]:{future:25000,strikes:[[24000,500,1,null,0],[25000,250,3,50,2]]}}}}});
  const message=desk.closingQuality('NIFTY',expiry);
  assert.match(message,/1 missing closes/);
  assert.match(message,/1 outside IV bounds/);
  assert.match(message,/parity differs/);
  assert.equal(desk.closingRow('NIFTY',{expiry}).chain[0].closeCallIv,undefined);
  assert.equal(desk.closingQuality('NIFTY','2026-12-29'),'');
}
{
  const desk = vm.runInContext('createEodDesk({clock:()=>({tCal:4/365}),black:black76Greeks,blackIv:black76IvDec})',web);
  const expiry='2026-11-17', day='2026-11-13', rate=.058, t=4/365;
  const spec={weekly:true,strikes:[[25000,210,1,180,1],[25050,191,1,211,1]]};
  const e={day,rate,spot:25010,as_of:day+'T15:40:00+05:30',contracts:{[expiry]:spec}};
  for (const symbol of ['NIFTY','SENSEX','BANKNIFTY','FINNIFTY','MIDCPNIFTY']) {
    spec.weekly=['NIFTY','SENSEX'].includes(symbol);
    spec.future=spec.weekly?null:25036;
    desk.setChains({schema:1,indices:{[symbol]:e}});
    const row=desk.closingRow(symbol,{expiry});
    const forward=spec.weekly?25000+30*Math.exp(rate*t):25036;
    assert.equal(row.modelForward,forward);
    assert.equal(row.pricingModel,'Black-76');
    assert.equal(row.forwardSource,spec.weekly?'synthetic_forward':'listed_future');
    const iv=row.chain[0].closeCallIv/100;
    const g=web.black76Greeks(forward,25000,t,rate,iv,true);
    assert(Math.abs(g.price-210)<.0001);
    assert.equal(row.chain[0].closeCallDelta,g.delta);
    assert.equal(row.chain[0].riskCallGamma,g.gamma);
    if (spec.weekly) {
      assert.equal(row.fut,null);
      assert.equal(row.syn,forward);
      spec.strikes[0][3]=null;
      desk.setChains({schema:1,indices:{[symbol]:{...e,dividend:.01}}});
      assert.equal(desk.closingRow(symbol,{expiry}).pricingModel,null,'No weekly substitution');
      spec.strikes[0][3]=180;
    }
  }
}
const tooltip = web.chartOpts('%',false).plugins.tooltip.callbacks.label;
assert.equal(tooltip({dataset:{label:'Captured IV (%)'},parsed:{y:15.725}}),'IV: 15.73%');
assert.equal(tooltip({dataset:{label:'DTE-matched EGARCH RV (%)'},parsed:{y:17}}),'EGARCH: 17.00%');
// Audit the broker listings independently of the model output. A new listing may
// precede the next model run, so warn without blocking unrelated live updates.
if (process.argv.includes('--published-history') || process.argv.includes('--forecast-coverage')) {
  const read = name => JSON.parse(fs.readFileSync(path.join(process.env.VL_RELEASE_DIR || path.join(__dirname,'../../docs'), name+'.json'),'utf8'));
  const release = vm.createContext({});
  vm.runInContext(calendarSource,release);
  vm.runInContext(optionsAsset,release);
  const sessions = vm.runInContext('TradingSessions',release), charts = vm.runInContext('OptionsCharts',release);
  const primary = read('live_state'), secondary = read('index-research');
  const listings = {...read('latest-snapshot').catalogue?.indices,...read('secondary-latest-snapshot').catalogue?.indices};
  for (const symbol of ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY']) {
    const series = primary.forecasts[symbol] || secondary.indices[symbol]?.forecast;
    const dates = listings[symbol]?.option_expiries?.filter(d => d > (series?.training_through || '')) || [];
    // Keep primary generation metadata. This check evaluates current releases,
    // never a historical observation or an invented first-seen timestamp.
    const state = {forecasts:{[symbol]:series},forecast_update:primary.forecast_update};
    const estimated = [], missing = [];
    let ready = 0;
    for (const expiry of dates) {
      const c = charts.latestForecast(state,symbol,{expiry});
      if (!Number.isFinite(c.egarch)) missing.push(expiry+' '+c.reason);
      else {
        assert.equal(Boolean(c.estimatedSessions), !sessions.annualSourced(expiry));
        if (c.estimatedSessions) estimated.push(expiry);
        ready++;
      }
    }
    console.log(symbol+' EGARCH '+ready+'/'+dates.length+' listed expiries, trained through '+series?.training_through);
    if (estimated.length) console.log(symbol+' estimated session counts for '+estimated.join(', '));
    if (!dates.length || missing.length) console.log('::warning::'+symbol+' EGARCH coverage incomplete — '+(missing.join(', ') || 'no future listings'));
  }
}
// Exercise the actual release as well as the synthetic fixtures above.
if (process.argv.includes('--published-history')) {
  const state = JSON.parse(fs.readFileSync(path.join(__dirname,'../../docs/live_state.json'),'utf8'));
  if (state.surface_archive_status === 'available' || Object.keys(state.atm_iv_history || {}).length) {
    web.Date = Date;
    // A closed-market reference day after the published series isolates the historical rows.
    const after = new Date(Date.now()+7*86400000);
    after.setUTCDate(after.getUTCDate()+((6-after.getUTCDay()+7)%7));
    web.window._simulatedNowIST=after.toISOString().slice(0,10)+'T12:00:00+05:30';
    web.marketCatalog = {};
    web.window.VL_PUBLIC_STATE = state;
    const seed = JSON.parse(fs.readFileSync(path.join(__dirname,'../../docs/eod-iv-history.json'),'utf8'));
    web.eod.setHistory(seed);
    web.eod.setChains({schema:1,indices:{},historical_atm_closes:historicalCloses});
    web.REAL_HISTORICAL_1Y = JSON.parse(html.match(/var REAL_HISTORICAL_1Y = (.*);/)[1]);
    web.activeRange = '1Y';
    web.activeMetric = 'levels';
    for (const symbol of ['NIFTY','BANKNIFTY']) {
      web.activeSymbol = symbol;
      const points = state.atm_iv_history[symbol];
      if (state.surface_archive_status === 'available') {
        for (const day of ['2024-01-20','2025-02-01','2026-10-22']) {
          assert(points.some(row => row[0]===day),symbol+' missing verified archive observation on '+day);
        }
      }
      assert(points.some(([day, , source]) => day.startsWith('2021-') && source==='dhan_historical'));
      assert(points.some(([, , source]) => source==='upstox_live'));
      assert.equal(new Set(points.map(row=>row[0])).size,points.length);
      web.renderTab1Regime();
      const levels = web.regimeChart.data.datasets;
      const total = levels[0].data.filter(Number.isFinite).length;
      assert.equal(levels[0].label,'ATM IV (%)');
      const closes = web.REAL_HISTORICAL_1Y[symbol].filter(row=>row.hvCloseDate===row.d);
      const closingIv = new Map(seed.series[symbol]);
      assert.equal(closingIv.size,seed.series[symbol].length);
      for (const obs of state.surface_history?.[symbol]?.eod_observations || []) {
        assert(obs.expiry > obs.date && obs.atm_iv_pct > 0 && Date.parse(obs.available_at) <= Date.now());
        closingIv.set(obs.date,obs.atm_iv_pct);
      }
      const calculated = web.eod.history(symbol).filter(row=>row[2].includes('closing prices'));
      for (const [day,iv] of calculated) {
        if (day === '2026-11-27') assert.equal(iv,verifiedCloseIv.get(symbol),symbol+' weekly/monthly close changed during publication');
        if (!closingIv.has(day)) closingIv.set(day,iv);
      }
      for (const row of web.REAL_HISTORICAL_1Y[symbol]) {
        const iv = web.observedIv(row), at = web.istDayAndMinute(row.snapshotId);
        const window = schedule.session(row.d);
        if (!closingIv.has(row.d) && row.archiveFile?.startsWith(row.d+'_snapshot_') && iv > 0 && row.expiry > row.d &&
            at?.day === row.d && at.ms <= Date.now() && window && at.mins >= window.startMins && at.mins <= window.endMins)
          closingIv.set(row.d,iv);
      }
      const latest = [...closingIv.keys(), ...closes.map(row=>row.d)].sort().at(-1);
      const cutoff = new Date(latest);
      cutoff.setUTCFullYear(cutoff.getUTCFullYear()-1);
      if (cutoff.getUTCMonth() !== new Date(latest).getUTCMonth()) cutoff.setUTCDate(0);
      const eligible = Array.from(closingIv).filter(([day]) => day >= cutoff.toISOString().slice(0,10))
        .sort(([a],[b])=>a.localeCompare(b));
      assert.deepEqual(Array.from(levels[0].data).filter(Number.isFinite),eligible.map(row=>row[1]));
      assert(total > 0);
      console.log(symbol, total, 'closing ATM IV values in the one-year chart');
    }
  } else {
    assert(['retained','unavailable'].includes(state.surface_archive_status));
    console.warn('Archive unavailable: release has no verified daily IV checkpoint.');
  }
}
