// Browser integration checks exercise the actual shipped page and chart libraries.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const {chromium, devices} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const quoteSnapshot = require('./fixtures/quote-snapshot.cjs');
const root = path.resolve(__dirname,'../..');
const html = fs.readFileSync(path.join(root,'docs/index.html'),'utf8');
assert(!/#(?:d4af37|eab308)/i.test(html));
const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
assert.equal(ids.length,new Set(ids).size,'Duplicate HTML IDs');
for (const [,id] of html.matchAll(/getElementById\(['"]([^'"]+)['"]\)/g)) assert(ids.includes(id),'Missing DOM ID '+id);
const publicState = JSON.parse(html.match(/id="deskPublicState">(.*?)<\/script>/s)[1]);
assert.deepEqual(publicState,JSON.parse(fs.readFileSync(path.join(root,'docs/live_state.json'),'utf8')));
// The public homepage supplies the same name and description to search and social previews.
const head = html.slice(0, html.indexOf('</head>'));
assert.equal(html.match(/<title>([^<]+)<\/title>/)[1],'Volatility Lab | Indian Index Options');
const description = 'Indian index option volatility by expiry.';
for (const field of ['name="description"', 'property="og:description"', 'name="twitter:description"']) {
  assert(head.includes(field + ' content="' + description + '"'));
}
assert(!/NSE Options|Quant Desk|Institutional/.test(head),'Retired snippet wording must not return');
const ld = JSON.parse(html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/)[1])['@graph'];
const org = ld.find(node=>node['@type']==='Organization');
assert(org && /\/icon-512\.png$/.test(org.logo.url),'Organization logo points at the published mark');
assert(ld.some(node=>node['@type']==='WebSite'&&node.url==='https://volatilitylab.in/'));
for (const asset of ['favicon.ico','favicon.svg','favicon-96.png','favicon-192.png','apple-touch-icon.png','icon-512.png','og-image.png']) {
  assert(fs.existsSync(path.join(root,'docs',asset)),'Missing published asset '+asset);
}
const server = http.createServer((request,response) => {
  const name = decodeURIComponent(new URL(request.url,'http://local').pathname);
  const target = path.resolve(root,'docs','.'+(name === '/' ? '/index.html' : name));
  if (!target.startsWith(path.join(root,'docs')+path.sep)) {response.writeHead(403);response.end();return;}
  fs.readFile(target,(error,data) => {
    const type = target.endsWith('.html')?'text/html':target.endsWith('.js')?'application/javascript':target.endsWith('.css')?'text/css'
      :target.endsWith('.svg')?'image/svg+xml':target.endsWith('.png')?'image/png':target.endsWith('.ico')?'image/x-icon':'application/json';
    response.writeHead(error?404:200,{'Content-Type':type});
    response.end(error?'Missing asset':data);
  });
});
(async () => {
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser = await chromium.launch({headless:true,...(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{})});
  async function offlinePage(client, options) {
    const tab = await client.newPage(options);
    // Scenario routes take priority. Never let an external feed race the dated fixtures.
    await tab.route('**/*', route => new URL(route.request().url()).hostname === '127.0.0.1'
      ? route.continue() : route.abort());
    return tab;
  }
  try {
    // Block only the static script under test. No external traffic even on retry.
    for (const [file,critical] of [['expiry-chain.js',true],['trading-sessions.js',true],
      ['eod-desk.js',true],['snapshot-metrics.js',true],['desk-surface.js',true],
      ['remaining-volatility.js',true],['index-pilot.js',false],['options-charts.js',false],
      ['chart.umd.js',false],['d1-feed.js',false]]) {
      const tab=await offlinePage(browser,{...devices['iPhone 14']});
      const faults=[];
      tab.on('pageerror',err=>faults.push(err.message));
      let attempts=0,restoring=false;
      await tab.route('**/'+file+'?*',route=>{
        attempts++;
        return restoring&&attempts===4 ? route.continue() : route.abort();
      });
      await tab.goto('http://127.0.0.1:'+server.address().port);
      await tab.waitForFunction(()=>document.getElementById('deskUnavailable').hidden===false);
      assert.equal(attempts,2,file);
      assert.equal(await tab.locator('#reloadDesk').isVisible(),true,file);
      assert.equal(await tab.evaluate(()=>!!window._vlDeskInitialized),!critical,file);
      if(file==='options-charts.js'){
        await tab.locator('[data-tab="term"]').click();
        assert.match(await tab.locator('#termGraphHeading').textContent(),/unavailable/);
      }
      restoring=true;
      await Promise.all([tab.waitForEvent('load'),tab.locator('#reloadDesk').click()]);
      await tab.waitForFunction(()=>window._vlDeskInitialized && document.getElementById('deskUnavailable').hidden);
      assert.equal(attempts,4,file);
      assert.deepEqual(faults,[],file);
      await tab.close();
    }
    const page = await offlinePage(browser,{viewport:{width:1440,height:1000}});
    const baselineTime = new Date('2026-11-13T13:15:00+05:30');
    await page.clock.setFixedTime(baselineTime);
    const errors = [];
    page.on('pageerror',error=>errors.push(error.message));
    await page.addInitScript(() => document.addEventListener('securitypolicyviolation',
      event => console.error('Dashboard policy violation ' + event.violatedDirective)));
    page.on('console', msg => {if (msg.text().startsWith('Dashboard policy violation')) errors.push(msg.text());});
    await page.route('https://script.google.com/**',route=>route.abort());
    await page.route('**/eod-iv-history.json',route=>route.fulfill({json:{schema:1,source:'Dhan closing-minute IV',series:{
      NIFTY:[['2026-10-26',16],['2026-11-09',21],['2026-11-11',22]]}}}));
    await page.goto('http://127.0.0.1:'+server.address().port,{waitUntil:'networkidle'});
    await page.waitForFunction(()=>window._vlDeskInitialized && window.Chart);
    assert.equal(await page.evaluate(() => window.Chart.version), '4.4.1');
    assert(await page.evaluate(() => !!document.querySelector('link[href^="vendor/dashboard.css"]').sheet));
    assert(await page.evaluate(async () => {
      const fonts = await Promise.all(['JetBrains Mono', 'Plus Jakarta Sans'].map(f => document.fonts.load('16px "' + f + '"')));
      return fonts.every(faces => faces.length && faces.every(face => face.status === 'loaded'));
    }));
    const brand = await page.evaluate(() => ({
      title:document.title, canonical:document.querySelector('link[rel="canonical"]').href,
      icon:document.querySelector('link[rel="icon"][sizes="192x192"]').getAttribute('href')}));
    assert.equal(brand.title,'Volatility Lab | Indian Index Options');
    assert.equal(brand.canonical,'https://volatilitylab.in/');
    assert.equal(brand.icon,'/favicon-192.png');
    // Playwright request interception can cancel favicon fetches from the page,
    // so probe the same origin over HTTP instead.
    for (const asset of ['favicon.ico','favicon.svg','favicon-96.png','favicon-192.png','apple-touch-icon.png','icon-512.png','og-image.png']) {
      const response = await fetch('http://127.0.0.1:'+server.address().port+'/'+asset);
      assert.equal(response.status,200,asset+' must be served');
      assert((await response.arrayBuffer()).byteLength>0,asset+' must not be empty');
    }
    assert.equal(await page.locator('#kpiSpot').count(),0);
    assert.equal(await page.locator('#shareDesk').count(),0);
    assert.equal(await page.locator('#workspaceTitle').textContent(),'Research');
    assert.equal(await page.locator('.workspace-nav,#workspaceBacktest,.chart-help,#forwardNote,#regimeExplanation').count(),0);
    assert(!/documentation\.html|backtest-workspace|rolling-workspace|Historical IV uses the front expiry/.test(html));
    for (const url of ['/documentation.html','/backtest-data/replay/manifest.json']) {
      assert.equal((await page.request.get(new URL(url,page.url()).href)).status(),404);
    }
    const checkPhoneTable = async (table, visible) => {
      const result = await table.evaluate((el, count) => {
        const frame = el.parentElement;
        const cols = el.tHead.rows[0].cells;
        const x = cols[0].getBoundingClientRect().left;
        const fit = Math.abs(cols[count-1].getBoundingClientRect().right-x-frame.clientWidth) <= 2;
        const legible = Array.from(el.querySelectorAll('th,td')).every(c=>c.scrollWidth <= c.clientWidth+1);
        frame.scrollLeft = frame.scrollWidth;
        const pinned = frame.scrollLeft > 0 && Math.abs(cols[0].getBoundingClientRect().left-x) <= 1;
        const last = Math.abs(cols[cols.length-1].getBoundingClientRect().right-x-frame.clientWidth) <= 2;
        frame.scrollLeft = 0;
        return {fit,legible,pinned,last};
      },visible);
      assert.deepEqual(result,{fit:true,legible:true,pinned:true,last:true});
    };
    for (const width of [320,390,430]) {
      await page.setViewportSize({width,height:844});
      await page.waitForFunction(()=>Chart.getChart('regimeMainCanvas')?.width<=innerWidth);
      await page.evaluate(()=>window.scrollTo(0,0));
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
      assert((await page.locator('#regimeMainCanvas').boundingBox()).y < 700,'Chart must start in the first phone viewport');
      assert(await page.locator('#snapshotAsOf').isVisible());
      assert(await page.locator('.data-status-bar #headerVixVal').isVisible());
      for(const id of ['buyerCall','buyerPut','kpiSpotPrice','kpiAtmIv'])
        assert(await page.locator('#'+id).isVisible(),id+' must be available without expanding more metrics');
      assert.equal(await page.locator('.atm-heading').first().evaluate(el=>el.firstChild.textContent.trim()),'Spot');
      assert.equal(await page.locator('#kpiSpotStrike,#kpiForwardStrike,#kpiIvRankSub,#kpiForwardSub').count(),0);
      assert(await page.locator('.atm-quote').evaluateAll(nodes=>nodes.every(el=>el.scrollWidth<=el.clientWidth+1)));
      assert.equal(await page.locator('#kpiSpotPrice').textContent(),await page.evaluate(()=>{
        const r=window.marketCatalog.NIFTY[Number(document.getElementById('activeExpirySelect').value)];
        return (r.chainSpot??r.spot).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
      }));
      assert(!/pilot|last recorded/i.test(await page.locator('.data-status-bar').innerText()));
      assert(await page.locator('#regimeCoverage').isHidden());
      assert.equal(await page.locator('#distributionPanel th:visible').count(),4);
      assert(await page.locator('#distributionPanel table').evaluate(t=>t.scrollWidth<=t.parentElement.clientWidth+1));
      assert.equal(await page.locator('#distributionPanel details, #distributionPanel summary').count(),0);
      assert.deepEqual(await page.locator('#distributionPanel th').allTextContents(),
        ['Metric','Latest','Percentile','Median']);
      assert(await page.locator('#regimeRankTableBody tr').evaluateAll(rows=>
        rows.length===4 && rows.every(r=>r.cells.length===4)));
      assert.doesNotMatch(await page.locator('#distributionPanel').innerText(),/Statistics & sources/i);
      assert(await page.locator('#kpiExpMove').isHidden());
      if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'mobile-regime-'+width+'.png'),fullPage:true});
      if (width===390) {
        const chart = await page.locator('#regimeMainCanvas').boundingBox();
        assert(await page.evaluate(()=>Chart.getChart('regimeMainCanvas').scales.x.ticks.length <= 4));
        assert(chart.y + chart.height < 810, 'Full volatility chart must fit the phone fixture');
        await page.selectOption('#phoneMetric','spread');
        assert.match(await page.locator('#regimeGraphHeading').innerText(),/IV − HV/);
        await page.context().setOffline(true);
        try {
          for (const [w,h] of [[844,390],[390,844]]) {
            await page.setViewportSize({width:w,height:h});
            await page.waitForFunction(()=>Chart.getChart('regimeMainCanvas')?.width<=innerWidth);
            assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),w);
            assert.match(await page.locator('#regimeGraphHeading').innerText(),/IV − HV/);
          }
        } finally { await page.context().setOffline(false); }
        await page.selectOption('#phoneMetric','levels');
      }
    }
    for (const [width,height] of [[390,844],[390,664],[844,390]]) {
      await page.setViewportSize({width,height});
      await page.evaluate(()=>window.scrollTo(0,0));
      const toggle=page.locator('.quote-toggle');
      assert(await toggle.evaluate(el=>{
        const b=el.getBoundingClientRect(), x=b.left+b.width/2;
        return b.height>=44 && Array.from({length:44},(_,i)=>
          document.elementFromPoint(x,b.top+i+.5)===el).every(Boolean);
      }),'The spot quote must not intercept the 44px touch target');
      await toggle.click({position:{x:20,y:2}});
      assert(await page.locator('#kpiExpMove').isVisible());
      assert(await page.locator('#buyerTime').evaluate(el=>!el.hidden || !!document.getElementById('snapshotAsOf').textContent));
      assert(await page.locator('.buyer-leg').evaluateAll(nodes=>nodes.length===2 &&
        nodes.every(el=>el.scrollWidth<=el.clientWidth+1)));
      assert.equal(await page.locator('.atm-reference').isVisible(),
        await page.locator('#kpiForwardPrice').textContent()!=='—');
      assert(await page.locator('#kpiSkewDetail').isHidden());
      await page.locator('#kpiSkewSub').click();
      assert(await page.locator('#kpiSkewDetail').isVisible());
      assert.match(await page.locator('#kpiSkewDetail').innerText(),/Skew = put IV − call IV/);
      await page.locator('#kpiSkewSub').click();
      await toggle.click({position:{x:20,y:42}});
      assert(await page.locator('#kpiExpMove').isHidden());
    }
    await page.setViewportSize({width:1440,height:1000});
    assert(await page.locator('#kpiExpMove').isVisible());
    assert(await page.locator('#phoneSymbol').isHidden());
    await page.waitForFunction(()=>Chart.getChart('regimeMainCanvas').scales.x.ticks.length > 4);
    // A resized chart can settle before the compact media query event.
    await page.waitForFunction(()=>document.querySelector('#activeExpirySelect option:checked')
      ?.getAttribute('label') === null, null, {timeout:3000});
    assert.equal(await page.locator('#activeExpirySelect option:checked').getAttribute('label'),null);
    const captured=await page.evaluate(()=>window.marketCatalog.NIFTY[Number(document.getElementById('activeExpirySelect').value)].brokerAtmIv);
    assert.equal(await page.locator('#kpiAtmIv').textContent(),(Math.round(captured*1e6)/1e6).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2})+'%','Headline IV matches captured chart source');
    await page.locator('#syncDesk').click();
    await page.waitForFunction(()=>document.getElementById('syncDesk').getAttribute('aria-busy')==='false');
    assert.match(await page.locator('#liveCaptureIntegrity').textContent(),/Market refresh failed/,'Offline refresh is visibly reported');
    assert.equal(await page.locator('#refreshButtonLabel').textContent(),'Refresh');
    if(process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'research-desktop.png'),fullPage:true});
    assert.equal(await page.locator('#syncDesk').getAttribute('aria-label'),'Refresh market data');
    assert.equal(await page.locator('#kpiHv10Sub').count(),0);
    assert.equal(await page.locator('#smileKpiStrip').count(),0);
    assert(!/Black-76|Broker|strike/i.test(await page.locator('.atm-prices').innerText()));
    assert(!/IV below|IV above/.test(await page.locator('#kpiGarchGapSub').textContent()));
    assert(await page.evaluate(()=>Chart.getChart('regimeMainCanvas').data.datasets.every(ds=>!ds.fill && !ds.label.includes('Estimated'))));

    assert.equal(await page.locator('#surfaceChart').count(),0);
    await page.evaluate(()=>{
      window.VL_PUBLIC_STATE.atm_iv_history = {NIFTY:[
        ['2026-10-26',16,'dhan_historical'],['2026-11-09',21,'upstox_live'],['2026-11-11',22,'upstox_live']
      ]};
    });
    assert.deepEqual(await page.locator('[data-range]').allTextContents(), ['10D','1M','3M','6M','1Y']);
    assert.equal(await page.locator('#wsForwardBtn, #workspaceForwardTest').count(),0);
    assert(!('ledger' in publicState));
    for (const symbol of ['NIFTY','BANKNIFTY','NIFTY']) {
      await page.locator('[data-sym="'+symbol+'"]').click();
      assert.equal(await page.locator('[data-range].active').textContent(),'10D');
      assert.equal(await page.evaluate(()=>Chart.getChart('regimeMainCanvas').data.labels.length),10);
    }
    await page.locator('[data-range="1Y"]').click();
    const segments = await page.evaluate(()=>{
      const chart = Chart.getChart('regimeMainCanvas');
      const iv = chart.data.datasets[0].data;
      return chart.getDatasetMeta(0).dataset.segments.map(s=>[iv[s.start],iv[s.end],s.style.borderDash]);
    });
    assert(segments.some(([,end,dash])=>end===21 && String(dash)==='2,4'));
    assert.equal(segments.at(-1)[1],captured);
    assert.deepEqual(segments.at(-1)[2],[]);
    await page.locator('[data-metric="spread"]').click();
    const vrp = await page.evaluate(()=>{
      const chart = Chart.getChart('regimeMainCanvas');
      return {labels:chart.data.datasets.map(ds=>ds.label),
        hv10Dashes:chart.getDatasetMeta(1).dataset.segments.map(s=>s.style.borderDash)};
    });
    assert.deepEqual(vrp.labels,['IV − HV30 · pp','IV − HV10 · pp']);
    assert(vrp.hv10Dashes.some(dash=>String(dash)==='2,4'));
    assert.deepEqual(vrp.hv10Dashes.at(-1),[]);
    await page.locator('[data-metric="levels"]').click();
    await page.locator('[data-range="1M"]').click();

    for (let cycle=0;cycle<2;cycle++) {
      for (const symbol of ['BANKNIFTY','NIFTY']) {
        await page.locator('[data-sym="'+symbol+'"]').click();
        assert.equal(await page.locator('[data-range].active').textContent(),'1M');
        assert.equal(await page.locator('#activeExpirySelect option').count(),symbol==='NIFTY'?7:3);
        for (const tab of ['regime','term','smile','zerodte']) {
          await page.locator('[data-tab="'+tab+'"]').click();
        }
      }
    }
    assert.deepEqual(await page.locator('[data-tab]').evaluateAll(es=>es.map(e=>e.dataset.tab)),['regime','term','smile','zerodte']);
    assert.equal(await page.locator('#panel-trades,#panel-straddle').count(),0);
    await page.locator('#workspaceOptions').waitFor({state:'visible'});
    const front = page.locator('#activeExpirySelect');
    await page.clock.setFixedTime(new Date('2026-11-16T15:39:59+05:30'));
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    await front.selectOption('0');
    assert.match(await front.locator('option:checked').innerText(),/2026-11-17/);
    await page.clock.setFixedTime(new Date('2026-11-16T15:40:00+05:30'));
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    assert.equal(await front.inputValue(),'1');
    assert.equal(await front.locator('option[value="0"]').count(),0);
    assert.match(await page.locator('[data-tab="zerodte"]').innerText(),/17 Nov/);
    assert.equal(await page.locator('[data-tab].active').getAttribute('data-tab'),'zerodte');
    assert(await page.locator('#kpiSpotPrice').isHidden(),'Do not attach the general spot to the 0DTE clock');
    assert(await page.locator('#zerodtePreview').isVisible());
    assert.match(await page.locator('#zerodteSessionHours').innerText(),/09:15–15:40 IST/);
    await page.locator('[data-tab="term"]').click();
    await page.locator('[data-sym="NIFTY"]').click();
    assert.equal(await page.locator('[data-tab].active').getAttribute('data-tab'),'term');
    assert.equal(await page.locator('#termMainTableBody').count(),0);
    assert.equal(await page.locator('#forwardBandHeading,#optionMovePanel,#expiryBasisPanel,#smileForwardQuality').count(),0);
    assert(!(await page.locator('#expiryComparisonBody').textContent()).includes('2026-11-17'));
    await page.locator('[data-tab="zerodte"]').click();
    assert.equal(await page.locator('#zerodteContractBadge').innerText(),'NIFTY · 2026-11-17');
    assert.equal(await page.locator('#zerodteSubtitle').innerText(),'Awaiting quotes');
    assert(await page.locator('#expiryIvCanvas').isHidden());
    await page.route('https://raw.githubusercontent.com/**/2026-11-17-primary.json', route=>route.fulfill({
      json:{schema:1,day:'2026-11-17',series:{NIFTY:[[Date.parse('2026-11-17T09:15:05+05:30'),25000,17]]}}
    }));
    const originalCaptureTime = await page.evaluate(()=>window.marketCatalog.NIFTY[0].ivCapturedAt);
    await page.clock.setFixedTime(new Date('2026-11-17T09:16:00+05:30'));
    await page.evaluate(()=>{
      window.marketCatalog.NIFTY[0].sessionDate = '2026-11-17';
      const r=window.marketCatalog.NIFTY[0];
      r.ivCapturedAt='2026-11-17T09:16:00+05:30';
      r.expiryChain={at:Date.parse(r.ivCapturedAt),spot:25057,atm:25050,iv:20,
        rows:Array.from({length:21},(_,i)=>({k:24550+50*i,call:[19,98,i === 7 ? null : 100000+i*10000,-4,.55,.001],put:[21,90,0,-5,-.45,.001]}))};
      window.renderTab6ZeroDteDesk();
    });
    assert(await page.locator('#zerodtePreview').isHidden());
    assert(await page.locator('#expiryIvCanvas').isVisible());
    assert(await page.locator('#optionsKpis').isHidden());
    await page.waitForFunction(()=>document.querySelector('#expiryIvCoverage').textContent.includes('2 recorded minutes'));
    assert.deepEqual(await page.evaluate(()=>Chart.getChart('expiryIvCanvas').data.datasets[0].data.map(p=>p.y)),[17,20]);
    assert.equal(await page.locator('#expiryWidth').inputValue(),'5');
    assert.equal(await page.locator('#expiryChainRows tr').count(),11);
    await page.locator('#expiryWidth').selectOption('10');
    assert.equal(await page.locator('#expiryChainRows tr').count(),21);
    const originalSize=page.viewportSize();
    for (const width of [390,originalSize.width]) {
      await page.setViewportSize({width,height:originalSize.height});
      await page.waitForFunction(()=>Chart.getChart('expiryIvCanvas').width <= innerWidth);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert(await page.locator('#remainingVolTitle').isVisible());
      assert.match(await page.locator('#remainingVolTitle').innerText(),/Estimated/);
      if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'active-0dte-'+width+'.png'),fullPage:true});
    }
    assert.match(await page.locator('#expiryChainRows .atm-row th').innerText(),/25,050 ATM/);
    assert.equal(await page.locator('#expiryTable thead th.call[scope=col]').count(),6);
    assert.equal(await page.locator('#expiryTable thead th.put[scope=col]').count(),6);
    const panel = page.locator('#expiryChainPanel'), atmOI = page.locator('#expiryChainRows .atm-row .call').nth(2);
    assert.equal(await atmOI.textContent(),'200k');
    assert.equal(await atmOI.getAttribute('title'),'2,00,000');
    const rows = page.locator('#expiryChainRows tr');
    assert.equal(await rows.first().locator('.call').nth(2).textContent(),'100k');
    await page.locator('#expiryWidth').selectOption('3');
    assert.equal(await rows.count(),7);
    if (await page.locator('#expiryColumns').isVisible()) await page.locator('#expiryColumns').check();
    const oiSort = panel.getByRole('button',{name:'Sort calls by open interest'});
    await oiSort.click();
    assert.match(await rows.first().locator('th').innerText(),/25,200/);
    assert.equal(await oiSort.locator('..').getAttribute('aria-sort'),'descending');
    assert.equal(await rows.last().locator('.call').nth(2).textContent(),'—');
    await oiSort.click();
    assert.match(await rows.first().locator('th').innerText(),/24,950/);
    assert.equal(await rows.last().locator('.call').nth(2).textContent(),'—');
    await panel.locator('summary').focus();
    await page.keyboard.press('Enter');
    assert(await page.locator('#expiryTable').isHidden());
    assert(await page.locator('#expiryChainTime').isVisible());
    await page.evaluate(()=>{
      const r=window.marketCatalog.NIFTY[0];
      r.expiryChain={...r.expiryChain,rows:r.expiryChain.rows.map(row =>
        row.k===r.expiryChain.atm ? {...row,call:[19,98,1500,-4,.55,.001]} : row)};
      window.renderTab6ZeroDteDesk();
    });
    assert(await page.locator('#expiryTable').isHidden());
    await page.keyboard.press('Enter');
    assert.equal(await rows.count(),7);
    assert.match(await rows.first().locator('th').innerText(),/25,050 ATM/);
    assert.equal(await atmOI.textContent(),'1.5k');
    assert.equal(await atmOI.getAttribute('title'),'1,500');
    await page.clock.setFixedTime(new Date('2026-11-17T09:19:00+05:30'));
    await page.evaluate(()=>window.expiryIvDesk.tick());
    assert.match(await page.locator('#expiryChainTime').innerText(),/Last recorded capture/);
    await page.setViewportSize({width:390,height:844});
    await page.locator('#expiryPuts').check();
    assert.equal(await page.locator('#expiryTable th[aria-sort="ascending"] button').textContent(),'Strike');
    assert.equal(await rows.first().locator('.put').nth(2).textContent(),'0');
    assert(await page.locator('#expiryChainRows tr:first-child .call').first().isHidden());
    assert(await page.locator('#expiryChainRows tr:first-child .put').first().isVisible());
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= 390));
    await page.setViewportSize({width:1440,height:1000});
    assert.equal(await page.locator('#zerodteContractBadge').innerText(),'NIFTY · 2026-11-17');
    await page.evaluate(stamp=>{window.marketCatalog.NIFTY[0].ivCapturedAt=stamp;window.marketCatalog.NIFTY[0].sessionDate=stamp.slice(0,10);},originalCaptureTime);
    await page.clock.setFixedTime(baselineTime);
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    await page.locator('[data-sym="NIFTY"]').click();
    await page.locator('[data-tab="term"]').click();
    assert(await page.locator('#optionsKpis').isVisible());
    assert.equal(await page.evaluate(()=>Chart.getChart('termMainCanvas').data.datasets.length),2);
    assert(!(await page.locator('#panel-term').textContent()).includes('EWMA'));
    assert.equal(await page.evaluate(()=>Chart.getChart('termMainCanvas').data.datasets[0].pointValueLabels),'iv');
    assert(await page.evaluate(()=>Chart.getChart('termMainCanvas').data.datasets.every(ds =>
      ds.showLabels && ds.pointValueLabels === 'iv' && !(ds.borderDash || []).length)), 'All term curves need solid lines and percentage labels');
    assert.equal(await page.locator('#expiryComparisonBody tr').count(),7);
    assert(await page.locator('#termForecastSource').isVisible());
    const refreshed = structuredClone(publicState);
    refreshed.forecast_update.generated_at = new Date(Date.now() + 60000).toISOString();
    refreshed.forecasts.NIFTY.expiries[0].egarch = 12.34;
    await page.route('**/live_state.json', route => route.fulfill({json:refreshed}));
    await page.locator('#syncDesk').click();
    await page.waitForFunction(()=>document.getElementById('syncDesk').getAttribute('aria-busy')==='false');
    assert.deepEqual(await page.evaluate(()=>[window.VL_PUBLIC_STATE.forecast_update.generated_at,
      window.VL_PUBLIC_STATE.forecasts.NIFTY.expiries[0].egarch]),
      [publicState.forecast_update.generated_at,publicState.forecasts.NIFTY.expiries[0].egarch],
      'A future release must not change the forecast or its watermark');
    assert.match(await page.locator('#refreshStatus').textContent(),/Forecast refresh unavailable/);
    assert(!await page.evaluate(()=>Chart.getChart('termMainCanvas').data.datasets.find(ds=>ds.label.includes('EGARCH')).data.some(p=>p.y===12.34)),
      'A later refresh must not leak onto the captured term chart');
    assert(!(await page.locator('#expiryComparisonBody').textContent()).includes('12.34%'),
      'The comparison and chart must respect the same capture cutoff');
    assert.equal(await page.locator('#panel-term table').count(),1);
    const termHeaders = await page.locator('#expiryComparisonTable thead th').allTextContents();
    assert.match(termHeaders[5],/^(Spot ATM|ATM strike)$/);
    assert.deepEqual(termHeaders,
      ['Expiry / DTE','ATM IV','EGARCH','Fwd IV / Fwd EGARCH','IV − HV30',termHeaders[5],'Forward mark']);
    const checkTermDetails = async () => {
      const toggle = page.locator('#termDetails summary');
      const extra = page.locator('#expiryComparisonBody .term-extra');
      assert(await page.locator('#termHorizons').isHidden());
      assert.equal(await page.locator('#expiryComparisonBody .term-extra:visible').count(),0);
      const compact = await page.locator('#expiryComparisonBody').innerText();
      await toggle.click();
      assert(await page.locator('#termHorizons').isVisible());
      assert(await extra.count() > 0 && await extra.first().isVisible());
      await toggle.click();
      assert.equal(await page.locator('#expiryComparisonBody').innerText(),compact);
    };
    await checkTermDetails();
    assert.deepEqual(await page.locator('#regimeRankTableBody td:first-child').allTextContents(),
      ['ATM IV','HV10','HV30','IV − HV30']);
    assert.doesNotMatch(await page.locator('#regimeRankTableBody').textContent(),/\d{4}-\d{2}-\d{2}|\d{2}:\d{2} IST/);
    await page.locator('#expiryComparisonBody button').nth(1).click();
    assert.equal(await page.locator('#activeExpirySelect').inputValue(),'1');
    assert(await page.locator('#panel-smile').isVisible());
    assert.equal(await page.locator('#panel-smile details[open]').count(),1);
    assert.equal(await page.locator('#panel-smile details').count(),3);
    assert(await page.locator('#skewNote').isHidden());
    await page.locator('#smileMethod summary').click();
    assert(await page.locator('#skewNote').isVisible());
    assert(await page.locator('#smileChainPanel[open]').isVisible());
    await page.locator('#smileMethod summary').click();
    await page.locator('[data-tab="term"]').click();
    const displayedRisk = await page.locator('#kpiHvGarch').textContent();
    assert.equal(await page.locator('#expiryComparisonBody tr[aria-current=true]').count(),1);
    const firstTerm = await page.locator('#expiryComparisonBody tr').first().locator('td').allTextContents();
    assert.equal(firstTerm.length,7);
    const expectedSpread = Number.parseFloat(firstTerm[1]) - Number.parseFloat(displayedRisk);
    assert(Math.abs(Number.parseFloat(firstTerm[4]) - expectedSpread) < .011,'Term spread and header must use the same completed HV30');
    if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'term.png'),fullPage:true});
    await page.locator('[data-tab="smile"]').click();
    assert.equal(await page.locator('#smileViewSelect, #smileSurface').count(),0);
    assert(await page.locator('#smileMainCanvas').isVisible());
    assert.equal(await page.locator('#smileMarks strong').count(),1);
    assert.match(await page.locator('#smileMarks').innerText(),/Upstox median pending · 2\/10 paired closes per delta/);
    assert(await page.locator('#smileReferenceNote').isHidden());
    assert.match(await page.locator('#smileChainTime').innerText(),/2026-11-23/);
    assert.deepEqual(await page.locator('#skewRows th').allTextContents(),
      ['ATM IV','25Δ Put skew','25Δ BF','10Δ Put skew','10Δ BF']);
    assert.match(await page.locator('#skewNote').textContent(),/Put skew = put − call.*BF = average wing IV − ATM IV/);
    for (const [width,height] of [[1366,768],[390,844],[320,720],[844,390],[1440,1000]]) {
      await page.setViewportSize({width,height});
      await page.evaluate(()=>scrollTo(0,0));
      // Chart.js resizes asynchronously. Wait for both dimensions and
      // measure both elements in one frame so a relayout cannot split them.
      await page.waitForFunction(()=>{
        const panel=document.getElementById('smile2dPanel'), chart=Chart.getChart('smileMainCanvas');
        return chart && Math.abs(chart.width-panel.clientWidth)<2 && Math.abs(chart.height-panel.clientHeight)<2;
      },null,{timeout:3000});
      const {chart,table,scrollWidth}=await page.evaluate(()=>{
        const box=id=>document.getElementById(id).getBoundingClientRect().toJSON();
        return {chart:box('smileMainCanvas'),table:box('skewSummary'),scrollWidth:document.documentElement.scrollWidth};
      });
      assert.equal(scrollWidth,width);
      const position=await page.locator('#positionSmile').boundingBox();
      assert(position.y>=chart.y+chart.height-1 && position.y+position.height<=table.y+1);
      assert.equal(await page.locator('#smileWidth').inputValue(),'5');
      if(width<=760) {
        assert(await page.locator('#smileTable').evaluate(t=>t.scrollWidth<=t.parentElement.clientWidth+1));
        assert.equal(await page.locator('#smileTable thead tr:nth-child(2) th:visible').count(),3);
      }
      if(width===1366 || width===390) assert(chart.y+chart.height<height,'Full smile visible without scrolling');
      assert(await page.evaluate(()=>{
        const {chartArea:a,scales}=Chart.getChart('smileMainCanvas');
        return Math.abs(scales.x.getPixelForValue(2)-(a.left+a.right)/2)<1;
      }));
      if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'smile-'+width+'.png')});
    }
    await page.locator('#smileWidth').selectOption('3');
    assert(await page.evaluate(()=>{
      const chart=Chart.getChart('smileMainCanvas');
      return chart.data.labels.join('|')==='10Δ put|25Δ put|ATM|25Δ call|10Δ call' &&
        chart.data.datasets[0].data.length===5 && chart.data.datasets[0].spanGaps===false &&
        document.querySelectorAll('#smileMainTableBody tr').length<=7;
    }));
    await page.locator('#smileWidth').selectOption('20');
    assert(await page.evaluate(()=>{
      const c=Chart.getChart('smileMainCanvas');
      return c.options.plugins.tooltip.callbacks.label({dataset:c.data.datasets[0],parsed:{y:12.34}})==='Current IV: 12.34%';
    }));
    assert(await page.evaluate(()=>{
      const c=Chart.getChart('termMainCanvas');
      return c.data.datasets.filter(d=>d.label.includes('EGARCH')).every(d=>
        c.options.plugins.tooltip.callbacks.label({dataset:d,parsed:{y:12.34}})==='EGARCH: 12.34%');
    }));
    assert(!await page.locator('#regimeHorizonTableBody').textContent().then(t=>t.includes('Yang–Zhang')));
    assert.equal(await page.locator('[data-tab="zerodte"]').evaluate(e=>getComputedStyle(e).color),
      await page.locator('[data-tab="regime"]').evaluate(e=>getComputedStyle(e).color));
    assert.equal(await page.locator('#smileRangeSelect').count(),0);
    const smileRowsOnDesk=page.locator('#smileMainTableBody tr');
    assert.equal(await page.locator('#smileWidth').inputValue(),'20');
    assert.equal(await page.locator('#smileTable thead th[scope=col]').count(),13);
    await page.evaluate(()=>{
      const r=window.marketCatalog.NIFTY[Number(document.getElementById('activeExpirySelect').value)];
      window.originalSmile={row:r,atm:r.atm,chain:r.chain};
      r.atm=25000;
      r.chain=Array.from({length:61},(_,i)=>({k:23500+i*50,uCallIv:15,uPutIv:16,
        cLtp:11,pLtp:10,cTradeAt:1,pTradeAt:1,cOi:100+i,pOi:0}));
      window.renderTab3Smile();
    });
    assert.equal(await smileRowsOnDesk.count(),41);
    assert.equal(await smileRowsOnDesk.first().locator('th').textContent(),'24,000');
    assert.equal(await smileRowsOnDesk.last().locator('th').textContent(),'26,000');
    assert.equal(await page.locator('#smileMainTableBody .atm-row .call').nth(2).textContent(),'130k');
    await page.locator('#smileTable [data-order="call-2"]').click();
    assert.equal(await smileRowsOnDesk.first().locator('th').textContent(),'26,000');
    await page.locator('#smileWidth').selectOption('5');
    assert.equal(await smileRowsOnDesk.count(),11);
    assert.equal(await smileRowsOnDesk.first().locator('th').textContent(),'25,250');
    assert.equal(await page.locator('#expiryWidth').inputValue(),'3','0DTE keeps its own range');
    await page.evaluate(()=>{
      const {row,atm,chain}=window.originalSmile;
      Object.assign(row,{atm,chain}); delete window.originalSmile;
      window.renderTab3Smile();
    });
    await page.locator('[data-tab="term"]').click();
    await page.setViewportSize({width:390,height:844});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= 390),'Expiry comparison must scroll inside its panel on mobile');
    assert.equal(await page.locator('#expiryComparisonTable th:visible').count(),4);
    assert(await page.locator('#expiryComparisonTable').evaluate(t=>t.scrollWidth<=t.parentElement.clientWidth+1));
    await page.locator('#termDetails summary').click();
    await checkPhoneTable(page.locator('#expiryComparisonTable'),3);
    const forwardHeading = page.getByRole('columnheader',{name:'Fwd IV / Fwd EGARCH',exact:true});
    assert.equal((await forwardHeading.innerText()).replace(/\s+/g,' '),'Fwd IV Fwd EGARCH');
    assert(await forwardHeading.evaluate(el=>el.scrollWidth <= el.clientWidth + 1));
    await page.locator('#termDetails summary').click();
    await checkTermDetails();
    await page.waitForFunction(()=>Chart.getChart('termMainCanvas').width < innerWidth);
    assert.equal(await page.evaluate(()=>Chart.getChart('termMainCanvas').data.datasets[0].data.length),7,
      'Compact date labels must keep every expiry in the curve');
    if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'mobile-term.png'),fullPage:true});
    await page.locator('[data-tab="zerodte"]').click();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= 390),'0DTE desk must not overflow on mobile');
    if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'mobile-0dte.png'),fullPage:true});
    await page.locator('[data-tab="term"]').click();
    assert(await page.locator('#expiryComparisonBody').isVisible());
    assert(await page.locator('#expiryComparisonTable').evaluate(table =>
      table.parentElement.scrollWidth <= table.parentElement.clientWidth+1 &&
      [...table.querySelectorAll('th,td')].every(cell=>cell.scrollWidth <= cell.clientWidth + 1)),
    'Expiry columns stay readable in the compact mobile view');
    await page.locator('[data-tab="smile"]').click();
    assert(await page.locator('#smileCalls').isVisible());
    await page.locator('#smilePuts').check();
    assert(await page.locator('#smileTable thead .call').first().isHidden());
    assert(await page.locator('#smileTable thead .put').first().isVisible());
    assert.equal(await page.locator('#smileTable thead tr:nth-child(2) th.put:visible').count(),3);
    await page.locator('#smileColumns').check();
    assert.equal(await page.locator('#smileTable thead tr:nth-child(2) th.put:visible').count(),6);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= 390));
    await page.locator('#smileChainPanel summary').click();
    assert(await page.locator('#smileTable').isHidden());
    await page.locator('#smileChainPanel summary').click();
    assert(await page.locator('#smileTable').isVisible());
    assert.deepEqual(errors,[]);
    // First visit with only a saved intraday snapshot and published daily closes.
    const cold = await offlinePage(browser);
    try {
      const stamp = '2026-12-02T13:53:00+05:30';
      await cold.clock.setFixedTime(new Date('2026-12-02T14:00:00+05:30'));
      const leg = {option_greeks:{iv:17.25},market_data:{ltp:100}};
      const records = ['NIFTY','BANKNIFTY'].map((sym,i) => ({label:sym+'|2026-12-08',retrieved_at:stamp,
        data:[{expiry:'2026-12-08',underlying_key:i?'NSE_INDEX|Nifty Bank':'NSE_INDEX|Nifty 50',
          strike_price:i?55000:25000,underlying_spot_price:i?55000:25000,call_options:{...leg,instrument_key:'NSE_FO|CE'+i},put_options:{...leg,instrument_key:'NSE_FO|PE'+i}}]}));
      await cold.route('https://script.google.com/**',route=>route.abort());
      await cold.route('**/latest-snapshot.json',route=>route.fulfill({json:{provider:'Upstox',schema:1,mode:'snapshot',
        status:'complete',day:'2026-12-02',retrieved_at:stamp,nfo_session_validated:true,records,closing_risk:{
          '2026-12-01':{NIFTY:[25000,20.60,18,16.54,18],BANKNIFTY:[55000,29.07,25,21.96,22]},
          '2026-12-02':{NIFTY:[25000,90,90,90,90],BANKNIFTY:[55000,90,90,90,90]}}}}));
      await cold.goto('http://127.0.0.1:'+server.address().port);
      await cold.waitForFunction(()=>document.getElementById('snapshotAsOf').textContent.includes('02 Dec 2026'));
      // A saved quote can render before the failed refresh. Check the settled state, not the loading frame.
      await cold.waitForFunction(()=>document.getElementById('liveCaptureIntegrity').textContent==='Market refresh failed');
      assert.equal(await cold.locator('#snapshotAsOf').textContent(),'Snapshot · 02 Dec 2026, 13:53:00 IST');
      assert.match(await cold.locator('#marketClockText').textContent(),/quotes not live/);
      for (const [sym,hv,spread] of [['NIFTY','20.60% / 16.54%','+0.71 pp'],['BANKNIFTY','29.07% / 21.96%','-4.71 pp']]) {
        await cold.locator('[data-sym="'+sym+'"]').click();
        assert.equal(await cold.locator('[data-range].active').textContent(),'10D');
        assert.equal(await cold.locator('#kpiHvGarch').textContent(),hv.split(' / ')[1]);
        assert.equal(await cold.locator('#kpiHv10').textContent(),'HV10 '+hv.split(' / ')[0]);
        assert.equal(await cold.locator('#kpiHvAsOf').textContent(),'Close · 2026-12-01');
        assert.equal(await cold.locator('#kpiVrpSpread').textContent(),spread);
        assert.equal(await cold.evaluate(s=>window.marketCatalog[s][0].riskAsOf,sym),null);
      }
      // An open tab receives corrected daily closes even when the broker snapshot stays unchanged.
      const prices = {'2026-12-01':{NIFTY:[25000,21,19,17,18],BANKNIFTY:[55000,30,26,22,23]}};
      await cold.route('**/daily-candle-history.json',route=>route.fulfill({json:{
        schema:1,provider:'Upstox daily candles',through:'2026-12-01',closing_risk:prices,
        files:Object.fromEntries(['nifty','banknifty'].map(s=>[s+'_one_year.csv',{sha256:'a'.repeat(64)}]))}}));
      await cold.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
      await cold.waitForFunction(()=>document.getElementById('kpiHvGarch').textContent==='22.00%' && document.getElementById('kpiHv10').textContent==='HV10 30.00%');
      await cold.locator('[data-sym="NIFTY"]').click();
      assert.equal(await cold.locator('#kpiHvGarch').textContent(),'17.00%');
      assert.equal(await cold.locator('#kpiHv10').textContent(),'HV10 21.00%');
      assert.equal(await cold.locator('[data-range].active').textContent(),'10D');
    } finally { await cold.close(); }
    // Each additional desk can open all four tabs before its first broker capture.
    const daily = await offlinePage(browser);
    try {
      const ref = JSON.parse(fs.readFileSync(path.join(root,'docs/index-research.json'),'utf8'));
      for (const entry of Object.values(ref.indices)) {
        const point = entry.forecast.expiries.find(p => p.expiry.startsWith('2027-'));
        if (point) {
          delete point.egarch;
          delete point.sessions;
          const estimated_sessions = {'2027-01-07':24,'2027-01-25':36}[point.expiry];
          Object.assign(point,{status:'Ready',calendar_status:'Estimated weekday horizon',estimated_sessions,estimated_egarch:15.25});
        }
      }
      await daily.route('**/index-research.json*',route => route.fulfill({json:ref}));
      await daily.clock.setFixedTime(new Date(Date.parse(ref.published_at)+1000));
      await daily.route('https://script.google.com/**', route => route.abort());
      const errors = [];
      daily.on('pageerror', err => errors.push(err.message));
      await daily.goto('http://127.0.0.1:'+server.address().port, {waitUntil:'networkidle'});
      for (const [symbol, entry] of Object.entries(ref.indices)) {
        await daily.locator('[data-sym="'+symbol+'"]').click();
        assert.equal(await daily.locator('#kpiAtmIv').textContent(),'—');
        assert.match(await daily.locator('#kpiHvAsOf').textContent(),new RegExp(entry.forecast.training_through));
        for (const tab of ['term','smile','zerodte','regime']) {
          await daily.locator('[data-tab="'+tab+'"]').click();
          if (tab === 'smile') {
            assert.equal(await daily.locator('#smileMainTableBody tr').count(),0);
            assert.equal(await daily.evaluate(()=>Chart.getChart('smileMainCanvas').data.datasets[0].data.filter(Number.isFinite).length),0);
          }
          if (tab === 'term') {
            const series = await daily.evaluate(()=>Chart.getChart('termMainCanvas').data.datasets.find(ds=>ds.label.includes('EGARCH')).data);
            for (const point of series) {
              const record=entry.forecast.expiries.find(r=>r.expiry===point.expiry);
              const sourced=await daily.evaluate(expiry=>Number.isFinite(TradingSessions.expiryMillis(expiry)),point.expiry);
              // A new calendar cannot promote a forecast trained on provisional holidays.
              const provisional=record?.calendar_status==='Provisional future holidays';
              const estimate=record?.calendar_status==='Estimated weekday horizon';
              if (provisional || (sourced && estimate)) {
                assert.equal(point.y,null,'Do not relabel a pre-circular forecast as verified');
              } else {
                assert.equal(point.y,sourced ? record?.egarch ?? null : record?.estimated_egarch ?? null);
              }
              if (!sourced && record?.estimated_egarch) {
                assert((await daily.locator('#expiryComparisonBody').textContent()).includes('15.25%'+record.estimated_sessions+' est. sessions'));
                assert.match(await daily.locator('#termForecastSource').textContent(),/estimated sessions/);
              }
            }
          }
        }
        assert.equal(await daily.locator('.res-tab-btn').count(),4);
      }
      const changed=structuredClone(ref);
      changed.published_at=new Date(Date.parse(ref.published_at)+500).toISOString();
      changed.indices.SENSEX.series.at(-1)[1]=-1;
      await daily.route('**/index-research.json', route=>route.fulfill({json:changed}));
      await daily.evaluate(()=>window.IndexPilot.loadResearch());
      assert.equal(await daily.evaluate(()=>window.IndexPilot.research.published_at),changed.published_at);
      assert.equal(await daily.evaluate(()=>window.IndexPilot.research.indices.SENSEX.series.at(-1)[1]),ref.indices.SENSEX.series.at(-1)[1]);
      assert.deepEqual(errors,[]);
    } finally { await daily.close(); }
    // Replay both feeds in isolation so published listings cannot change the session.
    for (const day of ['2026-12-24','2026-12-23']) {
      const expiring = day === '2026-12-24';
      const nav = await offlinePage(browser,{viewport:{width:1280,height:900}});
      const errors = [];
      nav.on('pageerror', error => errors.push(error.message));
      try {
        const now = Date.parse(day+'T10:00:34+05:30');
        await nav.clock.setFixedTime(new Date(now));
        const primary = quoteSnapshot(now);
        const secondary = quoteSnapshot(now,true,expiring ? 'SENSEX' : null);
        await nav.route('**/*', route => {
          const request = route.request(), url = new URL(request.url());
          if (url.hostname === 'script.google.com') {
            return route.fulfill({json:url.searchParams.has('_cb') ? primary : secondary});
          }
          if (url.hostname !== '127.0.0.1' || request.resourceType() === 'fetch') return route.abort();
          return route.continue();
        });
        const ready = () => nav.waitForFunction(()=>window.IndexPilot?.feed.verified &&
          document.getElementById('marketClockText').textContent === 'Live quotes');
        await nav.goto(page.url());
        await ready();
        await nav.evaluate(async ()=>{ await document.fonts.ready; });
        const view = async (symbol,tab) => {
          assert.equal(await nav.locator('.sym-btn.active').getAttribute('data-sym'),symbol);
          assert.equal(await nav.locator('.res-tab-btn.active').getAttribute('data-tab'),tab);
          assert(await nav.locator('#panel-'+tab).isVisible(),symbol+' '+tab+' on '+day);
        };
        const select = sym => nav.locator('[data-sym="'+sym+'"]').click();
        await view('NIFTY','regime');
        if (expiring) {
          await select('SENSEX');
          await view('SENSEX','regime');
          assert.match(await nav.locator('#expiryActivity').innerText(),/24 Dec/);
          assert.match(await nav.locator('#activeExpirySelect option:checked').textContent(),/2026-12-29/);
          await select('NIFTY');
          const positions = () => nav.locator('#symbolSegmented button').evaluateAll(buttons =>
            buttons.map(button => {
              const {x,y,width,height} = button.getBoundingClientRect();
              return {symbol:button.dataset.sym,x,y,width,height};
            }));
          for (const width of [1440,1120,1280]) {
            await nav.setViewportSize({width,height:900});
            const live = await positions();
            await nav.evaluate(time=>window.updateMarketClock(time),now+61000);
            assert.match(await nav.locator('#marketClockText').innerText(),/quotes not live/);
            const delayed = await positions();
            assert.deepEqual(delayed,live,'Quote age moved index targets at '+width+'px');
            await nav.evaluate(()=>window.updateMarketClock());
            assert.equal(await nav.locator('#marketClockText').innerText(),'Live quotes');
            assert.deepEqual(await positions(),live,'Quote recovery moved index targets at '+width+'px');
            // Click the old point. A locator click would silently follow a moving target.
            const target = delayed.find(b=>b.symbol==='SENSEX');
            await nav.mouse.click(target.x+target.width/2,target.y+target.height/2);
            await view('SENSEX','regime');
            await select('NIFTY');
          }
          await select('SENSEX');
          await nav.locator('[data-tab="zerodte"]').click();
          await view('SENSEX','zerodte');
          assert.equal(await nav.locator('#zerodteContractBadge').innerText(),'SENSEX · '+day);
          await nav.evaluate(()=>window.IndexPilot.refresh(true));
          assert.equal(await nav.evaluate(()=>window.IndexPilot.feed.kind),'unchanged');
          assert(await nav.evaluate(()=>window.IndexPilot.statusFor('SENSEX').verified));
          await view('SENSEX','zerodte');
          await select('NIFTY');
          await view('NIFTY','regime');
          await select('SENSEX');
          await view('SENSEX','zerodte');
          await nav.reload();
          await ready();
          await select('SENSEX');
          await view('SENSEX','regime');
          await nav.locator('[data-tab="zerodte"]').click();
          await nav.locator('[data-tab="regime"]').click();
          await select('NIFTY');
          await select('SENSEX');
        } else {
          // Only NIFTY should remember Smile on the return trip.
          await nav.locator('[data-tab="smile"]').click();
          await nav.setViewportSize({width:390,height:844});
          await nav.selectOption('#phoneSymbol','SENSEX');
          await view('SENSEX','regime');
          assert.equal(await nav.locator('#expiryActivity').textContent(),'');
          await nav.selectOption('#phoneSymbol','NIFTY');
          await view('NIFTY','smile');
          await nav.selectOption('#phoneSymbol','SENSEX');
        }
        await view('SENSEX','regime');
        assert.deepEqual(errors,[]);
      } finally { await nav.close(); }
    }
    // The private pilot and the primary collector can update and fail independently.
    const pilotPage = await offlinePage(browser,{...devices['iPhone 14']});
    try {
      const stamp = '2026-12-04T09:17:00+05:30', day = stamp.slice(0,10), expiry = '2026-12-10';
      await pilotPage.clock.setFixedTime(new Date(stamp));
      const keys = {SENSEX:'BSE_INDEX|SENSEX', FINNIFTY:'NSE_INDEX|Nifty Fin Service', MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
      const leg = {option_greeks:{iv:17.25},market_data:{ltp:100,oi:2500}};
      const row = key => {
        const id=(key.startsWith('BSE_')?'BSE_FO|':'NSE_FO|')+key.replace(/\W/g,'');
        return {underlying_key:key,expiry,strike_price:25000,underlying_spot_price:25000,
          call_options:{...leg,instrument_key:id+'CE'},put_options:{...leg,instrument_key:id+'PE'}};
      };
      const pilot = {feed:'index-pilot',schema:1,provider:'Upstox',mode:'snapshot',status:'complete',day,retrieved_at:stamp,
        exchange_session:{day,start:Date.parse(stamp)-120000,end:Date.parse(stamp)+3600000},
        catalogue:{day,indices:Object.fromEntries(Object.keys(keys).map(sym=>[sym,{option_expiries:[expiry],
          contracts:{[expiry]:{lot_size:25,weekly:sym==='SENSEX'}}}]))},
        records:Object.entries(keys).map(([sym,key])=>({label:sym+'|'+expiry,retrieved_at:stamp,data:[row(key)]}))};
      pilot.records.push({label:'quotes',retrieved_at:stamp,data:Object.fromEntries(Object.values(keys).map(k=>[k,{instrument_token:k,timestamp:stamp,last_price:25000}]))});
      const primaryStamp = '2026-12-04T09:16:00+05:30';
      const primary = {schema:1,provider:'Upstox',mode:'snapshot',status:'complete',day,retrieved_at:primaryStamp,
        nfo_session_validated:true,records:['NIFTY','BANKNIFTY'].map((sym,i)=>({label:sym+'|'+expiry,
          retrieved_at:primaryStamp,data:[row(i?'NSE_INDEX|Nifty Bank':'NSE_INDEX|Nifty 50')]}))};
      const pilotUrl = fs.readFileSync(path.join(root,'docs/scripts/index-pilot.js'),'utf8').match(/const url = '([^']+)'/)[1];
      let corrupt = false, scoped = null;
      await pilotPage.route('https://script.google.com/**', route => {
        const payload = route.request().url().startsWith(pilotUrl)
          ? (corrupt ? {...pilot,records:pilot.records.slice(1)} : scoped || pilot) : primary;
        return route.fulfill({json:payload});
      });
      await pilotPage.goto('http://127.0.0.1:'+server.address().port);
      await pilotPage.waitForFunction(()=>window.IndexPilot?.feed.kind==='updated');
      assert.equal(await pilotPage.locator('.sym-btn.active').getAttribute('data-sym'),'NIFTY');
      for (const sym of Object.keys(keys)) {
        await pilotPage.selectOption('#phoneSymbol',sym);
        assert.match(await pilotPage.locator('#snapshotAsOf').textContent(),/^(Live|Snapshot) · .*09:17/);
        assert(!/pilot/i.test(await pilotPage.locator('.data-status-bar').innerText()));
        const detail = await pilotPage.evaluate(s => {const item=window.marketCatalog[s][0];
          return [item.kind,item.lotSize,item.riskAsOf,window.REAL_HISTORICAL_1Y[s].some(r=>r.hvCloseDate==='2026-12-03')];},sym);
        assert.deepEqual(detail,[sym==='SENSEX'?'Weekly':'Monthly',25,'2026-12-03',true]);
      }
      corrupt = true;
      await pilotPage.evaluate(()=>window.IndexPilot.refresh(true));
      assert.equal(await pilotPage.evaluate(()=>window.IndexPilot.feed.kind),'unavailable');
      assert(await pilotPage.evaluate(()=>window.marketCatalog.SENSEX[0].brokerAtmIv===17.25));
      corrupt = false;
      await pilotPage.evaluate(()=>window.IndexPilot.refresh(true));
      assert.equal(await pilotPage.evaluate(()=>window.IndexPilot.feed.kind),'unchanged');
      assert.equal(await pilotPage.evaluate(()=>window.IndexPilot.statusFor('MIDCPNIFTY').verified),false);
      assert.doesNotMatch(await pilotPage.locator('#liveCaptureIntegrity').textContent(),/refresh failed/i);
      assert.doesNotMatch(await pilotPage.locator('#snapshotAsOf').textContent(),/^Live/);
      const later = '2026-12-04T09:17:15+05:30';
      await pilotPage.clock.setFixedTime(new Date(later));
      scoped = {...pilot,status:'partial',retrieved_at:later,catalogue:{day,indices:{MIDCPNIFTY:pilot.catalogue.indices.MIDCPNIFTY}},
        records:pilot.records.filter(r=>r.label==='quotes'||r.label.startsWith('MIDCPNIFTY|'))};
      await pilotPage.evaluate(()=>window.IndexPilot.refresh(true));
      assert.equal(await pilotPage.evaluate(()=>window.IndexPilot.statusFor('MIDCPNIFTY').verified),true);
      assert.equal(await pilotPage.evaluate(()=>window.IndexPilot.statusFor('FINNIFTY').verified),false);
      assert.equal(await pilotPage.evaluate(()=>window.IndexPilot.statusFor('SENSEX').stamp),stamp);
      await pilotPage.selectOption('#phoneSymbol','NIFTY');
      await pilotPage.evaluate(()=>window.syncLiveCloudSnapshot(true));
      // Select the live contract rather than the nearer published closing chain.
      const option=pilotPage.locator('#activeExpirySelect option').filter({hasText:expiry});
      await pilotPage.locator('#activeExpirySelect').selectOption(await option.getAttribute('value'));
      assert.match(await pilotPage.locator('#snapshotAsOf').textContent(),/^(Live|Snapshot) · .*09:16/);
      assert.equal(await pilotPage.locator('.res-tab-btn').count(),4);
      assert.equal(await pilotPage.locator('.sym-btn').count(),5);
      for (const viewport of [{width:390,height:844}, {width:844,height:390}]) {
        await pilotPage.setViewportSize(viewport);
        await pilotPage.locator('[data-tab="smile"]').tap();
        assert(await pilotPage.locator('#panel-smile').isVisible());
        if (viewport.width === 390) {
          // Closing research and the live feed can deliver the same indices in different orders.
          const phoneOrder=['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY'];
          const phoneValues=()=>pilotPage.locator('#phoneSymbol option').evaluateAll(os=>os.map(o=>o.value));
          assert.deepEqual(await phoneValues(),phoneOrder);
          await pilotPage.evaluate(()=>{
            const list=document.querySelector('#symbolSegmented');
            list.append(list.querySelector('[data-sym="SENSEX"]'));
            const picker=document.querySelector('#phoneSymbol');
            picker.append(picker.options[2]);
            list.querySelector('[data-sym="NIFTY"]').click();
          });
          assert.deepEqual(await phoneValues(),phoneOrder);
          assert.equal(await pilotPage.locator('#phoneSymbol').inputValue(),'NIFTY');
          for (const symbol of ['BANKNIFTY','FINNIFTY','SENSEX','MIDCPNIFTY','NIFTY']) {
            await pilotPage.selectOption('#phoneSymbol',symbol);
            assert.equal(await pilotPage.locator('.sym-btn.active').getAttribute('data-sym'),symbol);
          }
          await pilotPage.locator('#activeExpirySelect').selectOption(await option.getAttribute('value'));
        }
        const targets = pilotPage.locator('.workspace-nav a, #phoneSymbol:visible, #symbolSegmented button:visible, #researchTabs button, #activeExpirySelect');
        const missed = await targets.evaluateAll((elements, width) => elements.filter(element => {
          const box = element.getBoundingClientRect();
          return box.width < 44 || box.height < 44 || box.left < 0 || box.right > width;
        }).map(element => element.textContent.trim()), viewport.width);
        assert.deepEqual(missed, [], 'iPhone 14 navigation targets at ' + viewport.width + 'px');
        assert.equal(await pilotPage.evaluate(() => document.documentElement.scrollWidth), viewport.width);
      }
      await pilotPage.setViewportSize({width:390,height:844});
      await pilotPage.locator('[data-tab="regime"]').tap();
      const canvas = pilotPage.locator('#regimeMainCanvas');
      const positions = await canvas.evaluate(el => {
        const chart = Chart.getChart(el), area = chart.chartArea;
        const points = chart.getSortedVisibleDatasetMetas().flatMap(meta => meta.data).filter(p => !p.skip);
        const point = points.find(p => p.x > area.left + 4 && p.x < area.right - 4);
        for (let y = area.top + 4; y < area.bottom; y += 5) {
          for (let x = area.left + 4; x < area.right; x += 5) {
            if (!points.some(p => p.inRange(x,y))) return {point:{x:point.x,y:point.y}, blank:{x,y}};
          }
        }
        throw Error('Missing blank plot area');
      });
      const tooltipVisible = visible => pilotPage.waitForFunction(expected =>
        (Chart.getChart('regimeMainCanvas').tooltip.opacity > 0) === expected, visible);
      for (const action of ['tap','click']) {
        await canvas[action]({position:positions.point}); await tooltipVisible(true);
        await canvas[action]({position:positions.blank}); await tooltipVisible(false);
        await canvas[action]({position:positions.point}); await tooltipVisible(true);
        await pilotPage.locator('#regimeGraphHeading')[action](); await tooltipVisible(false);
      }
    } finally { await pilotPage.close(); }
    for (const viewport of [{width:1440,height:1000},{width:390,height:844}]) {
      const client = await browser.newContext({viewport, isMobile:viewport.width < 500});
      try {
        const tab = await offlinePage(client);
        await tab.clock.setFixedTime(new Date('2026-11-21T08:30:00Z'));
        const errors = [];
        tab.on('pageerror', error => errors.push(error.message));
        const stamp = '2026-11-20T08:46:46.852Z';
        const leg = {option_greeks:{iv:17.25},market_data:{ltp:100,oi:2500}};
        const records = ['NIFTY','BANKNIFTY'].map((sym,i) => {
          const spot = i ? 55050 : 25350;
          return {label:sym+'|2026-11-23',retrieved_at:stamp,data:[{
            expiry:'2026-11-23',underlying_key:i?'NSE_INDEX|Nifty Bank':'NSE_INDEX|Nifty 50',
            underlying_spot_price:spot,strike_price:spot,call_options:{...leg,instrument_key:'NSE_FO|CE'+i},put_options:{...leg,instrument_key:'NSE_FO|PE'+i}
          }]};
        });
        const snapshot = {provider:'Upstox',schema:1,mode:'snapshot',status:'complete',
          day:'2026-11-20',retrieved_at:stamp,nfo_session_validated:true,records};
        let available = true;
        await tab.route('https://script.google.com/**', route => route.abort());
        await tab.route('**/latest-snapshot.json', route => available
          ? route.fulfill({json:snapshot}) : route.abort());
        await tab.goto('http://127.0.0.1:'+server.address().port);
        async function assertFriday() {
          await tab.waitForFunction(() => /20 Nov 2026.*14:16/.test(document.getElementById('snapshotAsOf').textContent));
          assert(await tab.locator('#noResearchExpiry').isHidden());
          // The only captured contract belongs to Monday's 0DTE view, including offline reloads.
          assert(await tab.locator('#activeExpirySelect').isHidden());
          assert.equal(await tab.locator('#activeExpirySelect option').filter({hasText:'2026-11-23'}).count(),0);
          assert.match(await tab.locator('#zerodteContractBadge').innerText(), /2026-11-23/);
          assert.match(await tab.locator('[data-tab="zerodte"]').innerText(),/23 Nov/);
          assert.equal(await tab.locator('[data-tab].active').getAttribute('data-tab'),'zerodte');
          assert(await tab.locator('#zerodtePreview').isVisible());
        }
        await assertFriday();
        available = false;
        await tab.reload();
        await assertFriday();
        assert.deepEqual(errors,[]);
      } finally { await client.close(); }
    }
    // Exercise real controls against deterministic snapshots with all network
    // calls confined to this fixture server. The second capture moves the ATM.
    const {fixture,indices}=require('./test_positions.cjs');
    const positionPage=await offlinePage(browser,{...devices['iPhone 14']});
    try {
      const page=positionPage;
      const errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      const url='http://127.0.0.1:'+server.address().port;
      const show=async (row,open=false)=>{
        await page.clock.setFixedTime(new Date(row.snapshotId+500));
        await page.evaluate(({row,open})=>{
          let host=document.getElementById('positionTest');
          if (!host) {
            host=document.createElement('section');
            host.className='position-study';host.id='positionTest';
            document.body.prepend(host);
          }
          PositionPanel.show(host,row,row.atm,window.black76Greeks);
          if (open) host.querySelector('.ps-toggle').click();
        },{row,open});
      };
      const host=page.locator('#positionTest');
      await page.clock.setFixedTime(new Date(fixture('NIFTY').snapshotId+500));
      await page.goto(url);
      assert.equal(await page.locator('#positionSmile,#positionExpiry').count(),2);
      for(const [i,symbol] of indices.entries()){
        await show(fixture(symbol),i===0);
        assert.match(await host.locator('.ps-name').innerText(),new RegExp('^'+symbol+' '));
        assert.match(await host.locator('.ps-stats').innerText(),/23\.50/);
        assert.equal(await host.locator('[name=when]').inputValue(),String(Date.parse('2026-12-28T09:15:00+05:30')));
        if (i===0) {
          await host.locator('[data-act=add]').click();
          assert.equal(await host.locator('[data-leg]').count(),3);
          // Each dynamically added leg needs distinct form names as well as spoken labels.
          const fields = await host.locator('.ps-legs input, .ps-legs select').evaluateAll(nodes =>
            nodes.map(el => [el.name || el.id, el.getAttribute('aria-label')]));
          assert.deepEqual(fields, [1,2,3].flatMap(n => [
            ['leg'+n+'-direction', 'Action '+n], ['leg'+n+'-k', 'Strike '+n],
            ['leg'+n+'-side', 'Option '+n], ['leg'+n+'-qty', 'Lots '+n],
          ]));
          await host.locator('[data-act=pair]').click();
          await host.locator('[name=mode]').selectOption('flat');
          await host.locator('[name=iv]').fill('13');
          await host.locator('[name=fees]').fill('50');
          assert.match(await host.locator('.ps-outcome').innerText(),/14,077/);
          await host.locator('[name=fees]').fill('0');
        }
        await host.locator('[data-act=pin]').click({timeout:3000});
        assert(await host.locator('[data-field=k]').first().isDisabled());
      }
      await page.reload();
      for(const [i,symbol] of indices.entries()){
        const row=fixture(symbol,true);
        await show(row,i===0);
        assert.equal(await host.locator('[data-field=k]').first().inputValue(),'25300');
        assert.match(await host.locator('.ps-change').innerText(),/4,520\.75/);
        assert.equal(await host.locator('.ps-bar').count(),8);
        assert(await host.evaluate(h=>h.scrollWidth<=h.clientWidth+1));
        row.chain[1].pKey+='changed';
        await show(row);
        assert.equal(await host.locator('.ps-bar').count(),0);
        assert.match(await host.locator('.ps-warning').innerText(),/changed/);
        await host.locator('[data-act=clear]').click();
        assert(await host.locator('[data-field=k]').first().isEnabled());
      }
      assert.deepEqual(errors,[]);
    } finally {await positionPage.close();}

    const buyerPage=await offlinePage(browser,{...devices['iPhone 14']});
    try {
      await require('./expiry_buyer_controls.cjs')(buyerPage,'http://127.0.0.1:'+server.address().port);
    } finally {await buyerPage.close();}
    const replayPage=await offlinePage(browser,{...devices['iPhone 14']});
    try {
      await require('./expiry_replay_controls.cjs')(replayPage,'http://127.0.0.1:'+server.address().port);
    } finally {await replayPage.close();}

    console.log('DOM passed: four research tabs, 10 expiries, real Chart.js reuse, captured smile points, expiry-day curves and mobile layouts, zero missing IDs or JS errors.');
  } finally { await browser.close(); server.close(); }
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});
