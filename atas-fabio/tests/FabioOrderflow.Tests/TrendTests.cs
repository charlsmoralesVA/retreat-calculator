using System;
using System.Collections.Generic;
using System.Linq;
using FabioOrderflow.Core;

namespace FabioOrderflow.Tests
{
    /// <summary>Trend models (MomentumTrend, ReloadTrend, Trapped) and the composition zones: one case that fires, cases that must not.</summary>
    internal static class TrendTests
    {
        public static void Run()
        {
            T.Section("Trend models and composition zones");
            Momentum();
            Reload();
            Trapped();
            Composition();
            Registry();
            WatchOnCards();
            ModelMonitor();
        }

        static readonly DateTime T0 = new DateTime(2026, 12, 4, 9, 30, 0);

        static Bar B(int i, decimal o, decimal h, decimal l, decimal c, decimal delta)
        {
            return new Bar { Time = T0.AddMinutes(5 * i), Open = o, High = h, Low = l, Close = c, Volume = 1000, Delta = delta, BigBuys = 0, BigSells = 0 };
        }

        /// <summary>16 quiet bars: range 2, |delta| 100, highs at most 102.</summary>
        static List<Bar> Baseline()
        {
            var bars = new List<Bar>();
            for (int i = 0; i < 16; i++) bars.Add(B(i, 101, 102, 100, i % 2 == 0 ? 101.5m : 100.5m, i % 2 == 0 ? 100 : -100));
            return bars;
        }

        static ModelContext Ctx(List<Bar> bars, ValueLocation loc, Bias bias, decimal vwap, List<PriceLevelVol[]> levels = null)
        {
            return new ModelContext
            {
                Bars = bars, Levels = levels ?? bars.Select(b => new PriceLevelVol[0]).ToList(), Index = bars.Count - 1, SessionFirst = 0,
                Zones = new List<Zone>(), Bias = bias, P = new FabioParams(), Location = loc, Vwap = vwap, Closed = true,
                Price = bars[bars.Count - 1].Close
            };
        }

        static List<Bar> MomentumBars(decimal pullDelta, decimal confirmClose)
        {
            var bars = Baseline();
            bars.Add(B(10, 101.5m, 107, 101.25m, 106.75m, 300));
            bars.Add(B(11, 106.75m, 112, 106.5m, 111.75m, 300));      // trend extreme 112
            bars.Add(B(12, 111.75m, 111.75m, 110.75m, 111, pullDelta));  // pullback, 2 bars
            bars.Add(B(13, 111, 111.25m, 110.5m, 110.75m, pullDelta));
            bars.Add(B(14, 110.75m, Math.Max(confirmClose, 111) + 0.25m, 110.5m, confirmClose, 150)); // trend side wins
            return bars;
        }

        static void Momentum()
        {
            var ev = MomentumTrendModel.Build(Ctx(MomentumBars(-30, 112.5m), ValueLocation.AcceptedAbove, Bias.Bullish, 105), Side.Long);
            T.Eq(true, ev != null && ev.AllRequiredMet, "momentum long: trend, short weak pullback holding VWAP, trend side wins -> set-up");
            if (ev != null)
            {
                T.Eq(112.5m, ev.Entry, "momentum: entry at the close of the winning bar");
                T.Eq(110m, ev.Stop, "momentum: stop 2 ticks beyond the pullback low (110.5)");
                T.Eq(115m, ev.Target, "momentum: target 1:1 (the quoted reward for this model)");
                T.Eq("MomentumTrend", ev.Model, "momentum: named on the set-up");
            }
            var heavy = MomentumTrendModel.Build(Ctx(MomentumBars(-150, 112.5m), ValueLocation.AcceptedAbove, Bias.Bullish, 105), Side.Long);
            T.Eq(false, heavy.AllRequiredMet, "momentum: a pullback with heavy selling is not a momentum pullback");
            var noVwap = MomentumTrendModel.Build(Ctx(MomentumBars(-30, 112.5m), ValueLocation.AcceptedAbove, Bias.Bullish, 111), Side.Long);
            T.Eq(false, noVwap.AllRequiredMet, "momentum: a pullback below VWAP fails");
            var weak = MomentumTrendModel.Build(Ctx(MomentumBars(-30, 111), ValueLocation.AcceptedAbove, Bias.Bullish, 105), Side.Long);
            T.Eq(false, weak.AllRequiredMet, "momentum: no winning close beyond the previous bar, no set-up");
            var model = new MomentumTrendModel();
            T.Eq(0, model.Evaluate(Ctx(MomentumBars(-30, 112.5m), ValueLocation.Inside, Bias.Bullish, 105)).Count(), "momentum: balanced day (inside prior value) -> not evaluated");
            T.Eq(0, model.Evaluate(Ctx(MomentumBars(-30, 112.5m), ValueLocation.AcceptedAbove, Bias.Bearish, 105)).Count(), "momentum: acceptance above against a bearish bias is not a trend");
        }

