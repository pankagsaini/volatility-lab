// Publish only the known public files. Application code and replay settings
// always come from the application checkout, including on repeat staging.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const {gzipSync, gunzipSync} = require('node:zlib');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {isDeepStrictEqual} = require('node:util');
const assets = require('./replay_assets.cjs');
const root = path.resolve(__dirname, '..');
const symbols = new Set(['NIFTY', 'BANKNIFTY', 'SENSEX', 'FINNIFTY', 'MIDCPNIFTY']);
const day = value => /^\d{4}-\d{2}-\d{2}$/.test(value) &&
  Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function pricingReceipts(previous = []) {
  const site = path.join(root, 'docs');
  const research = read(path.join(site, 'index-research.json'));
  const closing = read(path.join(site, 'eod-chains.json'));
  const bundles = [...previous, {
    rate: read(path.join(root, 'volatility_lab/data/risk_free_rate.json')),
    dividends: read(path.join(root, 'volatility_lab/data/dividend_yields.json'))
  }, read(path.join(site, 'pricing-inputs.json')), {
    dividends: Object.fromEntries(Object.entries(research.indices).map(([sym, row]) => [sym, row.dividend]))
  }, ...(closing.rate_observations || []).map(rate => ({rate}))];
  const checks = new Map();
  function retain(row, symbol) {
    if (!row || !Number.isFinite(Date.parse(row.checked_at)) || !/^[a-f0-9]{64}$/.test(row.sha256)) return;
    const fields = ['checked_at', 'source', 'sha256', 'yield_percent', ...(symbol ? ['model_yield', 'as_of'] : ['model_rate'])];
    const receipt = Object.fromEntries(fields.map(field => [field, row[field]]));
    if (!checks.has(row.checked_at)) checks.set(row.checked_at, {dividends:{}});
    const bundle = checks.get(row.checked_at), target = symbol ? bundle.dividends : bundle, key = symbol || 'rate';
    assert(!target[key] || isDeepStrictEqual(target[key], receipt), 'Conflicting pricing receipts at ' + row.checked_at);
    target[key] = receipt;
  }
  for (const bundle of bundles) {
    retain(bundle.rate);
    for (const sym of symbols) retain(bundle.dividends?.[sym], sym);
  }
  return [...checks].sort(([a], [b]) => Date.parse(a)-Date.parse(b) || a.localeCompare(b)).map(([, bundle]) => bundle);
}

function refreshPricing(destination, checkpoint) {
  const file = path.join(destination, 'replay', 'manifest.json'), manifest = read(file);
  const prior = checkpoint && fs.existsSync(checkpoint) ? read(checkpoint) : [];
  const receipts = pricingReceipts([...(manifest.pricingReceipts || []), ...prior]);
  function write(file, data) {
    fs.mkdirSync(path.dirname(file), {recursive:true});
    const temporary = file + '.' + crypto.randomUUID() + '.tmp';
    try {
      fs.writeFileSync(temporary, JSON.stringify(data));
      fs.renameSync(temporary, file);
    } finally { fs.rmSync(temporary, {force:true}); }
  }
  write(file, {...manifest, pricingReceipts:receipts});
  if (checkpoint) write(checkpoint, receipts);
}

function checkIdentity(item) {
  assert(symbols.has(item.symbol) && day(item.date) && item.file === item.symbol + '-' + item.date + '.json',
    'Unexpected replay filename ' + item.file);
  assert(/^[a-f0-9]{64}$/.test(item.sha256), 'Missing replay checksum for ' + item.file);
}

