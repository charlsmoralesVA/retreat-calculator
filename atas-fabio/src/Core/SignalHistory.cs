using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;

namespace FabioOrderflow.Core
{
    /// <summary>
    /// The QA history: every candle, every set-up the engine considered, every signal from birth to its end, every read
    /// and decision of Laya, and rule audits of her calls against Fabio's model. One JSON line per event, one file per
    /// session: history-&lt;INSTRUMENT&gt;-&lt;yyyy-MM-dd&gt;.jsonl. laya/history_report.py turns the files into the QA report.
    ///
    /// Events (field "kind"):
    ///   candle              the closed candle, the tools that had data (footprint, delta, big trades, book, profile, VWAP,
    ///                       IB, composition), the context and the engine's best checklist; "tools_missing" lists the gaps
    ///   candidate_opened    a set-up in play (price at its zone, or at most one required rule missing), with every check
    ///   candidate_update    the checks that flipped since the last candle (e.g. "Losing side absorbed" met)
    ///   candidate_closed    why it ended: became_signal, blocked (discipline rule), not_chosen, zone_broke, left_zone,
    ///                       absorption_expired (no winner in time), conditions_not_met (the rules that failed), session_end
    ///   signal_blocked      every rule met but a discipline rule held it back (max set-ups per session, spacing)
    ///   signal_created      an engine set-up: side, model, zone, entry, stop, target, R:R and the full checklist
    ///   signal_decision     Laya approved / rejected (reason) or it expired, with the seconds it took
    ///   signal_progress     each later candle while it is open: best and worst excursion, warnings
    ///   signal_warning      winner_failed (the confirmation candle's extreme was taken out), zone_retested
    ///   signal_closed       target, stop (the zone broke: Fabio's invalidation), session_end; result in points and R
    ///   laya_review         her full read of a candle: action, phase, model, confidence, pillars, tools, plan
    ///   laya_watch_opened / laya_watch_update / laya_watch_closed   a set-up she is watching, until promoted or dropped
    ///   laya_alert_opened / laya_alert_closed                       her alerts, played out like the engine's signals
    ///   audit               a rule check of her call (violation / inconsistency / info), e.g. an alert against the bias
    ///   shadow_signal_created / shadow_closed / shadow_skipped   switched-off models (model_watch) whose rules were all met,
    ///                       played out like signals (never traded): each model's live track record before it is switched on
    /// Outcomes are played on candle highs and lows (stop first when both are touched in one candle). Nothing here
    /// places orders.
    /// </summary>
    public sealed class SignalHistory
    {
        private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
        public readonly string Dir;
        public readonly string Instrument;
        private readonly FabioParams _p;
        public int Written { get; private set; }
        public int MaxAlertBars = 12;                 // a Laya alert without a target is followed this many candles
        public int MaxCandidatesPerCandle = 8;
        private readonly List<Dictionary<string, object>> _recent = new List<Dictionary<string, object>>();
        public int MaxRecent = 8000;

        private int _lastSeq = int.MinValue;
        private DateTime _session = DateTime.MinValue;
        private CandleCard _lastCard;
        private readonly Dictionary<int, CandleCard> _cards = new Dictionary<int, CandleCard>();
        private readonly Dictionary<string, Candidate> _candidates = new Dictionary<string, Candidate>();
        private readonly List<Tracked> _open = new List<Tracked>();
        private readonly Dictionary<string, Tracked> _byTicket = new Dictionary<string, Tracked>();
        private LayaWatch _watch;
        private readonly HashSet<int> _reviewed = new HashSet<int>();
        private int _alertSeq;
        private readonly Dictionary<string, int> _shadowCount = new Dictionary<string, int>();     // per model, this session
        private readonly Dictionary<string, int> _shadowLast = new Dictionary<string, int>();      // per model, last signal's seq

        private sealed class Candidate
        {
            public string Key; public SetupEvaluation Last; public int FirstSeq, Bars; public bool AbsorbSeen;
        }

        private sealed class Tracked
        {
            public string Id, Source, Side, Model, Zone; public decimal ZonePrice, Entry, Stop, Target;
            public int StartSeq, Bars; public decimal Mfe, Mae; public string Decision = "", DecisionReason = "";
            public decimal ConfirmHigh, ConfirmLow; public bool WinnerFailedSent, Retested;
            public bool HasBracket { get { return Stop != 0 && Target != 0; } }
            public decimal Sign { get { return Side == "Long" ? 1m : -1m; } }
        }

        private sealed class LayaWatch { public int FirstSeq; public string Phase = "", Model = "", Next = "", InvalidIf = ""; public int Candles; }

        public SignalHistory(string dir, string instrument, FabioParams p)
        {
            Dir = dir; Instrument = (instrument ?? "").Trim().ToUpperInvariant(); _p = p ?? new FabioParams();
            try { if (!string.IsNullOrEmpty(Dir)) Directory.CreateDirectory(Dir); } catch (Exception) { /* best effort */ }
        }

        /// <summary>A candle whose read is already in the history (the engine restarted): not recorded a second time.</summary>
        public void AlreadyReviewed(int seq) { _reviewed.Add(seq); }

        /// <summary>After a restart: the day's events so far, from its file, for the dashboard's signal history.</summary>
        public int LoadSession(DateTime session)
        {
            int n = 0;
            foreach (var line in LayaBridge.TailLines(FilePath(session), 32 * 1024 * 1024))
                try { var e = Json.Parse(line) as Dictionary<string, object>; if (e != null && e.ContainsKey("kind") && e["kind"] is string) { _recent.Add(e); n++; } }
                catch (FormatException) { /* a line cut by a crash */ }
            if (_recent.Count > MaxRecent) _recent.RemoveRange(0, _recent.Count - MaxRecent);
            return n;
        }

