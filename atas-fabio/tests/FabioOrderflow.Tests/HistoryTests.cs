using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using FabioOrderflow.Core;

namespace FabioOrderflow.Tests
{
    /// <summary>The QA signal history: candidates, signals, Laya's reads, audits and outcomes, written by the bridge.</summary>
    internal static class HistoryTests
    {
        static Check C(string name, bool met, bool required = true) { return new Check { Name = name, State = met ? CheckState.Met : CheckState.NotMet, Required = required, Source = Provenance.Principle }; }

        static SetupEvaluation Ev(Side side, ZoneKind kind, decimal zone, bool atZone, bool absorbed, bool won, bool big = false)
        {
            var ev = new SetupEvaluation { Model = "ZoneReaction", Side = side, Zone = new Zone { Kind = kind, Price = zone, Candidate = side, Label = kind + " " + zone } };
            ev.Checks.Add(C("Bias supports " + side, true));
            ev.Checks.Add(C("Price at zone " + kind, atZone));
            ev.Checks.Add(C("Approach not effortless (reactor)", true));
            ev.Checks.Add(C("Losing side absorbed (effort, no result)", absorbed));
            ev.Checks.Add(C("Winning side enters in the body and closes its way", won));
            ev.Checks.Add(C("Big trades with the winner", big, false));
            ev.Checks.Add(C("Stop beyond zone, R:R acceptable", true));
            return ev;
        }

        static CandleCard Card(int seq, decimal o, decimal h, decimal l, decimal c, DateTime session, params SetupEvaluation[] considered)
        {
            return new CandleCard
            {
                Seq = seq, Time = session.AddHours(10).AddMinutes(5 * seq), Session = session, Open = o, High = h, Low = l, Close = c,
                Volume = 1000, Delta = 100, HasFlow = true, Bias = "Bullish", PriorPoc = 102, PriorVah = 110, PriorVal = 100, DevPoc = 101, Vwap = 101,
                Ladder = new[] { new PriceLevelVol(l, 10, 5), new PriceLevelVol(c, 5, 30) },
                NearestZone = "Prior VAL", NearestZonePrice = 100, NearestZoneSide = "Long", NearestZoneTicks = 2,
                Considered = considered.ToList(), Gate = ""
            };
        }