function loadSession(directory, item) {
  checkIdentity(item);
  let bytes = fs.readFileSync(path.join(directory, 'replay', item.file));
  if (item.releaseAsset === true) {
    assert.equal(bytes.toString().replace(/\r\n$/, '\n'), assets.pointer(item), 'Invalid release pointer for ' + item.file);
    bytes = assets.getAsset(item);
  }
  const digest = crypto.createHash('sha256').update(bytes).digest('hex');
  assert.equal(digest, item.sha256, 'Replay checksum mismatch for ' + item.file);
  const session = JSON.parse(bytes);
  const points = session.points;
  assert(session.schema === 1 && session.symbol === item.symbol && session.date === item.date &&
    day(session.expiry) && session.expiry >= session.date && Array.isArray(points) && points.length > 0 &&
    points.length === item.points && points[0].at === item.first && points.at(-1).at === item.last &&
    session.source === item.source, 'Replay metadata mismatch for ' + item.file);
  validateContract(session, item);
  for (const [expiry, alternate] of Object.entries(session.otherExpiries || {})) {
    assert(alternate.expiry === expiry && expiry !== session.expiry, 'Invalid alternate expiry in ' + item.file);
    validateContract(alternate, item);
  }
  if (item.candlePoints !== undefined || session.backfill !== undefined) {
    const native = points.filter(point => point.source !== 'Upstox 1-minute candle close');
    assert(native.length > 0 && item.capturePoints === native.length && item.candlePoints > 0 &&
      item.candlePoints === points.length - native.length && native.at(-1).at === item.lastSnapshot &&
      session.backfill?.expiry === session.expiry, 'Invalid recovered-minute metadata in ' + item.file);
  }
  return {bytes, session};
}

function validateContract(session, item) {
  assert(session.schema === 1 && session.symbol === item.symbol && session.date === item.date &&
    day(session.expiry) && session.expiry >= item.date && Array.isArray(session.points) && session.points.length > 0,
    'Invalid replay contract in ' + item.file);
  assert(Number.isSafeInteger(session.lot) && session.lot > 0 &&
    (!session.hvAsOf || (day(session.hvAsOf) && session.hvAsOf < item.date)), 'Invalid replay contract or HV date in ' + item.file);
  for (const key of ['opt_exch','opt_stt','opt_stamp','ipft_opt','sebi']) {
    assert(Number.isFinite(session.rates?.[key]) && session.rates[key] >= 0, 'Invalid charge ' + key + ' in ' + item.file);
  }
  let previous = -Infinity;
  for (const p of session.points) {
    const time = Date.parse(p.at);
    assert(typeof p.at === 'string' && p.at.startsWith(item.date + 'T') && p.at.endsWith('+05:30') &&
      time > previous && typeof p.source === 'string' && p.source.length > 0 && Array.isArray(p.chain) &&
      p.chain.every(cell => Array.isArray(cell) && cell.length === 11 && Number.isFinite(cell[0]) && cell[0] > 0 &&
        cell.every(value => value === null || Number.isFinite(value))),
      'Invalid replay point in ' + item.file);
    if (p.quoteEvidence !== undefined) {
      const strikes = new Set(p.chain.map(cell => String(cell[0])));
      assert(isObject(p.quoteEvidence), 'Invalid option evidence in ' + item.file);
      const eventTime = t => Number.isSafeInteger(t) && t >= 946684800000 && t <= time;
      for (const [strike, pair] of Object.entries(p.quoteEvidence)) {
        assert(strikes.has(strike) && Array.isArray(pair) && pair.length === 2 &&
          pair.some(Boolean), 'Evidence does not identify a recorded strike in ' + item.file);
        for (const side of pair.filter(x => x !== null)) {
          assert(Array.isArray(side) && (side.length === 1 || side.length === 6) &&
            (eventTime(side[0]) || (side[0] === null && side.length === 6)), 'Invalid trade event in ' + item.file);
          if (side.length === 6) {
            const [, quoted, bid, ask, bidSize, askSize] = side;
            assert(eventTime(quoted) && [bid,ask,bidSize,askSize].every(v=>Number.isFinite(v) && v>0) &&
              ask>bid, 'Invalid timestamped option book in ' + item.file);
          }
        }
      }
    }
    previous = time;
  }
}

