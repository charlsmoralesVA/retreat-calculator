using System;
using System.Collections.Generic;
using System.Linq;
using FabioOrderflow.Core;

namespace FabioOrderflow.Tests
{
    /// <summary>BandSqueeze, Explosion, DeltaPrint and DeepEffort: one case that fires, cases that must not.</summary>
    internal static class DeepChartsTests
    {
        public static void Run()
        {
            T.Section("Band squeeze, explosion, delta print and deep effort");
            Squeeze();
            Explosion();
            DeltaPrint();
            DeepEffort();
            var p = new FabioParams();
            T.Eq(false, p.EnableBandSqueeze || p.EnableExplosion || p.EnableDeltaPrint || p.EnableDeepEffort, "the four start switched off");
            foreach (var n in new[] { "BandSqueeze", "Explosion", "DeltaPrint", "DeepEffort" })
                T.Eq(true, ModelRegistry.Find(n) != null, "registered for the backtest: " + n);
        }

        static readonly DateTime T0 = new DateTime(2026, 12, 4, 8, 10, 0);
        static Bar B(int i, decimal o, decimal h, decimal l, decimal c, decimal delta, decimal vol = 1000)
        {
            return new Bar { Time = T0.AddMinutes(5 * i), Open = o, High = h, Low = l, Close = c, Volume = vol, Delta = delta, BigBuys = 0, BigSells = 0 };
        }
        static List<Bar> Prior()
        {
            var bars = new List<Bar>();
            for (int i = 0; i < 16; i++) bars.Add(B(i, 101, 102, 100, i % 2 == 0 ? 101.5m : 100.5m, i % 2 == 0 ? 100 : -100));
            return bars;
        }
        static ModelContext Ctx(List<Bar> bars, List<PriceLevelVol[]> levels = null)
        {
            return new ModelContext
            {
                Bars = bars, Levels = levels ?? bars.Select(b => new PriceLevelVol[0]).ToList(), Index = bars.Count - 1, SessionFirst = 16,
                Zones = new List<Zone>(), Bias = Bias.Neutral, P = new FabioParams(), Closed = true, Price = bars[bars.Count - 1].Close
            };
        }

        static List<Bar> SqueezeBars(decimal breakClose)
        {
            var bars = Prior();
            for (int i = 16; i < 22; i++) bars.Add(B(i, 101.5m, 102, 101, i % 2 == 0 ? 101.75m : 101.25m, i % 2 == 0 ? 20 : -20));
            bars.Add(B(22, 101.75m, 104, 101.5m, breakClose, 150));
            return bars;
        }

        static void Squeeze()
        {
            var ev = BandSqueezeModel.Build(Ctx(SqueezeBars(103.75m)), Side.Long);
            T.Eq(true, ev != null && ev.AllRequiredMet, "band squeeze: 6-bar compression, breakout bar won in the body -> long");
            if (ev != null)
            {
                T.Eq(100.5m, ev.Stop, "band squeeze: stop 2 ticks under the compression (101)");
                T.Eq(110.25m, ev.Target, "band squeeze: 1:2 with no level in the way");
            }
            var back = BandSqueezeModel.Build(Ctx(SqueezeBars(101.75m)), Side.Long);
            T.Eq(false, back != null && back.AllRequiredMet, "band squeeze: closed back in the middle -> no trade");
            T.Eq(true, BandSqueezeModel.Build(Ctx(SqueezeBars(103.75m)), Side.Short) == null, "band squeeze: nothing toward the other side");
            var wide = Prior();
            for (int i = 16; i < 22; i++) wide.Add(B(i, 100 + i - 16, 101 + i - 16, 100 + i - 16, 100.5m + i - 16, 20));
            wide.Add(B(22, 106, 108, 105.75m, 107.75m, 150));
            T.Eq(true, BandSqueezeModel.Build(Ctx(wide), Side.Long) == null, "band squeeze: no compression -> not this model");
        }

        static List<Bar> ExplosionBars(decimal afterClose)
        {
            var bars = Prior();
            for (int i = 16; i < 20; i++) bars.Add(B(i, 101.5m, 102, 101, 101.5m, 10));
            bars.Add(B(20, 102, 106, 101.75m, 105.75m, 300));                  // explosion out of the balance
            bars.Add(B(21, 105.75m, 106, Math.Min(afterClose, 104) - 0.25m, afterClose, -80));
            return bars;
        }

