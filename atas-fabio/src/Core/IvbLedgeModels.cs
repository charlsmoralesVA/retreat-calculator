using System;
using System.Collections.Generic;
using System.Linq;

namespace FabioOrderflow.Core
{
    /// <summary>
    /// IVB (initial-balance / opening-range breakout) Model 1 and Model 2, and the volume ledge.
    /// SKILL.md states: IVB Model 1 is profile-framed, Model 2 is orderflow-confirmed, both use a statistical protection
    /// level and target (the target quoted as hit ~65-70 % of the time). The frame, the protection level and the target
    /// size are not given there, so they are [Assumed] settings: IvbProtection (fraction of the IB range back from the
    /// broken edge, 0.5 = the IB midpoint) and IvbTargetExt (extension beyond the edge in IB ranges).
    /// Volume ledge: named only; read here as the edge of a volume shelf in the prior session's profile.
    /// The rules are in the skill's brain/04 (deep-charts section) on the Mac: compare and correct before switching on.
    /// </summary>
    public static class Ivb
    {
        /// <summary>True when bar c.Index is the first close outside the completed IB, in `side`'s direction.</summary>
        public static bool BreaksNow(ModelContext c, out Side side)
        {
            side = Side.None;
            var ib = c.Ib;
            if (ib == null || !ib.Complete || ib.Breakout == Side.None || ib.BreakIndex < 0) return false;
            if (c.SessionFirst + ib.BreakIndex != c.Index) return false;
            side = ib.Breakout;
            return true;
        }

        public static SetupEvaluation Base(ModelContext c, Side side, string model)
        {
            var ib = c.Ib; var p = c.P;
            decimal range = ib.High - ib.Low;
            var ev = new SetupEvaluation { Model = model, Side = side, ConfirmIndex = c.Index, AbsorbIndex = c.Index };
            decimal edge = side == Side.Long ? ib.High : ib.Low;
            ev.Zone = new Zone { Kind = side == Side.Long ? ZoneKind.IbHigh : ZoneKind.IbLow, Price = edge, Candidate = side, Source = Provenance.Stated,
                                 Label = string.Format("IB {0} {1} (IB {2}-{3}, {4} min)", side == Side.Long ? "high" : "low", edge, ib.Low, ib.High, p.IbMinutes) };
            ev.Checks.Add(Structure.BiasCheck(c, side));
            ev.Checks.Add(new Check { Name = "First close outside the initial balance", Source = Provenance.Stated, Required = true, State = CheckState.Met,
                                      Detail = string.Format("close {0}, IB range {1}", c.Bars[c.Index].Close, range) });
            return ev;
        }

        /// <summary>Stop at the statistical protection level inside the IB, target at the statistical extension beyond it.</summary>
        public static void Exits(SetupEvaluation ev, ModelContext c)
        {
            var ib = c.Ib; var p = c.P;
            decimal range = ib.High - ib.Low;
            decimal sgn = ev.Side == Side.Long ? 1 : -1;
            decimal edge = ev.Side == Side.Long ? ib.High : ib.Low;
            decimal protection = edge - sgn * p.IvbProtection * range;
            decimal target = edge + sgn * p.IvbTargetExt * range;
            protection = Math.Round(protection / p.TickSize) * p.TickSize;
            target = Math.Round(target / p.TickSize) * p.TickSize;
            Structure.FixedExits(ev, c, protection, target);       // stop just beyond the protection level
            ev.Checks[ev.Checks.Count - 1].Name = "Stop at the protection level, room to the statistical target";
        }
    }

