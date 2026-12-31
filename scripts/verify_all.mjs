#!/usr/bin/env node
/**
 * Unified Quality, Isolation & Compliance Gate for Site A and Site B.
 * Zero external dependencies (Node.js stdlib only).
 * Usage: node scripts/verify_all.mjs
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const ROOT = path.resolve(path.dirname(__filename), '..');
const DIST_A = path.join(ROOT, 'dist-site-a');
const IB = path.join(ROOT, 'ib-site');

let passed = 0;
let failed = 0;

function check(cond, msg) {
  if (cond) {
    console.log('PASS:', msg);
    passed++;
  } else {
    console.error('FAIL:', msg);
    failed++;
  }
}

function readUtf8(p) {
  return fs.readFileSync(p, 'utf8');
}

function extractInlineScripts(html) {
  const out = [];
  const re = /<script(?![^>]*\bsrc=)(?![^>]*application\/ld\+json)[^>]*>([\s\S]*?)<\/script>/gi;
  let m;
  while ((m = re.exec(html)) !== null) out.push(m[1]);
  return out;
}

function checkJsSyntax(filePath, label) {
  const html = readUtf8(filePath);
  const scripts = extractInlineScripts(html);
  check(scripts.length >= 1, `${label}: has inline JS (${scripts.length})`);
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'verify-all-'));
  try {
    scripts.forEach((code, idx) => {
      const tmp = path.join(tmpDir, `s${idx}.js`);
      fs.writeFileSync(tmp, code, 'utf8');
      try {
        execFileSync(process.execPath, ['--check', tmp], { stdio: 'pipe' });
        check(true, `${label}: script #${idx + 1} node --check OK`);
      } catch (e) {
        check(false, `${label}: script #${idx + 1} node --check FAILED: ${e.stderr?.toString() || e.message}`);
      }
    });
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

function listFiles(dir, base = dir) {
  const out = [];
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) out.push(...listFiles(p, base));
    else out.push(path.relative(base, p).replace(/\\/g, '/'));
  }
  return out.sort();
}

// 1. Site A checks
const aIndex = readUtf8(path.join(ROOT, 'index.html'));
const aStocks = readUtf8(path.join(ROOT, 'stocks.html'));
const aRobots = readUtf8(path.join(ROOT, 'robots.txt'));
const aSitemap = readUtf8(path.join(ROOT, 'sitemap.xml'));

checkJsSyntax(path.join(ROOT, 'index.html'), 'Site A index.html');
checkJsSyntax(path.join(ROOT, 'stocks.html'), 'Site A stocks.html');

{
  const script = extractInlineScripts(aIndex)[0];
  const fnMatch = script.match(/const clamp = [\s\S]*?function computeStressIndex\([\s\S]*?\n\}/);
  check(Boolean(fnMatch), 'Site A index.html exports computeStressIndex helper');
  if (fnMatch) {
    const ctx = vm.createContext({});
    vm.runInContext(fnMatch[0], ctx);
    const calm = vm.runInContext('computeStressIndex({ spread5d: -2, sofrMinusTop: -15, rrp: 300, repo: 0 })', ctx);
    const sqz = vm.runInContext('computeStressIndex({ spread5d: 12, sofrMinusTop: 8, rrp: 0, repo: 60 })', ctx);
    check(calm.score === 0 && calm.zone === 'CALM', `computeStressIndex calm=${calm.score}/${calm.zone}`);
    check(sqz.score === 100 && sqz.zone === 'SQUEEZE', `computeStressIndex squeeze=${sqz.score}/${sqz.zone}`);
  }
}

const aForbidden = [
  /exness/i, /toolkit\.html/i, /gold-risk-desk/i, /usno0xr8to/i,
  /quote\.cnbc\.com/i, /ts-api\.cnbc\.com/i, /mgd\.src/i,
  /开户/, /(?<!无)返佣/, /喊单/, /带单/, /\bVIP\b/i
];
for (const [label, txt] of [
  ['index.html', aIndex],
  ['stocks.html', aStocks],
  ['robots.txt', aRobots],
  ['sitemap.xml', aSitemap],
]) {
  aForbidden.forEach(re => check(!re.test(txt), `Site A ${label} free of ${re}`));
  check(txt.includes('macro-public-data.gh0574.workers.dev'), `Site A ${label} uses macro-public-data.gh0574.workers.dev`);
}
check(!/exportCSV/i.test(aStocks), 'Site A stocks.html has no exportCSV');
check(aRobots.includes('Disallow: /ib-site/') && aRobots.includes('Disallow: /ops/'), 'Site A robots.txt disallows /ib-site/ and /ops/');

[
  'Content from the New York Fed subject to the Terms of Use at',
  'home.treasury.gov',
  'embed-widget-ticker-tape.js',
  'shfe.com.cn',
  'ibjarates.com',
  'gh0574@hotmail.com',
  'https://t.me/+6AUR9oTmxvc3YmMx',
  'id="regionalCard"',
  'id="etfCard"',
  'id="subModal"',
].forEach(tok => check(aIndex.includes(tok), `Site A index.html contains ${tok}`));

['shfe.com.cn', 'gh0574@hotmail.com', 'https://t.me/+6AUR9oTmxvc3YmMx', 'id="subModal"'].forEach(tok => {
  check(aStocks.includes(tok), `Site A stocks.html contains ${tok}`);
});

if (fs.existsSync(DIST_A)) {
  const expectedDist = [
    'data/metal-stocks.js', 'data/metal-stocks.json',
    'data/treasury-yields.js', 'data/treasury-yields.json',
    'index.html', 'robots.txt', 'sitemap.xml', 'stocks.html',
  ];
  const actualDist = listFiles(DIST_A);
  check(
    JSON.stringify(actualDist) === JSON.stringify(expectedDist),
    `dist-site-a exact 8 files match (${actualDist.length}): ${actualDist.join(', ')}`
  );
} else {
  console.log('SKIP: dist-site-a/ not present yet');
}

// 2. Data & collector integrity
const trRaw = readUtf8(path.join(ROOT, 'data', 'treasury-yields.json'));
check(!/\bNaN\b/.test(trRaw), 'treasury-yields.json has no NaN');
const trObj = JSON.parse(trRaw);
check(Array.isArray(trObj.history) && trObj.history.length >= 400, `treasury-yields.json rows=${trObj.history?.length} (>=400)`);
check(readUtf8(path.join(ROOT, 'data', 'treasury-yields.js')).startsWith('window.__TREASURY_YIELDS__ = '), 'treasury-yields.js wrapper valid');

const msRaw = readUtf8(path.join(ROOT, 'data', 'metal-stocks.json'));
check(!/\bNaN\b/.test(msRaw), 'metal-stocks.json has no NaN');
const msObj = JSON.parse(msRaw);
['comex_gold', 'comex_silver', 'lbma', 'shfe_gold', 'shfe_silver'].forEach(k => {
  check(Boolean(msObj.exchanges?.[k]?.latest), `metal-stocks.json exchanges.${k}.latest present`);
});
['ny', 'london', 'china', 'india'].forEach(k => {
  check(Boolean(msObj.market_premiums?.regions?.[k]?.gold?.usd_oz > 0), `metal-stocks.json market_premiums.regions.${k} present`);
});
['gld', 'gldm', 'iau', 'slv'].forEach(k => {
  check(Boolean(msObj.etfs?.[k]?.latest), `metal-stocks.json etfs.${k}.latest present`);
});
const cbCountries = msObj.central_banks?.countries || [];
check(cbCountries.length === 15 && cbCountries.some(c => c.iso === 'IN'), `metal-stocks.json central_banks count=${cbCountries.length} incl. IN`);
check(readUtf8(path.join(ROOT, 'data', 'metal-stocks.js')).startsWith('window.__METAL_STOCKS__ = '), 'metal-stocks.js wrapper valid');

const collectorPy = readUtf8(path.join(ROOT, 'scripts', 'update_metal_stocks.py'));
check(!/cnbc\.com/i.test(collectorPy), 'scripts/update_metal_stocks.py free of cnbc.com');

// 3. Site B checks (skipped in Site A-only repo where ib-site/ is excluded)
if (fs.existsSync(IB)) {
const bIndex = readUtf8(path.join(IB, 'index.html'));
const bZh = readUtf8(path.join(IB, 'zh', 'index.html'));
const bEn = readUtf8(path.join(IB, 'en', 'index.html'));
const bRobots = readUtf8(path.join(IB, 'robots.txt'));
const bSitemap = readUtf8(path.join(IB, 'sitemap.xml'));

checkJsSyntax(path.join(IB, 'index.html'), 'Site B index.html');

// Value-First DOM order
const pos = id => bIndex.indexOf(`id="${id}"`);
const order = ['calc', 'accounts', 'rebate', 'features', 'guide', 'faq'];
for (let i = 0; i < order.length - 1; i++) {
  check(pos(order[i]) > 0 && pos(order[i]) < pos(order[i + 1]), `Site B DOM order: #${order[i]} < #${order[i + 1]}`);
}
check(pos('bannerGoldLink') > pos('features') && pos('bannerGoldLink') < pos('guide'), 'Site B #bannerGoldLink inside #features');

// All JS-referenced IDs exist
const bScript = extractInlineScripts(bIndex)[0];
const idRefs = [...new Set([...bScript.matchAll(/\$\('([a-zA-Z0-9_]+)'\)/g)].map(m => m[1]))];
const missingIds = idRefs.filter(id => !bIndex.includes(`id="${id}"`));
check(missingIds.length === 0, `Site B all ${idRefs.length} JS-referenced IDs exist`);

// I18N parity & JSON-LD
const i18nObj = vm.runInNewContext(`(${bScript.match(/const I18N = (\{[\s\S]*?\n\});/)[1]})`);
const zhK = Object.keys(i18nObj.zh).sort();
const enK = Object.keys(i18nObj.en).sort();
check(zhK.length === enK.length && zhK.every((k, i) => k === enK[i]), `Site B I18N parity (${zhK.length}/${enK.length})`);

const ld = JSON.parse(bIndex.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/)[1]);
const faq = (ld['@graph'] || []).find(x => x['@type'] === 'FAQPage');
check(Boolean(faq && faq.mainEntity.length === 6), `Site B JSON-LD has 6 FAQs`);

// Assets & TG Mini App integration
[
  'ib-qr.png', 'ib-logo-dark.svg', 'ib-logo-white.svg',
  'banner-gold-zh.jpg', 'banner-gold-en.jpg', 'banner-withdraw-zh.jpg', 'banner-withdraw-en.jpg'
].forEach(a => {
  check(fs.existsSync(path.join(IB, 'assets', a)), `Site B asset exists: assets/${a}`);
  check(bIndex.includes(`./assets/${a}`), `Site B index.html references ./assets/${a}`);
});
['telegram-web-app.js', 'TG_APP.openLink', 'html[data-theme="dark"] .ib-logo-crop img.ib-logo-dark{display:block}', 'https://t.me/+6AUR9oTmxvc3YmMx', 'https://x.com/haogao890128', 'gh0574@hotmail.com'].forEach(tok => {
  check(bIndex.includes(tok), `Site B index.html contains ${tok}`);
});

const bForbidden = [/macro-public-data/i, /stocks\.html/i, /quote\.cnbc\.com/i, /ts-api\.cnbc\.com/i, /SOFR/i, /EFFR/i];
const exnessBanned = [
  /\b(CySEC|FCA|FSA|FSCA|FMA|FSC)\b/i,
  /无限杠杆|unlimited leverage/i,
  /最佳点差|best spread/i,
  /入金奖励|deposit bonus/i,
  /\b(Alipay|Skrill)\b/i,
  /变更合作伙伴|Change Partner/i,
  /(?<!非\s*|不代表\s*)Exness\s*官方/i,
];
for (const [label, txt] of [
  ['ib-site/index.html', bIndex],
  ['ib-site/zh/index.html', bZh],
  ['ib-site/en/index.html', bEn],
  ['ib-site/robots.txt', bRobots],
  ['ib-site/sitemap.xml', bSitemap],
]) {
  bForbidden.forEach(re => check(!re.test(txt), `Site B ${label} free of ${re}`));
  check(txt.includes('gold-risk-desk.gh0574.workers.dev'), `Site B ${label} uses gold-risk-desk.gh0574.workers.dev`);
}
for (const [label, txt] of [
  ['ib-site/index.html', bIndex],
  ['ib-site/zh/index.html', bZh],
  ['ib-site/en/index.html', bEn],
]) {
  exnessBanned.forEach(re => check(!re.test(txt), `Site B ${label} compliant (no ${re})`));
  check(txt.includes('本渠道并非 Exness 所有或由 Exness 运营') || txt.includes('This channel is not owned or operated by Exness'), `Site B ${label} has verbatim ownership disclaimer`);
  check(txt.includes('Trading is risky. T&amp;Cs apply. exness.com') || txt.includes('Trading is risky. T&Cs apply. exness.com'), `Site B ${label} has risk notice`);
}
} else {
  console.log('SKIP: ib-site/ not present (Site A-only repo)');
}

// 4. Secret leak guard (no hardcoded Telegram Bot Token)
const tokenRe = /\b\d{8,12}:AA[A-Za-z0-9_-]{20,}\b/;
const scanTargets = [
  path.join(ROOT, 'index.html'),
  path.join(ROOT, 'stocks.html'),
  ...listFiles(path.join(ROOT, 'scripts')).map(f => path.join(ROOT, 'scripts', f)),
  ...(fs.existsSync(IB) ? listFiles(IB).filter(f => /\.(html|js|mjs|txt|xml)$/i.test(f)).map(f => path.join(IB, f)) : []),
  ...listFiles(path.join(ROOT, '.github')).map(f => path.join(ROOT, '.github', f)),
];
let leaked = 0;
for (const fp of scanTargets) {
  const txt = readUtf8(fp);
  if (tokenRe.test(txt)) {
    console.error('FAIL: Potential hardcoded Telegram Bot Token in', path.relative(ROOT, fp));
    leaked++;
    failed++;
  }
}
check(leaked === 0, `Secret leak guard: scanned ${scanTargets.length} files, 0 hardcoded Bot Tokens`);

console.log(`\nSummary: ${passed} passed, ${failed} failed`);
process.exit(failed === 0 ? 0 : 1);
