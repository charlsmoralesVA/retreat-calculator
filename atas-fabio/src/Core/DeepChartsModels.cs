using System;
using System.Collections.Generic;
using System.Linq;

namespace FabioOrderflow.Core
{
    /// <summary>
    /// Band squeeze, explosion rule, delta print and deep effort. SKILL.md gives:
    ///  * band squeeze / compression: "don't diddle in the middle" (no trades inside a compression; trade its resolution)
    ///  * stacked profiles + POC hint + explosion rule (names only)
    ///  * delta print (name only, deep-charts material)
    ///  * deep-effort / best-effort algo: the path of least resistance, on range charts (40-range chart stated)
    /// Everything else is a reading in order-flow terms, tagged [Assumed], with every number a FabioParams setting.
    /// The rules are in the skill's brain/04 and brain/03 on the Mac: compare and correct before switching them on.
    /// These run on the engine's time bars (5-minute), not on range charts.
    /// </summary>
    public static class DeepCharts
    {
        /// <summary>The n bars ending at `end` balance in a narrow range (<= SqueezeMaxRangeMult x the average bar range).</summary>
        public static bool Compression(IReadOnlyList<Bar> bars, int end, int n, decimal avgRange, FabioParams p, out decimal hi, out decimal lo)
        {
            hi = decimal.MinValue; lo = decimal.MaxValue;
            if (end - n + 1 < 0 || avgRange <= 0) return false;
            for (int k = end - n + 1; k <= end; k++) { hi = Math.Max(hi, bars[k].High); lo = Math.Min(lo, bars[k].Low); }
            return hi - lo <= p.SqueezeMaxRangeMult * avgRange;
        }

        /// <summary>
        /// Path of least resistance: price moved per contract of aggression, up vs down, over the last n bars.
        /// Up efficiency = points gained on up bars / buying (ask) volume; down = points lost on down bars / selling (bid)
        /// volume. ratio = up / down. Long when ratio >= DeepEffortRatio, short when <= 1 / DeepEffortRatio.
        /// </summary>
        public static Side PathOfLeastResistance(IReadOnlyList<Bar> bars, int first, int end, FabioParams p, out decimal ratio)
        {
            ratio = 0;
            int start = Math.Max(first, end - p.DeepEffortBars + 1);
            if (end - start + 1 < Math.Max(4, p.DeepEffortBars / 2)) return Side.None;
            decimal up = 0, dn = 0, buy = 0, sell = 0;
            for (int k = start; k <= end; k++)
            {
                var b = bars[k];
                if (!b.HasFlow) return Side.None;
                buy += Math.Max(0, (b.Volume + b.Delta) / 2);
                sell += Math.Max(0, (b.Volume - b.Delta) / 2);
                if (b.Close > b.Open) up += b.Close - b.Open; else dn += b.Open - b.Close;
            }
            if (buy <= 0 || sell <= 0) return Side.None;
            decimal eu = up / buy, ed = dn / sell;
            if (ed <= 0 && eu <= 0) return Side.None;
            ratio = ed <= 0 ? 99 : eu / ed;
            return ratio >= p.DeepEffortRatio ? Side.Long : ratio > 0 && ratio <= 1 / p.DeepEffortRatio ? Side.Short : Side.None;
        }

