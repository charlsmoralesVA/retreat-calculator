using System;
using System.Collections.Generic;
using System.Linq;

namespace FabioOrderflow.Core
{
    /// <summary>
    /// Fabio's trend-day models, built from what the skill states:
    ///  * balanced vs trending models: once price has ACCEPTED outside the prior value area in the direction of the
    ///    bias, the market is trending; fading value edges is the balanced model, trading pullbacks is the trend model
    ///  * momentum trend model: quoted ~75 % win rate with ~1:1 reward [Stated]
    ///  * reload levels / delta (sniper) levels: in a swing, the most significant aggression of the leg counts even inside
    ///    value; an up leg's level is support for a reload long [Stated / Principle]
    ///  * trapped participants (reload vs rejection): one side aggresses into a fresh extreme, gets nothing, and is
    ///    trapped when the other side wins [Principle]
    ///  * every entry still needs the battle of orders on executed data: the other side wins in the body [Stated]
    /// The exact rules are in the skill's brain/04_models_and_entries.md (on the Mac). Every number here is a FabioParams
    /// setting tagged [Assumed] so it can be aligned with that chapter and tuned by the backtest.
    /// </summary>
    public static class Trend
    {
        /// <summary>Trend side: accepted outside the prior value area and the bias does not oppose it. None = balanced.</summary>
        public static Side TrendSide(ModelContext c)
        {
            if (c.Location == ValueLocation.AcceptedAbove && c.Bias != Bias.Bearish) return Side.Long;
            if (c.Location == ValueLocation.AcceptedBelow && c.Bias != Bias.Bullish) return Side.Short;
            return Side.None;
        }

        public static Check TrendCheck(ModelContext c, Side side)
        {
            var t = TrendSide(c);
            return new Check
            {
                Name = "Trending " + (side == Side.Long ? "up" : "down") + " (accepted outside prior value, with the bias)",
                Source = Provenance.Principle, Required = true,
                State = t == side ? CheckState.Met : CheckState.NotMet,
                Detail = "location " + c.Location + ", bias " + c.Bias
            };
        }

        public static BarStats Baseline(ModelContext c, int lookbackBars)
        {
            return BarStats.Rolling(c.Bars, Math.Max(0, c.Index - lookbackBars), c.P.StatsWindow);
        }

        public static bool StatsOk(BarStats s, FabioParams p)
        {
            return s.DeltaCount >= p.MinStatsBars && s.AvgAbsDelta > 0 && s.AvgRange > 0;
        }

        /// <summary>
        /// The reload level of the current trend leg: the price with the strongest aggression IN the trend's direction
        /// (buying in an up leg, selling in a down leg) between the leg's start and its extreme. Up leg = from the lowest
        /// low before the session high to the session high (mirror for down). Null while the leg is too short.
        /// </summary>
        public static Zone ReloadLevel(IReadOnlyList<Bar> bars, IReadOnlyList<PriceLevelVol[]> levels, int first, int last, Side trend, decimal price, FabioParams p)
        {
            if (trend == Side.None || last - first < 2) return null;
            int ext = first;
            for (int i = first; i <= last; i++)
                if (trend == Side.Long ? bars[i].High >= bars[ext].High : bars[i].Low <= bars[ext].Low) ext = i;
            int start = first;
            for (int i = first; i <= ext; i++)
                if (trend == Side.Long ? bars[i].Low <= bars[start].Low : bars[i].High >= bars[start].High) start = i;
            if (ext - start + 1 < p.ReloadMinLegBars) return null;
            var prof = new VolumeProfile();
            for (int i = start; i <= ext; i++)
            {
                if (!bars[i].HasFlow || levels == null || i >= levels.Count || levels[i] == null) return null;
                foreach (var l in levels[i]) prof.Add(l);
            }
            if (prof.IsEmpty) return null;
            decimal best = 0, px = 0;
            foreach (var x in prof.Prices)
            {
                decimal d = prof.DeltaAt(x) * (trend == Side.Long ? 1 : -1);
                if (d > best) { best = d; px = x; }
            }
            if (best <= 0 || (trend == Side.Long ? px >= price : px <= price)) return null;
            return new Zone
            {
                Kind = ZoneKind.ReloadLevel, Price = px, Candidate = trend, Source = Provenance.Principle,
                Label = string.Format("Reload level ({0} leg {1}-{2}, strongest {3} {4:0})", trend == Side.Long ? "up" : "down",
                    trend == Side.Long ? bars[start].Low : bars[start].High, trend == Side.Long ? bars[ext].High : bars[ext].Low,
                    trend == Side.Long ? "buying" : "selling", best)
            };
        }

