using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;

namespace FabioOrderflow.Core
{
    public enum TicketStatus { Pending, Approved, Rejected, Expired, Auto, Taken, Skipped }

    /// <summary>One set-up handed to Laya (the AI reviewer) for an approve / reject decision.</summary>
    public sealed class SetupTicket
    {
        public string Id;
        public DateTime CreatedUtc;
        public DateTime? DecidedUtc;
        public string Instrument;
        public SetupEvaluation Setup;
        public TicketStatus Status;
        public string Reason = "";
        public string Outcome = "";       // filled in by the strategy: entered / skipped / target / stop / flat
        /// <summary>A ticket of before a restart, as the journal kept it: shown, never decided or traded again.</summary>
        public Dictionary<string, object> Restored;

        public Dictionary<string, object> ToJson()
        {
            if (Restored != null) return Restored;
            var s = Setup;
            return new Dictionary<string, object>
            {
                { "id", Id }, { "created_utc", CreatedUtc }, { "decided_utc", DecidedUtc },
                { "instrument", Instrument }, { "status", Status.ToString().ToLowerInvariant() },
                { "reason", Reason }, { "outcome", Outcome },
                { "setup", s == null ? null : LayaBridge.SetupToJson(s) }
            };
        }
    }

    /// <summary>
    /// The meeting point between the ATAS strategy and Laya. Thread-safe: the strategy, the HTTP server and the
    /// trading callbacks all run on different threads.
    ///  * The strategy publishes each live set-up as a ticket and the current market state.
    ///  * Laya reads them (through BridgeServer / the MCP server) and approves or rejects a ticket with a reason.
    ///  * A ticket not decided within the timeout expires and is NOT traded.
    ///  * Every event is appended to a JSON-lines journal for review.
    /// Laya can only veto: the strategy's hard limits (stop, loss cap, max trades, flat at session end) stay in code.
    /// </summary>
    public sealed class LayaBridge
    {
        private readonly object _lock = new object();
        private readonly List<SetupTicket> _tickets = new List<SetupTicket>();
        private readonly List<Dictionary<string, object>> _journal = new List<Dictionary<string, object>>();
        private string _stateJson = "{}";
        private int _seq;
        private readonly List<CandleCard> _cards = new List<CandleCard>();
        private readonly Dictionary<int, Dictionary<string, object>> _reviews = new Dictionary<int, Dictionary<string, object>>();
        public int MaxCandles = 300;
        private Dictionary<string, object> _plan;

        public int ApprovalTimeoutSeconds = 90;   // Laya's warm session decides in about 2-5 s; a slow fallback read takes 10-60 s
        public string JournalPath;            // optional JSON-lines file
        public int MaxKept = 500;
        /// <summary>One id per start of the engine. Candles are numbered from the oldest bar the engine was started with, so after a
        /// restart the same candle can have another number: whoever remembers numbers (Laya's runner, the dashboard) sees a
        /// new id and finds its place again by candle time.</summary>
        public string Run { get; private set; } = NewRunId(0);
        private int _runs;
        private static string NewRunId(int n) { return DateTime.UtcNow.ToString("yyyyMMddHHmmssfff", System.Globalization.CultureInfo.InvariantCulture) + (n > 0 ? "-" + n : ""); }
        /// <summary>The candles on the bridge are about to be replaced (contract roll: every price moved): readers load them again.</summary>
        public void NewRun() { lock (_lock) { Run = NewRunId(++_runs); Monitor.PulseAll(_lock); } }
        /// <summary>Optional QA history of every candle, candidate, signal, decision and Laya read (see SignalHistory).</summary>
        public SignalHistory History;