// Mirror reconcile_trade_order. A legacy trade timestamp after the quote
// can only be withdrawn with the identical source and intact book.
function reconcileTradeOrder(old, next) {
  if (old.source !== next.source || old.source === 'Upstox 1-minute candle close' || !old.quoteEvidence) return old;
  let cleaned;
  for (const [strike,pair] of Object.entries(old.quoteEvidence)) {
    for (const [side,prior] of pair.entries()) {
      if (prior?.length !== 6 || !Number.isSafeInteger(prior[0]) ||
          !Number.isSafeInteger(prior[1]) || prior[0] <= prior[1]) continue;
      const event = next.quoteEvidence?.[strike]?.[side];
      if (!isDeepStrictEqual(event,[null,...prior.slice(1)])) continue;
      cleaned ??= {...old.quoteEvidence};
      if (cleaned[strike] === pair) cleaned[strike] = pair.slice();
      cleaned[strike][side] = event;
    }
  }
  return cleaned ? {...old,quoteEvidence:cleaned} : old;
}

// Mirror import_replay_sessions.trade_upgrade. The first timestamped trade can
// replace a secondary pilot LTP only if the same capture retains the old chain.
function tradeUpgrade(old, next) {
  const {chain:priorChain, quoteEvidence:before={}, ...previous} = old;
  const {chain, chainLtp, quoteEvidence:after={}, ...current} = next;
  if (!isObject(chainLtp) || !Object.keys(chainLtp).length || !isDeepStrictEqual(previous,current)) return false;
  const restored = chain.map(cell=>cell.slice());
  const byStrike = new Map(restored.map(cell=>[String(cell[0]),cell]));
  if (byStrike.size !== restored.length) return false;
  const time = Date.parse(next.at);
  for (const [strike, prices] of Object.entries(chainLtp)) {
    const row = byStrike.get(strike);
    if (!row || !Array.isArray(prices) || prices.length !== 2 || !after[strike]) return false;
    for (const [side, column] of [1,6].entries()) {
      if (prices[side] === row[column]) continue;
      const trade = after[strike][side]?.[0];
      if (!(row[column]>0) || before[strike]?.[side]?.[0] != null ||
          !Number.isSafeInteger(trade) || !(trade<=time && time-trade<=120000)) return false;
      row[column] = prices[side];
    }
  }
  for (const [strike, pair] of Object.entries(before)) {
    if (!after[strike]) return false;
    for (const [side, prior] of pair.entries()) {
      if (prior === null) continue;
      const event = after[strike][side];
      if (!event || !isDeepStrictEqual(prior.slice(1),event.slice(1)) ||
          (prior[0] !== null && prior[0] !== event[0])) return false;
    }
  }
  return isDeepStrictEqual(restored,priorChain);
}

function preserveSession(old, updated, filename) {
  const secondary = ['SENSEX','FINNIFTY','MIDCPNIFTY'].includes(old.symbol);
  const byTime = new Map(updated.points.map(point => [point.at, point]));
  for (const original of old.points) {
    const next = byTime.get(original.at);
    assert(next, 'Recorded point removed or changed in ' + filename + ' at ' + original.at);
    const point = reconcileTradeOrder(original,next);
    if (secondary && next.chainLtp && !point.chainLtp && tradeUpgrade(point,next)) continue;
    const {quoteEvidence:before, ...oldPoint}=point, {quoteEvidence:after, ...newPoint}=next;
    assert(isDeepStrictEqual(oldPoint, newPoint), 'Recorded point removed or changed in ' + filename + ' at ' + point.at);
    for (const [strike, events] of Object.entries(before || {})) {
      assert(isDeepStrictEqual(events, after?.[strike]), 'Recorded price-event evidence changed in ' + filename);
    }
  }
  for (const [key, value] of Object.entries(old)) {
    if (key === 'otherExpiries') {
      for (const [expiry, contract] of Object.entries(value)) {
        assert(updated.otherExpiries?.[expiry], 'Recorded expiry removed in ' + filename);
        preserveSession(contract, updated.otherExpiries[expiry], filename);
      }
    } else if (key !== 'points' && value !== null) {
      assert(isDeepStrictEqual(value, updated[key]), 'Recorded session metadata changed in ' + filename + ' (' + key + ')');
    }
  }
}