        public string FilePath(DateTime session)
        {
            return Path.Combine(Dir ?? "", string.Format(Inv, "history-{0}-{1:yyyy-MM-dd}.jsonl", Instrument, session));
        }

        /// <summary>The most recent events (newest last), for the bridge's /history view; kind: one kind or a comma list.</summary>
        public List<Dictionary<string, object>> Recent(int limit, string kind = null)
        {
            var kinds = kind == null ? null : new HashSet<string>(kind.Split(',').Select(k => k.Trim()).Where(k => k.Length > 0));
            var q = kinds == null ? _recent : _recent.Where(e => kinds.Contains((string)e["kind"])).ToList();
            return q.Skip(Math.Max(0, q.Count - Math.Max(1, limit))).ToList();
        }

        // ------------------------------------------------------------------ engine signals (from LayaBridge.Publish / Decide)
        public void OnSetup(SetupTicket t, DateTime nowUtc)
        {
            var s = t.Setup;
            if (s == null) return;
            var tr = new Tracked
            {
                Id = t.Id, Source = "engine", Side = s.Side.ToString(), Model = s.Model, Zone = s.Zone == null ? "" : s.Zone.Label,
                ZonePrice = s.Zone == null ? 0 : s.Zone.Price, Entry = s.Entry, Stop = s.Stop, Target = s.Target, StartSeq = s.ConfirmGlobalIndex,
                Decision = t.Status.ToString().ToLowerInvariant()
            };
            CandleCard cc;
            if (_cards.TryGetValue(s.ConfirmGlobalIndex, out cc)) { tr.ConfirmHigh = cc.High; tr.ConfirmLow = cc.Low; }
            else { tr.ConfirmHigh = 0; tr.ConfirmLow = 0; }
            _open.Add(tr);
            _byTicket[t.Id] = tr;
            var d = SetupDetail(s);
            d["id"] = t.Id; d["status"] = tr.Decision; d["instrument"] = t.Instrument;
            Write("signal_created", d, nowUtc, s.ConfirmGlobalIndex);
        }

        public void OnDecision(SetupTicket t, DateTime nowUtc)
        {
            Tracked tr;
            string status = t.Status.ToString().ToLowerInvariant();
            if (_byTicket.TryGetValue(t.Id, out tr)) { tr.Decision = status; tr.DecisionReason = t.Reason ?? ""; }
            var d = new Dictionary<string, object>
            {
                { "id", t.Id }, { "status", status }, { "reason", t.Reason ?? "" },
                { "seconds", t.DecidedUtc.HasValue ? (object)Math.Round((decimal)(t.DecidedUtc.Value - t.CreatedUtc).TotalSeconds, 1) : null },
                { "side", t.Setup == null ? "" : t.Setup.Side.ToString() }, { "model", t.Setup == null ? "" : t.Setup.Model }
            };
            Write("signal_decision", d, nowUtc, t.Setup == null ? (int?)null : t.Setup.ConfirmGlobalIndex);
        }

        // ------------------------------------------------------------------ candles (from LayaBridge.PublishCandle)
        public void OnCandle(CandleCard c, DateTime nowUtc)
        {
            if (c == null || c.Seq <= _lastSeq) return;           // a candle is recorded once (re-publishes are ignored)
            if (_lastCard != null && c.Session != _session) EndSession(nowUtc, "session_end");
            _lastSeq = c.Seq; _session = c.Session;
            _cards[c.Seq] = c;
            foreach (var old in _cards.Keys.Where(k => k < c.Seq - 200).ToList()) _cards.Remove(old);

            Write("candle", CandleDetail(c), nowUtc, c.Seq, c);
            if (!string.IsNullOrEmpty(c.Gate) && c.Gate.StartsWith("blocked", StringComparison.Ordinal) && c.Checklist != null)
            {
                var d = SetupDetail(c.Checklist); d["reason"] = c.Gate;
                Write("signal_blocked", d, nowUtc, c.Seq, c);
            }
            Candidates(c, nowUtc);
            Follow(c, nowUtc);
            Shadows(c, nowUtc);
            _lastCard = c;
        }