        public SetupTicket Publish(SetupEvaluation s, string instrument, DateTime nowUtc, bool needsApproval)
        {
            lock (_lock)
            {
                var t = new SetupTicket
                {
                    Id = nowUtc.ToString("yyyyMMdd-HHmmss") + "-" + (++_seq),
                    CreatedUtc = nowUtc, Instrument = instrument ?? "", Setup = s,
                    Status = needsApproval ? TicketStatus.Pending : TicketStatus.Auto
                };
                if (s != null) s.TicketId = t.Id;            // the candle card names its ticket (chart: Laya's decision on the signal)
                _tickets.Add(t);
                if (_tickets.Count > MaxKept) _tickets.RemoveAt(0);
                Log("setup", t.ToJson(), nowUtc);
                if (History != null) History.OnSetup(t, nowUtc);
                Monitor.PulseAll(_lock);
                return t;
            }
        }

        /// <summary>Laya's decision. False if the ticket is unknown or no longer pending (decided, expired).</summary>
        public bool Decide(string id, bool approve, string reason, DateTime nowUtc, out string error)
        {
            lock (_lock)
            {
                ExpireLocked(nowUtc);
                var t = _tickets.FirstOrDefault(x => x.Id == id);
                if (t == null) { error = "unknown set-up id"; return false; }
                if (t.Status != TicketStatus.Pending) { error = "set-up is " + t.Status.ToString().ToLowerInvariant() + ", not pending"; return false; }
                t.Status = approve ? TicketStatus.Approved : TicketStatus.Rejected;
                t.Reason = reason ?? "";
                t.DecidedUtc = nowUtc;
                Log("decision", t.ToJson(), nowUtc);
                if (History != null) History.OnDecision(t, nowUtc);
                Monitor.PulseAll(_lock);
                error = null;
                return true;
            }
        }

        /// <summary>Strategy side: current status of a ticket (expires it first if the timeout passed).</summary>
        public TicketStatus StatusOf(string id, DateTime nowUtc)
        {
            lock (_lock)
            {
                ExpireLocked(nowUtc);
                var t = _tickets.FirstOrDefault(x => x.Id == id);
                return t == null ? TicketStatus.Expired : t.Status;
            }
        }

        public void SetOutcome(string id, TicketStatus? status, string outcome, DateTime nowUtc)
        {
            lock (_lock)
            {
                var t = _tickets.FirstOrDefault(x => x.Id == id);
                if (t == null) return;
                if (status.HasValue) t.Status = status.Value;
                if (outcome != null) t.Outcome = outcome;
                Log("outcome", t.ToJson(), nowUtc);
            }
        }

        public void Event(string kind, Dictionary<string, object> data, DateTime nowUtc)
        {
            lock (_lock) Log(kind, data, nowUtc);
        }

        public void SetState(string json) { lock (_lock) _stateJson = string.IsNullOrEmpty(json) ? "{}" : json; }

        /// <summary>The engine's state, plus the day's options (gamma) levels with their distance from the last price.</summary>
        public string StateJson
        {
            get
            {
                var opt = OptionsLevels;                  // loads the saved levels after a restart
                string json;
                lock (_lock) json = _stateJson;
                if (opt == null) return json;
                try
                {
                    var d = Json.Parse(json) as Dictionary<string, object>;
                    if (d == null) return json;
                    d["options_levels"] = OptionsWithDistances(opt, d.ContainsKey("last_price") && d["last_price"] is decimal ? (decimal)d["last_price"] : 0m);
                    return Json.Write(d);
                }
                catch (FormatException) { return json; }
            }
        }

        // ------------------------------------------------------------------ options (gamma) levels, entered by the trader
        private Dictionary<string, object> _options;
        private bool _optionsLoaded;

        /// <summary>Where the day's options levels are kept across restarts (next to the journal, or the user's config folder).</summary>
        public string OptionsPath
        {
            get
            {
                string dir = !string.IsNullOrEmpty(JournalPath) ? Path.GetDirectoryName(JournalPath) : null;
                return string.IsNullOrEmpty(dir) ? null : Path.Combine(dir, "options_levels.json");
            }
        }

