// Use only bundled assets and deterministic, local contracts, even for a release replay.
const {sample,symbols}=require('./test_expiry_buyer.cjs');
const assert=require('node:assert/strict');
module.exports=async function buyerScreens(page,url,screenshot) {
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const show=async row=>{
    await page.clock.setFixedTime(new Date(row.snapshotId+100));
    await page.evaluate(r=>{
      const session=TradingSessions.expirySession(r.expiry,r.symbol);
      const host=document.getElementById('expiryBuyer');
      // Isolate the production buyer from other tabs' scheduled quote refreshes.
      if (!host.parentNode.classList.contains('buyer-fixture')) {
        const frame=document.createElement('main');
        frame.className='lab-shell buyer-fixture';
        document.body.prepend(frame);
        frame.append(host);
      }
      window.remainingVolDesk.show(r.symbol,r.expiry,session.start,session.end,session.hours);
      ExpiryBuyer.show(host,r,session,black76Greeks,r.symbol,r.expiry);
    },row);
  };
  await page.clock.setFixedTime(new Date(sample().snapshotId+100));
  await page.goto(url);
  const panel=page.locator('#expiryBuyer');
  for (const width of [390,1366]) {
    await page.setViewportSize({width,height:width===390?844:900});
    for (const sym of symbols) {
      await show(sample(sym));
      await page.waitForFunction(()=>document.querySelector('.eb-history')?.textContent.includes('expiries'),null,{timeout:5000});
      const control=q=>panel.locator(q);
      // A fresh chain may have only one eligible side. Never change the user's side.
      for(const side of ['c','p']){
        const other=side==='c'?'p':'c', label=side==='c'?'Call':'Put';
        const one=sample(sym);
        for(const leg of one.chain)leg['u'+label+'Delta']=side==='c'?.49:-.49;
        await show(one);
        await control('[data-side='+side+']').click();
        assert.equal(await control('.eb-stamp').innerText(),'No eligible strike');
        assert(await control('.eb-track').isDisabled());
        assert.match(await control('[data-side='+other+']').innerText(),/Ask ₹/);
        await control('[data-side='+other+']').click();
        assert.match(await control('.eb-stamp').innerText(),/Upstox · 13:30:00 IST/);
        assert(await control('.eb-track').isEnabled());
      }
      const broken=sample(sym);
      broken.chain[2].cAsk=0;
      await show(broken);
      await control('[data-side=c]').click();
      assert.equal(await control('.eb-stamp').innerText(),'Book unverified');
      assert(await control('.eb-track').isDisabled());
      await show(sample(sym));
      await control('[data-side=c]').click();
      assert.match(await control('.eb-summary').innerText(),/Break-even bid/);
      // The 60-second expiry must still invalidate an otherwise eligible quote.
      await page.clock.setFixedTime(new Date(sample(sym).greeksAt+60000));
      await page.evaluate(()=>ExpiryBuyer.tick());
      assert.equal(await control('.eb-stamp').innerText(),'No fresh expiry quote');
      assert(await control('.eb-track').isDisabled());
      await show(sample(sym));
      assert.match(await control('.eb-current').innerText(),/25,000 CE/);
      assert.match(await control('.eb-note').innerText(),/Before fees/);
      assert.equal(await control('.eb-matrix td').count(),9);
      await control('[data-side=p]').click();
      assert.match(await control('.eb-current').innerText(),/25,000 PE/);
      const threshold=control('.eb-summary > div:last-child strong');
      const before=Number((await threshold.innerText()).replace('₹',''));
      await control('[name=costs]').fill('50');
      assert.match(await control('.eb-summary').innerText(),/Break-even bid/);
      assert.equal(await threshold.innerText(),'₹'+(before+1).toFixed(2));
      await control('[name=unit]').selectOption('pts');
      assert.match(await control('.eb-note').innerText(),/After entered costs/);
      await control('[data-span=other]').click();
      await control('[name=minutes]').fill('7');
      assert.match(await control('.eb-note').innerText(),/13:37/);
      assert.match(await control('.eb-history').innerText(),/5, 15 or 30/);
      await control('[data-span="15"]').click();
      assert.equal(await control('.eb-compare tbody tr').count(),2);
      if (screenshot && sym==='NIFTY') await screenshot(page,width,'preview');
      await control('.eb-track').click();
      await show(sample(sym,1,25025));
      assert(await control('.eb-pair').isHidden(),'Never show a new ATM over the held contract');
      assert.match(await control('.eb-current').innerText(),/Tracking 25,000 PE/);
      assert.match(await control('.eb-greeks').textContent(),/Model gap/);
      assert.equal(await control('.eb-plot circle').count(),2);
      await show(sample(sym,3,25025));
      assert.equal(await control('.eb-plot polyline').count(),2);
      if (screenshot && sym==='NIFTY') await screenshot(page,width,'pinned');
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Buyer overflow '+width);
      const changed=sample(sym,4,25025);
      changed.chain[2].pKey+='other';
      await show(changed);
      assert.match(await control('.eb-note').innerText(),/same contract/);
      assert.equal(await control('.eb-stamp').innerText(),'No fresh expiry quote');
      assert.equal(await control('.eb-matrix td').count(),0);
      await control('.eb-track').click();
      assert(await control('.eb-pair').isVisible());
      await control('[name=costs]').fill('');
      await show(sample(sym,90));
      assert.match(await control('.eb-clock').innerText(),/averaging/);
      assert.equal(await control('.eb-matrix td').count(),0);
      await page.clock.setFixedTime(new Date(sample(sym).snapshotId+120*60000));
      await page.evaluate(()=>ExpiryBuyer.tick());
      assert.match(await control('.eb-clock').innerText(),/Closed/);
      assert(await control('.eb-track').isDisabled());
    }
  }
  assert.deepEqual(errors,[]);
};
