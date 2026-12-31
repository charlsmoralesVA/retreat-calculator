  // ------------------------------------------------------------------ signal history (QA): GET /history on the bridge
  var HIST_KINDS = ["signal_created", "signal_decision", "signal_warning", "signal_closed", "signal_blocked", "laya_alert_opened",
    "laya_alert_closed", "laya_watch_opened", "laya_watch_closed", "shadow_signal_created", "shadow_closed", "candidate_closed", "audit"];
  function pollHistory() {
    if (S.mode !== "live" || S.histBusy || Date.now() - (S.histAt || 0) < 4000) return;
    S.histBusy = true;
    curl("/history?limit=1500&kind=" + HIST_KINDS.join("%2C"))
      .then(function (j) { S.history = j.events || []; S.histAt = Date.now(); renderHistory(); })
      .catch(function () {})
      .then(function () { S.histBusy = false; });
  }
  function histItems() {
    var items = {}, order = [];
    var item = function (id, src) { if (!items[id]) { items[id] = { id: id, src: src, events: [] }; order.push(id); } return items[id]; };
    (S.history || []).forEach(function (e, i) {
      var k = e.kind;
      if (k === "candidate_closed") { if (e.reason !== "became_signal") item("c" + i, "nottaken").events.push(e); return; }
      if (k === "signal_blocked") { item("b" + i, "nottaken").events.push(e); return; }
      if (k === "audit") { item("a" + i, "audit").events.push(e); return; }
      if (k === "laya_watch_opened") { item("w" + e.seq, "lwatch").events.push(e); return; }
      if (k === "laya_watch_closed") { item("w" + e.opened_seq, "lwatch").events.push(e); return; }
      if (!e.id) return;
      item(e.id, /^laya-/.test(e.id) ? "laya" : /^watch-/.test(e.id) ? "watch" : "engine").events.push(e);
    });
    return order.map(function (id) { return items[id]; });
  }
  function histLine(e) {
    var k = e.kind, t = hhmm(e.bar_time) + "  ";
    if (k === "signal_created" || k === "shadow_signal_created")
      return t + "created: entry " + fmt(e.entry) + ", stop " + fmt(e.stop) + ", target " + fmt(e.target) + "; " + e.required_met + "/" + e.required_total + " rules, "
        + e.confluence_met + "/" + e.confluence_total + " confluences" + (e.reason ? " - " + e.reason : "");
    if (k === "signal_decision") return "Laya " + e.status + (e.seconds != null ? " in " + e.seconds + " s" : "") + (e.reason ? ": " + e.reason : "");
    if (k === "signal_warning") return t + e.warning.replace(/_/g, " ") + ": " + e.detail;
    if (/_closed$/.test(k) && e.outcome != null)
      return t + "ended: " + e.outcome.replace(/_/g, " ") + " at " + fmt(e.exit) + " (" + (e.points >= 0 ? "+" : "") + fmt(e.points) + " points"
        + (e.r != null ? ", " + (e.r >= 0 ? "+" : "") + fmt(e.r) + " R" : "") + "), best " + fmt(e.best_points) + ", worst " + fmt(e.worst_points) + ", " + e.candles + " candles";
    if (k === "laya_alert_opened") return t + "alert (" + (e.confidence != null ? e.confidence + "%" : "?") + "): " + (e.read || "") + (e.invalid_if ? "  invalid if " + e.invalid_if : "");
    if (k === "laya_watch_opened") return t + "watching" + (e.model ? " (" + e.model + ")" : "") + ": " + (e.read || "") + (e.invalid_if ? "  invalid if " + e.invalid_if : "");
    if (k === "laya_watch_closed") return t + "watch ended: " + e.reason + " after " + e.candles + " candles" + (e.read ? " - " + e.read : "");
    return t + k;
  }
  function renderHistory() {
    var box = $("hist"); if (!box || !changed("hist", [S.histFilter, S.mode, (S.history || []).length, (S.history || []).slice(-1)])) return;
    var f = S.histFilter || "all", all = histItems();
    var sig = all.filter(function (x) { return x.src === "engine" || x.src === "laya" || x.src === "watch"; });
    var closedOf = function (x) { return x.events.filter(function (e) { return /_closed$/.test(e.kind) && e.outcome != null; })[0]; };
    var tally = function (src) {
      var xs = sig.filter(function (x) { return x.src === src; }), w = 0, l = 0, o = 0, r = 0;
      xs.forEach(function (x) { var c = closedOf(x); if (!c) o++; else if (c.outcome === "target") w++; else if (/^stop/.test(c.outcome)) l++; if (c && c.r != null) r += c.r; });
      return xs.length + (xs.length ? " (" + w + " target, " + l + " stop" + (o ? ", " + o + " open" : "") + (w + l ? ", " + (r >= 0 ? "+" : "") + r.toFixed(1) + " R" : "") + ")" : "");
    };
    var viol = all.filter(function (x) { return x.src === "audit" && x.events[0].severity === "violation"; }).length;
    $("histSum").textContent = "Engine signals " + tally("engine") + " · Laya alerts " + tally("laya") + " · models on watch " + tally("watch")
      + " · not taken " + all.filter(function (x) { return x.src === "nottaken"; }).length + " · audit violations " + viol;
    var show = all.filter(function (x) {
      return f === "all" ? (x.src === "engine" || x.src === "laya" || x.src === "watch")
           : f === "laya" ? (x.src === "laya" || x.src === "lwatch") : x.src === f;
    }).reverse().slice(0, 80);
    box.textContent = "";
    if (!show.length) {
      box.appendChild(el("li", "empty", S.mode !== "live" && !S.history ? "Signal history appears here when the bridge runs (live or practice)."
        : f === "audit" ? "No audit findings: every call so far follows Fabio's rules." : "Nothing yet in this view."));
      return;
    }
    var lastDay = (S.history[S.history.length - 1] || {}).bar_time;
    lastDay = lastDay ? String(lastDay).substr(0, 10) : "";
    show.forEach(function (x) {
      var e0 = x.events[0], li = el("li"), body = el("div", "body"), head = el("div", "head");
      var day = String(e0.bar_time || "").substr(0, 10);
      var tc = el("div", "t", hhmm(e0.bar_time)); if (day && day !== lastDay) tc.appendChild(el("small", null, day.substr(5)));
      li.appendChild(tc);
      var side = e0.side || "";
      var arrow = side === "Long" ? "▲ " : side === "Short" ? "▼ " : "";
      if (x.src === "audit") {
        head.appendChild(chip(e0.severity || "finding", e0.severity || ""));
        head.appendChild(el("span", "ttl", (e0.rule || "").replace(/_/g, " ")));
        body.appendChild(head); body.appendChild(el("div", "why", e0.message + " (Laya: " + e0.action + " / " + e0.phase + ")"));
      } else if (x.src === "nottaken") {
        head.appendChild(el("span", "ttl", arrow + (e0.tag || e0.model || "")));
        head.appendChild(chip(e0.kind === "signal_blocked" ? "blocked" : e0.reason || "", e0.reason === "zone_broke" ? "loss" : ""));
        if (e0.zone_price) head.appendChild(el("span", "muted mono", "@ " + fmt(e0.zone_price)));
        body.appendChild(head);
        body.appendChild(el("div", "why", e0.detail || e0.reason || ""));
        if (e0.failed_categories && e0.failed_categories.length) body.appendChild(el("div", "why", "Fabio pillar not met: " + e0.failed_categories.join(", ")));
      } else if (x.src === "lwatch") {
        var cw = x.events.filter(function (e) { return e.kind === "laya_watch_closed"; })[0];
        head.appendChild(chip("Laya watch", "watch")); head.appendChild(el("span", "ttl", e0.model || e0.phase || ""));
        head.appendChild(chip(cw ? cw.reason.split(" (")[0] : "watching", cw ? (/promoted/.test(cw.reason) ? "win" : "") : "open"));
        body.appendChild(head); body.appendChild(el("div", "why", (e0.read || "") + (e0.invalid_if ? "  Invalid if " + e0.invalid_if + "." : "")));
      } else {
        var c = closedOf(x), dec = x.events.filter(function (e) { return e.kind === "signal_decision"; })[0];
        head.appendChild(chip(x.src === "engine" ? "engine" : x.src === "laya" ? "Laya alert" : "model on watch", x.src === "engine" ? "engine" : x.src === "laya" ? (side === "Long" ? "alert_long" : "alert_short") : "watch"));
        head.appendChild(el("span", "ttl", arrow + (e0.tag || e0.model || (x.src === "laya" ? "alert" : ""))));
        if (dec) head.appendChild(chip(dec.status, dec.status === "approved" ? "watch" : ""));
        head.appendChild(chip(c ? c.outcome.split(" (")[0].replace(/_/g, " ") : "open", !c ? "open" : c.outcome === "target" ? "win" : /^stop/.test(c.outcome) ? "loss" : ""));
        if (c) head.appendChild(el("span", "r mono " + (c.points >= 0 ? "pos" : "neg"), (c.r != null ? (c.r >= 0 ? "+" : "") + fmt(c.r) + " R  " : "") + (c.points >= 0 ? "+" : "") + fmt(c.points) + " pts"));
        body.appendChild(head);
        var lv = el("div", "levels");
        lv.appendChild(el("span", null, "Entry " + fmt(e0.entry))); lv.appendChild(el("span", null, "Stop " + fmt(e0.stop))); lv.appendChild(el("span", null, "Target " + fmt(e0.target)));
        if (e0.rr != null) lv.appendChild(el("span", "muted", "R:R " + fmt(e0.rr, 1)));
        body.appendChild(lv);
        if (x.src === "watch") body.appendChild(el("div", "why", "Switched off in the engine: never traded. This is its live track record."));
        if (dec && dec.reason) body.appendChild(el("div", "why", "Laya: " + dec.reason));
      }
      if (x.src !== "audit") {
        var det = el("details"), sum = el("summary", null, "Timeline and checks"), ol = el("ol");
        x.events.forEach(function (e) { ol.appendChild(el("li", null, histLine(e))); });
        var checks = (e0.checks || []).map(function (ch) { return (ch.state === "Met" ? "[x] " : ch.state === "NotMet" ? "[ ] " : "[?] ") + ch.name + (ch.required ? "" : " (confluence)") + (ch.detail ? " - " + ch.detail : ""); });
        if (e0.failed_required) checks = e0.failed_required.map(function (n) { return "[ ] " + n; }).concat((e0.met_optional || []).map(function (n) { return "[x] " + n + " (confluence)"; }));
        checks.forEach(function (t) { ol.appendChild(el("li", null, t)); });
        if (e0.pillars) ol.appendChild(el("li", null, "Laya's pillars: " + Object.keys(e0.pillars).map(function (k) { return k + " " + e0.pillars[k]; }).join(", ")));
        if (e0.tools) ol.appendChild(el("li", null, "Tools her read rests on: " + e0.tools.join(", ")));
        det.appendChild(sum); det.appendChild(ol); body.appendChild(det);
      }
      li.appendChild(body); box.appendChild(li);
    });
  }

  function renderSetups() {
    var waiting = S.setups.filter(function (t) { return t.status === "pending"; }).length;
    $("nPending").hidden = !waiting; $("nPending").textContent = String(waiting);
    if (!changed("setups", [S.setups, S.mode])) return;
    var box = $("setups"); box.textContent = "";
    if (!S.setups.length) { box.appendChild(el("p", "empty", "No set-up yet this session. When the engine finds one at a zone, Laya approves or rejects it here.")); return; }
    S.setups.forEach(function (t) {
      var s = t.setup || {};
      var d = el("div", "setup");
      var head = el("div", "head");
      head.appendChild(chip((s.side || "") + " " + (s.tag || ""), s.side === "Long" ? "setup_long" : "setup_short"));
      head.appendChild(chip(t.status, t.status === "approved" || t.status === "taken" ? "watch" : t.status === "pending" ? "engine" : ""));
      head.appendChild(el("span", "muted mono", (t.created_utc || "").substr(11, 8) + " UTC"));
      d.appendChild(head);
      var lv = el("div", "levels");
      lv.appendChild(el("span", null, "Entry " + fmt(s.entry))); lv.appendChild(el("span", null, "Stop " + fmt(s.stop))); lv.appendChild(el("span", null, "Target " + fmt(s.target))); lv.appendChild(el("span", "muted", "R:R " + fmt(s.rr, 1)));
      d.appendChild(lv);
      if (t.reason) d.appendChild(el("p", null, "Laya: " + t.reason));
      if (t.outcome) d.appendChild(el("p", "muted", "Outcome: " + t.outcome));
      if (s.checklist_text) d.appendChild(el("pre", null, s.checklist_text));
      if (t.status === "pending" && S.mode === "live") {
        var a = el("div", "actions");
        var ok = el("button", "buy", "Approve"); ok.onclick = function () { decide(t.id, true); };
        var no = el("button", "sell", "Reject"); no.onclick = function () { decide(t.id, false); };
        a.appendChild(ok); a.appendChild(no); d.appendChild(a);
      }
      box.appendChild(d);
    });
  }

  function renderPlan() {
    var box = $("plan"), p = S.plan;
    if (!changed("plan", [p, S.candles.length ? S.candles[S.candles.length - 1].session : null])) return;
    box.textContent = "";
    var today = S.candles.length ? S.candles[S.candles.length - 1].session : null;
    if (!p) { box.appendChild(el("p", "empty", "No plan yet. Laya builds it before the open (09:00 ET) or at the first candle if she starts later.")); $("planMeta").textContent = "pre-market map"; return; }
    $("planMeta").textContent = "for " + p.session + (today && p.session !== today ? " (not today)" : "");
    var d = el("div", "plan");
    var head = el("div", "chips"); head.appendChild(chip("bias " + (p.bias || "?"), /bull/i.test(p.bias) ? "setup_long" : /bear/i.test(p.bias) ? "setup_short" : "")); d.appendChild(head);
    if (p.summary) d.appendChild(el("p", null, String(p.summary)));
    if (p.bias_reason) d.appendChild(el("p", "muted", String(p.bias_reason)));
    if (p.context) d.appendChild(el("p", "muted", String(p.context)));
    var list = function (title, items, fmtItem) {
      if (!items || !items.length) return;
      d.appendChild(el("h3", null, title)); var ul = el("ul");
      items.slice(0, 8).forEach(function (it) { ul.appendChild(el("li", null, fmtItem(it))); }); d.appendChild(ul);
    };
    list("Key levels", p.key_levels, function (k) { return (k.price != null ? fmt(k.price) + "  " : "") + (k.name || "") + (k.why ? " - " + k.why : ""); });
    list("Scenarios", p.scenarios, function (x) { return (x.name ? x.name + ": " : "") + "if " + (x.if || "?") + ", then " + (x.then || "?") + (x.model ? " (" + x.model + ")" : ""); });
    list("Stay out when", p.no_trade, function (x) { return String(x); });
    box.appendChild(d);
  }

  function renderMap() {
    var ms = S.state || {}, tb = $("map");
    if (!changed("map", [ms.market_map, ms.prior_session, ms.composition_3_month, ms.gap, ms.options_levels, String(ms.last_bar_exchange_time).substr(0, 10)])) return;
    tb.textContent = "";
    var body = el("tbody"); tb.appendChild(body);
    var st = S.state || {}, m = st.market_map || {}, ps = st.prior_session, comp = st.composition_3_month;
    var row = function (k, v) { if (v == null || v === "") return; var tr = el("tr"); tr.appendChild(el("th", null, k)); var td = el("td"); if (v instanceof Node) td.appendChild(v); else td.textContent = v; tr.appendChild(td); body.appendChild(tr); };
    var vals = function (o) { return o ? "VAH " + fmt(o.vah) + "  POC " + fmt(o.poc) + "  VAL " + fmt(o.val) : null; };
    row("Prior session", vals(ps));
    row("Today (developing)", vals(m.developing_value));
    row("3-month value", vals(comp));
    if (m.value_history && m.value_history.length > 1) {
      var lad = el("div", "ladder");
      m.value_history.slice(1).forEach(function (v) { lad.appendChild(chip(v.value_vs_previous || "?", v.value_vs_previous === "higher" ? "setup_long" : v.value_vs_previous === "lower" ? "setup_short" : "")); });
      row("Value ladder", lad);
    }
    if (m.vwap) row("VWAP ±1 / ±2 SD", fmt(m.vwap.vwap) + "  (" + fmt(m.vwap.lower_1sd) + " – " + fmt(m.vwap.upper_1sd) + ")  (" + fmt(m.vwap.lower_2sd) + " – " + fmt(m.vwap.upper_2sd) + ")");
    if (m.session_cumulative_delta != null && m.developing_value) row("Session delta", (m.session_cumulative_delta > 0 ? "+" : "") + fmt(m.session_cumulative_delta, 0));
    if (m.initial_balance) row("Initial balance", fmt(m.initial_balance.low) + " – " + fmt(m.initial_balance.high) + (m.initial_balance.complete ? (m.initial_balance.breakout && m.initial_balance.breakout !== "None" ? "  break " + m.initial_balance.breakout : "  set") : "  building"));
    if (m.overnight) row("Overnight", fmt(m.overnight.low) + " – " + fmt(m.overnight.high) + "  POC " + fmt(m.overnight.poc));
    if (m.london) row("London", fmt(m.london.low) + " – " + fmt(m.london.high));
    if (st.gap) row("Gap from prior close", (st.gap.size > 0 ? "+" : "") + fmt(st.gap.size) + (st.gap.filled ? "  filled" : "  open"));
    var nodes = function (list) { return list && list.length ? list.map(function (n) { return n.kind + " " + fmt(n.price); }).join("  ") : null; };
    row("Volume nodes (prior)", nodes(m.volume_nodes_prior_session));
    row("Volume nodes (today)", nodes(m.volume_nodes_today));
    if (m.delta_levels_today && m.delta_levels_today.length) row("Delta levels (today)", m.delta_levels_today.map(function (z) { return fmt(z.price) + " " + (z.trade_side === "Long" ? "support" : "resistance"); }).join("  "));
    if (m.swing_delta_level) { var sw = m.swing_delta_level; row("Swing sniper level", fmt(sw.price) + " " + (sw.trade_side === "Long" ? "support" : "resistance") + "  (" + sw.swing + " leg " + fmt(sw.swing_low) + " – " + fmt(sw.swing_high) + ", delta " + (sw.delta_at_price > 0 ? "+" : "") + fmt(sw.delta_at_price, 0) + ")"); }
    var ol = st.options_levels;
    if (ol && ol.levels && ol.levels.length) {
      var day = st.last_bar_exchange_time ? String(st.last_bar_exchange_time).substr(0, 10) : "";
      row("Options levels (gamma)", ol.levels.map(function (l) {
        return l.name + " " + fmt(l.price) + (l.points_from_price != null ? " (" + (l.points_from_price > 0 ? "+" : "") + fmt(l.points_from_price) + ")" : "");
      }).join("  ·  ") + (day && ol.session && ol.session !== day ? "  [entered for " + ol.session + "]" : ""));
    }
    if (!body.firstChild) row("Status", "Waiting for the engine's first full session.");
  }
