  // ------------------------------------------------------------------ drawing the chart
  // Rules: every price is drawn where it is. Depth, light and shadow lie outside the front face of a candle, whose edges are
  // exactly its open, close, high and low. The picture always shows the newest snapshot at once; motion (60-fx.js) is only
  // ever added on top of it.
  function chartQueue() {
    if (CH.queued) return; CH.queued = true;
    (window.requestAnimationFrame || setTimeout)(function () { CH.queued = false; chartPaint(); });
  }
  function renderChart() { chartQueue(); }
  function chartPaint() {
    try { drawChart(); if (CH.failed) { CH.failed = false; $("chart").dataset.error = ""; } }
    catch (e) {                                                                      // never a silently frozen picture
      CH.failed = true; (S.sig = S.sig || {}).hud = null; $("chart").dataset.error = String(e && e.message); setText("hud", "The chart could not be drawn: " + (e && e.message) + ". The Map and Candle tabs still show the numbers.");
      setTimeout(function () { throw e; }, 0);
    }
  }
  function sized(cv) {
    var dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight; if (!W || !H) return null;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    var g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H); g.globalAlpha = 1; g.textAlign = "left"; g.textBaseline = "alphabetic";
    return { g: g, W: W, H: H, dpr: dpr };
  }
  function short(n) { var a = Math.abs(n); return a >= 99950 ? Math.round(n / 1000) + "k" : a >= 10000 ? (n / 1000).toFixed(1) + "k" : String(Math.round(n)); }
  function hline(g, x0, x1, yy) { yy = Math.round(yy) + 0.5; g.beginPath(); g.moveTo(x0, yy); g.lineTo(x1, yy); g.stroke(); }

  /** Labels on the price scale: as close to their price as they fit, without covering each other. wt: how firmly one holds its place. */
  function spread(items, top, bot) {
    items.sort(function (a, b) { return a.y - b.y; });
    var bl = [];
    items.forEach(function (it) {
      bl.push({ items: [it], w: it.wt || 1, h: it.h, pos: it.y - (it.at == null ? it.h / 2 : it.at) });
      while (bl.length > 1) {
        var q = bl[bl.length - 1], p = bl[bl.length - 2]; if (p.pos + p.h <= q.pos) break;
        p.pos = (p.pos * p.w + (q.pos - p.h) * q.w) / (p.w + q.w); p.w += q.w; p.h += q.h; p.items = p.items.concat(q.items); bl.pop();
      }
    });
    var i, edge = top; for (i = 0; i < bl.length; i++) { bl[i].pos = Math.max(bl[i].pos, edge); edge = bl[i].pos + bl[i].h; }
    edge = bot; for (i = bl.length - 1; i >= 0; i--) { bl[i].pos = Math.min(bl[i].pos, edge - bl[i].h); edge = bl[i].pos; }
    bl.forEach(function (b) { var at = b.pos; b.items.forEach(function (it) { it.top = at; at += it.h; }); });
    return items;
  }

  function drawChart() {
    var cv = $("chart"); if (!cv) return;
    var s = sized(cv); if (!s) return;
    var t0draw = performance.now(), T = theme(), g = s.g, bars = chartBars(), n = bars.length, D = cv.dataset, ly = CH.ly, i;
    D.candles = String(n); D.forming = String(!!(n && bars[n - 1].forming)); D.heat = "0"; D.bubbles = "0"; D.footprint = "0"; D.mini = "0";
    if (!n) { CH.geo = null; g.fillStyle = T.muted; g.font = "500 13px " + T.body; g.fillText(S.mode === "live" ? "Waiting for the first candle." : "No candles yet.", 16, 30); (S.sig = S.sig || {}).hud = null; setText("hud", ""); fxQueue(); return; }

    // Scrolled back, the view stays on the same candles, found by their time: whatever closes, is fetched again or drops off
    // the old end. Following the market, the chart slides on by one candle.
    var at = CH.at, k = n - 1, move;
    if (at && at.shift > 0.5) { while (k > 0 && bars[k].ms > at.ms) k--; move = bars[k].ms === at.ms ? n - 1 - k - at.back : 0; CH.shift += move; if (CH.drag) CH.drag.shift += move; }
    else if (at && n > 1 && bars[n - 2].ms === at.newest) fxNewCandle();

    // ---- layout, bottom up: time scale, order-flow stats, CVD, volume, prices
    var F = { g: g, T: T, W: s.W, H: s.H, dpr: s.dpr, cv: cv, bars: bars, n: n, slot: CH.slot, AX: 104, TB: 22, TOP: 46 }, tall = s.H > 430, slot = F.slot;
    F.statRows = ly.stats ? (slot >= 38 && tall ? 4 : 1) : 0; F.statH = F.statRows > 1 ? F.statRows * 15 + 3 : F.statRows ? 13 : 0;
    F.cvdH = ly.cvd && tall ? Math.max(44, Math.min(92, Math.round(s.H * 0.105))) : 0;
    F.volH = ly.vol || (ly.cvd && !tall) ? Math.max(42, Math.min(104, Math.round(s.H * 0.125))) : 0;
    F.plotW = s.W - F.AX; F.statT = s.H - F.TB - F.statH; F.cvdT = F.statT - F.cvdH; F.volT = F.cvdT - F.volH; F.plotB = F.volT - 4; F.plotH = Math.max(40, F.plotB - F.TOP);
    F.profW = ly.profile ? Math.min(132, Math.round(F.plotW * 0.14)) : 0;
    F.rpad = Math.max(48, slot * 1.6, slot / 2 + F.profW * 0.92);
    CH.shift = Math.max(-Math.floor((F.plotW * 0.6) / slot), Math.min(n - 3, CH.shift));             // candles back in time (negative: room to the right)
    k = Math.max(0, Math.min(n - 1, Math.round(n - 1 - CH.shift))); CH.at = { ms: bars[k].ms, back: n - 1 - k, shift: CH.shift, newest: bars[n - 1].ms };
    var slide = fxSlide() * slot, plotW = F.plotW, i0 = Math.max(0, Math.floor(n - 1 - CH.shift - (plotW - F.rpad) / slot) - 1), i1 = Math.min(n - 1, Math.ceil(n - 1 - CH.shift + F.rpad / slot) + 1);
    F.xc = function (k) { return plotW - F.rpad - (n - 1 - k - CH.shift) * slot + slide; }; F.i0 = i0; F.i1 = i1;
    F.fp = ly.fp && slot >= FP_SLOT; F.mini = ly.fp && !F.fp && slot >= MINI_SLOT;
    F.bw = slot < 4 ? 1 : F.fp ? 7 : F.mini ? Math.max(8, Math.round(slot * 0.3)) : Math.max(2, Math.min(26, Math.round(slot * (slot < 9 ? 0.7 : 0.6))));
    F.cx = function (k) { return F.fp ? F.xc(k) - slot / 2 + 9 : F.mini ? F.xc(k) - slot / 2 + 4 + F.bw / 2 : F.xc(k); };   // the candle's own centre

    // ---- price range: the visible candles, and the levels near them
    var lo = Infinity, hi = -Infinity;
    for (i = i0; i <= i1; i++) { lo = Math.min(lo, bars[i].l); hi = Math.max(hi, bars[i].h); }
    if (!isFinite(lo)) { lo = bars[n - 1].l; hi = bars[n - 1].h; }
    if (F.fp) { var fr = footprintRange(F, i0, i1); lo = fr[0]; hi = fr[1]; }
    var levels = F.levels = chartLevels(), span0 = Math.max(hi - lo, CH.tick * 8), near = F.fp ? 0 : span0 * 0.3;
    D.levels = JSON.stringify(levels.map(function (l) { return [l.label, l.p]; }));             // the lines drawn (checked by the tests)
    var lo0 = lo, hi0 = hi; levels.forEach(function (l) { if (l.p > lo0 - near && l.p < hi0 + near) { lo = Math.min(lo, l.p); hi = Math.max(hi, l.p); } });
    var pad = Math.max((hi - lo) * 0.045, CH.tick * 2), mid = (hi + lo) / 2 + CH.yPan, half = ((hi - lo) / 2 + pad) * CH.yZoom;
    lo = mid - half; hi = mid + half; F.lo = lo; F.hi = hi;
    var TOP = F.TOP, plotH = F.plotH, y = F.y = function (p) { return TOP + (hi - p) / (hi - lo) * plotH; };
    F.pxTick = plotH / ((hi - lo) / CH.tick);

    // ---- where a unix-ms stamp falls: candle index and fraction of the candle
    var tf = F.tf = chartTf(), off = F.off = exOffset();
    F.locate = function (tms) {
      if (off == null) return null;
      var e = tms - off, a = 0, b = n - 1;
      if (e < bars[0].ms || e >= bars[n - 1].ms + tf) return null;
      while (a < b) { var m = (a + b + 1) >> 1; if (bars[m].ms <= e) a = m; else b = m - 1; }
      if (e >= bars[a].ms + tf) return null;
      return { i: a, x: F.xc(a) - slot / 2 + slot * (e - bars[a].ms) / tf };
    };
    // ---- one-point perspective: the vanishing point lies far to the upper right, so sides turn slightly as you scroll
    var gap = F.fp ? 5 : F.mini ? 6 : slot - F.bw, vx = plotW * 3, vy = -s.H * 1.5, k3 = CH.d3 && slot >= 7 ? Math.min(9, gap * 0.82) / vx : 0;
    F.k3 = k3; F.px = function (x) { return x + (vx - x) * k3; }; F.py = function (yy) { return yy + (vy - yy) * k3; };
    CH.geo = F;

    drawGrid(F);
    g.save(); g.beginPath(); g.rect(0, 0, plotW, F.plotB); g.clip();
    for (i = i0; i <= i1; i++) if (bars[i].seq === S.selected && !S.fpLive) { g.fillStyle = rgba(T.accent.base, 0.08); g.fillRect(F.xc(i) - slot / 2, 0, slot, F.plotB); }
    if (ly.heat) drawBook(F);
    drawLevels(F);
    drawProfile(F);
    drawLines(F, false);
    drawCandles(F);
    drawLines(F, true);
    drawMarks(F);
    if (ly.bubbles) drawBubbles(F);
    drawSignals(F);
    g.restore();
    drawPanes(F);
    drawScale(F);
    hud(F);
    D.drawMs = (performance.now() - t0draw).toFixed(1);                             // QA: cost of one frame
    D.liveT = String((S.live && S.live.t) || ""); D.drawnAt = String(Date.now());   // QA: which snapshot is on screen, and when
    D.lastTime = String(bars[n - 1].time); var v0 = Math.max(0, Math.min(n - 1, Math.round(n - 1 - CH.shift - (plotW - F.rpad) / slot))), v1 = Math.max(0, Math.min(n - 1, Math.round(n - 1 - CH.shift)));
    D.from = String(bars[v0].time); D.to = String(bars[v1].time); D.shift = CH.shift.toFixed(2); D.slot = slot.toFixed(1); fxQueue();
  }

  /**
   * Footprint view: as many of the newest candles as fit with rows of at most two engine rows (6 ticks on NQ), so effort can
   * be read. The picture holds still until the newest candle leaves it.
   */
  function footprintRange(F, i0, i1) {
    var b = F.bars, a = b[i1], t = CH.tick, cap = F.plotH / 13 * 2 * a.tpr * t, R = CH.fpRange, key = [F.plotH, a.tpr, F.slot, Math.round(CH.shift)].join();
    if (R && R.key === key && a.l >= R.lo && a.h <= R.hi && (R.hi - R.lo <= cap || R.one === a.time)) return [R.lo, R.hi];
    var lo = a.l, hi = a.h, one = null;
    if (hi - lo > cap) one = a.time;                                                 // one very wide candle: all of it, with taller rows
    else {
      for (var i = i1 - 1; i >= i0; i--) { var l = Math.min(lo, b[i].l), h = Math.max(hi, b[i].h); if (h - l > cap) break; lo = l; hi = h; }
      var room = (cap - (hi - lo)) / 2; lo -= room; hi += room;
    }
    CH.fpRange = { key: key, lo: lo, hi: hi, one: one }; return [lo, hi];
  }

  /** Minutes between two times on the axis: round ones as on a clock (10:00, 10:30), at least 84 px apart. */
  function clockStep(tf, slot) { return [1, 2, 3, 5, 10, 15, 30, 60, 120, 240].filter(function (m) { return m % tf === 0 && m / tf * slot >= 84; })[0] || Math.ceil(84 / slot) * tf; }
  function onClock(b, every) { var t = String(b.time); return (+t.substr(11, 2) * 60 + +t.substr(14, 2)) % every === 0; }
  function drawGrid(F) {
    var g = F.g, T = F.T, raw = (F.hi - F.lo) * 52 / F.plotH, mag = Math.pow(10, Math.floor(Math.log10(raw))), step = [1, 2, 2.5, 5, 10].map(function (m) { return m * mag; }).filter(function (s) { return s >= raw; })[0] || raw;
    F.step = step = Math.max(CH.tick, Math.round(step / CH.tick) * CH.tick); F.every = clockStep(Math.max(1, Math.round(chartTf() / 60000)), F.slot);
    g.strokeStyle = T.line; g.lineWidth = 1; g.globalAlpha = 0.6;
    for (var p = Math.ceil(F.lo / step) * step; p <= F.hi; p += step) hline(g, 0, F.plotW, F.y(p));
    for (var i = F.i0; i <= F.i1; i++) {
      var b = F.bars[i], brk = i > 0 && b.session && b.session !== F.bars[i - 1].session, x = Math.round(F.xc(i) - (brk ? F.slot / 2 : 0)) + 0.5;
      if (brk) { g.globalAlpha = 0.9; g.strokeStyle = T.faint; g.setLineDash([2, 5]); g.beginPath(); g.moveTo(x, 0); g.lineTo(x, F.H - F.TB); g.stroke(); g.setLineDash([]); g.globalAlpha = 0.6; g.strokeStyle = T.line; }   // a new session
      else if (onClock(b, F.every)) { g.beginPath(); g.moveTo(x, 0); g.lineTo(x, F.H - F.TB); g.stroke(); }
    }
    g.globalAlpha = 1;
  }

  // ---- 1. the resting book behind the candles: one small image per candle, kept until its data changes
  function drawBook(F) {
    if (!S.heat.length || F.off == null) return;
    var g = F.g, lut = heatLut(), top = heatTop(), steps = [8, 16, 32, 64, 128, 256].filter(function (w) { return w >= F.slot * F.dpr * 0.9; })[0] || 256, by = {}, N = 0;
    for (var k = S.heat.length - 1; k >= 0; k--) { var L = F.locate(S.heat[k].t); if (!L) continue; if (L.i < F.i0) break; if (L.i <= F.i1) (by[L.i] = by[L.i] || []).push(S.heat[k]); }
    var keep = {};
    g.imageSmoothingEnabled = F.pxTick < 3; g.imageSmoothingQuality = "high";
    Object.keys(by).forEach(function (i) {
      var cols = by[i].reverse(), b = F.bars[i], key = [b.time, cols.length, cols[cols.length - 1].t, steps, S.topGen, lut.key].join(), im = CH.heatImg && CH.heatImg[key];
      if (!im) im = heatImage(cols, b.ms + F.off, F.tf / steps, steps, CH.tick);
      if (!im) return;
      keep[key] = im; N += cols.length;
      g.drawImage(im.cv, F.xc(+i) - F.slot / 2, F.y(im.hi) - F.pxTick / 2, F.slot, im.h * F.pxTick);
    });
    CH.heatImg = keep; g.imageSmoothingEnabled = true; F.cv.dataset.heat = String(N); F.heatTopSize = top;
  }

  // ---- 2. prior value as a slab of light, and the levels. They are today's: faint over the days before, where they did not
  //    apply yet
  function drawLevels(F) {
    var g = F.g, T = F.T, pr = (S.state || {}).prior_session || {}, W = F.plotW, k = F.n - 1; while (k > 0 && F.bars[k - 1].session === F.bars[F.n - 1].session) k--;
    var xs = Math.max(0, F.xc(k) - F.slot / 2);
    if (CH.ly.value && pr.vah && pr.val) {
      var a = F.y(pr.vah), b = F.y(pr.val), v = g.createLinearGradient(0, a, 0, b); v.addColorStop(0, rgba(T.sell.base, 0.10)); v.addColorStop(0.16, rgba(T.accent.base, 0.05)); v.addColorStop(0.84, rgba(T.accent.base, 0.05)); v.addColorStop(1, rgba(T.buy.base, 0.10));
      if (xs > 0) { g.globalAlpha = 0.35; g.fillStyle = v; g.fillRect(0, a, Math.min(W, xs), b - a); g.globalAlpha = 1; }
      g.fillStyle = v; g.fillRect(xs, a, Math.max(0, W - xs), b - a);
    }
    F.levels.forEach(function (l) {
      if (l.p < F.lo || l.p > F.hi) return;
      var c = T.tone(l.col), x0 = l.kind === "node" ? Math.max(xs, W - Math.max(90, F.profW + 40)) : xs, solid = l.w > 1.5 && !l.dash.length;
      g.lineWidth = l.w; g.setLineDash(l.dash);
      if (l.kind !== "node" && xs > 0) { g.strokeStyle = rgba(c, 0.13); hline(g, 0, Math.min(W, xs), F.y(l.p)); }
      if (x0 >= W) return;
      var lg = g.createLinearGradient(x0, 0, W, 0); lg.addColorStop(0, rgba(c, solid ? 0.6 : 0.35)); lg.addColorStop(0.55, rgba(c, solid ? 0.8 : 0.6)); lg.addColorStop(1, rgba(c, 0.95));
      g.strokeStyle = lg; hline(g, x0, W, F.y(l.p));
    });
    g.setLineDash([]); g.lineWidth = 1;
  }

  // ---- 3. today's volume profile at the right, behind the candles, in the engine's value area
  function drawProfile(F) {
    var D = F.cv.dataset; D.profile = "0"; if (!CH.ly.profile) return;
    var P = sessionProfile(F.bars), g = F.g, T = F.T, prS = (S.state || {}).prior_session || {}, max = 0;
    // overnight the profile is the cash session that just ended, coloured with its value area (the prior session's)
    var dv = !P.eth ? (liveMap().developing_value || {}) : (!prS.session || prS.session === P.session ? prS : {});
    D.profileSession = String(P.session || ""); D.profileValue = P.eth ? "prior" : "developing";
    if (!P.rows.length) return;
    D.profile = String(P.rows.length);
    var ticks = Math.max(1, Math.round(P.bucket / CH.tick)), m = Math.max(1, Math.ceil(2.4 / (ticks * F.pxTick))), step = P.bucket * m, by = {};   // bars of at least 2.4 px
    P.rows.forEach(function (r) { var k = Math.floor(r[0] / step + 1e-6); by[k] = (by[k] || 0) + r[1]; });
    var ks = Object.keys(by).map(Number); ks.forEach(function (k) { max = Math.max(max, by[k]); }); if (!max) return;
    var h = Math.max(1, step / CH.tick * F.pxTick - (step / CH.tick * F.pxTick > 3 ? 1 : 0.2)), W = F.plotW, grad = function (c, a) { var q = g.createLinearGradient(W - F.profW, 0, W, 0); q.addColorStop(0, rgba(c, a)); q.addColorStop(1, rgba(c, a * 0.3)); return q; };
    var inV = grad(T.watch.base, T.light ? 0.5 : 0.62), out = grad(T.muted, T.light ? 0.42 : 0.4), poc = grad(T.accent.base, 0.95);
    ks.forEach(function (k) {
      var p = k * step, w = F.profW * by[k] / max, yt = F.y(p + step - CH.tick / 2); if (yt > F.plotB || yt + h < 0) return;
      var isPoc = dv.poc != null && dv.poc >= p - 1e-6 && dv.poc < p + step - 1e-6, inside = dv.vah != null && p <= dv.vah && p + step - CH.tick >= dv.val;
      g.fillStyle = isPoc ? poc : inside ? inV : out; g.fillRect(W - w, yt, w, h);
      if (CH.d3 && h > 2) { g.fillStyle = "rgba(255,255,255," + (isPoc ? 0.5 : 0.14) + ")"; g.fillRect(W - w, yt, w, 1); }
    });
  }

  // ---- 4. VWAP with its bands (behind), VWAP and EMA lines (in front of candles, behind footprint numbers)
  function drawLines(F, front) {
    var g = F.g, T = F.T, bars = F.bars, i0 = F.i0, i1 = F.i1;
    var line = function (val, col, w, dash, alpha) {                                 // broken at session changes and gaps
      g.strokeStyle = col; g.lineWidth = w; g.setLineDash(dash || []); g.globalAlpha = alpha || 1; g.lineJoin = "round"; g.beginPath(); var on = false;
      for (var j = i0; j <= i1; j++) {
        var v = val(j); if (v == null || isNaN(v)) { on = false; continue; }
        if (j > 0 && bars[j].session && bars[j - 1].session && bars[j].session !== bars[j - 1].session) on = false;
        if (!on) { g.moveTo(F.xc(j), F.y(v)); on = true; } else g.lineTo(F.xc(j), F.y(v));
      }
      g.stroke(); g.setLineDash([]); g.lineWidth = 1; g.globalAlpha = 1;
    };
    var vwapOf = function (j) { return bars[j].vwap; }, band = function (k) { return function (j) { var b = bars[j]; return b.vwap && b.sd ? b.vwap + k * b.sd : null; }; };
    if (!front && CH.ly.vwap) {
      var run = [], flush = function () {
        if (run.length > 1) { g.fillStyle = rgba(T.watch.base, T.light ? 0.08 : 0.075); g.beginPath(); run.forEach(function (j, k) { g[k ? "lineTo" : "moveTo"](F.xc(j), F.y(bars[j].vwap + bars[j].sd)); }); run.slice().reverse().forEach(function (j) { g.lineTo(F.xc(j), F.y(bars[j].vwap - bars[j].sd)); }); g.closePath(); g.fill(); } run = [];
      };
      for (var j = i0; j <= i1; j++) { if (!(bars[j].vwap && bars[j].sd)) { flush(); continue; } if (run.length && bars[j].session !== bars[run[run.length - 1]].session) flush(); run.push(j); } flush();
      line(band(2), T.watch.base, 1, [2, 4], 0.5); line(band(-2), T.watch.base, 1, [2, 4], 0.5); line(band(1), T.watch.base, 1, [6, 4], 0.65); line(band(-1), T.watch.base, 1, [6, 4], 0.65);
    }
    if (front !== !F.fp) return;
    if (CH.ly.vwap) { line(vwapOf, T.light ? "#ffffff" : "#000000", 4.5, [], 0.45); line(vwapOf, T.watch.base, 2.2); }
    if (CH.ly.ema) {
      var key = [CH.rev, bars.length, bars[bars.length - 1].c].join(), E = CH.emas;
      if (!E || E.key !== key) {
        var idx = [], cl = []; bars.forEach(function (b, k) { if (!b.eth) { idx.push(k); cl.push(b.c); } });
        var a9 = ema(cl, 9), a21 = ema(cl, 21); E = CH.emas = { key: key, e9: bars.map(function () { return null; }), e21: bars.map(function () { return null; }) };
        idx.forEach(function (j2, k) { if (k >= 27) E.e9[j2] = a9[k]; if (k >= 63) E.e21[j2] = a21[k]; });   // 3x the length to settle
      }
      line(function (j) { return E.e9[j]; }, T.ema1.base, 1.5, [], 0.92); line(function (j) { return E.e21[j]; }, T.ema2.base, 1.5, [], 0.92);
    }
  }

  // ---- 5. candles: solid and lit; with their volume by price beside them; or as a footprint when zoomed in
  /** Effort: a candle's |delta| against the recent average (the engine's delta_vs_avg), 0 to 1. Drives the glow, nothing else. */
  function effort(F, b) {
    if (b.d == null) return 0;
    var r = b.dva; if (r == null) { var s = 0, c = 0; for (var k = F.n - 2; k >= 0 && c < 20; k--) if (F.bars[k].d != null) { s += Math.abs(F.bars[k].d); c++; } r = s ? b.d / (s / c) : 1; }
    return Math.max(0, Math.min(1, (Math.abs(r) - 0.35) / 2.4));
  }
  /** Unit gradients for a lit front face: one object each per frame, stretched over every candle. */
  function faces(F) {
    if (F.face) return F.face;
    var g = F.g, mk = function (t) { var q = g.createLinearGradient(0, 0, 1, 0); q.addColorStop(0, mix(t.base, t.hi, 0.55)); q.addColorStop(0.2, t.hi); q.addColorStop(0.5, t.base); q.addColorStop(1, mix(t.base, t.lo, 0.72)); return q; };
    var v = g.createLinearGradient(0, 0, 0, 1); v.addColorStop(0, "rgba(255,255,255,.2)"); v.addColorStop(0.3, "rgba(255,255,255,0)"); v.addColorStop(0.7, "rgba(0,0,0,0)"); v.addColorStop(1, "rgba(0,0,0,.26)");
    var side = function (t) { return F.T.light ? mix(t.lo, "#ffffff", 0.12) : mix(t.lo, "#000000", 0.34); };
    return (F.face = { up: mk(F.T.buy), dn: mk(F.T.sell), sheen: v, upSide: side(F.T.buy), dnSide: side(F.T.sell), upTop: mix(F.T.buy.hi, "#ffffff", 0.12), dnTop: mix(F.T.sell.hi, "#ffffff", 0.12) });
  }
  function candle(F, b, x, bw) {
    var g = F.g, T = F.T, up = b.c >= b.o, t = up ? T.buy : T.sell, yo = F.y(b.o), yc = F.y(b.c), yt = Math.min(yo, yc), yb = Math.max(yo, yc), yh = F.y(b.h), yl = F.y(b.l), xl = Math.round(x - bw / 2), xr = xl + bw;
    if (yb - yt < 1.6) { var m = (yt + yb) / 2; yt = m - 0.8; yb = m + 0.8; }           // open = close: a line on the price
    var ww = bw < 6 ? 1 : bw < 13 ? 2 : 3, xw = Math.round(xl + bw / 2 - ww / 2), f = F.k3 ? faces(F) : null;
    if (f) {
      g.fillStyle = up ? f.upSide : f.dnSide; g.beginPath(); g.moveTo(xr, yt); g.lineTo(F.px(xr), F.py(yt)); g.lineTo(F.px(xr), F.py(yb)); g.lineTo(xr, yb); g.closePath(); g.fill();
      g.fillStyle = up ? f.upTop : f.dnTop; g.beginPath(); g.moveTo(xl, yt + 0.3); g.lineTo(xr, yt + 0.3); g.lineTo(F.px(xr), F.py(yt)); g.lineTo(F.px(xl), F.py(yt)); g.closePath(); g.fill();
    }
    g.fillStyle = f ? t.hi : t.base; g.fillRect(xw, yh, ww, yt - yh); g.fillRect(xw, yb, ww, yl - yb);   // wicks: the high and the low, exactly
    if (f && ww > 1) { g.fillStyle = t.lo; g.fillRect(xw + ww - 1, yh, 1, yt - yh); g.fillRect(xw + ww - 1, yb, 1, yl - yb); }
    if (!f) { g.fillStyle = t.base; g.fillRect(xl, yt, bw, yb - yt); return; }
    var d = F.dpr; g.setTransform(d * bw, 0, 0, d * (yb - yt), d * xl, d * yt);
    g.fillStyle = up ? f.up : f.dn; g.fillRect(0, 0, 1, 1); g.fillStyle = f.sheen; g.fillRect(0, 0, 1, 1); g.setTransform(d, 0, 0, d, 0, 0);
    if (bw >= 5) { g.fillStyle = "rgba(255,255,255,.5)"; g.fillRect(xl, yt, bw, 1); g.fillStyle = "rgba(255,255,255,.22)"; g.fillRect(xl, yt, 1, yb - yt); }
  }
  function pocMark(F, b, x, bw) {                                                    // the candle's point of control, on the candle
    if (!b.poc || bw < 5 || !CH.ly.fp) return;
    var g = F.g, T = F.T, yy = F.y(b.poc), inBody = b.poc <= Math.max(b.o, b.c) && b.poc >= Math.min(b.o, b.c), w = inBody ? bw : Math.max(5, bw * 0.7), xl = Math.round(x - w / 2);
    if (CH.d3 && !T.light) glowDot(g, T.accent.base, x, yy, Math.max(5, bw * 0.7), 0.35);
    g.fillStyle = "rgba(0,0,0,.45)"; g.fillRect(xl, yy - 1.5, w, 3); g.fillStyle = T.light ? "#ffd27a" : T.accent.base; g.fillRect(xl, yy - 1, w, 2);
  }
  function drawCandles(F) {
    var g = F.g, T = F.T, i, b, reach = Math.max(7, Math.min(24, F.slot * 0.85)), blend = T.light ? "source-over" : "lighter", D = F.cv.dataset;
    if (F.slot >= 5) {
      if (F.k3) for (i = F.i0; i <= F.i1; i++) { b = F.bars[i]; var y1 = F.y(Math.max(b.o, b.c)), y2 = F.y(Math.min(b.o, b.c)); glowBox(g, T.light ? "#1e2e4a" : "#000000", F.cx(i) - F.bw / 2 + 3, y1 + 4, F.bw, Math.max(2, y2 - y1), 7, T.light ? 0.3 : 0.55); }
      g.globalCompositeOperation = blend;                                            // the glow: the side with the delta, brighter for more effort
      for (i = F.i0; i <= F.i1; i++) { b = F.bars[i]; var e = effort(F, b); if (!e) continue; var a1 = F.y(Math.max(b.o, b.c)), a2 = F.y(Math.min(b.o, b.c)); glowBox(g, (b.d > 0 ? T.buy : T.sell).base, F.cx(i) - F.bw / 2, a1, F.bw, Math.max(2, a2 - a1), reach, e * (T.light ? 0.45 : 0.6)); }
      g.globalCompositeOperation = "source-over";
    }
    if (F.fp) drawFootprints(F);
    if (F.mini) drawMini(F);
    for (i = F.i0; i <= F.i1; i++) { candle(F, F.bars[i], F.cx(i), F.bw); if (!F.fp) pocMark(F, F.bars[i], F.cx(i), F.bw); }
    D.solid = String(!!F.k3);
  }
  /** The candle's rows in multiples of the engine's row, at least minPx high; imbalances stay the engine's. */
  function rowsFor(F, b, minPx) {
    var src = b.rows || b.vol; if (!src || !src.length) return null;
    var k = Math.max(1, Math.ceil(minPx / (b.tpr * F.pxTick) - 1e-6)); if (b.$rows && b.$rows.k === k && b.$rows.src === src) return b.$rows;
    var g = b.tpr * k, rows = k === 1 && b.rows ? src : groupRows(b.rows ? src : src.map(function (r) { return [r[0], r[1], 0]; }), CH.tick, g), max = 1, side = 1, poc = null, set = function (ps) { var o = {}; ps.forEach(function (p) { o[rowIndex(p, CH.tick, g)] = 1; }); return o; };
    rows.forEach(function (r) { var v = r[1] + r[2]; if (v > max) { max = v; poc = r[0]; } side = Math.max(side, r[1], r[2]); });
    var out = { k: k, src: src, g: g, rows: rows, max: max, side: side, poc: poc, bi: set(b.bi), si: set(b.si) };
    Object.defineProperty(b, "$rows", { value: out, enumerable: false, configurable: true, writable: true }); return out;
  }
  function drawMini(F) {
    var g = F.g, T = F.T, N = 0;
    for (var i = F.i0; i <= F.i1; i++) {
      var b = F.bars[i], R = rowsFor(F, b, 2.2); if (!R) continue; N++;
      var x0 = Math.round(F.px(F.cx(i) + F.bw / 2)) + 3, w = F.xc(i) + F.slot / 2 - 2 - x0, h = R.g * F.pxTick; if (w < 4) continue;
      R.rows.forEach(function (r) {
        var v = r[1] + r[2], yt = F.y(r[0] + CH.tick / 2), d = r[2] - r[1], c = r[0] === R.poc ? T.accent.base : !b.rows ? T.muted : d >= 0 ? T.buy.base : T.sell.base;
        g.fillStyle = rgba(c, r[0] === R.poc ? 0.95 : !b.rows ? 0.4 : 0.38 + 0.55 * Math.min(1, Math.abs(d) / v * 1.6)); g.fillRect(x0, yt, Math.max(1, w * v / R.max), Math.max(1, h - (h > 3 ? 1 : 0.2)));
      });
    }
    F.cv.dataset.mini = String(N);
  }
  function drawFootprints(F) {
    var g = F.g, T = F.T, N = 0, slot = F.slot, group = 0;
    for (var i = F.i0; i <= F.i1; i++) {
      var b = F.bars[i], text = slot >= 74, R = rowsFor(F, b, text ? 11.5 : 3); if (!R) continue;
      N++; group = R.g; var x = F.xc(i), L = Math.round(x - slot / 2 + 19), Rr = Math.round(x + slot / 2 - 5), mid = Math.round((L + Rr) / 2), half = (Rr - L) / 2, h = R.g * F.pxTick, hh = Math.max(1, h - (h > 4 ? 1 : 0)), fs = Math.min(12, Math.max(9, h * 0.78)), noFlow = !b.rows;
      text = text && h >= 10.5; g.textBaseline = "middle";
      g.fillStyle = rgba(T.panel, T.light ? 0.72 : 0.62); g.fillRect(L - 2, F.y(b.h + CH.tick) - 1, Rr - L + 4, F.y(b.l - CH.tick) - F.y(b.h + CH.tick) + 2);   // a calm backing: numbers stay readable over the heatmap
      R.rows.forEach(function (r) {
        var yt = F.y(r[0] + CH.tick / 2), yc = yt + h / 2; if (yc < -h || yc > F.plotB + h) return;
        var k = rowIndex(r[0], CH.tick, R.g), bI = R.bi[k], sI = R.si[k], isPoc = r[0] === R.poc, w;
        if (noFlow) {                                                                // volume only: who hit whom is not known
          w = (Rr - L) * (r[1] + r[2]) / R.max; g.fillStyle = rgba(isPoc ? T.accent.base : T.muted, isPoc ? 0.55 : 0.32); g.fillRect(L, yt, w, hh);
          if (text) { g.font = "500 " + fs + "px " + T.mono; g.fillStyle = T.ink; g.fillText(short(r[1] + r[2]), L + 5, yc); } return;
        }
        w = half * r[1] / R.side; g.fillStyle = rgba(T.sell.base, sI ? 0.72 : 0.2 + 0.28 * r[1] / R.side); g.fillRect(mid - 1 - w, yt, w, hh);
        if (sI) { g.fillStyle = rgba(T.sell.base, 0.2); g.fillRect(L, yt, half - 1, hh); }
        w = half * r[2] / R.side; g.fillStyle = rgba(T.buy.base, bI ? 0.66 : 0.18 + 0.26 * r[2] / R.side); g.fillRect(mid + 1, yt, w, hh);
        if (bI) { g.fillStyle = rgba(T.buy.base, 0.18); g.fillRect(mid + 1, yt, half - 1, hh); }
        if (isPoc) { g.strokeStyle = T.accent.base; g.lineWidth = 1.5; g.strokeRect(L - 0.5, yt + 0.25, Rr - L + 1, hh - 0.5); g.lineWidth = 1; }
        if (text) {
          g.font = (sI ? "600 " : "400 ") + fs + "px " + T.mono; g.textAlign = "right"; g.fillStyle = sI ? (T.light ? T.sell.lo : "#ffffff") : rgba(T.ink, 0.86); g.fillText(short(r[1]), mid - 5, yc + 0.5);
          g.font = (bI ? "600 " : "400 ") + fs + "px " + T.mono; g.textAlign = "left"; g.fillStyle = bI ? (T.light ? T.buy.lo : "#ffffff") : rgba(T.ink, 0.86); g.fillText(short(r[2]), mid + 5, yc + 0.5);
        }
      });
      g.fillStyle = rgba(T.ink, 0.22); g.fillRect(mid, F.y(b.h + CH.tick / 2), 1, F.y(b.l - CH.tick / 2) - F.y(b.h + CH.tick / 2));
      if (b.forming) { g.strokeStyle = T.accent.base; g.setLineDash([4, 3]); g.strokeRect(x - slot / 2 + 1.5, F.y(b.h) - 6, slot - 3, F.y(b.l) - F.y(b.h) + 12); g.setLineDash([]); }
    }
    g.textAlign = "left"; g.textBaseline = "alphabetic"; F.cv.dataset.footprint = String(N); F.fpRow = group; F.cv.dataset.fpRow = String(group);
  }

  // ---- 6. stacked imbalances (3 or more in a row, the engine's runs) and absorption (the engine's, at a trade zone)
  function drawMarks(F) {
    var g = F.g, T = F.T, i, N = 0, st = 0;
    if (CH.ly.fp) for (i = F.i0; i <= F.i1; i++) {
      var b = F.bars[i], x = F.fp ? null : F.mini ? F.cx(i) - F.bw / 2 - 5 : F.px(F.cx(i) + F.bw / 2) + 1, w = Math.max(2, Math.min(4, F.slot * 0.14));
      [[b.sbi, T.buy, 1], [b.ssi, T.sell, 0]].forEach(function (k) {
        (k[0] || []).forEach(function (run) {
          var a = F.y(run[1] + CH.tick / 2), z = F.y(run[0] - (b.tpr - 1) * CH.tick - CH.tick / 2), xx = x != null ? x : k[2] ? F.xc(i) + F.slot / 2 - 4 : F.xc(i) - F.slot / 2 + 15; st++;
          if (CH.d3 && !T.light) glowBox(g, k[1].base, xx, a, w, Math.max(2, z - a), 6, 0.6);
          g.fillStyle = k[1].hi; g.fillRect(xx, a, w, Math.max(2, z - a));
        });
      });
    }
    F.cv.dataset.stacks = String(st);
    if (CH.ly.abs) for (i = F.i0; i <= F.i1; i++) (F.bars[i].abs || []).forEach(function (a) {
      var ax = F.cx(i), ay = F.y(a.price), t = a.trade_side === "Long" ? T.buy : T.sell, r = Math.max(7, Math.min(11, F.slot * 0.42)); N++;
      if (!T.light) glowDot(g, t.base, ax, ay, r * 2.4, 0.55);
      g.fillStyle = T.panel; g.beginPath(); g.arc(ax, ay, r, 0, 6.2832); g.fill(); g.strokeStyle = t.base; g.lineWidth = 2; g.stroke(); g.lineWidth = 1;
      g.fillStyle = t.base; g.font = "600 " + Math.round(r * 1.25) + "px " + T.mono; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText("A", ax, ay + 0.7); g.textAlign = "left"; g.textBaseline = "alphabetic";
    });
    F.cv.dataset.absorption = String(N);
  }

  // ---- 7. big trades: whole aggressor orders at or above the filter (Fabio: ~60 on NQ, scaled up above 3 a candle).
  //    From the live list (placed by time inside the candle); candles it does not reach (a restart, more than 400 ago) use
  //    their card's big trades, at the candle's centre. One source per candle, so nothing is drawn twice.
  function drawBubbles(F) {
    var vis = [], max = 1, from = S.bigs.length && F.off != null ? S.bigs[0][0] - F.off : Infinity, card = {}, D = F.cv.dataset, i;
    for (i = F.i0; i <= F.i1; i++) if (!F.bars[i].forming && F.bars[i].bigs && F.bars[i].ms < from) card[i] = true;
    if (F.off != null) S.bigs.forEach(function (b) { var L = F.locate(b[0]); if (L && L.i >= F.i0 && L.i <= F.i1 && !card[L.i] && b[1] >= F.lo && b[1] <= F.hi) vis.push([L.x, b[1], b[2], b[3], L.i]); });
    Object.keys(card).forEach(function (k) { F.bars[k].bigs.forEach(function (t) { if (t[0] >= F.lo && t[0] <= F.hi) vis.push([F.cx(+k), t[0], t[1], t[2], +k]); }); });
    vis.forEach(function (v) { max = Math.max(max, v[2]); }); vis.sort(function (a, b) { return b[2] - a[2]; });   // the largest behind
    // Fabio: no more than about 3 big trades a candle. Narrow candles show their 3 largest, so the candle stays in sight; closer in, all of them
    var all = vis.length, per = {}; if (F.slot < 40) vis = vis.filter(function (v) { return (per[v[4]] = (per[v[4]] || 0) + 1) <= 3; });
    var top = F.fp ? 13 : Math.min(19, 5 + F.slot * 0.33); D.bubbleLabels = String(spheres(F.g, vis.map(function (v) { return [v[0], F.y(v[1]), 3.5 + (top - 3.5) * Math.sqrt(v[2] / max), v[3], short(v[2])]; })));
    D.bubbles = String(vis.length); D.bubblesHidden = String(all - vis.length); D.bubblesFromCards = String(vis.filter(function (v) { return card[v[4]]; }).length); F.bigMax = max;
    var min = S.live && S.live.big_trade_min, base = S.live && S.live.big_trade_base;                                    // Fabio: more than ~3 a candle, raise the filter
    var cap = min ? "bubbles: orders ≥ " + min + " contracts" + (base && min > base ? " (raised from " + base + " after a busy candle)" : "") + (all > vis.length ? ", the 3 largest of each candle: zoom in for all" : "") : "";
    if (cap) { F.g.font = "500 10.5px " + F.T.body; F.g.fillStyle = F.T.muted; F.g.fillText(cap, 10, F.plotB - 8); }
    D.bigMin = String(min || ""); D.bigCaption = cap;
  }

  // ---- 8. signals. The engine's set-ups: a solid triangle on the confirming candle (up for a long, under the low; down for a
  //    short, over the high) with Laya's decision on its ticket and its entry, stop and target drawn to the right. Laya's own
  //    alerts: an outlined triangle (with her levels when she gives them). Models on watch with all rules met: a dashed circle.
  var DECISION = { approved: "✓", taken: "✓", rejected: "✗", skipped: "✗", expired: "⌛", pending: "?" };
  function drawSignals(F) {
    var g = F.g, T = F.T, sigs = [], plans = [], D = F.cv.dataset; F.pending = [];
    if (CH.ly.sig) {
      var tickets = {}; (S.setups || []).forEach(function (t) { if (t && t.id) tickets[t.id] = t; });
      var tri = function (x, tip, up, sz, t, filled) {
        var yb = tip + (up ? 1 : -1) * sz * 1.6; if (filled && !T.light) glowDot(g, t.base, x, (tip + yb) / 2, sz * 3.2, 0.6);
        g.beginPath(); g.moveTo(x, tip); g.lineTo(x - sz, yb); g.lineTo(x + sz, yb); g.closePath();
        if (filled) { var q = g.createLinearGradient(x - sz, 0, x + sz, 0); q.addColorStop(0, t.hi); q.addColorStop(0.55, t.base); q.addColorStop(1, t.lo); g.fillStyle = q; g.fill(); } else { g.fillStyle = rgba(T.panel, 0.7); g.fill(); }
        g.strokeStyle = t.base; g.lineWidth = 1.5; g.stroke(); g.lineWidth = 1; return yb;
      };
      for (var i = F.i0; i <= F.i1; i++) {
        var b = F.bars[i], c = b.card; if (!c) continue;
        var x = F.cx(i), sz = Math.max(4, Math.min(7.5, F.slot * 0.34)), below = F.y(b.l) + 7, above = F.y(b.h) - 7;
        (c.engine_setups || []).forEach(function (sg) {
          var lng = sg.side === "Long", t = lng ? T.buy : T.sell, tk = tickets[sg.ticket], st = tk ? tk.status : "", yb = tri(x, lng ? below : above, lng, sz, t, true), ym = (yb + (lng ? below : above)) / 2;
          plans.push({ i: i, x: x, k: "engine", e: sg.entry, s: sg.stop, t: sg.target });
          if (st === "pending") F.pending.push([x, ym, t.base]);
          if (DECISION[st]) {
            var dc = st === "rejected" || st === "skipped" ? T.sell.base : st === "approved" || st === "taken" ? T.buy.base : T.muted, mx = x + sz + 9;
            g.fillStyle = T.panel; g.beginPath(); g.arc(mx, ym, 7, 0, 6.2832); g.fill(); g.strokeStyle = dc; g.stroke();
            g.font = "600 10px " + T.mono; g.textAlign = "center"; g.textBaseline = "middle"; g.fillStyle = dc; g.fillText(DECISION[st], mx, ym + 0.5); g.textAlign = "left"; g.textBaseline = "alphabetic";
          }
          if (lng) below = yb + 4; else above = yb - 4;
          sigs.push(["engine", sg.side, sg.model, sg.entry, sg.stop, sg.target, st, b.time]);
        });
        var rv = c.laya_review;
        if (rv && /^alert_(long|short)/.test(rv.action)) {
          var lg = /long/.test(rv.action), y2 = tri(x, lg ? below : above, lg, sz, lg ? T.buy : T.sell, false);
          if (!(c.engine_setups || []).length) plans.push({ i: i, x: x, k: "laya", e: rv.entry, s: rv.stop, t: rv.target });
          if (lg) below = y2 + 4; else above = y2 - 4;
          sigs.push(["laya", lg ? "Long" : "Short", rv.model || "", rv.entry || null, rv.stop || null, rv.target || null, "", b.time]);
        }
        (c.model_watch || []).forEach(function (w) {
          var lw = w.side === "Long", cy = lw ? below + sz : above - sz;
          g.strokeStyle = T.watch.base; g.setLineDash([2, 2]); g.lineWidth = 1.4; g.beginPath(); g.arc(x, cy, sz * 0.8, 0, 6.2832); g.stroke(); g.setLineDash([]); g.lineWidth = 1;
          if (lw) below += sz * 2 + 3; else above -= sz * 2 + 3;
          sigs.push(["watch", w.side, w.model, w.entry, w.stop, w.target, "", b.time]);
        });
      }
      // entry / stop / target: the latest set-up and the latest alert, and the candle under the cursor or selected
      var hov = hoverIndex(F), lastK = {}; plans.forEach(function (p) { lastK[p.k] = Math.max(lastK[p.k] == null ? -1 : lastK[p.k], p.i); });
      var drawn = plans.filter(function (p) { return p.i === lastK[p.k] || p.i === hov || F.bars[p.i].seq === S.selected; });
      F.planAt = {}; plans.forEach(function (p) { F.planAt[p.i] = 1; }); drawn.forEach(function (p) { drawPlan(F, p); }); D.plans = String(drawn.length);
    }
    D.signals = JSON.stringify(sigs);
  }
  function drawPlan(F, p) {
    var g = F.g, T = F.T, x0 = p.x, x1 = Math.min(F.plotW - 4, x0 + Math.max(170, F.slot * 9)), clampY = function (v) { return Math.max(0, Math.min(F.plotB, F.y(v))); }; if (!(p.e > 0)) return; if (x1 - x0 < 120) x0 = x1 - 120;
    var box = function (v, t) {
      if (!(v > 0)) return; var a = clampY(p.e), b = clampY(v), q = g.createLinearGradient(0, a, 0, b); q.addColorStop(0, rgba(t.base, 0.05)); q.addColorStop(1, rgba(t.base, 0.2)); g.fillStyle = q; g.fillRect(x0, Math.min(a, b), x1 - x0, Math.abs(b - a));
    };
    box(p.t, T.buy); box(p.s, T.sell);
    var risk = p.s > 0 ? Math.abs(p.e - p.s) : 0, r = risk && p.t > 0 ? Math.abs(p.t - p.e) / risk : 0;
    [[p.t, T.buy.base, "target", r ? "  " + r.toFixed(1) + "R" : ""], [p.e, T.ink, "entry", ""], [p.s, T.sell.base, "stop", ""]].forEach(function (k) {
      if (!(k[0] > 0) || k[0] < F.lo || k[0] > F.hi) return;
      g.strokeStyle = k[1]; g.lineWidth = 1.4; g.setLineDash(k[2] === "entry" ? [] : [4, 3]); hline(g, x0, x1, F.y(k[0])); g.setLineDash([]); g.lineWidth = 1;
      var tx = k[2] + " " + fmt(k[0]) + k[3]; g.font = "600 10.5px " + T.mono; var tw = g.measureText(tx).width + 10, ty = F.y(k[0]) - (k[0] >= p.e ? 15 : 0);
      g.fillStyle = rgba(T.panel, 0.88); g.fillRect(x1 - tw, ty, tw, 15); g.fillStyle = k[1]; g.textBaseline = "middle"; g.fillText(tx, x1 - tw + 5, ty + 8); g.textBaseline = "alphabetic";
    });
  }

  // ---- 9. volume with its delta, cumulative delta, and the order-flow numbers under each candle
  function drawPanes(F) {
    var g = F.g, T = F.T, i, b, W = F.plotW, bw = Math.max(1, Math.round(F.slot * 0.62)), D = F.cv.dataset, ax = W + 8, lastB = F.bars[F.n - 1];
    g.fillStyle = T.panel2; g.fillRect(W, 0, F.AX, F.H); g.fillStyle = T.line; g.fillRect(W, 0, 1, F.H);
    g.save(); g.beginPath(); g.rect(0, F.plotB, W, F.H - F.plotB); g.clip();
    var sep = function (yy) { g.fillStyle = T.line; g.fillRect(0, yy, W, 1); };
    if (F.volH && CH.ly.vol) {
      var vt = F.volT + 6, vb = F.volT + F.volH, vm = 1; sep(F.volT);
      for (i = F.i0; i <= F.i1; i++) vm = Math.max(vm, F.bars[i].v || 0);
      var unit = function (c, a0, a1) { var q = g.createLinearGradient(0, vt, 0, vb); q.addColorStop(0, rgba(c, a0)); q.addColorStop(1, rgba(c, a1)); return q; }, gv = unit(T.muted, 0.42, 0.14), gb = unit(T.buy.base, 1, 0.55), gs = unit(T.sell.base, 1, 0.55);
      for (i = F.i0; i <= F.i1; i++) {
        b = F.bars[i]; var h = (vb - vt) * (b.v || 0) / vm, dh = (vb - vt) * Math.abs(b.d || 0) / vm, x = Math.round(F.xc(i) - bw / 2);
        g.fillStyle = gv; g.fillRect(x, vb - h, bw, h); if (bw > 3) { g.fillStyle = rgba(T.ink, 0.28); g.fillRect(x, vb - h, bw, 1); }
        if (b.d) { g.fillStyle = b.d > 0 ? gb : gs; g.fillRect(x, vb - dh, bw, dh); }
      }
    }
    if (CH.ly.cvd) {
      var ct = F.cvdH ? F.cvdT + 7 : F.volT + 6, cb = F.cvdH ? F.cvdT + F.cvdH - 5 : F.volT + F.volH - 4, mn = Infinity, mx = -Infinity, N = 0; if (F.cvdH) sep(F.cvdT);
      for (i = F.i0; i <= F.i1; i++) if (F.bars[i].cvd != null) { mn = Math.min(mn, F.bars[i].cvd); mx = Math.max(mx, F.bars[i].cvd); N++; }
      D.cvdPoints = String(N); D.cvdPartial = lastB.cvdNote ? "1" : "0";
      if (N) {
        if (mx - mn < 1) { mx += 1; mn -= 1; }
        var cy = function (v) { return cb - (cb - ct) * (v - mn) / (mx - mn); }, z = Math.max(ct, Math.min(cb, cy(0))), run = [], fill = function () {
          if (run.length) {
            var q = g.createLinearGradient(0, ct, 0, cb), at = Math.max(0, Math.min(1, (z - ct) / (cb - ct))); q.addColorStop(0, rgba(T.buy.base, at > 0.02 ? 0.42 : 0)); q.addColorStop(at, rgba(T.buy.base, 0.03)); q.addColorStop(at, rgba(T.sell.base, 0.03)); q.addColorStop(1, rgba(T.sell.base, at < 0.98 ? 0.42 : 0));
            if (run.length > 1) { g.fillStyle = q; g.beginPath(); g.moveTo(F.xc(run[0]), z); run.forEach(function (j) { g.lineTo(F.xc(j), cy(F.bars[j].cvd)); }); g.lineTo(F.xc(run[run.length - 1]), z); g.closePath(); g.fill(); }
            g.lineWidth = 1.8; g.lineJoin = "round";
            run.forEach(function (j, k) { if (!k) return; g.strokeStyle = F.bars[j].cvd >= F.bars[run[k - 1]].cvd ? T.buy.base : T.sell.base; g.beginPath(); g.moveTo(F.xc(run[k - 1]), cy(F.bars[run[k - 1]].cvd)); g.lineTo(F.xc(j), cy(F.bars[j].cvd)); g.stroke(); }); g.lineWidth = 1;
          } run = [];
        };
        if (mn < 0 && mx > 0) { g.strokeStyle = T.faint; g.setLineDash([2, 4]); hline(g, 0, W, cy(0)); g.setLineDash([]); }
        for (i = F.i0; i <= F.i1; i++) { if (F.bars[i].cvd == null) { fill(); continue; } if (run.length && F.bars[i].session !== F.bars[run[run.length - 1]].session) fill(); run.push(i); } fill();
      }
    }
    if (F.statRows) {
      sep(F.statT); g.textAlign = "center"; g.textBaseline = "middle"; var full = F.statRows > 1, vmx = 1; D.stats = String(F.statRows);
      for (i = F.i0; i <= F.i1; i++) vmx = Math.max(vmx, F.bars[i].v || 0);
      for (i = F.i0; i <= F.i1; i++) {
        b = F.bars[i]; var x0 = F.xc(i) - F.slot / 2 + 1, w = F.slot - 2, e = effort(F, b), t = (b.d || 0) >= 0 ? T.buy : T.sell;
        if (!full) { g.fillStyle = b.d == null ? rgba(T.muted, 0.15) : rgba(t.base, 0.16 + 0.8 * e); g.fillRect(x0, F.statT + 3, Math.max(1, w), F.statH - 4); continue; }
        var pct = b.d != null && b.v ? b.d / b.v * 100 : null;
        [[b.d == null ? "n/a" : (b.d > 0 ? "+" : "") + short(b.d), t, 0.14 + 0.6 * e, b.d != null], [pct == null ? "n/a" : (pct > 0 ? "+" : "") + pct.toFixed(1) + "%", t, 0.1 + 0.5 * Math.min(1, Math.abs(pct || 0) / 15), b.d != null], [short(b.v || 0), { base: T.muted }, 0.08 + 0.42 * (b.v || 0) / vmx, true],
          [b.bb == null || b.d == null ? "n/a" : b.bb || b.bs ? (b.bb || 0) + "↑ " + (b.bs || 0) + "↓" : "·", b.bb > b.bs ? T.buy : b.bs > b.bb ? T.sell : { base: T.muted }, b.bb || b.bs ? 0.3 : 0.05, true]].forEach(function (c, k) {
          var yy = F.statT + 2 + k * 15; g.fillStyle = rgba(c[1].base, c[3] ? c[2] : 0.06); g.fillRect(x0, yy, w, 14); g.fillStyle = c[3] ? T.ink : T.muted; g.font = "500 " + (F.slot < 52 ? 9.5 : 10.5) + "px " + T.mono; g.fillText(c[0], F.xc(i), yy + 7.5);
        });
      }
      g.textAlign = "left"; g.textBaseline = "alphabetic";
    }
    g.restore();
    // the pane names, on the scale, with the latest value
    var name = function (yy, a, v, col) { g.font = "600 10px " + T.body; g.fillStyle = T.muted; g.fillText(a, ax, yy); if (v != null) { g.font = "600 11.5px " + T.mono; g.fillStyle = col || T.ink; g.fillText(v, ax, yy + 14); } };
    g.fillStyle = T.line; [F.volH ? F.volT : 0, F.cvdH ? F.cvdT : 0, F.statRows ? F.statT : 0].forEach(function (yy) { if (yy) g.fillRect(W, yy, F.AX, 1); });
    if (F.volH && CH.ly.vol) name(F.volT + 14, "Volume, Δ", short(lastB.v || 0));
    if (CH.ly.cvd && F.cvdH) name(F.cvdT + 14, lastB.cvdNote ? "CVD (partial)" : "CVD", lastB.cvd == null ? "n/a" : (lastB.cvd > 0 ? "+" : "") + short(lastB.cvd), lastB.cvd == null ? T.muted : lastB.cvd >= 0 ? T.buy.base : T.sell.base);
    if (F.statRows > 1) ["Delta", "Delta %", "Volume", "Big trades"].forEach(function (t, k) { g.font = "500 10px " + T.body; g.fillStyle = T.muted; g.fillText(t, ax, F.statT + 13 + k * 15); });
    else if (F.statRows) { g.font = "500 10px " + T.body; g.fillStyle = T.muted; g.fillText("Delta effort", ax, F.statT + 10); }
  }

  // ---- 10. price scale with the level tags and the last price, time scale
  function drawScale(F) {
    var g = F.g, T = F.T, W = F.plotW, AX = F.AX, lastB = F.bars[F.n - 1], last = S.liveOn && S.live && S.live.last > 0 ? S.live.last : lastB.c, inView = last >= F.lo && last <= F.hi, items = [], up = lastB.c >= lastB.o, lc = up ? T.buy : T.sell;
    var left = lastB.forming && lastB.closesIn != null ? Math.max(0, Math.round(lastB.closesIn)) : null;
    F.levels.forEach(function (l) { if (l.p >= F.lo && l.p <= F.hi) items.push({ y: F.y(l.p), h: 14, c: T.tone(l.col), name: l.label, price: fmt(l.p), faint: l.kind === "node" || /^3M/.test(l.label) }); });
    if (items.length * 14 > F.plotB * 0.62) items = items.filter(function (t) { return !t.faint; });   // a crowded scale: the lines stay, the tags of the minor ones go
    var room = F.plotB - 6; while (items.length * 14 + 34 > room && items.length) { var k = -1; items.forEach(function (t, j) { if (t.faint) k = j; }); items.splice(k >= 0 ? k : items.length - 1, 1); }
    if (inView) items.push({ y: F.y(last), h: left != null ? 34 : 20, at: 10, wt: 1e6, last: true });
    spread(items, 2, F.plotB - 2);
    g.textBaseline = "middle"; g.font = "500 11px " + T.mono; g.fillStyle = T.muted;
    for (var p = Math.ceil(F.lo / F.step) * F.step; p <= F.hi; p += F.step) { var gy = F.y(p); if (gy > 8 && gy < F.plotB - 4 && !items.some(function (t) { return gy > t.top - 8 && gy < t.top + t.h + 8; })) g.fillText(fmt(p), W + 8, gy + 0.5); }
    items.forEach(function (t) {
      if (t.last) return; var c = t.top + t.h / 2;
      g.strokeStyle = rgba(t.c, 0.6); g.beginPath(); g.moveTo(W, t.y); g.lineTo(W + 7, c); g.stroke();
      g.fillStyle = rgba(t.c, T.light ? 0.13 : 0.17); g.fillRect(W + 7, t.top + 0.5, AX - 8, t.h - 1); g.fillStyle = t.c; g.fillRect(W + 7, t.top + 0.5, 2, t.h - 1);
      g.font = "600 9.5px " + T.body; g.fillText(t.name, W + 12, c + 0.5); g.font = "500 10.5px " + T.mono; g.textAlign = "right"; g.fillStyle = T.ink; g.fillText(t.price, W + AX - 4, c + 0.5); g.textAlign = "left";
    });
    if (inView) {
      var ly = F.y(last), x1 = F.cx(F.n - 1); g.strokeStyle = rgba(lc.base, 0.3); g.setLineDash([2, 4]); hline(g, 0, Math.min(W, x1), ly); g.strokeStyle = rgba(lc.base, 0.95); hline(g, Math.max(0, Math.min(W, x1)), W, ly); g.setLineDash([]);
      var h = left != null ? 34 : 20, q = g.createLinearGradient(0, ly - 10, 0, ly - 10 + h); q.addColorStop(0, T.light ? lc.base : lc.hi); q.addColorStop(0.35, lc.base); q.addColorStop(1, mix(lc.base, lc.lo, 0.5));
      if (!T.light) glowBox(g, lc.base, W + 2, ly - 10, AX - 3, h, 9, 0.55);
      g.fillStyle = q; g.beginPath(); g.moveTo(W, ly); g.lineTo(W + 7, ly - 10); g.lineTo(W + AX, ly - 10); g.lineTo(W + AX, ly - 10 + h); g.lineTo(W + 7, ly - 10 + h); g.lineTo(W + 7, ly + 10); g.closePath(); g.fill();
      g.fillStyle = T.light ? "#ffffff" : "#03110c"; g.font = "600 13px " + T.mono; g.fillText(fmt(last), W + 12, ly + 0.5);
      if (left != null) { g.font = "600 11px " + T.mono; g.fillText(Math.floor(left / 60) + ":" + ("0" + left % 60).slice(-2), W + 12, ly + 16); }
    } else { g.fillStyle = lc.base; g.font = "600 11px " + T.mono; g.fillText((last > F.hi ? "▲ " : "▼ ") + fmt(last), W + 8, last > F.hi ? 10 : F.plotB - 10); }
    g.textBaseline = "alphabetic";
    g.fillStyle = T.panel2; g.fillRect(0, F.H - F.TB, W, F.TB); g.fillStyle = T.line; g.fillRect(0, F.H - F.TB, F.W, 1);
    g.font = "500 10.5px " + T.mono; g.fillStyle = T.muted; g.textAlign = "center"; var busy = -1e9, times = [];
    for (var i = F.i0; i <= F.i1; i++) {
      var b = F.bars[i], day = i > 0 && b.session && b.session !== F.bars[i - 1].session, x = F.xc(i); if (!day && !onClock(b, F.every)) continue; if (x < 16 || x > W - 14 || x - busy < 44) continue; busy = x;
      var tx = day ? String(b.session).substr(5) : hhmm(b.time); g.fillStyle = day ? T.ink : T.muted; g.fillText(tx, x, F.H - 7); times.push(tx);
    }
    g.textAlign = "left"; F.cv.dataset.times = times.join(" ");
  }

  // ---- 11. the read-out: the candle under the cursor, or the last one
  function hoverIndex(F) {
    var h = CH.hover; if (!F || !h || h.x < 0 || h.x >= F.plotW || h.y >= F.H - F.TB) return -1;
    return Math.max(0, Math.min(F.n - 1, Math.round(F.n - 1 - CH.shift - (F.plotW - F.rpad - h.x) / F.slot)));
  }
  function hud(F) {
    if (!F) return; var hi = hoverIndex(F), k = hi < 0 ? F.n - 1 : hi, b = F.bars[k], a = [], c = [], good = "pos", bad = "neg";
    a.push([hhmm(b.time) + (b.forming ? " now" : "") + (b.eth ? " overnight" : ""), "muted"], ["O " + fmt(b.o)], ["H " + fmt(b.h)], ["L " + fmt(b.l)], ["C " + fmt(b.c), b.c >= b.o ? good : bad], [b.d == null ? "Δ n/a" : "Δ " + signed(b.d), b.d == null ? "muted" : b.d >= 0 ? good : bad], ["Vol " + fmt(b.v, 0)]);
    if ((b.bb || 0) + (b.bs || 0) > 0) a.push(["big " + (b.bb || 0) + " bought " + (b.bs || 0) + " sold"]);
    if (CH.ly.cvd && b.cvd != null) a.push(["CVD " + signed(b.cvd) + (b.cvdNote ? " (partial)" : ""), b.cvd >= 0 ? good : bad]);
    if (b.vwap && CH.ly.vwap) a.push(["VWAP " + fmt(b.vwap), "", "watch"]);
    if (CH.ly.ema && CH.emas && CH.emas.e9[k] != null) a.push(["EMA9 " + fmt(CH.emas.e9[k]), "", "ema1"]);
    if (CH.ly.ema && CH.emas && CH.emas.e21[k] != null) a.push(["EMA21 " + fmt(CH.emas.e21[k]), "", "ema2"]);
    var tks = {}, card = b.card || {}; (S.setups || []).forEach(function (t) { if (t && t.id) tks[t.id] = t; });
    (card.engine_setups || []).forEach(function (sg) { var tk = tks[sg.ticket]; c.push(["set-up " + sg.side + " " + sg.tag + " E " + fmt(sg.entry) + " S " + fmt(sg.stop) + " T " + fmt(sg.target) + (tk ? " · Laya " + tk.status : ""), sg.side === "Long" ? good : bad]); });
    var rv = card.laya_review; if (rv && rv.action) c.push(["Laya: " + String(rv.action).replace(/_/g, " ") + (rv.entry && /^alert/.test(rv.action) ? " E " + fmt(rv.entry) + (rv.stop ? " S " + fmt(rv.stop) : "") + (rv.target ? " T " + fmt(rv.target) : "") : ""), "", "accent"]);
    (card.model_watch || []).forEach(function (w) { c.push(["watch: " + ((MODEL[w.model] || [w.model])[0]) + " " + w.side, "", "watch"]); });
    if (b.abs && b.abs.length) c.push(["absorption: " + b.abs.map(function (x) { return x.absorbed + " at " + x.zone; }).join(", "), "", "accent"]);
    if (F.fp && F.fpRow) c.push(["footprint rows of " + F.fpRow + (F.fpRow === 1 ? " tick" : " ticks") + (F.fpRow > b.tpr ? ", imbalances from the engine's " + b.tpr + "-tick rows" : ""), "muted"]);
    if (!changedText("hud", JSON.stringify([a, c]))) return;
    var box = $("hud"); box.textContent = "";
    [a, c].forEach(function (list) { if (!list.length) return; var d = el("div"); list.forEach(function (t) { var e = el("span", t[1] || null, t[0]); if (t[2]) e.style.color = "var(--" + t[2] + ")"; d.appendChild(e); }); box.appendChild(d); });
  }
  function changedText(key, sig) { S.sig = S.sig || {}; if (S.sig[key] === sig) return false; S.sig[key] = sig; return true; }
