// Browser integration checks exercise the actual shipped page and chart libraries.
const assert = require('node:assert/strict');
const fs = require('node:fs');
require('../../scripts/stage_backtest.cjs').stageProject();
const path = require('node:path');
const http = require('node:http');
const {chromium, devices} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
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
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1000}});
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
    assert((await page.locator('#kpiSpot').textContent()).includes('25,116'));
    assert.equal(await page.locator('#shareDesk').count(),0);
    assert.equal(await page.locator('#workspaceTitle').textContent(),'Volatility research');
    // The guide and its chapter links work even when scripts or broker feeds are unavailable.
    async function openLinkedPage(source, link) {
      const original = source.url();
      const destination = new URL(await link.getAttribute('href'), original).href;
      const [opened] = await Promise.all([source.context().waitForEvent('page'), link.click()]);
      await opened.waitForURL(destination);
      assert.equal(source.url(), original);
      assert.equal(await opened.evaluate(()=>window.opener), null);
      return opened;
    }
    const guideContext = await browser.newContext({javaScriptEnabled:false, viewport:{width:320,height:740}});
    const research = await guideContext.newPage();
    await research.goto(page.url());
    assert.equal(await research.locator('#workspaceOptions a[href^="documentation.html"]').count(), 0, 'Research panels should have no guide links');
    const guideTab = research.locator('#wsBacktestBtn + a');
    assert.equal(await guideTab.textContent(), 'Documentation');
    const guide = await openLinkedPage(research, guideTab);
    assert.equal(await guide.title(), 'Documentation | Volatility Lab');
    assert.equal(await guide.locator('.workspace-nav [aria-current="page"]').textContent(), 'Documentation');
    for (const hash of await guide.locator('a[href^="#"]').evaluateAll(links => links.map(a=>a.hash))) {
      assert.equal(await guide.locator(hash).count(), 1, hash + ' chapter is missing');
    }
    async function caseRows(id) {
      return guide.locator('#' + id + ' tbody tr').evaluateAll(rows => rows.map(row => [
        row.querySelector('time').dateTime,
        ...Array.from(row.cells).slice(1, 4).map(cell=>Number(cell.textContent.trim().replace(/[,％%]/g, '')))
      ]));
    }
    // Static teaching cases. Source revision 2280c4f pins closing IV and index closes,
    // plus the NSE closing chain priced by eod-desk.js. Daily publications may advance.
    assert.deepEqual(await caseRows('sensex-history'), [
      ['2026-11-27', 16.31, 17.72, 16.49],
      ['2026-11-30', 18.79, 19.51, 16.42],
      ['2026-12-01', 18.63, 20.12, 16.70],
      ['2026-12-02', 19.05, 21.04, 16.58],
      ['2026-12-03', 16.28, 20.81, 16.62]
    ]);
    assert.deepEqual(await caseRows('nifty-term'), [
      ['2026-12-08', 196.40, 145.90, 14.30],
      ['2026-12-15', 311.25, 232.80, 14.66],
      ['2026-12-22', 390.05, 281.75, 14.38],
      ['2026-12-29', 448.70, 316.05, 13.88]
    ]);
    const figures = guide.locator('figure img');
    assert.deepEqual(await figures.evaluateAll(images => images.map(img => new URL(img.src).pathname.split('/').pop())), [
      'two-price-paths.png', 'nifty-call-payoff.png', 'sensex-volatility.png', 'sensex-iv-distribution.png',
      'nifty-term.png', 'nifty-smile.png', 'nifty-fixed-strike.png', 'nifty-call-greeks.png',
      'nifty-structure-payoffs.png', 'nifty-expiry-observations.png', 'nifty-expiry-profile.png', 'banknifty-trade-costs.png'
    ]);
    const replay = JSON.parse(fs.readFileSync(path.join(root, 'archive/backtest/replay/NIFTY-2026-12-03.json')));
    const afternoon = replay.points.find(p => p.at.startsWith('2026-12-03T15:15:44'));
    const plotted = await page.evaluate(point => OptionsCharts.smile({
      spot: point.spot, atm: point.atm,
      chain: point.chain.map(r => ({k:r[0], uCallIv:r[2], uCallDelta:r[3], uPutIv:r[7], uPutDelta:r[8]}))
    }), afternoon);
    const smileRows = await guide.locator('#smile-strikes tbody tr').evaluateAll(rows =>
      rows.map(r => [Number(r.cells[1].textContent.replaceAll(',', '')), parseFloat(r.cells[2].textContent)]));
    assert.deepEqual(smileRows, plotted.map(mark => [mark.strike, Number(mark.iv.toFixed(2))]));
    const november = JSON.parse(fs.readFileSync(path.join(root, 'volatility_lab/data/nifty_option_quotes_2026-12-01.json')));
    const contract = november.broker_option_chain.find(row => row.strike_price === 25250);
    const sensitivities = await guide.locator('#greeks-example tbody tr').evaluateAll(rows =>
      rows.map(r => Array.from(r.cells).slice(1).map(c => parseFloat(c.textContent.replace('−', '-')))));
    assert.deepEqual(sensitivities, ['iv', 'delta', 'gamma', 'vega', 'theta'].map(field =>
      [contract.call_options.option_greeks[field], contract.put_options.option_greeks[field]]));
    const extract = JSON.parse(fs.readFileSync(path.join(root, 'docs/guide/nifty-expiry-chain-2026-12-08.json')));
    const capturedChain = await page.evaluate(e => ExpiryChain.capture(e.record, 'NIFTY', e.day, e.retrieved_at), extract);
    const center = capturedChain.rows.find(r => r.k === capturedChain.atm);
    assert.deepEqual([capturedChain.atm, center.call[1], center.put[1]], [26100, 59.60, 41.80]);
    // The guide contains a redacted extract without instrument IDs. Its worked
    // example can be recomputed, but must not count as a verified live pair.
    assert.equal(capturedChain.iv,null);
    const illustratedIv = (center.call[0]+center.put[0])/2;
    assert((await guide.locator('#expiry').textContent()).includes(illustratedIv.toFixed(3) + '%'));
    assert.equal(await guide.locator('#expiry-chain-case tr').filter({hasText:'Last price'}).locator('td').first().textContent(), center.call[1].toFixed(2));
    assert.match(await guide.locator('#first-contract tbody tr').last().innerText(), /25,930\.51[\s\S]*\+84\.11/);
    const closes = await guide.locator('#forecast-outcome tbody td:nth-child(2)').allTextContents();
    const levels = closes.map(value => Number(value.replaceAll(',', '')));
    const squaredReturns = levels.slice(1).map((close, i) => Math.log(close / levels[i]) ** 2);
    const realized = 100 * Math.sqrt(245 * squaredReturns.reduce((a, b) => a + b, 0) / squaredReturns.length);
    assert.equal(realized.toFixed(2), '6.96');
    assert.match(await guide.locator('#forecasts').innerText(), /6\.96% annualized realized volatility/);
    const legResults = await guide.locator('#banknifty-legs tbody td:last-child').allTextContents();
    assert.deepEqual(legResults, ['+332.45', '−334.20', '−134.65', '+137.50']);
    const chapterIds = await guide.locator('article section').evaluateAll(items => items.map(el => el.id));
    const indexedIds = await guide.locator('#contents .course-unit a').evaluateAll(items => items.map(a => a.hash.slice(1)));
    assert.deepEqual(indexedIds, chapterIds, 'The course index follows the actual lesson order');
    assert.equal(await guide.locator('#book-map dt').count(), 3);
    assert.equal(await guide.locator('article section .book-reference').count(), chapterIds.length - 1);
    assert.equal(await guide.locator('article section .lesson-tool a').count(), chapterIds.length - 1);
    const entryMarks = await guide.locator('#parity-case tbody tr').evaluate(row =>
      Array.from(row.cells, cell => Number(cell.textContent.replaceAll(',', ''))));
    const [strike, call, put, future] = entryMarks;
    const termYears = (26 - 10 / 1440) / 365;
    const synthetic = strike + (call - put) * Math.exp(0.060620585 * termYears);
    assert.equal(synthetic.toFixed(2), '25783.22');
    assert.equal((synthetic - future).toFixed(2), '-6.08');
    assert.match(await guide.locator('#parity').innerText(), /25,783\.22[\s\S]*−6\.08 points/);
    const laterVariance = squaredReturns.slice(1).reduce((sum, r) => sum + r, 0);
    assert.equal((100 * Math.sqrt(245 * laterVariance / 3)).toFixed(2), '8.00');
    assert.match(await guide.locator('#variance-case').innerText(), /8\.00%/);
    const expiryLevel = 25930.51;
    const payoffText = await guide.locator('#structures .trader-question').innerText();
    const straddle = expiryLevel - 25650 - 196.40 - 145.90;
    const strangle = expiryLevel - 25700 - 124.45 - 169.60;
    const spread = 50 - (196.40 - 169.60);
    for (const result of [straddle, strangle, spread]) assert(payoffText.includes(Math.abs(result).toFixed(2)));
    const exercises = guide.locator('#reading details');
    assert.equal(await exercises.count(), 3);
    for (const exercise of await exercises.all()) {
      await exercise.locator('summary').click();
      assert(await exercise.locator('p').isVisible());
    }
    for (const img of await figures.all()) {
      await img.scrollIntoViewIfNeeded();
      await img.evaluate(el=>el.decode());
      assert(await img.evaluate(el=>el.naturalWidth > 0 && el.alt.length > 0));
    }
    for (const links of [research.locator('a[href^="documentation.html"]'), guide.locator('a[href]:not([href^="#"])')]) {
      assert(await links.evaluateAll(items=>items.every(a=>a.target==='_blank' && a.relList.contains('noopener'))));
    }
    const pageCount = guideContext.pages().length;
    for (const link of await guide.locator('#contents a').all()) {
      const hash = await link.getAttribute('href');
      await link.click();
      assert.equal(new URL(guide.url()).hash, hash);
      const heading = guide.locator(hash + ' h2');
      assert(await heading.evaluate(el => {
        const box = el.getBoundingClientRect();
        return box.bottom > 0 && box.top < window.innerHeight;
      }));
      await guide.locator(hash + ' .contents-return').click();
      assert.equal(new URL(guide.url()).hash, '#contents');
    }
    assert.equal(guideContext.pages().length, pageCount, 'Moving between chapters stays in one tab');
    await guide.locator('#contents a[href="#volatility"]').click();
    await guide.getByText('How the Lab calculates HV and the spread', {exact:true}).click();
    assert(await guide.getByText('HV10 needs 11 closing levels', {exact:false}).isVisible());
    assert.equal(await guide.evaluate(()=>document.documentElement.scrollWidth), 320);
    const book = guide.getByRole('link', {name:'Wiley edition'});
    await guideContext.route(await book.getAttribute('href'), route=>route.fulfill({contentType:'text/html',body:'<title>Book</title>'}));
    await openLinkedPage(guide, book);
    await openLinkedPage(guide, guide.getByRole('link', {name:'Backtest',exact:true}));
    await guideContext.close();
    for (const width of [320,390,430]) {
      await page.setViewportSize({width,height:844});
      await page.waitForFunction(()=>Chart.getChart('regimeMainCanvas')?.width<=innerWidth);
      await page.evaluate(()=>window.scrollTo(0,0));
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
      assert((await page.locator('#regimeMainCanvas').boundingBox()).y < 700,'Chart must start in the first phone viewport');
      assert(await page.locator('#liveCaptureIntegrity').isVisible());
      assert(await page.locator('#phoneCoverage').isVisible());
      assert(await page.locator('#regimeExplanation').isHidden());
      assert(await page.locator('#kpiExpMove').isHidden());
      if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'mobile-regime-'+width+'.png'),fullPage:true});
      if (width===390) {
        const chart = await page.locator('#regimeMainCanvas').boundingBox();
        assert(await page.evaluate(()=>Chart.getChart('regimeMainCanvas').scales.x.ticks.length <= 4));
        assert(chart.y + chart.height < 810, 'Full volatility chart must fit the phone fixture');
        await page.selectOption('#phoneMetric','spread');
        assert.match(await page.locator('#regimeGraphHeading').innerText(),/risk premium/);
        await page.selectOption('#phoneMetric','levels');
      }
    }
    await page.locator('.chart-help').click();
    assert(await page.locator('#regimeExplanation').isVisible());
    assert(await page.locator('#regimeCoverage').isVisible());
    await page.locator('.chart-help').click();
    await page.locator('.quote-toggle').click();
    assert(await page.locator('#kpiExpMove').isVisible());
    assert(await page.locator('#kpiForwardSub').isVisible());
    await page.locator('.quote-toggle').click();
    await page.setViewportSize({width:1440,height:1000});
    assert(await page.locator('#regimeExplanation').isVisible());
    assert(await page.locator('#kpiExpMove').isVisible());
    assert(await page.locator('#phoneSymbol').isHidden());
    await page.waitForFunction(()=>Chart.getChart('regimeMainCanvas').scales.x.ticks.length > 4);
    assert.equal(await page.locator('#activeExpirySelect option:checked').getAttribute('label'),null);
    const captured=await page.evaluate(()=>window.marketCatalog.NIFTY[Number(document.getElementById('activeExpirySelect').value)].brokerAtmIv);
    assert.equal(await page.locator('#kpiAtmIv').textContent(),captured.toFixed(2)+'%','Headline IV matches captured chart source');
    await page.locator('#syncDesk').click();
    await page.waitForFunction(()=>document.getElementById('syncDesk').getAttribute('aria-busy')==='false');
    assert.match(await page.locator('#refreshStatus').textContent(),/Market refresh failed/,'Offline refresh is visibly reported');
    assert.equal(await page.locator('#refreshButtonLabel').textContent(),'Refresh');
    if(process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'research-desktop.png'),fullPage:true});
    assert.equal(await page.locator('#syncDesk').getAttribute('aria-label'),'Refresh market data');
    assert.equal(await page.locator('#kpiHv10Sub').count(),0);
    assert.equal(await page.locator('#smileKpiStrip').count(),0);
    assert(!/Black-76|Broker/.test(await page.locator('#kpiIvRankSub').textContent()));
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
    assert.deepEqual(vrp.labels,['VRP Spread: IV − HV30 (pp)','Spread: IV − HV10 (pp)']);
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
    assert(await page.locator('#workspaceBacktest').isHidden());
    const archive=await require('./test_rolling_replay.cjs').driveFixture();
    const endpoint=fs.readFileSync(path.join(root,'docs/scripts/rolling-workspace.js'),'utf8').match(/const endpoint='([^']+)'/)[1];
    let addWindow=false, correctedWindow=false, staleReply=false;
    const rollingRequests=[];
    await page.route(endpoint+'*',route=>{
      const params=Object.fromEntries(new URL(route.request().url()).searchParams);
      if (params.action==='replay') rollingRequests.push(JSON.parse(params.config));
      const json=archive.reply(params);
      if (params.action==='replay' && staleReply) json.generation='1'.repeat(64);
      if (params.action==='catalog') {
        if (correctedWindow) json.generation='b'.repeat(64);
        if (addWindow) json.windows.push({...json.windows[0],name:'NIFTY_2026-11-19_2026-11-20.zip',
          first:'2026-11-19',last:'2026-11-19'});
      }
      return route.fulfill({json,headers:{'Access-Control-Allow-Origin':'*'}});
    });
    await page.locator('#wsBacktestBtn').click();
    assert.equal(await page.locator('#workspaceBacktest a[href*="documentation"], #rollingHedge, #rollingWidth, #rollingLoss').count(),0);
    assert.equal(await page.locator('a[href="documentation.html"]').count(),1);
    await page.locator('#rollingRun:enabled').waitFor();
    assert.equal(await page.locator('#rollingFolder,#rollingFiles').count(),0);
    addWindow=true;
    await page.evaluate(()=>window.dispatchEvent(new Event('online')));
    await page.waitForFunction(()=>document.getElementById('rollingTo').value==='2026-11-19');
    addWindow=false;
    await page.locator('#rollingRefresh').click();
    await page.waitForFunction(()=>document.getElementById('rollingFrom').value==='2026-11-18');
    await page.locator('#rollingExit').fill('09:30');
    await page.locator('#rollingRun').click();
    await page.locator('#rollingResults').waitFor();
    assert.match(await page.locator('#rollingAmount').textContent(),/-6.00 premium points/);
    assert.equal(rollingRequests[0].loss,null);
    assert.equal(await page.locator('#rollingDrawdown').textContent(),'6.00 pts');
    assert.match(await page.locator('#rollingWorst').textContent(),/2026-11-18/);
    assert(await page.locator('#rollingComparison').isHidden());
    await page.locator('#rollingForm details > summary').click();
    await page.locator('#rollingHvMin').fill('0');
    await page.locator('#rollingRun').click();
    await page.locator('#rollingComparison').waitFor();
    assert.equal(rollingRequests.length,2,'Comparing conditions must reuse the same price request');
    assert.equal(rollingRequests[1].hvMin,null);
    assert.equal(await page.locator('#rollingComparisonRows tr').count(),2);
    assert.match(await page.locator('#rollingComparisonRows tr').last().innerText(),/-6.00/);
    await page.locator('#rollingHvMin').fill('');
    await page.locator('#rollingForm details > summary').click();
    await page.locator('#rollingFrom').fill('2026-11-17');
    await page.locator('#rollingRun').click();
    await page.locator('#rollingResults').waitFor();
    assert.match(await page.locator('#rollingAmount').textContent(),/-6.00 premium points on completed trades only/);
    assert.match(await page.locator('#rollingCounts').textContent(),/1 closed.*1 incomplete/);
    assert(await page.locator('#rollingStats').isHidden());
    const csvDownload=page.waitForEvent('download');
    await page.locator('#rollingCsv').click();
    const exported=await csvDownload;
    assert.equal(exported.suggestedFilename(),'rolling-options-replay.csv');
    const rollingCsv=fs.readFileSync(await exported.path(),'utf8');
    assert(rollingCsv.includes(archive.reply({action:'catalog'}).generation));
    assert(rollingCsv.includes(archive.reader.version));
    correctedWindow=true;
    await page.evaluate(()=>window.dispatchEvent(new Event('online')));
    await page.waitForFunction(()=>document.getElementById('rollingStatus').textContent.includes('archive changed'));
    assert(await page.locator('#rollingResults').isHidden());
    assert.equal(await page.locator('#rollingFrom').inputValue(),'2026-11-17');
    correctedWindow=false;
    staleReply=true;
    await page.locator('#rollingRun').click();
    await page.waitForFunction(()=>document.getElementById('rollingStatus').textContent.includes('replay version changed'));
    assert(await page.locator('#rollingResults').isHidden());
    staleReply=false;

    await page.route('**/backtest-data/historical-prices.json',route=>route.abort());
    await page.locator('#recordedMode').click();
    await page.locator('#btAddLeg').waitFor();
    await page.waitForFunction(()=>document.getElementById('btLoadStatus').textContent.includes('Older daily prices are unavailable'));
    assert(await page.locator('#btPriceHistory').isHidden());
    assert(await page.locator('#runBacktestBtn').isEnabled());
    assert.equal(await page.locator('#btPresetSelect,#cxStructure,#btModeRules').count(),0);
    const expiryPicker=page.locator('#btAdvanced #btExpirySelect');
    const expiryValues=()=>expiryPicker.locator('option').evaluateAll(options=>options.map(o=>o.value));
    assert(await expiryPicker.isHidden());
    assert.equal(await expiryPicker.inputValue(),'');
    assert.equal(await page.locator('#btLegs [data-leg]').count(),2);
    assert(await page.locator('#runBacktestBtn').isEnabled());
    assert(await page.locator('#btResults').isHidden());
    // The initial template runs as shown. Archived marks are a separate, explicit retry.
    await page.locator('#cxFrom').fill('2026-11-11');
    await page.locator('#cxTo').fill('2026-11-11');
    await page.locator('#cxStart').fill('09:22');
    await page.locator('#cxExit').fill('15:15');
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btResults').waitFor();
    if (await page.locator('#btRetryMarks').isVisible()) {
      await page.locator('#btRetryMarks').click();
      await page.locator('#btResults').waitFor();
      assert.match(await page.locator('#btSimpleTrades').textContent(),/Historical marks only/);
      assert(await page.locator('#btRetryMarks').isHidden());
    }
    assert.equal(await page.locator('#btLedgerBody tr').count(),1);
    await page.locator('.bt-trade-details > summary').click();
    const riskPanel=page.locator('#btLedgerBody details').filter({hasText:'Entry exposure, stress and stops'});
    await riskPanel.locator('summary').click();
    await riskPanel.locator('p').first().waitFor({state:'attached'});
    assert.match(await riskPanel.textContent(),/Short calls ₹.+short puts ₹.+signed delta notional/i);
    assert.match(await riskPanel.textContent(),/Full repricing unavailable/);
    await page.locator('.bt-trade-details > summary').click();
    await page.unroute('**/backtest-data/historical-prices.json');
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    await page.waitForFunction(()=>document.getElementById('btLoadStatus').textContent.includes('Archive updated')
      && document.getElementById('btRetry').hidden);
    // New recordings update archive coverage without replacing the selected strategy or its result.
    const originalManifest=JSON.parse(fs.readFileSync(path.join(root,'docs/backtest-data/replay/manifest.json'),'utf8'));
    const nextManifest={...originalManifest, archiveRevision:'9'.repeat(40)};
    await page.route('**/backtest-data/replay/manifest.json',route=>route.fulfill({json:nextManifest}));
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
    await page.waitForFunction(()=>document.getElementById('btLoadStatus').textContent.includes('Archive updated'));
    assert.equal(await page.locator('#cxFrom').inputValue(),'2026-11-11');
    assert(await page.locator('#btResults').isVisible());
    assert.equal(await page.locator('#btLedgerBody tr').count(),1);
    await page.unroute('**/backtest-data/replay/manifest.json');
    await page.route('**/backtest-data/replay/NIFTY-2026-11-12.json*', route=>route.abort());
    await page.locator('#cxTo').fill('2026-11-12');
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btResults').waitFor();
    assert.equal(await page.locator('#btLedgerBody tr').count(),1);
    assert.match(await page.locator('#btSimpleAmount').textContent(),/on completed trades only/);
    assert.match(await page.locator('#btCoverageReason').textContent(),/Recording unavailable/);
    assert(await page.locator('#btChartFrame').isHidden());
    await page.unroute('**/backtest-data/replay/NIFTY-2026-11-12.json*');
    await page.locator('#btAdvanced > summary').click();
    await page.locator('#btPriceMode').selectOption('verified');
    await page.locator('#btAdvanced > summary').click();
    assert.equal(await page.locator('#btAdvanced').getAttribute('open'),null);
    await page.setViewportSize({width:390,height:844});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Default template fits a phone');
    await page.locator('#btTemplate').selectOption('stoppedStraddle');
    await page.locator('#btApplyTemplate').click();
    const legStops=page.locator('#btLegs input[data-field="stopPct"]');
    assert.deepEqual(await legStops.evaluateAll(inputs=>inputs.map(input=>input.value)),['25','25']);
    await legStops.last().fill('30');
    await page.locator('#btAdvanced > summary').click();
    const slipUnit=page.locator('#btSlipUnit'), slipAmount=page.locator('#btSlippageTicks');
    assert.equal(await slipUnit.inputValue(),'ticks');
    await slipUnit.selectOption('percent');
    await slipAmount.fill('0.25');
    assert.equal(await slipAmount.getAttribute('step'),'any');
    await page.locator('#btSavedSetups > summary').click();
    await page.locator('#btSetupName').fill('Independent leg stops');
    await page.locator('#btSaveSetup').click();
    await slipUnit.selectOption('ticks');
    await slipAmount.fill('1');
    await legStops.first().fill('');
    await page.locator('#btLoadSetup').click();
    assert.deepEqual(await legStops.evaluateAll(inputs=>inputs.map(input=>input.value)),['25','30']);
    assert.equal(await slipUnit.inputValue(),'percent');
    assert.equal(await slipAmount.inputValue(),'0.25');
    assert.equal(await page.locator('#btSlipLabel').textContent(),'%');
    await slipUnit.selectOption('ticks');
    await slipAmount.fill('0');
    await page.locator('#btAdvanced > summary').click();
    await page.locator('#btSavedSetups > summary').click();
    await page.locator('#btLegs button').last().click();
    await page.locator('#btLegs button').last().click();
    await page.locator('#btAddLeg').click();
    assert.equal(await page.locator('#btLegs [data-leg]').count(),1);
    const kinds=page.locator('[data-field="kind"]');
    await kinds.first().selectOption('PE');
    await page.locator('#btSymbolSelect').selectOption('FINNIFTY');
    await page.locator('#cxFrom').fill('2026-03-30');
    await page.locator('#cxTo').fill('2026-03-30');
    assert.deepEqual(await expiryValues(),['']);
    assert(await expiryPicker.isDisabled());
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btResults').waitFor();
    assert.match(await page.locator('#cxSkipped').textContent(),/option recording is missing/);
    assert.match(await page.locator('#btSimpleTrades').textContent(),/Days with incomplete entry data: 1/);
    const fixtureDays=JSON.parse(fs.readFileSync(path.join(root,'archive/backtest/replay/manifest.json'))).sessions;
      for (const symbol of ['NIFTY','BANKNIFTY']) {
        await page.locator('#btSymbolSelect').selectOption(symbol);
        await page.locator('#cxFrom').fill('2026-11-08');
        await page.locator('#cxTo').fill('2026-11-08');
        await page.locator('#runBacktestBtn').click();
        await page.locator('#btResults').waitFor();
        assert.match(await page.locator('#cxSkipped').textContent(),/8 Nov 2026.*outside exchange trading hours/);
        assert(await page.locator('#btRetryMarks').isHidden());
      }
    // NIFTY has a recording on Nov 27 but no Dec 8 contract in that file. Daily closes are optional.
    await page.locator('#btSymbolSelect').selectOption('NIFTY');
    await page.locator('#cxFrom').fill('2026-11-27');
    await page.locator('#cxTo').fill('2026-11-30');
    await page.locator('#btAdvanced > summary').click();
    assert(await expiryPicker.isVisible());
    assert.equal(await page.locator('#btPriceMode').inputValue(),'verified');
    await page.locator('#btPriceMode').selectOption('marks');
    assert.deepEqual(await expiryValues(),['','2026-12-01','2026-12-08']);
    await expiryPicker.selectOption('2026-12-08');
    await page.locator('#cxWeekday').selectOption('5');
    assert.deepEqual(await expiryValues(),['','2026-12-01']);
    assert.equal(await expiryPicker.inputValue(),'','Dropping the selected contract restores automatic expiry');
    await page.locator('#cxWeekday').selectOption('ALL');
    await expiryPicker.selectOption('2026-12-08');
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btResults').waitFor();
    assert.match(await page.locator('#cxSkipped').textContent(),/27 Nov 2026.*option recording is missing/);
    assert.match(await page.locator('#btSimpleTrades').textContent(),/Total profit and win rate are unavailable/);
    // Sessions after a selected expiry cannot have a trade in that contract.
    await page.locator('#cxTo').fill('2026-12-02');
    assert.equal(await expiryPicker.inputValue(),'2026-12-08','A still-recorded selection survives a date change');
    await page.locator('#btExpirySelect').selectOption('2026-12-01');
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btResults').waitFor();
    assert.doesNotMatch(await page.locator('#cxSkipped').textContent(),/2 Dec 2026/);
    await page.locator('#btExpirySelect').selectOption('');
    await page.locator('#btAdvanced > summary').click();
    for (const symbol of ['NIFTY','BANKNIFTY','SENSEX','FINNIFTY','MIDCPNIFTY']) {
      await page.locator('#btSymbolSelect').selectOption(symbol);
      assert((await page.locator('#btLatest').textContent()).includes('trading days'));
      const fixture=fixtureDays.find(s=>s.symbol===symbol && s.date==='2026-12-04');
      const newest=await page.locator('#cxTo').inputValue();
      assert(newest>=fixture.date);
      await page.locator('#cxFrom').fill(fixture.date);
      await page.locator('#cxTo').fill(fixture.date);
      const localFile=path.join(root,'docs/backtest-data/replay',fixture.file);
      const publicDay=JSON.parse(fs.existsSync(localFile) ? fs.readFileSync(localFile)
        : require('node:zlib').gunzipSync(fs.readFileSync(localFile+'.gz')));
      const priced=[publicDay,...Object.values(publicDay.otherExpiries||{})].filter(contract=>
        contract.points.some(point=>point.chain.some(row=>row[1]>0 || row[6]>0)));
      assert.deepEqual(await expiryValues(),['',...priced.map(c=>c.expiry).sort()],symbol+' lists only priced contracts');
      await page.locator('#cxStart').fill(fixture.first.slice(11,16));
      await page.locator('#cxExit').fill(fixture.last.slice(11,16));
      if (symbol==='MIDCPNIFTY') {
        if (newest===fixture.date) assert((await page.locator('#btLatest').textContent()).includes('recovered minute closes'));
        assert.equal(await page.locator('#cxExit').inputValue(),'15:40');
        await page.locator('#runBacktestBtn').click();
        await page.locator('#btResults').waitFor();
        assert.equal(await page.locator('#btSimpleAmount').textContent(),'No completed trades',
          'The opening 14325 put had no traded closing bar');
        assert.match(await page.locator('#btSimpleTrades').textContent(),/Unresolved exits: 1/);
        assert(await page.locator('#btChartFrame').isHidden());
        await page.locator('#cxExit').fill('15:15');
      }
      await page.locator('#runBacktestBtn').click();
      await page.locator('#btResults').waitFor();
      assert.equal(await page.locator('#btLedgerBody tr').count(),1,symbol+' closes a user-defined put from observed marks');
      assert((await page.locator('#btLedgerBody').textContent()).includes('PE'));
      assert.match(await page.locator('#btLedgerBody').textContent(),/expiry .+units per lot/);
      assert.equal(await page.locator('#btLedgerBody .bt-signals dt').count(),13);
      assert.match(await page.locator('#btBestTrade').textContent(),/\d/);
      assert.match(await page.locator('#btStreaks').textContent(),/^\d+ \/ \d+$/);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Result fits a phone');
    }
    // Removing just the entry rule reproduces the original trade on the same recording.
    const originalNet=await page.locator('#btLedgerBody tr td:last-child').textContent();
    await page.locator('#btAdvanced > summary').click();
    assert(await page.locator('#btCompareRules').isDisabled());
    const conditionsToggle=page.locator('#btAdvanced summary').filter({hasText:/^Entry conditions$/});
    await conditionsToggle.click();
    await page.locator('#cx_on_dte').check();
    await page.locator('#cx_min_dte').fill('99999');
    await page.locator('#btCompareRules').check();
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btRuleComparison').waitFor();
    const comparisonRows=page.locator('#btComparisonRows tr');
    assert.deepEqual(await comparisonRows.nth(0).locator('td').allTextContents(),['On','0','1','0','₹0.00']);
    assert.deepEqual(await comparisonRows.nth(1).locator('td').allTextContents(),['Off','1','0','0',originalNet]);
    assert.match(await page.locator('#btComparisonChange').innerText(),/₹/);
    await page.locator('#cxExit').fill('15:40');
    assert(await page.locator('#btRuleComparison').isHidden(),'Editing a setting hides the previous comparison');
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btRuleComparison').waitFor();
    assert.deepEqual(await comparisonRows.nth(1).locator('td').allTextContents(),['Off','0','0','1','Unavailable']);
    assert.match(await page.locator('#btComparisonChange').innerText(),/difference is unavailable/);
    await page.locator('#cx_on_dte').uncheck();
    assert(await page.locator('#btCompareRules').isDisabled());
    assert(!(await page.locator('#btCompareRules').isChecked()));
    await page.locator('#cxExit').fill('15:15');
    await conditionsToggle.click();
    await page.locator('#btAdvanced > summary').click();
    const dec4=JSON.parse(fs.readFileSync(path.join(root,'archive/backtest/replay/MIDCPNIFTY-2026-12-04.json')));
    const first=dec4.points[0], atmPut=first.chain.find(row=>row[0]===first.atm);
    const picker=page.locator('#btLegs [data-field="strikeMode"]').first();
    const strikeValue=page.locator('#btLegs [data-field="offset"]').first();
    for (const [mode,value] of [['fixed',first.atm],['delta',Math.abs(atmPut[8])],['premium',atmPut[6]]]) {
      assert(value>0);
      await picker.selectOption(mode);
      assert.equal(await strikeValue.inputValue(),'');
      await strikeValue.fill(String(value));
      await page.locator('#runBacktestBtn').click();
      await page.locator('#btResults').waitFor();
      const ledger=await page.locator('#btLedgerBody').textContent();
      assert(ledger.includes(first.atm+'PE'),mode+' selection: '+(ledger||await page.locator('#cxSkipped').textContent()));
      assert.match(await page.locator('#btLedgerBody').textContent(),/Time exit/);
    }
    await page.locator('#btAdvanced > summary').click();
    await page.locator('#btExitUnit').selectOption('premiumPercent');
    assert.equal(await page.locator('[data-exit-unit]').first().innerText(),'% of entry premium');
    await page.locator('#cxTarget').fill('1');
    await page.locator('#cxStop').fill('1');
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btResults').waitFor();
    assert.match(await page.locator('#btLedgerBody').textContent(),/Stop loss|Profit target/);
    assert(await page.locator('#btTotals').isVisible());
    assert(await page.locator('#btPerformance').isVisible());
    await page.locator('.bt-trade-details > summary').click();
    assert.match(await page.locator('#btDrawdown').textContent(),/₹/);
    await page.locator('.bt-trade-details > summary').click();
    await page.locator('#cxTarget').fill('');
    await page.locator('#cxStop').fill('');
    await page.locator('#btExitUnit').selectOption('cash');
    await page.locator('#btAdvanced > summary').click();
    await strikeValue.fill('10000000');
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btResults').waitFor();
    assert.match(await page.locator('#cxSkipped').textContent(),/does not cover/);
    assert(await page.locator('#downloadBtCsvBtn').isEnabled());
    assert(await page.locator('#btPerformance').isHidden());
    await picker.selectOption('offset');
    await page.locator('#btPriceHistory summary').click();
    assert((await page.locator('#btPriceDate option').count())>0);
    await page.locator('#btAddLeg').click();
    assert(await page.locator('#btResults').isHidden(),'Prior result disappears when legs change');
    await page.locator('#runBacktestBtn').click();
    await page.locator('#btResults').waitFor();
    assert((await page.locator('#btLedgerBody').textContent()).includes('CE'));
    let details=page.locator('.bt-trade-details > summary');
    await details.click();
    const downloaded=page.waitForEvent('download');
    await page.locator('#downloadBtCsvBtn').click();
    assert.equal((await downloaded).suggestedFilename(),'volatility_lab_midcpnifty_custom_backtest.csv');
    if (await page.locator('#cxTo').inputValue()==='2026-12-04') {
      await page.locator('#cxFrom').fill('2026-12-03');
      assert.match(await page.locator('#cxReplayStatus').textContent(),/Dhan recordings follow the nearest strike/);
      await page.locator('#runBacktestBtn').click();
      await page.locator('#btResults').waitFor();
      assert.match(await page.locator('#btSimpleAmount').textContent(),/₹[\d,.]+ .*on completed trades only/);
      assert.match(await page.locator('#btSimpleTrades').textContent(),/Total profit and win rate are unavailable/);
      assert(await page.locator('#btChartFrame').isHidden());
      assert.match(await page.locator('#btTotals').textContent(),/Completed trades only/);
      const csvDone=page.waitForEvent('download');
      await page.locator('#downloadBtCsvBtn').click();
      const csv=fs.readFileSync(await (await csvDone).path(),'utf8');
      assert(csv.includes('"Completed"') && csv.includes('"Incomplete entry"'));
    }
    await kinds.nth(1).selectOption('PE');
    await page.locator('#runBacktestBtn').click();
    assert((await page.locator('#cxReplayStatus').textContent()).includes('repeated options'));
    await page.locator('#btLegs button').last().click();
    await page.locator('#btLegs button').last().click();
    assert(await page.locator('#runBacktestBtn').isDisabled());
    await page.setViewportSize({width:1440,height:1000});
    await page.route('**/backtest-data/replay/manifest.json',route=>route.fulfill({status:503,body:''}),{times:1});
    await page.reload();
    await page.locator('#recordedMode').click();
    await page.locator('#btRetry').waitFor({state:'visible'});
    await page.locator('#btRetry').click();
    await page.locator('#btContent').waitFor();
    assert.equal(await page.locator('#wsBacktestBtn').getAttribute('aria-current'),'page');
    await page.locator('#wsOptionsBtn').click();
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
    assert.match(await page.locator('[data-tab="zerodte"]').innerText(),/active/);
    assert.equal(await page.locator('[data-tab].active').getAttribute('data-tab'),'zerodte');
    assert(await page.locator('#zerodtePreview').isVisible());
    assert.match(await page.locator('#zerodteSessionHours').innerText(),/09:15–15:40 IST/);
    await page.locator('[data-tab="term"]').click();
    await page.locator('[data-sym="NIFTY"]').click();
    assert.equal(await page.locator('[data-tab].active').getAttribute('data-tab'),'term');
    assert(!(await page.locator('#termMainTableBody').textContent()).includes('2026-11-17'));
    assert.equal(await page.locator('#forwardBandHeading,#optionMovePanel,#expiryBasisPanel,#smileForwardQuality').count(),0);
    assert(!(await page.locator('#expiryComparisonBody').textContent()).includes('2026-11-17'));
    await page.locator('[data-tab="zerodte"]').click();
    assert.match(await page.locator('#zerodteContractBadge').innerText(),/NIFTY 2026-11-17 · active/);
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
    assert.equal(await page.locator('#expiryChainRows tr').count(),21);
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
    assert.match(await page.locator('#zerodteContractBadge').innerText(),/2026-11-17 · 0DTE/);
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
    await page.waitForFunction(()=>window.VL_PUBLIC_STATE.forecasts.NIFTY.expiries[0].egarch === 12.34);
    assert(!await page.evaluate(()=>Chart.getChart('termMainCanvas').data.datasets.find(ds=>ds.label.includes('EGARCH')).data.some(p=>p.y===12.34)),
      'A later refresh must not leak onto the captured term chart');
    assert(!(await page.locator('#expiryComparisonBody').textContent()).includes('12.34%'),
      'The comparison and chart must respect the same capture cutoff');
    assert.equal(await page.locator('#panel-term details').count(),1);
    assert.equal(await page.locator('#panel-term details[open]').count(),0);
    await page.locator('#expiryComparisonBody button').nth(1).click();
    assert.equal(await page.locator('#activeExpirySelect').inputValue(),'1');
    assert(await page.locator('#panel-smile').isVisible());
    assert.equal(await page.locator('#panel-smile details[open]').count(),1);
    assert.equal(await page.locator('#panel-smile details').count(),1);
    await page.locator('[data-tab="term"]').click();
    const displayedRisk = await page.locator('#kpiHvGarch').textContent();
    const firstTerm = await page.locator('#termMainTableBody tr').first().locator('td').allTextContents();
    const expectedSpread = Number.parseFloat(firstTerm[7]) - Number.parseFloat(displayedRisk.split('/')[1]);
    assert(Math.abs(Number.parseFloat(firstTerm[9]) - expectedSpread) < .011,'Term spread and header must use the same completed HV30');
    if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'term.png'),fullPage:true});
    await page.locator('[data-tab="smile"]').click();
    assert.equal(await page.locator('#smileViewSelect, #smileSurface').count(),0);
    assert(await page.locator('#smileMainCanvas').isVisible());
    assert(await page.evaluate(()=>{
      const c=Chart.getChart('smileMainCanvas');
      return c.options.plugins.tooltip.callbacks.label({dataset:c.data.datasets[0],parsed:{y:12.34}})==='IV: 12.34%';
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
    await page.waitForFunction(()=>Chart.getChart('termMainCanvas').width < innerWidth);
    assert.equal(await page.evaluate(()=>Chart.getChart('termMainCanvas').data.datasets[0].data.length),7,
      'Compact date labels must keep every expiry in the curve');
    if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'mobile-term.png'),fullPage:true});
    await page.locator('[data-tab="zerodte"]').click();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= 390),'0DTE desk must not overflow on mobile');
    if (process.env.FRONTEND_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.FRONTEND_SCREENSHOT_DIR,'mobile-0dte.png'),fullPage:true});
    await page.locator('[data-tab="term"]').click();
    await page.locator('#panel-term summary').filter({hasText:'Contract details'}).click();
    assert(await page.locator('#termMainTableBody').isVisible());
    await page.locator('[data-tab="smile"]').click();
    assert(await page.locator('#smileCalls').isVisible());
    await page.locator('#smilePuts').check();
    assert(await page.locator('#smileTable thead .call').first().isHidden());
    assert(await page.locator('#smileTable thead .put').first().isVisible());
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= 390));
    await page.locator('#smileChainPanel summary').click();
    assert(await page.locator('#smileTable').isHidden());
    await page.locator('#smileChainPanel summary').click();
    assert(await page.locator('#smileTable').isVisible());
    assert.deepEqual(errors,[]);
    // First visit with only a saved intraday snapshot and published daily closes.
    const cold = await browser.newPage();
    try {
      const stamp = '2026-12-02T13:53:00+05:30';
      await cold.clock.setFixedTime(new Date('2026-12-02T14:00:00+05:30'));
      const leg = {option_greeks:{iv:17.25},market_data:{ltp:100}};
      const records = ['NIFTY','BANKNIFTY'].map((sym,i) => ({label:sym+'|2026-12-08',retrieved_at:stamp,
        data:[{expiry:'2026-12-08',underlying_key:i?'NSE_INDEX|Nifty Bank':'NSE_INDEX|Nifty 50',
          strike_price:i?55000:25000,underlying_spot_price:i?55000:25000,call_options:{...leg,instrument_key:'CE'},put_options:{...leg,instrument_key:'PE'}}]}));
      await cold.route('https://script.google.com/**',route=>route.abort());
      await cold.route('**/latest-snapshot.json',route=>route.fulfill({json:{provider:'Upstox',schema:1,mode:'snapshot',
        status:'complete',day:'2026-12-02',retrieved_at:stamp,nfo_session_validated:true,records,closing_risk:{
          '2026-12-01':{NIFTY:[25000,20.60,18,16.54,18],BANKNIFTY:[55000,29.07,25,21.96,22]},
          '2026-12-02':{NIFTY:[25000,90,90,90,90],BANKNIFTY:[55000,90,90,90,90]}}}}));
      await cold.goto('http://127.0.0.1:'+server.address().port);
      await cold.waitForFunction(()=>document.getElementById('snapshotAsOf').textContent.includes('02 Dec 2026'));
      await cold.waitForFunction(()=>/Last recorded broker capture|showing the dated snapshot/.test(document.getElementById('liveCaptureIntegrity').textContent));
      assert.match(await cold.locator('#marketClockText').textContent(),/quotes not live/);
      for (const [sym,hv,spread] of [['NIFTY','20.60% / 16.54%','+0.71 pp'],['BANKNIFTY','29.07% / 21.96%','-4.71 pp']]) {
        await cold.locator('[data-sym="'+sym+'"]').click();
        assert.equal(await cold.locator('[data-range].active').textContent(),'10D');
        assert.equal(await cold.locator('#kpiHvGarch').textContent(),hv);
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
      await cold.waitForFunction(()=>document.getElementById('kpiHvGarch').textContent==='30.00% / 22.00%');
      await cold.locator('[data-sym="NIFTY"]').click();
      assert.equal(await cold.locator('#kpiHvGarch').textContent(),'21.00% / 17.00%');
      assert.equal(await cold.locator('[data-range].active').textContent(),'10D');
    } finally { await cold.close(); }
    // Each additional desk can open all four tabs before its first broker capture.
    const daily = await browser.newPage();
    try {
      const ref = JSON.parse(fs.readFileSync(path.join(root,'docs/index-research.json'),'utf8'));
      for (const entry of Object.values(ref.indices)) {
        const point = entry.forecast.expiries.find(p => p.expiry.startsWith('2027-'));
        if (point) {
          delete point.egarch;
          Object.assign(point,{status:'Ready',calendar_status:'Estimated weekday horizon',estimated_sessions:24,estimated_egarch:15.25});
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
              assert.equal(point.y,sourced ? record?.egarch ?? null : record?.estimated_egarch ?? null);
              if (!sourced && record?.estimated_egarch) {
                assert.match(await daily.locator('#expiryComparisonBody').textContent(),/15.25%24 estimated sessions/);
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
    // The private pilot and the primary collector can update and fail independently.
    const pilotPage = await browser.newPage({...devices['iPhone 14']});
    try {
      const stamp = '2026-12-04T09:17:00+05:30', day = stamp.slice(0,10), expiry = '2026-12-10';
      await pilotPage.clock.setFixedTime(new Date(stamp));
      const keys = {SENSEX:'BSE_INDEX|SENSEX', FINNIFTY:'NSE_INDEX|Nifty Fin Service', MIDCPNIFTY:'NSE_INDEX|NIFTY MID SELECT'};
      const leg = {option_greeks:{iv:17.25},market_data:{ltp:100,oi:2500}};
      const row = key => ({underlying_key:key,expiry,strike_price:25000,underlying_spot_price:25000,call_options:{...leg,instrument_key:'CE'},put_options:{...leg,instrument_key:'PE'}});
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
        assert.match(await pilotPage.locator('#snapshotAsOf').textContent(),/Pilot capture.*09:17/);
        const detail = await pilotPage.evaluate(s => {const item=window.marketCatalog[s][0];
          return [item.kind,item.lotSize,item.riskAsOf,window.REAL_HISTORICAL_1Y[s].some(r=>r.hvCloseDate==='2026-12-03')];},sym);
        assert.deepEqual(detail,[sym==='SENSEX'?'Weekly':'Monthly',25,'2026-12-03',true]);
      }
      corrupt = true;
      await pilotPage.evaluate(()=>window.IndexPilot.refresh(true));
      assert.equal(await pilotPage.evaluate(()=>window.IndexPilot.feed.kind),'unavailable');
      assert(await pilotPage.evaluate(()=>window.marketCatalog.SENSEX[0].brokerAtmIv===17.25));
      corrupt = false;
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
      assert.match(await pilotPage.locator('#snapshotAsOf').textContent(),/Snapshot.*09:16/);
      assert.equal(await pilotPage.locator('.res-tab-btn').count(),4);
      assert.equal(await pilotPage.locator('.sym-btn').count(),5);
      for (const viewport of [{width:390,height:844}, {width:844,height:390}]) {
        await pilotPage.setViewportSize(viewport);
        await pilotPage.locator('[data-tab="smile"]').tap();
        assert(await pilotPage.locator('#panel-smile').isVisible());
        if (viewport.width === 390) {
          assert.equal(await pilotPage.locator('#phoneSymbol option').count(),5);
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
        const tab = await client.newPage();
        await tab.clock.setFixedTime(new Date('2026-11-21T08:30:00Z'));
        const errors = [];
        tab.on('pageerror', error => errors.push(error.message));
        const stamp = '2026-11-20T08:46:46.852Z';
        const leg = {option_greeks:{iv:17.25},market_data:{ltp:100,oi:2500}};
        const records = ['NIFTY','BANKNIFTY'].map((sym,i) => {
          const spot = i ? 55050 : 25350;
          return {label:sym+'|2026-11-23',retrieved_at:stamp,data:[{
            expiry:'2026-11-23',underlying_key:i?'NSE_INDEX|Nifty Bank':'NSE_INDEX|Nifty 50',
            underlying_spot_price:spot,strike_price:spot,call_options:{...leg,instrument_key:'CE'},put_options:{...leg,instrument_key:'PE'}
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
          assert.match(await tab.locator('[data-tab="zerodte"]').innerText(),/active/);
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
    console.log('DOM passed: four research tabs, 10 expiries, real Chart.js reuse, captured smile points, expiry-day curves and mobile layouts, zero missing IDs or JS errors.');
  } finally { await browser.close(); server.close(); }
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});
