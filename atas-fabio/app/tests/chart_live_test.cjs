// Browser test of the dashboard's chart on the real-time feed: node app/tests/chart_live_test.cjs
// Runs fabio-live on the fake Databento feed (made-up trades and book, not a market) and the local dashboard, then checks
// that the forming candle, the heatmap, the big-trade bubbles and the live footprint are drawn and keep updating.
// Needs Playwright + Chromium, dotnet (builds out/live first if missing), python3. No Claude usage.
const { chromium } = require('playwright');
const { spawn, execFileSync } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os');
const REPO = path.resolve(__dirname, '../..');
const SP = fs.mkdtempSync(path.join(os.tmpdir(), 'chart-'));
const BR = 18796, DESK = 18797;
let fails = 0;
const check = (ok, name) => { console.log((ok ? '  ok    ' : '  FAIL  ') + name); if (!ok) fails++; };
const sleep = ms => new Promise(r => setTimeout(r, ms));

(async () => {
  console.log('Chart on the live feed (fabio-live + fake feed + local dashboard)');
  const dll = path.join(REPO, 'out/live/fabio-live.dll');
  if (!fs.existsSync(dll)) execFileSync('dotnet', ['build', 'tools/LiveFeed/LiveFeed.csproj', '-c', 'Release', '-o', 'out/live', '--nologo', '-v', 'q'], { cwd: REPO, stdio: 'inherit' });
  const live = spawn('dotnet', [dll, '--port', String(BR), '--minutes', '1', '--rth', '00:00-23:59', '--tz', 'UTC', '--instrument', 'ES', '--cache-dir', SP,
    '--', 'python3', path.join(REPO, 'laya/tests/fake_databento_feed.py')], { cwd: REPO, stdio: ['ignore', fs.openSync(SP + '/live.log', 'w'), 'inherit'] });
  const desk = spawn('python3', [path.join(REPO, 'laya/desk_server.py'), '--port', String(DESK), '--bridge', 'http://localhost:' + BR], { cwd: REPO, stdio: ['ignore', fs.openSync(SP + '/desk.log', 'w'), 'inherit'] });
  const browser = await chromium.launch();
  try {
    await sleep(3000);
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    await page.goto(`http://localhost:${DESK}/`);
    const attr = k => page.getAttribute('#chart', 'data-' + k);
    let okLive = false;
    for (let i = 0; i < 60 && !okLive; i++) { await sleep(500); okLive = (await attr('forming')) === 'true' && +(await attr('heat')) > 3; }
    check(okLive, `forming candle and heatmap drawn on the chart (heat columns ${await attr('heat')})`);
    check(/live/.test(await page.textContent('#chartMeta')), 'chart says it is live');
    let bub = 0; for (let i = 0; i < 40 && !bub; i++) { await sleep(500); bub = +(await attr('bubbles')); }
    check(bub > 0, `big-trade bubbles drawn (${bub})`);
    const read = async () => page.evaluate(() => { const c = document.getElementById('chart'); return c.getContext('2d').getImageData(0, 0, c.width, 40).data.join(','); });
    const a = await read(); await sleep(1500); const b = await read();
    check(a !== b, 'the forming candle read-out changes in real time (4x a second)');
    await page.click('.ctools button[data-ly="fp"]'); await page.click('.ctools button[data-ly="fp"]'); await sleep(600);
    check(+(await attr('footprint')) >= 1, `footprint drawn when zoomed in (${await attr('footprint')} candles)`);
    await page.click('.ctools button[data-ly="heat"]'); await sleep(400);
    check((await attr('heat')) === '0', 'heatmap switches off');
    await page.click('.ctools button[data-ly="heat"]');
    await page.screenshot({ path: SP + '/chart_live.png' });
    check(errors.length === 0, `no script errors ${errors.join(' | ')}`);
  } finally {
    await browser.close(); live.kill('SIGTERM'); desk.kill('SIGTERM');
  }
  console.log(fails ? `${fails} FAILED (logs and screenshot: ${SP})` : `all passed (screenshot: ${SP}/chart_live.png)`);
  process.exit(fails ? 1 : 0);
})();
