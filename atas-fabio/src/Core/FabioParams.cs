using System;

namespace FabioOrderflow.Core
{
    public enum DeltaLevelMode { Balanced, Swing }

    /// <summary>
    /// All tunables in one place. Each default is tagged:
    ///   [Stated]    written in SKILL.md
    ///   [Principle] SKILL.md gives the idea, the number is mine
    ///   [Assumed]   not in SKILL.md; calibrate or replace once the reference files are available
    /// </summary>
    public sealed class FabioParams
    {
        // ---- instrument / session ----
        public decimal TickSize = 0.25m;

        /// <summary>
        /// The defaults in ticks (zone tolerance, stop buffer, footprint edge, ledge width) are sized for ES. NQ moves
        /// about 4 times as many ticks as ES for the same move (5-minute ranges of ~80-100 ticks vs ~20-25), so they
        /// are scaled by 4 for NQ / MNQ [Assumed], 2 for RTY / M2K. A micro contract's big-trade filter is 10 x the
        /// full-size one (the same money) [Assumed]; Fabio's ~60-75 contracts refer to the full-size contract, and the
        /// micro's tape is thin, so read the order flow of NQ even when you trade MNQ (the prices are the same).
        /// Only settings still at their default are changed, so --set / --settings values win. Returns the scale used.
        /// </summary>
        public decimal ApplyInstrument(string instrument)
        {
            string root = Root(instrument);
            decimal k = root == "NQ" || root == "MNQ" ? 4m : root == "RTY" || root == "M2K" ? 2m : 1m;
            var d = new FabioParams();
            if (k != 1m)
            {
                if (ZoneToleranceTicks == d.ZoneToleranceTicks) ZoneToleranceTicks = d.ZoneToleranceTicks * k;
                if (StopBufferTicks == d.StopBufferTicks) StopBufferTicks = d.StopBufferTicks * k;
                if (FootprintEdgeTicks == d.FootprintEdgeTicks) FootprintEdgeTicks = (int)(d.FootprintEdgeTicks * k);
                if (LedgeTicks == d.LedgeTicks) LedgeTicks = (int)(d.LedgeTicks * k);
            }
            if (FootprintRowTicks == d.FootprintRowTicks) FootprintRowTicks = root == "NQ" || root == "MNQ" ? 3 : k == 1m ? 1 : (int)k;
            if ((root == "MNQ" || root == "MES" || root == "M2K" || root == "MYM") && BigTradeMin == d.BigTradeMin) BigTradeMin = d.BigTradeMin * 10;
            return k;
        }

        /// <summary>Product root of a name like "NQ", "NQZ6", "MNQH7", "NQZ6.CME" (micros first).</summary>
        public static string Root(string instrument)
        {
            string u = (instrument ?? "").Trim().ToUpperInvariant();
            foreach (var r in new[] { "MNQ", "MES", "M2K", "MYM", "NQ", "ES", "RTY", "YM" }) if (u.StartsWith(r)) return r;
            return u;
        }
        public TimeSpan RthStart = new TimeSpan(9, 30, 0);   // [Stated] value areas come from the regular/cash session; the clock times are yours
        public TimeSpan RthEnd = new TimeSpan(16, 0, 0);
        public bool RthOnly = true;
        public TimeSpan LondonStart = new TimeSpan(3, 0, 0);   // [Assumed] London open in New York time; "London" = from here to the cash open

        // ---- profile ----
        public decimal ValueAreaPct = 0.70m;                 // [Assumed] standard 70% value area

        // ---- bias ----
        public int NarrativeSessions = 5;                    // [Stated] multi-session narrative, >= 5 sessions
        public int CompositionSessions = 60;                 // [Stated] 3-month composition, ~60 sessions
        public int AcceptanceBars = 2;                       // [Assumed] closes needed to call price "accepted"
        public bool StrictValueShift = false;                // [Assumed] false: both VA edges moved the same way; true: no overlap at all
        public bool RequireBiasAlignment = true;             // [Principle] "weigh the entry against the long-term auction"

