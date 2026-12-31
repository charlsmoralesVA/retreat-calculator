// The dashboard on an NQ-sized live feed: node app/tests/desk_nq_test.cjs   (about 3 minutes; needs Playwright + Chromium,
// dotnet, python3; no Claude usage)
// laya/tests/nq_sim.py (a simulated tape at NQ's real scale, not market data) -> fabio-live -> dashboard server -> Chromium.
//  1. the page's own footprint arithmetic (grouping by 3 ticks, imbalances, stacks) = the engine's on every candle
//  2. on a frozen snapshot of the engine, every number of the new panels = the engine's data, recomputed here
//  3. on the running feed: scrolling, zooming, a view that stays put while candles close, back to now
//  4. the feed freezes, dies and comes back: old prices are called old, and nothing is lost or doubled afterwards
const { chromium } = require('playwright');
const { spawn, execFileSync } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os');
const REPO = path.resolve(__dirname, '../..');
const SP = fs.mkdtempSync(path.join(os.tmpdir(), 'desknq-'));
const BR = 18961, DESK = 18962;
let fails = 0;
const check = (ok, name) => { console.log((ok ? '  ok    ' : '  FAIL  ') + name); if (!ok) fails++; return ok; };
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (f, ms, step = 200) => { const t0 = Date.now(); while (Date.now() - t0 < ms) { try { if (await f()) return true; } catch (e) {} await sleep(step); } return false; };
const api = async p => (await fetch(`http://localhost:${BR}${p}`)).json();
const num = s => Number(String(s).replace(/[^0-9.+\-−]/g, '').replace('−', '-'));
const near = (a, b) => Math.abs(a - b) < 1e-6;

// a time zone in which it is now 11 o'clock: the simulated session is always well under way
const H = new Date().getUTCHours(), OFF = H - 11, TZN = OFF > 0 ? 'Etc/GMT+' + OFF : OFF < 0 ? 'Etc/GMT' + OFF : 'Etc/GMT';
const local = new Date(Date.now() - OFF * 3600e3), DAY = local.toISOString().slice(0, 10), OPEN = new Date(Date.parse(DAY + 'T09:30:00Z') + OFF * 3600e3).toISOString().slice(0, 19);

function startLive(dll, price) {
  return spawn('dotnet', [dll, '--port', String(BR), '--instrument', 'NQ', '--minutes', '1', '--tz', TZN, '--history', SP + '/hist.bars.gz', '--cache-dir', SP + '/live', '--source', 'NQ simulator',
    '--', 'python3', path.join(REPO, 'laya/tests/nq_sim.py'), '--feed', '--open-utc', OPEN, '--price', String(price)], { cwd: REPO, stdio: ['ignore', fs.openSync(SP + '/live.log', 'a'), 'inherit'] });
}