        // ------------------------------------------------------------------ Laya's reads (from LayaBridge.ReviewCandle, full reads only)
        public void OnReview(CandleCard c, Dictionary<string, object> review, List<SetupTicket> ticketsOfCandle, DateTime nowUtc)
        {
            if (c == null || review == null || IsTrue(review, "provisional") || !_reviewed.Add(c.Seq)) return;
            if (_reviewed.Count > 2000) _reviewed.RemoveWhere(x => x < c.Seq - 1000);
            string action = Str(review, "action"), phase = Str(review, "phase");
            var audits = Audit(c, review, ticketsOfCandle);
            var d = new Dictionary<string, object>(review);
            d.Remove("seq");
            d["close"] = c.Close;
            d["nearest_zone"] = c.NearestZone; d["distance_to_zone_ticks"] = c.NearestZoneTicks;
            d["engine_best"] = c.Checklist == null ? null : (object)string.Format(Inv, "{0} {1} {2}/{3} required", c.Checklist.Side, c.Checklist.Tag, c.Checklist.RequiredMetCount, c.Checklist.RequiredCount);
            d["audit_count"] = audits.Count;
            Write("laya_review", d, nowUtc, c.Seq, c);
            foreach (var a in audits) Write("audit", a, nowUtc, c.Seq, c);

            // her watch thread: opened by "watch", promoted by an alert, dropped by "wait" / "invalidated"
            bool alert = action == "alert_long" || action == "alert_short";
            if (action == "watch")
            {
                if (_watch == null)
                {
                    _watch = new LayaWatch { FirstSeq = c.Seq, Phase = phase, Model = Str(review, "model"), Next = Str(review, "next"), InvalidIf = Str(review, "invalid_if"), Candles = 1 };
                    Write("laya_watch_opened", new Dictionary<string, object> { { "phase", phase }, { "model", _watch.Model }, { "next", _watch.Next }, { "invalid_if", _watch.InvalidIf }, { "read", Str(review, "read") } }, nowUtc, c.Seq, c);
                }
                else
                {
                    _watch.Candles++;
                    if (phase != _watch.Phase || Str(review, "model") != _watch.Model)
                        Write("laya_watch_update", new Dictionary<string, object> { { "from_phase", _watch.Phase }, { "phase", phase }, { "model", Str(review, "model") }, { "next", Str(review, "next") }, { "candles", _watch.Candles } }, nowUtc, c.Seq, c);
                    _watch.Phase = phase; _watch.Model = Str(review, "model"); _watch.Next = Str(review, "next");
                    if (Str(review, "invalid_if") != "") _watch.InvalidIf = Str(review, "invalid_if");
                }
            }
            else if (_watch != null)
            {
                string why = alert ? "promoted to an alert" : phase == "invalidated" ? "invalidated by Laya" : "dropped (" + action + ", " + phase + ")";
                Write("laya_watch_closed", new Dictionary<string, object> { { "reason", why }, { "candles", _watch.Candles }, { "opened_seq", _watch.FirstSeq }, { "model", _watch.Model }, { "invalid_if", _watch.InvalidIf }, { "read", Str(review, "read") } }, nowUtc, c.Seq, c);
                _watch = null;
            }

            if (phase == "invalidated")
                foreach (var tr in _open.Where(x => x.Source == "laya").ToList()) Close(tr, "invalidated_by_laya", c.Close, c, nowUtc);

            if (alert)
            {
                var tr = new Tracked
                {
                    Id = "laya-" + c.Seq + "-" + (++_alertSeq), Source = "laya", Side = action == "alert_long" ? "Long" : "Short",
                    Model = Str(review, "model"), Zone = c.NearestZone, ZonePrice = c.NearestZonePrice, StartSeq = c.Seq,
                    Entry = Dec(review, "entry") ?? c.Close, Stop = Dec(review, "stop") ?? 0, Target = Dec(review, "target") ?? 0,
                    ConfirmHigh = c.High, ConfirmLow = c.Low, Decision = "alert"
                };
                _open.Add(tr);
                Write("laya_alert_opened", new Dictionary<string, object>
                {
                    { "id", tr.Id }, { "side", tr.Side }, { "model", tr.Model }, { "entry", tr.Entry },
                    { "stop", tr.Stop == 0 ? null : (object)tr.Stop }, { "target", tr.Target == 0 ? null : (object)tr.Target },
                    { "rr", tr.HasBracket && tr.Entry != tr.Stop ? (object)Math.Round(Math.Abs(tr.Target - tr.Entry) / Math.Abs(tr.Entry - tr.Stop), 2) : null },
                    { "invalid_if", Str(review, "invalid_if") }, { "confidence", review.ContainsKey("confidence") ? review["confidence"] : null },
                    { "pillars", review.ContainsKey("pillars") ? review["pillars"] : null }, { "tools", review.ContainsKey("tools") ? review["tools"] : null },
                    { "zone", c.NearestZone }, { "zone_price", c.NearestZonePrice }, { "read", Str(review, "read") }
                }, nowUtc, c.Seq, c);
            }
        }