        static void Reload()
        {
            // up leg 100 -> 112 with the strongest buying at 105; price now 108 on the pullback
            var bars = new List<Bar>();
            var levels = new List<PriceLevelVol[]>();
            decimal[] lows = { 100, 102, 104, 107, 110 };
            for (int i = 0; i < 5; i++)
            {
                bars.Add(B(i, lows[i], lows[i] + 2.5m, lows[i], lows[i] + 2.25m, 200));
                var lv = new List<PriceLevelVol>();
                for (decimal px = lows[i]; px <= lows[i] + 2.5m; px += 0.25m) lv.Add(new PriceLevelVol(px, 10, px == 105 ? 400 : 20));
                levels.Add(lv.ToArray());
            }
            bars.Add(B(5, 112, 112.25m, 108, 108.25m, -100));
            levels.Add(new[] { new PriceLevelVol(108, 50, 10) });
            var p = new FabioParams();
            var z = Trend.ReloadLevel(bars, levels, 0, 5, Side.Long, 108.25m, p);
            T.Eq(105m, z == null ? 0 : z.Price, "reload level = the strongest buying of the up leg (105)");
            T.Eq(ZoneKind.ReloadLevel, z == null ? ZoneKind.Vah : z.Kind, "reload level is its own zone kind");
            T.Eq(true, Trend.ReloadLevel(bars, levels, 0, 5, Side.None, 108.25m, p) == null, "no trend, no reload level");
            T.Eq(true, Trend.ReloadLevel(bars, levels, 0, 5, Side.Long, 104m, p) == null, "reload long level must be below price");
            var c = Ctx(bars, ValueLocation.AcceptedAbove, Bias.Bullish, 104, levels);
            var ev = new ReloadTrendModel().EvaluateZone(c, z);
            T.Eq(true, ev.Checks[0].Name.StartsWith("Trending up") && ev.Checks[0].State == CheckState.Met && ev.Checks[0].Required,
                "reload: the trend check comes first and is required");
            c.Location = ValueLocation.Inside;
            T.Eq(CheckState.NotMet, new ReloadTrendModel().EvaluateZone(c, z).Checks[0].State, "reload: no trend -> the trend check fails");
            T.Eq(true, new ReloadTrendModel().OwnsZone(z) && !new ZoneReactionModel().OwnsZone(z), "the reload level belongs to ReloadTrend only");
        }

        static List<PriceLevelVol[]> TrapLevels(List<Bar> bars)
        {
            var res = bars.Select(b => new PriceLevelVol[0]).ToList();
            var lv = new List<PriceLevelVol>();
            for (decimal px = 102; px <= 104; px += 0.25m) lv.Add(new PriceLevelVol(px, 10, px >= 103.5m ? 100 : 10));
            res[bars.Count - 2] = lv.ToArray();
            return res;
        }