        /// <summary>Stop beyond the extreme, target from the next level with at least MinRr, else rrDefault x risk.</summary>
        public static void Exits(SetupEvaluation ev, decimal extreme, ModelContext c, decimal rrDefault, bool fixedRr)
        {
            var p = c.P;
            decimal buffer = p.StopBufferTicks * p.TickSize;
            ev.Entry = c.Bars[c.Index].Close;
            ev.Stop = ev.Side == Side.Long ? extreme - buffer : extreme + buffer;
            decimal risk = ev.Side == Side.Long ? ev.Entry - ev.Stop : ev.Stop - ev.Entry;
            if (risk > 0)
            {
                decimal sgn = ev.Side == Side.Long ? 1 : -1;
                decimal target = ev.Entry + sgn * rrDefault * risk;
                if (!fixedRr && c.Zones != null)
                {
                    var next = c.Zones.Where(z => (z.Price - ev.Entry) * sgn > 0 && Math.Abs(z.Price - ev.Entry) / risk >= p.MinRr)
                                      .OrderBy(z => Math.Abs(z.Price - ev.Entry)).FirstOrDefault();
                    if (next != null) target = next.Price;
                }
                ev.Target = target;
                ev.Rr = Math.Abs(ev.Target - ev.Entry) / risk;
            }
            ev.Checks.Add(new Check
            {
                Name = "Stop beyond the extreme, R:R acceptable", Source = Provenance.Stated, Required = true,
                State = risk > 0 && ev.Rr >= p.MinRr ? CheckState.Met : CheckState.NotMet,
                Detail = risk > 0 ? string.Format("risk {0}, R:R {1:0.00}", risk, ev.Rr) : "entry on the wrong side of the stop"
            });
        }

        public static Check BigWithWinner(Bar bar, Side side)
        {
            int n = side == Side.Long ? bar.BigBuys : bar.BigSells;
            return new Check
            {
                Name = "Big trades with the winner", Source = Provenance.Stated, Required = false,
                State = n < 0 ? CheckState.Unknown : n >= 1 ? CheckState.Met : CheckState.NotMet,
                Detail = n < 0 ? "no trade data" : n + " prints"
            };
        }
    }