        // ------------------------------------------------------------------ rule audits of Laya's call against Fabio's model
        public List<Dictionary<string, object>> Audit(CandleCard c, Dictionary<string, object> r, List<SetupTicket> tickets)
        {
            var res = new List<Dictionary<string, object>>();
            Action<string, string, string> add = (rule, severity, msg) =>
                res.Add(new Dictionary<string, object> { { "rule", rule }, { "severity", severity }, { "message", msg }, { "action", Str(r, "action") }, { "phase", Str(r, "phase") } });
            string action = Str(r, "action"), phase = Str(r, "phase");
            bool alert = action == "alert_long" || action == "alert_short";
            string side = action == "alert_long" ? "Long" : action == "alert_short" ? "Short" : "";
            decimal tol = _p.ZoneToleranceTicks;
            var tools = ToolsOf(r);
            var pillars = r.ContainsKey("pillars") ? r["pillars"] as Dictionary<string, object> : null;

            if (alert)
            {
                if (string.IsNullOrEmpty(c.NearestZone) || c.NearestZoneTicks > 2 * tol)
                    add("alert_away_from_zone", "violation", string.Format(Inv, "alert {0} ticks from the nearest trade zone ({1}); Fabio trades only at a zone (location)", c.NearestZoneTicks, string.IsNullOrEmpty(c.NearestZone) ? "none" : c.NearestZone));
                if ((side == "Long" && c.Bias == "Bearish") || (side == "Short" && c.Bias == "Bullish"))
                    add("alert_against_bias", "violation", "alert " + side.ToLowerInvariant() + " against the " + c.Bias.ToLowerInvariant() + " bias (weigh the entry against the long-term auction)");
                if (!c.HasFlow)
                    add("alert_without_order_flow", "violation", "alert on a candle with no order flow (history bar): the battle of orders cannot be read");
                if (phase != (side == "Long" ? "setup_long" : "setup_short"))
                    add("alert_phase_mismatch", "inconsistency", "action " + action + " with phase " + phase + " (an alert needs the set-up phase: one side lost, the other won)");
                if (pillars == null)
                    add("alert_without_pillars", "inconsistency", "alert without her bias / location / approach / battle account");
                else
                {
                    var weak = new[] { "bias", "location", "approach", "battle" }.Where(k => !PillarOk(pillars, k)).ToList();
                    if (weak.Count > 0) add("alert_missing_pillar", "violation", "alert while by her own account these pillars are not met: " + string.Join(", ", weak));
                }
                decimal? stop = Dec(r, "stop"), target = Dec(r, "target"), entry = Dec(r, "entry") ?? c.Close;
                if (!stop.HasValue || !target.HasValue)
                    add("alert_without_stop_target", "inconsistency", "alert without a stop and a target (cannot be graded on R)");
                else
                {
                    decimal sgn = side == "Long" ? 1 : -1;
                    if ((stop.Value - entry.Value) * sgn >= 0 || (target.Value - entry.Value) * sgn <= 0)
                        add("alert_bracket_wrong_side", "violation", string.Format(Inv, "stop {0} / target {1} on the wrong side of the entry {2}", stop, target, entry));
                    else
                    {
                        if (c.NearestZonePrice != 0 && c.NearestZoneSide == side && (stop.Value - c.NearestZonePrice) * sgn >= 0)
                            add("stop_not_beyond_zone", "violation", string.Format(Inv, "stop {0} is not beyond the zone {1} (Fabio: stop just beyond the zone)", stop, c.NearestZonePrice));
                        decimal rr = Math.Abs(target.Value - entry.Value) / Math.Max(_p.TickSize, Math.Abs(entry.Value - stop.Value));
                        if (rr < 1m) add("alert_rr_below_1", "violation", string.Format(Inv, "R:R {0:0.00} below 1 (Fabio aims for about 1:2; the momentum model about 1:1)", rr));
                    }
                }
                if (c.InCompression)
                    add("alert_in_compression", "violation", "alert inside a compression (band squeeze): \"don't diddle in the middle\"");
                if (c.ApproachState == "Effortless" && c.NearestZoneSide == side)
                    add("alert_after_effortless_approach", "violation", "fade after an effortless approach into the level (reactor: the other side stepped away)");
                if (!tools.Overlaps(new[] { "delta", "footprint", "big_trades", "absorption", "cvd" }))
                    add("alert_without_order_flow_evidence", "violation", "alert without any order-flow tool in her evidence (delta, footprint, big trades)");
                if (c.NearestZoneSide != "" && c.NearestZoneSide != side && c.NearestZoneTicks <= tol)
                    add("alert_wrong_side_of_zone", "inconsistency", "alert " + side.ToLowerInvariant() + " at a zone traded " + c.NearestZoneSide.ToLowerInvariant());
            }
            if ((phase == "battle_at_zone" || phase == "setup_long" || phase == "setup_short") && !alert)
                if (!tools.Overlaps(new[] { "delta", "footprint", "big_trades", "absorption", "cvd" }))
                    add("battle_without_order_flow_evidence", "inconsistency", "a battle / set-up phase without delta, footprint or big trades in her evidence");
            if (!c.HasFlow && (phase == "battle_at_zone" || phase.StartsWith("setup", StringComparison.Ordinal)))
                add("battle_on_no_flow_candle", "violation", "battle / set-up read on a candle with no order flow");

            // tools she cites that had no data on this candle
            if (tools.Contains("book") && c.Liquidity == null) add("cited_missing_book", "inconsistency", "cited the order book, but this candle had no book data");
            if ((tools.Contains("footprint") || tools.Contains("delta")) && !c.HasFlow) add("cited_missing_flow", "inconsistency", "cited footprint / delta on a candle without order flow");

            // her decisions on the engine's set-ups of this candle vs her own read
            foreach (var t in tickets ?? new List<SetupTicket>())
            {
                if (t.Setup == null) continue;
                string ts = t.Setup.Side.ToString();
                if (t.Status == TicketStatus.Approved && !(alert && side == ts) && action != "watch")
                    add("approved_but_read_disagrees", "inconsistency", "approved the engine's " + ts.ToLowerInvariant() + " set-up " + t.Id + " but her read of the candle is " + action + " / " + phase);
                if (t.Status == TicketStatus.Rejected && alert && side == ts)
                    add("rejected_but_alerted", "inconsistency", "rejected set-up " + t.Id + " yet alerted the same side on the same candle");
            }
            if (c.Checklist != null && c.Checklist.AllRequiredMet && c.Gate == "signal" && phase == "away_from_zones")
                add("engine_setup_read_as_no_zone", "info", "the engine found a complete " + c.Checklist.Side.ToString().ToLowerInvariant() + " set-up (" + c.Checklist.Tag + ") but she read the candle as away from zones");
            if (c.Watch != null && c.Watch.Count > 0 && alert && !c.Watch.Any(w => w.Side.ToString() == side) && (c.Checklist == null || !c.Checklist.AllRequiredMet))
                add("alert_without_engine_support", "info", "alert where neither the engine nor a watched model had a complete " + side.ToLowerInvariant() + " set-up");
            return res;
        }