        // ---- zones ----
        public decimal ZoneToleranceTicks = 6;               // [Assumed]
        public bool UseDeltaLevels = false;                  // [Principle] delta/sniper levels exist; selection rule is mine
        public DeltaLevelMode DeltaMode = DeltaLevelMode.Balanced; // [Stated] balanced: outside VA only; swing: most significant even inside

        // ---- big trades ----
        public int BigTradeMin = 60;                         // [Stated] ~60-75 contracts on the 5-minute chart
        public int MaxBigTradesPerBar = 3;                   // [Stated] more than ~3 per candle -> scale the filter up
        public decimal BigTradeScaleUp = 1.25m;              // [Assumed]
        /// <summary>[Assumed] One aggressor order sweeping the book prints once per price level (CME), and IB can split it further:
        /// prints with the same time stamp, the same aggressor and prices moving the aggressor's way by at most this many ticks
        /// a print are added up into one trade before the big-trade filter (like ATAS's cumulative trades). 0 = every print alone.</summary>
        public int SweepTicks = 8;
        public int EffortBigPrints = 0;                      // [Assumed] 0 = effort measured by delta only

        // ---- battle of orders ----
        public int StatsWindow = 20;                         // [Assumed]
        public int MinStatsBars = 5;                         // [Assumed]
        public int MaxConfirmBars = 3;                       // [Assumed] bars allowed between absorption and confirmation
        public decimal AbsorbDeltaMult = 1.25m;              // [Principle] "lots of effort": |delta| vs recent average
        public decimal MaxAbsorbProgress = 0.35m;            // [Principle] "no result": share of the range closed in the aggressor's favour
        public decimal ConfirmDeltaMult = 0.75m;             // [Principle] the other side "enters aggressively"
        public decimal MinBodyFraction = 0.50m;              // [Principle] "in the body of the candle"
        public bool RequireBreakAbsorbExtreme = false;       // [Assumed]
        public int FootprintEdgeTicks = 2;                   // [Assumed] rows at the bar's extreme for the footprint absorption read
        public decimal FootprintEdgeShare = 0.35m;           // [Assumed] share of the faded side's aggression printed there
        /// <summary>[Assumed] Ticks per footprint row (cells, candle POC, diagonal and stacked imbalances). 1 on ES; ApplyInstrument
        /// sets 3 on NQ / MNQ, the standard NQ row of DeepCharts (the platform Fabio works with): NQ trades a few contracts at
        /// each tick, so on single ticks a typical 5-minute candle shows dozens of 3:1 "imbalances" and several stacks by chance.</summary>
        public int FootprintRowTicks = 1;

        // ---- reactor approach filter ----
        public int ApproachBars = 6;                         // [Assumed]
        public decimal StruggleEff = 0.75m;                  // [Principle] little progress despite effort
        public decimal ExplosiveEff = 1.75m;                 // [Principle] exploded effortlessly into the level
        public bool RequireApproachFilter = true;            // [Principle]

        // ---- exits ----
        public decimal StopBufferTicks = 2;                  // [Stated] stop "just beyond the zone"; size is mine
        public decimal DefaultRr = 2.0m;                     // [Stated] commonly 1:2
        public decimal MinRr = 1.0m;                         // [Principle] momentum model is quoted ~1:1

        // ---- discipline ----
        public int MaxSignalsPerSession = 3;                 // [Principle] "not a machine gun"
        public int MinBarsBetweenSignals = 3;                // [Assumed]

        // ---- IVB (initial balance breakout) ----
        public bool EnableZoneReaction = true;               // the core model of SKILL.md (Models.cs); off only to test other models alone
        public bool EnableIvb = false;                       // [Assumed] model named in SKILL.md, rules are in references/deep-charts-models.md
        public int IbMinutes = 60;                           // [Assumed]

        // ---- composition (3-month) value edges as trade zones ----
        public bool UseCompositionZones = false;             // [Principle] the long-term auction flips at the composition VA; off until backtested
        // inside: 3-month VAH faded short, VAL long; accepted above / below: the edge retested from outside (last line of defense)

