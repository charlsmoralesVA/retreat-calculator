// The chart's Fabio tools on hand-made data: node app/tests/chart_tools_test.cjs
// A mock bridge serves a cash session whose first candles were rebuilt from 1-minute history (no order flow), engine set-ups
// with Laya's decisions on their tickets, a Laya alert with her levels, a switched-off model on watch, big trades on the
// candles and in the live list, then the overnight session. Checks what the chart draws (its data-* hooks):
//   - signals: side, model, entry / stop / target and Laya's decision for each engine set-up; her alert; the watch
//   - CVD: no point for candles without order flow, "partial" when the session's CVD misses them
//   - bubbles: the live list where it reaches, the candles' own big trades before it, never both for one candle; narrow
//     candles show their 3 largest and say so, closer in every one is drawn
//   - the time axis: round times, as on a clock
//   - IB lines: dIBH / dIBL while the first hour is forming, IBH / IBL once complete
//   - overnight: the forming candle is kept out of the cash session; the profile is the finished session's, coloured
//     with its value area
// Needs Playwright + Chromium and python3 (the local dashboard server). No dotnet, no Claude usage.
const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os'), http = require('http');
const REPO = path.resolve(__dirname, '../..');
const SP = fs.mkdtempSync(path.join(os.tmpdir(), 'charttools-'));
const BR = 18971, DESK = 18972;
let fails = 0;
const check = (ok, name) => { console.log((ok ? '  ok    ' : '  FAIL  ') + name); if (!ok) fails++; };
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(fn, ms, every = 200) { const end = Date.now() + ms; while (Date.now() < end) { try { if (await fn()) return true; } catch (e) {} await sleep(every); } return false; }

