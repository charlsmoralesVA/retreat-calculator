  // ------------------------------------------------------------------ Ask Laya (explicit click only)
  function ask() {
    var c = selectedCandle(); if (!c) return;
    if (!S.sample && !S.local) { $("answer").textContent = "Asking Laya needs the Claude app or claude.ai: it is not available in this view."; return; }
    var recent = S.candles.filter(function (x) { return x.seq < c.seq; }).slice(-6).map(function (x) {
      return { time: hhmm(x.time), bar: x.bar, zone: x.context && x.context.nearest_zone, laya: x.laya_review && x.laya_review.read };
    });
    var prompt = "You are Laya, an order-flow analyst who reads futures candles with Fabio's method: bias from value-area shifts and the "
      + "3-month composition (one counter-shift in a trend is a retracement), location at the prior VAH/VAL (faded inside value) or the POC "
      + "(a rejector after acceptance outside value), and confirmation by the battle of orders: one side absorbed (heavy delta, no result) "
      + "and the other winning in the body of the candle, after a struggle into the level rather than an effortless explosion. You react, "
      + "you do not predict.\n\nExplain this candle to the trader in plain words, in at most 120 words: who is in control and why "
      + "(effort vs result, footprint), what it means at this location, and what would confirm or invalidate a trade next. If nothing is "
      + "happening, say so. This is decision support, not financial advice.\n\nCANDLE (exchange time " + hhmm(c.time) + "):\n"
      + JSON.stringify(c) + "\n\nMARKET STATE:\n" + JSON.stringify(S.state || {}) + "\n\nPREVIOUS CANDLES:\n" + JSON.stringify(recent);
    var ctl = new AbortController(); S.askCtl = ctl;
    $("answer").textContent = "Thinking..."; $("askBtn").disabled = true; $("stopAsk").hidden = false;
    if (S.local) {
      var ac = cfg();
      fetch("/local/ask", { method: "POST", signal: ctl.signal, headers: { "Content-Type": "application/json", "X-Laya-Desk": "1" },
                            body: JSON.stringify({ prompt: prompt, model: ac.model, skill: ac.skill }) })
        .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || ("HTTP " + r.status)); return j; }); })
        .then(function (j) { $("answer").textContent = j.text || "(no answer)"; })
        .catch(function (e) { $("answer").textContent = e && e.name === "AbortError" ? "Stopped." : (e && e.message) || "Laya could not answer."; })
        .then(function () { $("askBtn").disabled = false; $("stopAsk").hidden = true; S.askCtl = null; });
      return;
    }
    S.sample(prompt, { signal: ctl.signal, modelTier: "default", onText: function (o) { $("answer").textContent = o.text; } })
      .then(function (r) { $("answer").textContent = r.text; })
      .catch(function (e) {
        var msg = { not_granted: "Asking Laya was not allowed for this page.", rate_limited: "Too many questions at once. Try again in a minute.", cancelled: "Stopped." }[e && e.code];
        $("answer").textContent = (e && e.text ? e.text + "\n\n" : "") + (msg || "Laya could not answer: " + ((e && e.message) || "unknown error"));
      })
      .then(function () { $("askBtn").disabled = false; $("stopAsk").hidden = true; S.askCtl = null; });
  }

  // ------------------------------------------------------------------ start
  function showExample(reason) {
    S.mode = "example";
    S.state = EX.state; S.candles = EX.candles; chartReset(); chartMerge(EX.candles); S.setups = EX.setups; S.plan = EX.plan || null; S.history = EX.history || null;
    CH.slot = Math.max(CH.slot, Math.min(46, Math.floor(($("chart").clientWidth - 104) * 0.78 / CH.list.length)));       // a short practice day: candles as wide as the chart allows
    $("exampleBanner").hidden = false;
    if (reason) $("exampleText").textContent = reason;
    setPill("bridgePill", "bridgeText", "wait", "Bridge: example data");
    $("startBtn").disabled = true;
    render();
  }

  loadLook();
  loadSettings();
  FIELDS.forEach(function (f) { $(f).addEventListener("change", saveSettings); });
  var openSettings = function (on) { $("settingsPanel").hidden = !on; $("settingsBtn").setAttribute("aria-expanded", String(on)); };
  $("settingsBtn").onclick = function () { openSettings($("settingsPanel").hidden); };
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !$("settingsPanel").hidden) { openSettings(false); $("settingsBtn").focus(); } });
  document.addEventListener("pointerdown", function (e) { if (!$("settingsPanel").hidden && !$("settingsPanel").contains(e.target) && e.target !== $("settingsBtn")) openSettings(false); });
  $("startBtn").onclick = toggleRunner;
  $("askBtn").onclick = ask;
  $("optSave").onclick = saveOptions;
  $("stopAsk").onclick = function () { if (S.askCtl) S.askCtl.abort(); };
  $("fpLive").onclick = function () { S.fpLive = !S.fpLive; S.fpTouched = true; if (S.sig) S.sig.fp = null; render(); };
  Array.prototype.forEach.call(document.querySelectorAll(".hf"), function (b) {
    b.onclick = function () {
      S.histFilter = b.getAttribute("data-f");
      Array.prototype.forEach.call(document.querySelectorAll(".hf"), function (x) { x.setAttribute("aria-pressed", String(x === b)); });
      renderHistory();
    };
  });
  eachBtn(".heatctl button[data-win]", function (b) { b.onclick = function () { setHeatWin(+b.dataset.win); }; });
  chartInit();
  showExample();                                   // complete at rest: the example renders before any capability answers
  if (/^https?:$/.test(location.protocol) && /^(localhost|127\.0\.0\.1)$/.test(location.hostname))
    localFetch("/local/info").then(function (info) { if (info && info.local) startLocal(info); }).catch(function () {});

  var claudeApi = window.claude;
  if (!claudeApi || typeof claudeApi.use !== "function") return;
  claudeApi.use("sample").then(function (s) { S.sample = s; if (!s) $("askBtn").disabled = true; }).catch(function () { $("askBtn").disabled = true; });
  claudeApi.use("desktop").then(function (d) {
    if (d && d.childProcess) {
      S.desktop = d; S.mode = "live"; S.state = null; S.candles = []; S.setups = []; S.selected = null; chartReset();
      $("exampleBanner").hidden = true;
      $("console").textContent = "Laya is off duty. Start her once the bridge shows connected.";
      d.window.setOptions({ titleBarStyle: "hiddenInset", dragHeight: 56, width: 1280, height: 860, minWidth: 760, minHeight: 560 }).catch(function () {});
      render(); updateTray(); poll(); pollLive();
      window.addEventListener("beforeunload", function () { if (S.proc) S.proc.kill("SIGTERM").catch(function () {}); });
    } else if (d && d.install) {
      d.install.state().then(function (st) {
        if (st === "available") { var b = $("installBtn"); b.hidden = false; b.onclick = function () { d.install.request().catch(function () {}); }; }
        else if (st === "installed") $("exampleText").textContent = "Example data. This desk is installed on this Mac: open it from its own app window to see your live candles.";
        else $("exampleText").textContent = "Example data. The live desk runs as an app installed from the Claude desktop app on your Mac.";
      }).catch(function () {});
    }
  }).catch(function () {});
