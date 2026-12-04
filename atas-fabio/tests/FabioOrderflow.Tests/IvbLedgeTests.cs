using System;
using System.Collections.Generic;
using System.Linq;
using FabioOrderflow.Core;

namespace FabioOrderflow.Tests
{
    /// <summary>IVB Model 1 / Model 2 and the volume ledge.</summary>
    internal static class IvbLedgeTests
    {
        public static void Run()
        {
            T.Section("IVB Model 1 / Model 2 and volume ledge");
            Ivb1();
            Ivb2();
            Ledge();
            var p = new FabioParams();
            T.Eq(false, p.EnableIvb1 || p.EnableIvb2 || p.EnableVolumeLedge, "IVB-1, IVB-2 and the volume ledge start switched off");
            foreach (var n in new[] { "IVB-1", "IVB-2", "VolumeLedge", "IvbRetest" })
                T.Eq(true, ModelRegistry.Find(n) != null, "registered for the backtest: " + n);
        }

        static readonly DateTime T0 = new DateTime(2026, 12, 4, 8, 10, 0);
        static Bar B(int i, decimal o, decimal h, decimal l, decimal c, decimal delta)
        {
            return new Bar { Time = T0.AddMinutes(5 * i), Open = o, High = h, Low = l, Close = c, Volume = 1000, Delta = delta, BigBuys = 0, BigSells = 0 };
        }

        /// <summary>16 prior bars, a 12-bar IB 100-104 (session from index 16), then the breaking bar.</summary>
        static ModelContext Ctx(decimal breakClose, decimal breakDelta, decimal priorPoc = 101, decimal priorVah = 103)
        {
            var bars = new List<Bar>();
            for (int i = 0; i < 16; i++) bars.Add(B(i, 101, 102, 100, i % 2 == 0 ? 101.5m : 100.5m, i % 2 == 0 ? 100 : -100));
            for (int i = 16; i < 28; i++) bars.Add(B(i, 102, i == 20 ? 104 : 103, i == 22 ? 100 : 101, 102, i % 2 == 0 ? 50 : -50));
            bars.Add(B(28, 103.5m, Math.Max(breakClose, 104) + 0.25m, 103.25m, breakClose, breakDelta));
            return new ModelContext
            {
                Bars = bars, Levels = bars.Select(b => new PriceLevelVol[0]).ToList(), Index = 28, SessionFirst = 16,
                Ib = new IbInfo { Started = true, Complete = true, High = 104, Low = 100, Breakout = Side.Long, BreakIndex = 12 },
                Prior = new SessionSnapshot { Stats = new ProfileStats { Poc = priorPoc, Vah = priorVah, Val = 98 }, Close = 101 },
                Zones = new List<Zone>(), Bias = Bias.Neutral, P = new FabioParams(), Closed = true, Price = breakClose
            };
        }

        static void Ivb1()
        {
            var ev = new IvbProfileModel().Evaluate(Ctx(104.5m, 150)).FirstOrDefault();
            T.Eq(true, ev != null && ev.AllRequiredMet, "IVB-1: first close above the IB, IB above the prior POC, nothing in the way -> long");
            if (ev != null)
            {
                T.Eq(101.5m, ev.Stop, "IVB-1: stop 2 ticks under the protection level (IB midpoint 102)");
                T.Eq(108m, ev.Target, "IVB-1: target 1 IB range beyond the edge (104 + 4)");
            }
            T.Eq(false, new IvbProfileModel().Evaluate(Ctx(104.5m, 150, priorPoc: 103)).First().AllRequiredMet, "IVB-1: IB below the prior POC -> not framed for a long");
            T.Eq(false, new IvbProfileModel().Evaluate(Ctx(104.5m, 150, priorVah: 106)).First().AllRequiredMet, "IVB-1: prior VAH between entry and target -> blocked");
            var c = Ctx(104.5m, 150); c.Index = 27;
            T.Eq(0, new IvbProfileModel().Evaluate(c).Count(), "IVB-1: only the first close outside the IB");
        }

        static void Ivb2()
        {
            var ev = new IvbOrderflowModel().Evaluate(Ctx(104.5m, 150)).FirstOrDefault();
            T.Eq(true, ev != null && ev.AllRequiredMet, "IVB-2: the breaking bar is won in the body with aggressive delta -> long");
            T.Eq(false, new IvbOrderflowModel().Evaluate(Ctx(104.5m, -40)).First().AllRequiredMet, "IVB-2: a break on selling delta is not confirmed");
            T.Eq(true, new IvbOrderflowModel().Evaluate(Ctx(104.5m, -40)).First().Checks.Count(x => x.Name.StartsWith("Profile frame")) == 0, "IVB-2 does not need the profile frame");
        }

        static void Ledge()
        {
            var prof = new VolumeProfile();
            for (decimal px = 100; px <= 110; px += 0.25m) prof.Add(px, px >= 105 ? 400 : 40, px >= 105 ? 400 : 40);   // shelf 105-110 over a thin 100-104.75
            var p = new FabioParams();
            var z = VolumeLedge.Find(prof, 0.25m, 107, p);
            var sup = z.FirstOrDefault(x => x.Candidate == Side.Long);
            T.Eq(true, sup != null && sup.Price >= 104 && sup.Price <= 105, "volume ledge: the shelf's floor (about 104.75) is support from above (" + (sup == null ? "none" : sup.Price.ToString()) + ")");
            T.Eq(true, z.All(x => x.Candidate != Side.Short), "volume ledge: no resistance ledge above 107 in this profile");
            T.Eq(0, VolumeLedge.Find(prof, 0.25m, 102, p).Count(x => x.Candidate == Side.Long), "volume ledge: price under the shelf (in the thin area) -> no support ledge");
            var low = new VolumeProfile();
            for (decimal px = 100; px <= 110; px += 0.25m) low.Add(px, px <= 105 ? 400 : 40, px <= 105 ? 400 : 40);   // shelf 100-105 under a thin 105.25-110
            var top = VolumeLedge.Find(low, 0.25m, 103, p).FirstOrDefault(x => x.Candidate == Side.Short);
            T.Eq(true, top != null && top.Price >= 105 && top.Price <= 106, "volume ledge: the top of a shelf below is resistance from inside it (" + (top == null ? "none" : top.Price.ToString()) + ")");
            var flat = new VolumeProfile();
            for (decimal px = 100; px <= 110; px += 0.25m) flat.Add(px, 100, 100);
            T.Eq(0, VolumeLedge.Find(flat, 0.25m, 105, p).Count, "volume ledge: a flat profile has no ledge");
            T.Eq(true, new VolumeLedgeModel().OwnsZone(sup) && !new ZoneReactionModel().OwnsZone(sup), "the ledge belongs to VolumeLedge only");
        }
    }
}