        /// <summary>
        /// Saves the day's options levels: {"session":"yyyy-MM-dd", "source":"ATAS Options Chain", "levels":[{"name":"Call wall","price":5250}, ...]}.
        /// Context for Laya only: SKILL.md does not use options data.
        /// </summary>
        public bool SetOptionsLevels(Dictionary<string, object> body, DateTime nowUtc, out string error)
        {
            error = null;
            var list = body == null ? null : body.ContainsKey("levels") ? body["levels"] as List<object> : null;
            if (list == null) { error = "body needs \"levels\": [{\"name\": ..., \"price\": ...}]"; return false; }
            if (list.Count > 12) { error = "at most 12 levels"; return false; }
            var clean = new List<object>();
            foreach (var o in list)
            {
                var l = o as Dictionary<string, object>;
                if (l == null || !(l.ContainsKey("price") && l["price"] is decimal) || !(l.ContainsKey("name") && l["name"] is string)) { error = "each level needs a name and a price"; return false; }
                decimal price = (decimal)l["price"]; string name = ((string)l["name"]).Trim();
                if (price <= 0 || name.Length == 0 || name.Length > 40) { error = "bad level: " + name; return false; }
                clean.Add(new Dictionary<string, object> { { "name", name }, { "price", price } });
            }
            var d = new Dictionary<string, object>
            {
                { "session", body.ContainsKey("session") && body["session"] is string ? body["session"] : nowUtc.ToString("yyyy-MM-dd") },
                { "source", body.ContainsKey("source") && body["source"] is string ? ((string)body["source"]).Trim() : "" },
                { "levels", clean }, { "saved_utc", nowUtc }
            };
            lock (_lock) { _options = clean.Count == 0 ? null : d; _optionsLoaded = true; Log("options_levels", d, nowUtc); }
            var path = OptionsPath;
            if (path != null) try { File.WriteAllText(path, Json.Write(d)); } catch (Exception) { /* best effort */ }
            return true;
        }

        public Dictionary<string, object> OptionsLevels
        {
            get
            {
                lock (_lock)
                {
                    if (!_optionsLoaded)
                    {
                        _optionsLoaded = true;
                        var path = OptionsPath;
                        if (path != null && File.Exists(path))
                            try { _options = Json.Parse(File.ReadAllText(path)) as Dictionary<string, object>; } catch (Exception) { _options = null; }
                    }
                    return _options;
                }
            }
        }

        private static Dictionary<string, object> OptionsWithDistances(Dictionary<string, object> opt, decimal last)
        {
            var levels = new List<object>();
            foreach (var o in (opt["levels"] as List<object>) ?? new List<object>())
            {
                var l = (Dictionary<string, object>)o;
                decimal p = (decimal)l["price"];
                levels.Add(new Dictionary<string, object>
                {
                    { "name", l["name"] }, { "price", p },
                    { "points_from_price", last > 0 ? (object)(p - last) : null },
                    { "side", last <= 0 ? "" : p > last ? "above" : p < last ? "below" : "at price" }
                });
            }
            return new Dictionary<string, object>
            {
                { "session", opt.ContainsKey("session") ? opt["session"] : "" }, { "source", opt.ContainsKey("source") ? opt["source"] : "" },
                { "levels", levels }, { "note", "Entered by the trader from ATAS's options tools. Context only: not part of Fabio's method." }
            };
        }

        public List<SetupTicket> Tickets(string status, DateTime nowUtc, int limit = 50)
        {
            lock (_lock)
            {
                ExpireLocked(nowUtc);
                IEnumerable<SetupTicket> q = _tickets;
                if (!string.IsNullOrEmpty(status) && status != "all")
                    q = q.Where(t => string.Equals(t.Status.ToString(), status, StringComparison.OrdinalIgnoreCase));
                return q.Reverse().Take(Math.Max(1, limit)).ToList();
            }
        }

