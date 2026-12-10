// Real-time path, measured: node app/tests/latency_test.cjs
// fabio-live on the fake Databento feed (1-minute candles, made-up trades, not a market) + the local dashboard server +
// Chromium. Samples the chart every 10 ms and reports:
//   - snapshots a second: how often the chart gets a new /live snapshot (fabio-live builds one every 100 ms)
//   - snapshot age on screen: from fabio-live building the snapshot to the chart drawing it (same computer, same clock)
//   - candle close: from the forming candle moving to the next minute to the closed candle's card on the chart
// Trade to screen = the feed's lag (shown on the dashboard) + up to 100 ms to the next snapshot + the age on screen.
// Needs Playwright + Chromium, dotnet, python3. No Claude usage. Takes about 1-2 minutes (waits for a candle to close).
const { chromium } = require('playwright');
const { spawn, execFileSync } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os');
const REPO = path.resolve(__dirname, '../..');
const SP = fs.mkdtempSync(path.join(os.tmpdir(), 'latency-'));
const BR = 18981, DESK = 18982;
let fails = 0;
const check = (ok, name) => { console.log((ok ? '  ok    ' : '  FAIL  ') + name); if (!ok) fails++; };
const sleep = ms => new Promise(r => setTimeout(r, ms));
const pct = (a, p) => { const s = a.slice().sort((x, y) => x - y); return s.length ? s[Math.min(s.length - 1, Math.floor(p * s.length))] : NaN; };

(async () => {
  console.log('Real-time path: trade -> fabio-live -> dashboard -> chart');
  const dll = path.join(REPO, 'out/live/fabio-live.dll');
  execFileSync('dotnet', ['build', 'tools/LiveFeed/LiveFeed.csproj', '-c', 'Release', '-o', 'out/live', '--nologo', '-v', 'q'], { cwd: REPO, stdio: 'ignore' });
  const live = spawn('dotnet', [dll, '--port', String(BR), '--minutes', '1', '--rth', '00:00-23:59', '--tz', 'UTC', '--instrument', 'ES', '--cache-dir', SP,
    '--', 'python3', path.join(REPO, 'laya/tests/fake_databento_feed.py')], { cwd: REPO, stdio: ['ignore', fs.openSync(SP + '/live.log', 'w'), 'inherit'] });
  const desk = spawn('python3', [path.join(REPO, 'laya/desk_server.py'), '--port', String(DESK), '--bridge', 'http://localhost:' + BR], { cwd: REPO, stdio: ['ignore', fs.openSync(SP + '/desk.log', 'w'), 'inherit'] });
  const browser = await chromium.launch();
  try {
    await sleep(3000);
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    await page.goto(`http://localhost:${DESK}/`);
    let ready = false;
    for (let i = 0; i < 80 && !ready; i++) { await sleep(500); ready = (await page.getAttribute('#chart', 'data-forming')) === 'true'; }
    check(ready, 'the forming candle is on the chart');
    await page.evaluate(() => {
      const cv = document.getElementById('chart'); window.__lat = [];
      setInterval(() => window.__lat.push([Date.now(), +cv.dataset.liveT || 0, +cv.dataset.drawnAt || 0, +cv.dataset.candles || 0, cv.dataset.lastTime || '', +cv.dataset.drawMs || 0]), 10);
    });
    // 1. snapshots and their age on screen, over 6 s
    await sleep(6000);
    let S = await page.evaluate(() => window.__lat.slice());
    const t0 = S[0][0], t1 = S[S.length - 1][0], snaps = new Set(S.map(x => x[1]).filter(Boolean)).size;
    const ages = [], seen = new Set(), draws = [];
    S.forEach(x => { if (x[1] && !seen.has(x[1])) { seen.add(x[1]); ages.push(x[2] - x[1]); draws.push(x[5]); } });
    const rate = snaps / ((t1 - t0) / 1000);
    console.log(`        ${snaps} snapshots in ${((t1 - t0) / 1000).toFixed(1)} s = ${rate.toFixed(1)}/s; age on screen median ${pct(ages, 0.5)} ms, p95 ${pct(ages, 0.95)} ms, max ${Math.max(...ages)} ms; one frame ${pct(draws, 0.5)} ms (p95 ${pct(draws, 0.95)})`);
    check(rate >= 7, `the chart gets a new snapshot at least 7 times a second (${rate.toFixed(1)})`);
    check(pct(ages, 0.95) <= 120, `95 % of snapshots are on screen within 120 ms of being built (p95 ${pct(ages, 0.95)} ms)`);
    // 2. a candle close: forming candle moves on -> the closed card is on the chart
    const lastT = S[S.length - 1][4];
    let closed = null;
    for (let i = 0; i < 150 && !closed; i++) {
      await sleep(500);
      S = await page.evaluate(() => window.__lat.slice(-6000));
      const k = S.findIndex(x => x[4] && x[4] > lastT);
      if (k > 0) {
        const n0 = S[k - 1][3], j = S.findIndex((x, q) => q >= k && x[3] >= n0 + 1);
        if (j >= 0) closed = { gap: S[j][0] - S[k][0], at: S[k][4] };
      }
    }
    check(!!closed, 'a candle closed during the test');
    if (closed) {
      console.log(`        candle ${closed.at.slice(11, 16)} started; the closed candle before it was on the chart ${closed.gap} ms later`);
      check(closed.gap <= 400, `the closed candle's card replaces the forming one within 400 ms (${closed.gap} ms)`);
    }
    check(errors.length === 0, `no script errors ${errors.join(' | ')}`);
  } catch (e) { console.log('  FAIL  ' + (e && e.stack || e)); fails++; }
  finally { await browser.close(); live.kill('SIGTERM'); desk.kill('SIGTERM'); }
  console.log(fails ? `${fails} FAILED (logs: ${SP})` : 'ALL LATENCY CHECKS PASSED');
  process.exit(fails ? 1 : 0);
})();
