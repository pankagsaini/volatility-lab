// Build the same normalized report as the live reader. Keep all pricing and
// calendar validation in the existing Python publication checks.
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const root=path.join(__dirname,'../docs');
const feed=vm.runInNewContext(fs.readFileSync(path.join(root,'scripts/d1-feed.js'),'utf8')+';D1Feed');
const {group,rows,prior,research}=JSON.parse(fs.readFileSync(0,'utf8'));
const metadata={...prior.catalogue?.indices};
if(group==='secondary')for(const s of feed.groups[group]){
  metadata[s]={contracts:{...metadata[s]?.contracts,...research?.indices?.[s]?.contracts}};
}
const report=feed.combine(group,rows,metadata,Date.now(),rows.every(r=>r.slot===r.session.end));
if(group==='primary')for(const key of ['daily_history','closing_risk','exchange_calendar']){
  if(prior.day===report.day && prior[key])report[key]=prior[key];
}
process.stdout.write(JSON.stringify(report));