        /// <summary>Long-poll: returns pending tickets as soon as there is one, or an empty list after the timeout.</summary>
        public List<SetupTicket> WaitForPending(TimeSpan timeout, Func<DateTime> clock)
        {
            var until = DateTime.UtcNow + timeout;
            lock (_lock)
            {
                while (true)
                {
                    ExpireLocked(clock());
                    var p = _tickets.Where(t => t.Status == TicketStatus.Pending).ToList();
                    if (p.Count > 0) return p;
                    var left = until - DateTime.UtcNow;
                    if (left <= TimeSpan.Zero) return p;
                    Monitor.Wait(_lock, left < TimeSpan.FromSeconds(1) ? left : TimeSpan.FromSeconds(1));
                }
            }
        }

        /// <summary>The newest QA history events (all kinds, or one kind such as "signal_closed").</summary>
        public List<Dictionary<string, object>> HistoryEvents(int limit, string kind)
        {
            lock (_lock) return History == null ? new List<Dictionary<string, object>>() : History.Recent(limit, kind);
        }

        public List<Dictionary<string, object>> Journal(int limit)
        {
            lock (_lock) return _journal.Skip(Math.Max(0, _journal.Count - Math.Max(1, limit))).ToList();
        }

        private void ExpireLocked(DateTime nowUtc)
        {
            foreach (var t in _tickets)
                if (t.Status == TicketStatus.Pending && (nowUtc - t.CreatedUtc).TotalSeconds >= ApprovalTimeoutSeconds)
                {
                    t.Status = TicketStatus.Expired; t.Reason = "no decision within " + ApprovalTimeoutSeconds + " s"; t.DecidedUtc = nowUtc;
                    Log("expired", t.ToJson(), nowUtc);
                    if (History != null) History.OnDecision(t, nowUtc);
                }
        }

        private void Log(string kind, Dictionary<string, object> data, DateTime nowUtc)
        {
            var e = new Dictionary<string, object> { { "time_utc", nowUtc }, { "event", kind }, { "data", data } };
            _journal.Add(e);
            if (_journal.Count > MaxKept) _journal.RemoveAt(0);
            if (!string.IsNullOrEmpty(JournalPath))
            {
                try { File.AppendAllText(JournalPath, Json.Write(e) + "\n"); } catch (Exception) { /* journal is best effort */ }
            }
        }

        // ------------------------------------------------------------------ Laya's plan for the session (pre-market map)
        public bool SetPlan(Dictionary<string, object> plan, DateTime nowUtc, out string error)
        {
            if (plan == null || !plan.ContainsKey("session") || !(plan["session"] is string)) { error = "plan needs a \"session\" (yyyy-MM-dd)"; return false; }
            lock (_lock)
            {
                plan["saved_utc"] = nowUtc;
                _plan = plan;
                Log("plan", plan, nowUtc);
            }
            error = null;
            return true;
        }

        public Dictionary<string, object> Plan { get { lock (_lock) return _plan; } }