// ---- the session: 2026-12-08 (prior, 3 candles) and 2026-12-09 09:30-10:30, history candles 09:30-09:40
const D0 = '2026-12-08', D = '2026-12-09';
const T = (d, hm) => `${d}T${hm}:00.000`;
let seq = 0, cvd = 0;
function card(d, hm, o, h, l, c, delta, extra = {}) {
  const flow = !extra.noFlow;
  if (d === D && flow) cvd += delta;
  const rows = [];
  for (let p = h; p >= l - 1e-9; p -= 0.25) rows.push([+p.toFixed(2), 10, 10 + (flow ? Math.max(0, delta) / 4 : 0), flow ? Math.max(0, delta) / 4 : 0]);
  const cd = {
    seq: ++seq, time: T(d, hm), session: d, published_utc: null,
    bar: { open: o, high: h, low: l, close: c, volume: 400, delta: flow ? delta : 0, delta_vs_avg: 1, range_vs_avg: 1, volume_vs_avg: 1, body_fraction: 0.5, close_position: 0.5,
           big_buys: flow ? 0 : null, big_sells: flow ? 0 : null },
    footprint: {}, context: { vwap: 100.5, vwap_sd: 0.5, session_cumulative_delta: flow ? cvd : 0, prior_vah: 101.5, prior_val: 99.5, prior_poc: 100.5 },
    engine_signal: !!extra.setups, absorption: [],
    footprint_ladder: { rows_high_to_low: rows, ticks_per_row: 1, tick: 0.25, buy_imbalances: [], sell_imbalances: [], stacked_buy_imbalances: [], stacked_sell_imbalances: [], imbalance_ratio: 3 },
  };
  if (!flow) { cd.bar.delta = null; cd.bar.delta_vs_avg = null; cd.context.session_cumulative_delta = null; delete cd.footprint_ladder;      // what the engine sends for a 1-minute history candle
    cd.volume_by_price = { tick: 0.25, ticks_per_row: 1, rows_high_to_low: rows.map(r => [r[0], 20]) }; cd.order_flow = 'none: history candle built from 1-minute bars; delta, footprint and big trades are unknown (not balanced)'; cd.from_history = 'rebuilt from the history'; }
  if (d === D && extra.partial) cd.context.session_cvd_note = 'partial: 3 candle(s) of this session have no order flow';
  if (extra.setups) cd.engine_setups = extra.setups;
  if (extra.review) cd.laya_review = extra.review;
  if (extra.watch) cd.model_watch = extra.watch;
  if (extra.bigs) { cd.big_trades = extra.bigs; cd.bar.big_buys = extra.bigs.filter(b => b[2] === 'B').length; cd.bar.big_sells = extra.bigs.filter(b => b[2] === 'A').length; }
  else if (flow && d === D) cd.big_trades = [];
  return cd;
}
const cards = [
  card(D0, '15:45', 100, 100.5, 99.75, 100.25, 20), card(D0, '15:50', 100.25, 100.75, 100, 100.5, -10), card(D0, '15:55', 100.5, 100.75, 100.25, 100.5, 5),
  card(D, '09:30', 100.5, 101, 100.25, 100.75, 0, { noFlow: true }), card(D, '09:35', 100.75, 101.25, 100.5, 101, 0, { noFlow: true }),
  card(D, '09:40', 101, 101.25, 100.5, 100.75, 0, { noFlow: true }),
  card(D, '09:45', 100.75, 101, 100.25, 100.5, -30, { partial: true }),
  card(D, '09:50', 100.5, 100.75, 100, 100.25, -40, { partial: true, bigs: [[100.25, 80, 'A'], [100, 65, 'A']] }),
  card(D, '09:55', 100.25, 100.5, 99.75, 100.25, 10, { partial: true, bigs: [[99.75, 90, 'B'], [100, 61, 'A'], [100.25, 88, 'B'], [100.25, 70, 'A'], [100.5, 85, 'B']] }),
  card(D, '10:00', 100.25, 100.75, 100, 100.5, 35, { partial: true, setups: [{ ticket: 'T1', model: 'ZoneReaction', tag: 'ZoneReaction VAL', side: 'Long', zone: 'prior VAL', zone_price: 99.5, entry: 100.5, stop: 99.25, target: 103, rr: 2 }] }),
  card(D, '10:05', 100.5, 101, 100.25, 100.75, 20, { partial: true }),
  card(D, '10:10', 100.75, 101.5, 100.5, 101, -15, { partial: true, setups: [{ ticket: 'T2', model: 'ZoneReaction', tag: 'ZoneReaction VAH', side: 'Short', zone: 'prior VAH', zone_price: 101.5, entry: 101, stop: 102, target: 99, rr: 2 }] }),
  card(D, '10:15', 101, 101.25, 100.5, 100.75, -20, { partial: true, review: { action: 'alert_long', phase: 'at_zone', read: 'sellers absorbed at VAL', entry: 100.75, stop: 100, target: 102.25, by: 'laya', confidence: 70 } }),
  card(D, '10:20', 100.75, 101, 100.25, 100.5, -5, { partial: true, watch: [{ model: 'Trapped', tag: 'Trapped', side: 'Short', level: 101, status: 'all rules met', entry: 100.5, stop: 101.25, target: 99, rr: 2, traded: false }] }),
  card(D, '10:25', 100.5, 100.75, 100.25, 100.5, 5, { partial: true, bigs: [[100.5, 70, 'B']] }),
];
const setups = [
  { id: 'T1', created_utc: '2026-12-09T15:05:00Z', status: 'approved', reason: 'sellers absorbed at VAL, buyers won the body', outcome: '', setup: { side: 'Long', tag: 'ZoneReaction VAL', model: 'ZoneReaction', entry: 100.5, stop: 99.25, target: 103, rr: 2 } },
  { id: 'T2', created_utc: '2026-12-09T15:15:00Z', status: 'rejected', reason: 'buyers exploded into VAH: no effort, no trade', outcome: '', setup: { side: 'Short', tag: 'ZoneReaction VAH', model: 'ZoneReaction', entry: 101, stop: 102, target: 99, rr: 2 } },
];
const sc = { name: 'rth', ib: true, bmin: 60 };
function liveDoc(q) {
  const eth = sc.name === 'eth', now = Date.now();
  const fTime = eth ? T(D, '18:05') : T(D, '10:30');
  // exchange time = New York (UTC-5 in December): unix ms = exchange ms + 5 h. The dashboard finds that offset from the
  // forming candle's end (t + closes_in_s) and rounds it to 15 minutes.
  const exStart = Date.parse(fTime.slice(0, 19) + 'Z'), TZ = 5 * 3600000;
  const closesIn = (exStart + TZ + 5 * 60000 - now) / 1000;
  const bigT = exStart + 30000 + TZ;                                 // a big trade 30 s into the forming candle (unix ms)
  const bafter = +(q.get('bafter') || 0);
  const mm = eth ? { overnight: { poc: 100.5, vah: 101, val: 100, high: 101.25, low: 99.75 }, london: { high: 101, low: 100 }, value_history: [] } : {
    developing_value: { poc: 100.5, vah: 101, val: 100.25, high: 101.5, low: 99.75 }, value_history: [],
    vwap: { vwap: 100.6, sd: 0.4, upper_1sd: 101, lower_1sd: 100.2, upper_2sd: 101.4, lower_2sd: 99.8 },
    session_cumulative_delta: cvd + 12, session_cvd_note: 'partial: 3 candle(s) of this session have no order flow',
    initial_balance: { high: 101.5, low: 99.75, mid: 100.63, range: 1.75, complete: sc.ib, breakout: 'None' },
    overnight: { poc: 100.5, vah: 101, val: 100, high: 101.25, low: 99.75 }, london: { high: 101, low: 100 },
    delta_levels_today: [], volume_nodes_today: [],
  };
  return {
    t: now, v: Math.floor(now / 100), source: 'mock', contract: 'NQH7', live: true, last: 100.75, lag_ms: 5, tick: 0.25, heat_ms: 1000, candle_minutes: 5,
    big_trade_min: sc.bmin, big_trade_base: 60, rth: !eth, market_map: mm,
    profile: eth ? undefined : [[101.5, 50], [101.25, 80], [101, 160], [100.75, 220], [100.5, 300], [100.25, 210], [100, 120], [99.75, 40]],
    forming: { time: fTime, session: eth ? null : D, open: 100.5, high: 101, low: 100.25, close: 100.75, volume: 300, delta: 12, big_buys: 1, big_sells: 0,
               closes_in_s: closesIn, rows: [[101, 10, 20], [100.75, 30, 40], [100.5, 25, 30], [100.25, 20, 5]] },
    heat: [], big_trades: bafter >= 1 ? [] : [[bigT, 100.75, 75, 'B', 1]], big_seq: 1,
  };
}
function stateDoc() {
  return {
    instrument: 'NQ', last_price: 100.75, bias: { final: 'Bullish' }, location_vs_prior_value: 'Inside', signals_this_session: 2,
    prior_session: { session: sc.name === 'eth' ? D : D0, poc: 100.5, vah: 101, val: 100, high: 101.5, low: 99.75, close: 100.5 },
    market_map: liveDoc(new URLSearchParams()).market_map, feed: { source: 'mock', live: true, contract: 'NQH7', test_feed: true, info: 'mock bridge: not a market' },
  };
}
const bridge = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://x'), send = o => { res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(o)); };
  if (u.pathname === '/state') return send(stateDoc());
  if (u.pathname === '/candles') return send({ candles: cards, last_seq: cards[cards.length - 1].seq });
  if (u.pathname === '/setups') return send({ setups });
  if (u.pathname === '/plan') return send({ plan: null });
  if (u.pathname === '/live') return send(liveDoc(u.searchParams));
  if (u.pathname === '/history') return send({ events: [] });
  res.writeHead(404); res.end('{}');
});

