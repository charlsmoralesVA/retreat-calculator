  var $ = function (id) { return document.getElementById(id); };
  var EX = JSON.parse($("example-data").textContent);
  /** Everything the page knows. Prices, levels and flow come from the bridge only; the page computes no signal of its own. */
  var S = { live: null, heat: [], heatWin: 15, fpLive: false, liveOn: false, liveTry: 0, liveAt: 0, mode: "starting", desktop: null, sample: null, state: null,
            candles: [], setups: [], plan: null, selected: null, bigs: [], bigSeq: 0,
            proc: null, log: [], polling: false, lastAlertSeq: null, seenSetups: {}, seenDecided: {}, askCtl: null,
            local: null, runAfter: 0, seenAt: {}, tab: "laya" };

  // ------------------------------------------------------------------ settings (per-Mac convenience)
  var FIELDS = ["setPort", "setToken", "setRepo", "setPython", "setModel", "setSkill", "setNotify", "setTheme"];
  function loadSettings() {
    try { var v = JSON.parse(localStorage.getItem("laya-desk-settings") || "{}");
      FIELDS.forEach(function (f) { if (v[f] != null) $(f).value = v[f]; }); } catch (e) {}
    var host = document.documentElement.getAttribute("data-theme");
    if (host === "light" || host === "dark") $("setTheme").value = host; else applyTheme();
  }
  function applyTheme() { document.documentElement.setAttribute("data-theme", $("setTheme").value === "light" ? "light" : "dark"); themeChanged(); }
  function saveSettings() {
    try { var v = {}; FIELDS.forEach(function (f) { v[f] = $(f).value; }); localStorage.setItem("laya-desk-settings", JSON.stringify(v)); } catch (e) {}
    applyTheme();
  }
  function cfg() {
    var port = parseInt($("setPort").value, 10); if (!(port > 0 && port < 65536)) port = 8766;
    var token = $("setToken").value.trim(); if (!/^[A-Za-z0-9_\-]*$/.test(token)) token = "";
    return { port: port, token: token, repo: $("setRepo").value.trim() || "~/retreat-calculator/atas-fabio", python: $("setPython").value.trim() || "python3",
             model: $("setModel").value, skill: $("setSkill").value.trim(), notify: $("setNotify").value };
  }

  // ------------------------------------------------------------------ helpers
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function fmt(n, d) { if (n == null || isNaN(n)) return "-"; return Number(n).toFixed(d == null ? 2 : d); }
  function hhmm(t) { return t ? String(t).substr(11, 5) : "--:--"; }
  function sq(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'"; }               // single-quote for zsh
  function shPath(p) { return p.indexOf("~/") === 0 ? '"$HOME"/' + sq(p.slice(2)) : sq(p); }
  function chip(text, cls) { return el("span", "chip " + (cls || ""), String(text).replace(/_/g, " ")); }
  function signed(n, d) { return n == null || isNaN(n) ? "n/a" : (n > 0 ? "+" : "") + fmt(n, d == null ? 0 : d); }
  function setText(id, t) { var e = $(id); if (e.textContent !== t) e.textContent = t; }
  /** A display error must never stop the data loop or read as "bridge offline": it is reported, and the page carries on. */
  function safely(f) { try { f(); } catch (e) { setTimeout(function () { throw e; }, 0); } }
  /** Draws again only when what is shown changed (the tape and the panels are polled every 0.5 to 2.5 s). */
  function changed(key, value) { var sig = JSON.stringify(value); S.sig = S.sig || {}; if (S.sig[key] === sig) return false; S.sig[key] = sig; return true; }

  // ------------------------------------------------------------------ local dashboard (laya/desk_server.py on localhost)
  function localFetch(path, body) {
    var opt = body === undefined ? { cache: "no-store" }
      : { method: "POST", cache: "no-store", headers: { "Content-Type": "application/json", "X-Laya-Desk": "1" }, body: JSON.stringify(body) };
    return fetch(path, opt).then(function (r) {
      return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || ("HTTP " + r.status)); return j; });
    });
  }
  function startLocal(info) {
    S.local = info; S.mode = "live"; S.state = null; S.candles = []; S.setups = []; S.selected = null; chartReset();
    $("exampleBanner").hidden = true;
    ["setPort", "setToken", "setRepo", "setPython"].forEach(function (f) { var l = $(f).closest("label"); if (l) l.hidden = true; });   // the server's
    $("askBtn").disabled = false; $("startBtn").disabled = false;
    $("console").textContent = "Laya is off duty. Press Start Laya (she waits for the bridge by herself).";
    var bt = el("button", null, "Backtests"); bt.type = "button"; bt.id = "backtestsBtn";
    bt.onclick = function () { window.open("/reports/", "_blank", "noopener"); };
    $("settingsBtn").parentNode.insertBefore(bt, $("settingsBtn"));
    var qa = el("button", null, "QA"); qa.type = "button"; qa.id = "qaBtn";
    qa.onclick = function () { window.open("/qa", "_blank", "noopener"); };
    $("settingsBtn").parentNode.insertBefore(qa, $("settingsBtn"));
    render(); poll(); pollRunner(); pollLive();
  }
  function pollRunner() {
    if (!S.local) return;
    localFetch("/local/runner?after=" + S.runAfter).then(function (v) {
      v.lines.forEach(logLine); S.runAfter = v.next;
      var was = !!S.proc + String(S.elsewhere || ""); S.proc = v.running ? { local: true } : null; S.elsewhere = v.elsewhere || "";   // elsewhere: a Laya started outside this dashboard reads these candles
      if (was !== !!S.proc + S.elsewhere) renderRunner();
    }).catch(function () {}).then(function () { setTimeout(pollRunner, 2000); });
  }
  function askNotifyPermission() {
    try { if (window.Notification && Notification.permission === "default") { var r = Notification.requestPermission(); if (r && r.catch) r.catch(function () {}); } } catch (e) {}
  }

  // ------------------------------------------------------------------ bridge over curl (needs the installed app's full access)
  function curl(path, body) {
    if (S.local) return localFetch("/api" + path, body);
    var c = cfg();
    var url = "http://localhost:" + c.port + path;
    var cmd = "curl -s -m 8 -H 'Content-Type: application/json'" + (c.token ? " -H " + sq("X-Bridge-Token: " + c.token) : "")
            + (body ? " -X POST --data-binary @-" : "") + " " + sq(url);
    return S.desktop.childProcess.exec(cmd, { timeout: 10000, input: body ? JSON.stringify(body) : undefined }).then(function (r) {
      if (r.code !== 0 || !r.stdout) throw new Error("bridge not reachable on port " + c.port);
      return JSON.parse(r.stdout);
    });
  }

  /** The tape: the session of the newest candle from its open, at least the last 40 candles. */
  function tapeCandles() {
    var l = CH.list, n = l.length, i = n - 1; if (!n) return [];
    while (i > 0 && l[i - 1].session === l[n - 1].session) i--;
    return l.slice(Math.max(0, Math.min(i, n - 40)));
  }

  /** Every candle again: the one being read stays selected (found by its time), and old alerts are not announced a second time. */
  function startOver(got, restarted) {
    var sel = CH.bars[S.selected], t = sel && String(sel.time);
    CH.bars = {};
    if (!restarted) return;
    S.seenAt = {}; S.lastAlertSeq = null;
    if (S.follow === false && t) { var same = got.filter(function (c) { return String(c.time) === t; })[0]; S.selected = same ? same.seq : null; if (!same) S.follow = true; }
  }

  /** Poll now (a candle just closed: its card, set-up and Laya's verdict follow), or right after the poll in flight. */
  function kickPoll() {
    if (S.mode !== "live") return;
    if (S.polling) { S.pollAgain = true; return; }
    clearTimeout(S.pollTimer); poll();
  }
  function poll() {
    if (S.polling || S.mode !== "live") return;
    S.polling = true; S.pollAgain = false;
    var full = !CH.loaded;
    Promise.all([curl("/state"), curl("/candles?after=-1&limit=" + (full ? 300 : 40)), curl("/setups?status=all&limit=12"), curl("/plan")])
      .then(function (res) {
        var got = res[1].candles || [], run = res[1].run, had = CH.list.length ? CH.list[CH.list.length - 1].seq : null;
        var restarted = had != null && (run && CH.run ? run !== CH.run : res[1].last_seq < had);        // the engine started over: its candles may have other numbers
        // the engine restarted, or the computer slept: fetch every candle again, so nothing is missing, doubled or under a wrong number
        if (!full && (restarted || (had != null && got.length && got[0].seq > had + 1))) { CH.loaded = false; S.pollAgain = true; return; }
        // a restarted engine answers before it has loaded its history: the chart stays as it is until the candles are there
        if (had != null && !got.length && Date.now() - (S.emptyAt = S.emptyAt || Date.now()) < 20000) return;
        S.emptyAt = 0;
        if (full) startOver(got, restarted);
        CH.loaded = got.length > 0; CH.run = run;
        S.state = res[0]; chartMerge(got); S.candles = tapeCandles(); S.setups = res[2].setups || []; S.plan = res[3].plan || null;
        var lastC = S.candles[S.candles.length - 1];
        if (lastC && S.seenAt[lastC.seq] == null) S.seenAt[lastC.seq] = Date.now();
        setPill("bridgePill", "bridgeText", "on", "Bridge: connected");
        $("startBtn").disabled = !!S.elsewhere;
        safely(notifyNew); safely(render); safely(updateTray); pollHistory();
      })
      .catch(function (e) {
        setPill("bridgePill", "bridgeText", "off", "Bridge: offline");
        $("tapeMeta").textContent = "Not reachable: the bridge " + (S.local ? S.local.bridge : "on port " + cfg().port) + ". Start the feed (./start-laya.sh) or ATAS with the Fabio strategy.";
        updateTray();
      })
      .then(function () { S.polling = false; clearTimeout(S.pollTimer); S.pollTimer = setTimeout(poll, S.pollAgain ? 0 : pollDelay()); });
  }

  // Laya's verdict lands about 1 s after a candle closes, her full read about 3-5 s after: refresh fast around
  // each close and while her read is coming in, at an easy pace the rest of the time.
  function pollDelay() {
    var c = S.candles, last = c[c.length - 1], now = Date.now();
    if (S.emptyAt) return 400;
    if (!last) return 2500;
    var r = last.laya_review, seen = S.seenAt[last.seq] || now;
    if ((!r || r.provisional) && now - seen < 60000) return 500;
    var tf = null;
    for (var i = Math.max(1, c.length - 6); i < c.length; i++) {
      var d = Date.parse(String(c[i].time).substr(0, 19) + "Z") - Date.parse(String(c[i - 1].time).substr(0, 19) + "Z");
      if (d > 0 && (tf === null || d < tf)) tf = d;
    }
    var pub = last.published_utc ? Date.parse(last.published_utc) : NaN;
    if (tf && !isNaN(pub)) {
      var next = pub + tf;
      if (now >= next - 1500 && now <= next + 12000) return 500;
      if (now < next - 1500) return Math.max(500, Math.min(2500, next - 1500 - now));
    }
    return 2500;
  }