        // ------------------------------------------------------------------ internals
        private void Candidates(CandleCard c, DateTime nowUtc)
        {
            var now = new Dictionary<string, SetupEvaluation>();
            foreach (var ev in (c.Considered ?? new List<SetupEvaluation>()).Where(InPlay)
                         .OrderByDescending(e => e.AllRequiredMet).ThenByDescending(e => e.RequiredMetCount).Take(MaxCandidatesPerCandle))
            {
                string key = KeyOf(ev);
                if (!now.ContainsKey(key)) now[key] = ev;
            }
            bool signal = c.Gate == "signal";
            string bestKey = c.Checklist == null ? null : KeyOf(c.Checklist);

            foreach (var kv in now)
            {
                Candidate cd;
                var ev = kv.Value;
                if (!_candidates.TryGetValue(kv.Key, out cd))
                {
                    cd = new Candidate { Key = kv.Key, FirstSeq = c.Seq };
                    _candidates[kv.Key] = cd;
                    var d = SetupDetail(ev); d["key"] = kv.Key;
                    Write("candidate_opened", d, nowUtc, c.Seq, c);
                }
                else
                {
                    var changed = new List<object>();
                    foreach (var ch in ev.Checks)
                    {
                        var prev = cd.Last.Checks.FirstOrDefault(x => x.Name == ch.Name);
                        if (prev == null || prev.State != ch.State)
                            changed.Add(new Dictionary<string, object> { { "check", ch.Name }, { "from", prev == null ? "-" : prev.State.ToString() }, { "to", ch.State.ToString() }, { "required", ch.Required }, { "detail", ch.Detail } });
                    }
                    if (changed.Count > 0)
                        Write("candidate_update", new Dictionary<string, object>
                        {
                            { "key", kv.Key }, { "changed", changed }, { "required_met", ev.RequiredMetCount }, { "required_total", ev.RequiredCount },
                            { "all_required_met", ev.AllRequiredMet }, { "candles", cd.Bars + 1 }
                        }, nowUtc, c.Seq, c);
                }
                cd.Bars++;
                if (ev.Checks.Any(x => x.Name.StartsWith("Losing side absorbed", StringComparison.Ordinal) && x.State == CheckState.Met)) cd.AbsorbSeen = true;
                cd.Last = ev;
                if (ev.AllRequiredMet)
                {
                    string reason = kv.Key == bestKey && signal ? "became_signal"
                                  : kv.Key == bestKey && c.Gate.StartsWith("blocked", StringComparison.Ordinal) ? "blocked"
                                  : "not_chosen";
                    string detail = reason == "became_signal" ? "every required rule met: set-up sent for Laya's decision"
                                  : reason == "blocked" ? c.Gate
                                  : "every required rule met, but another set-up ranked higher on this candle";
                    CloseCandidate(cd, reason, detail, c, nowUtc);
                }
            }
            foreach (var cd in _candidates.Values.Where(x => !now.ContainsKey(x.Key)).ToList())
            {
                string reason, detail;
                Classify(cd, c, out reason, out detail);
                CloseCandidate(cd, reason, detail, c, nowUtc);
            }
        }

        private void Classify(Candidate cd, CandleCard c, out string reason, out string detail)
        {
            var ev = cd.Last;
            decimal tol = _p.ZoneToleranceTicks * _p.TickSize;
            var failed = ev.Checks.Where(x => x.Required && x.State != CheckState.Met).Select(x => x.Name).ToList();
            if (ev.Zone != null && ev.Zone.Price != 0)
            {
                decimal zp = ev.Zone.Price;
                bool broke = ev.Side == Side.Long ? c.Close < zp - tol : ev.Side == Side.Short && c.Close > zp + tol;
                bool left = ev.Side == Side.Long ? c.Close > zp + 3 * tol : ev.Side == Side.Short && c.Close < zp - 3 * tol;
                if (broke) { reason = "zone_broke"; detail = string.Format(Inv, "closed {0} through the {1} zone {2}: invalidated (the zone broke)", c.Close, ev.Side == Side.Long ? "support" : "resistance", zp); return; }
                if (left) { reason = "left_zone"; detail = string.Format(Inv, "price left the zone {0} in the set-up's direction (close {1}) without a complete set-up; still missing: {2}", zp, c.Close, Join(failed)); return; }
            }
            if (cd.AbsorbSeen && failed.Any(f => f.StartsWith("Winning side", StringComparison.Ordinal)))
            { reason = "absorption_expired"; detail = string.Format(Inv, "absorption seen but no winner within {0} candles (MaxConfirmBars)", _p.MaxConfirmBars); return; }
            reason = "conditions_not_met";
            detail = "no longer in play; rules not met: " + Join(failed);
        }

        private void CloseCandidate(Candidate cd, string reason, string detail, CandleCard c, DateTime nowUtc)
        {
            var ev = cd.Last;
            Write("candidate_closed", new Dictionary<string, object>
            {
                { "key", cd.Key }, { "reason", reason }, { "detail", detail }, { "candles", cd.Bars }, { "opened_seq", cd.FirstSeq },
                { "side", ev.Side.ToString() }, { "model", ev.Model }, { "tag", ev.Tag }, { "zone_price", ev.Zone == null ? 0 : ev.Zone.Price },
                { "failed_required", ev.Checks.Where(x => x.Required && x.State != CheckState.Met).Select(x => (object)x.Name).ToList() },
                { "failed_categories", ev.Checks.Where(x => x.Required && x.State != CheckState.Met).Select(x => (object)Category(x.Name)).Distinct().ToList() },
                { "met_optional", ev.Checks.Where(x => !x.Required && x.State == CheckState.Met).Select(x => (object)x.Name).ToList() },
                { "close", c == null ? 0 : c.Close }
            }, nowUtc, c == null ? (int?)null : c.Seq, c);
            _candidates.Remove(cd.Key);
        }

        /// <summary>The Fabio pillar a check belongs to, for counting why set-ups fail.</summary>
        public static string Category(string check)
        {
            string n = (check ?? "").ToLowerInvariant();
            if (n.Contains("bias") || n.Contains("auction") || n.Contains("value") && n.Contains("accept")) return "bias";
            if (n.StartsWith("price at") || n.Contains("zone") && !n.Contains("stop") || n.Contains("level") || n.Contains("retest") || n.Contains("initial balance")) return "location";
            if (n.Contains("approach") || n.Contains("effortless") || n.Contains("struggle")) return "approach";
            if (n.Contains("absorb") || n.Contains("winning") || n.Contains("wins") || n.Contains("delta") || n.Contains("aggress") || n.Contains("footprint") || n.Contains("big trades") || n.Contains("trapped")) return "battle";
            if (n.Contains("stop") || n.Contains("r:r") || n.Contains("target")) return "risk";
            return "model";
        }

