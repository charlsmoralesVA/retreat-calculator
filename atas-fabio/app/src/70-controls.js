  // ------------------------------------------------------------------ pan, zoom, select, tools, views, tabs
  function chartHome() { CH.shift = 0; CH.at = null; CH.yZoom = 1; CH.yPan = 0; chartQueue(); }
  function chartZoom(f, ax) {
    if (CH.heatOnly) return heatZoom(f);
    var G = CH.geo, old = CH.slot, ns = Math.max(3, Math.min(220, old * f));
    if (G && ax != null && CH.shift !== 0) {                                          // keep the candle under the cursor where it is; at the latest, stay at the latest
      var rp = function (sl) { return Math.max(48, sl * 1.6, sl / 2 + G.profW * 0.92); };
      CH.shift += (G.plotW - rp(old) - ax) / old - (G.plotW - rp(ns) - ax) / ns;
    }
    CH.slot = ns; markView(null); chartQueue();
  }
  function heatZoom(f) {                                                                // zoom buttons on the heatmap: 5, 15 or 45 minutes
    var w = [5, 15, 45], i = w.indexOf(S.heatWin) + (f > 1 ? -1 : 1); setHeatWin(w[Math.max(0, Math.min(2, i))]);
  }
  function setHeatWin(m) { S.heatWin = m; eachBtn(".heatctl button[data-win]", function (o) { o.setAttribute("aria-pressed", String(+o.dataset.win === m)); }); safely(renderHeat); }
  function saveLook() { try { localStorage.setItem("laya-chart-layers", JSON.stringify(CH.ly)); localStorage.setItem("laya-chart-look", JSON.stringify({ d3: CH.d3, motion: CH.motion, book: CH.book, split: CH.split })); } catch (e) {} }
  function loadLook() {
    try {
      var ly = JSON.parse(localStorage.getItem("laya-chart-layers") || "null"), lk = JSON.parse(localStorage.getItem("laya-chart-look") || "null");
      if (ly) Object.keys(ly).forEach(function (k) { if (k in CH.ly) CH.ly[k] = !!ly[k]; });
      if (window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches) CH.motion = false;
      if (lk) ["d3", "motion", "book", "split"].forEach(function (k) { if (typeof lk[k] === "boolean") CH[k] = lk[k]; });
    } catch (e) {}
  }
  function eachBtn(sel, f) { Array.prototype.forEach.call(document.querySelectorAll(sel), f); }

  // Views: which tools are on and how close the chart is. All of them stay one click away in the tool rail.
  var VIEWS = {
    flow: { off: [], slot: 20 },
    footprint: { off: ["heat", "bubbles", "ema"], slot: 118 },
    profile: { off: ["heat", "bubbles", "fp", "abs", "ema", "stats"], slot: 12 },
    heat: null,                                                                      // the order book second by second takes the stage; tools and zoom stay as they are
    clean: { off: ["heat", "bubbles", "fp", "abs", "profile", "ib", "delta", "gamma", "ema", "cvd", "stats"], slot: 14 }
  };
  function markView(v) { CH.view = v; eachBtn("#views button", function (b) { b.setAttribute("aria-checked", String(b.dataset.view === v)); }); }
  function setView(v) {
    var d = VIEWS[v]; CH.heatOnly = v === "heat"; showHeat(); if (!d) { markView(v); return; }
    Object.keys(CH.ly).forEach(function (k) { CH.ly[k] = d.off.indexOf(k) < 0; });
    CH.slot = d.slot; markView(v); showTools(); saveLook(); chartHome();
  }
  /** The heatmap pane: alone on the stage (Heatmap), under the candles (Split), or away. */
  function showHeat() {
    var on = CH.heatOnly || CH.split; $("charts").classList.toggle("heat", !!CH.heatOnly); $("charts").classList.toggle("split", !!CH.split);
    $("livePanel").hidden = !on; if (on) safely(renderHeat); chartQueue();
  }
  function showTools() {
    eachBtn(".ctools button[data-ly]", function (b) { b.setAttribute("aria-pressed", String(!!CH.ly[b.dataset.ly])); });
    $("d3Btn").setAttribute("aria-pressed", String(CH.d3)); $("motionBtn").setAttribute("aria-pressed", String(CH.motion)); $("bookBtn").setAttribute("aria-pressed", String(CH.book)); $("splitBtn").setAttribute("aria-pressed", String(!!CH.split));
  }
  function showTab(name) {
    S.tab = name; eachBtn("#tabs button", function (b) { var on = b.dataset.tab === name; b.setAttribute("aria-selected", String(on)); b.tabIndex = on ? 0 : -1; });
    eachBtn(".pane", function (p) { p.hidden = p.dataset.pane !== name; });
    if (name === "candle" && S.fpLive && S.live && S.live.forming) renderLiveFootprint();
    if (name === "log") { var c = $("console").parentNode.parentNode; c.scrollTop = c.scrollHeight; }
  }

  function chartInit() {
    var cv = $("chart"), pos = function (e) { var r = cv.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
    var over = function () {                                                          // the read-out follows the cursor; the chart is redrawn only if that candle has a plan to show
      var F = CH.geo, i = hoverIndex(F); if (F && i !== CH.hovI) { if (F.planAt && (F.planAt[i] || F.planAt[CH.hovI])) chartQueue(); CH.hovI = i; hud(F); } fxQueue();
    };
    cv.addEventListener("pointerdown", function (e) {
      var p = pos(e), G = CH.geo; if (e.button > 0) return; CH.drag = { x: p.x, y: p.y, shift: CH.shift, yZoom: CH.yZoom, yPan: CH.yPan, axis: G && p.x > G.plotW, moved: false };
      try { cv.setPointerCapture(e.pointerId); } catch (x) {}
    });
    cv.addEventListener("pointermove", function (e) {
      var p = pos(e), d = CH.drag, G = CH.geo; CH.hover = p; cv.classList.toggle("axis", !!(G && p.x > G.plotW));
      if (d) {
        if (Math.abs(p.x - d.x) + Math.abs(p.y - d.y) > 3) { d.moved = true; cv.classList.add("grab"); }
        if (d.axis) CH.yZoom = Math.max(0.12, Math.min(8, d.yZoom * Math.exp((p.y - d.y) / 160)));
        else { CH.shift = d.shift + (p.x - d.x) / CH.slot; if (G && (CH.yZoom < 0.98 || G.fp)) CH.yPan = d.yPan + (p.y - d.y) / G.plotH * (G.hi - G.lo); }   // stretched scale: drag up and down too
        chartQueue();
      }
      over();
    });
    cv.addEventListener("pointerup", function () {
      var d = CH.drag, G = CH.geo; CH.drag = null; cv.classList.remove("grab");
      if (d && !d.moved && G && d.x < G.plotW) {
        var b = G.bars[Math.round(G.n - 1 - CH.shift - (G.plotW - G.rpad - d.x) / CH.slot)];
        if (b && b.forming) { S.fpLive = true; S.fpTouched = true; showTab("candle"); render(); }
        else if (b) { showTab("candle"); selectCandle(b.seq); }
      }
      chartQueue();
    });
    cv.addEventListener("pointercancel", function () { CH.drag = null; cv.classList.remove("grab"); });
    cv.addEventListener("pointerleave", function () { if (!CH.drag) { CH.hover = null; over(); } });
    cv.addEventListener("dblclick", chartHome);
    cv.addEventListener("wheel", function (e) {
      e.preventDefault(); var k = e.deltaMode === 1 ? 16 : 1;
      if (!e.ctrlKey && (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey)) { CH.shift -= k * (e.deltaX || e.deltaY) / CH.slot; chartQueue(); return; }
      chartZoom(Math.exp(-k * e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), pos(e).x);
    }, { passive: false });
    cv.addEventListener("keydown", function (e) {
      var k = e.key, v = Object.keys(VIEWS)[+k - 1];
      if (k === "ArrowLeft") CH.shift += 3; else if (k === "ArrowRight") CH.shift -= 3;
      else if (k === "+" || k === "=") return chartZoom(1.25), e.preventDefault();
      else if (k === "-") return chartZoom(0.8), e.preventDefault();
      else if (k === "Home" || k === "End") return chartHome(), e.preventDefault();
      else if (v && !e.metaKey && !e.ctrlKey) return setView(v), e.preventDefault();
      else return;
      e.preventDefault(); chartQueue();
    });
    $("chZoomIn").onclick = function () { chartZoom(1.35); }; $("chZoomOut").onclick = function () { chartZoom(1 / 1.35); }; $("chLatest").onclick = chartHome;
    eachBtn(".ctools button[data-ly]", function (b) {
      b.onclick = function () {
        var k = b.dataset.ly; CH.ly[k] = !CH.ly[k]; if (!CH.heatOnly) markView(null); else if (["value", "vwap", "ib", "delta", "gamma"].indexOf(k) < 0) { CH.heatOnly = false; showHeat(); markView(null); }   // levels are on the heatmap too
        if (k === "fp" && CH.ly.fp && CH.slot < FP_SLOT) { CH.slot = 118; CH.shift = 0; CH.at = null; }   // footprint on: zoom in so it can be read
        showTools(); saveLook(); chartQueue();
      };
    });
    eachBtn("#views button", function (b) { b.onclick = function () { setView(b.dataset.view); }; });
    $("d3Btn").onclick = function () { CH.d3 = !CH.d3; SPR = {}; showTools(); saveLook(); chartQueue(); if (S.liveShown) renderHeat(); };
    $("motionBtn").onclick = function () { CH.motion = !CH.motion; showTools(); saveLook(); FX.items = []; FX.slideT = 0; fxQueue(); };
    $("bookBtn").onclick = function () { CH.book = !CH.book; showTools(); saveLook(); renderDom(); chartQueue(); };
    $("splitBtn").onclick = function () { CH.split = !CH.split; if (CH.heatOnly) { CH.heatOnly = false; CH.split = true; markView(null); } showTools(); saveLook(); showHeat(); };
    var heat = $("heat"); heat.addEventListener("pointermove", function (e) { var r = heat.getBoundingClientRect(); S.heatAt = { x: e.clientX - r.left, y: e.clientY - r.top }; safely(renderHeat); });
    heat.addEventListener("pointerleave", function () { S.heatAt = null; safely(renderHeat); });
    eachBtn("#tabs button", function (b, i) {
      b.onclick = function () { showTab(b.dataset.tab); };
      b.onkeydown = function (e) { var a = document.querySelectorAll("#tabs button"), d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0; if (!d) return; var n = a[(i + d + a.length) % a.length]; n.focus(); showTab(n.dataset.tab); };
    });
    // sizes: the window, the ladder opening, the fonts arriving, the tab coming back
    if (window.ResizeObserver) { var ro = new ResizeObserver(function () { chartQueue(); fxQueue(); }); ro.observe($("cwrap")); new ResizeObserver(function () { safely(renderDom); }).observe($("dom")); new ResizeObserver(function () { safely(renderHeat); }).observe($("heat")); }
    window.addEventListener("resize", chartQueue);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) { FX.items = []; chartQueue(); if (S.liveShown) renderHeat(); } });
    if (document.fonts && document.fonts.load) {
      Promise.all(["400 11px 'IBM Plex Mono'", "500 11px 'IBM Plex Mono'", "600 11px 'IBM Plex Mono'", "500 11px 'IBM Plex Sans'"].map(function (f) { return document.fonts.load(f); })).then(function () { SPR = {}; chartQueue(); if (S.liveShown) renderHeat(); }).catch(function () {});
    }
    showTools(); showHeat(); markView(Object.keys(CH.ly).every(function (k) { return CH.ly[k]; }) ? "flow" : null);
  }
  function chartMeta() {
    var tfm = Math.round(chartTf() / 60000), live = S.liveOn && S.live && S.live.forming;
    setText("chartMeta", tfm + "-min candles · " + (S.mode === "example" ? "example data (the heatmap and bubbles need the live feed)"
      : live ? "live: candle, footprint, bubbles and order book update 10× a second"
      : "closed candles (the forming candle, heatmap and bubbles come with the IB or Databento feed)"));
  }
