using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using FabioOrderflow.Core;

namespace FabioOrderflow.Tests
{
    /// <summary>
    /// fabio-live's start across a contract roll: the history file and the live cache put on one contract's prices,
    /// history filling the days the cache does not hold, and the front month when the cached one has expired.
    /// </summary>
    internal static class LiveHistoryTests
    {
        static readonly TimeSpan RthS = new TimeSpan(9, 30, 0), RthE = new TimeSpan(16, 0, 0);

        static string Bar(DateTime t, string sym, decimal close, int minutes = 5)
        {
            var b = new Bar { Time = t, Open = close, High = close + 1, Low = close - 1, Close = close, Volume = 100, Delta = 10, BigBuys = 0, BigSells = 0 };
            var lv = new[] { new PriceLevelVol(close - 1, 20, 20), new PriceLevelVol(close, 20, 20), new PriceLevelVol(close + 1, 10, 10) };
            return BarFile.Line(new BarRecord { Bar = b, Levels = lv, Symbol = sym }, 0.25m);
        }

        static string Roll(DateTime td, string o, string n, decimal off) { return BarFile.RollLine(new RollEvent { TradingDate = td, OldSymbol = o, NewSymbol = n, Offset = off, Method = "same-day-last-prices" }); }

        static string File_(string dir, string name, int minutes, IEnumerable<string> lines)
        {
            string p = Path.Combine(dir, name);
            File.WriteAllText(p, BarFile.HeaderText(new BarFileHeader { Instrument = "NQ", TickSize = 0.25m, Minutes = minutes, TimeZone = "America/New_York", Source = "test" })
                                 + string.Join("\n", lines) + "\n");
            return p;
        }

        static string LastSymbol(string path)
        {
            string sym = null;
            using (var r = BarFile.OpenText(path))
                foreach (var o in BarFile.ReadAll(r, h => { }))
                {
                    var rec = o as BarRecord; if (rec != null && !string.IsNullOrEmpty(rec.Symbol)) sym = rec.Symbol;
                    var roll = o as RollEvent; if (roll != null) sym = roll.NewSymbol;
                }
            return sym;
        }

        static BarSeries Load(string p) { return BarFile.Load(p, false, RthS, RthE); }

        /// <summary>The live cache after a crash or a power cut: every whole candle is kept and the next one is written on its own line.</summary>
        static void DamagedCache(string dir, DateTime t)
        {
            var lines = Enumerable.Range(0, 6).Select(i => Bar(t.AddMinutes(5 * i), "NQZ6", 25000 + i)).ToList();
            string p = File_(dir, "damaged.bars", 5, lines), whole = File.ReadAllText(p);
            T.Expect(BarFile.Mend(p, false) == null && BarFile.Mend(p, true) == null && File.ReadAllText(p) == whole, "a whole live cache is left as it is");
            int start = whole.LastIndexOf("\nB,", StringComparison.Ordinal) + 1; string wrong = null;
            for (int cut = start + 1; cut < whole.Length; cut++)                         // stopped at any character of the last candle
            {
                File.WriteAllText(p, whole.Substring(0, cut));
                string did = BarFile.Mend(p, false);
                File.AppendAllText(p, lines[5] + "\n");                                   // the next candle
                if (did == null || File.ReadAllText(p) != whole || Load(p).Bars.Count != 6) { wrong = "cut at " + (cut - start) + ": " + did; break; }
                foreach (var f in Directory.GetFiles(dir, "damaged.bars.damaged-*")) File.Delete(f);
            }
            T.Expect(wrong == null, "cut anywhere in its last candle: the whole candles stay, the next one follows on its own line" + (wrong == null ? "" : " - " + wrong));
            var bad = new List<string>(lines); bad[2] = lines[2].Substring(0, 60) + lines[3]; bad[3] = "x@#"; File_(dir, "damaged.bars", 5, bad);
            string note = BarFile.Mend(p, true);
            T.Expect(note != null && note.StartsWith("2 damaged") && Load(p).Bars.Count == 4 && Directory.GetFiles(dir, "damaged.bars.damaged-*").Length == 1, "damaged lines in the middle are left out, the original is kept aside (" + note + ")");
            File.WriteAllText(p, "");
            T.Expect(BarFile.Mend(p, false) != null && !File.Exists(p), "an empty cache is moved aside, a new one is started");
        }