function mergePrices(history, delta) {
  assert(isObject(delta), 'Invalid historical prices object');
  for (const [symbol, dates] of Object.entries(delta)) {
    assert(symbols.has(symbol) && isObject(dates), 'Invalid historical prices symbol');
    const byDate = history[symbol] ||= {};
    for (const [date, row] of Object.entries(dates)) {
      assert(day(date) && isObject(row) && isObject(row.marks), 'Invalid historical prices date or marks');
      const existing = byDate[date] ||= {marks:{}};
      for (const [key, value] of Object.entries(row)) {
        if (key === 'marks') {
          for (const [clock, mark] of Object.entries(value)) {
            assert(/^([01]\d|2[0-3]):[0-5]\d$/.test(clock) && Array.isArray(mark) &&
              mark.length === 3 && mark.every(v => Number.isFinite(v) && v > 0), 'Invalid historical mark');
            assert(!Object.hasOwn(existing.marks, clock) || isDeepStrictEqual(existing.marks[clock], mark), 'Historical mark changed ' + date);
            existing.marks[clock] = mark;
          }
          continue;
        }
        const valid = ['indexClose','atmIv'].includes(key) ? Number.isFinite(value) && value > 0
          : key === 'expiry' ? day(value) && value >= date
          : key === 'minutes' ? Number.isSafeInteger(value) && value > 0
          : key === 'ivSource' && typeof value === 'string' && value.length > 0;
        assert(valid, 'Invalid historical prices field ' + key);
        assert(existing[key] == null || existing[key] === value, 'Historical prices changed ' + date + ' (' + key + ')');
        existing[key] = value;
      }
    }
  }
  return history;
}

// Only the archive writer records these receipts, after verifying the actual session bytes.
// Bind the source row and its derived contract list to the Git blob in this immutable tree.
function receiptSignature(blob, item, expiry, expiries) {
  return crypto.createHash('sha256').update(JSON.stringify([blob, item, expiry, expiries])).digest('hex');
}

