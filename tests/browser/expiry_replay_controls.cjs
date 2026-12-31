// A replay must use its own clock even when the live panel owns a tracked contract.
const assert = require('node:assert/strict');
module.exports = async function replayChecks(page,url) {
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const date='2026-12-31';
  await page.clock.setFixedTime(new Date(date+'T09:00:00+05:30'));
  // Let the real selector own the index. Forcing the replay controller alone
  // left the dashboard on NIFTY when a delayed listing refreshed the page.
  await page.route('**/*',route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(req.resourceType()==='fetch'&&!['/index-research.json','/expiry-replay.json'].includes(path))
      return route.abort();
    return route.fallback();
  });
  await page.goto(url);
  await page.waitForFunction(()=>document.querySelectorAll('#phoneSymbol option').length===5);
  await page.evaluate(date=>{
    // Only the dated listings are fixtures. Prices come from the bundled replay.
    const listing=expiry=>({expiry,catalogueOnly:true,chain:[],intraday:[]});
    Object.assign(window.marketCatalog,{SENSEX:[listing(date)],NIFTY:[listing('2027-01-05')],
      BANKNIFTY:[],FINNIFTY:[],MIDCPNIFTY:[]});
  },date);
  const root=page.locator('#expiryReplay'),buyer=root.locator('#expiryReplayBuyer');
  async function checkPlayerFields() {
    const controls = root.locator('.er-card input, .er-card select');
    const fields = await controls.evaluateAll(nodes => nodes.map(el =>
      [el.getAttribute('aria-label'), el.name || el.id]));
    assert.deepEqual(fields, [
      ['Replay minute IST', 'replayMinute'],
      ['Go to minute IST', 'replayTime'],
      ['Minutes per second', 'replaySpeed'],
    ]);
  }
  const show=async symbol=>{
    if(await page.locator('#phoneSymbol').isVisible())await page.selectOption('#phoneSymbol',symbol);
    else await page.locator('#symbolSegmented [data-sym="'+symbol+'"]').click();
    await page.locator('[data-tab="zerodte"]').click();
    assert.equal(await page.locator('.sym-btn.active').getAttribute('data-sym'),symbol);
  };
  await page.locator('[data-tab="zerodte"]').click();
  assert.equal(await page.locator('.sym-btn.active').getAttribute('data-sym'),'SENSEX');
  await buyer.waitFor({state:'visible',timeout:5000});
  await checkPlayerFields();
  assert.match(await root.locator('.er-label').innerText(),/SENSEX · 24 Dec 2026/);
  await page.clock.setFixedTime(new Date(date+'T09:15:00+05:30'));
  await page.evaluate(()=>ExpiryReplay.tick());
  assert(await buyer.isHidden());
  await root.locator('.er-last').click();
  assert(await buyer.isVisible());
  assert.equal(await page.evaluate(()=>new Date(Date.now()).toISOString()),'2026-12-31T03:45:00.000Z');
  await root.locator('.er-current').click();
  assert(await buyer.isHidden());
  for(const width of [390,1366]){
    await page.setViewportSize({width,height:850});
    for(const symbol of ['BANKNIFTY','FINNIFTY','MIDCPNIFTY','NIFTY']){
      await show(symbol);
      await checkPlayerFields();
      assert.match(await root.locator('.er-label').innerText(),new RegExp(symbol+' · 29 Dec 2026'));
      assert.equal(await root.locator('.er-time option').count(),375);
      assert.match(await root.locator('.er-next').innerText(),/SENSEX/);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    }
    // A recorded PE can fail the delta filter even though the CE has a verified book.
    await show('MIDCPNIFTY');
    await root.locator('.er-time').selectOption('15');
    await buyer.locator('[data-side=p]').click();
    assert.equal(await buyer.locator('.eb-stamp').innerText(),'No eligible strike');
    assert(await buyer.locator('.eb-track').isDisabled());
    await buyer.locator('[data-side=c]').click();
    assert.match(await buyer.locator('.eb-stamp').innerText(),/Upstox · 09:30:35 IST/);
    await buyer.locator('.eb-track').click();
    await root.locator('.er-skip').click();
    assert.match(await root.locator('.er-result').innerText(),/61\.60.*94\.75.*3,978\.00/);
    assert.match(await buyer.locator('.eb-summary').textContent(),/Break-even bid.*₹61\.60/);
    await show('NIFTY');
    await root.locator('.er-time').selectOption('100');
    await buyer.locator('[data-side=p]').click();
    await buyer.locator('.eb-track').click();
    await root.locator('.er-skip').click();
    assert.match(await root.locator('.er-result').innerText(),/58.45.*56.40.*−₹133.25/);
    assert.match(await buyer.locator('.eb-current').innerText(),/25,350 PE/);
    await buyer.locator('[name=costs]').fill('70');
    assert.match(await root.locator('.er-result').innerText(),/−₹203.25/);
    await root.locator('[data-step="-1"]').click();
    assert(await root.locator('.er-result').isHidden());
    await root.locator('.er-time').selectOption('345');
    assert.match(await buyer.locator('.eb-clock').innerText(),/Settlement averaging/);
    await root.locator('.er-play').click();
    await page.locator('[data-tab="smile"]').click();
    assert(await root.isHidden());
  }
  const valid=await page.evaluate(async()=>{
    const packet=(await (await fetch('expiry-replay.json')).json()).NIFTY;
    const denied=(s,at)=>{try{ExpiryReplay.decode(packet,s,at);return false;}catch{return true;}};
    const earlier=denied('NIFTY',packet.end-1),swapped=denied('SENSEX',packet.end);
    packet.rows.splice(25,1);
    const gap=ExpiryReplay.decode(packet,'NIFTY',packet.end).frames[25]===null;
    packet.rows.push(packet.rows[0]);
    return earlier&&swapped&&gap&&denied('NIFTY',packet.end);
  });
  assert(valid);
  assert.deepEqual(errors,[]);
  console.log('Last expiry replay passed: typed clocks, gaps, five indices, rewind and isolated bid/ask P&L.');
};