        static void Trapped()
        {
            var bars = Baseline();
            bars.Add(B(10, 102, 104, 101.75m, 103.5m, 200));            // buyers push a fresh high, heavy at the top
            bars.Add(B(11, 103.5m, 103.75m, 101.25m, 101.5m, -150));    // sellers win, close under the trap body (102)
            var ev = TrappedTradersModel.Build(Ctx(bars, ValueLocation.Inside, Bias.Neutral, 101, TrapLevels(bars)), Side.Short);
            T.Eq(true, ev != null && ev.AllRequiredMet, "trapped buyers at a fresh high, sellers win back through the body -> short");
            if (ev != null)
            {
                T.Eq(104.5m, ev.Stop, "trapped: stop 2 ticks above the trapped high");
                T.Eq(95.5m, ev.Target, "trapped: no level in the way -> 1:2");
                T.Eq(bars.Count - 2, ev.AbsorbIndex, "trapped: the trap bar is recorded");
            }
            T.Eq(true, TrappedTradersModel.Build(Ctx(bars, ValueLocation.Inside, Bias.Neutral, 101, TrapLevels(bars)), Side.Long) == null,
                "trapped: no sellers trapped at a low -> no long checklist");
            var noFp = TrappedTradersModel.Build(Ctx(bars, ValueLocation.Inside, Bias.Neutral, 101), Side.Short);
            T.Eq(false, noFp.AllRequiredMet, "trapped: without the footprint at the extreme it is not confirmed");
            T.Eq(false, TrappedTradersModel.Build(Ctx(bars, ValueLocation.Inside, Bias.Bullish, 101, TrapLevels(bars)), Side.Short).AllRequiredMet,
                "trapped: against a bullish bias it is blocked (RequireBiasAlignment)");
            var broke = Baseline();
            broke.Add(B(10, 102, 104, 101.75m, 103.5m, 200));
            broke.Add(B(11, 103.5m, 104.5m, 101.25m, 101.5m, -150));   // went beyond the trapped high first
            T.Eq(false, TrappedTradersModel.Build(Ctx(broke, ValueLocation.Inside, Bias.Neutral, 101, TrapLevels(broke)), Side.Short).AllRequiredMet,
                "trapped: the extreme broke -> no set-up");
            var halfway = Baseline();
            halfway.Add(B(10, 102, 104, 101.75m, 103.5m, 200));
            halfway.Add(B(11, 103.5m, 103.75m, 102.25m, 102.5m, -150)); // not back under the trap body
            T.Eq(false, TrappedTradersModel.Build(Ctx(halfway, ValueLocation.Inside, Bias.Neutral, 101, TrapLevels(halfway)), Side.Short).AllRequiredMet,
                "trapped: the aggressors are not underwater yet -> no set-up");
        }

        static void Composition()
        {
            var comp = new ProfileStats { Vah = 6100, Val = 6000, Poc = 6050 };
            var inside = ZoneEngine.CompositionZones(comp, AuctionPosition.Inside);
            T.Eq(true, inside.Any(z => z.Kind == ZoneKind.CompVah && z.Candidate == Side.Short) && inside.Any(z => z.Kind == ZoneKind.CompVal && z.Candidate == Side.Long),
                "composition: inside the 3-month value, VAH is faded short and VAL long");
            var above = ZoneEngine.CompositionZones(comp, AuctionPosition.Above);
            T.Eq(true, above.Count == 1 && above[0].Kind == ZoneKind.CompVah && above[0].Candidate == Side.Long, "composition: accepted above -> VAH retest is a long");
            var below = ZoneEngine.CompositionZones(comp, AuctionPosition.Below);
            T.Eq(true, below.Count == 1 && below[0].Kind == ZoneKind.CompVal && below[0].Candidate == Side.Short, "composition: accepted below -> VAL retest is a short");
            T.Eq(0, ZoneEngine.CompositionZones(null, AuctionPosition.Inside).Count, "composition: not known yet -> no zones");
            T.Eq(true, new ZoneReactionModel().OwnsZone(inside[0]), "composition zones are traded with the zone battle of orders");
        }

