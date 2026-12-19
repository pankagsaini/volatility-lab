// Exercise the shipped calendar and both sides of the forecast receipt boundary.
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const script=name=>fs.readFileSync(path.join(__dirname,'../../docs/scripts',name+'.js'),'utf8');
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
console.log('Term forecasts verified for five indices, including dated estimates and release boundaries.');
