  // ------------------------------------------------------------------ live: every 100 ms from fabio-live's GET /live
  // Only exists with the live feeds (IB or Databento), not with ATAS or the example data.
  // fabio-live builds a snapshot every 100 ms; with ?v=<last seen>&wait= it answers as soon as the next one is built
  // (long-poll), so trades reach the chart within about 0.1 s. Bridges without it (ATAS) are polled every 250 ms.
  function pollLive() {
    if (S.mode !== "live" || S.livePolling) return;
    S.livePolling = true;
    var after = S.heat.length ? S.heat[S.heat.length - 1].t : 0, lv = S.live && S.live.v, fresh = false;
    curl("/live?after=" + after + "&bafter=" + (S.bigSeq || 0) + (lv != null && S.liveOn ? "&v=" + lv + "&wait=1500" : "")).then(function (d) {
      if (!d || d.t == null) throw new Error("no live endpoint");
      var prev = S.live, prevF = prev && prev.forming ? prev.forming.time : null;
      fresh = d.v != null && d.v !== lv;
      if (fresh || d.v == null) S.liveAt = Date.now();                         // the same snapshot again is not news
      if (d.run && S.liveRun && d.run !== S.liveRun) { S.bigs = []; S.bigSeq = 0; S.heat = []; S.heatRev = (S.heatRev || 0) + 1; S.liveRun = d.run; S.live = null; S.liveBack = true; safely(kickPoll); return; }   // the engine started over: everything again
      if (d.run) S.liveRun = d.run;
      S.live = d; S.liveOn = true; S.liveTry = 0;
      if (prev && (d.forming ? d.forming.time : null) !== prevF) { kickPoll(); if (prevF) safely(function () { fxCandleClosed(prevF); }); }   // a candle closed (the next one may not have traded yet): fetch its card now
      if (d.heat && d.heat.length) { S.heat = S.heat.concat(d.heat); if (S.heat.length > 2800) S.heat = S.heat.slice(-2800); S.heatRev = (S.heatRev || 0) + 1; }
      if (d.big_seq != null && d.big_seq < (S.bigSeq || 0)) { S.bigs = []; S.bigSeq = 0; }   // fabio-live restarted: its count starts over
      if (d.big_trades && d.big_trades.length) {
        var first = !S.liveShown || S.liveBack; S.liveBack = false;                       // the backlog of a (re)start does not ripple
        S.bigs = S.bigs.concat(d.big_trades).slice(-1200);
        var lb = d.big_trades[d.big_trades.length - 1]; if (lb.length > 4) S.bigSeq = lb[4];
        safely(function () { renderBigs(first ? [] : d.big_trades); if (!first) d.big_trades.forEach(fxBigTrade); });
      }
      if (!S.liveShown) { S.liveShown = true; $("fpLive").hidden = false; $("battleSec").hidden = false; if (!S.fpTouched) S.fpLive = true; }
      safely(renderLive);
    }).catch(function () {
      S.liveTry++;
      if (S.liveOn && S.liveTry > 8) { S.liveOn = false; safely(chartMeta); }
    }).then(function () {
      S.livePolling = false;
      setTimeout(pollLive, fresh ? 0 : S.liveOn || S.liveTry < 3 ? (S.live && S.live.v != null ? 100 : 250) : S.liveShown ? 1000 : 15000);   // ATAS / no live feed: every 15 s
    });
  }

  /** Old prices never look current: 3 s without a new snapshot, or a feed that stopped, says so over the chart. */
  function watchFresh() {
    var box = $("stale"), why = "";
    if (S.mode === "live" && S.liveShown) {
      var age = Date.now() - S.liveAt, at = new Date(S.liveAt).toTimeString().substr(0, 8);
      if (age > 3000) why = "Last update " + at + ", " + Math.round(age / 1000) + " s ago. The prices on this screen are old.";
      else if (S.live && S.live.live === false && S.wasLive) why = "The market data feed is reconnecting. The prices on this screen are old.";
      if (S.live && S.live.live && age < 3000) S.wasLive = true;
    }
    box.hidden = !why; setText("staleText", why);
  }
  setInterval(function () { safely(watchFresh); }, 500);

  function renderLive() {
    var d = S.live; if (!d) return;
    fxPrice(d.last); renderBar(); renderBattle(); renderDom(); chartMeta();
    var ib = /Interactive Brokers/.test(d.source || ""), lag = d.lag_ms == null ? "" : ib && d.lag_ms < 1000 ? " · under 1 s behind the exchange"
      : " · " + Math.max(0, Math.round(d.lag_ms)) + " ms behind the exchange";
    setText("liveMeta", (d.live ? "real time" : "catching up") + lag + " · " + (d.source || ""));
    var f = d.forming, bar = $("liveBar"); bar.textContent = "";
    var add = function (text, cls) { var e = el("span", cls, text); bar.appendChild(e); return e; };
    add((d.contract || "") + "  " + (d.last > 0 ? fmt(d.last) : "no trade yet")).style.fontWeight = "600";
    if (d.bid != null && d.ask != null) add("bid " + fmt(d.bid) + " × " + fmt(d.bid_size, 0) + "  |  " + fmt(d.ask) + " × " + fmt(d.ask_size, 0) + " offer");
    if (f) {
      add("candle " + hhmm(f.time) + "  O " + fmt(f.open) + " H " + fmt(f.high) + " L " + fmt(f.low) + " C " + fmt(f.close));
      add("Δ " + signed(f.delta), f.delta >= 0 ? "pos" : "neg");
      add("vol " + fmt(f.volume, 0) + (f.big_buys || f.big_sells ? "  big " + f.big_buys + "↑ " + f.big_sells + "↓" : ""));
      add("closes in " + Math.max(0, Math.round(f.closes_in_s)) + " s");
    }
    renderHeat(); renderChart();
    if (S.fpLive && S.tab === "candle") renderLiveFootprint();
  }

  /** Contracts a second over the last 3 s: the pace of the tape (also what the forming candle breathes with). */
  function pace() {
    var f = S.live && S.live.forming, now = S.live && S.live.t; if (!f || !now) return 0;
    var P = S.pace = S.pace || []; if (P.length && P[P.length - 1].c !== f.time) P.length = 0;
    if (!P.length || P[P.length - 1].t !== now) P.push({ t: now, v: f.volume, c: f.time });
    while (P.length > 2 && now - P[0].t > 3000) P.shift();
    var dt = (now - P[0].t) / 1000; return dt > 0.4 ? Math.max(0, (f.volume - P[0].v) / dt) : 0;
  }

  /** The forming candle as Fabio's battle of orders: who is hitting, how hard, and whether price answers. No verdict: Laya's job. */
  function renderBattle() {
    var f = S.live && S.live.forming; if (!f) return;
    var s = 0, b = 0; (f.rows || []).forEach(function (r) { s += r[1]; b += r[2]; });
    var tot = s + b, ps = tot ? s / tot * 100 : 50, r = f.high - f.low, up = f.close - f.open;
    setText("battleFor", hhmm(f.time) + " candle, forming");
    $("btSell").style.width = Math.max(12, Math.min(88, ps)).toFixed(1) + "%";
    setText("btSell", fmt(s, 0) + " sold"); setText("btBuy", fmt(b, 0) + " bought");
    setText("btDelta", signed(f.delta)); $("btDelta").className = f.delta >= 0 ? "pos" : "neg";
    setText("btVol", fmt(f.volume, 0)); setText("btPace", fmt(pace(), 0));
    setText("btPos", r > 0 ? Math.round((f.close - f.low) / r * 100) + "%" : "-"); setText("btRange", fmt(r) + " pts");
    setText("btBig", (f.big_buys || 0) + " ↑  " + (f.big_sells || 0) + " ↓");
    setText("btRead", battleRead(f.delta, up, usualCandle(CH.list.map(closedBar))));
  }
  /** What a usual candle does, over the engine's window: the last 20 closed candles with order flow (null with fewer than 5). */
  function usualCandle(bars) {
    var d = 0, m = 0, n = 0;
    for (var i = bars.length - 1; i >= 0 && n < 20; i--) { if (bars[i].d == null) continue; d += Math.abs(bars[i].d); m += Math.abs(bars[i].c - bars[i].o); n++; }
    return n >= 5 && d > 0 && m > 0 ? { delta: d / n, move: m / n } : null;
  }
  /** Effort and result of the forming candle in one sentence. Effort: its delta against a usual candle's (under a quarter of
   *  one, nobody pushes). Result: the move from the open; under half the usual move for that effort is little. */
  function battleRead(delta, up, usual) {
    var who = delta > 0 ? "Buyers" : "Sellers", way = delta > 0 ? up : -up, pts = signed(up, 2) + " points from the open.";
    if (!usual) return (delta ? who + " ahead so far, " : "Even so far, ") + pts;
    var effort = Math.abs(delta) / usual.delta, result = way / usual.move;
    if (effort < 0.25) return "Even so far: no side is pushing (a usual candle ends " + fmt(usual.delta, 0) + " contracts to one side).";
    return who + " push (" + effort.toFixed(1) + "× a usual candle's delta) " + (way <= 0 ? "but price does not follow: " + pts + " Effort without result."
      : result < effort / 2 ? "but price moves little for it: " + pts + " Effort with little result." : "and price goes their way: " + pts + " Effort with result.");
  }

  // ------------------------------------------------------------------ order book ladder and big trades
  /** The resting orders now: the 10-a-second book, or the last heatmap column on older feeds. */
  function bookNow() {
    var d = S.live; if (!d) return null;
    if (d.book && (d.book.b.length || d.book.a.length)) return d.book;
    var h = S.heat[S.heat.length - 1]; return h && d.t - h.t < 5000 ? { b: h.b || [], a: h.a || [] } : null;
  }
  function renderDom() {
    var bk = bookNow(), side = $("book"), cv = $("dom");
    side.hidden = !(bk && CH.book); if (side.hidden) { cv.dataset.levels = "0"; return; }
    var dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight; if (!W || !H) return;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    var g = cv.getContext("2d"), T = theme(); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
    var asks = bk.a.slice(0, 10), bids = bk.b.slice(0, 10), all = asks.concat(bids), max = 1, sum = 0;
    all.forEach(function (l) { max = Math.max(max, l[1]); sum += l[1]; });
    var avg = all.length ? sum / all.length : 0, mid = 30, rh = (H - mid) / 20, y0 = 10 * rh, prev = S.domPrev || {}, next = {}, nowT = Date.now(), fx = S.domFx = S.domFx || {};
    g.textBaseline = "middle"; g.font = "500 11.5px " + T.mono;
    var row = function (l, y, ask) {
      var key = (ask ? "a" : "b") + l[0], p = prev[key]; next[key] = l[1];
      if (p != null && Math.abs(l[1] - p) >= Math.max(3, p * 0.3)) fx[key] = { t: nowT, up: l[1] > p };
      var c = ask ? T.sell : T.buy, w = (W - 6) * Math.sqrt(l[1] / max), wall = l[1] >= 2 * avg, fl = fx[key] && nowT - fx[key].t < 450 ? 1 - (nowT - fx[key].t) / 450 : 0;
      var gr = g.createLinearGradient(W - w, 0, W, 0); gr.addColorStop(0, rgba(wall ? T.accent.base : c.base, .1)); gr.addColorStop(1, rgba(wall ? T.accent.base : c.base, .5));
      g.fillStyle = gr; g.fillRect(W - w, y + 1, w, rh - 2);
      g.fillStyle = rgba("#ffffff", .1); g.fillRect(W - w, y + 1, w, 1);
      if (fl) { g.fillStyle = rgba(fx[key].up ? T.ink : c.base, .28 * fl); g.fillRect(0, y + 1, W, rh - 2); }
      g.textAlign = "left"; g.fillStyle = c.base; g.fillText(fmt(l[0]), 9, y + rh / 2 + 0.5);
      g.textAlign = "right"; g.fillStyle = wall && !T.light ? T.accent.base : T.ink; g.font = (wall ? "600" : "500") + " 11.5px " + T.mono; g.fillText(fmt(l[1], 0), W - 8, y + rh / 2 + 0.5); g.font = "500 11.5px " + T.mono;
    };
    asks.forEach(function (l, i) { row(l, y0 - (i + 1) * rh, true); });
    bids.forEach(function (l, i) { row(l, y0 + mid + i * rh, false); });
    S.domPrev = next; Object.keys(fx).forEach(function (k) { if (nowT - fx[k].t > 1000) delete fx[k]; });
    var last = S.live.last, dir = last >= (S.domLast == null ? last : S.domLast); if (last !== S.domLast) { S.domDir = dir; S.domLast = last; }
    var lc = S.domDir === false ? T.sell : T.buy;
    g.fillStyle = rgba(lc.base, .16); g.fillRect(0, y0, W, mid); g.fillStyle = lc.base; g.fillRect(0, y0, 3, mid);
    g.textAlign = "left"; g.font = "600 15px " + T.mono; g.fillText(fmt(last), 9, y0 + mid / 2 + 1);
    var sp = asks.length && bids.length ? Math.round((asks[0][0] - bids[0][0]) / (S.live.tick || 0.25)) : null;
    g.textAlign = "right"; g.font = "500 10px " + T.mono; g.fillStyle = T.muted; if (sp != null) g.fillText(sp + (sp === 1 ? " tick" : " ticks"), W - 8, y0 + mid / 2 + 1);
    var bs = bids.reduce(function (a, l) { return a + l[1]; }, 0);
    setText("domMeta", sum ? "bids " + Math.round(bs / sum * 100) + "%" : "");
    cv.dataset.levels = String(all.length); cv.dataset.rows = all.map(function (l) { return l[0] + "x" + l[1]; }).join(" "); cv.dataset.bid = bids.length ? String(bids[0][0]) : ""; cv.dataset.ask = asks.length ? String(asks[0][0]) : "";
  }
  /** The last 40 big trades: the live ones with their second, older ones from the closed candles (their candle's time). */
  function renderBigs(fresh) {
    exOffset(); var ol = $("bigs"), newest = {}, from = S.bigs.length && CH.off != null ? S.bigs[0][0] - CH.off : Infinity, tf = chartTf(), seen = {}, rows = [], old = [];
    var key = function (p, q, side) { return p + "|" + q + "|" + side; };
    fresh.forEach(function (b) { newest[b[4]] = 1; });
    S.bigs.forEach(function (b) { var k = key(b[1], b[2], b[3]); seen[k] = (seen[k] || 0) + 1; });
    S.bigs.slice(-40).forEach(function (b) { rows.push([CH.off != null ? new Date(b[0] - CH.off).toISOString().substr(11, 8) : new Date(b[0]).toTimeString().substr(0, 8), b[1], b[2], b[3], newest[b[4]]]); });
    for (var i = CH.list.length - 1; i >= 0 && rows.length + old.length < 40; i--) {
      var c = CH.list[i], t0 = exMs(c.time); if (t0 >= from) continue;                         // this candle is all live already
      (c.big_trades || []).slice().reverse().forEach(function (t) {
        var k = key(t[0], t[1], t[2]); if (t0 + tf > from && seen[k]) { seen[k]--; return; }   // the live list started inside this candle: count nothing twice
        old.push([hhmm(c.time), t[0], t[1], t[2]]);
      });
    }
    rows = old.reverse().concat(rows).slice(-40).reverse();
    if (!changed("bigs", rows)) return;
    ol.textContent = "";
    rows.forEach(function (r) {
      var li = el("li", (r[3] === "B" ? "b" : r[3] === "A" ? "s" : "") + (r[4] ? " fresh" : "")); li.appendChild(el("span", null, r[0])); li.appendChild(el("span", null, fmt(r[1]))); li.appendChild(el("b", null, fmt(r[2], 0)));
      li.title = fmt(r[2], 0) + " contracts " + (r[3] === "B" ? "bought at the offer" : r[3] === "A" ? "sold at the bid" : "") + " at " + fmt(r[1]); ol.appendChild(li);
    });
    if (!rows.length) ol.appendChild(el("li", "empty", "None yet."));
    if (S.live && S.live.big_trade_min) setText("bigsMeta", "≥ " + S.live.big_trade_min);
  }

  /** The forming candle's footprint, in the same table as the closed candles, on the same rows the engine uses. */
  function renderLiveFootprint() {
    var f = S.live && S.live.forming, box = $("footprint");
    if (!f || !f.rows) return;
    var tick = S.live.tick || 0.25, tpr = S.live.row_ticks || 1, rows = groupRows(f.rows, tick, tpr), imb = imbalances(rows, tick, tpr), poc = null, best = -1, keep = $("footprint").parentNode.parentNode.scrollTop;
    rows.forEach(function (r) { if (r[1] + r[2] > best) { best = r[1] + r[2]; poc = r[0]; } });
    $("fpFor").textContent = "live " + hhmm(f.time) + " candle, 10 updates a second";
    S.sig = S.sig || {}; S.sig.fp = "live"; box.textContent = "";
    box.appendChild(footprintTable(rows, imb, poc, false));
    box.appendChild(el("p", "muted", "forming candle · Δ " + signed(f.delta) + " · " + rowNote(tpr) + " · bright: diagonal imbalance ≥ 3:1 · gold: point of control so far"));
    $("footprint").parentNode.parentNode.scrollTop = keep;
  }

  // ------------------------------------------------------------------ heatmap: resting size as colour, thin to heavy
  // black, blue, white, yellow, orange, red. The scale follows the sizes of the last 10 minutes (their 97th percentile = red).
  var HEAT_DARK = [[0, 4, 10, 26, 0], [.10, 10, 30, 84, .5], [.26, 24, 84, 190, .74], [.42, 92, 170, 250, .86], [.55, 236, 244, 255, .92], [.68, 255, 230, 92, .95], [.83, 255, 142, 28, .98], [1, 244, 30, 36, 1]];
  var HEAT_LIGHT = [[0, 176, 200, 236, 0], [.10, 176, 202, 240, .45], [.26, 116, 166, 232, .62], [.42, 44, 108, 206, .74], [.55, 42, 62, 150, .8], [.70, 146, 52, 146, .88], [.85, 232, 88, 40, .95], [1, 210, 14, 30, 1]];
  function heatLut() {
    var light = document.documentElement.getAttribute("data-theme") === "light", key = light ? "l" : "d";
    if (S.lut && S.lut.key === key) return S.lut;
    var st = light ? HEAT_LIGHT : HEAT_DARK, a = new Uint8ClampedArray(1024), css = [];
    for (var i = 0; i < 256; i++) {
      var t = i / 255, k = 1; while (k < st.length - 1 && st[k][0] < t) k++;
      var p = st[k - 1], q = st[k], f = (t - p[0]) / (q[0] - p[0]);
      for (var c = 0; c < 3; c++) a[i * 4 + c] = p[c + 1] + (q[c + 1] - p[c + 1]) * f;
      a[i * 4 + 3] = 255 * (p[4] + (q[4] - p[4]) * f);
    }
    st.forEach(function (s) { css.push("rgba(" + s[1] + "," + s[2] + "," + s[3] + "," + s[4] + ") " + Math.round(s[0] * 100) + "%"); });
    $("heatScale").hidden = false; $("heatScale").querySelector("i").style.background = "linear-gradient(90deg," + css.join(",") + ")";
    return (S.lut = { key: key, a: a });
  }
  /** The size that counts as "heaviest" (red). Moves only when the market's sizes really changed, so colours do not flicker. */
  function heatTop() {
    if (S.topRev === S.heatRev && S.heatTop) return S.heatTop;
    S.topRev = S.heatRev; var z = [];
    S.heat.slice(-600).forEach(function (c) { (c.b || []).forEach(function (l) { z.push(l[1]); }); (c.a || []).forEach(function (l) { z.push(l[1]); }); });
    z.sort(function (a, b) { return a - b; });
    var top = z[Math.floor(z.length * 0.97)] || 1;
    if (!S.heatTop || Math.abs(top - S.heatTop) > S.heatTop * 0.18) { S.heatTop = top; S.topGen = (S.topGen || 0) + 1; }
    return S.heatTop;
  }
  /**
   * The book as a picture: one pixel per time step and tick, coloured by the resting size (the average when several seconds
   * share a step). A missing second repeats the one before; a longer gap stays empty: nothing was recorded there.
   * t0: unix ms of the left edge, step: ms per pixel, w: pixels.
   */
  function heatImage(cols, t0, step, w, tick) {
    var lo = Infinity, hi = -Infinity, see = function (l) { if (l[0] < lo) lo = l[0]; if (l[0] > hi) hi = l[0]; };
    cols.forEach(function (c) { (c.b || []).forEach(see); (c.a || []).forEach(see); });
    if (!isFinite(lo) || w < 1) return null;
    var h = Math.round((hi - lo) / tick) + 1; if (h > 6000) return null;
    var sum = new Float32Array(w * h), cnt = new Uint16Array(w), lastX = Math.floor((cols[cols.length - 1].t - t0) / step), hold = Math.ceil(4 * ((S.live && S.live.heat_ms) || 1000) / step);
    cols.forEach(function (c) {
      var x = Math.floor((c.t - t0) / step); if (x < 0 || x >= w) return; cnt[x]++;
      var put = function (l) { sum[Math.round((hi - l[0]) / tick) * w + x] += l[1]; }; (c.b || []).forEach(put); (c.a || []).forEach(put);
    });
    var cv = document.createElement("canvas"); cv.width = w; cv.height = h;
    var g = cv.getContext("2d"), im = g.createImageData(w, h), D = im.data, lut = heatLut().a, top = heatTop();
    for (var x = 0, src = -1; x < w && x <= lastX; x++) {
      if (cnt[x]) src = x; else if (src < 0 || x - src > hold) continue;
      for (var y = 0; y < h; y++) {
        var v = sum[y * w + src]; if (!v) continue;
        var k = Math.min(255, Math.round(255 * Math.pow(v / cnt[src] / top, 0.6))) * 4, o = (y * w + x) * 4; D[o] = lut[k]; D[o + 1] = lut[k + 1]; D[o + 2] = lut[k + 2]; D[o + 3] = lut[k + 3];
      }
    }
    g.putImageData(im, 0, 0);
    return { cv: cv, hi: hi, lo: lo, w: w, h: h };
  }

  /** The book second by second: every resting level coloured by size, the traded price, big trades, and what was bought and sold each second. */
  function renderHeat() {
    var cv = $("heat"); if (!cv || $("livePanel").hidden) return;
    var s = sized(cv); if (!s) return;
    var T = theme(), g = s.g, W = s.W, H = s.H, tick = (S.live && S.live.tick) || 0.25, step = (S.live && S.live.heat_ms) || 1000, now = (S.live && S.live.t) || Date.now(), span = S.heatWin * 60000;
    var cols = S.liveShown ? S.heat.filter(function (c) { return c.t >= now - span; }) : [];
    if (!cols.length) {
      g.fillStyle = T.muted; g.font = "500 13px " + T.body; g.fillText(S.mode === "live" && S.liveShown ? "Waiting for the order book." : "The heatmap needs the live feed (Interactive Brokers or Databento).", 14, 26); cv.dataset.cols = "0"; return;
    }
    span = Math.max(60000, Math.min(span, now - cols[0].t + 2000));                        // fill the width until the window is full
    var t0 = cols[0].t, key = [S.heatWin, S.heatRev, S.topGen, heatLut().key].join();
    if (!S.hp || S.hp.key !== key) S.hp = { key: key, t0: t0, im: heatImage(cols, t0, step, Math.min(3000, Math.floor((cols[cols.length - 1].t - t0) / step) + 1), tick) };
    var im = S.hp.im; if (!im) return;
    var R = 104, TB = 20, DH = H > 260 ? 46 : 30, W1 = W - R, H1 = H - TB - DH, lo = im.lo - 2 * tick, hi = im.hi + 2 * tick, rh = H1 / ((hi - lo) / tick + 1), off = exOffset();
    var x = function (t) { return (t - (now - span)) / span * W1; }, y = function (p) { return (hi - p) / tick * rh + rh / 2; };
    g.save(); g.beginPath(); g.rect(0, 0, W1, H1); g.clip();
    g.imageSmoothingEnabled = rh < 2; g.imageSmoothingQuality = "high";
    g.drawImage(im.cv, x(S.hp.t0), y(im.hi) - rh / 2, im.w * step / span * W1, im.h * rh); g.imageSmoothingEnabled = true;
    // the candles' edges, and the levels in view
    if (off != null) { var tf = chartTf(); g.strokeStyle = rgba(T.ink, 0.16); for (var t = Math.ceil((now - span - off) / tf) * tf + off; t < now; t += tf) { var xt = Math.round(x(t)) + 0.5; g.beginPath(); g.moveTo(xt, 0); g.lineTo(xt, H1); g.stroke(); } }
    var lv = chartLevels(), vw = (liveMap().vwap || {}).vwap; if (CH.ly.vwap && vw && S.live.rth !== false) lv.push({ p: vw, col: "watch", label: "VWAP", dash: [6, 4], w: 1.6 });
    lv = lv.filter(function (l) { return l.p >= lo && l.p <= hi; });
    lv.forEach(function (l) { g.strokeStyle = T.tone(l.col); g.lineWidth = l.w; g.setLineDash(l.dash.length ? l.dash : [6, 4]); hline(g, 0, W1, y(l.p)); }); g.setLineDash([]); g.lineWidth = 1;
    // the traded price; dots where a burst traded (bigger = more; colour = the more aggressive side)
    var vmax = 1; cols.forEach(function (c) { vmax = Math.max(vmax, (c.bv || 0) + (c.sv || 0)); });
    [[T.light ? "rgba(255,255,255,.92)" : "rgba(0,0,0,.8)", 4.5], [T.light ? "#0b1424" : "#ffffff", 1.8]].forEach(function (q) {
      g.strokeStyle = q[0]; g.lineWidth = q[1]; g.lineJoin = "round"; g.beginPath(); var on = false;
      cols.forEach(function (c) { if (!c.px) return; if (on) g.lineTo(x(c.t), y(c.px)); else { g.moveTo(x(c.t), y(c.px)); on = true; } });
      if (S.live && S.live.last > 0) g.lineTo(W1, y(S.live.last)); g.stroke();
    });
    g.lineWidth = 1;
    cols.forEach(function (c) { var v = (c.bv || 0) + (c.sv || 0); if (!c.px || v < vmax * 0.18) return; g.fillStyle = rgba((c.bv >= c.sv ? T.buy : T.sell).base, 0.8); g.beginPath(); g.arc(x(c.t), y(c.px), 1.5 + 4 * Math.sqrt(v / vmax), 0, 6.2832); g.fill(); });
    var bmax = 1, big = S.bigs.filter(function (b) { return b[0] >= now - span && b[1] >= lo && b[1] <= hi; }); big.forEach(function (b) { bmax = Math.max(bmax, b[2]); });
    spheres(g, big.sort(function (a, b) { return b[2] - a[2]; }).map(function (b) { return [x(b[0]), y(b[1]), 6 + 15 * Math.sqrt(b[2] / bmax), b[3], short(b[2])]; }));
    g.restore();
    // contracts bought (up) and sold (down) each second
    var m = H1 + DH / 2, dm = 1, cw = Math.max(1, step / span * W1 * 0.8); cols.forEach(function (c) { dm = Math.max(dm, c.bv || 0, c.sv || 0); });
    g.fillStyle = T.line; g.fillRect(0, H1, W1, 1); g.fillRect(0, m, W1, 1);
    cols.forEach(function (c) { var xx = x(c.t), k = DH / 2 - 3; if (xx > W1) return; g.fillStyle = T.buy.base; g.fillRect(xx, m - k * Math.sqrt((c.bv || 0) / dm), cw, k * Math.sqrt((c.bv || 0) / dm)); g.fillStyle = T.sell.base; g.fillRect(xx, m + 1, cw, k * Math.sqrt((c.sv || 0) / dm)); });
    // time and price scales, with the level names
    g.fillStyle = T.panel2; g.fillRect(0, H - TB, W, TB); g.fillRect(W1, 0, R, H); g.fillStyle = T.line; g.fillRect(0, H - TB, W, 1); g.fillRect(W1, 0, 1, H);
    g.font = "500 10.5px " + T.mono; g.fillStyle = T.muted; g.textAlign = "center"; g.textBaseline = "middle"; var every = [15, 30, 60, 120, 300, 600].filter(function (q) { return q * 1000 / span * W1 >= 78; })[0] || 900, clock = function (t2) { return off != null ? new Date(t2 - off).toISOString().substr(11, 8) : new Date(t2).toTimeString().substr(0, 8); };
    for (var tt = Math.ceil((now - span) / 1000 / every) * every * 1000; tt < now; tt += every * 1000) { var xx = x(tt); if (xx > 30 && xx < W1 - 26) g.fillText(every < 60 ? clock(tt) : clock(tt).substr(0, 5), xx, H - TB / 2 + 0.5); }
    g.textAlign = "left"; g.font = "500 10px " + T.body; g.fillText("bought / sold", W1 + 8, H1 + DH / 2 - 6); g.fillText("each second", W1 + 8, H1 + DH / 2 + 7);
    var items = lv.map(function (l) { return { y: y(l.p), h: 14, c: T.tone(l.col), name: l.label, price: fmt(l.p) }; }), last = S.live && S.live.last > 0 ? S.live.last : null; if (last && last >= lo && last <= hi) items.push({ y: y(last), h: 20, wt: 1e6, last: true });
    spread(items, 0, H1);
    g.font = "500 11px " + T.mono; g.fillStyle = T.muted; for (var ev = Math.max(1, Math.ceil(19 / rh)) * tick, p = Math.ceil(lo / ev) * ev; p <= hi; p += ev) if (!items.some(function (q) { return y(p) > q.top - 7 && y(p) < q.top + q.h + 7; }) && y(p) > 7 && y(p) < H1 - 6) g.fillText(fmt(p), W1 + 8, y(p) + 0.5);
    items.forEach(function (q) {
      var c = q.top + q.h / 2; if (q.last) { var lc = S.domDir === false ? T.sell : T.buy; g.fillStyle = lc.base; g.fillRect(W1 + 1, q.top, R - 1, q.h); g.fillStyle = T.light ? "#ffffff" : "#03110c"; g.font = "600 13px " + T.mono; g.fillText(fmt(last), W1 + 12, c + 0.5); return; }
      g.fillStyle = rgba(q.c, 0.17); g.fillRect(W1 + 7, q.top + 0.5, R - 8, q.h - 1); g.fillStyle = q.c; g.fillRect(W1 + 7, q.top + 0.5, 2, q.h - 1); g.font = "600 9.5px " + T.body; g.fillText(q.name, W1 + 12, c + 0.5); g.font = "500 10.5px " + T.mono; g.textAlign = "right"; g.fillStyle = T.ink; g.fillText(q.price, W - 4, c + 0.5); g.textAlign = "left";
    });
    // under the cursor: what rested at that price at that moment
    var at = S.heatAt; if (at && at.x < W1 && at.y < H1) {
      var th = now - span + at.x / W1 * span, ph = Math.round((hi - (at.y - rh / 2) / rh * tick) / tick) * tick, best = null; cols.forEach(function (c) { if (!best || Math.abs(c.t - th) < Math.abs(best.t - th)) best = c; });
      var find = function (ls) { for (var i = 0; ls && i < ls.length; i++) if (Math.abs(ls[i][0] - ph) < tick / 2) return ls[i][1]; return null; }, bq = find(best.b), aq = find(best.a);
      var tx = fmt(ph) + "  " + (bq != null ? fmt(bq, 0) + " bid" : aq != null ? fmt(aq, 0) + " offered" : "nothing in the book") + "  " + clock(best.t);
      g.strokeStyle = T.muted; g.setLineDash([4, 4]); hline(g, 0, W1, at.y); g.beginPath(); g.moveTo(Math.round(at.x) + 0.5, 0); g.lineTo(Math.round(at.x) + 0.5, H1); g.stroke(); g.setLineDash([]);
      g.font = "600 11.5px " + T.mono; var tw = g.measureText(tx).width + 16, bx = Math.min(W1 - tw - 4, at.x + 12), by = at.y > 34 ? at.y - 28 : at.y + 10; g.fillStyle = T.panel; g.fillRect(bx, by, tw, 21); g.strokeStyle = T.line; g.strokeRect(bx + 0.5, by + 0.5, tw, 21); g.fillStyle = T.ink; g.fillText(tx, bx + 8, by + 11);
    }
    g.textBaseline = "alphabetic"; cv.dataset.cols = String(cols.length); cv.dataset.drawn = String(Date.now()); cv.dataset.spheres = String(big.length);
  }