        // ------------------------------------------------------------------ after a restart
        /// <summary>
        /// The engine was restarted (update, crash): Laya's reads, her plan and the set-ups of the day come back from the journal
        /// onto the candles rebuilt from history, matched by candle time. Nothing is decided, traded or journaled again: a
        /// set-up still waiting when the engine stopped is shown as expired. sinceUtc: the start of the trading day.
        /// Returns what came back, "" when there was nothing.
        /// </summary>
        public string RestoreFromJournal(DateTime sinceUtc)
        {
            var events = new List<Dictionary<string, object>>();
            foreach (var line in TailLines(JournalPath, 16 * 1024 * 1024))
                try { var e = Json.Parse(line) as Dictionary<string, object>; if (e != null && e.ContainsKey("event") && e.ContainsKey("data")) events.Add(e); }
                catch (FormatException) { /* a line cut by a crash */ }
            if (events.Count == 0) return "";
            lock (_lock)
            {
                var byTime = new Dictionary<string, CandleCard>();
                foreach (var c in _cards) byTime[c.Time.ToString("yyyy-MM-ddTHH:mm:ss", System.Globalization.CultureInfo.InvariantCulture)] = c;
                var tickets = new Dictionary<string, SetupTicket>(); var order = new List<SetupTicket>();
                int reads = 0;
                foreach (var e in events)
                {
                    var d = e["data"] as Dictionary<string, object>; if (d == null) continue;
                    string kind = e["event"] as string;
                    if (kind == "candle_review")
                    {
                        CandleCard c;
                        if (!d.ContainsKey("bar_time") || !(d["bar_time"] is string) || !byTime.TryGetValue((string)d["bar_time"], out c)) continue;
                        Dictionary<string, object> have; bool hadFull = _reviews.TryGetValue(c.Seq, out have) && !IsTrue(have, "provisional");
                        if (IsTrue(d, "provisional")) continue;                 // a verdict whose full read never came is not a read
                        if (!hadFull) reads++;
                        d["seq"] = c.Seq; _reviews[c.Seq] = d;
                        if (History != null) History.AlreadyReviewed(c.Seq);
                    }
                    else if (kind == "plan") { if (d.ContainsKey("session") && d["session"] is string && After(d, "saved_utc", sinceUtc)) _plan = d; }
                    else if (kind == "setup" || kind == "decision" || kind == "expired" || kind == "outcome")
                    {
                        if (!d.ContainsKey("id") || !(d["id"] is string) || !After(d, "created_utc", sinceUtc)) continue;
                        SetupTicket t;
                        if (!tickets.TryGetValue((string)d["id"], out t)) { t = new SetupTicket { Id = (string)d["id"] }; tickets[t.Id] = t; order.Add(t); }
                        TicketStatus st;
                        t.Status = Enum.TryParse(d.ContainsKey("status") ? d["status"] as string : "", true, out st) ? st : TicketStatus.Expired;
                        if (t.Status == TicketStatus.Pending) { d["status"] = "expired"; d["reason"] = "the engine restarted before a decision"; }
                        t.Restored = d;
                    }
                }
                _seq += order.Count;                                            // ids stay unique even within the same second
                foreach (var t in order)
                {
                    if (t.Status == TicketStatus.Pending) { t.Status = TicketStatus.Expired; t.Reason = "the engine restarted before a decision"; }
                    if (_tickets.Any(x => x.Id == t.Id)) continue;
                    _tickets.Add(t);
                    var s = t.Restored.ContainsKey("setup") ? t.Restored["setup"] as Dictionary<string, object> : null;
                    if (s == null) continue;                                    // its candle names it again (the chart shows the decision there)
                    foreach (var x in _cards.SelectMany(c => c.Signals ?? new List<SetupEvaluation>()))
                        if (string.IsNullOrEmpty(x.TicketId) && x.Side.ToString() == s["side"] as string && x.Tag == s["tag"] as string
                            && Equals(s["entry"], x.Entry) && Equals(s["stop"], x.Stop) && Equals(s["target"], x.Target)) { x.TicketId = t.Id; break; }
                }
                var said = new List<string>();
                if (reads > 0) said.Add(reads + " of Laya's reads"); if (order.Count > 0) said.Add(order.Count + " set-up(s)"); if (_plan != null) said.Add("the plan for " + _plan["session"]);
                return string.Join(", ", said);
            }
        }