        private void Follow(CandleCard c, DateTime nowUtc)
        {
            foreach (var tr in _open.ToList())
            {
                if (c.Seq <= tr.StartSeq) continue;
                if (tr.ConfirmHigh == 0 && tr.ConfirmLow == 0)
                {
                    CandleCard cc;
                    if (_cards.TryGetValue(tr.StartSeq, out cc)) { tr.ConfirmHigh = cc.High; tr.ConfirmLow = cc.Low; }
                }
                tr.Bars++;
                decimal s = tr.Sign;
                decimal fav = s > 0 ? c.High - tr.Entry : tr.Entry - c.Low;
                decimal adv = s > 0 ? tr.Entry - c.Low : c.High - tr.Entry;
                tr.Mfe = Math.Max(tr.Mfe, fav); tr.Mae = Math.Max(tr.Mae, adv);
                bool stop = tr.Stop != 0 && (s > 0 ? c.Low <= tr.Stop : c.High >= tr.Stop);
                bool target = tr.Target != 0 && (s > 0 ? c.High >= tr.Target : c.Low <= tr.Target);
                var warn = new List<object>();
                if (!tr.WinnerFailedSent && tr.ConfirmHigh != 0 && (s > 0 ? c.Low < tr.ConfirmLow : c.High > tr.ConfirmHigh) && !stop)
                {
                    tr.WinnerFailedSent = true;
                    warn.Add("winner_failed");
                    Write("signal_warning", new Dictionary<string, object> { { "id", tr.Id }, { "source", tr.Source }, { "warning", "winner_failed" },
                        { "detail", string.Format(Inv, "price took out the confirmation candle's {0} ({1}): the side that won is failing", s > 0 ? "low" : "high", s > 0 ? tr.ConfirmLow : tr.ConfirmHigh) } }, nowUtc, c.Seq, c);
                }
                if (!tr.Retested && tr.ZonePrice != 0 && c.Low <= tr.ZonePrice && c.High >= tr.ZonePrice && !stop)
                {
                    tr.Retested = true;
                    warn.Add("zone_retested");
                    Write("signal_warning", new Dictionary<string, object> { { "id", tr.Id }, { "source", tr.Source }, { "warning", "zone_retested" },
                        { "detail", string.Format(Inv, "price came back to the zone {0}", tr.ZonePrice) } }, nowUtc, c.Seq, c);
                }
                if (stop) { Close(tr, target ? "stop (target touched in the same candle)" : "stop", tr.Stop, c, nowUtc); continue; }
                if (target) { Close(tr, "target", tr.Target, c, nowUtc); continue; }
                Write("signal_progress", new Dictionary<string, object>
                {
                    { "id", tr.Id }, { "source", tr.Source }, { "candles", tr.Bars }, { "close", c.Close },
                    { "open_points", Math.Round((c.Close - tr.Entry) * s, 2) }, { "best_points", tr.Mfe }, { "worst_points", tr.Mae }
                }, nowUtc, c.Seq, c);
                if (tr.Source != "engine" && !tr.HasBracket && tr.Bars >= MaxAlertBars) Close(tr, "time_limit", c.Close, c, nowUtc);
            }
        }

        private void Close(Tracked tr, string outcome, decimal exit, CandleCard c, DateTime nowUtc)
        {
            decimal pts = (exit - tr.Entry) * tr.Sign;
            decimal risk = tr.Stop == 0 ? 0 : Math.Abs(tr.Entry - tr.Stop);   // no stop given: no R
            Write(tr.Source == "laya" ? "laya_alert_closed" : tr.Source == "watch" ? "shadow_closed" : "signal_closed", new Dictionary<string, object>
            {
                { "id", tr.Id }, { "source", tr.Source }, { "side", tr.Side }, { "model", tr.Model }, { "zone", tr.Zone },
                { "outcome", outcome }, { "invalidated", outcome.StartsWith("stop", StringComparison.Ordinal) || outcome == "invalidated_by_laya" },
                { "entry", tr.Entry }, { "stop", tr.Stop == 0 ? null : (object)tr.Stop }, { "target", tr.Target == 0 ? null : (object)tr.Target },
                { "exit", exit }, { "points", Math.Round(pts, 2) }, { "r", risk > 0 ? (object)Math.Round(pts / risk, 2) : null },
                { "best_points", tr.Mfe }, { "worst_points", tr.Mae }, { "candles", tr.Bars },
                { "decision", tr.Decision }, { "decision_reason", tr.DecisionReason }, { "winner_failed_before", tr.WinnerFailedSent }
            }, nowUtc, c == null ? (int?)null : c.Seq, c);
            _open.Remove(tr);
            if (tr.Id != null) _byTicket.Remove(tr.Id);
        }

        private void EndSession(DateTime nowUtc, string why)
        {
            var c = _lastCard;
            _shadowCount.Clear(); _shadowLast.Clear();
            foreach (var tr in _open.ToList()) Close(tr, why, c == null ? tr.Entry : c.Close, c, nowUtc);
            foreach (var cd in _candidates.Values.ToList()) CloseCandidate(cd, why, "the session ended", c, nowUtc);
            if (_watch != null)
            {
                Write("laya_watch_closed", new Dictionary<string, object> { { "reason", why }, { "candles", _watch.Candles }, { "opened_seq", _watch.FirstSeq }, { "model", _watch.Model } }, nowUtc, c == null ? (int?)null : c.Seq, c);
                _watch = null;
            }
        }