        // ---- trend models (TrendModels.cs). Off until backtested on real data (MODELS_GUIDE.md rule 3) ----
        public bool EnableMomentumTrend = false;
        public bool EnableReloadTrend = false;
        public bool EnableTrapped = false;
        public bool ShadowModels = true;                     // switched-off models still run and tell Laya when their rules are met (never traded)
        public int MomPullbackBars = 3;                      // [Assumed] a momentum pullback lasts 1-3 bars
        public decimal MomMinPullbackRanges = 0.5m;          // [Assumed] pullback depth >= 0.5 x the average bar range
        public decimal MomMaxPullbackEffort = 0.75m;         // [Principle] counter-trend delta per pullback bar <= 0.75 x average |delta|
        public bool MomRequireVwapHold = true;               // [Assumed] the pullback holds the session VWAP
        public decimal MomentumRr = 1.0m;                    // [Stated] momentum model quoted ~1:1 (~75% win)
        public int ReloadMinLegBars = 3;                     // [Assumed] a trend leg of at least 3 bars before its reload level counts
        public int TrapLookback = 6;                         // [Assumed] "fresh extreme" = beyond the last 6 bars

        // ---- locked-value, stair, gap (StructureModels.cs). Off until backtested and checked against brain/04 ----
        public bool EnableLockedValue = false;
        public bool EnableStair = false;
        public bool EnableGap = false;
        public int LockedAcceptBars = 2;                     // [Assumed] closes back inside prior value that lock it (same as AcceptanceBars)
        public int StairStepBars = 4;                        // [Assumed] bars that form one step (a small balance)
        public decimal StairMaxRangeMult = 1.5m;             // [Assumed] a step's whole range <= 1.5 x the average bar range
        public decimal StairMinAdvance = 1.0m;               // [Assumed] after the break, price advanced >= 1 x avg range beyond the step
        public decimal GapMinRanges = 1.0m;                  // [Assumed] a gap is >= 1 x the average bar range from the prior close
        public int GapWindowMinutes = 90;                    // [Assumed] the gap trade belongs to the first 90 minutes

        // ---- band squeeze, explosion rule, delta print, deep effort (DeepChartsModels.cs). Off until backtested ----
        public bool EnableBandSqueeze = false;
        public bool EnableExplosion = false;
        public bool EnableDeltaPrint = false;
        public bool EnableDeepEffort = false;
        public int SqueezeBars = 6;                          // [Assumed] bars in a compression
        public decimal SqueezeMaxRangeMult = 2.0m;           // [Assumed] their whole range <= 2 x the average single-bar range
        public decimal ExplosionRangeMult = 2.0m;            // [Assumed] explosion bar range >= 2 x average
        public decimal ExplosionDeltaMult = 1.5m;            // [Assumed] with delta >= 1.5 x average |delta| in its direction
        public int ExplosionBalanceBars = 4;                 // [Assumed] out of a balance of 4 bars
        public decimal DeltaPrintMult = 2.5m;                // [Assumed] a delta print is >= 2.5 x the average |delta|
        public int DeepEffortBars = 12;                      // [Assumed] window for the path of least resistance (stated on 40-range charts)
        public decimal DeepEffortRatio = 1.5m;               // [Assumed] one side moves price 1.5 x further per contract

        // ---- IVB Model 1 / Model 2 and volume ledge (IvbLedgeModels.cs). Off until backtested ----
        public bool EnableIvb1 = false;                      // [Stated] Model 1: profile-framed
        public bool EnableIvb2 = false;                      // [Stated] Model 2: orderflow-confirmed
        public decimal IvbProtection = 0.5m;                 // [Assumed] protection level: half the IB range back inside (the IB midpoint)
        public decimal IvbTargetExt = 1.0m;                  // [Assumed] statistical target: 1 IB range beyond the edge (quoted hit ~65-70%; size not stated)
        public bool EnableVolumeLedge = false;
        public int LedgeTicks = 4;                           // [Assumed] compare 4 ticks on each side of a price
        public decimal LedgeRatio = 2.5m;                    // [Assumed] the shelf side has >= 2.5 x the volume of the other side
    }
}
