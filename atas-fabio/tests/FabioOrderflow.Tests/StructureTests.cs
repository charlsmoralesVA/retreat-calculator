using System;
using System.Collections.Generic;
using System.Linq;
using FabioOrderflow.Core;

namespace FabioOrderflow.Tests
{
    /// <summary>LockedValue, Stair and GapFill: one case that fires with exact entry / stop / target, cases that must not.</summary>
    internal static class StructureTests
    {
        public static void Run()
        {
            T.Section("Locked-value, stair and gap models");
            Locked();
            Stair();
            Gap();
            Registry();
        }

        static readonly DateTime T0 = new DateTime(2026, 12, 4, 8, 10, 0);

        static Bar B(int i, decimal o, decimal h, decimal l, decimal c, decimal delta)
        {
            return new Bar { Time = T0.AddMinutes(5 * i), Open = o, High = h, Low = l, Close = c, Volume = 1000, Delta = delta, BigBuys = 0, BigSells = 0 };
        }

        /// <summary>16 bars of the prior session (range 2, |delta| 100); today's session starts at index 16.</summary>
        static List<Bar> Prior()
        {
            var bars = new List<Bar>();
            for (int i = 0; i < 16; i++) bars.Add(B(i, 101, 102, 100, i % 2 == 0 ? 101.5m : 100.5m, i % 2 == 0 ? 100 : -100));
            return bars;
        }

        static ModelContext Ctx(List<Bar> bars, Bias bias = Bias.Neutral, ValueLocation loc = ValueLocation.Inside, FabioParams p = null)
        {
            return new ModelContext
            {
                Bars = bars, Levels = bars.Select(b => new PriceLevelVol[0]).ToList(), Index = bars.Count - 1, SessionFirst = 16,
                Prior = new SessionSnapshot { Stats = new ProfileStats { Vah = 110, Val = 100, Poc = 105 }, Close = 100 },
                Zones = new List<Zone>(), Bias = bias, Location = loc, P = p ?? new FabioParams(), Closed = true, Price = bars[bars.Count - 1].Close
            };
        }

        static List<Bar> LockedBars(decimal lastClose)
        {
            var bars = Prior();
            bars.Add(B(16, 112, 112.5m, 110.75m, 111, -50));        // opened above the prior VAH (110)
            bars.Add(B(17, 111, 110.5m + 0.5m, 109.25m, 109.5m, -80)); // back inside
            bars.Add(B(18, 109.75m, 110, Math.Min(lastClose, 109.5m) - 0.25m, lastClose, -150));
            return bars;
        }

        static void Locked()
        {
            var ev = LockedValueModel.Build(Ctx(LockedBars(108)));
            T.Eq(true, ev != null && ev.AllRequiredMet, "locked value: opened above value, 2 closes back inside, sellers win -> short");
            if (ev != null)
            {
                T.Eq(108m, ev.Entry, "locked value: entry at the locking close");
                T.Eq(111.5m, ev.Stop, "locked value: stop 2 ticks above the re-entry high (111)");
                T.Eq(100m, ev.Target, "locked value: target the other edge (prior VAL 100)");
            }
            var weak = LockedValueModel.Build(Ctx(LockedBars(109.75m)));
            T.Eq(false, weak != null && weak.AllRequiredMet, "locked value: no winner in the body, no set-up");
            var inside = Prior();
            inside.Add(B(16, 105, 106, 104, 105.5m, 50)); inside.Add(B(17, 105.5m, 106, 104, 104.5m, -50));
            T.Eq(true, LockedValueModel.Build(Ctx(inside)) == null, "locked value: opened inside value -> not this model");
            var later = LockedBars(108); later.Add(B(19, 108, 108.25m, 106, 106.25m, -150));
            T.Eq(true, LockedValueModel.Build(Ctx(later)) == null, "locked value: only the first lock of the session is traded");
            T.Eq(false, LockedValueModel.Build(Ctx(LockedBars(108), Bias.Bullish)).AllRequiredMet, "locked value: blocked against the bias");
        }

