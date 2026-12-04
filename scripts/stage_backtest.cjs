// Stage the public archive alongside the static site. Keep archive/backtest as its source.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const root = path.join(__dirname, '..');
const archive = path.join(root, 'archive', 'backtest');
const destination = path.join(root, 'docs', 'backtest-data');
const manifest = JSON.parse(fs.readFileSync(path.join(archive, 'replay', 'manifest.json')));
let replayBytes = 0;
fs.mkdirSync(path.join(destination, 'replay'), {recursive:true});
for (const item of manifest.sessions) {
  if (item.file !== item.symbol + '-' + item.date + '.json' ||
      !/^(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)-\d{4}-\d{2}-\d{2}\.json$/.test(item.file)) {
    throw new Error('Unexpected replay filename: ' + item.file);
  }
  const bytes = fs.readFileSync(path.join(archive, 'replay', item.file));
  if (crypto.createHash('sha256').update(bytes).digest('hex') !== item.sha256) {
    throw new Error('Replay checksum mismatch for ' + item.file);
  }
  const session = JSON.parse(bytes);
  item.expiry = session.expiry;
  item.expiries = [session.expiry];
  for (const [expiry, alternate] of Object.entries(session.otherExpiries || {})) {
    if (alternate.symbol !== item.symbol || alternate.date !== item.date || alternate.expiry !== expiry ||
        expiry < item.date || item.expiries.includes(expiry) || !alternate.points?.length)
      throw new Error('Invalid alternate expiry in ' + item.file);
    item.expiries.push(expiry);
  }
  fs.writeFileSync(path.join(destination, 'replay', item.file), bytes);
  replayBytes += bytes.length;
}
for (const file of ['ledger.json', 'historical-prices.json', 'research-v1-replay.csv', 'backtest-replay.js']) {
  fs.copyFileSync(path.join(archive, file), path.join(destination, file));
}
fs.writeFileSync(path.join(destination, 'replay', 'manifest.json'), JSON.stringify(manifest));
// Early warning leaves market-data publication available while archive growth is reviewed.
const replayMiB = replayBytes / (1024 * 1024);
const sizeReport = 'Backtest replay: ' + manifest.sessions.length + ' session files, ' + replayMiB.toFixed(1) + ' MiB uncompressed.';
console.log(sizeReport);
if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, sizeReport + '\n');
if (replayMiB > 256) console.warn('::warning::Replay data exceeds the 256 MiB review threshold. Check growth and compression before adding a larger batch.');