    /// <summary>
    /// Momentum trend model: in a trend, a short pullback that the other side does not push (little effort against the
    /// trend, price holds VWAP), then the trend side enters aggressively in the body and closes beyond the previous bar.
    /// Target ~1:1 as quoted for this model.
    /// </summary>
    public sealed class MomentumTrendModel : SetupModel
    {
        public override string Name { get { return "MomentumTrend"; } }
        public override string Description
        {
            get { return "Trend day: short pullback with little counter-effort, holding VWAP, then the trend side wins in the body; ~1:1 (SKILL.md: momentum model ~75% / ~1:1; pullback numbers Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableMomentumTrend; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableMomentumTrend = on; }
        public override string[] TunableSettings
        {
            get { return new[] { "MomPullbackBars", "MomMinPullbackRanges", "MomMaxPullbackEffort", "MomRequireVwapHold", "MomentumRr", "ConfirmDeltaMult", "MinBodyFraction" }; }
        }

        public override IEnumerable<SetupEvaluation> Evaluate(ModelContext c)
        {
            var side = Trend.TrendSide(c);
            if (side == Side.None) yield break;
            var ev = Build(c, side);
            if (ev != null) yield return ev;
        }

        public static SetupEvaluation Build(ModelContext c, Side side)
        {
            var p = c.P; var bars = c.Bars; int i = c.Index, first = c.SessionFirst;
            if (i - first < 2) return null;
            int s = side == Side.Long ? 1 : -1;
            // the trend extreme before this bar, and the pullback since it
            int ext = first;
            for (int k = first; k < i; k++) if (side == Side.Long ? bars[k].High >= bars[ext].High : bars[k].Low <= bars[ext].Low) ext = k;
            int nPull = i - 1 - ext;
            decimal pl = side == Side.Long ? decimal.MaxValue : decimal.MinValue; int plIdx = -1;
            for (int k = ext + 1; k <= i; k++)
            {
                decimal x = side == Side.Long ? bars[k].Low : bars[k].High;
                if (side == Side.Long ? x < pl : x > pl) { pl = x; plIdx = k; }
            }
            var stats = Trend.Baseline(c, p.MomPullbackBars + 2);
            bool statsOk = Trend.StatsOk(stats, p);
            var ev = new SetupEvaluation { Model = "MomentumTrend", Side = side, ConfirmIndex = i, AbsorbIndex = plIdx >= 0 ? plIdx : i };
            ev.Zone = new Zone { Kind = ZoneKind.TrendPullback, Price = plIdx >= 0 ? pl : bars[i].Close, Candidate = side, Source = Provenance.Principle,
                                 Label = "Momentum pullback " + (side == Side.Long ? "low" : "high") };

            ev.Checks.Add(Trend.TrendCheck(c, side));

            decimal depth = plIdx < 0 ? 0 : side == Side.Long ? bars[ext].High - pl : pl - bars[ext].Low;
            bool pullOk = nPull >= 1 && nPull <= p.MomPullbackBars && statsOk && depth >= p.MomMinPullbackRanges * stats.AvgRange;
            ev.Checks.Add(new Check
            {
                Name = "Short pullback from the trend extreme", Source = Provenance.Assumed, Required = true,
                State = !statsOk ? CheckState.Unknown : pullOk ? CheckState.Met : CheckState.NotMet,
                Detail = string.Format("{0} bar(s), {1} points (needs 1-{2} bars, >= {3:0.##} x avg range)", nPull, depth, p.MomPullbackBars, p.MomMinPullbackRanges)
            });

            decimal counter = 0; bool flow = true;
            for (int k = ext + 1; k < i; k++) { flow &= bars[k].HasFlow; counter += Math.Max(0, -s * bars[k].Delta); }
            decimal effort = statsOk && nPull > 0 ? counter / (nPull * stats.AvgAbsDelta) : 0;
            ev.Checks.Add(new Check
            {
                Name = "Pullback without real aggression (little effort against the trend)", Source = Provenance.Principle, Required = true,
                State = !statsOk || !flow || nPull < 1 ? CheckState.Unknown : effort <= p.MomMaxPullbackEffort ? CheckState.Met : CheckState.NotMet,
                Detail = string.Format("counter-trend delta {0:0.00} x avg per bar (max {1:0.##})", effort, p.MomMaxPullbackEffort)
            });

            bool vwapOk = c.Vwap > 0 && plIdx >= 0 && (side == Side.Long ? pl >= c.Vwap : pl <= c.Vwap);
            ev.Checks.Add(new Check
            {
                Name = "Pullback holds VWAP", Source = Provenance.Assumed, Required = p.MomRequireVwapHold,
                State = c.Vwap <= 0 ? CheckState.Unknown : vwapOk ? CheckState.Met : CheckState.NotMet,
                Detail = string.Format("VWAP {0:0.00}", c.Vwap)
            });

            var bar = bars[i];
            bool wins = statsOk && BattleOfOrders.IsConfirmation(bar, bars[Math.Max(first, i - 1)], side, stats, p)
                        && (side == Side.Long ? bar.Close > bars[i - 1].High : bar.Close < bars[i - 1].Low);
            ev.Checks.Add(new Check
            {
                Name = "Trend side wins in the body and closes beyond the previous bar", Source = Provenance.Stated, Required = true,
                State = !statsOk ? CheckState.Unknown : wins ? CheckState.Met : CheckState.NotMet,
                Detail = "delta " + bar.Delta
            });
            ev.Checks.Add(Trend.BigWithWinner(bar, side));
            Trend.Exits(ev, pl == decimal.MaxValue || pl == decimal.MinValue ? bar.Close : pl, c, p.MomentumRr, true);
            return ev;
        }
    }

    /// <summary>
    /// Reload trend model: in a trend, price comes back to the reload level of the leg (its strongest aggression in the
    /// trend's direction) and the battle of orders there is won by the trend side (absorption, then confirmation).
    /// </summary>
    public sealed class ReloadTrendModel : SetupModel
    {
        public override string Name { get { return "ReloadTrend"; } }
        public override string Description
        {
            get { return "Trend day: retest of the leg's reload (delta) level, battle of orders won by the trend side (SKILL.md: delta level of a swing counts inside value; leg rule Principle)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableReloadTrend; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableReloadTrend = on; }
        public override string[] TunableSettings
        {
            get { return new[] { "ReloadMinLegBars", "ZoneToleranceTicks", "AbsorbDeltaMult", "MaxAbsorbProgress", "ConfirmDeltaMult", "DefaultRr" }; }
        }
        public override bool OwnsZone(Zone z) { return z.Kind == ZoneKind.ReloadLevel; }
        public override SetupEvaluation EvaluateZone(ModelContext c, Zone z)
        {
            var ev = SetupEvaluator.EvaluateZoneReaction(c.Bars, c.Index, c.SessionFirst, z, c.Bias, c.Zones, c.P, Name, c.Eval);
            ev.Checks.Insert(0, Trend.TrendCheck(c, z.Candidate));
            return ev;
        }
    }

    /// <summary>
    /// Trapped participants: one side pushes price to a fresh extreme with heavy aggression printed at that extreme, the
    /// extreme holds, and the other side then wins in the body and closes back through the trap bar's body, so the
    /// aggressors are underwater (rejection; in a trend the same read on a pullback extreme is the reload variant).
    /// </summary>
    public sealed class TrappedTradersModel : SetupModel
    {
        public override string Name { get { return "Trapped"; } }
        public override string Description
        {
            get { return "Aggression into a fresh extreme that gets nothing, then the other side wins through the trap bar's body (SKILL.md: trapped participants, reload vs rejection; numbers Assumed)."; }
        }
        public override bool IsEnabled(FabioParams p) { return p.EnableTrapped; }
        public override void SetEnabled(FabioParams p, bool on) { p.EnableTrapped = on; }
        public override string[] TunableSettings
        {
            get { return new[] { "TrapLookback", "AbsorbDeltaMult", "FootprintEdgeTicks", "FootprintEdgeShare", "ConfirmDeltaMult", "DefaultRr" }; }
        }

        public override IEnumerable<SetupEvaluation> Evaluate(ModelContext c)
        {
            foreach (var side in new[] { Side.Long, Side.Short })
            {
                var ev = Build(c, side);
                if (ev != null) yield return ev;
            }
        }

        /// <summary>side = the trade side (Long = sellers trapped at a fresh low).</summary>
        public static SetupEvaluation Build(ModelContext c, Side side)
        {
            var p = c.P; var bars = c.Bars; int i = c.Index, first = c.SessionFirst;
            var stats = BarStats.Rolling(bars, Math.Max(0, i - p.MaxConfirmBars - p.ApproachBars), p.StatsWindow);
            if (!Trend.StatsOk(stats, p)) return null;
            int a = -1;
            for (int k = i - 1; k >= Math.Max(first + 1, i - p.MaxConfirmBars); k--)
            {
                var b = bars[k];
                int from = Math.Max(first, k - p.TrapLookback);
                bool fresh = side == Side.Long ? b.Low < Enumerable.Range(from, k - from).Min(j => bars[j].Low)
                                               : b.High > Enumerable.Range(from, k - from).Max(j => bars[j].High);
                bool effort = side == Side.Long ? b.Delta <= -p.AbsorbDeltaMult * stats.AvgAbsDelta : b.Delta >= p.AbsorbDeltaMult * stats.AvgAbsDelta;
                if (fresh && effort && b.HasFlow) { a = k; break; }
            }
            if (a < 0) return null;            // nothing trapped: no checklist (keeps the engine's monitoring on real candidates)
            var t = bars[a];
            decimal extreme = side == Side.Long ? t.Low : t.High;
            var ev = new SetupEvaluation { Model = "Trapped", Side = side, AbsorbIndex = a, ConfirmIndex = i };
            ev.Zone = new Zone { Kind = ZoneKind.TrapExtreme, Price = extreme, Candidate = side, Source = Provenance.Principle,
                                 Label = (side == Side.Long ? "Sellers trapped at the low " : "Buyers trapped at the high ") + extreme };

            bool aligned = c.Bias == Bias.Neutral || (c.Bias == Bias.Bullish && side == Side.Long) || (c.Bias == Bias.Bearish && side == Side.Short);
            ev.Checks.Add(new Check { Name = "Bias supports " + side, Source = Provenance.Principle, Required = p.RequireBiasAlignment,
                                      State = aligned ? CheckState.Met : CheckState.NotMet, Detail = "bias " + c.Bias });
            ev.Checks.Add(new Check
            {
                Name = (side == Side.Long ? "Sellers" : "Buyers") + " aggressed into a fresh extreme", Source = Provenance.Principle, Required = true,
                State = CheckState.Met, Detail = string.Format("bar {0} delta {1} ({2:0.0} x avg)", a, t.Delta, Math.Abs(t.Delta) / stats.AvgAbsDelta)
            });
            // their heavy prints sit at the extreme (footprint)
            var fp = FootprintAtExtreme(c, a, side);
            ev.Checks.Add(fp);
            bool held = true;
            for (int k = a + 1; k <= i; k++) if (side == Side.Long ? bars[k].Low < extreme : bars[k].High > extreme) held = false;
            ev.Checks.Add(new Check { Name = "The extreme held", Source = Provenance.Principle, Required = true,
                                      State = held ? CheckState.Met : CheckState.NotMet, Detail = "extreme " + extreme });
            var bar = bars[i];
            decimal bodyEdge = side == Side.Long ? Math.Max(t.Open, t.Close) : Math.Min(t.Open, t.Close);
            bool through = side == Side.Long ? bar.Close > bodyEdge : bar.Close < bodyEdge;
            bool wins = BattleOfOrders.IsConfirmation(bar, t, side, stats, p) && through;
            ev.Checks.Add(new Check
            {
                Name = "Other side wins in the body, back through the trap bar's body (aggressors underwater)", Source = Provenance.Principle, Required = true,
                State = wins ? CheckState.Met : CheckState.NotMet, Detail = string.Format("close {0} vs trap body {1}, delta {2}", bar.Close, bodyEdge, bar.Delta)
            });
            ev.Checks.Add(Trend.BigWithWinner(bar, side));
            Trend.Exits(ev, extreme, c, p.DefaultRr, false);
            return ev;
        }

        private static Check FootprintAtExtreme(ModelContext c, int a, Side side)
        {
            var p = c.P;
            var chk = new Check { Name = "Footprint: trapped side's heavy prints at the extreme", Source = Provenance.Assumed, Required = true };
            var lv = c.Levels != null && a < c.Levels.Count ? c.Levels[a] : null;
            if (lv == null || lv.Length == 0) { chk.State = CheckState.Unknown; chk.Detail = "no footprint data"; return chk; }
            var t = c.Bars[a];
            decimal edge = p.FootprintEdgeTicks * p.TickSize, atEdge = 0, total = 0;
            foreach (var l in lv)
            {
                decimal aggr = side == Side.Long ? l.Bid : l.Ask;
                total += aggr;
                if (side == Side.Long ? l.Price <= t.Low + edge : l.Price >= t.High - edge) atEdge += aggr;
            }
            decimal share = total > 0 ? atEdge / total : 0;
            chk.State = share >= p.FootprintEdgeShare ? CheckState.Met : CheckState.NotMet;
            chk.Detail = string.Format("{0:P0} of the {1} at the {2}", share, side == Side.Long ? "selling" : "buying", side == Side.Long ? "low" : "high");
            return chk;
        }
    }
}