    /// <summary>IVB Model 1 (profile-framed): the break goes the way the profile frames the day; entry on the break close.</summary>
    public sealed class IvbProfileModel : SetupModel
    {
        public override string Name { get { return "IVB-1"; } }
        public override string Description
        {
            get { return "Initial-balance breakout framed by the profile: the IB sits on the breakout's side of the prior POC and no prior value edge blocks the target (SKILL.md: IVB Model 1 profile-framed, statistical protection / target; frame and sizes Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableIvb1; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableIvb1 = on; }
        public override string[] TunableSettings { get { return new[] { "IbMinutes", "IvbProtection", "IvbTargetExt", "MinRr" }; } }

        public override IEnumerable<SetupEvaluation> Evaluate(ModelContext c)
        {
            Side side;
            if (!Ivb.BreaksNow(c, out side) || c.Prior == null || c.Prior.Stats == null) yield break;
            var ev = Ivb.Base(c, side, Name);
            var ib = c.Ib; var pv = c.Prior.Stats;
            decimal mid = (ib.High + ib.Low) / 2;
            bool framed = side == Side.Long ? mid >= pv.Poc : mid <= pv.Poc;
            ev.Checks.Add(new Check { Name = "Profile frame: the IB is built on the breakout's side of the prior POC", Source = Provenance.Assumed, Required = true,
                                      State = framed ? CheckState.Met : CheckState.NotMet, Detail = string.Format("IB mid {0}, prior POC {1}", mid, pv.Poc) });
            Ivb.Exits(ev, c);
            decimal entry = ev.Entry, target = ev.Target;
            var block = new[] { pv.Vah, pv.Val, pv.Poc }.Where(x => side == Side.Long ? x > entry && x < target : x < entry && x > target).ToList();
            ev.Checks.Insert(ev.Checks.Count - 1, new Check { Name = "No prior value edge between entry and target", Source = Provenance.Assumed, Required = true,
                                      State = block.Count == 0 ? CheckState.Met : CheckState.NotMet,
                                      Detail = block.Count == 0 ? "clear" : "in the way: " + string.Join(", ", block) });
            ev.Checks.Add(Trend.BigWithWinner(c.Bars[c.Index], side));
            yield return ev;
        }
    }

    /// <summary>IVB Model 2 (orderflow-confirmed): the breakout bar itself is won in the body with aggression; entry on its close.</summary>
    public sealed class IvbOrderflowModel : SetupModel
    {
        public override string Name { get { return "IVB-2"; } }
        public override string Description
        {
            get { return "Initial-balance breakout confirmed by order flow: the breaking bar is won in the body with aggressive delta (SKILL.md: IVB Model 2 orderflow-confirmed; sizes Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableIvb2; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableIvb2 = on; }
        public override string[] TunableSettings { get { return new[] { "IbMinutes", "IvbProtection", "IvbTargetExt", "ConfirmDeltaMult", "MinBodyFraction", "MinRr" }; } }

        public override IEnumerable<SetupEvaluation> Evaluate(ModelContext c)
        {
            Side side;
            if (!Ivb.BreaksNow(c, out side)) yield break;
            var ev = Ivb.Base(c, side, Name);
            var s = BarStats.Rolling(c.Bars, c.Index, c.P.StatsWindow);
            var bar = c.Bars[c.Index];
            ev.Checks.Add(Trend.StatsOk(s, c.P) ? Structure.Wins(bar, side, s, c.P, "Breakout side wins in the body with aggressive delta")
                                               : new Check { Name = "Breakout side wins in the body with aggressive delta", Required = true, State = CheckState.Unknown, Source = Provenance.Stated });
            ev.Checks.Add(Trend.BigWithWinner(bar, side));
            Ivb.Exits(ev, c);
            yield return ev;
        }
    }

    public static class VolumeLedge
    {
        /// <summary>
        /// Ledges of a profile: prices where the smoothed volume on one side is at least LedgeRatio x the other side over
        /// LedgeTicks ticks, with the heavy side above the average (the edge of a shelf). Shelf above = support from above
        /// (long when price is above the ledge); shelf below = resistance from below (short when price is below). Returns
        /// the nearest of each on the right side of price.
        /// </summary>
        public static List<Zone> Find(VolumeProfile prof, decimal tick, decimal price, FabioParams p)
        {
            var res = new List<Zone>();
            if (prof == null || prof.IsEmpty || tick <= 0) return res;
            var prices = prof.Prices.ToList();
            decimal lo = prices.First(), hi = prices.Last();
            int n = (int)Math.Round((hi - lo) / tick) + 1, L = Math.Max(2, p.LedgeTicks);
            if (n < 2 * L + 1 || n > 200000) return res;
            var v = new decimal[n];
            foreach (var x in prices) v[(int)Math.Round((x - lo) / tick)] += prof.VolumeAt(x);
            decimal avg = v.Average();
            if (avg <= 0) return res;
            // ratio of the shelf side to the thin side at every price; a ledge is the sharpest step of a run of qualifying prices
            var up = new decimal[n]; var dn = new decimal[n];
            for (int i = L; i < n - L; i++)
            {
                decimal below = 0, above = 0;
                for (int j = 1; j <= L; j++) { below += v[i - j]; above += v[i + j]; }
                below /= L; above /= L;
                decimal floor = avg * 0.05m;
                if (above >= avg) up[i] = above / Math.Max(below, floor);
                if (below >= avg) dn[i] = below / Math.Max(above, floor);
            }
            Zone sup = null, res2 = null;
            foreach (int i in Peaks(up, p.LedgeRatio))
            {
                decimal px = lo + i * tick;
                if (px < price && (sup == null || px > sup.Price))
                    sup = new Zone { Kind = ZoneKind.VolumeLedge, Price = px, Candidate = Side.Long, Source = Provenance.Assumed,
                                     Label = string.Format("Volume ledge {0} (floor of a shelf above, {1:0.0} x the volume below)", px, up[i]) };
            }
            foreach (int i in Peaks(dn, p.LedgeRatio))
            {
                decimal px = lo + i * tick;
                if (px > price && (res2 == null || px < res2.Price))
                    res2 = new Zone { Kind = ZoneKind.VolumeLedge, Price = px, Candidate = Side.Short, Source = Provenance.Assumed,
                                      Label = string.Format("Volume ledge {0} (top of a shelf below, {1:0.0} x the volume above)", px, dn[i]) };
            }
            if (sup != null) res.Add(sup);
            if (res2 != null) res.Add(res2);
            return res;
        }

        /// <summary>Index of the highest ratio in each run of consecutive prices at or above the threshold.</summary>
        private static IEnumerable<int> Peaks(decimal[] r, decimal threshold)
        {
            int best = -1;
            for (int i = 0; i <= r.Length; i++)
            {
                bool q = i < r.Length && r[i] >= threshold;
                if (q && (best < 0 || r[i] > r[best])) best = i;
                if (!q && best >= 0) { yield return best; best = -1; }
            }
        }
    }

    /// <summary>Volume ledge: the edge of a volume shelf in the prior profile, defended on the retest (battle of orders).</summary>
    public sealed class VolumeLedgeModel : SetupModel
    {
        public override string Name { get { return "VolumeLedge"; } }
        public override string Description
        {
            get { return "Edge of a volume shelf in the prior session's profile, defended on the retest from the shelf side (deep-charts volume ledge named in SKILL.md; this reading Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableVolumeLedge; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableVolumeLedge = on; }
        public override string[] TunableSettings { get { return new[] { "LedgeTicks", "LedgeRatio", "ZoneToleranceTicks", "AbsorbDeltaMult", "ConfirmDeltaMult" }; } }
        public override bool OwnsZone(Zone z) { return z.Kind == ZoneKind.VolumeLedge; }
        public override SetupEvaluation EvaluateZone(ModelContext c, Zone z)
        {
            var ev = SetupEvaluator.EvaluateZoneReaction(c.Bars, c.Index, c.SessionFirst, z, c.Bias, c.Zones, c.P, Name, c.Eval);
            ev.Checks.Insert(0, new Check { Name = "Ledge of a volume shelf (prior profile)", Source = Provenance.Assumed, Required = true, State = CheckState.Met, Detail = z.Label });
            return ev;
        }
    }
}
