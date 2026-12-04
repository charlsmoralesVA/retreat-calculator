using System;
using System.Collections.Generic;
using System.Linq;

namespace FabioOrderflow.Core
{
    /// <summary>
    /// Locked-value, stair and gap models. SKILL.md names them (and says gap fills are mechanical) but their rules are in
    /// the skill's brain/04_models_and_entries.md on the Mac. These versions are a reading of each name in auction terms,
    /// tagged so: every rule a [Principle] or [Assumed] check, every number a FabioParams setting. The entry is always
    /// Fabio's universal trigger: the side that should win enters in the body and closes its way (executed data).
    /// Compare with the chapter and correct before switching them on (MODELS_GUIDE.md).
    /// </summary>
    public static class Structure
    {
        public static Check BiasCheck(ModelContext c, Side side)
        {
            bool aligned = c.Bias == Core.Bias.Neutral || (c.Bias == Core.Bias.Bullish && side == Side.Long) || (c.Bias == Core.Bias.Bearish && side == Side.Short);
            return new Check { Name = "Bias supports " + side, Source = Provenance.Principle, Required = c.P.RequireBiasAlignment,
                               State = aligned ? CheckState.Met : CheckState.NotMet, Detail = "bias " + c.Bias };
        }

        public static Check Wins(Bar bar, Side side, BarStats s, FabioParams p, string name)
        {
            bool ok = BattleOfOrders.IsConfirmation(bar, bar, side, s, p);
            return new Check { Name = name, Source = Provenance.Stated, Required = true,
                               State = ok ? CheckState.Met : CheckState.NotMet, Detail = "delta " + bar.Delta };
        }

        /// <summary>Entry at the close, stop beyond `extreme`, fixed target; adds the R:R check.</summary>
        public static void FixedExits(SetupEvaluation ev, ModelContext c, decimal extreme, decimal target)
        {
            var p = c.P;
            decimal buffer = p.StopBufferTicks * p.TickSize;
            ev.Entry = c.Bars[c.Index].Close;
            ev.Stop = ev.Side == Side.Long ? extreme - buffer : extreme + buffer;
            ev.Target = target;
            decimal risk = ev.Side == Side.Long ? ev.Entry - ev.Stop : ev.Stop - ev.Entry;
            decimal reward = ev.Side == Side.Long ? target - ev.Entry : ev.Entry - target;
            ev.Rr = risk > 0 && reward > 0 ? reward / risk : 0;
            ev.Checks.Add(new Check
            {
                Name = "Stop beyond the extreme, room to the target", Source = Provenance.Stated, Required = true,
                State = risk > 0 && ev.Rr >= p.MinRr ? CheckState.Met : CheckState.NotMet,
                Detail = risk > 0 ? string.Format("risk {0}, R:R {1:0.00}", risk, ev.Rr) : "entry on the wrong side of the stop"
            });
        }

        /// <summary>
        /// The last completed step of a stair: StairStepBars consecutive bars balancing in a narrow range (at most
        /// StairMaxRangeMult x the average bar range), then a close beyond it in the trend's direction and an advance of at
        /// least StairMinAdvance x average range. Its edge (high for an up stair) is the zone to retest from the trend side.
        /// </summary>
        public static Zone StairStep(IReadOnlyList<Bar> bars, int first, int last, Side trend, decimal price, FabioParams p)
        {
            if (trend == Side.None) return null;
            int n = Math.Max(2, p.StairStepBars);
            var s = BarStats.Rolling(bars, last + 1, p.StatsWindow);
            if (s.Count < p.MinStatsBars || s.AvgRange <= 0) return null;
            for (int end = last - 1; end >= first + n - 1; end--)
            {
                decimal hi = decimal.MinValue, lo = decimal.MaxValue;
                for (int k = end - n + 1; k <= end; k++) { hi = Math.Max(hi, bars[k].High); lo = Math.Min(lo, bars[k].Low); }
                if (hi - lo > p.StairMaxRangeMult * s.AvgRange) continue;
                decimal edge = trend == Side.Long ? hi : lo;
                int brk = -1;
                for (int k = end + 1; k <= last; k++)
                    if (trend == Side.Long ? bars[k].Close > hi : bars[k].Close < lo) { brk = k; break; }
                if (brk < 0) continue;
                decimal far = edge;
                for (int k = brk; k <= last; k++) far = trend == Side.Long ? Math.Max(far, bars[k].High) : Math.Min(far, bars[k].Low);
                bool advanced = Math.Abs(far - edge) >= p.StairMinAdvance * s.AvgRange;
                bool fromTrendSide = trend == Side.Long ? price > edge : price < edge;
                if (!advanced || !fromTrendSide) return null;      // the most recent step decides
                return new Zone
                {
                    Kind = ZoneKind.StairStep, Price = edge, Candidate = trend, Source = Provenance.Assumed,
                    Label = string.Format("Stair step {0} ({1} bars {2}-{3}, broken {4})", trend == Side.Long ? "high" : "low", n, lo, hi,
                        trend == Side.Long ? "up" : "down")
                };
            }
            return null;
        }
    }

