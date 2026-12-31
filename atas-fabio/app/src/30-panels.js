  // ------------------------------------------------------------------ rendering
  function render() {
    var st = S.state || {};
    if (S.candles.length && (S.follow !== false || S.selected == null || !CH.bars[S.selected])) { S.selected = S.candles[S.candles.length - 1].seq; S.follow = true; }
    renderBar(); renderFeed(st.feed);
    var reviewed = S.candles.filter(function (c) { return c.laya_review; }).length;
    $("tapeMeta").textContent = S.candles.length ? reviewed + " of the last " + S.candles.length + " candles read by Laya" : "Waiting for the first closed candle";
    renderChart(); chartMeta();
    renderNow(); renderSetups(); renderPlan(); renderMap(); renderModels(); renderTape(); renderHistory(); renderBigs([]);
    var sel = selectedCandle(); $("askFor").textContent = sel ? "about the " + hhmm(sel.time) + " candle" : "about the selected candle";
    if (S.fpLive && S.live && S.live.forming) renderLiveFootprint(); else renderFootprint(sel);
    $("fpLive").setAttribute("aria-pressed", String(!!S.fpLive));
    fillOptionsForm();
  }

  /** The price bar: from the live snapshot (10 a second) when there is one, else from the last state. */
  function renderBar() {
    var st = S.state || {}, b = st.bias || {}, live = S.liveOn && S.live, mm = liveMap(), f = live && S.live.forming;
    setText("instrument", ((live && S.live.contract) || st.instrument || "Tape Desk") + (st.last_bar_exchange_time ? "  " + hhmm(st.last_bar_exchange_time) + " ET" : ""));
    var last = live && S.live.last > 0 ? S.live.last : st.last_price, v = $("sLast"), t = fmt(last);
    if (v.textContent !== t) {
      if (S.lastShown != null && last != null) {                                       // tick up / tick down flash
        v.className = "v " + (last > S.lastShown ? "up" : "dn"); clearTimeout(S.flash); S.flash = setTimeout(function () { v.className = "v"; }, 160);
      }
      v.textContent = t; S.lastShown = last;
    }
    var pc = st.prior_session && st.prior_session.close, ch = $("sChg");
    if (pc && last) { ch.textContent = signed(last - pc, 2) + " (" + signed((last - pc) / pc * 100, 2) + "%)"; ch.className = "c " + (last >= pc ? "pos" : "neg"); } else ch.textContent = "";
    setText("sBias", b.final || "-");
    $("sBias").style.color = b.final === "Bullish" ? "var(--buy)" : b.final === "Bearish" ? "var(--sell)" : "";
    $("sBias").title = b.note || "";
    setText("sLoc", (st.location_vs_prior_value || "-").replace("Accepted", "accepted "));
    var vw = (mm.vwap && mm.vwap.vwap) || st.session_vwap;
    setText("sVwap", vw ? fmt(vw) + (last >= vw ? " ↑" : " ↓") : "-");
    var cvd = mm.developing_value || (S.live && S.live.rth) ? mm.session_cumulative_delta : null;
    setText("sCvd", cvd == null ? "-" : signed(cvd) + (mm.session_cvd_note ? "*" : ""));
    $("sCvd").style.color = cvd == null ? "" : cvd >= 0 ? "var(--buy)" : "var(--sell)"; $("sCvd").title = mm.session_cvd_note || "";
    setText("sSig", st.signals_this_session != null ? String(st.signals_this_session) : "-");
    $("ringBox").hidden = !(f && f.closes_in_s != null);
    if (f && f.closes_in_s != null) {
      var left = Math.max(0, f.closes_in_s), tot = (S.live.candle_minutes || 5) * 60, s = Math.ceil(left);
      setText("ringText", Math.floor(s / 60) + ":" + ("0" + s % 60).slice(-2));
      $("ring").setAttribute("stroke-dashoffset", (81.68 * (1 - Math.min(1, left / tot))).toFixed(2));
    }
  }

  function renderFeed(fd) {
    $("feedPill").hidden = !fd; if (!fd) { $("notMarket").hidden = true; return; }
    var feedName = /Interactive Brokers/.test(fd.source || "") ? "IB" : /Databento/.test(fd.source || "") ? "Databento" : "Feed";
    var fc = fd.forming_candle, txt = feedName + " " + (fd.contract || "") + (fd.live ? " live" : " catching up");
    if (fd.live && fd.lag_ms != null) txt += feedName === "IB" && fd.lag_ms < 1000 ? " · <1 s" : " · " + Math.max(0, Math.round(fd.lag_ms)) + " ms";
    if (fd.live && fc && fc.closes_in_s != null) txt += " · candle closes in " + Math.max(0, Math.round(fc.closes_in_s)) + " s";
    if (fd.quiet) txt += " · no trades for " + Math.round(fd.seconds_since_trade) + " s";
    if (fd.error) txt += " · " + fd.error;
    // made-up data never shows as a green "live": a test / stand-in feed, or synthetic candles under the levels
    var notMarket = [fd.test_feed ? "TEST FEED, not a market" : "", fd.history_synthetic ? "SYNTHETIC HISTORY: levels not the market's" : ""].filter(Boolean).join(" · ");
    if (notMarket) txt = notMarket + " · " + txt;
    setPill("feedPill", "feedText", fd.live && !fd.quiet && !fd.error && !notMarket ? "on" : fd.error ? "off" : "wait", txt);
    $("feedPill").title = (notMarket ? notMarket + ". " : "Live data: ") + (fd.source || "") + ". " + (fd.close_delay_s_median != null ? "Candles close " + fd.close_delay_s_median + " s after their end (median). " : "")
      + (fd.history_source ? "History: " + fd.history_source + ". " : "") + (fd.note || "");
    var warn = notMarket ? notMarket + ". Do not trade from this screen." : fd.error ? "Feed problem: " + fd.error : fd.note || "";
    $("notMarket").hidden = !warn; setText("notMarket", warn);
  }

  function fillOptionsForm() {
    var ol = S.state && S.state.options_levels, by = {};
    if (!ol || !ol.levels || S.optFilled) return;
    ol.levels.forEach(function (l) { by[String(l.name).toLowerCase()] = l; });
    if (by["call wall"]) $("optCall").value = by["call wall"].price;
    if (by["put wall"]) $("optPut").value = by["put wall"].price;
    if (by["zero gamma"]) $("optZero").value = by["zero gamma"].price;
    var other = ol.levels.filter(function (l) { return ["call wall", "put wall", "zero gamma"].indexOf(String(l.name).toLowerCase()) < 0; })[0];
    if (other) { $("optOtherName").value = other.name; $("optOther").value = other.price; }
    S.optFilled = true;
  }
  function saveOptions() {
    if (S.mode !== "live") { $("optMsg").textContent = "Connect to the bridge first."; return; }
    var levels = [], bad = false;
    var add = function (name, v) { v = String(v || "").trim(); if (!v) return; var n = Number(v); if (!(n > 0)) { bad = true; return; } levels.push({ name: name, price: n }); };
    add("Call wall", $("optCall").value); add("Put wall", $("optPut").value); add("Zero gamma", $("optZero").value);
    if ($("optOther").value.trim()) add(($("optOtherName").value.trim() || "Other").slice(0, 40), $("optOther").value);
    if (bad) { $("optMsg").textContent = "Prices must be numbers."; return; }
    var st = S.state || {}, day = st.last_bar_exchange_time ? String(st.last_bar_exchange_time).substr(0, 10) : new Date().toISOString().substr(0, 10);
    curl("/options", { session: day, source: "entered on the desk", levels: levels })
      .then(function () { $("optMsg").textContent = levels.length ? "Saved: Laya sees them from the next candle." : "Cleared."; S.optFilled = true; poll(); })
      .catch(function (e) { $("optMsg").textContent = "Not saved: " + e.message; });
  }

  // ------------------------------------------------------------------ the footprint table (Candle tab)
  var FP_HEAD = ["Sold at bid", "Price", "Bought at offer", "Δ"];
  /** rows [price, bid, ask] high to low; imb = {bi, si}: the prices of rows with a diagonal imbalance; volumeOnly: [price, volume]. */
  function footprintTable(rows, imb, poc, volumeOnly) {
    var t = el("table"), hd = el("tr", "hd"), bi = {}, si = {}, max = 1;
    imb.bi.forEach(function (p) { bi[Number(p).toFixed(2)] = 1; }); imb.si.forEach(function (p) { si[Number(p).toFixed(2)] = 1; });
    (volumeOnly ? ["Price", "Volume"] : FP_HEAD).forEach(function (h, k) { hd.appendChild(el("td", k === (volumeOnly ? 0 : 1) ? "px" : k === 2 ? "b" : null, h)); });
    t.appendChild(hd);
    rows.forEach(function (r) { max = Math.max(max, r[1], volumeOnly ? 0 : r[2]); });
    var cell = function (cls, v) { var td = el("td", cls), bar = el("i"); bar.style.width = (92 * v / max).toFixed(1) + "%"; td.appendChild(bar); td.appendChild(el("span", null, fmt(v, 0))); return td; };
    rows.forEach(function (r) {
      var key = Number(r[0]).toFixed(2), tr = el("tr", Number(r[0]) === Number(poc) ? "poc" : null);
      if (volumeOnly) { tr.appendChild(el("td", "px", fmt(r[0]))); tr.appendChild(cell("v", r[1])); t.appendChild(tr); return; }
      var d = r[2] - r[1];
      tr.appendChild(cell("s" + (si[key] ? " imb-s" : ""), r[1])); tr.appendChild(el("td", "px", fmt(r[0]))); tr.appendChild(cell("b" + (bi[key] ? " imb-b" : ""), r[2]));
      tr.appendChild(el("td", d >= 0 ? "pos" : "neg", signed(d))); t.appendChild(tr);
    });
    return t;
  }
  function rowNote(tpr) { return tpr > 1 ? "each row = " + tpr + " ticks, labelled by its highest price" : "each row = 1 tick"; }
  function renderFootprint(c) {
    var fl = c && (c.footprint_ladder || c.volume_by_price), noFlow = !!(c && !c.footprint_ladder);
    if (!changed("fp", [c && c.seq, c && c.time, !!fl, noFlow])) return;
    var box = $("footprint"); box.textContent = "";
    $("fpFor").textContent = c ? hhmm(c.time) + " candle" : "selected candle";
    if (!fl || !fl.rows_high_to_low || !fl.rows_high_to_low.length) { box.appendChild(el("p", "muted", c ? "No footprint for this candle." : "Pick a candle on the chart.")); return; }
    var poc = c.footprint && c.footprint.bar_poc, tick = fl.tick || CH.tick, tpr = fl.ticks_per_row || 1;
    if (noFlow) {
      box.appendChild(footprintTable(fl.rows_high_to_low, { bi: [], si: [] }, poc, true));
      box.appendChild(el("p", "muted", "Volume by price only: this candle was rebuilt from 1-minute history, so who bought and who sold is not known (" + rowNote(tpr) + ")."));
      return;
    }
    box.appendChild(footprintTable(fl.rows_high_to_low, { bi: fl.buy_imbalances || [], si: fl.sell_imbalances || [] }, poc, false));
    var notes = [rowNote(tpr)];
    (fl.stacked_buy_imbalances || []).forEach(function (s) { notes.push("stacked buy imbalances " + fmt(s[0]) + "–" + fmt(s[1])); });
    (fl.stacked_sell_imbalances || []).forEach(function (s) { notes.push("stacked sell imbalances " + fmt(s[0]) + "–" + fmt(s[1])); });
    notes.push("bright: diagonal imbalance ≥ " + (fl.imbalance_ratio || 3) + ":1", "gold: the candle's point of control");
    box.appendChild(el("p", "muted", notes.join(" · ")));
  }

  function selectedCandle() { return CH.bars[S.selected] || S.candles[S.candles.length - 1]; }
  /** Selects a closed candle everywhere: chart, footprint table, Ask Laya. The newest one keeps following the market. */
  function selectCandle(seq) { var last = S.candles[S.candles.length - 1]; S.selected = seq; S.follow = !!last && last.seq === seq; S.fpLive = false; S.fpTouched = true; render(); }

  /** Laya's words on a candle: her chips (phase, action, model), how fast they came, her read and what she waits for. */
  function readInto(rd, c) {
    var r = c.laya_review, chips = el("div", "chips");
    if (r) {
      if (r.phase) chips.appendChild(chip(r.phase, r.phase)); if (r.action) chips.appendChild(chip(r.action, r.action));
      if (r.model && r.model !== "none") chips.appendChild(chip(r.model, "")); if (r.confidence != null && !r.provisional) chips.appendChild(chip(r.confidence + "%", ""));
      if (r.latency_s != null) {
        var sp = r.provisional ? "verdict " + fmt(r.latency_s, 1) + " s" : (r.verdict_latency_s != null ? "verdict " + fmt(r.verdict_latency_s, 1) + " s · " : "") + "read " + fmt(r.latency_s, 1) + " s";
        var spEl = el("span", "speed", sp); spEl.title = "seconds after the candle closed"; chips.appendChild(spEl);
      }
    } else if (c.from_history) { var hc = chip("history", ""); hc.title = "Closed before Laya started (rebuilt from the history at start): not read live"; chips.appendChild(hc); }
    else chips.appendChild(chip("not read yet", ""));
    if (c.engine_signal) chips.appendChild(chip("engine set-up", "engine"));
    rd.appendChild(chips);
    if (r) { rd.appendChild(el("p", r.provisional ? "writing" : null, r.read || "")); if (r.next) rd.appendChild(el("span", "next", "Next: " + r.next)); }
  }
  function renderNow() {
    var c = null; for (var i = S.candles.length - 1; i >= 0 && !c; i--) if (S.candles[i].laya_review) c = S.candles[i];
    if (!changed("now", [c && c.seq, c && c.laya_review, !!S.proc || !!S.elsewhere])) return;
    var box = $("now"); box.textContent = "";
    $("nowFor").textContent = c ? hhmm(c.time) + " candle" : "";
    if (!c) { box.appendChild(el("p", "muted", S.proc || S.elsewhere ? "Laya is on duty: her read of the next candle appears here seconds after it closes." : "Start Laya from the top bar: she reads every candle seconds after it closes.")); return; }
    readInto(box, c);
  }

  function miniCandle(bar) {
    var m = el("div", "mini " + (bar.close >= bar.open ? "up" : "dn")), r = Math.max(bar.high - bar.low, 1e-9), y = function (p) { return (bar.high - p) / r * 100; };
    var w = el("i"), b = el("b"), t = y(Math.max(bar.open, bar.close)), h = Math.max(4, Math.abs(y(bar.open) - y(bar.close)));
    w.style.top = "0"; w.style.bottom = "0"; b.style.top = Math.min(96, t).toFixed(1) + "%"; b.style.height = h.toFixed(1) + "%"; m.appendChild(w); m.appendChild(b); return m;
  }
  function renderTape() {
    if (!changed("tape", [S.selected, S.candles.map(function (c) { return [c.seq, c.laya_review, c.engine_signal, c.bar && c.bar.close]; })])) return;
    var ol = $("tape"), prevTop = ol.firstChild && ol.firstChild.dataset && ol.firstChild.dataset.seq, keep = ol.scrollTop;
    ol.textContent = ""; var day = null;
    S.candles.slice().reverse().forEach(function (c) {
      var bar = c.bar || {}, ctx = c.context || {};
      if (day && c.session !== day) ol.appendChild(el("li", "day", "Session of " + c.session)); day = c.session;
      var li = el("li", "row" + (c.seq === S.selected ? " sel" : ""));
      li.dataset.seq = c.seq; li.tabIndex = 0;
      if (prevTop && c.seq > +prevTop) li.className += " fresh";
      li.appendChild(miniCandle(bar));
      var t = el("div", "t", hhmm(c.time)); t.appendChild(el("small", null, "#" + c.seq)); li.appendChild(t);

      var nums = el("div", "num");
      nums.appendChild(el("div", null, fmt(bar.close)));
      var d = el("div"), noFlow = bar.delta == null || !!c.order_flow;                  // a 1-minute history candle: delta unknown, not zero
      var dv = noFlow ? el("span", "muted", "Δ n/a") : el("span", bar.delta >= 0 ? "pos" : "neg", "Δ " + signed(bar.delta));
      if (noFlow) dv.title = "No order flow: rebuilt from 1-minute history (delta, footprint and big trades unknown)";
      d.appendChild(dv); if (!noFlow) d.appendChild(document.createTextNode("  " + fmt(bar.delta_vs_avg, 1) + "×")); nums.appendChild(d);
      var cp = el("div", "cp"); cp.title = "close position in the bar's range"; var mark = el("b"); mark.style.left = "calc(" + Math.round((bar.close_position || 0) * 100) + "% - 1px)"; cp.appendChild(mark); nums.appendChild(cp);
      li.appendChild(nums);

      var rd = el("div", "read"); readInto(rd, c);
      rd.appendChild(el("span", "zone", (ctx.nearest_zone ? ctx.nearest_zone + " " + fmt(ctx.nearest_zone_price) + " · " + fmt(ctx.distance_to_zone_ticks, 0) + " ticks" : "no trade zone") + (ctx.approach ? " · approach " + ctx.approach.toLowerCase() : "")));
      var lq = c.liquidity;
      if (lq) {
        var wall = function (w) { return fmt(w.price) + " ×" + fmt(w.size, 0) + " (" + (w.ticks_away > 0 ? "+" : "") + w.ticks_away + "t)"; };
        var parts = [];
        if (lq.ask_walls && lq.ask_walls.length) parts.push("offer wall " + wall(lq.ask_walls[0]));
        if (lq.bid_walls && lq.bid_walls.length) parts.push("bid wall " + wall(lq.bid_walls[0]));
        parts.push("imbalance " + (lq.imbalance > 0 ? "+" : "") + fmt(lq.imbalance, 2));
        var gone = (lq.pulled_since_last_candle || []).map(function (w) { return "pulled " + w.side + " " + fmt(w.price); })
          .concat((lq.traded_through_since_last_candle || []).map(function (w) { return "ate " + w.side + " " + fmt(w.price); }));
        rd.appendChild(el("span", "zone", "Book: " + parts.concat(gone).join(" · ")));
      }
      li.appendChild(rd);
      var pick = function () { selectCandle(c.seq); };
      li.addEventListener("click", pick);
      li.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
      ol.appendChild(li);
    });
    if (!S.candles.length) ol.appendChild(el("li", "empty", "No closed candle yet. Each 5-minute candle appears here when it closes, with Laya's read."));
    ol.scrollTop = keep;
  }

  // ------------------------------------------------------------------ Fabio's models (the engine checks every one on each closed candle)
  var MODEL = {
    "ZoneReaction": ["Value-area fade and POC", "VAL and VAH faded from inside value; the POC as a rejector after acceptance outside"],
    "ZoneReaction (delta and 3-month levels)": ["Delta (sniper) and 3-month levels", "the same battle of orders at those levels"],
    "IVB retest (provisional)": ["IB break and retest", "the retest of the initial balance edge after a breakout"],
    "MomentumTrend": ["Momentum trend", "trend day: a short pullback without effort, then the trend side wins; about 1:1"],
    "ReloadTrend": ["Reload trend", "trend day: the retest of the leg's strongest aggression"],
    "Trapped": ["Trapped traders", "aggression into a fresh extreme that gets nothing, then the other side wins"],
    "LockedValue": ["Locked value", "opened outside prior value, accepted back inside: traded to the other edge"],
    "Stair": ["Stair", "a trend in steps: the retest of the last step's edge"],
    "GapFill": ["Gap fill", "an opening gap that is not accepted, back to the prior close"],
    "BandSqueeze": ["Band squeeze", "the break out of a compression; never inside it"],
    "Explosion": ["Explosion rule", "the base of an explosion out of balance holds on the retest"],
    "DeltaPrint": ["Delta print", "the level of the session's outsized delta print, defended on the retest"],
    "DeepEffort": ["Deep effort", "with the path of least resistance, after a one-candle pause"],
    "IVB-1": ["IVB model 1, profile", "the initial balance breakout, framed by the prior profile"],
    "IVB-2": ["IVB model 2, order flow", "the initial balance breakout, won in the body with aggression"],
    "VolumeLedge": ["Volume ledge", "the edge of a volume shelf in the prior profile, defended on the retest"]
  };
  function renderModels() {
    var m = S.state && S.state.models, list = (m && m.list) || [];
    if (!changed("models", [m || null, tradingDay()])) return;
    var box = $("models"), near = $("near"); box.textContent = ""; near.textContent = ""; $("nearSec").hidden = true;
    var old = !!m && !!m.session && m.session < tradingDay();                              // before today's first closed candle: the last session's readings
    $("modelsMeta").textContent = list.length ? (old ? "last session, " + m.session.substr(5) + ": " : "as of ") + "the " + hhmm(m.as_of) + " candle" : "checked on every closed candle";
    if (!list.length) { var w = el("li", "idle"); w.appendChild(el("span", "nm", S.mode === "example" ? "The live engine reports every model here." : "Waiting for the first closed candle of the session.")); box.appendChild(w); return; }
    var share = function (x) { return x.rules ? x.rules_met / x.rules : -1; };
    list.slice().sort(function (a, b) { return (b.on - a.on) || share(b) - share(a); }).forEach(function (x) { box.appendChild(modelRow(x)); });
    var best = old ? [] : list.filter(function (x) { return share(x) >= 0.5; }).sort(function (a, b) { return share(b) - share(a) || b.on - a.on; }).slice(0, 3);
    best.forEach(function (x) { var li = modelRow(x); li.onclick = function () { showTab("models"); }; near.appendChild(li); });
    $("nearSec").hidden = !best.length; $("nearMeta").textContent = "rules met on the " + hhmm(m.as_of) + " candle";
    var note = el("li", "idle"); note.appendChild(el("div", "why", "Set-ups: the engine creates a trade ticket for Laya to approve or reject. Watch: checked on every candle and passed to Laya, never traded until you have backtested it and switched it on."));
    box.appendChild(note);
  }
  /** The trading date of the market's clock now: 18:00 New York starts the next one. */
  function tradingDay() {
    var f = S.live && S.live.forming, t = (f && f.time) || (S.state && S.state.last_bar_exchange_time); return t ? new Date(exMs(t) + 6 * 3600000).toISOString().substr(0, 10) : "";
  }
  /** One model: its name, whether it trades or is only watched, how many of its rules the best pattern on this candle meets, and what is missing. */
  function modelRow(x) {
    var nm = MODEL[x.model] || [x.model, x.about || ""], hit = x.rules && x.rules_met === x.rules, li = el("li", x.rules ? (hit ? "hit" : "") : "idle");
    li.dataset.model = x.model; li.title = x.about || "";
    var n = el("div", "nm", nm[0]); n.appendChild(el("small", null, nm[1])); li.appendChild(n);
    var s = el("div", "st"); if (x.met_today) { var mt = chip(x.met_today + " today", "open"); mt.title = "all rules met on " + x.met_today + " candle(s) today, last " + hhmm(x.last_met) + " " + (x.last_side || ""); s.appendChild(mt); }
    s.appendChild(chip(x.on ? "set-ups" : "watch", x.on ? "engine" : "")); li.appendChild(s);
    if (!x.rules) { li.appendChild(el("div", "why", "No pattern on this candle.")); return li; }
    var r = el("div", "rules"); r.style.setProperty("--c", x.side === "Long" ? "var(--buy)" : "var(--sell)");
    for (var i = 0; i < x.rules; i++) r.appendChild(el("i", i < x.rules_met ? "m" : null));
    r.appendChild(el("span", null, x.rules_met + "/" + x.rules + " " + String(x.side || "").toLowerCase())); li.appendChild(r);
    var name = x.level_name || "", priced = (name.match(/\d+(\.\d+)?/g) || []).some(function (n) { return +n === x.level; });   // most names carry their price already
    var wait = (x.missing || []).slice(0, 2).map(function (m) { return name ? m.replace("zone " + name, "the level") : m; });
    li.appendChild(el("div", "why", (x.side === "Long" ? "Long" : "Short") + (x.level ? " at " + name + (priced ? "" : (name ? " " : "") + fmt(x.level)) : "") + (hit ? ": all rules met" : wait.length ? ". Waiting for: " + wait.join("; ") + (x.missing.length > 2 ? " and " + (x.missing.length - 2) + " more" : "") : "")));
    return li;
  }