function stage(archive, overlay, destination, revision, recordReceipts = false) {
  const manifest = read(path.join(archive, 'replay', 'manifest.json'));
  const hasOverlay = fs.existsSync(overlay);
  const delta = hasOverlay ? read(path.join(overlay, 'replay', 'manifest.json')) : {schema:1, sessions:[]};
  assert(manifest.schema === 1 && Array.isArray(manifest.sessions) && delta.schema === 1 && Array.isArray(delta.sessions), 'Invalid replay manifest');
  const git = (args, options = {}) => execFileSync('git', ['-C', overlay, ...args], {encoding:'utf8', ...options});
  const inGit = hasOverlay && fs.existsSync(path.join(overlay, '.git'));
  const receiptFile = path.join(overlay, 'replay', 'verified-index.json');
  const receipts = inGit && fs.existsSync(receiptFile) ? read(receiptFile) : {};
  const blobs = new Map();
  if (inGit) {
    const changes = git(['status', '--porcelain', '--', 'replay', 'historical-prices.json']);
    assert(!changes.trim(), 'Commit archived replay files and historical prices before referencing their revision');
    const head = git(['rev-parse', '--verify', 'HEAD']).trim();
    assert(revision === undefined || revision === head, 'Recorded-session revision differs from checkout');
    revision = head;
    for (const line of git(['ls-tree', '-r', '--full-tree', 'HEAD', '--', 'replay']).trimEnd().split('\n')) {
      const match = /^100644 blob ([a-f0-9]{40})\treplay\/(.+)$/.exec(line);
      if (match) blobs.set(match[2], match[1]);
    }
  }
  assert(!recordReceipts || inGit, 'Recording replay receipts requires a committed archive');
  if (hasOverlay && revision !== undefined) {
    assert(/^[a-f0-9]{40}$/.test(revision), 'Invalid recorded-session revision');
    manifest.archiveRevision = revision;
  }
  const baseline = new Set(manifest.sessions.map(item => item.file));
  const latest = new Map();
  for (const item of [...manifest.sessions, ...delta.sessions]) {
    checkIdentity(item);
    if ((latest.get(item.symbol) || '') < item.date) latest.set(item.symbol, item.date);
  }
  const local = item => baseline.has(item.file) || latest.get(item.symbol) === item.date;
  const verified = new Map();
  const fetchPaths = [];
  for (const item of delta.sessions) {
    if (!inGit) continue;
    const blob = blobs.get(item.file);
    assert(blob, 'Replay missing from archive revision: ' + item.file);
    const receipt = receipts[item.file];
    if (!local(item) && receipt && receipt.signature === receiptSignature(blob, item, receipt.expiry, receipt.expiries)) {
      verified.set(item.file, receipt);
    } else if (!fs.existsSync(path.join(overlay, 'replay', item.file))) {
      fetchPaths.push('/replay/' + item.file);
    }
  }
  // Non-cone sparse checkouts fetch only new, changed, or locally served payloads.
  if (fetchPaths.length) git(['sparse-checkout', 'add', '--stdin'], {input:fetchPaths.join('\n') + '\n'});
  const nextReceipts = {};
  const entries = new Map();
  let replayBytes = 0, originalBytes = 0, compressed = 0;
  fs.mkdirSync(path.dirname(destination), {recursive:true});
  const temp = fs.mkdtempSync(path.join(path.dirname(destination), '.backtest-stage-'));
  const output = path.join(temp, 'next');
  const backup = path.join(temp, 'previous');
  try {
    fs.mkdirSync(path.join(output, 'replay'), {recursive:true});
    for (const [directory, list] of [[archive, manifest], [overlay, delta]]) {
      const seen = new Set();
      for (const item of list.sessions) {
        assert(!seen.has(item.file), 'Duplicate replay manifest entry ' + item.file);
        seen.add(item.file);
        const fromOverlay = directory === overlay;
        const cached = fromOverlay && verified.get(item.file);
        let bytes, session, expiry, expiries;
        if (cached) {
          ({expiry, expiries} = cached);
        } else {
          ({bytes, session} = loadSession(directory, item));
          expiry = session.expiry;
          const contracts = [session, ...Object.values(session.otherExpiries || {})];
          expiries = contracts.filter(contract => contract.points.some(point =>
            point.chain.some(cell => cell[1] > 0 || cell[6] > 0))).map(contract => contract.expiry).sort();
        }
        if (fromOverlay && recordReceipts) {
          nextReceipts[item.file] = {expiry, expiries, signature:receiptSignature(blobs.get(item.file), item, expiry, expiries)};
        }
        const old = entries.get(item.file);
        const staged = path.join(output, 'replay', item.file);
        if (old) {
          if (old.sha256 !== item.sha256) preserveSession(read(staged), session, item.file);
          replayBytes -= fs.statSync(staged).size;
        }
        const published = {expiry, expiries};
        for (const key of ['symbol','date','file','sha256','points','first','last','source','capturePoints','candlePoints','lastSnapshot','coverage','coverageByExpiry']) {
          if (Object.hasOwn(item,key)) published[key] = item[key];
        }
        if (local(item)) {
          fs.writeFileSync(staged, bytes);
          replayBytes += bytes.length;
        } else {
          assert(manifest.archiveRevision, 'A checked-out data revision is required for older replay files');
          published.storage = item.releaseAsset === true ? 'release' : 'archive';
        }
        entries.set(item.file, published);
      }
    }
    // Apply overlays to the original JSON first. Only the new Pages tree gets
    // compressed copies. The public session digest always covers original bytes.
    originalBytes = replayBytes;
    for (const item of entries.values()) {
      if (item.storage) continue;
      const file = path.join(output, 'replay', item.file);
      if (fs.statSync(file).size < 64 * 1024) continue;
      const source = fs.readFileSync(file);
      const payload = gzipSync(source, {level: 6});
      if (payload.length >= source.length) continue;
      assert(gunzipSync(payload).equals(source), 'Replay compression changed ' + item.file);
      fs.writeFileSync(file + '.gz', payload);
      fs.unlinkSync(file);
      item.storage = 'gzip';
      replayBytes -= source.length - payload.length;
      compressed++;
    }
    manifest.pagesReplayBytes = replayBytes;
    manifest.sessions = [...entries.values()].sort((a, b) => a.date.localeCompare(b.date) || a.symbol.localeCompare(b.symbol));
    manifest.pricingReceipts = pricingReceipts(manifest.pricingReceipts);
    fs.writeFileSync(path.join(output, 'replay', 'manifest.json'), JSON.stringify(manifest));
    const prices = 'historical-prices.json';
    if (hasOverlay && fs.existsSync(path.join(overlay, prices))) {
      const merged = mergePrices(read(path.join(archive, prices)), read(path.join(overlay, prices)));
      fs.writeFileSync(path.join(output, prices), JSON.stringify(merged) + '\n');
    } else {
      fs.copyFileSync(path.join(archive, prices), path.join(output, prices));
    }
    for (const name of ['ledger.json', 'research-v1-replay.csv', 'backtest-replay.js']) {
      fs.copyFileSync(path.join(archive, name), path.join(output, name));
    }
    if (fs.existsSync(destination)) fs.renameSync(destination, backup);
    try {
      fs.renameSync(output, destination);
    } catch (error) {
      if (fs.existsSync(backup)) fs.renameSync(backup, destination);
      throw error;
    }
  } finally {
    // If recovery itself failed, retain the last good directory for the operator.
    if (!fs.existsSync(backup) || fs.existsSync(destination)) fs.rmSync(temp, {recursive:true, force:true});
  }
  if (recordReceipts) fs.writeFileSync(receiptFile, JSON.stringify(nextReceipts) + '\n');
  return {sessions:entries.size, bytes:replayBytes, overlaySessions:delta.sessions.length, originalBytes, compressed};
}