(async () => {
  console.log("The chart's Fabio tools on hand-made data (mock bridge + local dashboard)");
  await new Promise(r => bridge.listen(BR, '127.0.0.1', r));
  const desk = spawn('python3', [path.join(REPO, 'laya/desk_server.py'), '--port', String(DESK), '--bridge', 'http://localhost:' + BR],
                     { cwd: REPO, stdio: ['ignore', fs.openSync(path.join(SP, 'desk.log'), 'w'), 'inherit'] });
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    await until(async () => { try { await page.goto(`http://localhost:${DESK}/`); return true; } catch (e) { return false; } }, 15000, 500);
    const attr = k => page.getAttribute('#chart', 'data-' + k);
    check(await until(async () => +(await attr('candles')) === cards.length + 1 && (await attr('forming')) === 'true', 20000), `chart: ${cards.length} candles and the forming one (${await attr('candles')})`);
    for (let i = 0; i < 3; i++) await page.click('#chZoomIn');                   // wider candles: every candle of the session in view
    await page.click('#chLatest'); await sleep(800);

    // ---- signals
    const sigs = JSON.parse((await attr('signals')) || '[]');
    const eng = sigs.filter(s => s[0] === 'engine');
    const L = eng.find(s => s[1] === 'Long'), Sh = eng.find(s => s[1] === 'Short');
    check(eng.length === 2, `two engine set-ups drawn (${eng.length})`);
    check(L && L[2] === 'ZoneReaction' && L[3] === 100.5 && L[4] === 99.25 && L[5] === 103 && L[6] === 'approved' && L[7] === T(D, '10:00'),
          `long set-up at 10:00 with entry 100.5, stop 99.25, target 103 and Laya's "approved" (${JSON.stringify(L)})`);
    check(Sh && Sh[6] === 'rejected' && Sh[3] === 101 && Sh[4] === 102 && Sh[5] === 99, `short set-up with Laya's "rejected" and its levels (${JSON.stringify(Sh)})`);
    const la = sigs.find(s => s[0] === 'laya');
    check(la && la[1] === 'Long' && la[3] === 100.75 && la[4] === 100 && la[5] === 102.25 && la[7] === T(D, '10:15'), `Laya's own alert, with her entry / stop / target (${JSON.stringify(la)})`);
    check((await attr('plans')) === '2', `entry / stop / target drawn for the latest set-up and the latest alert only (${await attr('plans')})`);
    const w = sigs.find(s => s[0] === 'watch');
    check(w && w[2] === 'Trapped' && w[1] === 'Short' && w[7] === T(D, '10:20'), `the switched-off model on watch is shown, never as a trade (${JSON.stringify(w)})`);

    // ---- CVD: candles without order flow have no CVD point; the session CVD is flagged partial
    const visible = +(await attr('candles'));
    check(+(await attr('cvd-points')) === visible - 3, `CVD: ${await attr('cvd-points')} points for ${visible} candles (the 3 history candles have none)`);
    check((await attr('cvd-partial')) === '1', 'CVD: flagged partial (the session misses the history candles\' delta)');

    // ---- bubbles: card big trades before the live list, the live list after; one source per candle
    check(+(await attr('bubbles')) === 9 && +(await attr('bubbles-from-cards')) === 8 && (await attr('bubbles-hidden')) === '0',
          `bubbles: 8 from the candles' own big trades (before the live list) + 1 live = ${await attr('bubbles')} (${await attr('bubbles-from-cards')} from cards)`);
    check((await attr('big-min')) === '60' && (await attr('big-caption')) === 'bubbles: orders ≥ 60 contracts',
          `the bubble filter in use is shown (${await attr('big-caption')})`);
    const close = await attr('times'); for (let i = 0; i < 3; i++) await page.click('#chZoomOut'); await sleep(500);
    const far = await attr('times'), round = (s, m) => s.includes(':') && s.split(' ').filter(x => x.includes(':')).every(x => (+x.slice(0, 2) * 60 + +x.slice(3)) % m === 0);
    check(+(await attr('bubbles')) === 7 && +(await attr('bubbles-from-cards')) === 6 && +(await attr('bubbles-hidden')) === 2 && (await attr('big-caption')) === 'bubbles: orders ≥ 60 contracts, the 3 largest of each candle: zoom in for all',
          `bubbles on narrow candles: the 3 largest of each candle, and the chart says so (${await attr('bubbles')} drawn, ${await attr('bubbles-hidden')} left out)`);
    check(round(far, 30) && round(close, 10), `the time axis shows round times at both zooms (${far} | ${close})`);
    for (let i = 0; i < 3; i++) await page.click('#chZoomIn'); await sleep(500);
    sc.bmin = 75;                                     // a candle with more than 3 big trades raised the filter (Fabio's rule)
    check(await until(async () => (await attr('big-caption')) === 'bubbles: orders ≥ 75 contracts (raised from 60 after a busy candle)', 5000),
          `a raised filter says so (${await attr('big-caption')})`);
    sc.bmin = 60;

    // ---- IB: complete -> IBH / IBL; forming -> dIBH / dIBL
    let lv = JSON.parse((await attr('levels')) || '[]'), has = l => lv.some(x => x[0] === l);
    check(has('IBH') && has('IBL') && !has('dIBH'), 'IB complete: IBH / IBL');
    sc.ib = false;
    check(await until(async () => { lv = JSON.parse((await attr('levels')) || '[]'); return lv.some(x => x[0] === 'dIBH') && lv.some(x => x[0] === 'dIBL') && !lv.some(x => x[0] === 'IBH'); }, 5000),
          'IB still forming (first hour): dIBH / dIBL');
    check((await attr('profile-value')) === 'developing' && (await attr('profile-session')) === D, `cash session: today's profile with the developing value (${await attr('profile-session')})`);

    // ---- overnight: the forming candle stays out of the cash session
    sc.name = 'eth';
    check(await until(async () => (await attr('profile-value')) === 'prior', 5000), 'overnight: the profile is the finished cash session, with its value area');
    check((await attr('profile-session')) === D, `overnight: profile of ${await attr('profile-session')} (the session that just ended, not a mix with the night)`);
    check(+(await attr('cvd-points')) === +(await attr('candles')) - 4, `overnight: no CVD point for the night candle (${await attr('cvd-points')} of ${await attr('candles')})`);
    check((await attr('forming')) === 'true', 'overnight: the forming candle is still drawn (price is live)');

    // ---- the cost of one frame
    const ms = +(await attr('draw-ms'));
    check(ms > 0 && ms < 60, `one chart frame takes ${ms} ms`);
    await page.screenshot({ path: path.join(SP, 'chart_tools.png') });
    check(errors.length === 0, `no script errors ${errors.join(' | ')}`);
  } catch (e) { console.log('  FAIL  ' + (e && e.stack || e)); fails++; }
  finally { await browser.close(); desk.kill('SIGTERM'); bridge.close(); }
  console.log(fails ? `${fails} FAILED (screenshot and logs: ${SP})` : `ALL CHART TOOL CHECKS PASSED (screenshot: ${SP}/chart_tools.png)`);
  process.exit(fails ? 1 : 0);
})();