        /// <summary>Full engine on the demo bar file (if built): switched-off models reach Laya's cards, never the set-ups.</summary>
        static void WatchOnCards()
        {
            var path = System.IO.Path.Combine(AppContext.BaseDirectory, "../../../../../data/DEMO.bars.gz");
            if (!System.IO.File.Exists(path)) { Console.WriteLine("  (skipped: run ./backtest.sh demo to build data/DEMO.bars.gz)"); return; }
            var p = new FabioParams();
            var s = BarFile.Load(path, false, p.RthStart, p.RthEnd, null, new DateTime(2023, 4, 1));
            var eng = new FabioEngine(p);
            int cards = 0, watched = 0, signals = 0; var models = new HashSet<string>(); var per = new Dictionary<string, int[]>();
            for (int i = 0; i < s.Bars.Count; i++)
            {
                var st = eng.Update(i, s.Bars[i], s.Levels[i], false);
                foreach (var c in st.ClosedCandles)
                {
                    cards++;
                    if (c.Watch != null && c.Watch.Count > 0) { watched++; foreach (var w in c.Watch) { models.Add(w.Model); int[] a; if (!per.TryGetValue(w.Model, out a)) per[w.Model] = a = new int[2]; a[w.AllRequiredMet ? 0 : 1]++; } }
                    if (c.ToJson().ContainsKey("model_watch") != (c.Watch != null && c.Watch.Count > 0)) { T.Expect(false, "model_watch in the card JSON"); return; }
                }
                foreach (var sg in st.NewSignals) { signals++; if (sg.Model != "ZoneReaction") { T.Expect(false, "a switched-off model produced a set-up: " + sg.Model); return; } }
            }
            Console.WriteLine(string.Format("  ({0} cards, {1} with model_watch: {2}; {3} set-ups)", cards, watched, string.Join(", ", per.OrderByDescending(kv => kv.Value[0] + kv.Value[1]).Select(kv => kv.Key + " " + kv.Value[0] + " met / " + kv.Value[1] + " waiting")), signals));
            T.Eq(true, watched > 0, "switched-off models appear on Laya's candle cards (model_watch)");
            T.Eq(true, models.Any(m => m == "MomentumTrend" || m == "ReloadTrend" || m == "Trapped"), "trend models are among them");
        }

