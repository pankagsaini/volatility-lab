// Stage the public archive alongside the static site. Keep archive/backtest as its source.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const root = path.join(__dirname, '..');
const archive = path.join(root, 'archive', 'backtest');
const destination = path.join(root, 'docs', 'backtest-data');
const manifest = JSON.parse(fs.readFileSync(path.join(archive, 'replay', 'manifest.json')));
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
  fs.writeFileSync(path.join(destination, 'replay', item.file), bytes);
}
for (const file of ['ledger.json', 'historical-prices.json', 'research-v1-replay.csv', 'backtest-replay.js', 'replay/manifest.json']) {
  fs.copyFileSync(path.join(archive, file), path.join(destination, file));
}