        public static void Run()
        {
            T.Section("Live start across a contract roll (history + live cache)");
            string dir = Path.Combine(Path.GetTempPath(), "fabio-merge-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            Directory.CreateDirectory(dir);
            var now = new DateTime(2026, 12, 16, 15, 0, 0, DateTimeKind.Utc);
            DateTime d1 = new DateTime(2026, 12, 7, 10, 0, 0), d2 = d1.AddDays(1), d3 = d1.AddDays(2), d4 = d1.AddDays(3), d5 = d1.AddDays(4);

            DamagedCache(dir, d1);

            // contract months and roll chains
            T.Eq(2026 * 12 + 11, HistoryMerge.ContractMonth("NQZ6", now) ?? -1, "contract month: NQZ6 = Dec 2026");
            T.Eq(2027 * 12 + 2, HistoryMerge.ContractMonth("NQH7", now) ?? -1, "contract month: NQH7 = Mar 2027 (nearest year)");
            T.Eq(2026 * 12 + 11, HistoryMerge.ContractMonth("ESZ26", now) ?? -1, "contract month: two-digit year");
            T.Expect(HistoryMerge.ContractMonth("NQ", now) == null && HistoryMerge.ContractMonth("ESZ6-ESH7", now) == null, "contract month: not a contract -> none");
            var rolls = new List<RollEvent> {
                new RollEvent { TradingDate = d4.Date, OldSymbol = "NQZ6", NewSymbol = "NQH7", Offset = 212.5m },
                new RollEvent { TradingDate = d5.Date.AddDays(90), OldSymbol = "NQH7", NewSymbol = "NQM7", Offset = 180m } };
            T.Eq(392.5m, HistoryMerge.Chain("NQZ6", "NQM7", rolls) ?? -1, "roll chain Z6 -> H7 -> M7 adds both offsets");
            T.Expect(HistoryMerge.Chain("NQH7", "NQZ6", rolls) == null && HistoryMerge.Chain("NQZ6", "NQZ6", rolls) == 0, "roll chain: none backwards; zero to itself");

            // 1. the Mac was off over the roll: the cache ends on Z6 (days 1, 2), the refreshed history has rolled to H7 on day 4
            string hist = File_(dir, "h1.bars", 5, new[] {
                Bar(d1, "NQZ6", 21000), Bar(d2, "NQZ6", 21010), Bar(d3, "NQZ6", 21020),
                Roll(d4.Date, "NQZ6", "NQH7", 212.5m), Bar(d4, "NQH7", 21242.5m), Bar(d5, "NQH7", 21252.5m) });
            string cache = File_(dir, "c1.bars", 5, new[] { Bar(d1, "NQZ6", 21000.25m), Bar(d2, "NQZ6", 21010.25m) });
            var m = HistoryMerge.Merge(Load(hist), LastSymbol(hist), Load(cache), LastSymbol(cache), 0.25m, now);
            T.Eq("NQH7", m.Seed, "cache behind the history: start on the history's contract (H7), not the cache's expired Z6");
            T.Eq(212.5m, m.CacheShift, "  the cache's candles move by the roll offset the history measured");
            T.Expect(m.Bars.Count == 5 && m.FromCache == 2 && m.FromHistory == 3, "  history fills the days the cache does not hold (day 3 and after)");
            T.Eq(21212.75m, m.Bars[0].Bar.Close, "  day 1 is the cache's candle, on H7's prices");
            T.Eq(21232.5m, m.Bars[2].Bar.Close, "  day 3 (a hole in the cache) is the history's candle, on H7's prices");
            T.Expect(m.Bars.Select(b => b.Bar.Time).SequenceEqual(new[] { d1, d2, d3, d4, d5 }), "  in time order, one candle per window");
            T.Expect(m.Note == "" && m.CacheRolls.Count == 1 && m.CacheRolls[0].From == d2.AddMinutes(5) && m.CacheRolls[0].TradingDate == d2.Date
                     && m.CacheRolls[0].NewSymbol == "NQH7", "  the roll is written to the cache from the end of its last candle (an exact time)");
            T.Eq("R,2026-12-08,NQZ6,NQH7,212.5,history:same-day-last-prices,2026-12-08T10:05:00", BarFile.RollLine(m.CacheRolls[0]), "  roll line with its switch time");
            File.AppendAllText(cache, BarFile.RollLine(m.CacheRolls[0]) + "\n");
            var again = Load(cache);
            T.Expect(LastSymbol(cache) == "NQH7" && again.Bars[0].Close == 21212.75m && again.Bars[1].Close == 21222.75m,
                     "  next start: the cache alone loads on H7's prices (no double move)");
            var m2 = HistoryMerge.Merge(Load(hist), LastSymbol(hist), again, LastSymbol(cache), 0.25m, now);
            T.Expect(m2.CacheShift == 0 && m2.HistoryShift == 0 && m2.Bars[0].Bar.Close == 21212.75m && m2.Seed == "NQH7", "  and merges without moving anything again");

            // 1b. a restart in the middle of the trading day the cache last recorded (the roll week: the refreshed history is
            //     on H7 from today, the cache's candles of this morning on Z6): this morning's candles move, and the H7
            //     candles the live feed appends after the restart, of the same trading date, do not (was: moved too)
            DateTime w1 = new DateTime(2026, 12, 11, 7, 0, 0), w2 = w1.AddMinutes(5), w3 = new DateTime(2026, 12, 11, 9, 30, 0);
            string hist5 = File_(dir, "h5.bars", 5, new[] { Bar(d3, "NQZ6", 21020), Roll(new DateTime(2026, 12, 11), "NQZ6", "NQH7", 212.5m), Bar(w1, "NQH7", 21242.5m) });
            string cache5 = File_(dir, "c5.bars", 5, new[] { Bar(w1, "NQZ6", 21030.25m), Bar(w2, "NQZ6", 21031.25m) });
            var mr = HistoryMerge.Merge(Load(hist5), LastSymbol(hist5), Load(cache5), LastSymbol(cache5), 0.25m, now);
            foreach (var r in mr.CacheRolls) File.AppendAllText(cache5, BarFile.RollLine(r) + "\n");
            File.AppendAllText(cache5, Bar(w3, "NQH7", 21250) + "\n");                       // live, after the restart
            var re = Load(cache5);
            T.Expect(re.Bars.Count == 3 && re.Bars[0].Close == 21242.75m && re.Bars[1].Close == 21243.75m && re.Bars[2].Close == 21250m && LastSymbol(cache5) == "NQH7",
                     "same-day restart in the roll week: the morning's Z6 candles move by the roll, the new H7 candles keep their prices");
            var rr = BarFile.ReadAll(new StringReader(BarFile.HeaderText(new BarFileHeader()) + "R,2026-12-11,NQZ6,NQH7,212.5,x\n"), h => { }).OfType<RollEvent>().Single();
            T.Expect(rr.From == null && rr.Method == "x", "  a roll line without a switch time reads as before (by trading date)");

            // 2. the live feed rolled (cache Z6 -> H7 on day 3) but the history was not updated (still on Z6)
            string hist2 = File_(dir, "h2.bars", 5, new[] { Bar(d1, "NQZ6", 21000), Bar(d2, "NQZ6", 21010) });
            string cache2 = File_(dir, "c2.bars", 5, new[] { Bar(d2, "NQZ6", 21010.25m), Roll(d3.Date, "NQZ6", "NQH7", 210m), Bar(d3, "NQH7", 21230) });
            var m3 = HistoryMerge.Merge(Load(hist2), LastSymbol(hist2), Load(cache2), LastSymbol(cache2), 0.25m, now);
            T.Expect(m3.Seed == "NQH7" && m3.HistoryShift == 210m && m3.Bars.Count == 3 && m3.Bars[0].Bar.Close == 21210m && m3.Bars[1].Bar.Close == 21220.25m,
                     "history behind the cache: the history moves by the cache's roll offset; start on H7");

            // 3. different contracts and no roll between them in either file: nothing is guessed, and it is said
            string hist3 = File_(dir, "h3.bars", 5, new[] { Bar(d1, "NQH7", 21200) });
            string cache3 = File_(dir, "c3.bars", 5, new[] { Bar(d2, "NQZ6", 21000) });
            var m4 = HistoryMerge.Merge(Load(hist3), LastSymbol(hist3), Load(cache3), LastSymbol(cache3), 0.25m, now);
            T.Expect(m4.Seed == "NQH7" && m4.CacheShift == 0 && m4.HistoryShift == 0 && m4.Note.Contains("roll spread"),
                     "no roll known between the files: no price is moved, the newer contract is followed, a note says so");

            // 4. a 1-minute cache and a 5-minute history never count the same minutes twice
            string hist4 = File_(dir, "h4.bars", 5, new[] { Bar(d1, "NQZ6", 21000), Bar(d1.AddMinutes(5), "NQZ6", 21001), Bar(d1.AddMinutes(10), "NQZ6", 21002) });
            string cache4 = File_(dir, "c4.bars", 1, new[] { Bar(d1.AddMinutes(6), "NQZ6", 21001, 1), Bar(d1.AddMinutes(7), "NQZ6", 21001, 1) });
            var m5 = HistoryMerge.Merge(Load(hist4), LastSymbol(hist4), Load(cache4), LastSymbol(cache4), 0.25m, now);
            T.Expect(m5.Bars.Select(b => b.Bar.Time).SequenceEqual(new[] { d1, d1.AddMinutes(6), d1.AddMinutes(7), d1.AddMinutes(10) }),
                     "a history window the cache partly covers is left out (no minute counted twice)");
            var m6 = HistoryMerge.Merge(null, null, Load(cache4), "NQZ6", 0.25m, now);
            var m7 = HistoryMerge.Merge(Load(hist4), "NQZ6", null, null, 0.25m, now);
            T.Expect(m6.Bars.Count == 2 && m6.Seed == "NQZ6" && m7.Bars.Count == 3 && m7.Seed == "NQZ6", "only a cache, or only a history: used as they are");

            // 5. the stitcher: a start on a contract that no longer trades
            var ny = TimeZoneInfo.FindSystemTimeZoneById("America/New_York");
            Func<DateTime, string, decimal, RawTrade> tr = (utc, sym, px) => new RawTrade { Utc = utc, Price = px, Size = 1, Symbol = sym, Aggressor = Side.Long };
            DateTime u1 = new DateTime(2026, 12, 21, 15, 0, 0, DateTimeKind.Utc), u2 = u1.AddDays(1);
            RollEvent roll; string s;
            var st = new FrontMonthStitcher(ny); st.Seed("NQZ6");
            int emitted = 0;
            for (int i = 0; i < 5; i++) if (st.Add(tr(u1.AddSeconds(i), "NQH7", 21500), out roll, out s) != null) emitted++;
            var first = st.Add(tr(u2, "NQH7", 21510), out roll, out s);
            T.Expect(emitted == 0 && roll != null && roll.Offset == 0 && roll.Method == "unknown" && first != null,
                     "stitcher: seeded on an expired contract, the next day rolls with NO price move (was: the whole price as the offset)");
            var st2 = new FrontMonthStitcher(ny); st2.Seed("NQZ6"); st2.Reseed("NQH7");
            var t2 = st2.Add(tr(u1, "NQH7", 21500), out roll, out s);
            var t3 = st2.Add(tr(u1.AddSeconds(1), "NQZ6", 21290), out roll, out s);
            T.Expect(t2 != null && s == null && t3 == null && st2.Front == "NQH7", "stitcher: reseeded on the offered front month, its trades count at once; the old one is retired");

            // the roll week: seeded on H7 (the history rolled 8 days before expiry) while Z6 still traded more that day
            var st3 = new FrontMonthStitcher(ny); st3.Seed("NQH7");
            for (int i = 0; i < 50; i++) st3.Add(tr(u1.AddSeconds(i), "NQZ6", 21290), out roll, out s);
            for (int i = 0; i < 10; i++) st3.Add(tr(u1.AddSeconds(100 + i), "NQH7", 21500), out roll, out s);
            var next = st3.Add(tr(u2, "NQH7", 21505), out roll, out s);
            var old = st3.Add(tr(u2.AddSeconds(1), "NQZ6", 21295), out roll, out s);
            T.Expect(roll == null && st3.Front == "NQH7" && next != null && old == null && st3.Rolls.Count == 0,
                     "stitcher: never rolls back to an earlier delivery month (Z6 out-traded H7 the day before: H7 stays the front)");
            var st4 = new FrontMonthStitcher(ny); st4.Seed("NQZ6");
            for (int i = 0; i < 10; i++) st4.Add(tr(u1.AddSeconds(i), "NQZ6", 21290), out roll, out s);
            for (int i = 0; i < 50; i++) st4.Add(tr(u1.AddSeconds(100 + i), "NQH7", 21500), out roll, out s);
            st4.Add(tr(u2, "NQH7", 21505), out roll, out s);
            T.Expect(roll != null && roll.NewSymbol == "NQH7" && roll.Offset == 210m && st4.Front == "NQH7", "stitcher: still rolls forward when the next month trades more");
            try { Directory.Delete(dir, true); } catch (Exception) { }
            SessionEnd();
        }

        /// <summary>
        /// The cash session becomes the prior session when it ends (the first bar after 16:00), not at the next open:
        /// the pre-market plan (09:00), the overnight dashboard and the bias must use yesterday, not the day before.
        /// </summary>
        static void SessionEnd()
        {
            T.Section("A finished cash session is the prior session from its close (pre-market plan)");
            var p = new FabioParams();
            var e = new FabioEngine(p);
            int idx = 0;
            EngineState st = null;
            Func<DateTime, decimal, bool, EngineState> feed = (t, c, close) =>
            {
                var b = new Bar { Time = t, Open = c, High = c + 1, Low = c - 1, Close = c, Volume = 100, Delta = 0, BigBuys = 0, BigSells = 0 };
                var lv = new[] { new PriceLevelVol(c - 1, 20, 10), new PriceLevelVol(c, 30, 30), new PriceLevelVol(c + 1, 10, 0) };
                var s1 = e.Update(idx, b, lv, !close);
                var s2 = close ? e.CloseForming() : null;
                idx++;
                if (s2 == null) return s1;
                s2.ClosedCandles.InsertRange(0, s1.ClosedCandles);                     // as fabio-live: both states' candles
                return s2;
            };
            var days = new[] { new DateTime(2026, 11, 30), new DateTime(2026, 12, 1), new DateTime(2026, 12, 2), new DateTime(2026, 12, 3), new DateTime(2026, 12, 4), new DateTime(2026, 12, 7), new DateTime(2026, 12, 8) };
            int cards = 0;
            for (int d = 0; d < days.Length; d++)
            {
                decimal px = 100 + 10 * d;
                for (int m = 0; m < 390; m += 5)
                {
                    bool lastBar = m == 385 && d == days.Length - 1;
                    st = feed(days[d].AddHours(9.5).AddMinutes(m), px, !lastBar);    // the day's last candle: no clock close yet
                    cards += st.ClosedCandles.Count;
                }
                st = feed(days[d].AddHours(16), px, false);                           // first trade after the close
                cards += st.ClosedCandles.Count;
                if (d == days.Length - 1)
                {
                    T.Expect(st.ClosedCandles.Count == 1 && st.ClosedCandles[0].Time == days[d].AddHours(15).AddMinutes(55),
                             "the day's last candle is final (and goes to Laya) when the first trade after the close arrives");
                    T.Expect(st.Prior != null && st.Prior.Date == days[d] && st.Prior.Stats.Total == 78 * 100,
                             "right after the close, the prior session is today's, with all 78 candles");
                }
            }
            st = feed(days[6].AddDays(1).AddHours(9), 175, false);                    // 09:00 next morning, pre-market
            T.Eq(new DateTime(2026, 12, 8), st.Prior == null ? DateTime.MinValue : st.Prior.Date, "pre-market (09:00): the prior session is yesterday's");
            T.Eq(Bias.Bullish.ToString(), st.DailyShift.ToString(), "  and yesterday's value shift counts in the bias");
            T.Eq(7, e.CompletedSessions, "  every session finished once");
            T.Expect(st.Map.ValueHistory.Count > 0 && st.Map.ValueHistory[st.Map.ValueHistory.Count - 1].Date == new DateTime(2026, 12, 8),
                     "  the value ladder ends with yesterday");
            st = feed(days[6].AddDays(1).AddHours(9.5), 175, true);
            T.Expect(e.CompletedSessions == 7 && st.Prior.Date == new DateTime(2026, 12, 8) && st.InRth, "at the open: no session is finished twice");
            T.Eq(7 * 78, cards, "every cash-session candle reached Laya exactly once");
        }
    }
}