function stageProject(recordReceipts = false) {
  const result = stage(path.join(root, 'archive', 'backtest'), path.join(root, '.session-archive'), path.join(root, 'docs', 'backtest-data'), undefined, recordReceipts);
  const mib = result.bytes / (1024 * 1024);
  const report = 'Backtest replay: ' + result.sessions + ' sessions, ' + mib.toFixed(1) + ' MiB on Pages, ' +
    result.compressed + ' compressed, ' + (result.originalBytes / 2**20).toFixed(1) + ' MiB before compression, ' +
    result.overlaySessions + ' manifest entries from the persistent archive.';
  console.log(report);
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, report + '\n');
  if (mib > 256) console.warn('::warning::Replay data exceeds the 256 MiB review threshold.');
}
if (require.main === module) {
  if (process.argv.includes('--publish-assets')) {
    const archive = path.join(root,'archive/backtest');
    const rows = read(path.join(archive,'replay','manifest.json')).sessions;
    const baseline = new Map(rows.map(row=>[row.file,row]));
    const validate = (directory,row) => {
      const candidate = loadSession(directory,row);
      const old = baseline.get(row.file);
      if (old && old.sha256 !== row.sha256) preserveSession(loadSession(archive,old).session,candidate.session,row.file);
      return candidate;
    };
    assets.externalize(path.join(root,'.session-archive'),{validate,preserve:preserveSession,baseline});
  } else if (process.argv[2] === '--refresh-pricing') {
    refreshPricing(path.join(root, 'docs/backtest-data'), process.argv[3]);
  } else stageProject(process.argv.includes('--record-receipts'));
}
module.exports = {stage, stageProject, loadSession, preserveSession, refreshPricing};
