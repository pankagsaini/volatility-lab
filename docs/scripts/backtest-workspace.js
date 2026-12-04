// The research desk and the archive share chart formatting. Archived data loads on first use.
function initBacktestWorkspace(chartOpts, drawChart) {
  let tradeArchive, backtestMeta, priceHistory, loading;
  let btMainChart = null, btCompareChart = null, activeBtChartMode = 'equity';
  const PRESET_SCREENS = {};
  const status = document.getElementById('btLoadStatus');
  const retry = document.getElementById('btRetry');
  const content = document.getElementById('btContent');
  const research = document.getElementById('workspaceOptions');
  const backtest = document.getElementById('workspaceBacktest');
  const researchLink = document.getElementById('wsOptionsBtn');
  const backtestLink = document.getElementById('wsBacktestBtn');
  const updateOrCreateChart = (...args) => typeof Chart === 'undefined' ? null : drawChart(...args);
  const toast = message => { status.textContent = message; };

  async function loadArchive() {
    if (tradeArchive) return;
    if (loading) return loading;
    status.textContent = 'Loading backtest archive…';
    retry.hidden = true;
    loading = (async () => {
      await import(new URL('backtest-data/backtest-replay.js', document.baseURI).href);
      const [ledger, manifest, history] = await Promise.all(
        ['ledger.json', 'replay/manifest.json', 'historical-prices.json'].map(async name => {
          const response = await fetch('backtest-data/' + name, {cache:'no-cache'});
          if (!response.ok) throw new Error('Archive file unavailable');
          return response.json();
        }));
      const {rows, meta} = ledger;
      if (!Array.isArray(rows) || meta?.schema !== 2 || !Array.isArray(manifest.sessions))
        throw new Error('Invalid archive');
      replayManifest = manifest;
      priceHistory = history;
      for (const code of RecordedReplay.structures) {
        const {name, filters, dte} = meta.presets[code];
        const bounds = [...filters, ['dte', ...dte]];
        PRESET_SCREENS[code] = {name, min:Object.fromEntries(bounds.map(([k,lo])=>[k,lo])),
          max:Object.fromEntries(bounds.map(([k,,hi])=>[k,hi]))};
      }
      backtestMeta = meta;
      tradeArchive = rows;
      content.hidden = false;
      status.textContent = '';
    })();
    try { await loading; }
    finally { loading = null; }
  }

  async function selectWorkspace() {
    const show = location.hash === '#backtest';
    research.hidden = show;
    research.classList.toggle('hidden', show);
    backtest.hidden = !show;
    for (const [link,active] of [[researchLink,!show],[backtestLink,show]]) {
      link.classList.toggle('active', active);
      if (active) link.setAttribute('aria-current','page');
      else link.removeAttribute('aria-current');
    }
    document.getElementById('workspaceTitle').textContent = show ? 'Backtest archive' : 'Volatility research';
    document.getElementById('workspaceDescription').textContent = show
      ? 'See how an options strategy did on past trading days.' : 'Indian index option volatility by expiry.';
    if (!show) return;
    try {
      await loadArchive();
      if (!backtest.hidden) renderBacktestWorkspace();
    } catch (error) {
      status.textContent = 'Could not open the backtest archive. Please retry.';
      retry.hidden = false;
      console.error(error);
    }
  }
  // 'all' shows every replayable structure (the unconditional baseline);
  // 'rules' keeps only structures whose published conditions passed on the
  // recorded inputs. Neither mode invents a row.
  var ARCHIVE_MODE = 'all';
  var ARCHIVE_ROW_LIMIT = 500;

  // Only metrics the archive records or that can be computed from its recorded
  // daily closes are offered. A metric absent from a row fails the criterion
  // instead of being defaulted to zero.
  function rowMetric(t, key, re) {
    if (!t) return null;
    var v = t[key];
    if (typeof v === 'number' && Number.isFinite(v)) return v;
    return re ? numFromSig(t.sig, re) : null;
  }

  var CUSTOM_METRICS = {
    vrp: { label: 'VRP · IV − HV30 (pp)', get: function(t) { return rowMetric(t, 'vrp', /VRP\s+([+-]?[\d.]+)/); } },
    hv30: { label: 'HV30 (%)', get: function(t) { return rowMetric(t, 'hv30', /HV30\s+([\d.]+)/); } },
    hv10: { label: 'HV10 (%)', get: function(t) { return rowMetric(t, 'hv10', /HV10\s+([\d.]+)/); } },
    ivhv10: { label: 'IV − HV10 (pp)', get: function(t) { return rowMetric(t, 'ivhv10', /IV[−-]HV10\s+([+-]?[\d.]+)/); } },
    rr25: { label: '25Δ Reversal RR25 (pp)', get: function(t) { return rowMetric(t, 'rr25', /RR25\s+([+-]?[\d.]+)/); } },
    bf25: { label: 'Butterfly BF25 (pp)', get: function(t) { return rowMetric(t, 'bf25', /BF25\s+([+-]?[\d.]+)/); } },
    dte: { label: 'Calendar days to expiry', get: function(t) {
      var v = rowMetric(t, 'dte', null);
      return v === null ? dteFromRow(t) : v;
    } },
    iv: { label: 'Entry ATM IV (%)', get: function(t) { return rowMetric(t, 'iv', /IV\s+([\d.]+)%/); } },
    entryMin: { label: 'Entry clock (min after 09:15)', get: function(t) { return rowMetric(t, 'entryMin', null); } },
    ivhvRatio: {label: 'IV / HV30', get: function(t) { return rowMetric(t, 'ivhvRatio', null); }},
    spotChange: {label: 'Spot vs prior close (%)', get: function(t) { return rowMetric(t, 'spotChange', null); }},
    netDelta: {label: 'Absolute net delta / unit', get: function(t) { return rowMetric(t, 'netDelta', null); }},
    minOi: {label: 'Minimum leg OI (units)', get: function(t) { return rowMetric(t, 'minOi', null); }},
    maxSpread: {label: 'Maximum leg bid/ask spread (%)', get: function(t) { return rowMetric(t, 'maxSpread', null); }},

  };

  function numFromSig(sig, re) {
    if (!sig) return null;
    var m = String(sig).match(re);
    return m && m[1] !== undefined ? parseFloat(m[1]) : null;
  }

  function dteFromRow(t) {
    if (!t || !t.date || !t.exp) return null;
    var d0 = Date.parse(t.date + 'T00:00:00Z'), d1 = Date.parse(t.exp + 'T00:00:00Z');
    if (!Number.isFinite(d0) || !Number.isFinite(d1)) return null;
    return Math.round((d1 - d0) / 86400000);
  }

  function readCustomCriteria() {
    var logicEl = document.getElementById('cxLogic');
    var structEl = document.getElementById('cxStructure');
    var enabled = [];
    Object.keys(CUSTOM_METRICS).forEach(function(key) {
      var on = document.getElementById('cx_on_' + key);
      if (!on || !on.checked) return;
      var loEl = document.getElementById('cx_min_' + key);
      var hiEl = document.getElementById('cx_max_' + key);
      var lo = loEl && loEl.value !== '' ? parseFloat(loEl.value) : null;
      var hi = hiEl && hiEl.value !== '' ? parseFloat(hiEl.value) : null;
      enabled.push({
        key: key,
        label: CUSTOM_METRICS[key].label,
        get: CUSTOM_METRICS[key].get,
        min: Number.isFinite(lo) ? lo : null,
        max: Number.isFinite(hi) ? hi : null
      });
    });
    return {
      logic: (logicEl && logicEl.value === 'OR') ? 'OR' : 'AND',
      structure: (structEl && structEl.value) || 'ANY',
      criteria: enabled
    };
  }

  function rowMatchesCriteria(t, spec) {
    if (!spec || !spec.criteria.length) return true;
    function passes(c) {
      var v = c.get(t);
      if (v === null || !Number.isFinite(v)) return false;
      if (c.min !== null && v < c.min) return false;
      if (c.max !== null && v > c.max) return false;
      return true;
    }
    return spec.logic === 'OR'
      ? spec.criteria.some(passes)
      : spec.criteria.every(passes);
  }

  function criteriaSummary(spec) {
    if (!spec || !spec.criteria.length) return 'no custom criteria (all archived trades)';
    return spec.criteria.map(function(c) {
      var lo = c.min === null ? '−∞' : c.min;
      var hi = c.max === null ? '+∞' : c.max;
      return c.label + ' ∈ [' + lo + ', ' + hi + ']';
    }).join(' ' + spec.logic + ' ');
  }
  // The ledger opens on the recorded structure; the mirrored rule only screens
  // once the user applies it. CUSTOM always applies. Edits also apply.
  var CX_APPLIED = false;
  var CX_FILLED_FOR = null;

  function cxById(id) { return document.getElementById(id); }

  function criteriaInputIds() {
    var ids = ['cxLogic', 'cxStructure', 'cxFrom', 'cxTo', 'cxStart', 'cxEnd', 'cxExit', 'cxWeekday', 'cxStop', 'cxTarget', 'cxTrail', 'cxHold', 'cxSpotMove', 'cxIvMove'];
    Object.keys(CUSTOM_METRICS).forEach(function(key) {
      ['cx_on_', 'cx_min_', 'cx_max_'].forEach(function(prefix) {
        if (cxById(prefix + key)) ids.push(prefix + key);
      });
    });
    return ids;
  }

  function clearCriteriaInputs() {
    Object.keys(CUSTOM_METRICS).forEach(function(key) {
      var on = cxById('cx_on_' + key);
      if (on) on.checked = false;
      var lo = cxById('cx_min_' + key);
      if (lo) lo.value = '';
      var hi = cxById('cx_max_' + key);
      if (hi) hi.value = '';
    });
    var logic = cxById('cxLogic');
    if (logic) logic.value = 'AND';
    var struct = cxById('cxStructure');
    if (struct) struct.value = 'ANY';
  }

  function fillPresetCriteria(preset) {
    var def = PRESET_SCREENS[preset];
    var symEl = cxById('btSymbolSelect');
    var sym = (symEl && symEl.value) || 'NIFTY';
    clearCriteriaInputs();
    if (!def) return;
    Object.keys(def.min || {}).forEach(function(key) {
      var on = cxById('cx_on_' + key);
      if (on) on.checked = true;
      var lo = cxById('cx_min_' + key);
      if (lo) lo.value = String(def.min[key]);
      var hi = cxById('cx_max_' + key);
      if (hi) hi.value = String(def.max[key]);
    });
    var struct = cxById('cxStructure');
    if (struct) struct.value = preset;
  }

  function presetRuleText(preset, sym) {
    var def = PRESET_SCREENS[preset];
    if (!def) return '';
    var rows = tradeArchive.filter(function(t) { return t.sym === sym && t.strat === preset; });
    var entries = rows.map(function(r) { return r.entryMin; }).filter(function(v) { return Number.isFinite(v); });
    var bits = [];
    if (def.min.vrp !== undefined) bits.push('VRP ' + def.min.vrp + ' to ' + def.max.vrp + ' pp');
    if (def.min.hv30 !== undefined) bits.push('HV30 ' + def.min.hv30 + '–' + def.max.hv30 + '%');
    if (def.min.rr25 !== undefined) bits.push('RR25 ' + def.min.rr25 + ' to ' + def.max.rr25 + ' pp');
    if (def.min.dte !== undefined) bits.push('DTE ' + def.min.dte + '–' + def.max.dte);
    bits.push(entries.length
      ? 'entry ' + fmtClockMin(Math.min.apply(null, entries)) + '–' + fmtClockMin(Math.max.apply(null, entries)) + ' IST'
      : 'entry clock not recorded');
    bits.push('fixed archived exit; use Custom rules to replay stops and targets');
    var matched = rows.filter(function(r) { return r.rulePass === true; }).length;
    var text = preset + ' · ' + def.name + ': ' + bits.join(' · ') + '. ' +
      matched + ' of ' + rows.length + ' recorded ' + sym + ' trades pass all of these. ';
    if (rows.length && matched === 0) {
      var defs = [];
      if (def.min.vrp !== undefined) defs.push(['vrp', 'VRP', ' pp']);
      if (def.min.hv30 !== undefined) defs.push(['hv30', 'HV30', '%']);
      if (def.min.rr25 !== undefined) defs.push(['rr25', 'RR25', ' pp']);
      if (def.min.dte !== undefined) defs.push(['dte', 'DTE', '']);
      var ranges = defs.map(function(d) {
        var vals = rows.map(function(r) { return r[d[0]]; }).filter(function(v) { return Number.isFinite(v); });
        if (!vals.length) return d[1] + ' not recorded';
        var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
        return d[1] + ' ' + lo + (lo === hi ? '' : ' to ' + hi) + d[2];
      });
      text += 'Recorded range: ' + ranges.join(' · ') + ', so the recorded sessions do not satisfy the full published rule. ';
    }
    return text.trim();
  }

  function fmtClockMin(mins) {
    var total = 9 * 60 + 15 + Math.round(mins);
    var hh = Math.floor(total / 60), mm = total % 60;
    return String(hh).padStart(2, '0') + ':' + String(mm).padStart(2, '0');
  }

  // Absolute IST clock from minutes-of-day (0 = 00:00), used by the
  function syncPresetCriteria() {
    var pEl = cxById('btPresetSelect');
    var preset = pEl ? pEl.value : 'S2';
    if (preset === 'CUSTOM') { CX_FILLED_FOR = 'CUSTOM'; return; }
    if (preset === 'ALL') {
      if (CX_FILLED_FOR !== 'ALL') {
        clearCriteriaInputs();
        CX_APPLIED = false;
        CX_FILLED_FOR = 'ALL';
      }
      return;
    }
    if (CX_FILLED_FOR !== preset) {
      fillPresetCriteria(preset);
      CX_APPLIED = false;
      CX_FILLED_FOR = preset;
    }
  }

  function updateCriteriaUi(preset) {
    cxById('cxModeLabel').textContent = preset === 'CUSTOM' ? 'chronological replay' : 'Edit any rule to create a custom replay';
  }

  function fmtInr(v, plus) {
    var s = v < 0 ? '-' : (plus && v > 0 ? '+' : '');
    return s + '₹' + Math.abs(v).toLocaleString('en-IN', {maximumFractionDigits:2});
  }

  function btArchiveMeta() {
    return (typeof backtestMeta !== 'undefined' && backtestMeta) ? backtestMeta : {};
  }

  function btDates(rows) {
    return Array.from(new Set(rows.map(function(r) { return r.date; }))).sort();
  }

  var replayManifest = null, replayFiles = new Map(), replayResult = null, replayRunId = 0;
  function customReplayConfig() {
    const value = id => document.getElementById(id).value;
    const optional = id => value(id).trim() === '' ? null : Number(value(id));
    const spec = readCustomCriteria();
    return {symbol:value('btSymbolSelect'),structure:spec.structure,logic:spec.logic,
      criteria:spec.criteria.map(c=>({key:c.key,min:c.min,max:c.max})),
      lots:Number(value('btLotsInput')),slip:Number(value('btSlippageTicks')),
      from:value('cxFrom'),to:value('cxTo'),weekday:value('cxWeekday'),
      start:value('cxStart'),end:value('cxEnd'),exit:value('cxExit'),
      stop:optional('cxStop'),target:optional('cxTarget'),trail:optional('cxTrail'),hold:optional('cxHold'),
      spotMove:optional('cxSpotMove'),ivMove:optional('cxIvMove')};
  }
  function customReplayRows() {
    const current = JSON.stringify(customReplayConfig());
    if (!replayResult || replayResult.key !== current) {
      if (!document.getElementById('runBacktestBtn').disabled)
        document.getElementById('cxReplayStatus').textContent = 'Run backtest to apply these entry and exit rules.';
      return [];
    }
    return replayResult.rows;
  }
  async function runCustomReplay() {
    const button=document.getElementById('runBacktestBtn'), status=document.getElementById('cxReplayStatus');
    const run=++replayRunId; replayResult=null;
    document.getElementById('cxSkipped').textContent='';
    try {
      const config=customReplayConfig(), key=JSON.stringify(config);
      RecordedReplay.validate(config);
      button.disabled=true;status.textContent='Loading recorded sessions…';
      const base = new URL('backtest-data/replay/',document.baseURI);
      if (!replayManifest) {
        const response=await fetch(new URL('manifest.json',base),{cache:'no-cache'});
        if(!response.ok)throw new Error('Replay archive is unavailable. Please retry.');
        replayManifest=await response.json();
      }
      const selected=replayManifest.sessions.filter(s=>s.symbol===config.symbol && (!config.from||s.date>=config.from)&&(!config.to||s.date<=config.to)&&(config.weekday==='ALL'||new Date(s.date+'T12:00:00Z').getUTCDay()===Number(config.weekday)));
      let next=0,done=0;
      const loads=await Promise.allSettled(Array.from({length:4},async()=>{
        while(next<selected.length) {
          const item=selected[next++];
          if(!replayFiles.has(item.sha256)) {
            const response=await fetch(new URL(item.file,base),{cache:'no-cache'});
            if(!response.ok)throw new Error('Cannot load '+item.date+'. No partial result was used.');
            const raw=await response.arrayBuffer();
            const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw))).map(x=>x.toString(16).padStart(2,'0')).join('');
            if(hash!==item.sha256)throw new Error('Archive version changed. Refresh the page and retry.');
            replayFiles.set(item.sha256,JSON.parse(new TextDecoder().decode(raw)));
          }
          done++;status.textContent='Loaded '+done+' / '+selected.length+' sessions…';
        }
      }));
      const failed=loads.find(x=>x.status==='rejected');
      if(failed)throw failed.reason;
      if(run!==replayRunId || key!==JSON.stringify(customReplayConfig()))throw new Error('Settings changed while loading. Run again.');
      const result=RecordedReplay.replay(selected.map(s=>replayFiles.get(s.sha256)),replayManifest,config);
      replayResult={...result,key};renderBacktestWorkspace();
      status.textContent=result.rows.length+' closed trades · '+result.skips.filter(x=>x.unclosed).length+' unresolved exits · '+result.skips.filter(x=>!x.unclosed).length+' without an entry · '+selected.length+' recorded sessions';
      const skipped=document.getElementById('cxSkipped');
      skipped.textContent=result.skips.map(x=>x.date+' '+x.strat+': '+x.reason).join(' · ') || 'Every selected session/structure produced a complete trade.';
    } catch(error) {
      replayResult=null;renderBacktestWorkspace();status.textContent=error.message;toast(error.message);
    } finally {button.disabled=false;}
  }

  function computeBtRows(overridePreset) {
    var selected = document.getElementById('btPresetSelect').value || 'S2';
    var preset = overridePreset || selected;
    var sym = document.getElementById('btSymbolSelect').value || 'NIFTY';
    var lotsEl = document.getElementById('btLotsInput') || document.getElementById('btLots');
    var lots = Math.min(50, Math.max(1, Math.floor(Number(lotsEl && lotsEl.value) || 1)));
    if (document.getElementById('btLots')) document.getElementById('btLots').value = String(lots);
    var slip = Math.min(10, Math.max(0, Number(document.getElementById('btSlippageTicks').value) || 0));
    if (!overridePreset) syncPresetCriteria();
    if (selected === 'CUSTOM') {
      var result = customReplayRows();
      return overridePreset && overridePreset !== 'ALL' ? result.filter(r => r.strat === overridePreset) : result;
    }

    // A screen is active for CX always, and for a preset/ALL once applied.
    // The scorecard uses the same screen so it can never disagree with the ledger.
    var applyScreen = (selected === 'CUSTOM') || CX_APPLIED;
    var spec = applyScreen ? readCustomCriteria() : null;

    if (!overridePreset) {
      var hypothesis = applyScreen
        ? 'Criteria screen — ' + criteriaSummary(spec) + (spec.structure === 'ANY' ? ' · any structure' : ' · ' + spec.structure + ' structure only')
        : (selected === 'ALL' ? 'S1 and S2 across recorded sessions'
          : backtestMeta.presets[selected].name + ' · first complete capture from ' + backtestMeta.presets[selected].entry + ' IST · 15:15 IST exit');
      document.getElementById('btHypothesisLine').innerHTML =
        '<b class="text-sky-300">Hypothesis:</b> ' + hypothesis;
    }

    return tradeArchive.filter(function(t) {
      if (t.sym !== sym || !RecordedReplay.structures.includes(t.strat)) return false;
      if (preset !== 'ALL' && preset !== 'CUSTOM' && t.strat !== preset) return false;
      if (applyScreen) {
        if (spec.structure !== 'ANY' && t.strat !== spec.structure) return false;
        if (!rowMatchesCriteria(t, spec)) return false;
      }
      if (ARCHIVE_MODE === 'rules' && t.rulePass !== true) return false;
      return true;
    }).sort(function(a, b) {
      return a.date.localeCompare(b.date) || a.strat.localeCompare(b.strat);
    }).map(function(t) {
      var g = Math.round(t.gross * lots * 100) / 100;
      var slipCost = slip * 0.05 * 2.0 * t.unitLegs * lots;
      var c = Math.round((t.charges * lots + slipCost) * 100) / 100;
      var net = Math.round((g - c) * 100) / 100;
      var cap = Math.round(t.capital * lots);
      return {
        date: t.date, exp: t.exp, strat: t.strat, sig: t.sig,
        sigCalc: t.sigCalc || t.sig, legs: t.legs,
        iv: t.iv ?? null, hv10: t.hv10 ?? null, hv30: t.hv30 ?? null,
        vrp: t.vrp ?? null, ivhv10: t.ivhv10 ?? null, dte: t.dte ?? null,
        rr25: t.rr25 ?? null, bf25: t.bf25 ?? null,
        dteBand: t.dteBand || null, dteInBand: t.dteInBand !== false,
        hvAsOf: t.hvAsOf || '', expiryKind: t.expiryKind || '',
        entryAt: t.entryAt || '', exitAt: t.exitAt || '',
        entryMin: t.entryMin ?? null, holdMin: t.holdMin ?? null,
        maePct: t.maePct ?? null, mfePct: t.mfePct ?? null,
        pathN: t.pathN ?? null, pathTotal: t.pathTotal ?? t.pathN ?? null,
        entrySpot: t.entrySpot ?? null,
        rulePass: t.rulePass === true, ruleFail: t.ruleFail || '',
        capital: cap, gross: g, cost: c, net: net,
        roc: cap > 0 ? (net / cap) * 100.0 : 0.0
      };
    });
  }

  function summarizeStrategyRows(rows, stratCode, sym, lots) {
    var totG = 0, totC = 0, totN = 0, wins = 0, pos = 0, neg = 0, peak = 0, maxDd = 0, rulePass = 0;
    var byDate = {};
    rows.forEach(function(r) {
      totG += r.gross;
      totC += r.cost;
      totN += r.net;
      if (r.rulePass) rulePass++;
      if (r.net > 0) { wins++; pos += r.net; }
      else { neg += Math.abs(r.net); }
      if (totN > peak) peak = totN;
      var dd = totN - peak;
      if (dd < maxDd) maxDd = dd;
      byDate[r.date] = (byDate[r.date] || 0) + r.capital;
    });
    var peakCap = 0;
    Object.keys(byDate).forEach(function(d) { peakCap = Math.max(peakCap, byDate[d]); });
    var cap = peakCap;
    return {
      trades: rows.length,
      sessions: Object.keys(byDate).length,
      rulePass: rulePass,
      wr: rows.length ? (wins / rows.length) * 100.0 : 0,
      totG: totG, totC: totC, totN: totN, cap: cap,
      roc: cap > 0 ? (totN / cap) * 100.0 : 0,
      maxDd: maxDd,
      pf: neg > 0 ? (pos / neg) : (pos > 0 ? Infinity : 0)
    };
  }

  const dayLabel = day => new Intl.DateTimeFormat('en-IN', {
    day:'numeric', month:'short', year:'numeric', timeZone:'Asia/Kolkata'
  }).format(new Date(day+'T12:00:00Z'));

  function showPriceDay() {
    const symbol = cxById('btSymbolSelect').value;
    const item = priceHistory?.[symbol]?.[cxById('btPriceDate').value];
    if (!item) return;
    const describe = time => {
      const mark = item.marks[time];
      return mark ? time+' · strike '+mark[0]+' · call '+fmtInr(mark[1])+' · put '+fmtInr(mark[2])
                  : time+' · no paired prices';
    };
    cxById('btPricePair').textContent = item.expiry ? describe('09:25')+'  |  '+describe('15:15')
      : 'Only daily readings are available for this date.';
    const readings = [];
    if (item.indexClose) readings.push('Index close '+item.indexClose.toLocaleString('en-IN'));
    if (item.atmIv) readings.push('ATM volatility '+item.atmIv.toFixed(2)+'%');
    if (item.expiry) readings.push('Dhan minute closes in IST for expiry '+dayLabel(item.expiry)+
      '. Prices follow the strike nearest the index. Each replay keeps its original strike.');
    cxById('btPriceResult').textContent = readings.join(' · ');
  }

  function showSimpleResult(rows, symbol, selected, lots) {
    const custom = selected === 'CUSTOM';
    const recordings = replayManifest.sessions.filter(s=>s.symbol===symbol);
    const last = recordings[recordings.length-1];
    const amount = rows.reduce((sum,r)=>sum+r.net,0);
    const wins = rows.filter(r=>r.net>0).length;
    const descriptions = {
      S1:'An iron condor aims to gain when the index stays within a range.',
      S2:'A long straddle buys a call and a put at the same strike. Either direction can help if the move is big enough.',
      ALL:'This adds up the results of both strategies.',
      CUSTOM:'Choose when to buy and sell in More settings, then select Run backtest.'
    };
    cxById('btExplain').textContent = descriptions[selected];
    const result = cxById('btSimpleAmount');
    result.textContent = rows.length ? fmtInr(Math.abs(amount))+' '+(amount<0?'loss':amount>0?'profit':'change') : 'No completed trades';
    result.className = !rows.length || amount===0 ? '' : amount>0?'text-emerald-400':'text-rose-400';
    cxById('btSimpleTrades').textContent = rows.length
      ? wins+' of '+rows.length+' trades made money after estimated costs.'
      : custom ? (replayResult ? (replayResult.skips[0]?.reason || 'These dates contain no matching sessions.') :
        'Run your rules to see whether a trade could open and close.')
      : ARCHIVE_MODE==='rules' ? 'No recorded trade met this strategy’s entry rules.'
      : 'A result needs recorded prices for the same options at entry and exit.';
    cxById('btSimpleBasis').textContent = (custom?'Your rules':ARCHIVE_MODE==='rules'?'Only days that met the entry rules':'Every day with a recorded entry and exit')+
      ' · '+lots+(lots===1?' lot':' lots')+' · simulated using recorded prices. Days with missing entry or exit prices are skipped.';
    const recent = cxById('btRecent');
    recent.replaceChildren();
    if (rows.length) {
      const table = document.createElement('table');
      table.className = 'bt-days';
      table.innerHTML = '<thead><tr><th scope="col">Latest trades</th><th scope="col">After costs</th></tr></thead>';
      const body = table.createTBody();
      for (const r of rows.slice(-3).reverse()) {
        const tr = body.insertRow();
        tr.insertCell().textContent = dayLabel(r.date)+(selected==='ALL'?' · '+r.strat:'');
        tr.insertCell().textContent = fmtInr(r.net,true);
      }
      recent.append(table);
    }
    cxById('btLatest').textContent = last ? recordings.length+' trading days with prices, from '+dayLabel(recordings[0].date)+
      ' through '+dayLabel(last.date)+'. Latest recording: '+last.first.slice(11,16)+'–'+last.last.slice(11,16)+' IST ('+last.points+' snapshots).'
      : 'No option prices have been archived for this index yet.';
    if (last && !custom && rows.every(r=>r.date!==last.date)) {
      cxById('btLatest').textContent += ' This selection has no completed trade on that last day.';
    }
    cxById('btTryHours').hidden = !last || last.first.slice(11,16)===last.last.slice(11,16);
    const history = priceHistory[symbol];
    cxById('btPriceHistory').hidden = !history;
    const dates = cxById('btPriceDate');
    if (history && dates.dataset.symbol!==symbol) {
      dates.replaceChildren(...Object.keys(history).sort().reverse().map(day=>new Option(dayLabel(day),day)));
      dates.dataset.symbol = symbol;
    }
    if (history) showPriceDay();
  }

  cxById('btPriceDate').addEventListener('change',showPriceDay);
  cxById('btTryHours').addEventListener('click',async () => {
    const symbol = cxById('btSymbolSelect').value;
    const last = replayManifest.sessions.filter(s=>s.symbol===symbol).at(-1);
    if (!last) return;
    cxById('btPresetSelect').value='CUSTOM';
    clearCriteriaInputs();
    CX_FILLED_FOR='CUSTOM'; CX_APPLIED=true;
    cxById('cxStructure').value='S2'; cxById('cxWeekday').value='ALL';
    for (const id of ['cxStop','cxTarget','cxTrail','cxHold','cxSpotMove','cxIvMove']) cxById(id).value='';
    cxById('cxFrom').value=last.date; cxById('cxTo').value=last.date;
    cxById('cxStart').value=last.first.slice(11,16);
    const nextMinute = new Date(Date.parse(last.first)+60000);
    const end = new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(nextMinute);
    cxById('cxEnd').value=end<last.last.slice(11,16)?end:last.first.slice(11,16);
    cxById('cxExit').value=last.last.slice(11,16);
    renderBacktestWorkspace();
    await runCustomReplay();
  });

  function renderBacktestWorkspace() {
    var selected = document.getElementById('btPresetSelect').value || 'S2';
    var sym = document.getElementById('btSymbolSelect').value || 'NIFTY';
    var lotsEl = document.getElementById('btLotsInput') || document.getElementById('btLots');
    var lots = Math.min(50, Math.max(1, Math.floor(Number(lotsEl && lotsEl.value) || 1)));
    if (document.getElementById('btLots')) document.getElementById('btLots').value = String(lots);

    var modeAll = document.getElementById('btModeAll');
    var modeRules = document.getElementById('btModeRules');
    if (modeAll) modeAll.classList.toggle('active', ARCHIVE_MODE !== 'rules');
    if (modeRules) modeRules.classList.toggle('active', ARCHIVE_MODE === 'rules');

    document.getElementById('btModeGroup').classList.toggle('hidden', selected === 'CUSTOM');
    var meta = btArchiveMeta();
    var baseRows = tradeArchive.filter(function(t) { return t.sym === sym && RecordedReplay.structures.includes(t.strat); });
    var baseDates = btDates(baseRows);
    var basePass = baseRows.filter(function(t) { return t.rulePass === true; }).length;
    var sizeEl = document.getElementById('btArchiveSize');
    if (sizeEl) {
      sizeEl.textContent = baseRows.length + ' recorded structures · ' + baseDates.length +
        ' replayable sessions' + (baseDates.length ? ' (' + baseDates[0] + ' → ' + baseDates[baseDates.length - 1] + ')' : '') +
        ' · ' + basePass + ' rule matches · ' + ((meta.excluded || []).filter(e=>!e.symbols||e.symbols.includes(sym)).length) + ' sessions excluded';
    }
    var modeNote = document.getElementById('btModeNote');
    if (modeNote) {
      modeNote.className = 'text-[11px] mono ' + (ARCHIVE_MODE === 'rules' ? 'text-sky-300' : 'text-amber-300');
      modeNote.textContent = ARCHIVE_MODE === 'rules'
        ? 'Rule-matches mode hides every structure whose published conditions failed on the recorded inputs. ' + basePass + ' of ' + baseRows.length + ' ' + sym + ' structures remain; the full view lists each excluded structure with its failing bound.'
        : 'All recorded trades are shown as the unconditional baseline, including sessions where the published rule did not fire. Prices come from recorded Upstox snapshots or Dhan minute closes.';
    }
    var restated = document.getElementById('btRestatedCount');
    if (restated) {
      restated.textContent = 'Rule replay: ' + basePass + ' of ' + baseRows.length + ' recorded ' + sym +
        ' structures satisfy their published signal, expiry and DTE conditions. ' + (baseRows.length - basePass) +
        ' are shown as the counterfactual baseline and flagged in the ledger.';
    }
    var excludedEl = document.getElementById('btExcluded');
    if (excludedEl) {
      var bits = [];
      if (meta.excluded && meta.excluded.length) {
        bits.push('Excluded sessions: ' + meta.excluded.filter(e=>!e.symbols||e.symbols.includes(sym)).map(function(e) { return e.date + ' — ' + e.reason; }).join(' · '));
      }
      if (meta.unreadable && meta.unreadable.length) {
        bits.push(meta.unreadable.length + ' unreadable capture(s) skipped, never filled.');
      }
      excludedEl.textContent = bits.join(' · ');
    }

    if (selected === 'CUSTOM') {
      const available = replayManifest ? replayManifest.sessions.filter(s=>s.symbol===sym) : [];
      sizeEl.textContent = available.length ? available.length+' recorded sessions · '+available[0].date+' → '+available[available.length-1].date : 'Recorded sessions load when you run';
      modeNote.textContent = 'Upstox snapshots and Dhan minute closes. Stops and targets use the next observed price. Unresolved exits are excluded from P&L.';
      restated.textContent = 'Entry conditions use captured metrics and prior-session HV. One trade per structure per session; missing entry metrics fail their condition.';
      excludedEl.textContent = 'Replay exclusions are listed under Data coverage & assumptions.';
      document.getElementById('btHypothesisLine').textContent = 'Custom rules · fixed strikes at entry · first observed exit trigger';
      document.getElementById('btTriggerBadge').textContent = 'Entry '+cxById('cxStart').value+'–'+cxById('cxEnd').value+' · exit by '+cxById('cxExit').value+' IST';
    }
    syncPresetCriteria();
    updateCriteriaUi(selected);
    document.getElementById('runBacktestBtn').textContent = selected === 'CUSTOM' ? 'Run backtest' : 'Replay archive';
    if (selected !== 'CUSTOM') document.getElementById('btTriggerBadge').textContent='Fixed archived entry & exit · estimated transaction costs';
    var ledgerIndexEl = document.getElementById('btLedgerIndex');
    if (ledgerIndexEl) ledgerIndexEl.textContent = sym;
    var scoreIndexEl = document.getElementById('btScorecardIndex');
    if (scoreIndexEl) scoreIndexEl.textContent = sym;

    var criteriaOn = (selected === 'CUSTOM') || CX_APPLIED;
    var cxHintEl = document.getElementById('cxHint');
    if (cxHintEl) cxHintEl.textContent = '';
    var rows = computeBtRows();
    showSimpleResult(rows,sym,selected,lots);
    if (cxHintEl && selected === 'CUSTOM') {
      cxHintEl.textContent = rows.length + ' closed replay trades';
    } else if (cxHintEl && criteriaOn) {
      cxHintEl.textContent = rows.length
        ? rows.length.toLocaleString('en-IN') + ' archive matches · ' + criteriaSummary(readCustomCriteria())
        : '0 archive matches · ' + criteriaSummary(readCustomCriteria());
      cxHintEl.className = 'text-[11px] mono ' + (rows.length ? 'text-emerald-300' : 'text-rose-400');
    } else if (cxHintEl && selected !== 'ALL') {
      cxHintEl.textContent = 'Preset entry bounds copied below. Edit a rule, then Run backtest to test custom exits.';
      cxHintEl.className = 'text-[11px] mono text-slate-400';
    }

    var codes = RecordedReplay.structures.filter(code => replayManifest.geometry[sym]?.[code]);
    var namesMap = {
      S1: 'S1 · VRP Iron Condor',
      S2: 'S2 · Gamma Long Straddle',
      ALL: 'ALL · Combined ledger',
      CUSTOM: 'Custom rules · all selected trades'
    };

    function scorecardRow(code, st, isSel, onclickCode) {
      return '<tr' + (onclickCode ? ' onclick="document.getElementById(\'btPresetSelect\').value=\'' + onclickCode + '\'; document.getElementById(\'runBacktestBtn\').click();" class="cursor-pointer ' + (isSel ? 'bg-sky-500/15 font-bold' : 'hover:bg-[#111c2d]') + '"' : ' class="' + (isSel ? 'bg-sky-500/15 font-bold' : '') + '"') + '>' +
        '<td class="py-2 px-3 text-white font-bold">' + namesMap[code] + '</td>' +
        '<td class="py-2 px-3 text-right text-slate-300">' + st.sessions + '</td>' +
        '<td class="py-2 px-3 text-right text-amber-300">' + st.rulePass + '/' + st.trades + '</td>' +
        '<td class="py-2 px-3 text-right text-white">' + st.wr.toFixed(1) + '%</td>' +
        '<td class="py-2 px-3 text-right ' + (st.totG >= 0 ? 'text-sky-300' : 'text-rose-400') + '">' + fmtInr(st.totG, true) + '</td>' +
        '<td class="py-2 px-3 text-right text-slate-300">-' + fmtInr(st.totC, false) + '</td>' +
        '<td class="py-2 px-3 text-right font-extrabold ' + (st.totN >= 0 ? 'text-emerald-400' : 'text-rose-400') + '">' + fmtInr(st.totN, true) + '</td>' +
        '<td class="py-2 px-3 text-right font-bold text-sky-300">' + fmtInr(st.cap, false) + '</td>' +
        '<td class="py-2 px-3 text-right font-extrabold ' + (st.roc >= 0 ? 'text-sky-300' : 'text-rose-400') + '">' + (st.roc >= 0 ? '+' : '') + st.roc.toFixed(2) + '%</td>' +
        '<td class="py-2 px-3 text-right text-rose-400">' + fmtInr(st.maxDd, false) + '</td>' +
        '<td class="py-2 px-3 text-right text-emerald-300">' + (Number.isFinite(st.pf) ? st.pf.toFixed(2) : '∞') + '</td>' +
      '</tr>';
    }

    var barNet = [], barCap = [], scorecardHtml = '';
    (codes.length>1?codes.concat(['ALL']):codes).forEach(function(code) {
      var sRows = computeBtRows(code);
      var st = summarizeStrategyRows(sRows, code, sym, lots);
      if (code !== 'ALL') { barNet.push(st.totN); barCap.push(st.cap); }
      scorecardHtml += scorecardRow(code, st, code === selected || (selected === 'CUSTOM' && code === 'ALL'), selected === 'CUSTOM' ? null : code);
    });
    var scBody = document.getElementById('btScorecardBody');
    if (scBody) scBody.innerHTML = scorecardHtml;
    var scMeta = document.getElementById('btScorecardMeta');
    if (scMeta) {
      scMeta.textContent = (selected === 'CUSTOM' ? btDates(rows).length : baseDates.length) + ' sessions · ' + (selected === 'CUSTOM' ? 'custom replay trades' : ARCHIVE_MODE === 'rules' ? 'rule matches only' : 'all recorded trades') +
        (criteriaOn ? ' · entry and exit rules applied' : '') + ' · peak capital sums same-session structures';
    }
    var cMeta = document.getElementById('btCompareMeta');
    if (cMeta) { const dates=selected==='CUSTOM'?btDates(rows):baseDates; cMeta.textContent=dates.length+' sessions · '+(dates.length?dates[dates.length-1]:'no data'); }

    if (!rows.length) {
      ['resNetPnl','resCapitalUsed','resRocPct','resWinRate','resProfitFactor','resMaxDd','resCharges'].forEach(function(id) { document.getElementById(id).textContent = '—'; });
      var count = baseRows.filter(function(t) { return selected === 'ALL' || selected === 'CUSTOM' || t.strat === selected; }).length;
      document.getElementById('resTradeCount').textContent = '0 ' + (selected === 'CUSTOM' ? 'Replay Trades' : ARCHIVE_MODE === 'rules' ? 'Rule Matches' : 'Recorded Trades');
      document.getElementById('resNetSub').textContent = criteriaOn
        ? 'No closed replay trades for these rules'
        : ARCHIVE_MODE === 'rules'
          ? '0 of ' + count + ' recorded structures passed their published rule'
          : 'No recorded sessions for this selection';
      document.getElementById('resCapitalSub').textContent = 'Capital unavailable';
      document.getElementById('resRocSub').textContent = criteriaOn
        ? 'Widen or disable some criteria'
        : 'No replayable structure for this selection';
      document.getElementById('resMaxDdSub').textContent = 'Equity history unavailable';
      document.getElementById('btHypothesisLine').textContent = criteriaOn
        ? 'Custom rules · run backtest to evaluate entries and exits against recorded marks.'
        : ARCHIVE_MODE === 'rules'
          ? 'No recorded structure passed its published rule. Switch to “All recorded trades” to inspect the counterfactual baseline.'
          : 'The archive contains ' + count + ' recorded structures for this selection.';
      document.getElementById('btLedgerBody').innerHTML = '<tr><td colspan="10" class="p-4 text-slate-300">' +
        (criteriaOn ? 'No closed replay trades. Run the rules, then check data coverage for skipped or unresolved trades.' : ARCHIVE_MODE === 'rules' ? 'No structure passed its published rule in these sessions.' : 'No recorded sessions for this selection.') + '</td></tr>';
      var emptyMeta = document.getElementById('btLedgerMeta');
      if (emptyMeta) {
        emptyMeta.textContent = criteriaOn
          ? '0 matches · criteria screen'
          : ARCHIVE_MODE === 'rules'
            ? '0 rule matches · ' + count + ' recorded structures checked'
            : '0 trades · ' + count + ' records in archive for this selection';
      }
      var empty = {labels: [], datasets: []};
      btMainChart = updateOrCreateChart(btMainChart, document.getElementById('btMainCanvas'), 'line', empty, chartOpts('₹', true));
      btCompareChart = updateOrCreateChart(btCompareChart, document.getElementById('btCompareCanvas'), 'bar', empty, chartOpts('₹', true));
      return;
    }

    var dates = ['Start'], netArr = [0], grossArr = [0], ddArr = [0];
    var runG = 0, runN = 0, peak = 0;
    rows.forEach(function(r) {
      runG += r.gross;
      runN += r.net;
      dates.push(r.date.slice(5) + ((selected === 'ALL' || selected === 'CUSTOM') ? (' ' + r.strat) : ''));
      grossArr.push(runG);
      netArr.push(runN);
      if (runN > peak) peak = runN;
      ddArr.push(runN - peak);
    });

    var summary = summarizeStrategyRows(rows, selected, sym, lots);
    var ddPct = summary.cap > 0 ? (summary.maxDd / summary.cap) * 100.0 : 0;

    document.getElementById('resNetPnl').textContent = fmtInr(summary.totN, true);
    document.getElementById('resNetPnl').className = 'text-lg mono font-extrabold mt-0.5 ' + (summary.totN >= 0 ? 'text-emerald-400' : 'text-rose-400');
    document.getElementById('resNetSub').textContent = 'Gross: ' + fmtInr(summary.totG, true);
    document.getElementById('resCapitalUsed').textContent = fmtInr(summary.cap, false);
    document.getElementById('resCapitalSub').textContent = 'Max daily allocation · ' + summary.sessions + ' session' + (summary.sessions === 1 ? '' : 's');
    document.getElementById('resRocSub').textContent = 'Net P&L / max daily allocation';
    document.getElementById('resRocPct').textContent = (summary.roc >= 0 ? '+' : '') + summary.roc.toFixed(2) + '%';
    document.getElementById('resRocPct').className = 'text-lg mono font-extrabold mt-0.5 ' + (summary.roc >= 0 ? 'text-emerald-300' : 'text-rose-400');
    document.getElementById('resWinRate').textContent = summary.wr.toFixed(1) + '%';
    document.getElementById('resTradeCount').textContent = summary.trades + (selected === 'CUSTOM' ? ' Replay Trades' : ARCHIVE_MODE === 'rules' ? ' Rule Matches' : ' Recorded Trades');
    document.getElementById('resProfitFactor').textContent = (Number.isFinite(summary.pf) ? summary.pf.toFixed(2) : '∞');
    document.getElementById('resMaxDd').textContent = fmtInr(summary.maxDd, false);
    var ddSubEl = document.getElementById('resMaxDdSub');
    if (ddSubEl) ddSubEl.textContent = ddPct.toFixed(1) + '% of peak capital';
    document.getElementById('resCharges').textContent = fmtInr(summary.totC, false);

    var mCtx = document.getElementById('btMainCanvas');
    if (activeBtChartMode === 'dd') {
      var ddData = {
        labels: dates,
        datasets: [{
          label: 'Underwater Net Drawdown (₹)',
          data: ddArr,
          borderColor: '#f43f5e',
          backgroundColor: 'rgba(244, 63, 94, 0.18)',
          borderWidth: 2.6,
          pointRadius: 4,
          fill: true,
          showLabels: false,
          tension: 0
        }]
      };
      btMainChart = updateOrCreateChart(btMainChart, mCtx, 'line', ddData, chartOpts('₹', true));
    } else {
      var eqData = {
        labels: dates,
        datasets: [
          {
            label: 'Net P&L After Upstox Costs (₹)',
            data: netArr,
            borderColor: '#10b981',
            backgroundColor: 'rgba(16, 185, 129, 0.14)',
            borderWidth: 3,
            pointRadius: 4,
            fill: true,
            showLabels: false,
            labelStep: Math.max(1, Math.floor(dates.length / 5)),
            labelPrefix: '₹',
            labelDecimals: 0,
            labelColor: '#6ee7b7',
            tension: 0
          },
          {
            label: 'Gross P&L (₹)',
            data: grossArr,
            borderColor: '#38bdf8',
            borderDash: [5, 4],
            borderWidth: 2.2,
            pointRadius: 3,
            fill: false,
            showLabels: false,
            tension: 0
          }
        ]
      };
      btMainChart = updateOrCreateChart(btMainChart, mCtx, 'line', eqData, chartOpts('₹', true));
    }

    var cCtx = document.getElementById('btCompareCanvas');
    var compData = {
      labels: codes.map(code => namesMap[code]),
      datasets: [
        { label: 'Net P&L (₹)', data: barNet, backgroundColor: barNet.map(function(v) { return v >= 0 ? '#10b981' : '#f43f5e'; }) },
        { label: 'Peak Capital (₹)', data: barCap, backgroundColor: '#38bdf8' }
      ]
    };
    btCompareChart = updateOrCreateChart(btCompareChart, cCtx, 'bar', compData, chartOpts('₹', true));

    var shown = rows.length > ARCHIVE_ROW_LIMIT ? rows.slice(-ARCHIVE_ROW_LIMIT) : rows;
    var metaEl = document.getElementById('btLedgerMeta');
    if (metaEl) {
      metaEl.textContent = (selected === 'CUSTOM' ? 'Custom replay trades' : ARCHIVE_MODE === 'rules' ? 'Rule matches only' : 'All recorded trades') + ' · ' +
        rows.length.toLocaleString('en-IN') + ' matched' +
        (shown.length < rows.length ? ' · showing latest ' + shown.length.toLocaleString('en-IN') + ' (CSV exports all)' : '') +
        ' · ' + (rows.length ? rows[0].date + ' → ' + rows[rows.length - 1].date : '');
    }
    document.getElementById('btLedgerBody').innerHTML = shown.map(function(r) {
      var band = r.dteBand ? (r.dteInBand ? 'inside ' + r.dteBand[0] + '–' + r.dteBand[1] : 'outside ' + r.dteBand[0] + '–' + r.dteBand[1]) : '';
      var signal = [];
      if (r.iv !== null) signal.push('IV ' + r.iv.toFixed(2) + '%');
      if (r.hv10 !== null) signal.push('HV10 ' + r.hv10.toFixed(2) + '%');
      if (r.hv30 !== null) signal.push('HV30 ' + r.hv30.toFixed(2) + '%');
      if (r.vrp !== null) signal.push('VRP ' + (r.vrp >= 0 ? '+' : '') + r.vrp.toFixed(2) + ' pp');
      if (r.rr25 !== null) signal.push('RR25 ' + (r.rr25 >= 0 ? '+' : '') + r.rr25.toFixed(2) + ' pp');
      if (r.bf25 !== null) signal.push('BF25 ' + (r.bf25 >= 0 ? '+' : '') + r.bf25.toFixed(2) + ' pp');
      var path = r.pathN === null ? '' :
        'entry ' + r.entryAt + ' → exit ' + r.exitAt + ' IST' +
        '<div class="text-[10px] text-slate-500 font-normal">' + (r.exitReason ? r.exitReason + ' · ' : '') + 'held ' + r.holdMin + ' min · path ' + r.pathN + '/' + r.pathTotal + ' captures' +
        (r.maxGap ? ' · largest mark gap ' + r.maxGap + ' min' : '') +
        (r.maePct === null ? '' : ' · worst −' + r.maePct.toFixed(2) + '% / best +' + r.mfePct.toFixed(2) + '% of capital') + '</div>';
      return '<tr class="hover:bg-[#111c2d] align-top">' +
        '<td class="py-2 px-3 text-white font-semibold whitespace-nowrap">' + r.date +
          '<div class="text-[10px] text-slate-400 font-normal">' + r.exp.slice(5) + ' · DTE ' + r.dte + ' · ' + r.expiryKind +
          (band ? ' · band ' + band : '') + '</div></td>' +
        '<td class="py-2 px-3 font-bold ' + (r.rulePass ? 'text-emerald-300' : 'text-rose-300') + '">' + r.strat +
          '<div class="text-[10px] font-normal ' + (r.rulePass ? 'text-emerald-400' : 'text-rose-400') + '">' + (r.rulePass ? 'rule passed' : 'rule failed') + '</div>' +
          (r.ruleFail ? '<div class="text-[10px] text-slate-500 font-normal">' + r.ruleFail + '</div>' : '') + '</td>' +
        '<td class="py-2 px-3 text-slate-200">' + signal.join(' · ') +
          '<div class="text-[10px] text-slate-500 font-normal">HV as of ' + (r.hvAsOf || '—') + ' · entry spot ' + (r.entrySpot === null ? '—' : r.entrySpot) + '</div></td>' +
        '<td class="py-2 px-3 text-slate-300">' + path + '</td>' +
        '<td class="py-2 px-3 text-slate-300">' + r.legs + '</td>' +
        '<td class="py-2 px-3 text-right font-bold text-sky-300">' + fmtInr(r.capital, false) + '</td>' +
        '<td class="py-2 px-3 text-right ' + (r.gross >= 0 ? 'text-sky-300' : 'text-rose-400') + '">' + fmtInr(r.gross, true) + '</td>' +
        '<td class="py-2 px-3 text-right text-slate-300">-' + fmtInr(r.cost, false) + '</td>' +
        '<td class="py-2 px-3 text-right font-extrabold ' + (r.net >= 0 ? 'text-emerald-400' : 'text-rose-400') + '">' + fmtInr(r.net, true) + '</td>' +
        '<td class="py-2 px-3 text-right font-bold ' + (r.roc >= 0 ? 'text-sky-300' : 'text-rose-400') + '">' + (r.roc >= 0 ? '+' : '') + r.roc.toFixed(2) + '%</td>' +
      '</tr>';
    }).join('');
  }
  var btPresetEl = document.getElementById('btPresetSelect');
  if (btPresetEl) {
    btPresetEl.addEventListener('change', function() {
      CX_FILLED_FOR = null;
      if (btPresetEl.value==='CUSTOM') cxById('btAdvanced').open=true;
      if (btPresetEl.value === 'ALL' || btPresetEl.value === 'CUSTOM') {
        clearCriteriaInputs();
        CX_APPLIED = (btPresetEl.value === 'CUSTOM');
        if (btPresetEl.value === 'CUSTOM') CX_FILLED_FOR = 'CUSTOM';
      }
      renderBacktestWorkspace();
    });
  }
  var btSymbolEl = document.getElementById('btSymbolSelect');
  if (btSymbolEl) {
    btSymbolEl.addEventListener('change', function() {
      const hasCondor = !!replayManifest.geometry[btSymbolEl.value]?.S1;
      for (const option of btPresetEl.options) {
        option.disabled = !hasCondor && ['S1','ALL'].includes(option.value);
        option.hidden = option.disabled;
      }
      const customCondor = cxById('cxStructure').querySelector('[value="S1"]');
      customCondor.disabled = !hasCondor; customCondor.hidden = !hasCondor;
      if (!hasCondor && ['S1','ALL'].includes(btPresetEl.value)) btPresetEl.value='S2';
      if (!hasCondor && cxById('cxStructure').value==='S1') cxById('cxStructure').value='S2';
      // Stop/target percentages mirror ₹ levels against the selected index's
      // 1-lot capital, so refill them (unless the user already applied a screen).
      var p = btPresetEl ? btPresetEl.value : '';
      if (PRESET_SCREENS[p] && !CX_APPLIED) CX_FILLED_FOR = null;
      renderBacktestWorkspace();
    });
  }
  ['btLotsInput', 'btLots', 'btSlippageTicks'].forEach(function(id) {
    var el = document.getElementById(id);
    if (el) {
      el.addEventListener('change', renderBacktestWorkspace);
      el.addEventListener('input', renderBacktestWorkspace);
    }
  });

  // Archive display mode: all recorded structures vs published-rule matches.
  [['btModeAll', 'all'], ['btModeRules', 'rules']].forEach(function(pair) {
    var el = document.getElementById(pair[0]);
    if (el) {
      el.addEventListener('click', function() {
        ARCHIVE_MODE = pair[1];
        renderBacktestWorkspace();
      });
    }
  });

  // Criteria builder: editing any bound turns the mirrored preset into a custom
  // screen so the edit always drives the ledger instead of being decorative.
  criteriaInputIds().forEach(function(id) {
    var el = document.getElementById(id);
    if (!el) return;
    function onChange() {
      if (btPresetEl && btPresetEl.value !== 'CUSTOM') {
        btPresetEl.value = 'CUSTOM';
        CX_APPLIED = true;
        CX_FILLED_FOR = 'CUSTOM';
      }
      renderBacktestWorkspace();
    }
    el.addEventListener('change', onChange);
    if (el.type !== 'checkbox' && el.tagName !== 'SELECT') el.addEventListener('input', onChange);
  });

  var cxReset = document.getElementById('cxResetBtn');
  if (cxReset) {
    cxReset.addEventListener('click', function() {
      clearCriteriaInputs();
      var p = btPresetEl ? btPresetEl.value : '';
      CX_APPLIED = (p === 'CUSTOM');
      renderBacktestWorkspace();
      toast('Criteria cleared');
    });
  }

  document.getElementById('runBacktestBtn').addEventListener('click', async function() {
    if (btPresetEl.value === 'CUSTOM') { await runCustomReplay(); return; }
    renderBacktestWorkspace();
    toast('Backtest updated');
  });

  document.querySelectorAll('.btchart-btn').forEach(function(btn) {
    btn.addEventListener('click', function() {
      activeBtChartMode = this.getAttribute('data-btchart');
      document.querySelectorAll('.btchart-btn').forEach(function(b) {
        b.classList.toggle('active', b.getAttribute('data-btchart') === activeBtChartMode);
      });
      renderBacktestWorkspace();
    });
  });

  document.getElementById('downloadBtCsvBtn').addEventListener('click', function() {
    var rows = computeBtRows();
    var preset = document.getElementById('btPresetSelect').value || 'S2';
    var sym = document.getElementById('btSymbolSelect').value || 'NIFTY';
    var esc = function(value) { return '"' + String(value === null || value === undefined ? '' : value).replace(/"/g, '""') + '"'; };
    var lines = ['Date,Expiry,DTE,DTE_In_Published_Band,Expiry_Kind,Scenario,Rule_Passed,Rule_Failure,Signal,IV_Pct,HV10_Pct,HV30_Pct,HV_AsOf,Structure,Entry_IST,Exit_IST,Hold_Min,Path_Captures,Path_Total,Worst_DD_Pct_Capital,Best_Gain_Pct_Capital,Entry_Spot,Capital_INR,Gross_INR,Charges_INR,Net_INR,ROC_Pct,Source,Exit_Reason,Entry_Archive,Exit_Archive,Largest_Mark_Gap_Min'];
    rows.forEach(function(r) {
      lines.push([r.date, r.exp, r.dte, r.dteInBand ? 'yes' : 'no', r.expiryKind, r.strat,
        r.rulePass ? 'pass' : 'fail', esc(r.ruleFail), esc(r.sig), r.iv, r.hv10, r.hv30, esc(r.hvAsOf),
        esc(r.legs),
        esc(r.entryAt), esc(r.exitAt), r.holdMin, r.pathN, r.pathTotal,
        r.maePct, r.mfePct, r.entrySpot,
        r.capital, r.gross, r.cost, r.net, r.roc.toFixed(2), r.source || 'recorded_capture', esc(r.exitReason), esc(r.entrySource), esc(r.exitSource), r.maxGap ?? ''].join(','));
    });
    var name = 'volatility_lab_' + sym.toLowerCase() + '_' + (preset === 'CUSTOM' ? 'custom' : preset.toLowerCase()) + '_backtest.csv';
    var blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    toast('Downloaded ' + name + ' (' + rows.length + ' trades)');
  });

  retry.addEventListener('click', selectWorkspace);
  window.addEventListener('hashchange', selectWorkspace);
  selectWorkspace();
}