        /// <summary>
        /// Switched-off models (model_watch): when one meets every rule on a closed candle it becomes a watch signal,
        /// under the same discipline rules as a live model (MaxSignalsPerSession and MinBarsBetweenSignals, per model),
        /// and is played out like the engine's signals. Never traded: this is the model's live track record.
        /// </summary>
        private void Shadows(CandleCard c, DateTime nowUtc)
        {
            if (c.Watch == null) return;
            foreach (var w in c.Watch.Where(x => x.AllRequiredMet))
            {
                string model = w.Tag;
                string key = KeyOf(w);
                int count, last;
                _shadowCount.TryGetValue(model, out count);
                string skip = _open.Any(x => x.Source == "watch" && x.Model == model && x.Side == w.Side.ToString()) ? "already open: one at a time per model and side"
                            : count >= _p.MaxSignalsPerSession ? string.Format(Inv, "{0} watch signals already this session (MaxSignalsPerSession)", count)
                            : _shadowLast.TryGetValue(model, out last) && c.Seq - last < _p.MinBarsBetweenSignals ? string.Format(Inv, "only {0} candle(s) since its last watch signal (MinBarsBetweenSignals)", c.Seq - last)
                            : null;
                var d = SetupDetail(w);
                d["key"] = key;
                if (skip != null)
                {
                    d["reason"] = skip;
                    Write("shadow_skipped", d, nowUtc, c.Seq, c);
                    continue;
                }
                _shadowCount[model] = count + 1; _shadowLast[model] = c.Seq;
                var tr = new Tracked
                {
                    Id = "watch-" + c.Seq + "-" + w.Model + "-" + w.Side, Source = "watch", Side = w.Side.ToString(), Model = model,
                    Zone = w.Zone == null ? "" : w.Zone.Label, ZonePrice = w.Zone == null ? 0 : w.Zone.Price,
                    Entry = w.Entry != 0 ? w.Entry : c.Close, Stop = w.Stop, Target = w.Target, StartSeq = c.Seq,
                    ConfirmHigh = c.High, ConfirmLow = c.Low, Decision = "watch (switched off, not traded)"
                };
                _open.Add(tr);
                d["id"] = tr.Id;
                Write("shadow_signal_created", d, nowUtc, c.Seq, c);
            }
        }

        private bool InPlay(SetupEvaluation ev)
        {
            if (ev == null || ev.RequiredCount == 0) return false;
            if (ev.AllRequiredMet) return true;
            if (ev.Checks.Any(x => x.Required && x.State == CheckState.Met && x.Name.StartsWith("Price at", StringComparison.Ordinal))) return true;
            return ev.RequiredCount >= 3 && ev.RequiredMetCount >= ev.RequiredCount - 1;
        }

        private static string KeyOf(SetupEvaluation ev)
        {
            return string.Format(Inv, "{0}|{1}|{2}|{3}", ev.Model, ev.Side, ev.Zone == null ? "-" : ev.Zone.Kind.ToString(), ev.Zone == null ? 0 : ev.Zone.Price);
        }

        private Dictionary<string, object> SetupDetail(SetupEvaluation s)
        {
            return new Dictionary<string, object>
            {
                { "side", s.Side.ToString() }, { "model", s.Model }, { "tag", s.Tag },
                { "zone", s.Zone == null ? null : new Dictionary<string, object> { { "kind", s.Zone.Kind.ToString() }, { "price", s.Zone.Price }, { "label", s.Zone.Label }, { "source", s.Zone.Source.ToString() } } },
                { "entry", s.Entry }, { "stop", s.Stop }, { "target", s.Target }, { "rr", Math.Round(s.Rr, 2) },
                { "required_met", s.RequiredMetCount }, { "required_total", s.RequiredCount },
                { "confluence_met", s.ConfluenceMet }, { "confluence_total", s.ConfluenceCount }, { "all_required_met", s.AllRequiredMet },
                { "checks", s.Checks.Select(x => (object)new Dictionary<string, object>
                    {
                        { "name", x.Name }, { "state", x.State.ToString() }, { "required", x.Required }, { "source", x.Source.ToString() },
                        { "pillar", Category(x.Name) }, { "detail", x.Detail }
                    }).ToList() }
            };
        }