        /// <summary>
        /// The most recent explosion of the session: a bar of at least ExplosionRangeMult x the average range, a body of at
        /// least 70 %, delta of at least ExplosionDeltaMult x the average with it, out of a balance of ExplosionBalanceBars
        /// bars. Its base (the bar's open) is the level that should hold; price must still be beyond it.
        /// </summary>
        public static Zone ExplosionBase(IReadOnlyList<Bar> bars, int first, int last, decimal price, FabioParams p)
        {
            for (int e = last - 1; e >= first + p.ExplosionBalanceBars; e--)
            {
                var b = bars[e];
                if (!b.HasFlow) continue;
                var s = BarStats.Rolling(bars, e - p.ExplosionBalanceBars, p.StatsWindow);
                if (!Trend.StatsOk(s, p)) continue;
                decimal range = b.Range;
                if (range < p.ExplosionRangeMult * s.AvgRange || b.Body < 0.7m * range) continue;
                Side side = b.Close > b.Open ? Side.Long : Side.Short;
                if ((side == Side.Long ? b.Delta : -b.Delta) < p.ExplosionDeltaMult * s.AvgAbsDelta) continue;
                decimal hi, lo;
                if (!Compression(bars, e - 1, p.ExplosionBalanceBars, s.AvgRange, p, out hi, out lo)) continue;
                decimal baseLevel = b.Open;
                for (int k = e + 1; k <= last; k++)                      // a close back through the base cancels it
                    if (side == Side.Long ? bars[k].Close < baseLevel : bars[k].Close > baseLevel) return null;
                if (side == Side.Long ? price <= baseLevel : price >= baseLevel) return null;
                return new Zone
                {
                    Kind = ZoneKind.ExplosionBase, Price = baseLevel, Candidate = side, Source = Provenance.Assumed,
                    Label = string.Format("Explosion base {0} (the {1:HH:mm} candle: {2:0.0} x range, delta {3}, out of a {4}-bar balance)",
                        baseLevel, b.Time, range / s.AvgRange, b.Delta, p.ExplosionBalanceBars)
                };
            }
            return null;
        }

        /// <summary>
        /// The session's delta print: the bar with the largest |delta|, at least DeltaPrintMult x the average. Its level is
        /// the price where that aggression printed most (footprint), else the bar's close. Buyers' print = support for a
        /// long retest, sellers' = resistance for a short; price must be on the right side of it.
        /// </summary>
        public static Zone DeltaPrintLevel(IReadOnlyList<Bar> bars, IReadOnlyList<PriceLevelVol[]> levels, int first, int last, decimal price, FabioParams p)
        {
            int best = -1; decimal bestMult = 0;
            for (int k = first; k < last; k++)
            {
                if (!bars[k].HasFlow) continue;
                var s = BarStats.Rolling(bars, k, p.StatsWindow);
                if (!Trend.StatsOk(s, p)) continue;
                decimal m = Math.Abs(bars[k].Delta) / s.AvgAbsDelta;
                if (m >= p.DeltaPrintMult && m > bestMult) { bestMult = m; best = k; }
            }
            if (best < 0) return null;
            var b = bars[best];
            Side side = b.Delta > 0 ? Side.Long : Side.Short;
            decimal px = b.Close;
            var lv = levels != null && best < levels.Count ? levels[best] : null;
            if (lv != null && lv.Length > 0)
                px = lv.OrderByDescending(l => side == Side.Long ? l.Ask - l.Bid : l.Bid - l.Ask).First().Price;
            if (side == Side.Long ? price <= px : price >= px) return null;
            return new Zone
            {
                Kind = ZoneKind.DeltaPrint, Price = px, Candidate = side, Source = Provenance.Assumed,
                Label = string.Format("Delta print {0} ({1} delta {2}, {3:0.0} x avg, the {4:HH:mm} candle)", px, side == Side.Long ? "buying" : "selling", b.Delta, bestMult, b.Time)
            };
        }
    }

