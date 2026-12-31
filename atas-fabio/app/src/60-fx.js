  // ------------------------------------------------------------------ motion: what is happening right now, on top of the chart
  // The chart itself (55-draw.js) already shows every trade the moment it arrives; this layer adds light to it: the forming
  // candle breathes with the speed of the tape, price moves leave an afterglow, big trades ripple. It runs only while the
  // desk is visible and live, at 30 frames a second when nothing special happens, and can be switched off (Motion).
  var FX = { items: [], raf: 0, at: 0, phase: 0, flow: 0, slideT: 0, price: null };
  function moving() { return CH.motion && !document.hidden && S.mode === "live" && S.liveOn && !!(S.live && S.live.forming) && Date.now() - S.liveAt < 3000; }
  function fxQueue() { if (!FX.raf) FX.raf = (window.requestAnimationFrame || setTimeout)(fxFrame); }
  /** A new candle: the picture glides one slot to the left instead of jumping (260 ms; prices are not animated). */
  function fxNewCandle() { if (moving()) FX.slideT = performance.now(); }
  function fxSlide() { if (!FX.slideT) return 0; var t = (performance.now() - FX.slideT) / 260; if (t >= 1 || t < 0) { FX.slideT = 0; return 0; } return Math.pow(1 - t, 3); }
  function fxPush(o) { if (!moving()) return; o.t0 = performance.now(); FX.items.push(o); if (FX.items.length > 60) FX.items.shift(); fxQueue(); }
  function fxCandleClosed(time) { fxPush({ k: "close", time: time, ms: 700 }); }
  function fxBigTrade(b) { fxPush({ k: "boom", b: b, ms: 900 }); }
  function fxPrice(last) { var p = FX.price; FX.price = last; if (p != null && last !== p && last > 0) fxPush({ k: "tick", from: p, to: last, ms: 420 }); }

  function fxFrame() {
    FX.raf = 0; var now = performance.now(), live = moving(), F = CH.geo, wait = !!(F && F.pending && F.pending.length && CH.motion && !document.hidden);
    if ((live || wait) && !FX.items.length && !FX.slideT && !CH.drag && now - FX.at < 31) { fxQueue(); return; }   // idle: 30 frames a second
    var dt = Math.min(0.1, (now - FX.at) / 1000); FX.at = now;
    safely(function () { fxDraw(now, dt, live); });
    if (FX.slideT) chartQueue();
    if (live || wait || FX.items.length) fxQueue();
  }

  function fxDraw(now, dt, live) {
    var cv = $("chartFx"), F = CH.geo, s = sized(cv); if (!s || !F) return;
    var g = s.g, T = theme(), W = F.plotW, add = T.light ? "source-over" : "lighter", k = F.n - 1, b = F.bars[k];
    FX.items = live ? FX.items.filter(function (o) { return now - o.t0 < o.ms; }) : [];
    g.save(); g.beginPath(); g.rect(0, 0, W, F.plotB); g.clip(); g.globalCompositeOperation = add;
    if (live && b.forming && F.i1 === k) {
      var x = F.cx(k), xl = x - F.bw / 2, yt = F.y(Math.max(b.o, b.c)), yb = F.y(Math.min(b.o, b.c)), yh = F.y(b.h), yl = F.y(b.l), yc = F.y(b.c), side = b.d > 0 ? T.buy : T.sell;
      var avg = 0, c = 0; for (var j = k - 1; j >= 0 && c < 20; j--, c++) avg += F.bars[j].v || 0;
      var usual = c ? avg / c / (F.tf / 1000) : 0, speed = Math.max(0.12, Math.min(1, usual ? pace() / usual / 2.5 : 0.3));   // 1 = 2.5 times the usual pace
      FX.phase += dt * 6.2832 * (0.45 + 1.1 * speed); FX.flow = (FX.flow + dt * (0.25 + 1.2 * speed)) % 1;
      var br = 0.5 + 0.5 * Math.sin(FX.phase);
      glowBox(g, side.base, xl, yt, F.bw, Math.max(2, yb - yt), Math.min(24, 10 + F.slot * 0.5) + 9 * br * speed, (T.light ? 0.2 : 0.26) + 0.34 * br * speed);   // breathing: faster and wider when the tape is fast
      if (yl - yh > 8 && !F.fp) {                                                    // the light inside runs the way the delta pushes
        var fy = b.d > 0 ? yl - (yl - yh) * FX.flow : yh + (yl - yh) * FX.flow, edge = Math.min(1, 4 * FX.flow * (1 - FX.flow));
        g.save(); g.beginPath(); g.rect(xl, yh, F.bw, yl - yh); g.clip(); glowDot(g, "#ffffff", x, fy, Math.max(8, F.bw * 1.5), 0.5 * edge); g.restore();
      }
      var ping = (now % 1400) / 1400, px = F.px(xl + F.bw) + 3; g.globalCompositeOperation = "source-over";
      var lc = b.c >= b.o ? T.buy : T.sell; g.strokeStyle = rgba(lc.base, 0.8 * (1 - ping)); g.lineWidth = 1.5; g.beginPath(); g.arc(px, yc, 2.5 + 9 * ping, 0, 6.2832); g.stroke();
      g.fillStyle = lc.hi; g.beginPath(); g.arc(px, yc, 2.6, 0, 6.2832); g.fill(); g.globalCompositeOperation = add;
    }
    FX.items.forEach(function (o) {
      var t = (now - o.t0) / o.ms, out = 1 - t, ease = 1 - Math.pow(1 - t, 3);
      if (o.k === "tick" && b.forming && F.i1 === k) {                               // the price path of the last moments, fading
        var a = F.y(o.from), z = F.y(o.to), cx = F.cx(k), col = o.to > o.from ? T.buy : T.sell;
        g.fillStyle = rgba(col.hi, 0.5 * out); g.fillRect(cx - F.bw / 2, Math.min(a, z) - 0.5, F.bw, Math.abs(a - z) + 1);
        g.fillStyle = rgba(col.base, 0.22 * out); g.fillRect(cx, z - 0.75, W - cx, 1.5);
      } else if (o.k === "boom") {                                                   // a big trade: a ripple where it printed
        var L = F.locate(o.b[0]); if (!L || L.i < F.i0 || L.i > F.i1) return;
        var by = F.y(o.b[1]), bc = o.b[3] === "B" ? T.buy : o.b[3] === "A" ? T.sell : T.accent, sz = Math.min(1, o.b[2] / (3 * ((S.live && S.live.big_trade_min) || 60)));
        glowDot(g, bc.base, L.x, by, 26 + 34 * sz, 0.75 * out * out);
        g.lineWidth = 2.2 * out + 0.4; g.strokeStyle = rgba(bc.hi, 0.9 * out); g.beginPath(); g.arc(L.x, by, 8 + (24 + 30 * sz) * ease, 0, 6.2832); g.stroke();
        for (var q = 0, m = 5 + Math.round(6 * sz); q < m; q++) { var an = q / m * 6.2832 + o.b[4] % 7, rr = 10 + (30 + 26 * sz) * ease; g.fillStyle = rgba(bc.hi, 0.9 * out); g.beginPath(); g.arc(L.x + Math.cos(an) * rr, by + Math.sin(an) * rr, 1.7 * out + 0.3, 0, 6.2832); g.fill(); }
        g.lineWidth = 1;
      } else if (o.k === "close") {                                                  // the candle just closed: light runs over it once
        for (var i = F.i1; i >= F.i0; i--) if (F.bars[i].time === o.time) {
          var B = F.bars[i], xx = F.cx(i) - F.bw / 2, h1 = F.y(B.h), l1 = F.y(B.l); g.save(); g.beginPath(); g.rect(xx - 1, h1, F.bw + 2, l1 - h1); g.clip();
          glowDot(g, "#ffffff", F.cx(i), l1 + (h1 - l1) * ease, Math.max(14, F.bw * 2), 0.95 * out); g.restore();
          glowBox(g, T.accent.base, xx, h1, F.bw, Math.max(2, l1 - h1), 12, 0.5 * out); break;
        }
      }
    });
    if (CH.motion) F.pending.forEach(function (p) {                                  // a set-up waiting for a decision
      var t = (now % 1200) / 1200; g.strokeStyle = rgba(p[2], 0.9 * (1 - t)); g.lineWidth = 2; g.beginPath(); g.arc(p[0], p[1], 8 + 24 * t, 0, 6.2832); g.stroke(); g.lineWidth = 1;
    });
    g.restore(); g.globalCompositeOperation = "source-over"; g.globalAlpha = 1;
    crosshair(F, g, T);
    cv.dataset.frames = String(+(cv.dataset.frames || 0) + 1);
  }

  function crosshair(F, g, T) {
    var h = CH.hover, i = hoverIndex(F); if (i < 0 || (CH.drag && CH.drag.moved)) return;
    var x = Math.round(F.xc(i)) + 0.5, W = F.plotW; g.strokeStyle = T.muted; g.setLineDash([4, 4]); g.globalAlpha = 0.85;
    g.beginPath(); g.moveTo(x, 0); g.lineTo(x, F.H - F.TB); g.stroke(); if (h.y <= F.plotB) hline(g, 0, W, h.y); g.setLineDash([]); g.globalAlpha = 1;
    g.textBaseline = "middle"; g.font = "600 11.5px " + T.mono;
    if (h.y <= F.plotB) {
      var p = Math.round((F.hi - (h.y - F.TOP) / F.plotH * (F.hi - F.lo)) / CH.tick) * CH.tick;
      g.fillStyle = T.ink; g.fillRect(W + 1, h.y - 10, F.AX - 1, 20); g.fillStyle = T.panel; g.fillText(fmt(p), W + 12, h.y + 0.5);
      if (CH.ly.profile && CH.prof && CH.prof.rows.length) {                         // how much traded there today
        var v = null, bk = CH.prof.bucket; for (var q = 0; q < CH.prof.rows.length; q++) { var r = CH.prof.rows[q]; if (p >= r[0] - 1e-6 && p < r[0] + bk - 1e-6) { v = r[1]; break; } }
        var tx = (v == null ? "no volume" : fmt(v, 0) + " contracts") + (CH.prof.eth ? " in the last cash session" : " today"); g.font = "500 10.5px " + T.body; var tw = g.measureText(tx).width + 12;
        g.fillStyle = rgba(T.panel, 0.9); g.fillRect(W - tw - 6, h.y - 20, tw, 16); g.fillStyle = T.ink; g.fillText(tx, W - tw, h.y - 11.5);
      }
    }
    var b = F.bars[i], tl = (b.session ? String(b.session).substr(5) + "  " : "") + hhmm(b.time); g.font = "600 11px " + T.mono; var w = g.measureText(tl).width + 14, x0 = Math.max(0, Math.min(W - w, x - w / 2));
    g.fillStyle = T.ink; g.fillRect(x0, F.H - F.TB + 1, w, F.TB - 1); g.fillStyle = T.panel; g.fillText(tl, x0 + 7, F.H - F.TB / 2 + 0.5); g.textBaseline = "alphabetic";
  }
