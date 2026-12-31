using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using FabioOrderflow.Core;

namespace FabioOrderflow.Tests
{
    /// <summary>The engine restarts in the middle of the day (update, crash): Laya's reads, her plan and the set-ups come back from the
    /// journal onto the right candles, whatever numbers those have now, and nothing is decided or recorded a second time.</summary>
    internal static class RestartTests
    {
        static readonly DateTime Day = new DateTime(2026, 12, 8);

        static CandleCard Card(int seq, int minute)
        {
            return new CandleCard
            {
                Seq = seq, Time = Day.AddHours(10).AddMinutes(minute), Session = Day, Open = 100, High = 102, Low = 99, Close = 101, Volume = 1000, Delta = 50, HasFlow = true,
                Ladder = new[] { new PriceLevelVol(99, 10, 5), new PriceLevelVol(101, 5, 30) }, Considered = new List<SetupEvaluation>(), Gate = ""
            };
        }

        static SetupEvaluation Setup(decimal entry)
        {
            return new SetupEvaluation { Side = Side.Long, Model = "ZoneReaction", Entry = entry, Stop = entry - 2, Target = entry + 4, Zone = new Zone { Kind = ZoneKind.Val, Price = 99, Label = "Prior VAL" }, Checks = new List<Check>() };
        }

        static Dictionary<string, object> Read(string text, string action = "wait") { return new Dictionary<string, object> { { "read", text }, { "phase", "battle_at_zone" }, { "action", action }, { "by", "laya" } }; }

        static string ReadOf(LayaBridge b, int seq) { var r = b.ReviewOf(seq); return r == null ? null : (string)r["read"]; }

        public static void Run()
        {
            T.Section("Restart in the middle of the day");
            string dir = Path.Combine(Path.GetTempPath(), "fabio-restart-" + Guid.NewGuid().ToString("N").Substring(0, 8)), journal = Path.Combine(dir, "journal-NQ.jsonl"), err;
            Directory.CreateDirectory(dir);
            var p = new FabioParams(); var now = DateTime.UtcNow;
            Func<LayaBridge> start = () => new LayaBridge { JournalPath = journal, History = new SignalHistory(Path.Combine(dir, "history"), "NQ", p) };

            var a = start();
            for (int i = 0; i < 4; i++) a.PublishCandle(Card(10 + i, 5 * i));
            var fired = Setup(101); var t1 = a.Publish(fired, "NQ", now, true);
            a.Decide(t1.Id, true, "absorbed at VAL, buyers won", now, out err);
            a.ReviewCandle(10, Read("first read"), now, out err);
            var quick = Read("Laya is writing her read..."); quick["provisional"] = true;
            a.ReviewCandle(11, quick, now, out err); a.ReviewCandle(11, Read("second read", "alert_long"), now, out err);
            var cut = Read("Laya is writing her read..."); cut["provisional"] = true;
            a.ReviewCandle(12, cut, now, out err);                                            // the engine stops before the full read of this one
            a.SetPlan(new Dictionary<string, object> { { "session", "2026-12-08" }, { "bias", "Bullish" } }, now, out err);
            var t2 = a.Publish(Setup(103), "NQ", now, true);                                    // still waiting for Laya when the engine stops
            File.AppendAllText(journal, "{\"time_utc\":\"2026-12-08T15:");                      // killed in the middle of a line
            File.AppendAllText(journal, "\n");
            long size = new FileInfo(journal).Length;

            // the same candles from the history, numbered from another start; the one Laya's set-up fired on names no ticket
            var b = start();
            for (int i = 0; i < 4; i++) { var c = Card(510 + i, 5 * i); c.FromHistory = true; if (i == 1) c.Signals = new List<SetupEvaluation> { Setup(103.5m), Setup(101) }; b.PublishCandle(c, false); }
            string said = b.RestoreFromJournal(now.AddHours(-1));
            T.Expect(ReadOf(b, 510) == "first read" && ReadOf(b, 511) == "second read" && (string)b.ReviewOf(511)["action"] == "alert_long" && Convert.ToInt32(b.ReviewOf(511)["seq"]) == 511,
                     "Laya's reads are back on their candles by time, though every number moved (" + said + ")");
            T.Expect(b.ReviewOf(512) == null && b.ReviewOf(513) == null, "a verdict whose read never came is not shown as a read; a candle she had not read stays open");
            T.Expect(b.Plan != null && (string)b.Plan["bias"] == "Bullish", "her plan for the day is back: no second plan is made");
            var tk = b.Tickets("all", now);
            T.Expect(tk.Count == 2 && tk.Any(x => x.Id == t1.Id && x.Status == TicketStatus.Approved && (string)x.ToJson()["reason"] == "absorbed at VAL, buyers won")
                     && tk.Any(x => x.Id == t2.Id && x.Status == TicketStatus.Expired && (string)x.ToJson()["status"] == "expired"), "the set-ups are back with her decision; the one still waiting is expired, not pending");
            T.Expect(b.Tickets("pending", now).Count == 0 && !b.Decide(t2.Id, true, "late", now, out err), "  nothing can be approved again after the restart");
            var card = b.CandleJson(b.Candles(-1, 300)[1]);
            var names = ((List<object>)card["engine_setups"]).Select(x => (string)((Dictionary<string, object>)x)["ticket"]).ToList();
            T.Expect(names[0] == "" && names[1] == t1.Id, "the candle that fired names its ticket again, so the chart shows her decision there");
            T.Expect(new FileInfo(journal).Length == size, "nothing is written to the journal a second time");
            T.Expect(a.Run != b.Run, "a new run id tells the dashboard and Laya's runner that the numbers may have changed");

            int had = b.History.LoadSession(Day), w0 = b.History.Written;
            b.ReviewCandle(511, Read("read again after the restart"), now, out err);
            T.Expect(had > 0 && b.HistoryEvents(500, "laya_review").Count == 2 && b.History.Written == w0, "the signal history of the day is back (" + had + " events); a candle read twice is recorded once");
            b.PublishCandle(Card(514, 20)); b.ReviewCandle(514, Read("next read"), now, out err);
            T.Expect(b.HistoryEvents(500, "laya_review").Count == 3, "  and it carries on with the next candle");
            var ids = b.Publish(Setup(104), "NQ", now, true);
            T.Expect(b.Tickets("pending", now).Count == 1 && b.Tickets("all", now).Select(x => x.Id).Distinct().Count() == 3, "  new set-ups wait for Laya as before");

            var c2 = start();
            for (int i = 0; i < 4; i++) c2.PublishCandle(Card(10 + i, 5 * i), false);
            c2.RestoreFromJournal(now.AddHours(1));
            T.Expect(c2.Tickets("all", now).Count == 0 && c2.Plan == null && ReadOf(c2, 10) == "first read", "the next day starts without yesterday's set-ups and plan; yesterday's candles keep her reads");
            T.Expect(new LayaBridge { JournalPath = Path.Combine(dir, "none.jsonl") }.RestoreFromJournal(now) == "" && new LayaBridge().RestoreFromJournal(now) == "", "no journal yet: nothing to bring back");

            string run = b.Run; b.NewRun(); string run2 = b.Run; b.NewRun();
            T.Expect(run != run2 && run2 != b.Run, "a contract roll gives a new run id too: every price on the chart moved");
            try { Directory.Delete(dir, true); } catch (IOException) { }
        }
    }
}