        static void Stair()
        {
            var bars = Prior();
            bars.Add(B(16, 102, 104, 102, 104, 150));
            for (int i = 17; i <= 20; i++) bars.Add(B(i, 104.5m, 105, 104, 104.5m, 30));   // the step: 104-105
            bars.Add(B(21, 104.75m, 107.5m, 104.5m, 106.5m, 250));                         // break up
            bars.Add(B(22, 106.5m, 108, 106.25m, 107.5m, 120));                             // advance
            bars.Add(B(23, 107.5m, 107.75m, 105.25m, 105.5m, -60));                         // back toward the step
            var p = new FabioParams();
            var z = Structure.StairStep(bars, 16, 23, Side.Long, 105.5m, p);
            T.Eq(105m, z == null ? 0 : z.Price, "stair: the last step's high (105) is the retest zone");
            T.Eq(true, z != null && z.Candidate == Side.Long && z.Kind == ZoneKind.StairStep, "stair: traded long, its own zone kind");
            T.Eq(true, Structure.StairStep(bars, 16, 23, Side.Long, 104.5m, p) == null, "stair: price back inside the step -> no retest from above");
            T.Eq(true, Structure.StairStep(bars, 16, 23, Side.None, 105.5m, p) == null, "stair: no trend, no stair");
            var c = Ctx(bars, Bias.Bullish, ValueLocation.AcceptedAbove);
            var ev = new StairModel().EvaluateZone(c, z);
            T.Eq(true, ev.Model == "Stair" && ev.Checks[0].Required && ev.Checks[0].State == CheckState.Met, "stair: trend check first, then the zone battle of orders");
            T.Eq(true, new StairModel().OwnsZone(z) && !new ZoneReactionModel().OwnsZone(z), "the stair step belongs to Stair only");
        }

        static List<Bar> GapBars(decimal open, decimal lastClose, decimal firstLow = 103.5m)
        {
            var bars = Prior();
            bars.Add(B(16, open, open + 1, firstLow, open + 0.5m, 50));
            bars.Add(B(17, open + 0.5m, open + 0.75m, lastClose - 0.25m, lastClose, -150));
            return bars;
        }

        static void Gap()
        {
            var ev = GapFillModel.Build(Ctx(GapBars(104, 102.75m)));
            T.Eq(true, ev != null && ev.AllRequiredMet, "gap: gap up 2 x range, close back under the open, sellers win -> short to the fill");
            if (ev != null)
            {
                T.Eq(102.75m, ev.Entry, "gap: entry at the rejecting close");
                T.Eq(105.5m, ev.Stop, "gap: stop 2 ticks above the session high (105)");
                T.Eq(100m, ev.Target, "gap: target the prior close (the fill)");
            }
            T.Eq(false, GapFillModel.Build(Ctx(GapBars(104, 104.25m))).AllRequiredMet, "gap: still above the open (accepted) -> no set-up");
            T.Eq(true, GapFillModel.Build(Ctx(GapBars(104, 102.75m, 99.75m))) == null, "gap: already filled -> not this model");
            T.Eq(true, GapFillModel.Build(Ctx(GapBars(101, 100.25m, 100.5m))) == null, "gap: too small -> not this model");
            var p = new FabioParams { GapWindowMinutes = 4 };
            T.Eq(true, GapFillModel.Build(Ctx(GapBars(104, 102.75m), Bias.Neutral, ValueLocation.Inside, p)) == null, "gap: outside its time window -> not this model");
        }

        static void Registry()
        {
            var p = new FabioParams();
            T.Eq(false, p.EnableLockedValue || p.EnableStair || p.EnableGap, "locked value, stair and gap start switched off");
            foreach (var n in new[] { "LockedValue", "Stair", "GapFill" })
                T.Eq(true, ModelRegistry.Find(n) != null, "registered for the backtest: " + n);
        }
    }
}