        /// <summary>The models monitor (/state.models) agrees with the candle cards on every candle: what met its rules, the counts of the day, the engine's own set-ups.</summary>
        static void ModelMonitor()
        {
            var path = System.IO.Path.Combine(AppContext.BaseDirectory, "../../../../../data/DEMO.bars.gz");
            if (!System.IO.File.Exists(path)) { Console.WriteLine("  (skipped: run ./backtest.sh demo to build data/DEMO.bars.gz)"); return; }
            const string zones = "ZoneReaction (delta and 3-month levels)";
            var p = new FabioParams();
            var s = BarFile.Load(path, false, p.RthStart, p.RthEnd, null, new DateTime(2023, 4, 1));
            var eng = new FabioEngine(p);
            var met = new Dictionary<string, int>(); DateTime day = DateTime.MinValue, first = DateTime.MinValue;
            int candles = 0, readings = 0, metAll = 0, signals = 0; string wrong = null; EngineState st = null;
            for (int i = 0; i < s.Bars.Count && wrong == null; i++)
            {
                st = eng.Update(i, s.Bars[i], s.Levels[i], false);
                foreach (var c in st.ClosedCandles)
                {
                    candles++;
                    if (c.Session != day) { met.Clear(); day = c.Session; }
                    if (first == DateTime.MinValue) first = c.Session;
                    if (c.Session == first && st.Models.Count == 0) continue;               // the first session: no prior value area to trade from yet
                    if (st.ModelsAsOf != c.Time || st.ModelsSession != c.Session) { wrong = "as of " + st.ModelsAsOf + " for the " + c.Time + " candle"; break; }
                    if (st.Models.Count != ModelRegistry.All.Count() + 1) { wrong = st.Models.Count + " models on the monitor"; break; }
                    var card = new HashSet<string>((c.Watch ?? new List<SetupEvaluation>()).Where(w => w.AllRequiredMet).Select(w => w.Model == "ZoneReaction" ? zones : w.Model));
                    var mon = new HashSet<string>(st.Models.Where(m => !m.On && m.Best != null && m.Best.AllRequiredMet).Select(m => m.Model));
                    bool cut = c.Watch != null && c.Watch.Count >= 4;                       // the card lists at most four
                    if (!card.IsSubsetOf(mon) || (!cut && !mon.IsSubsetOf(card))) { wrong = c.Time + ": card " + string.Join(",", card) + " / monitor " + string.Join(",", mon); break; }
                    foreach (var m in mon) { int n; met.TryGetValue(m, out n); met[m] = n + 1; metAll++; }
                    foreach (var m in st.Models.Where(x => !x.On)) { int n; met.TryGetValue(m.Model, out n); if (n != m.MetToday) { wrong = c.Time + ": " + m.Model + " met " + m.MetToday + " today, the candles say " + n; break; } }
                    readings += st.Models.Count(m => m.Best != null);
                    foreach (var sg in st.NewSignals)
                    {
                        signals++; var own = st.Models.FirstOrDefault(m => m.On && m.Model == sg.Model);
                        if (own == null || own.MetToday == 0 || own.Best == null || !own.Best.AllRequiredMet) { wrong = c.Time + ": the engine's " + sg.Model + " set-up is not on the monitor"; break; }
                    }
                    if (wrong != null) break;
                }
            }
            T.Expect(wrong == null && metAll > 0 && signals > 0, string.Format("models monitor = the candle cards on {0} candles ({1} readings, {2} with all rules met, {3} engine set-ups){4}", candles, readings, metAll, signals, wrong == null ? "" : ": " + wrong));
            var js = LayaBridge.StateToJson(st, "ES", st.LastBarTime, null, 0);
            var models = (Json.Parse(js) as Dictionary<string, object>)["models"] as Dictionary<string, object>;
            var list = (models["list"] as List<object>).Cast<Dictionary<string, object>>().ToList();
            T.Expect(list.Count == st.Models.Count && list.All(m => m.ContainsKey("model") && m["on"] is bool && m.ContainsKey("met_today")) && list.Count(m => (bool)m["on"]) >= 1
                     && (string)models["session"] == st.ModelsSession.ToString("yyyy-MM-dd"), "/state carries every model with its switch, its count of today and the session it is from");
            T.Expect(list.Where(m => m.ContainsKey("rules")).All(m => Convert.ToInt32(m["rules_met"]) == Convert.ToInt32(m["rules"]) - (m.ContainsKey("missing") ? ((List<object>)m["missing"]).Count : 0)),
                     "each reading: rules met + missing = the rules it needs");
        }

        static void Registry()
        {
            var p = new FabioParams();
            T.Eq(false, p.EnableMomentumTrend || p.EnableReloadTrend || p.EnableTrapped || p.UseCompositionZones || p.UseDeltaLevels,
                "new models and zones start switched off until backtested (MODELS_GUIDE rule 3)");
            T.Eq(true, p.ShadowModels, "watch mode is on: Laya sees switched-off models whose rules are met");
            foreach (var n in new[] { "MomentumTrend", "ReloadTrend", "Trapped" })
                T.Eq(true, ModelRegistry.Find(n) != null, "registered for the backtest: " + n);
            var only = ModelRegistry.Only(p, ModelRegistry.Find("MomentumTrend"));
            T.Eq(true, only.EnableMomentumTrend && !only.EnableZoneReaction, "a model can be backtested alone");
            T.Eq(null, BarBacktest.ApplySettingsLine(p, "EnableReloadTrend=true;UseCompositionZones=true;MomentumRr=1.2"), "settings line switches them on");
            T.Eq(true, p.EnableReloadTrend && p.UseCompositionZones && p.MomentumRr == 1.2m, "settings applied");
        }
    }
}