    /// <summary>
    /// Locked value: the session opened outside the prior value area, came back in, and is accepted (locked) inside it;
    /// value is now expected to be auctioned through to the other edge. Traded once, on the bar that completes the
    /// acceptance, if that bar is won in the body by the side heading to the other edge.
    /// </summary>
    public sealed class LockedValueModel : SetupModel
    {
        public override string Name { get { return "LockedValue"; } }
        public override string Description
        {
            get { return "Open outside prior value, accepted back inside (locked), traded to the other value edge (named in SKILL.md; this reading Assumed: the auction-theory 'back into value' rule)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableLockedValue; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableLockedValue = on; }
        public override string[] TunableSettings { get { return new[] { "LockedAcceptBars", "ConfirmDeltaMult", "MinBodyFraction", "MinRr" }; } }

        public override IEnumerable<SetupEvaluation> Evaluate(ModelContext c)
        {
            var ev = Build(c);
            if (ev != null) yield return ev;
        }

        public static SetupEvaluation Build(ModelContext c)
        {
            var p = c.P; var bars = c.Bars; int i = c.Index, first = c.SessionFirst;
            if (c.Prior == null || c.Prior.Stats == null) return null;
            var pv = c.Prior.Stats;
            decimal open = bars[first].Open;
            Side side = open > pv.Vah ? Side.Short : open < pv.Val ? Side.Long : Side.None;
            if (side == Side.None) return null;                                   // opened inside value: not this model
            int n = Math.Max(1, p.LockedAcceptBars);
            if (i - first + 1 < n) return null;
            Func<int, bool> inside = k => bars[k].Close <= pv.Vah && bars[k].Close >= pv.Val;
            bool locked = true;
            for (int k = i - n + 1; k <= i; k++) locked &= inside(k);
            if (!locked) return null;
            bool earlier = false;                                                 // locked before: only the first lock counts
            for (int e = first + n - 1; e < i && !earlier; e++)
            {
                bool all = true;
                for (int k = e - n + 1; k <= e; k++) all &= k >= first && inside(k);
                earlier = all;
            }
            if (earlier) return null;

            var stats = BarStats.Rolling(bars, Math.Max(0, i - n - 1), p.StatsWindow);
            bool statsOk = Trend.StatsOk(stats, p);
            decimal target = side == Side.Short ? pv.Val : pv.Vah;
            var ev = new SetupEvaluation { Model = "LockedValue", Side = side, ConfirmIndex = i, AbsorbIndex = i - n + 1 };
            ev.Zone = new Zone { Kind = ZoneKind.LockedValue, Price = side == Side.Short ? pv.Vah : pv.Val, Candidate = side, Source = Provenance.Assumed,
                                 Label = "Locked back inside prior value (opened " + (side == Side.Short ? "above VAH" : "below VAL") + ")" };
            ev.Checks.Add(Structure.BiasCheck(c, side));
            ev.Checks.Add(new Check { Name = "Opened outside prior value", Source = Provenance.Principle, Required = true, State = CheckState.Met,
                                      Detail = string.Format("open {0}, value {1}-{2}", open, pv.Val, pv.Vah) });
            ev.Checks.Add(new Check { Name = string.Format("Accepted back inside ({0} closes): value locked", n), Source = Provenance.Assumed, Required = true,
                                      State = CheckState.Met, Detail = "first lock of the session" });
            ev.Checks.Add(statsOk ? Structure.Wins(bars[i], side, stats, p, "Side heading to the other edge wins in the body")
                                  : new Check { Name = "Side heading to the other edge wins in the body", Required = true, State = CheckState.Unknown, Source = Provenance.Stated });
            ev.Checks.Add(Trend.BigWithWinner(bars[i], side));
            decimal ext = side == Side.Short ? pv.Vah : pv.Val;
            for (int k = i - n + 1; k <= i; k++) ext = side == Side.Short ? Math.Max(ext, bars[k].High) : Math.Min(ext, bars[k].Low);
            Structure.FixedExits(ev, c, ext, target);
            return ev;
        }
    }

    /// <summary>Stair: on a trend day, the retest of the last step's edge, battle of orders won by the trend side.</summary>
    public sealed class StairModel : SetupModel
    {
        public override string Name { get { return "Stair"; } }
        public override string Description
        {
            get { return "Trend in steps (balance, break, advance): retest of the last step's edge won by the trend side (named in SKILL.md; step definition Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableStair; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableStair = on; }
        public override string[] TunableSettings { get { return new[] { "StairStepBars", "StairMaxRangeMult", "StairMinAdvance", "ZoneToleranceTicks", "AbsorbDeltaMult", "ConfirmDeltaMult" }; } }
        public override bool OwnsZone(Zone z) { return z.Kind == ZoneKind.StairStep; }
        public override SetupEvaluation EvaluateZone(ModelContext c, Zone z)
        {
            var ev = SetupEvaluator.EvaluateZoneReaction(c.Bars, c.Index, c.SessionFirst, z, c.Bias, c.Zones, c.P, Name, c.Eval);
            ev.Checks.Insert(0, Trend.TrendCheck(c, z.Candidate));
            return ev;
        }
    }

    /// <summary>
    /// Gap fill: the cash session opens away from the prior close by at least GapMinRanges x the average range, the gap is
    /// not accepted (a bar closes back past the open) and the side closing the gap wins in the body, early in the session.
    /// Target the prior close (the gap fill), stop beyond the session's extreme.
    /// </summary>
    public sealed class GapFillModel : SetupModel
    {
        public override string Name { get { return "GapFill"; } }
        public override string Description
        {
            get { return "Unaccepted opening gap traded back to the prior close (SKILL.md: gap model, gap fills; size, window and rejection rule Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableGap; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableGap = on; }
        public override string[] TunableSettings { get { return new[] { "GapMinRanges", "GapWindowMinutes", "ConfirmDeltaMult", "MinBodyFraction", "MinRr" }; } }

        public override IEnumerable<SetupEvaluation> Evaluate(ModelContext c)
        {
            var ev = Build(c);
            if (ev != null) yield return ev;
        }

        public static SetupEvaluation Build(ModelContext c)
        {
            var p = c.P; var bars = c.Bars; int i = c.Index, first = c.SessionFirst;
            if (c.Prior == null || i <= first) return null;
            if ((bars[i].Time - bars[first].Time).TotalMinutes >= p.GapWindowMinutes) return null;
            decimal pc = c.Prior.Close, open = bars[first].Open, gap = open - pc;
            var stats = BarStats.Rolling(bars, first, p.StatsWindow);            // normal activity before today's open
            if (!Trend.StatsOk(stats, p) || Math.Abs(gap) < p.GapMinRanges * stats.AvgRange) return null;
            Side side = gap > 0 ? Side.Short : Side.Long;
            for (int k = first; k < i; k++) if (side == Side.Short ? bars[k].Low <= pc : bars[k].High >= pc) return null;   // already filled

            var ev = new SetupEvaluation { Model = "GapFill", Side = side, ConfirmIndex = i };
            decimal ext = side == Side.Short ? decimal.MinValue : decimal.MaxValue; int extIdx = first;
            for (int k = first; k <= i; k++)
            {
                decimal x = side == Side.Short ? bars[k].High : bars[k].Low;
                if (side == Side.Short ? x > ext : x < ext) { ext = x; extIdx = k; }
            }
            ev.AbsorbIndex = extIdx;
            ev.Zone = new Zone { Kind = ZoneKind.GapLevel, Price = pc, Candidate = side, Source = Provenance.Stated,
                                 Label = string.Format("Gap {0} {1} from the prior close {2}", gap > 0 ? "up" : "down", Math.Abs(gap), pc) };
            ev.Checks.Add(Structure.BiasCheck(c, side));
            ev.Checks.Add(new Check { Name = "Gap open, not filled yet", Source = Provenance.Stated, Required = true, State = CheckState.Met,
                                      Detail = string.Format("{0:0.0} x avg range", Math.Abs(gap) / stats.AvgRange) });
            var pv = c.Prior.Stats;
            bool outsideValue = pv != null && (side == Side.Short ? open > pv.Vah : open < pv.Val);
            ev.Checks.Add(new Check { Name = "Opened outside prior value", Source = Provenance.Principle, Required = false,
                                      State = pv == null ? CheckState.Unknown : outsideValue ? CheckState.Met : CheckState.NotMet });
            bool rejected = side == Side.Short ? bars[i].Close < open : bars[i].Close > open;
            ev.Checks.Add(new Check { Name = "Gap not accepted: close back past the open", Source = Provenance.Assumed, Required = true,
                                      State = rejected ? CheckState.Met : CheckState.NotMet, Detail = string.Format("close {0} vs open {1}", bars[i].Close, open) });
            var live = BarStats.Rolling(bars, i, p.StatsWindow);
            ev.Checks.Add(Structure.Wins(bars[i], side, Trend.StatsOk(live, p) ? live : stats, p, "Side closing the gap wins in the body"));
            ev.Checks.Add(Trend.BigWithWinner(bars[i], side));
            Structure.FixedExits(ev, c, ext, pc);
            return ev;
        }
    }
}