    /// <summary>Band squeeze: a compression resolves; the breakout bar is won in the body with aggression (never inside it).</summary>
    public sealed class BandSqueezeModel : SetupModel
    {
        public override string Name { get { return "BandSqueeze"; } }
        public override string Description
        {
            get { return "Compression (\"don't diddle in the middle\"): no trade inside it; trade the breakout bar won in the body with aggression (SKILL.md: band squeeze / compression; numbers Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableBandSqueeze; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableBandSqueeze = on; }
        public override string[] TunableSettings { get { return new[] { "SqueezeBars", "SqueezeMaxRangeMult", "ConfirmDeltaMult", "MinBodyFraction", "DefaultRr" }; } }

        public override IEnumerable<SetupEvaluation> Evaluate(ModelContext c)
        {
            foreach (var side in new[] { Side.Long, Side.Short })
            {
                var ev = Build(c, side);
                if (ev != null) yield return ev;
            }
        }

        public static SetupEvaluation Build(ModelContext c, Side side)
        {
            var p = c.P; var bars = c.Bars; int i = c.Index, n = p.SqueezeBars;
            if (i - n < c.SessionFirst) return null;
            var s = BarStats.Rolling(bars, i - n, p.StatsWindow);
            if (!Trend.StatsOk(s, p)) return null;
            decimal hi, lo;
            if (!DeepCharts.Compression(bars, i - 1, n, s.AvgRange, p, out hi, out lo)) return null;
            var bar = bars[i];
            bool beyond = side == Side.Long ? bar.Close > hi : bar.Close < lo;
            if (!beyond && (side == Side.Long ? bar.High <= hi : bar.Low >= lo)) return null;   // nothing toward this side
            var ev = new SetupEvaluation { Model = "BandSqueeze", Side = side, ConfirmIndex = i, AbsorbIndex = i - 1 };
            ev.Zone = new Zone { Kind = ZoneKind.Squeeze, Price = side == Side.Long ? hi : lo, Candidate = side, Source = Provenance.Assumed,
                                 Label = string.Format("Compression {0}-{1} ({2} bars)", lo, hi, n) };
            ev.Checks.Add(Structure.BiasCheck(c, side));
            ev.Checks.Add(new Check { Name = "Compression before the break", Source = Provenance.Stated, Required = true, State = CheckState.Met,
                                      Detail = string.Format("{0} bars within {1} ({2:0.0} x avg bar range)", n, hi - lo, (hi - lo) / s.AvgRange) });
            ev.Checks.Add(new Check { Name = "Closed outside the compression (not in the middle)", Source = Provenance.Stated, Required = true,
                                      State = beyond ? CheckState.Met : CheckState.NotMet, Detail = "close " + bar.Close });
            ev.Checks.Add(Structure.Wins(bar, side, s, p, "Breakout side wins in the body with aggression"));
            ev.Checks.Add(Trend.BigWithWinner(bar, side));
            Trend.Exits(ev, side == Side.Long ? lo : hi, c, p.DefaultRr, false);
            return ev;
        }
    }

    /// <summary>Explosion rule: the base of an explosion out of balance holds on the retest (battle of orders won by the explosion side).</summary>
    public sealed class ExplosionModel : SetupModel
    {
        public override string Name { get { return "Explosion"; } }
        public override string Description
        {
            get { return "Explosion out of a balance: the explosion bar's base holds on the first retest (SKILL.md names the explosion rule with stacked profiles; this reading Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableExplosion; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableExplosion = on; }
        public override string[] TunableSettings { get { return new[] { "ExplosionRangeMult", "ExplosionDeltaMult", "ExplosionBalanceBars", "SqueezeMaxRangeMult", "ZoneToleranceTicks" }; } }
        public override bool OwnsZone(Zone z) { return z.Kind == ZoneKind.ExplosionBase; }
        public override SetupEvaluation EvaluateZone(ModelContext c, Zone z)
        {
            var ev = SetupEvaluator.EvaluateZoneReaction(c.Bars, c.Index, c.SessionFirst, z, c.Bias, c.Zones, c.P, Name, c.Eval);
            ev.Checks.Insert(0, new Check { Name = "Explosion out of a balance, base not lost", Source = Provenance.Assumed, Required = true, State = CheckState.Met, Detail = z.Label });
            return ev;
        }
    }

    /// <summary>Delta print: the session's outsized delta bar marks a level its side defends on the retest.</summary>
    public sealed class DeltaPrintModel : SetupModel
    {
        public override string Name { get { return "DeltaPrint"; } }
        public override string Description
        {
            get { return "The session's outsized delta print: its level is defended by the same side on the retest (deep-charts delta print named in SKILL.md; this reading Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableDeltaPrint; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableDeltaPrint = on; }
        public override string[] TunableSettings { get { return new[] { "DeltaPrintMult", "ZoneToleranceTicks", "AbsorbDeltaMult", "ConfirmDeltaMult" }; } }
        public override bool OwnsZone(Zone z) { return z.Kind == ZoneKind.DeltaPrint; }
        public override SetupEvaluation EvaluateZone(ModelContext c, Zone z)
        {
            var ev = SetupEvaluator.EvaluateZoneReaction(c.Bars, c.Index, c.SessionFirst, z, c.Bias, c.Zones, c.P, Name, c.Eval);
            ev.Checks.Insert(0, new Check { Name = "Outsized delta print this session", Source = Provenance.Assumed, Required = true, State = CheckState.Met, Detail = z.Label });
            return ev;
        }
    }

    /// <summary>
    /// Deep effort: trade with the path of least resistance (the side that moves price further per contract of
    /// aggression), entering when that side wins in the body after a one-bar pause against it.
    /// </summary>
    public sealed class DeepEffortModel : SetupModel
    {
        public override string Name { get { return "DeepEffort"; } }
        public override string Description
        {
            get { return "Path of least resistance (price moved per contract of aggression, up vs down), entered when that side wins after a pause (SKILL.md: deep-effort algo; stated on 40-range charts, run here on time bars; numbers Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableDeepEffort; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableDeepEffort = on; }
        public override string[] TunableSettings { get { return new[] { "DeepEffortBars", "DeepEffortRatio", "ConfirmDeltaMult", "MinBodyFraction", "DefaultRr" }; } }

        public override IEnumerable<SetupEvaluation> Evaluate(ModelContext c)
        {
            var ev = Build(c);
            if (ev != null) yield return ev;
        }

        public static SetupEvaluation Build(ModelContext c)
        {
            var p = c.P; var bars = c.Bars; int i = c.Index;
            if (i - 1 < c.SessionFirst) return null;
            decimal ratio;
            var side = DeepCharts.PathOfLeastResistance(bars, c.SessionFirst, i - 1, p, out ratio);
            if (side == Side.None) return null;
            var s = BarStats.Rolling(bars, i - 1, p.StatsWindow);
            if (!Trend.StatsOk(s, p)) return null;
            var prev = bars[i - 1]; var bar = bars[i];
            var ev = new SetupEvaluation { Model = "DeepEffort", Side = side, ConfirmIndex = i, AbsorbIndex = i - 1 };
            ev.Zone = new Zone { Kind = ZoneKind.TrendPullback, Price = side == Side.Long ? Math.Min(prev.Low, bar.Low) : Math.Max(prev.High, bar.High),
                                 Candidate = side, Source = Provenance.Assumed, Label = "Path of least resistance pause" };
            ev.Checks.Add(Structure.BiasCheck(c, side));
            ev.Checks.Add(new Check { Name = "Path of least resistance " + (side == Side.Long ? "up" : "down"), Source = Provenance.Stated, Required = true,
                                      State = CheckState.Met, Detail = string.Format("efficiency up / down {0:0.00} over {1} bars", ratio, p.DeepEffortBars) });
            bool pause = side == Side.Long ? prev.Close < prev.Open : prev.Close > prev.Open;
            ev.Checks.Add(new Check { Name = "One-bar pause against it", Source = Provenance.Assumed, Required = true,
                                      State = pause ? CheckState.Met : CheckState.NotMet });
            bool through = side == Side.Long ? bar.Close > prev.High : bar.Close < prev.Low;
            bool wins = BattleOfOrders.IsConfirmation(bar, prev, side, s, p) && through;
            ev.Checks.Add(new Check { Name = "That side wins in the body, beyond the pause bar", Source = Provenance.Stated, Required = true,
                                      State = wins ? CheckState.Met : CheckState.NotMet, Detail = "delta " + bar.Delta });
            ev.Checks.Add(Trend.BigWithWinner(bar, side));
            Trend.Exits(ev, ev.Zone.Price, c, p.DefaultRr, false);
            return ev;
        }
    }
}
