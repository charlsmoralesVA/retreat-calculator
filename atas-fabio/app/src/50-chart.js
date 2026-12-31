  // ------------------------------------------------------------------ the chart's data: real-time candles with Fabio's tools
  // Index-based x axis: one slot per candle, the forming candle (GET /live, 10x a second) at the right. Heatmap columns
  // (1 s) and big trades are placed inside their candle by time. Prices autoscale to the visible candles.
  var CH = { bars: {}, list: [], loaded: false, slot: 20, shift: 0, yZoom: 1, yPan: 0, hover: null, drag: null, queued: false, off: null, tick: 0.25,
             d3: true, motion: true, book: true, view: "flow",
             ly: { heat: true, bubbles: true, fp: true, abs: true, profile: true, value: true, vwap: true, ib: true, delta: true, gamma: true, ema: true, vol: true, cvd: true, stats: true, sig: true } };
  var FP_SLOT = 56;    // px per candle from which the footprint (bid x ask at every price) replaces the candle
  var MINI_SLOT = 26;  // px per candle from which each candle shows its volume by price beside it

  /** The engine's market map: from /live (every 100 ms, includes the forming candle) when live, else from /state. */
  function liveMap() { return (S.liveOn && S.live && S.live.market_map) || (S.state && S.state.market_map) || {}; }

  // ---- footprint rows, on the engine's fixed grid (CandleCard.FootprintRows): row = price in ticks / g, rounded down; a row
  //      is labelled by its highest tick
  function rowIndex(p, tick, g) { return Math.floor(Math.round(p / tick) / g + 1e-9); }
  /** [price, bid, ask] by tick to [row price, bid, ask, delta] high to low. */
  function groupRows(rows, tick, g) {
    g = Math.max(1, g || 1); var by = {};
    rows.forEach(function (r) { var k = rowIndex(r[0], tick, g), x = by[k] || (by[k] = [0, 0]); x[0] += r[1]; x[1] += r[2]; });
    return Object.keys(by).map(Number).sort(function (a, b) { return b - a; }).map(function (k) { return [(k * g + g - 1) * tick, by[k][0], by[k][1], by[k][1] - by[k][0]]; });
  }
  /**
   * Diagonal imbalances exactly as the engine computes them (CandleCard.LadderJson): the offer lifted in a row against the
   * bid hit one row lower, and the mirror. An untraded row inside the candle counts as 0; the candle's ends are not compared.
   */
  function imbalances(rows, tick, g, ratio) {
    ratio = ratio || 3; g = Math.max(1, g || 1);
    var at = {}, idx = rows.map(function (r) { var k = rowIndex(r[0], tick, g); at[k] = r; return k; }), lo = Math.min.apply(null, idx), hi = Math.max.apply(null, idx), bi = [], si = [], bk = [], sk = [];
    rows.forEach(function (r, n) {
      var k = idx[n];
      if (k - 1 >= lo) { var below = at[k - 1] ? at[k - 1][1] : 0; if (r[2] > 0 && r[2] >= ratio * Math.max(below, 1)) { bi.push(r[0]); bk.push(k); } }
      if (k + 1 <= hi) { var above = at[k + 1] ? at[k + 1][2] : 0; if (r[1] > 0 && r[1] >= ratio * Math.max(above, 1)) { si.push(r[0]); sk.push(k); } }
    });
    var stacked = function (ks) {                                                  // 3 or more neighbouring rows: [lowest, highest]
      ks = ks.slice().sort(function (a, b) { return a - b; }); var out = [], st = 0;
      for (var i = 1; i <= ks.length; i++) {
        if (i < ks.length && ks[i] - ks[i - 1] === 1) continue;
        if (i - st >= 3) out.push([at[ks[st]][0], at[ks[i - 1]][0]]); st = i;
      }
      return out;
    };
    return { bi: bi, si: si, sbi: stacked(bk), ssi: stacked(sk) };
  }

  // ---- candles
  function chartReset() { CH.bars = {}; CH.list = []; CH.loaded = false; CH.shift = 0; CH.slot = VIEWS.flow.slot; CH.rev = (CH.rev || 0) + 1; CH.heatImg = {}; CH.at = null; CH.form = null; CH.ended = null; CH.prof = null; }
  function chartMerge(list) {
    (list || []).forEach(function (c) { if (c && c.bar) CH.bars[c.seq] = c; });
    var keys = Object.keys(CH.bars).map(Number).sort(function (a, b) { return a - b; });
    if (keys.length > 600) { keys.slice(0, keys.length - 600).forEach(function (k) { delete CH.bars[k]; }); keys = keys.slice(-600); }
    CH.list = keys.map(function (k) { return CH.bars[k]; }); CH.rev = (CH.rev || 0) + 1;
    for (var i = CH.list.length - 1; i >= 0; i--) {
      var L = CH.list[i].footprint_ladder || CH.list[i].volume_by_price; if (!L) continue;
      if (L.tick) { CH.tick = L.tick; break; }
      if (L.rows_high_to_low && L.rows_high_to_low.length > 1) { CH.tick = Math.abs(L.rows_high_to_low[0][0] - L.rows_high_to_low[1][0]) / (L.ticks_per_row || 1) || CH.tick; break; }
    }
  }
  function exMs(t) { return Date.parse(String(t).substr(0, 19) + "Z"); }        // exchange wall clock, read as if UTC
  function chartTf() {
    var l = CH.list, tf = null;
    for (var i = Math.max(1, l.length - 30); i < l.length; i++) { var d = exMs(l[i].time) - exMs(l[i - 1].time); if (d > 0 && (tf === null || d < tf)) tf = d; }
    return tf || ((S.live && S.live.candle_minutes) || 5) * 60000;
  }
  /** One closed candle for the chart. No order flow (1-minute history): d and cvd are null, vol holds [price, volume] rows. */
  function closedBar(c) {
    if (c.$bar) return c.$bar;                                                       // each poll brings new card objects, so this never goes stale
    var b = c.bar, L = c.footprint_ladder, V = c.volume_by_price, cx = c.context || {}, none = !!c.order_flow || (!L && !!V);
    var o = { seq: c.seq, time: c.time, ms: exMs(c.time), session: c.session, o: b.open, h: b.high, l: b.low, c: b.close, v: b.volume, d: none ? null : b.delta, dva: none ? null : b.delta_vs_avg, card: c,
      rows: L && L.rows_high_to_low, vol: none && V ? V.rows_high_to_low : null, tpr: ((L || V) && (L || V).ticks_per_row) || 1, bi: (L && L.buy_imbalances) || [], si: (L && L.sell_imbalances) || [],
      sbi: (L && L.stacked_buy_imbalances) || [], ssi: (L && L.stacked_sell_imbalances) || [], abs: c.absorption || [], bigs: c.big_trades || null, bb: b.big_buys, bs: b.big_sells,
      poc: c.footprint && c.footprint.bar_poc, cvd: none ? null : cx.session_cumulative_delta, cvdNote: cx.session_cvd_note || "", vwap: cx.vwap, sd: cx.vwap_sd };
    Object.defineProperty(c, "$bar", { value: o, enumerable: false, configurable: true, writable: true });
    return o;
  }
  /** Closed candles plus the forming one, whose rows are grouped and compared exactly like the engine's. */
  function chartBars() {
    var out = CH.list.map(closedBar), f = S.live && S.live.forming, last = out[out.length - 1], was = CH.form, end;
    // a candle that has just ended stays as it last was until its finished card is here (some milliseconds): no gap and no flicker at the close
    if (was && (!f || f.time !== was.time)) { CH.ended = was.eth ? null : { bar: was, until: Date.now() + 3000 }; CH.form = null; }
    end = CH.ended;
    if (end && (Date.now() > end.until || (last && last.ms >= end.bar.ms) || (f && exMs(f.time) <= end.bar.ms))) end = CH.ended = null;
    if (end) { last = f ? Object.assign({}, end.bar, { forming: false }) : end.bar; out.push(last); }
    if (f && (!last || String(f.time) > String(last.time))) {
      if (!CH.form || CH.form.src !== S.live) {
        var mm = liveMap(), vw = mm.vwap || {}, eth = S.live.rth === false;             // overnight: not part of the cash session's VWAP, CVD, profile, EMAs
        var tk = S.live.tick || CH.tick, g = S.live.row_ticks || 1, rows = groupRows(f.rows || [], tk, g), im = rows.length ? imbalances(rows, tk, g) : { bi: [], si: [], sbi: [], ssi: [] }, poc = null, pv = -1;
        (f.rows || []).forEach(function (r) { if (r[1] + r[2] > pv) { pv = r[1] + r[2]; poc = r[0]; } });
        CH.form = { seq: "live", src: S.live, time: f.time, ms: exMs(f.time), session: "session" in f ? f.session : (last && last.session), eth: eth, o: f.open, h: f.high, l: f.low, c: f.close, v: f.volume, d: f.delta, dva: null,
          rows: rows, vol: null, tpr: g, bi: im.bi, si: im.si, sbi: im.sbi, ssi: im.ssi, abs: [], forming: true, closesIn: f.closes_in_s, bb: f.big_buys, bs: f.big_sells, poc: poc,
          cvd: eth ? null : mm.session_cumulative_delta, cvdNote: eth ? "" : (mm.session_cvd_note || ""), vwap: eth ? null : vw.vwap, sd: eth ? null : vw.sd };
      }
      out.push(CH.form);
    }
    return out;
  }
  /** Exchange-time offset of the live clock (heatmap and big trades are stamped in unix ms). */
  function exOffset() {
    var L = S.live, f = L && L.forming;
    if (f && f.closes_in_s != null && L.t) {
      var o = L.t + f.closes_in_s * 1000 - (L.candle_minutes || 5) * 60000 - exMs(f.time);
      CH.off = Math.round(o / 900000) * 900000;
    }
    return CH.off;
  }
  function ema(vals, n) { var k = 2 / (n + 1), e = null; return vals.map(function (v) { e = e == null ? v : v * k + e * (1 - k); return e; }); }

  // ---- levels: every line with its price, colour tone, short label, dash and weight
  function chartLevels() {
    var st = S.state || {}, mm = liveMap(), pr = st.prior_session || {}, lv = [];
    var add = function (grp, p, col, label, dash, w, kind) { if (CH.ly[grp] && p != null && !isNaN(p) && p > 0) lv.push({ p: +p, col: col, label: label, dash: dash || [], w: w || 1, kind: kind || "line" }); };
    add("value", pr.vah, "sell", "VAH", [], 1.6); add("value", pr.poc, "accent", "POC", [], 1.6); add("value", pr.val, "buy", "VAL", [], 1.6);
    var dv = mm.developing_value || {};
    add("value", dv.vah, "sell", "dVAH", [2, 3]); add("value", dv.poc, "accent", "dPOC", [2, 3]); add("value", dv.val, "buy", "dVAL", [2, 3]);
    var c3 = st.composition_3_month || {};
    (mm.volume_nodes_today || []).forEach(function (nd) { add("value", nd.price, "muted", nd.kind || "node", [1, 4], 1, "node"); });
    add("value", c3.vah, "muted", "3M VAH", [8, 3, 2, 3]); add("value", c3.poc, "muted", "3M POC", [8, 3, 2, 3]); add("value", c3.val, "muted", "3M VAL", [8, 3, 2, 3]);
    var ib = mm.initial_balance || {};
    var ibD = ib.complete === false ? "d" : "";                                             // still forming (the first hour): dIBH / dIBL
    add("ib", ib.high, "ink", ibD + "IBH", [6, 3]); add("ib", ib.low, "ink", ibD + "IBL", [6, 3]);
    var on = mm.overnight || {}, ld = mm.london || {};
    add("ib", on.high, "warn", "ONH", [5, 4]); add("ib", on.low, "warn", "ONL", [5, 4]);
    add("ib", ld.high, "warn", "LDN H", [1, 3]); add("ib", ld.low, "warn", "LDN L", [1, 3]);
    (mm.delta_levels_today || []).forEach(function (d) { add("delta", d.price, d.trade_side === "Short" ? "sell" : "buy", "Δ " + (d.trade_side === "Short" ? "sell" : "buy"), [3, 2], 1.8); });
    var sw = mm.swing_delta_level; if (sw) add("delta", sw.price, sw.trade_side === "Short" ? "sell" : "buy", "swing Δ", [3, 2], 1.8);
    var ol = st.options_levels, lastSess = CH.list.length ? CH.list[CH.list.length - 1].session : null;
    if (ol && ol.session && lastSess && ol.session !== lastSess) ol = null;              // another day's levels: stale, not drawn
    if (ol && ol.levels) ol.levels.forEach(function (l) { add("gamma", l.price, "gamma", String(l.name || "gamma").replace("Zero gamma", "0 gamma").slice(0, 10), [1, 2], 1.6); });
    return lv;
  }

  /** Today's volume at every price: the engine's own profile when live, else the sum of the session's footprints. */
  function sessionProfile(bars) {
    var n = bars.length, last = bars[n - 1], eth = !!last.eth, sess = last.session, i;
    if (eth) for (i = n - 1; i >= 0; i--) if (!bars[i].eth && bars[i].session) { sess = bars[i].session; break; }
    var live = !eth && S.liveOn && S.live && S.live.profile && S.live.profile.length ? S.live.profile : null;
    var key = [CH.rev, sess, live ? S.live.t : "", eth].join();
    if (CH.prof && CH.prof.key === key) return CH.prof;
    var out = { key: key, eth: eth, session: sess, bucket: CH.tick, rows: [] };            // rows: [lowest tick of the bucket, volume]
    if (live) out.rows = live.map(function (r) { return [r[0], r[1]]; });
    else {
      var mine = bars.filter(function (b) { return !b.eth && b.session === sess && (b.rows || b.vol); }), by = {};
      mine.forEach(function (b) { out.bucket = Math.max(out.bucket, b.tpr * CH.tick); });
      mine.forEach(function (b) {
        (b.rows || b.vol).forEach(function (r) { var k = Math.floor((r[0] - (b.tpr - 1) * CH.tick) / out.bucket + 1e-6); by[k] = (by[k] || 0) + (b.rows ? r[1] + r[2] : r[1]); });
      });
      out.rows = Object.keys(by).map(Number).sort(function (a, b) { return a - b; }).map(function (k) { return [k * out.bucket, by[k]]; });
    }
    return (CH.prof = out);
  }

  // ------------------------------------------------------------------ colours and sprites for the canvases
  // Read once per theme: asking the page for its colours on every frame costs more than drawing the candles.
  var TH = null, SPR = {}, RGB = {};
  function rgb(c) {
    if (RGB[c]) return RGB[c];
    var m = /^#([0-9a-f]{6})$/i.exec(c), v = m ? parseInt(m[1], 16) : 0; return (RGB[c] = [v >> 16, (v >> 8) & 255, v & 255]);
  }
  function rgba(c, a) { var r = rgb(c); return "rgba(" + r[0] + "," + r[1] + "," + r[2] + "," + a + ")"; }
  function mix(a, b, t) { var x = rgb(a), y = rgb(b); return "#" + [0, 1, 2].map(function (i) { return ("0" + Math.round(x[i] + (y[i] - x[i]) * t).toString(16)).slice(-2); }).join(""); }
  function theme() {
    if (TH) return TH;
    var s = getComputedStyle(document.documentElement), v = function (k) { return s.getPropertyValue("--" + k).trim(); };
    var tone = function (k) { var b = v(k); return { base: b, hi: v(k + "-hi") || mix(b, "#ffffff", 0.45), lo: v(k + "-lo") || mix(b, "#000000", 0.45) }; };
    TH = { light: document.documentElement.getAttribute("data-theme") === "light", mono: v("f-mono"), body: v("f-body"), display: v("f-display") };
    ["ink", "muted", "faint", "line", "panel", "chart-top", "chart-bot"].forEach(function (k) { TH[k] = v(k); });
    TH.panel2 = v("panel-2"); TH.panel3 = v("panel-3");
    ["accent", "buy", "sell", "watch", "warn", "gamma", "ema1", "ema2"].forEach(function (k) { TH[k] = tone(k); });
    TH.tone = function (k) { return k === "ink" || k === "muted" ? TH[k] : TH[k].base; };
    return TH;
  }
  function themeChanged() {
    TH = null; SPR = {}; S.lut = null; S.hp = null; CH.heatImg = {}; S.sig = {};
    if (S.liveShown) { renderHeat(); renderDom(); }
    chartQueue(); fxQueue();
  }
  function sprite(key, w, h, paint) { var c = SPR[key]; if (!c) { c = SPR[key] = document.createElement("canvas"); c.width = w; c.height = h; paint(c.getContext("2d"), w, h); } return c; }
  /** A soft light (or shadow) that follows a box of any height: a blurred square, its middle stretched. m: reach in px. */
  function glowBox(g, col, x, y, w, h, m, alpha) {
    if (alpha <= 0.01) return;
    var c = sprite("box" + col, 96, 96, function (q) { q.shadowColor = col; q.shadowBlur = 30; q.shadowOffsetX = 400; q.fillStyle = col; q.fillRect(-370, 30, 36, 36); });
    var cap = Math.min(m + 6, h / 2 + m), H = h + 2 * m - 2 * cap; g.globalAlpha = Math.min(1, alpha);
    g.drawImage(c, 0, 0, 96, 40, x - m, y - m, w + 2 * m, cap);
    if (H > 0) g.drawImage(c, 0, 40, 96, 16, x - m, y - m + cap, w + 2 * m, H);
    g.drawImage(c, 0, 56, 96, 40, x - m, y - m + cap + Math.max(0, H), w + 2 * m, cap);
    g.globalAlpha = 1;
  }
  function glowDot(g, col, x, y, r, alpha) {
    var c = sprite("dot" + col, 64, 64, function (q) { var k = q.createRadialGradient(32, 32, 0, 32, 32, 32); k.addColorStop(0, rgba(col, 0.95)); k.addColorStop(0.3, rgba(col, 0.5)); k.addColorStop(0.65, rgba(col, 0.13)); k.addColorStop(1, rgba(col, 0)); q.fillStyle = k; q.fillRect(0, 0, 64, 64); });
    g.globalAlpha = alpha; g.drawImage(c, x - r, y - r, 2 * r, 2 * r); g.globalAlpha = 1;
  }
  /** Big trades, [x, y, radius, side, size] in drawing order: every sphere, then every size that no later sphere covers. A
   *  number half hidden behind its neighbour could be read as another number, so it is left out (the list has them all). */
  function spheres(g, list) {
    var T = theme(), n = 0; list.forEach(function (s) { sphere(g, s[0], s[1], s[2], s[3]); });
    g.textAlign = "center"; g.textBaseline = "middle"; g.fillStyle = CH.d3 ? "#ffffff" : T.ink; g.strokeStyle = "rgba(4,10,14,.72)"; g.lineWidth = 2.6; g.lineJoin = "round";
    list.forEach(function (s, i) {
      var f = labelSize(s[2], s[4]); if (!f || labelCovered(list, i)) return;
      g.font = "600 " + f.toFixed(1) + "px " + T.mono; if (CH.d3) g.strokeText(s[4], s[0], s[1] + 0.5); g.fillText(s[4], s[0], s[1] + 0.5); n++;
    });
    g.textAlign = "left"; g.textBaseline = "alphabetic"; return n;
  }
  function labelSize(r, text) { var f = Math.min(12, Math.max(9, r * 0.78)); return r >= 9 && text.length * f * 0.6 < r * 1.9 ? f : 0; }     // the figures are 0.6 em wide
  function labelCovered(list, i) {
    var s = list[i], f = labelSize(s[2], s[4]), w = s[4].length * f * 0.3, h = f * 0.42;
    for (var j = i + 1; j < list.length; j++) {
      var o = list[j], dx = Math.max(0, Math.abs(o[0] - s[0]) - w), dy = Math.max(0, Math.abs(o[1] - s[1]) - h); if (dx * dx + dy * dy < o[2] * o[2]) return true;
    }
    return false;
  }
  /** A big trade: a glass ball (green bought at the offer, red sold at the bid) that lets the candle behind it show, or a flat disc with 3D off. */
  function sphere(g, x, y, r, side) {
    var T = theme(), t = side === "B" ? T.buy : side === "A" ? T.sell : { base: T.muted, hi: T.ink, lo: T.faint }, R = Math.max(2, Math.round(r * 2) / 2), dpr = Math.min(3, window.devicePixelRatio || 1);
    var pad = 4, sz = Math.ceil((R + pad) * 2 * dpr);
    var c = sprite("sph" + (CH.d3 ? "3" : "2") + side + R + "@" + dpr, sz, sz, function (q) {
      q.scale(dpr, dpr); var m = R + pad;
      if (!CH.d3) { q.fillStyle = rgba(t.base, 0.42); q.beginPath(); q.arc(m, m, R, 0, 6.2832); q.fill(); q.strokeStyle = t.base; q.lineWidth = 1.4; q.stroke(); return; }
      var disc = function (fill) { q.fillStyle = fill; q.beginPath(); q.arc(m, m, R, 0, 6.2832); q.fill(); };
      var b = q.createRadialGradient(m - R * 0.2, m - R * 0.25, R * 0.1, m, m, R);                     // the body: clear in the middle, dense at the edge
      b.addColorStop(0, rgba(t.base, 0.42)); b.addColorStop(0.55, rgba(t.base, 0.55)); b.addColorStop(0.86, rgba(t.base, 0.82)); b.addColorStop(1, rgba(t.lo, 0.95)); disc(b);
      var lit = q.createRadialGradient(m + R * 0.35, m + R * 0.5, 0, m + R * 0.35, m + R * 0.5, R * 0.8); lit.addColorStop(0, rgba(t.hi, 0.3)); lit.addColorStop(1, rgba(t.hi, 0)); disc(lit);   // light gathered at the far side
      var sp = q.createRadialGradient(m - R * 0.4, m - R * 0.46, 0, m - R * 0.4, m - R * 0.46, R * 0.34); sp.addColorStop(0, "rgba(255,255,255,.9)"); sp.addColorStop(0.4, "rgba(255,255,255,.3)"); sp.addColorStop(1, "rgba(255,255,255,0)"); disc(sp);   // the reflection
      q.strokeStyle = rgba(t.hi, 0.9); q.lineWidth = 1; q.beginPath(); q.arc(m, m, R - 0.5, 0, 6.2832); q.stroke();
    });
    g.drawImage(c, x - R - pad, y - R - pad, (R + pad) * 2, (R + pad) * 2);
  }