        private Dictionary<string, object> CandleDetail(CandleCard c)
        {
            var missing = new List<object>();
            int buyImb = 0, sellImb = 0, stackedB = 0, stackedS = 0;
            if (c.HasFlow && c.Ladder != null && c.Ladder.Length > 0)
            {
                var lj = c.LadderJson();
                buyImb = ((List<decimal>)lj["buy_imbalances"]).Count; sellImb = ((List<decimal>)lj["sell_imbalances"]).Count;
                stackedB = ((List<object>)lj["stacked_buy_imbalances"]).Count; stackedS = ((List<object>)lj["stacked_sell_imbalances"]).Count;
            }
            else missing.Add("footprint");
            if (!c.HasFlow) { missing.Add("delta"); missing.Add("big_trades"); }
            if (c.Liquidity == null && c.Live != false) missing.Add("book");   // no book on replayed candles is expected
            if (c.PriorPoc == 0) missing.Add("prior_value");
            if (c.DevPoc == 0) missing.Add("developing_value");
            if (c.Vwap == 0) missing.Add("vwap");
            if (string.IsNullOrEmpty(c.AuctionVs3Month)) missing.Add("composition");
            if (c.IbHigh == 0) missing.Add("initial_balance");
            var tools = new Dictionary<string, object>
            {
                { "order_flow", c.HasFlow }, { "delta", c.HasFlow ? (object)c.Delta : null }, { "delta_vs_avg", c.HasFlow ? (object)Math.Round(c.DeltaVsAvg, 2) : null }, { "session_cvd", c.SessionCvd },
                { "big_buys", c.BigBuys < 0 ? null : (object)c.BigBuys }, { "big_sells", c.BigSells < 0 ? null : (object)c.BigSells },
                { "footprint_rows", c.Ladder == null || !c.HasFlow ? 0 : c.Ladder.Length }, { "buy_imbalances", buyImb }, { "sell_imbalances", sellImb },
                { "stacked_buy", stackedB }, { "stacked_sell", stackedS },
                { "bid_share_at_low", c.HasFlow ? (object)Math.Round(c.BidShareAtLow, 2) : null }, { "ask_share_at_high", c.HasFlow ? (object)Math.Round(c.AskShareAtHigh, 2) : null },
                { "delta_at_low", c.HasFlow ? (object)c.DeltaAtLow : null }, { "delta_at_high", c.HasFlow ? (object)c.DeltaAtHigh : null }, { "bar_poc", c.BarPoc },
                { "book", c.Liquidity == null ? null : (object)new Dictionary<string, object>
                    {
                        { "bid_walls", c.Liquidity.BidWalls.Count }, { "ask_walls", c.Liquidity.AskWalls.Count }, { "imbalance", Math.Round(c.Liquidity.Imbalance, 2) },
                        { "pulled", c.Liquidity.Pulled.Count }, { "traded_through", c.Liquidity.TradedThrough.Count }
                    } },
                { "prior_value", new List<object> { c.PriorVal, c.PriorPoc, c.PriorVah } }, { "developing_value", new List<object> { c.DevVal, c.DevPoc, c.DevVah } },
                { "vwap", Math.Round(c.Vwap, 2) }, { "vwap_sd", Math.Round(c.VwapSd, 2) }, { "ib", new List<object> { c.IbLow, c.IbHigh } }
            };
            return new Dictionary<string, object>
            {
                { "live", c.Live.HasValue ? (object)c.Live.Value : null },
                { "bar", new Dictionary<string, object>
                    {
                        { "open", c.Open }, { "high", c.High }, { "low", c.Low }, { "close", c.Close }, { "volume", c.Volume },
                        { "range_vs_avg", Math.Round(c.RangeVsAvg, 2) }, { "volume_vs_avg", Math.Round(c.VolumeVsAvg, 2) },
                        { "body_fraction", Math.Round(c.BodyFraction, 2) }, { "close_position", Math.Round(c.ClosePosition, 2) }
                    } },
                { "tools", tools }, { "tools_missing", missing },
                { "context", new Dictionary<string, object>
                    {
                        { "bias", c.Bias }, { "location", c.Location }, { "vs_3_month_value", c.AuctionVs3Month },
                        { "nearest_zone", c.NearestZone }, { "zone_price", c.NearestZonePrice }, { "zone_side", c.NearestZoneSide }, { "distance_ticks", c.NearestZoneTicks },
                        { "approach", c.ApproachState }, { "approach_efficiency", Math.Round(c.ApproachEfficiency, 2) },
                        { "in_compression", c.InCompression }, { "path_of_least_resistance", c.PathOfLeastResistance }
                    } },
                { "engine", new Dictionary<string, object>
                    {
                        { "best", c.Checklist == null ? null : (object)c.Checklist.Tag }, { "best_side", c.Checklist == null ? null : (object)c.Checklist.Side.ToString() },
                        { "required_met", c.Checklist == null ? 0 : c.Checklist.RequiredMetCount }, { "required_total", c.Checklist == null ? 0 : c.Checklist.RequiredCount },
                        { "gate", c.Gate ?? "" }, { "evaluated", c.Considered == null ? 0 : c.Considered.Count },
                        { "model_watch", c.Watch == null ? new List<object>() : c.Watch.Select(w => (object)(w.Side + " " + w.Tag)).ToList() }
                    } }
            };
        }

        private void Write(string kind, Dictionary<string, object> data, DateTime nowUtc, int? seq, CandleCard c = null)
        {
            var e = new Dictionary<string, object> { { "t", nowUtc }, { "kind", kind } };
            if (seq.HasValue) e["seq"] = seq.Value;
            var card = c ?? (seq.HasValue && _cards.ContainsKey(seq.Value) ? _cards[seq.Value] : null);
            if (card != null) e["bar_time"] = card.Time.ToString("yyyy-MM-ddTHH:mm:ss", Inv);
            foreach (var kv in data) e[kv.Key] = kv.Value;
            _recent.Add(e);
            if (_recent.Count > MaxRecent) _recent.RemoveRange(0, _recent.Count - MaxRecent);
            Written++;
            if (string.IsNullOrEmpty(Dir)) return;
            DateTime session = card != null ? card.Session : _session != DateTime.MinValue ? _session : nowUtc.Date;
            try { File.AppendAllText(FilePath(session), Json.Write(e) + "\n"); } catch (Exception) { /* the history is best effort */ }
        }

        private static HashSet<string> ToolsOf(Dictionary<string, object> r)
        {
            var set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            object v;
            if (r.TryGetValue("tools", out v) && v is List<object>)
                foreach (var x in (List<object>)v) if (x != null) set.Add(x.ToString().Trim().ToLowerInvariant().Replace(' ', '_'));
            return set;
        }

        private static bool PillarOk(Dictionary<string, object> pillars, string k)
        {
            object v;
            if (!pillars.TryGetValue(k, out v) || v == null) return false;
            if (v is bool) return (bool)v;
            string s = v.ToString().Trim().ToLowerInvariant();
            return s == "ok" || s == "yes" || s == "true" || s == "met" || s.StartsWith("ok", StringComparison.Ordinal);
        }

        private static string Join(List<string> xs) { return xs.Count == 0 ? "(none recorded)" : string.Join("; ", xs); }
        private static bool IsTrue(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v is bool && (bool)v; }
        private static string Str(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v != null ? v.ToString() : ""; }
        private static decimal? Dec(Dictionary<string, object> d, string k)
        {
            object v;
            if (!d.TryGetValue(k, out v) || v == null) return null;
            decimal x;
            if (v is decimal) return (decimal)v;
            if (v is double) return (decimal)(double)v;
            if (v is long) return (long)v;
            if (v is int) return (int)v;
            return decimal.TryParse(v.ToString(), NumberStyles.Float, Inv, out x) && x != 0 ? x : (decimal?)null;
        }
    }
}