(async () => {
  console.log(`Dashboard on an NQ-sized feed (${TZN}, session of ${DAY})`);
  const dll = path.join(REPO, 'out/live/fabio-live.dll');
  execFileSync('dotnet', ['build', 'tools/LiveFeed/LiveFeed.csproj', '-c', 'Release', '-o', 'out/live', '--nologo', '-v', 'q'], { cwd: REPO, stdio: 'ignore' });
  const h = JSON.parse(execFileSync('python3', ['laya/tests/nq_sim.py', '--history', SP + '/hist.bars.gz', '--sessions', '3', '--minutes', '1', '--tz', TZN, '--until', DAY + 'T09:30'], { cwd: REPO, encoding: 'utf8' }));
  let live = startLive(dll, h.last_price);
  const desk = spawn('python3', [path.join(REPO, 'laya/desk_server.py'), '--port', String(DESK), '--bridge', 'http://localhost:' + BR], { cwd: REPO, stdio: ['ignore', fs.openSync(SP + '/desk.log', 'w'), fs.openSync(SP + '/desk.err', 'w')] });
  const browser = await chromium.launch();
  try {
    check(await until(async () => ((await api('/state')).feed || {}).live, 90000), 'the engine is live on the simulated NQ tape');
    await until(async () => (await api('/live?after=0')).heat.length > 12, 40000);

    // ------------------------------------------------------------ 1. the page's footprint arithmetic = the engine's
    console.log('The page\'s own arithmetic');
    const F = new Function(fs.readFileSync(path.join(REPO, 'app/src/50-chart.js'), 'utf8') + '\nreturn { groupRows, imbalances, labelCovered };')();
    const cards = (await api('/candles?after=-1&limit=300')).candles, raw = {};
    for (const line of fs.readFileSync(SP + '/live/NQ.live.bars', 'utf8').split('\n')) {
      if (!line.startsWith('B,')) continue;
      const [main, first, cells] = line.split('|'), t = main.split(',')[1];
      raw[t] = cells.split(',').map((c, i) => c ? [+first + i * 0.25, +c.split(':')[0], +c.split(':')[1]] : null).filter(Boolean);
    }
    let n = 0, stacks = 0, bad = '';
    for (const c of cards) {
      const L = c.footprint_ladder, rows = raw[c.time.slice(0, 19)]; if (!L || !rows) continue;
      const g = F.groupRows(rows, 0.25, L.ticks_per_row), im = F.imbalances(g, 0.25, L.ticks_per_row, L.imbalance_ratio); n++; stacks += L.stacked_buy_imbalances.length + L.stacked_sell_imbalances.length;
      const same = JSON.stringify(g.map(r => r.slice(0, 4))) === JSON.stringify(L.rows_high_to_low) && [[im.bi, L.buy_imbalances], [im.si, L.sell_imbalances], [im.sbi, L.stacked_buy_imbalances], [im.ssi, L.stacked_sell_imbalances]]
        .every(([a, b]) => JSON.stringify([...a].map(String).sort()) === JSON.stringify([...b].map(String).sort()));
      if (!same && !bad) bad = c.time;
    }
    check(n > 20 && !bad && stacks > 0, `footprint rows, imbalances and stacks: the page computes exactly what the engine does (${n} candles, ${stacks} stacks${bad ? '; first difference ' + bad : ''})`);

    const two = [[100, 100, 15, 'A', '200'], [91, 100, 14, 'B', '127']], apart = [[100, 100, 15, 'A', '200'], [70, 100, 14, 'B', '127']], above = [[100, 100, 15, 'A', '200'], [100, 118, 10, 'B', '61']];
    check(F.labelCovered(two, 0) && !F.labelCovered(two, 1) && !F.labelCovered(apart, 0) && !F.labelCovered(above, 0), 'bubbles: a size that a neighbour covers is not drawn ("127" over "200" once read as "1270"), every other one is');

    const js = fs.readFileSync(path.join(REPO, 'app/src/40-live.js'), 'utf8'), from = js.indexOf('  function usualCandle'), two2 = (n, d = 2) => n.toFixed(d);
    const B = new Function('signed', 'fmt', js.slice(from, js.indexOf('  // ----', from)) + '\nreturn { usualCandle, battleRead };')((n, d) => (n > 0 ? '+' : '') + two2(n, d), two2);
    const bar = (d, m) => ({ d, o: 100, c: 100 + m }), u = B.usualCandle([bar(900, 50), ...Array(10).fill(bar(-200, -6)), bar(null, 40), ...Array(10).fill(bar(400, 10))]), say = (d, up) => B.battleRead(d, up, u);
    check(u.delta === 300 && u.move === 8 && B.usualCandle([bar(9, 1), bar(9, 1), bar(9, 1), bar(9, 1), bar(null, 1)]) === null, 'battle sentence: a usual candle = the last 20 closed ones with order flow, as in the engine');
    check(/^Even so far/.test(say(-2, -0.25)) && /^Even/.test(say(0, 0)) && /^Buyers push \(1\.3×.*goes their way: \+10\.25 .*Effort with result/.test(say(400, 10.25)) && /^Sellers push .*little for it: -0\.25 .*little result/.test(say(-400, -0.25))
      && /^Sellers push .*does not follow: \+1\.50 .*without result/.test(say(-400, 1.5)) && /without result/.test(say(400, 0)) && /^Buyers ahead so far, \+1\.00 points from the open\.$/.test(B.battleRead(5, 1, null)),
      '  two contracts either way is "even", a big push that moves price one tick is "little result", no average yet gives no verdict');

    // ------------------------------------------------------------ 2. a frozen snapshot: every number on the page
    console.log('Every number of the new panels, on a frozen snapshot of the engine');
    const snap = {}; for (const p of ['/live?after=0', '/state', '/candles?after=-1&limit=300', '/setups?status=all&limit=12', '/plan']) snap[p.split('?')[0]] = await api(p);
    const L = snap['/live'], st = snap['/state'], closed = snap['/candles'].candles;
    const ctx = await browser.newContext({ viewport: { width: 1680, height: 1000 } }), page = await ctx.newPage(), errors = [], outside = [];
    page.on('pageerror', e => errors.push(e.message)); page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('request', r => { const u = r.url(); if (!u.startsWith(`http://localhost:${DESK}/`) && !u.startsWith('data:') && !u.startsWith('blob:')) outside.push(u); });
    let nth = 0;
    await page.route('**/api/**', async route => {
      const p = new URL(route.request().url()).pathname.replace('/api', ''); if (!snap[p]) return route.continue();
      let body = snap[p]; if (p === '/live') { await sleep(80); body = { ...body, v: L.v + nth, heat: nth ? [] : L.heat, big_trades: nth ? [] : L.big_trades }; nth++; }
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) }).catch(() => {});
    });
    const res = await page.goto(`http://localhost:${DESK}/`), hd = res.headers(), txt = async s => ((await page.textContent(s)) || '').trim();
    check(/default-src 'self'|default-src 'none'/.test(hd['content-security-policy'] || '') && hd['x-content-type-options'] === 'nosniff' && hd['referrer-policy'] === 'no-referrer' && await page.evaluate(() => document.compatMode) === 'CSS1Compat',
          'the page is served in standards mode, with a policy that lets it talk to this computer only');
    await until(async () => (await page.getAttribute('#chart', 'data-forming')) === 'true' && +(await page.getAttribute('#chart', 'data-candles')) >= closed.length, 20000); await sleep(600);

    const f = L.forming, sold = f.rows.reduce((a, r) => a + r[1], 0), bought = f.rows.reduce((a, r) => a + r[2], 0);
    check(near(num(await txt('#sLast')), L.last) && near(num((await txt('#sVwap')).split(' ')[0]), +L.market_map.vwap.vwap.toFixed(2)) && num(await txt('#sCvd')) === L.market_map.session_cumulative_delta,
          `price bar: last ${await txt('#sLast')}, VWAP ${await txt('#sVwap')}, session delta ${await txt('#sCvd')}`);
    check(num(await txt('#btSell')) === sold && num(await txt('#btBuy')) === bought && num(await txt('#btDelta')) === f.delta && f.delta === bought - sold && num(await txt('#btVol')) === f.volume,
          `battle of orders: ${await txt('#btSell')} / ${await txt('#btBuy')}, delta ${await txt('#btDelta')} = the forming candle's footprint`);
    check(num(await txt('#btPos')) === (f.high > f.low ? Math.round((f.close - f.low) / (f.high - f.low) * 100) : 0) && near(num(await txt('#btRange')), f.high - f.low) && (await txt('#btBig')) === `${f.big_buys} ↑  ${f.big_sells} ↓`,
          `  close in range ${await txt('#btPos')}, range ${await txt('#btRange')}, big trades ${await txt('#btBig')}`);
    const flow = closed.filter(c => c.bar.delta != null).slice(-20), avg = k => flow.reduce((a, c) => a + Math.abs(k(c.bar)), 0) / flow.length;
    const effort = Math.abs(f.delta) / avg(b => b.delta), result = Math.sign(f.delta) * (f.close - f.open) / avg(b => b.close - b.open);
    check((effort < 0.25 ? /^Even so far/ : result <= 0 ? /Effort without result/ : result < effort / 2 ? /Effort with little result/ : /Effort with result/).test(await txt('#btRead')) && (effort < 0.25 || (await txt('#btRead')).includes(effort.toFixed(1) + '×')),
      `  "${await txt('#btRead')}"`);

    check((await page.getAttribute('#dom', 'data-rows')) === L.book.a.slice(0, 10).concat(L.book.b.slice(0, 10)).map(l => l[0] + 'x' + l[1]).join(' '), `order book ladder: ${L.book.a.length} offers and ${L.book.b.length} bids with their sizes = the book now`);

    // the EMAs, by their weights (each candle back counts 1 - 2/(n+1) times the one after it), not by the page's running formula
    {
      const closes = closed.map(c => c.bar.close).concat([f.close]), hm = closed.map(c => c.time.slice(11, 16)).concat([f.time.slice(11, 16)]);
      const emaAt = (i, n) => { const k = 2 / (n + 1); let s = closes[0] * Math.pow(1 - k, i); for (let j = 0; j < i; j++) s += k * Math.pow(1 - k, j) * closes[i - j]; return s; };
      const box = await page.locator('#chart').boundingBox(), times = [], off = [];
      for (const at of [null, 0.7, 0.5, 0.3]) {
        if (at) await page.mouse.move(box.x + box.width * at, box.y + box.height * 0.4);
        await sleep(250);
        const h = (await txt('#hud')).replace(/,/g, ''), got = Object.fromEntries([...h.matchAll(/(C|EMA9|EMA21) ?(\d+\.\d+)/g)].map(m => [m[1], +m[2]])), v = k => got[k], i = hm.lastIndexOf(h.slice(0, 5));
        times.push(h.slice(0, 5));
        if (i < 63 || !near(v('C'), closes[i]) || !(Math.abs(v('EMA9') - emaAt(i, 9)) < 0.0051) || !(Math.abs(v('EMA21') - emaAt(i, 21)) < 0.0051)) off.push([h.slice(0, 5), v('C'), closes[i], v('EMA9'), i < 0 ? '' : emaAt(i, 9), v('EMA21'), i < 0 ? '' : emaAt(i, 21)].join(' '));
      }
      await page.mouse.move(5, 5);
      check(!off.length && new Set(times).size === 4, `EMA 9 and 21 on the candles of ${times.join(', ')} = worked out from the closes ${off.join(' | ')}`);
    }

    // big trades: newest first, the live ones with their second, then those of the candles before, none twice
    const bigs = await page.$$eval('#bigs li', l => l.map(x => x.textContent.replace(/\s+/g, ' ').trim()));
    check(L.big_trades.length > 0 && closed.some(c => (c.big_trades || []).length), `the feed has big trades (${L.big_trades.length} live prints)`);
    const t0 = L.big_trades.length ? L.big_trades[0][0] : Infinity, all = L.big_trades.map(b => [b[0], b[1], b[2], b[3]]);
    for (const c of closed) { const a = Date.parse(c.time.slice(0, 19) + 'Z') + OFF * 3600e3, seen = L.big_trades.filter(b => b[0] >= a && b[0] < a + 60000).map(b => b.slice(1, 4).join());
      if (a < t0) for (const b of c.big_trades || []) { const k = seen.indexOf(b.join()); if (k >= 0) { seen.splice(k, 1); continue; } all.push([a, b[0], b[1], b[2]]); } }
    all.sort((a, b) => b[0] - a[0]); const exp = all.slice(0, 40).map(b => b[1].toFixed(2) + '|' + b[2]).sort(), got = bigs.map(s => { const x = s.replace(/,/g, '').match(/(\d+\.\d\d)\D+(\d+)|(\d+)\D+(\d+\.\d\d)/g); return s.replace(/,/g, ''); });
    check(bigs.length === exp.length && exp.every(e => got.some(s => s.includes(e.split('|')[0]) && s.includes(e.split('|')[1]))), `big trades: ${bigs.length} listed = the live prints and the closed candles' (${all.length} in all), none twice`);

    // Fabio's models
    await page.click('#tabs [data-tab="models"]');
    const rows = await page.$$eval('#models li[data-model]', l => l.map(x => ({ m: x.dataset.model, t: x.textContent }))), list = st.models.list;
    check(rows.length === list.length && list.length === 16 && list.every(m => rows.some(r => r.m === m.model)), `Fabio's models: all ${rows.length} are on the monitor`);
    check(list.every(m => { const r = rows.find(x => x.m === m.model).t; return (m.rules ? r.includes(m.rules_met + '/' + m.rules + ' ' + m.side.toLowerCase()) : /No pattern on this candle/.test(r)) && (!m.met_today || r.includes(m.met_today + ' today')) && r.includes(m.on ? 'set-ups' : 'watch'); }),
          `  side, rules met and count of today = the engine's on every one (${list.filter(m => m.rules).length} with a pattern on this candle)`);
    await page.click('#tabs [data-tab="laya"]');
    const best = list.filter(m => m.rules && m.rules_met / m.rules >= 0.5).map(m => m.rules_met / m.rules).sort((a, b) => b - a).slice(0, 3), nearRows = await page.$$eval('#near li', l => l.map(x => x.textContent));
    check(nearRows.length === best.length && best.every((b, i) => { const m = nearRows[i].match(/(\d+)\/(\d+) (long|short)/); return m && near(m[1] / m[2], b); }), `closest models: the ${best.length} nearest to complete, best first`);

    // the live footprint table: the forming candle in rows of 3 ticks
    await page.click('#tabs [data-tab="candle"]'); await sleep(300);
    const by = {}; f.rows.forEach(r => { const k = Math.floor(Math.round(r[0] / 0.25) / L.row_ticks); by[k] = by[k] || [0, 0]; by[k][0] += r[1]; by[k][1] += r[2]; });
    const want = Object.keys(by).map(Number).sort((a, b) => b - a).map(k => [(k * L.row_ticks + L.row_ticks - 1) * 0.25, by[k][0], by[k][1]]);
    const have = await page.$$eval('#footprint table tr:not(.hd)', trs => trs.map(tr => Array.from(tr.children).map(td => td.textContent)));
    check(have.length === want.length && want.every((w, i) => near(num(have[i][1]), w[0]) && num(have[i][0]) === w[1] && num(have[i][2]) === w[2] && num(have[i][3]) === w[2] - w[1]),
          `live footprint table: ${have.length} rows of ${L.row_ticks} ticks, sold and bought = the forming candle`);
    // and a closed candle
    const pick = closed.filter(c => c.footprint_ladder).slice(-5)[0];
    await page.click(`#tape li.row[data-seq="${pick.seq}"]`); await sleep(200);
    const tab = await page.$$eval('#footprint table tr:not(.hd)', trs => trs.map(tr => Array.from(tr.children).map(td => td.textContent)));
    check(tab.length === pick.footprint_ladder.rows_high_to_low.length && pick.footprint_ladder.rows_high_to_low.every((w, i) => near(num(tab[i][1]), w[0]) && num(tab[i][0]) === w[1] && num(tab[i][2]) === w[2] && num(tab[i][3]) === w[3]),
          `footprint of the ${pick.time.slice(11, 16)} candle: ${tab.length} rows = its card`);
    await page.screenshot({ path: SP + '/frozen.png' });
    // a candle closes in slow motion, seen while scrolled back and while following: it ends, its card arrives late, the next one starts
    await page.evaluate(() => window.scrollTo(0, 0)); await page.click('#views button[data-view="flow"]'); await sleep(200);
    const look = async () => page.evaluate(() => { const d = document.getElementById('chart').dataset; return { from: d.from, to: d.to, n: +d.candles, last: d.lastTime, forming: d.forming, shift: +d.shift }; });
    const cb = await page.locator('#chart').boundingBox(), px = cb.x + cb.width * 0.4, py = cb.y + cb.height * 0.4, T2 = new Date(Date.parse(f.time.slice(0, 19) + 'Z') + 60000).toISOString().slice(0, 19) + f.time.slice(19);
    const lastC = closed[closed.length - 1], card = { ...lastC, seq: lastC.seq + 1, time: f.time, bar: { ...lastC.bar, open: f.open, high: f.high, low: f.low, close: f.close, volume: f.volume, delta: f.delta } }, next = { ...f, time: T2, open: f.close, high: f.close, low: f.close };
    const steps = [['it ends, nothing else is known yet', () => { snap['/live'] = { ...L, forming: null }; }, 0], ['the next candle starts, the finished card is still missing', () => { snap['/live'] = { ...L, forming: next }; }, 1],
                   ['its card arrives', () => { snap['/candles'] = { ...snap['/candles'], candles: closed.concat(card), last_seq: card.seq }; snap['/live'] = { ...L, forming: { ...next, volume: next.volume + 1 } }; }, 1]];
    for (const back of [true, false]) {
      snap['/live'] = L; snap['/candles'] = { ...snap['/candles'], candles: closed, last_seq: lastC.seq }; await page.reload(); await until(async () => (await look()).forming === 'true' && (await look()).n >= closed.length + 1, 20000); await sleep(400);
      if (back) { await page.mouse.move(px, py); await page.mouse.down(); await page.mouse.move(px + 200, py, { steps: 6 }); await page.mouse.up(); await sleep(200); }
      const a0 = await look(); let bad = '';
      for (const [what, go, more] of steps) { go(); for (let i = 0; i < 6; i++) { await sleep(110); const a = await look(), okView = back ? a.from === a0.from && a.to === a0.to : a.shift === 0;
        if (i > 1 && (a.n !== a0.n + more || !okView) && !bad) bad = `${what}: ${JSON.stringify(a)}, before ${JSON.stringify(a0)}`; if (a.n < a0.n && !bad) bad = `${what}: a candle vanished`; } }
      check(!bad, back ? `a candle closes in slow motion while you read ${a0.from.slice(11, 16)}-${a0.to.slice(11, 16)}: the view does not move, no candle is missing at any moment ${bad}` : `  and while following the market: never a gap, always at the newest candle ${bad}`);
    }
    // candles rebuilt from 1-minute history (IB): their volume by price, never an invented footprint, delta or bubble
    const gone = new Set(closed.slice(-9, -2).map(c => c.seq)), rebuilt = closed.map(c => {
      if (!gone.has(c.seq)) return c; const { footprint_ladder: fl, big_trades: _b, ...rest } = c;
      return { ...rest, from_history: 'rebuilt', order_flow: 'none: history candle built from 1-minute bars', absorption: [], bar: { ...c.bar, delta: null, delta_vs_avg: null, big_buys: null, big_sells: null }, footprint: { bar_poc: c.footprint.bar_poc },
        volume_by_price: { rows_high_to_low: fl.rows_high_to_low.map(r => [r[0], r[1] + r[2]]), ticks_per_row: fl.ticks_per_row, tick: 0.25 } }; });
    snap['/live'] = { ...L, big_trades: [] }; snap['/candles'] = { ...snap['/candles'], candles: rebuilt, last_seq: lastC.seq }; await page.reload(); await until(async () => (await look()).forming === 'true' && (await look()).n >= closed.length + 1, 20000);
    const seqNo = [...gone][3], card0 = rebuilt.find(c => c.seq === seqNo); await page.click('#tabs [data-tab="candle"]'); await page.click(`#tape li.row[data-seq="${seqNo}"]`); await sleep(250);
    const vt = await page.$$eval('#footprint table tr', trs => trs.map(tr => Array.from(tr.children).map(td => td.textContent))), vr = card0.volume_by_price.rows_high_to_low;
    check(vt[0].join() === 'Price,Volume' && vt.length === vr.length + 1 && vr.every((r, i) => near(num(vt[i + 1][0]), r[0]) && num(vt[i + 1][1]) === r[1]) && /who bought and who sold is not known/.test(await txt('#footprint')),
          `a candle rebuilt from 1-minute history: its volume by price (${vr.length} rows), and "who bought and who sold is not known"`);
    await page.evaluate(() => window.scrollTo(0, 0)); await page.click('#views button[data-view="footprint"]'); await sleep(400);
    const ch = await page.locator('#chart').boundingBox(), D = async k => page.getAttribute('#chart', 'data-' + k), shown = async () => (await txt('#hud')); let na = 0, known = 0;
    for (let i = 0; i < 26; i++) { await page.mouse.move(ch.x + 40 + i * (ch.width - 200) / 26, ch.y + ch.height * 0.45); await sleep(45); const h = await shown(); if (/Δ n\/a/.test(h)) na++; else if (/Δ [+−-]?\d/.test(h)) known++; }
    check(+(await D('footprint')) >= 8 && na > 0 && known > 0 && !/NaN|undefined|null/.test(await txt('#hud')), `  on the chart it says "Δ n/a" (${na} places) beside candles whose delta is known (${known})`);
    // reduced motion (a setting of the Mac): nothing moves by itself, every price still updates
    const calm = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' }), p2 = await calm.newPage(); p2.on('pageerror', e => errors.push(e.message));
    await p2.goto(`http://localhost:${DESK}/`); await until(async () => (await p2.getAttribute('#chart', 'data-forming')) === 'true', 20000); await sleep(500);
    const seenHud = new Set(); for (let i = 0; i < 30; i++) { seenHud.add(await p2.textContent('#hud')); await sleep(60); }
    check((await p2.getAttribute('#motionBtn', 'aria-pressed')) === 'false' && seenHud.size >= 6, `with "reduce motion" on, Motion starts switched off and the prices still move (${seenHud.size} read-outs in 2 s)`);
    await calm.close();
    check(!errors.length && !outside.length, `no script errors and no request to any other computer ${errors.concat(outside).slice(0, 3).join(' | ')}`);
    await ctx.close();

    // ------------------------------------------------------------ 3. moving around on the running feed
    console.log('Moving around while the market runs');
    const pg = await browser.newPage({ viewport: { width: 1440, height: 900 } }); const errs = []; pg.on('pageerror', e => errs.push(e.message));
    await pg.goto(`http://localhost:${DESK}/`); const at = k => pg.getAttribute('#chart', 'data-' + k);
    await until(async () => (await at('forming')) === 'true', 20000); await sleep(500);
    const box = await pg.locator('#chart').boundingBox(), cx = box.x + box.width * 0.4, cy = box.y + box.height * 0.4, now0 = await at('to');
    const from0 = await at('from'), slot0 = +(await at('slot'));
    await pg.mouse.move(cx, cy); await pg.mouse.down(); await pg.mouse.move(cx + 160, cy, { steps: 8 }); await pg.mouse.up(); await sleep(150);
    const from1 = await at('from'), to1 = await at('to');
    check(from1 < from0 && to1 < now0, `dragging right shows earlier candles (first ${from0.slice(11, 16)} -> ${from1.slice(11, 16)})`);
    const n1 = +(await at('candles'));
    check(await until(async () => +(await at('candles')) > n1, 75000), 'a candle closes meanwhile'); await sleep(300);
    check((await at('from')) === from1 && (await at('to')) === to1, `the view stays where you put it (${from1.slice(11, 16)} to ${to1.slice(11, 16)})`);
    await pg.mouse.move(cx, cy); await pg.mouse.wheel(0, -500); await sleep(150);
    check(+(await at('slot')) > slot0, `the wheel zooms in (candles ${slot0} -> ${Math.round(+(await at('slot')))} px)`);
    await pg.mouse.dblclick(cx, cy); await sleep(250);
    check(+(await at('shift')) === 0 && (await at('to')) >= now0, 'a double-click is back at the forming candle');
    await pg.focus('#chart'); await pg.keyboard.press('ArrowLeft'); await sleep(120); const s1 = +(await at('shift')); await pg.keyboard.press('Home'); await sleep(120);
    check(s1 === 3 && +(await at('shift')) === 0, 'the arrow keys scroll, Home goes back to now');

    // ------------------------------------------------------------ 4. the feed freezes, dies, comes back
    console.log('When data stops');
    const stale = async () => !(await pg.locator('#stale').isHidden());
    check(!(await stale()), 'no warning while data flows');
    live.kill('SIGSTOP'); const tS = Date.now(); check(await until(stale, 9000, 100), `the engine freezes: "Live data stopped" is over the chart after ${((Date.now() - tS) / 1000).toFixed(1)} s (${(await pg.textContent('#staleText')).slice(0, 60)}...)`);
    live.kill('SIGCONT'); check(await until(async () => !(await stale()), 8000, 100), 'it goes away as soon as prices flow again');
    // what must survive a crash: Laya's reads, her plan, the big trades, every candle, the one you are looking at
    const post = (p, b) => fetch(`http://localhost:${BR}${p}`, { method: 'POST', body: JSON.stringify(b) }).then(r => r.json());
    const cs0 = (await api('/candles?after=-1&limit=300')).candles, read = cs0[cs0.length - 6], day = read.session;
    await post(`/candles/${read.seq}/review`, { read: 'Sellers absorbed at the low, buyers took the body.', phase: 'battle_at_zone', action: 'watch', by: 'laya', confidence: 60 });
    await post('/plan', { session: day, bias: 'Neutral', summary: 'test plan' });
    const bigs0 = (await api('/live?after=0&bafter=0')).big_trades.map(b => b.slice(0, 4).join()), run0 = (await api('/candles?limit=1')).run;
    await until(async () => /Sellers absorbed/.test(await pg.textContent(`#tape li.row[data-seq="${read.seq}"]`)), 8000);
    await pg.click(`#tape li.row[data-seq="${read.seq}"]`); await sleep(200); const seen = await pg.textContent('#fpFor');
    live.kill('SIGKILL'); check(await until(stale, 9000, 100), 'the engine crashes: the warning is back');
    check(await until(async () => /offline/.test(await pg.textContent('#bridgeText')), 15000), '  and the bridge is shown as offline');
    live = startLive(dll, h.last_price);
    check(await until(async () => !(await stale()) && (await at('forming')) === 'true', 60000), 'the engine is back: the page carries on by itself, no reload');
    await sleep(2500); const now1 = await api('/candles?after=-1&limit=300'), back = now1.candles, times = back.map(c => c.time);
    const drawn = +(await at('candles')), last0 = cs0[cs0.length - 1].time, twin = back.find(c => c.time === read.time);
    check(now1.run !== run0 && new Set(times).size === times.length && drawn === back.length + 1 && times.includes(last0), `  every candle is back, none twice (${back.length} closed and the forming one; on the chart ${drawn})`);
    check(((twin || {}).laya_review || {}).read === 'Sellers absorbed at the low, buyers took the body.' && ((await api('/plan')).plan || {}).summary === 'test plan', '  Laya\'s read of a candle and her plan for the day are back');
    check(twin && (await pg.textContent('#fpFor')) === seen && await pg.locator(`#tape li.row.sel[data-seq="${twin.seq}"]`).count() === 1 && /Sellers absorbed/.test(await pg.textContent(`#tape li.row[data-seq="${twin.seq}"]`)), '  the candle you were reading is still the one selected');
    const bigs1 = (await api('/live?after=0&bafter=0')).big_trades.map(b => b.slice(0, 4).join()), lost = bigs0.filter(b => !bigs1.includes(b));
    check(bigs0.length > 0 && !lost.length && new Set(bigs1).size === bigs1.length, `  the big trades of before the crash are still on the chart (${bigs0.length}, now ${bigs1.length}), none twice`);
    check(!errs.length, `no script errors ${errs.slice(0, 3).join(' | ')}`);
    const log = fs.readFileSync(SP + '/desk.err', 'utf8'); check(!/Traceback/.test(log), 'the dashboard server logs no errors for closed or reloaded pages');
  } catch (e) { console.log('  FAIL  ' + (e && e.stack || e)); fails++; }
  finally { await browser.close(); live.kill('SIGKILL'); desk.kill('SIGTERM'); }
  console.log(fails ? `${fails} FAILED (logs and screenshot: ${SP})` : `ALL NQ DASHBOARD CHECKS PASSED (screenshot: ${SP}/frozen.png)`);
  process.exit(fails ? 1 : 0);
})();