        public static void Run()
        {
            T.Section("Signal history (QA log)");
            string dir = Path.Combine(Path.GetTempPath(), "fabio-history-test-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            var p = new FabioParams();
            var bridge = new LayaBridge { History = new SignalHistory(dir, "NQ", p) };
            var day = new DateTime(2026, 12, 8);
            var now = DateTime.UtcNow;   // the bridge expires tickets on the real clock when a candle is published

            // candle 10: long at VAL in play, absorbed, no winner yet; short at VAH and long at 106 in play too
            var a1 = Ev(Side.Long, ZoneKind.Val, 100, true, true, false);
            bridge.PublishCandle(Card(10, 101, 101.5m, 100.25m, 100.75m, day, a1));
            // candle 11: the winner enters -> every rule met -> the engine fires (set-up published before the card)
            var a2 = Ev(Side.Long, ZoneKind.Val, 100, true, true, true, true);
            a2.Entry = 101; a2.Stop = 99.5m; a2.Target = 104; a2.Rr = 2; a2.ConfirmGlobalIndex = 11;
            var tk = bridge.Publish(a2, "NQ", now, true);
            var c11 = Card(11, 100.5m, 101.25m, 100.25m, 101, day, a2, Ev(Side.Short, ZoneKind.Vah, 110, true, false, false), Ev(Side.Long, ZoneKind.Poc, 106, true, false, false));
            c11.Checklist = a2; c11.Gate = "signal"; c11.EngineSignal = true;
            bridge.PublishCandle(c11);
            string err;
            bridge.Decide(tk.Id, true, "absorption at VAL, buyers won the body", now.AddSeconds(3), out err);
            bridge.ReviewCandle(11, new Dictionary<string, object>
            {
                { "read", "Sellers absorbed at VAL, buyers won." }, { "action", "alert_long" }, { "phase", "setup_long" }, { "model", "value-area fade" }, { "confidence", 70 },
                { "pillars", new Dictionary<string, object> { { "bias", "ok" }, { "location", "ok" }, { "approach", "ok" }, { "battle", "ok" } } },
                { "tools", new List<object> { "delta", "footprint", "big_trades" } }, { "entry", 101m }, { "stop", 99.5m }, { "target", 104m }
            }, now.AddSeconds(4), out err);
            // candle 12: drifts up; candle 13: target. The VAH short leaves its zone, the long at 106 breaks.
            // a switched-off model meets every rule on candle 12 (model_watch): followed as a watch signal, never traded
            Func<SetupEvaluation> mom = () =>
            {
                var w = Ev(Side.Long, ZoneKind.TrendPullback, 101, true, true, true); w.Model = "MomentumTrend";
                w.Entry = 101.75m; w.Stop = 100.75m; w.Target = 102.75m; return w;
            };
            var c12 = Card(12, 101, 102, 100.5m, 101.75m, day); c12.Watch = new List<SetupEvaluation> { mom() };
            bridge.PublishCandle(c12);
            var c13 = Card(13, 101.75m, 104.5m, 101.5m, 104, day); c13.Watch = new List<SetupEvaluation> { mom() };
            bridge.PublishCandle(c13);
            // candle 14: a complete short set-up blocked by the discipline rules; Laya alerts short against the bias, no stop
            var d1 = Ev(Side.Short, ZoneKind.Vah, 105, true, true, true);
            var c14 = Card(14, 104, 105.25m, 103.75m, 104, day, d1);
            c14.Checklist = d1; c14.Gate = "blocked: 3 set-ups already this session (MaxSignalsPerSession 3)"; c14.NearestZoneTicks = 30;
            bridge.PublishCandle(c14);
            bridge.ReviewCandle(14, new Dictionary<string, object> { { "read", "short" }, { "action", "alert_short" }, { "phase", "battle_at_zone" } }, now.AddMinutes(20), out err);
            bridge.ReviewCandle(14, new Dictionary<string, object> { { "read", "again" }, { "action", "wait" }, { "phase", "away_from_zones" } }, now.AddMinutes(21), out err);
            // next session: the open short alert ends at the session end
            bridge.PublishCandle(Card(15, 104, 104.5m, 103.5m, 104.25m, day.AddDays(1)));

            var files = Directory.GetFiles(dir, "history-NQ-*.jsonl").OrderBy(x => x).ToArray();
            T.Eq(2, files.Length, "one history file per session");
            var ev = files.SelectMany(File.ReadAllLines).Select(l => (Dictionary<string, object>)Json.Parse(l)).ToList();
            Func<string, List<Dictionary<string, object>>> kind = k => ev.Where(e => (string)e["kind"] == k).ToList();
            Func<Dictionary<string, object>, string, string> s = (e, k) => e.ContainsKey(k) && e[k] != null ? e[k].ToString() : "";

            T.Eq(6, kind("candle").Count, "every candle recorded once");
            T.Expect(kind("candle").All(e => e.ContainsKey("tools") && e.ContainsKey("tools_missing") && e.ContainsKey("bar_time")), "candles carry the tools and what is missing");
            T.Expect(((List<object>)kind("candle")[0]["tools_missing"]).Contains("book"), "a candle without the order book says so");
            T.Expect(kind("candidate_opened").Any(e => s(e, "key").StartsWith("ZoneReaction|Long|Val|100")), "the VAL long is a candidate as soon as it is in play");
            T.Expect(kind("candidate_closed").Any(e => s(e, "reason") == "became_signal"), "the VAL long ends as a signal");
            T.Expect(kind("candidate_closed").Any(e => s(e, "reason") == "left_zone" && s(e, "side") == "Short"), "the VAH short ends: price left the zone without a set-up");
            T.Expect(kind("candidate_closed").Any(e => s(e, "reason") == "zone_broke" && s(e, "side") == "Long"), "the long at 106 ends: the zone broke");
            var notMet = kind("candidate_closed").First(e => s(e, "reason") == "left_zone");
            T.Expect(((List<object>)notMet["failed_categories"]).Contains("battle"), "the reason is counted under Fabio's pillar (battle)");
            T.Eq(1, kind("signal_created").Count, "the engine signal is recorded with its checklist");
            T.Expect(kind("signal_decision").Any(e => s(e, "status") == "approved" && s(e, "seconds") == "3"), "Laya's approval with the seconds it took");
            T.Expect(kind("signal_closed").Any(e => s(e, "outcome") == "target" && s(e, "r") == "2" && s(e, "decision") == "approved"), "the signal reaches its target: +2 R, approved");
            T.Expect(kind("signal_progress").Count >= 1, "the open signal is followed candle by candle");
            T.Expect(kind("laya_alert_opened").Count == 2, "both of her alerts are recorded");
            T.Expect(kind("laya_alert_closed").Any(e => s(e, "outcome") == "target"), "her long alert is played out to its target");
            T.Expect(kind("laya_alert_closed").Any(e => s(e, "outcome") == "session_end"), "her short alert without a bracket ends at the session end");
            T.Expect(kind("signal_blocked").Any(e => s(e, "reason").StartsWith("blocked: 3 set-ups")), "a complete set-up held back by the discipline rule is recorded");
            T.Expect(kind("candidate_closed").Any(e => s(e, "reason") == "blocked"), "and its candidate ends as blocked");
            T.Expect(!kind("audit").Any(e => s(e, "seq") == "11" && s(e, "severity") == "violation"), "a clean alert has no violations");
            var rules = kind("audit").Where(e => s(e, "seq") == "14").Select(e => s(e, "rule")).ToList();
            T.Expect(rules.Contains("alert_against_bias"), "audit: alert short against the bullish bias");
            T.Expect(rules.Contains("alert_away_from_zone"), "audit: alert 30 ticks from the zone");
            T.Expect(rules.Contains("alert_without_stop_target"), "audit: alert without a stop and target");
            T.Expect(rules.Contains("alert_phase_mismatch"), "audit: alert in the battle phase");
            T.Expect(rules.Contains("alert_without_order_flow_evidence"), "audit: alert without order-flow evidence");
            T.Eq(2, kind("laya_review").Count, "one full review per candle (a second review of the same candle is not counted twice)");
            T.Expect(bridge.HistoryEvents(5, "signal_closed").Count == 1, "the bridge serves the history (/history)");
            T.Expect(bridge.HistoryEvents(50, "signal_closed,laya_alert_closed").Count == 3, "and several kinds at once");
            T.Expect(kind("shadow_signal_created").Count == 1 && s(kind("shadow_signal_created")[0], "model") == "MomentumTrend", "a switched-off model with every rule met becomes a watch signal");
            T.Expect(kind("shadow_closed").Any(e => s(e, "outcome") == "target" && s(e, "r") == "1" && s(e, "model") == "MomentumTrend TRENDPULLBACK"), "and is played out: target, +1 R (its live track record)");
            T.Expect(kind("shadow_skipped").Any(e => s(e, "reason").Contains("MinBarsBetweenSignals")), "the same discipline rules as a live model (spacing)");

            // the pillars of Fabio's model, used to count why set-ups fail
            T.Eq("bias", SignalHistory.Category("Bias supports Long"), "pillar: bias");
            T.Eq("location", SignalHistory.Category("Price at zone VAL"), "pillar: location");
            T.Eq("approach", SignalHistory.Category("Approach not effortless (reactor)"), "pillar: approach");
            T.Eq("battle", SignalHistory.Category("Losing side absorbed (effort, no result)"), "pillar: battle");
            T.Eq("risk", SignalHistory.Category("Stop beyond zone, R:R acceptable"), "pillar: risk");
            try { Directory.Delete(dir, true); } catch (Exception) { }
        }
    }
}
