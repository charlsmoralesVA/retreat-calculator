// Dashboard numbers vs the API, on the live data path: node app/tests/desk_values_test.cjs
// fabio-live on a history file (the level test's sessions, ending in today's cash session) with a stand-in feed that says
// it is not a market, the local dashboard server and Chromium. Checks that:
//   - every value the desk shows (status bar, market map, tape, the level lines on the chart) equals the bridge's /state
//     and /candles, and the bridge's levels equal an independent recomputation from the bar file (verify_levels.py)
//   - today's candles so far are on the tape and the chart after a start mid-session, marked as history
//   - the feed badge says TEST FEED (amber, never a green "live") for a stand-in feed, and SYNTHETIC HISTORY when the
//     history file says synthetic=true
//   - the QA page's "Chart accuracy" checks the bridge this dashboard reads
// Needs Playwright + Chromium, dotnet, python3. No Claude usage.
const { chromium } = require('playwright');
const { spawn, execFileSync, spawnSync } = require('child_process');
const fs = require('fs'), path = require('path'), os = require('os'), http = require('http');
const REPO = path.resolve(__dirname, '../..');
const SP = fs.mkdtempSync(path.join(os.tmpdir(), 'deskvalues-'));
const BR = 18963, DESK = 18964;
let fails = 0;
const check = (ok, name) => { console.log((ok ? '  ok    ' : '  FAIL  ') + name); if (!ok) fails++; };
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(fn, ms, every = 250) { const end = Date.now() + ms; while (Date.now() < end) { try { if (await fn()) return true; } catch (e) {} await sleep(every); } return false; }
const api = p => new Promise((res, rej) => http.get({ host: '127.0.0.1', port: BR, path: p, headers: { Host: 'localhost:' + BR } }, r => {   // the bridge answers Host: localhost
  let d = ''; r.on('data', c => d += c); r.on('end', () => { try { res(JSON.parse(d)); } catch (e) { rej(e); } });
}).on('error', rej));
const f2 = (n, d = 2) => (n == null || isNaN(n)) ? '-' : Number(n).toFixed(d);
const vals = o => o ? `VAH ${f2(o.vah)}  POC ${f2(o.poc)}  VAL ${f2(o.val)}` : null;

function writeHistory(file, synthetic) {
  const py = `
import sys, json, datetime as dt, pathlib
from zoneinfo import ZoneInfo
sys.path.insert(0, ${JSON.stringify(path.join(REPO, 'laya', 'tests'))})
import test_verify_levels as T
now = dt.datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
td = (now + dt.timedelta(hours=6)).date()                       # today's trading date (18:00 ET starts the next one)
days = T.weekdays(12, td + dt.timedelta(days=1))
bars = T.candles(days, dt.datetime.combine(days[-1], dt.time(11, 0)), seed=11)
if sys.argv[2] == "true":
    T.HEADER = T.HEADER.replace("synthetic=false", "synthetic=true")
T.write(pathlib.Path(sys.argv[1]), bars, lambda b: ("ESM7", 0))
print(json.dumps({"trading_date": str(td), "today_session": days[-1] == td}))
`;
  const r = spawnSync('python3', ['-c', py, file, synthetic ? 'true' : 'false'], { cwd: REPO, encoding: 'utf8' });
  if (r.status !== 0) throw new Error('history: ' + r.stderr);
  return JSON.parse(r.stdout.trim().split('\n').pop());
}

const FEED = 'import json,time; print(json.dumps({"e":"info","msg":"stand-in feed for the dashboard test: not a market"}),flush=True); ' +
             'print(json.dumps({"e":"live"}),flush=True); time.sleep(900)';
function startLive(dll, hist) {
  return spawn('dotnet', [dll, '--port', String(BR), '--minutes', '5', '--instrument', 'ES', '--cache-dir', path.join(SP, 'cache-' + Date.now()),
    '--history', hist, '--', 'python3', '-c', FEED], { cwd: REPO, stdio: ['ignore', fs.openSync(path.join(SP, 'live.log'), 'a'), 'inherit'] });
}