        static void Explosion()
        {
            var p = new FabioParams();
            var z = DeepCharts.ExplosionBase(ExplosionBars(104), 16, 21, 103, p);
            T.Eq(102m, z == null ? 0 : z.Price, "explosion: the base of the explosion bar (its open, 102) is the level");
            T.Eq(Side.Long, z == null ? Side.None : z.Candidate, "explosion: up explosion -> the base is bought");
            T.Eq(true, DeepCharts.ExplosionBase(ExplosionBars(101.5m), 16, 21, 101.5m, p) == null, "explosion: a close back through the base cancels it");
            var noBalance = Prior();
            for (int i = 16; i < 20; i++) noBalance.Add(B(i, 101 - (i - 16) * 2, 101 - (i - 16) * 2, 98.5m - (i - 16) * 2, 99 - (i - 16) * 2, -100));
            noBalance.Add(B(20, 95, 99, 94.75m, 98.75m, 300));
            noBalance.Add(B(21, 98.75m, 99, 97.5m, 97.75m, -80));
            T.Eq(true, DeepCharts.ExplosionBase(noBalance, 16, 21, 97.75m, p) == null, "explosion: not out of a balance -> no level");
            T.Eq(true, new ExplosionModel().OwnsZone(z) && !new ZoneReactionModel().OwnsZone(z), "the explosion base belongs to Explosion only");
        }

        static void DeltaPrint()
        {
            var bars = Prior();
            var levels = bars.Select(b => new PriceLevelVol[0]).ToList();
            bars.Add(B(16, 102, 103.5m, 102, 103.25m, 400));                    // 4 x the average delta
            levels.Add(new[] { new PriceLevelVol(102.5m, 20, 60), new PriceLevelVol(103.25m, 10, 300), new PriceLevelVol(103.5m, 30, 40) });
            bars.Add(B(17, 103.25m, 104.5m, 103, 104.25m, 50)); levels.Add(new PriceLevelVol[0]);
            bars.Add(B(18, 104.25m, 104.5m, 103.75m, 104, -40)); levels.Add(new PriceLevelVol[0]);
            var p = new FabioParams();
            var z = DeepCharts.DeltaPrintLevel(bars, levels, 16, 18, 104, p);
            T.Eq(103.25m, z == null ? 0 : z.Price, "delta print: the price where the outsized buying printed (103.25)");
            T.Eq(Side.Long, z == null ? Side.None : z.Candidate, "delta print: buyers' print is support");
            T.Eq(true, DeepCharts.DeltaPrintLevel(bars, levels, 16, 18, 103, p) == null, "delta print: price below the buyers' print -> no long level");
            var small = Prior(); small.Add(B(16, 102, 103, 101.5m, 102.75m, 180)); small.Add(B(17, 102.75m, 103, 102, 102.5m, 0));
            T.Eq(true, DeepCharts.DeltaPrintLevel(small, null, 16, 17, 102.5m, p) == null, "delta print: no outsized delta -> no level");
        }

        static void DeepEffort()
        {
            var bars = Prior();
            decimal x = 101;
            for (int i = 16; i < 28; i++)
            {
                if (i % 2 == 0) bars.Add(B(i, x, x + 1, x, x + 1, 200));                 // up bar: 1 point on 600 bought
                else { bars.Add(B(i, x + 1, x + 1, x + 0.75m, x + 0.75m, -200)); x += 0.75m; } // down bar: 0.25 on 600 sold
            }
            decimal o = bars[27].Close;
            bars.Add(B(28, o, o + 1.5m, o - 0.25m, o + 1.25m, 300));
            decimal ratio;
            T.Eq(Side.Long, DeepCharts.PathOfLeastResistance(bars, 16, 27, new FabioParams(), out ratio), "deep effort: buyers move price further per contract -> path up");
            T.Eq(4m, Math.Round(ratio, 2), "deep effort: 1 point per 600 up vs 0.25 per 600 down = 4.0");
            var ev = DeepEffortModel.Build(Ctx(bars));
            T.Eq(true, ev != null && ev.AllRequiredMet, "deep effort: path up, one-bar pause, buyers win beyond it -> long");
            if (ev != null) T.Eq(Math.Min(bars[27].Low, bars[28].Low) - 0.5m, ev.Stop, "deep effort: stop under the pause");
            var flat = Prior();
            for (int i = 16; i < 28; i++) flat.Add(i % 2 == 0 ? B(i, 101, 102, 101, 102, 200) : B(i, 102, 102, 101, 101, -200));
            flat.Add(B(28, 101, 102.5m, 101, 102.25m, 300));
            T.Eq(true, DeepEffortModel.Build(Ctx(flat)) == null, "deep effort: both sides equally efficient -> no path, no set-up");
        }
    }
}