        /// <summary>The whole lines in the last maxBytes of a text file.</summary>
        public static List<string> TailLines(string path, long maxBytes)
        {
            var lines = new List<string>();
            if (string.IsNullOrEmpty(path) || !File.Exists(path)) return lines;
            try
            {
                using (var f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                {
                    bool cut = f.Length > maxBytes; if (cut) f.Seek(-maxBytes, SeekOrigin.End);
                    using (var r = new StreamReader(f, System.Text.Encoding.UTF8))
                    {
                        string line; if (cut) r.ReadLine();                      // the first one is not whole
                        while ((line = r.ReadLine()) != null) if (line.Length > 0) lines.Add(line);
                    }
                }
            }
            catch (IOException) { }
            return lines;
        }

        private static bool After(Dictionary<string, object> d, string key, DateTime sinceUtc)
        {
            object v; DateTime t;
            return d.TryGetValue(key, out v) && v is string && DateTime.TryParse((string)v, System.Globalization.CultureInfo.InvariantCulture,
                System.Globalization.DateTimeStyles.AdjustToUniversal | System.Globalization.DateTimeStyles.AssumeUniversal, out t) && t >= sinceUtc;
        }

        // ------------------------------------------------------------------ candles (Laya's candle-by-candle review)
        public void PublishCandle(CandleCard c) { PublishCandle(c, true); }

        /// <summary>record = false: a candle rebuilt from history at start (on the tape and the chart only; the signal
        /// history recorded it when it closed, or it predates this run).</summary>
        public void PublishCandle(CandleCard c, bool record)
        {
            lock (_lock)
            {
                int i = _cards.FindIndex(x => x.Seq == c.Seq);
                // the moment the candle closed for Laya: kept when the same candle is published again
                if (c.PublishedUtc == default(DateTime))
                    c.PublishedUtc = i >= 0 && _cards[i].PublishedUtc != default(DateTime) ? _cards[i].PublishedUtc : DateTime.UtcNow;
                if (i >= 0) _cards[i] = c; else _cards.Add(c);
                while (_cards.Count > MaxCandles) _cards.RemoveAt(0);
                ExpireLocked(DateTime.UtcNow);
                if (record && History != null) History.OnCandle(c, DateTime.UtcNow);
                Monitor.PulseAll(_lock);
            }
        }

        public int LastCandleSeq { get { lock (_lock) return _cards.Count == 0 ? -1 : _cards[_cards.Count - 1].Seq; } }

        /// <summary>Candles with seq greater than `after`, oldest first, at most the last `limit`.</summary>
        public List<CandleCard> Candles(int after, int limit)
        {
            lock (_lock)
            {
                var q = _cards.Where(c => c.Seq > after).ToList();
                return q.Skip(Math.Max(0, q.Count - Math.Max(1, limit))).ToList();
            }
        }

        public List<CandleCard> WaitForCandles(int after, TimeSpan timeout)
        {
            var until = DateTime.UtcNow + timeout;
            lock (_lock)
            {
                while (true)
                {
                    var q = _cards.Where(c => c.Seq > after).ToList();
                    if (q.Count > 0) return q;
                    var left = until - DateTime.UtcNow;
                    if (left <= TimeSpan.Zero) return q;
                    Monitor.Wait(_lock, left < TimeSpan.FromSeconds(1) ? left : TimeSpan.FromSeconds(1));
                }
            }
        }

        /// <summary>Laya's read of one candle. Needs at least a "read" text; anything else she sends is kept as is.
        /// A review with "provisional": true is her verdict while she is still writing the read; the full review replaces
        /// it (and keeps the verdict's timing as verdict_latency_s), never the other way round.
        /// latency_s = seconds from the candle's close on the bridge to this review.</summary>
        public bool ReviewCandle(int seq, Dictionary<string, object> review, DateTime nowUtc, out string error)
        {
            lock (_lock)
            {
                var card = _cards.FirstOrDefault(c => c.Seq == seq);
                if (card == null) { error = "unknown candle seq " + seq; return false; }
                if (review == null || !(review.ContainsKey("read") && review["read"] is string && ((string)review["read"]).Trim().Length > 0))
                { error = "review needs a non-empty \"read\""; return false; }
                bool provisional = IsTrue(review, "provisional");
                Dictionary<string, object> prev;
                bool hadPrev = _reviews.TryGetValue(seq, out prev);
                if (provisional && hadPrev && !IsTrue(prev, "provisional")) { error = null; return true; }   // the full read is already in
                review["seq"] = seq;
                review["bar_time"] = card.Time.ToString("yyyy-MM-ddTHH:mm:ss", System.Globalization.CultureInfo.InvariantCulture);   // for the scorecard
                review["close"] = card.Close;
                review["reviewed_utc"] = nowUtc;
                if (card.PublishedUtc != default(DateTime))
                {
                    double secs = (nowUtc - card.PublishedUtc).TotalSeconds;
                    if (secs >= 0 && secs < 86400) review["latency_s"] = Math.Round(secs, 1);
                }
                if (!provisional && hadPrev && IsTrue(prev, "provisional") && prev.ContainsKey("latency_s"))
                    review["verdict_latency_s"] = prev["latency_s"];
                _reviews[seq] = review;
                foreach (var old in _reviews.Keys.Where(x => !_cards.Any(c => c.Seq == x)).ToList()) _reviews.Remove(old);
                Log("candle_review", review, nowUtc);
                if (History != null && !provisional)
                    History.OnReview(card, review, _tickets.Where(x => x.Setup != null && x.Setup.ConfirmGlobalIndex == seq).ToList(), nowUtc);
                Monitor.PulseAll(_lock);
                error = null;
                return true;
            }
        }

        static bool IsTrue(Dictionary<string, object> d, string key)
        {
            object v;
            return d != null && d.TryGetValue(key, out v) && v is bool && (bool)v;
        }

        public Dictionary<string, object> ReviewOf(int seq)
        {
            lock (_lock) { Dictionary<string, object> r; return _reviews.TryGetValue(seq, out r) ? r : null; }
        }

        /// <summary>Most recent reviews, newest last.</summary>
        public List<Dictionary<string, object>> Reviews(int limit)
        {
            lock (_lock) return _reviews.OrderBy(kv => kv.Key).Select(kv => kv.Value).Skip(Math.Max(0, _reviews.Count - Math.Max(1, limit))).ToList();
        }

        public Dictionary<string, object> CandleJson(CandleCard c)
        {
            var d = c.ToJson();
            var r = ReviewOf(c.Seq);
            if (r != null) d["laya_review"] = r;
            return d;
        }

        // ------------------------------------------------------------------ JSON views used by the bridge
        public static Dictionary<string, object> SetupToJson(SetupEvaluation s)
        {
            return new Dictionary<string, object>
            {
                { "side", s.Side.ToString() }, { "model", s.Model }, { "tag", s.Tag },
                { "zone", s.Zone == null ? null : new Dictionary<string, object> { { "kind", s.Zone.Kind.ToString() }, { "price", s.Zone.Price }, { "label", s.Zone.Label } } },
                { "entry", s.Entry }, { "stop", s.Stop }, { "target", s.Target }, { "rr", decimal.Round(s.Rr, 2) },
                { "all_required_met", s.AllRequiredMet },
                { "confluence_met", s.ConfluenceMet }, { "confluence_total", s.ConfluenceCount },
                { "checks", s.Checks.Select(c => (object)new Dictionary<string, object>
                    {
                        { "name", c.Name }, { "state", c.State.ToString() }, { "required", c.Required },
                        { "source", c.Source.ToString() }, { "detail", c.Detail }
                    }).ToList() },
                { "checklist_text", s.ToChecklist() }
            };
        }

        /// <summary>One model on the monitor: what it traded or watched, the rules met of those it needs, and what is missing.</summary>
        private static object ModelToJson(ModelStatus m)
        {
            var d = new Dictionary<string, object> { { "model", m.Model }, { "on", m.On }, { "met_today", m.MetToday } };
            if (m.MetToday > 0) { d["last_met"] = m.LastMet; d["last_side"] = m.LastSide.ToString(); }
            var e = m.Best;
            if (e != null)
            {
                d["side"] = e.Side.ToString();
                if (e.Zone != null) { d["level"] = e.Zone.Price; d["level_name"] = e.Zone.Label; }
                d["rules_met"] = e.RequiredMetCount; d["rules"] = e.RequiredCount;
                var missing = e.Checks.Where(c => c.Required && c.State != CheckState.Met).Select(c => (object)c.Name).ToList();
                if (missing.Count > 0) d["missing"] = missing;
            }
            d["about"] = m.Description;
            return d;
        }

        /// <summary>Snapshot of what the engine sees, for Laya's context (bias, levels, VWAP, IB, history statistics).</summary>
        public static string StateToJson(EngineState st, string instrument, DateTime? lastBarExchangeTime, BacktestStats history, int openTrades)
        {
            var d = new Dictionary<string, object> { { "instrument", instrument ?? "" }, { "updated_utc", DateTime.UtcNow } };
            if (st == null) { d["ready"] = false; return Json.Write(d); }
            d["ready"] = st.Ready;
            d["in_cash_session"] = st.InRth;
            d["last_bar_exchange_time"] = lastBarExchangeTime;
            d["last_price"] = st.LastPrice;
            d["bias"] = new Dictionary<string, object>
            {
                { "final", st.Final.ToString() }, { "note", st.BiasNote }, { "last_value_shift", st.DailyShift.ToString() },
                { "narrative_5_sessions", st.Narrative.ToString() }, { "vs_3_month_value", st.Auction.ToString() }
            };
            if (st.Prior != null && st.Prior.Stats != null)
                d["prior_session"] = new Dictionary<string, object>
                {
                    { "session", st.Prior.Date.ToString("yyyy-MM-dd") },
                    { "poc", st.Prior.Stats.Poc }, { "vah", st.Prior.Stats.Vah }, { "val", st.Prior.Stats.Val },
                    { "high", st.Prior.High }, { "low", st.Prior.Low }, { "close", st.Prior.Close }
                };
            d["location_vs_prior_value"] = st.Location.ToString();
            if (st.Composition != null) d["composition_3_month"] = new Dictionary<string, object> { { "poc", st.Composition.Poc }, { "vah", st.Composition.Vah }, { "val", st.Composition.Val } };
            if (st.Vwap > 0) d["session_vwap"] = decimal.Round(st.Vwap, 2);
            if (st.Ib != null && st.Ib.Started) d["initial_balance"] = new Dictionary<string, object> { { "high", st.Ib.High }, { "low", st.Ib.Low }, { "complete", st.Ib.Complete }, { "breakout", st.Ib.Breakout.ToString() } };
            if (st.Gap != null) d["gap"] = new Dictionary<string, object> { { "size", st.Gap.Gap }, { "filled", st.Gap.Filled } };
            d["zones"] = st.Zones.Select(z => (object)new Dictionary<string, object> { { "kind", z.Kind.ToString() }, { "price", z.Price }, { "trade_side", z.Candidate.ToString() }, { "label", z.Label } }).ToList();
            d["signals_this_session"] = st.SignalsThisSession;
            if (st.Map != null) d["market_map"] = st.Map.ToJson();
            if (st.Best != null) d["nearest_zone_checklist"] = SetupToJson(st.Best);
            if (st.Models.Count > 0) d["models"] = new Dictionary<string, object> { { "session", st.ModelsSession.ToString("yyyy-MM-dd") }, { "as_of", st.ModelsAsOf }, { "list", st.Models.Select(ModelToJson).ToList() } };
            if (history != null)
                d["history_on_chart"] = new Dictionary<string, object>
                {
                    { "trades", history.Trades }, { "win_rate", decimal.Round(history.WinRate, 3) }, { "total_r", decimal.Round(history.TotalR, 2) },
                    { "expectancy_r", decimal.Round(history.ExpectancyR, 3) }, { "max_drawdown_r", decimal.Round(history.MaxDrawdownR, 2) }, { "open_trades", openTrades }
                };
            return Json.Write(d);
        }
    }
}