(async () => {
  console.log('Dashboard values vs the API (fabio-live + stand-in feed + local dashboard)');
  const dll = execFileSync('python3', ['-c', 'import sys; sys.path.insert(0, "laya/tests"); from test_live_feed import build; print(build())'],
                           { cwd: REPO, encoding: 'utf8' }).trim().split('\n').pop();
  const hist = path.join(SP, 'ES.hist.bars');
  const info = writeHistory(hist, false);
  let live = startLive(dll, hist);
  const desk = spawn('python3', [path.join(REPO, 'laya/desk_server.py'), '--port', String(DESK), '--bridge', 'http://localhost:' + BR],
                     { cwd: REPO, stdio: ['ignore', fs.openSync(path.join(SP, 'desk.log'), 'w'), 'inherit'] });
  const browser = await chromium.launch();
  try {
    check(await until(async () => ((await api('/state')).feed || {}).history_bars > 0, 30000), 'fabio-live warmed up on the history');
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    await page.goto(`http://localhost:${DESK}/`);
    check(await until(async () => (await page.textContent('#bridgeText')) === 'Bridge: connected' && /Prior session/.test(await page.textContent('#map')), 20000),
          'the dashboard reaches fabio-live and fills the market map');
    await sleep(1200);

    // ---- status bar and market map = /state
    const st = await api('/state'), m = st.market_map || {};
    const txt = async sel => ((await page.textContent(sel)) || '').trim();
    check(await txt('#sLast') === f2(st.last_price), `last price ${await txt('#sLast')} = ${f2(st.last_price)}`);
    check(await txt('#sBias') === ((st.bias || {}).final || '-'), `bias ${await txt('#sBias')} = ${(st.bias || {}).final}`);
    check(await txt('#sLoc') === (st.location_vs_prior_value || '-').replace('Accepted', 'accepted '), `location ${await txt('#sLoc')} = ${st.location_vs_prior_value}`);
    check((await txt('#sVwap')).startsWith(f2(st.session_vwap)), `VWAP ${await txt('#sVwap')} starts with ${f2(st.session_vwap)}`);
    check(await txt('#sSig') === String(st.signals_this_session), `signals this session ${await txt('#sSig')} = ${st.signals_this_session}`);
    const rows = await page.$$eval('#map tr', trs => Object.fromEntries(trs.map(tr => [tr.querySelector('th').textContent, tr.querySelector('td').textContent])));
    const nodes = l => l && l.length ? l.map(n => n.kind + ' ' + f2(n.price)).join('  ') : null;
    const want = {
      'Prior session': vals(st.prior_session),
      'Today (developing)': vals(m.developing_value),
      '3-month value': vals(st.composition_3_month),
      'Value ladder': (m.value_history || []).slice(1).map(v => (v.value_vs_previous || '?')).join(''),
      'VWAP ±1 / ±2 SD': m.vwap ? `${f2(m.vwap.vwap)}  (${f2(m.vwap.lower_1sd)} – ${f2(m.vwap.upper_1sd)})  (${f2(m.vwap.lower_2sd)} – ${f2(m.vwap.upper_2sd)})` : null,
      'Session delta': m.session_cumulative_delta != null && m.developing_value ? (m.session_cumulative_delta > 0 ? '+' : '') + f2(m.session_cumulative_delta, 0) : null,
      'Initial balance': m.initial_balance ? `${f2(m.initial_balance.low)} – ${f2(m.initial_balance.high)}` + (m.initial_balance.complete
        ? (m.initial_balance.breakout && m.initial_balance.breakout !== 'None' ? '  break ' + m.initial_balance.breakout : '  set') : '  building') : null,
      'Overnight': m.overnight ? `${f2(m.overnight.low)} – ${f2(m.overnight.high)}  POC ${f2(m.overnight.poc)}` : null,
      'London': m.london ? `${f2(m.london.low)} – ${f2(m.london.high)}` : null,
      'Volume nodes (prior)': nodes(m.volume_nodes_prior_session),
      'Volume nodes (today)': nodes(m.volume_nodes_today),
      'Delta levels (today)': m.delta_levels_today && m.delta_levels_today.length
        ? m.delta_levels_today.map(z => f2(z.price) + ' ' + (z.trade_side === 'Long' ? 'support' : 'resistance')).join('  ') : null,
    };
    for (const [k, v] of Object.entries(want)) {
      if (v == null || v === '') { check(!(k in rows), `market map: no "${k}" row when the API has none`); continue; }
      check(rows[k] === v, `market map "${k}": ${rows[k]}` + (rows[k] === v ? '' : `  (API: ${v})`));
    }
    if (m.swing_delta_level) check((rows['Swing sniper level'] || '').startsWith(f2(m.swing_delta_level.price)), `market map "Swing sniper level": ${rows['Swing sniper level']}`);

    // ---- the API's levels = an independent recomputation from the bar file
    const vl = spawnSync('python3', [path.join(REPO, 'laya/verify_levels.py'), '--bridge', 'http://localhost:' + BR], { cwd: REPO, encoding: 'utf8' });
    const vlines = vl.stdout.split('\n').filter(l => /^\s+(ok|FAIL|skip)/.test(l));
    check(vl.status === 0 && vlines.length >= 8, `the bridge's levels match the recomputation from the bar file (${vlines.length} checks${vl.status ? ': ' + vlines.filter(l => /FAIL/.test(l)).join(' | ') : ''})`);

    // ---- tape and chart: today's candles after a start mid-session
    const cards = (await api('/candles?after=-1&limit=300')).candles || [];
    if (info.today_session) {
      check(cards.length > 0 && cards.every(c => c.from_history), `the ${cards.length} candles so far are on the bridge, marked from_history`);
      check(+(await page.getAttribute('#chart', 'data-candles')) === cards.length, `the chart draws them (${await page.getAttribute('#chart', 'data-candles')})`);
      const tapeN = await page.locator('#tape li.row').count();
      const lastDay = cards[cards.length - 1].session, today = cards.filter(c => c.session === lastDay).length;
      check(tapeN === Math.max(today, Math.min(40, cards.length)), `the tape lists today's candles from the open, at least the last 40 (${tapeN})`);
      check(new Set(cards.map(c => c.session)).size > 1, `the chart starts with the sessions before today too (${[...new Set(cards.map(c => c.session))].join(', ')})`);
      const last = cards[cards.length - 1];
      const top = await page.textContent(`#tape li.row[data-seq="${last.seq}"]`);
      check(top.includes(f2(last.bar.close)) && /history/.test(top), `the latest row shows its close ${f2(last.bar.close)} and the history chip`);
      const lv = JSON.parse((await page.getAttribute('#chart', 'data-levels')) || '[]'), at = l => (lv.find(x => x[0] === l) || [])[1];
      const ps = st.prior_session || {}, dv = m.developing_value || {};
      check(at('VAH') === ps.vah && at('POC') === ps.poc && at('VAL') === ps.val, `chart lines: prior VAH/POC/VAL ${at('VAH')}/${at('POC')}/${at('VAL')} = the API`);
      check(at('dVAH') === dv.vah && at('dPOC') === dv.poc && at('dVAL') === dv.val, `chart lines: developing VAH/POC/VAL = the API`);
      if (m.overnight) check(at('ONH') === m.overnight.high && at('ONL') === m.overnight.low, 'chart lines: overnight high / low = the API');
      if (m.initial_balance) {                       // while the first hour is still forming the lines read dIBH / dIBL
        const d = m.initial_balance.complete === false ? 'd' : '';
        check(at(d + 'IBH') === m.initial_balance.high && at(d + 'IBL') === m.initial_balance.low, 'chart lines: ' + d + 'IB high / low = the API');
      }
    } else console.log('  skip  today is not a trading day: no cash session to rebuild on the tape');

    // ---- the feed badge never shows made-up data as a green "live"
    const pill = async () => [await page.getAttribute('#feedPill', 'class'), await txt('#feedText')];
    let [cls, ft] = await pill();
    check(/TEST FEED, not a market/.test(ft) && !/\bon\b/.test(cls), `stand-in feed: badge "${ft.slice(0, 60)}" (${cls})`);

    // ---- the QA page's Chart accuracy checks this dashboard's bridge
    const qp = await browser.newPage();
    await qp.goto(`http://localhost:${DESK}/qa`);
    await qp.click('button[data-tool="chart"]');
    check(await until(async () => /data source/.test(await qp.textContent('#out')), 120000, 1000), 'QA page: Chart accuracy runs');
    const qa = await qp.textContent('#out');
    check(/test feed, not a market/.test(qa) && /prior session/.test(qa) && /history source/.test(qa),
          'QA page: it checked this bridge (the stand-in feed is flagged, the levels and the history source are checked)');
    await qp.close();

    // ---- a synthetic history file is flagged everywhere
    live.kill('SIGTERM'); await sleep(1500);
    writeHistory(hist, true);
    live = startLive(dll, hist);
    check(await until(async () => ((await api('/state')).feed || {}).history_synthetic === true, 30000), 'synthetic history: fabio-live reports history_synthetic');
    check(await until(async () => /SYNTHETIC HISTORY/.test((await pill())[1]), 15000), `synthetic history: badge "${(await pill())[1].slice(0, 60)}"`);
    const vc = spawnSync('python3', [path.join(REPO, 'laya/verify_chart.py'), '--bridge', 'http://localhost:' + BR], { cwd: REPO, encoding: 'utf8' });
    check(/FAIL\s+history source\s+the history file is synthetic/.test(vc.stdout), 'synthetic history: Chart accuracy fails "history source"');

    await page.screenshot({ path: path.join(SP, 'desk_values.png') });
    check(errors.length === 0, `no script errors ${errors.join(' | ')}`);
  } catch (e) { console.log('  FAIL  ' + (e && e.stack || e)); fails++; }
  finally { await browser.close(); live.kill('SIGTERM'); desk.kill('SIGTERM'); }
  console.log(fails ? `${fails} FAILED (logs and screenshot: ${SP})` : `ALL DASHBOARD VALUE CHECKS PASSED (screenshot: ${SP}/desk_values.png)`);
  process.exit(fails ? 1 : 0);
})();
