  // ------------------------------------------------------------------ notifications and menu bar
  function notify(body, kind) {
    var n = cfg().notify;
    if (n === "off" || (n === "alerts" && kind !== "alert")) return;
    if (S.local) {
      try { if (window.Notification && Notification.permission === "granted") new Notification("Laya", { body: body.slice(0, 300) }); } catch (e) {}
      return;
    }
    if (!S.desktop || !S.desktop.notification) return;
    S.desktop.notification.show({ body: body.slice(0, 300) }).catch(function () {});
  }
  function notifyNew() {
    var maxSeq = S.candles.reduce(function (m, c) { return Math.max(m, c.seq); }, -1);
    if (S.lastAlertSeq === null) {                                   // first contact: no backlog of old alerts
      S.lastAlertSeq = S.candles.some(function (c) { return c.seq === maxSeq && !c.laya_review; }) ? maxSeq - 1 : maxSeq;   // her read of the newest candle may still come
      S.setups.forEach(function (t) { S.seenSetups[t.id] = 1; if (t.status !== "pending") S.seenDecided[t.id] = 1; });
      return;
    }
    S.candles.forEach(function (c) {
      var r = c.laya_review;
      if (c.seq > S.lastAlertSeq && r && /^alert/.test(r.action || "")) {
        notify("Laya " + r.action.replace("_", " ") + " " + hhmm(c.time) + ": " + (r.provisional ? "her read follows in a few seconds" : r.read), "alert");
      }
    });
    if (maxSeq > S.lastAlertSeq && S.candles.some(function (c) { return c.seq === maxSeq && c.laya_review; })) S.lastAlertSeq = maxSeq;
    S.setups.forEach(function (t) {
      if (!S.seenSetups[t.id]) { S.seenSetups[t.id] = 1; if (t.setup) notify("Set-up " + t.setup.side + " " + t.setup.tag + " at " + t.setup.entry + " - waiting for Laya", "setup"); }
      if (t.status !== "pending" && !S.seenDecided[t.id]) { S.seenDecided[t.id] = 1; notify("Laya " + t.status + ": " + (t.reason || ""), "decision"); }
    });
  }
  function updateTray() {
    if (!S.desktop || !S.desktop.tray) return;
    var last = S.candles[S.candles.length - 1], r = last && last.laya_review;
    var title = S.mode !== "live" ? "Laya" : !S.state ? "Laya offline" :
      ("Laya " + (S.state.bias ? (S.state.bias.final === "Bullish" ? "▲" : S.state.bias.final === "Bearish" ? "▼" : "◆") : "") + " "
       + fmt(S.state.last_price) + (r ? " " + (r.action || "") : "")).slice(0, 30);
    S.desktop.tray.set({ title: title, toolTip: (r ? r.read : "Laya Tape Desk").slice(0, 100), menu: [
      { label: "Show the desk", click: function () { S.desktop.window.show().catch(function () {}); } },
      { label: S.proc ? "Stop Laya" : "Start Laya", enabled: S.mode === "live", click: function () { toggleRunner(); } }
    ] }).catch(function () {});
  }

  // ------------------------------------------------------------------ Laya runner (python laya_runner.py)
  function logLine(s) {
    S.log.push(s); if (S.log.length > 300) S.log.splice(0, S.log.length - 300);
    var box = $("console"); box.textContent = S.log.join("\n"); box.scrollTop = box.scrollHeight;
  }
  function toggleRunner() { if (S.proc) stopRunner(); else startRunner(); }
  function startRunner() {
    if (S.local) {
      if (S.proc) return;
      askNotifyPermission();
      var lc = cfg();
      localFetch("/local/runner/start", { model: lc.model, skill: lc.skill })
        .then(function (v) { if (v && v.running === false) return; S.proc = { local: true }; renderRunner(); })
        .catch(function (e) { logLine("could not start Laya: " + e.message); });
      return;
    }
    if (!S.desktop || !S.desktop.childProcess || S.proc) return;
    var c = cfg();
    var cmd = "cd " + shPath(c.repo) + " && test -f laya/laya_runner.py && exec " + c.python + " -u laya/laya_runner.py --bridge "
            + sq("http://localhost:" + c.port) + (c.token ? " --token " + sq(c.token) : "") + (c.model ? " --model " + sq(c.model) : "")
            + (c.skill ? " --skill-command " + sq(c.skill) : "");
    S.log = []; logLine("$ " + cmd);
    var p = S.desktop.childProcess.spawn("/bin/zsh", ["-lc", cmd]);
    S.proc = p;
    var buf = "";
    var onData = function (chunk) { buf += chunk; var lines = buf.split("\n"); buf = lines.pop(); lines.forEach(logLine); };
    p.stdout.on("data", onData); p.stderr.on("data", onData);
    p.on("error", function (e) { logLine("could not start Laya: " + e.message); });
    p.on("exit", function (code) {
      if (buf) logLine(buf); buf = "";
      logLine(code === 1 ? "Laya stopped. Check the atas-fabio folder in Settings (laya/laya_runner.py must be inside it)." : "Laya stopped (exit " + code + ").");
      S.proc = null; renderRunner(); updateTray();
    });
    renderRunner(); updateTray();
  }
  function stopRunner() {
    var p = S.proc; if (!p) return;
    if (S.local) { localFetch("/local/runner/stop", {}).catch(function (e) { logLine("could not stop Laya: " + e.message); }); return; }
    p.kill("SIGINT").catch(function () {});
    setTimeout(function () { if (S.proc === p) p.kill("SIGTERM").catch(function () {}); }, 2000);
  }
  function renderRunner() {
    var b = $("startBtn"), other = !S.proc && !!S.elsewhere;
    b.textContent = S.proc ? "Stop Laya" : "Start Laya"; if (S.mode === "live") b.disabled = other;
    b.title = other ? "Laya already reads these candles: she was started outside this dashboard (process " + S.elsewhere + "). Stop her there first; two would read every candle twice." : "";
    if (S.proc) setPill("layaPill", "layaText", "on", "Laya: on duty"); else if (other) setPill("layaPill", "layaText", "on", "Laya: on duty (started outside this dashboard)"); else setPill("layaPill", "layaText", "", "Laya: off duty");
  }
  function setPill(id, textId, cls, text) { $(id).className = "pill " + cls; $(textId).textContent = text; }

  // ------------------------------------------------------------------ set-up decision by hand
  function decide(id, approve) {
    if (S.mode !== "live" || !/^[A-Za-z0-9\-]+$/.test(id)) return;
    curl("/setups/" + id + "/decision", { approve: approve, reason: (approve ? "approved" : "rejected") + " by the trader on the desk" })
      .then(poll).catch(function (e) { logLine("decision not sent: " + e.message); });
  }
