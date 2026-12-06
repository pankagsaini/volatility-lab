// npm run assets rebuilds the checked-in distribution. Pages only needs --seal
// after replacing the two embedded market series, so that path uses Node alone.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const root = path.resolve(__dirname, '..');
const docs = path.join(root, 'docs');
const index = path.join(docs, 'index.html');
const mode = process.argv[2];
if (![undefined, '--seal', '--check'].includes(mode)) throw Error('Expected --seal or --check');
const lf = s => s.replace(/\r\n?/g, '\n');
const html = fs.readFileSync(index, 'utf8');
const programs = Array.from(html.matchAll(/<script>([\s\S]*?)<\/script>/g));
if (programs.length !== 1) throw Error('Expected a single inline dashboard program');
const hash = crypto.createHash('sha256').update(lf(programs[0][1])).digest('base64');
const policy = /(<meta http-equiv="Content-Security-Policy" content="[^"]*script-src 'self' 'sha256-)[^']+'/;
if (!policy.test(html)) throw Error('Missing dashboard script policy');
const sealed = html.replace(policy, (_, prefix) => prefix + hash + "'");
if (sealed !== html) {
  if (mode === '--check') throw Error('Stale script policy. Run npm run assets');
  fs.writeFileSync(index, sealed);
}
if (mode === '--seal') process.exit(0);

const vendor = path.join(docs, 'vendor');
const read = name => fs.readFileSync(path.join(root, 'node_modules', name));
function output(name, data) {
  const dest = path.join(vendor, name);
  if (mode === '--check') {
    const expected = typeof data === 'string' ? Buffer.from(lf(data)) : data;
    const current = typeof data === 'string' ? Buffer.from(lf(fs.readFileSync(dest, 'utf8'))) : fs.readFileSync(dest);
    if (!current.equals(expected)) throw Error('Stale vendor/' + name + '. Run npm run assets');
  } else {
    fs.mkdirSync(vendor, {recursive:true});
    fs.writeFileSync(dest, data);
  }
}
async function build() {
  const fonts = [['jetbrains-mono', 'JetBrains Mono', 100], ['plus-jakarta-sans', 'Plus Jakarta Sans', 200]];
  const licenses = ['chart.js/LICENSE.md','@kurkle/color/LICENSE.md','tailwindcss/LICENSE','fflate/LICENSE'];
  let css = '';
  for (const [id, family, weight] of fonts) {
    const dir = '@fontsource-variable/' + id;
    licenses.push(dir + '/LICENSE');
    output(id + '.woff2', read(dir + '/files/' + id + '-latin-wght-normal.woff2'));
    css += `@font-face{font-family:'${family}';font-style:normal;font-weight:${weight} 800;font-display:swap;src:url('./${id}.woff2') format('woff2')}\n`;
  }
  output('licenses.txt', licenses.map(file => file + '\n' + lf(read(file).toString())).join('\n\n'));
  output('fflate.js', lf(read('fflate/umd/index.js').toString()));
  output('chart.umd.js', lf(read('chart.js/dist/chart.umd.js').toString()).replace(/^\/\/# sourceMappingURL=.*$/m, '').trimEnd() + '\n');
  // Live values must never influence which utility classes get generated.
  const template = lf(sealed).replace(/<script type="application\/json"[^>]*>[\s\S]*?<\/script>/g, '')
    .replace(/^[ \t]*var (?:REAL_HISTORICAL_1Y|marketCatalog) = .*$/gm, '');
  const content = [{raw:template, extension:'html'}];
  const scripts = path.join(docs, 'scripts');
  for (const file of fs.readdirSync(scripts).filter(f => f.endsWith('.js')).sort()) {
    content.push({raw:lf(fs.readFileSync(path.join(scripts,file),'utf8')), extension:'js'});
  }
  const result = await require('postcss')([require('tailwindcss')({content})]).process(
    '@tailwind base;\n@tailwind components;\n@tailwind utilities;\n', {from:undefined});
  output('dashboard.css', css + lf(result.css));
}
build().catch(error => {console.error(error); process.exitCode = 1;});
