using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace FabioOrderflow.Core
{
    /// <summary>
    /// fabio-live's start: the history file (e.g. IB 1-minute bars, refreshed at each start) and the live cache (candles
    /// it recorded itself, with the real footprint and delta) put together as one series on ONE contract's prices.
    ///  * Each file is already back-adjusted to its own last contract (BarFile.Load). When they end on different
    ///    contracts (a roll happened while the Mac was off, or the history was not refreshed), the older one is moved
    ///    by the roll offset(s) the other file measured, and the start continues on the newer contract.
    ///  * The cache's candles win; history fills every window the cache does not cover (before it, after it, and the
    ///    days in between when the Mac was off), so the prior sessions are complete.
    /// </summary>
    public static class HistoryMerge
    {
        public sealed class Outcome
        {
            public readonly List<AggBar> Bars = new List<AggBar>();
            /// <summary>The contract to start from (the newer of the two files' last contracts).</summary>
            public string Seed;
            /// <summary>Rolls the cache missed: append to the cache file so its next load is on the same prices.</summary>
            public readonly List<RollEvent> CacheRolls = new List<RollEvent>();
            public decimal HistoryShift, CacheShift;
            public int FromHistory, FromCache;
            /// <summary>Set when the two files could not be put on one contract's prices.</summary>
            public string Note = "";
            /// <summary>What was done, for the log.</summary>
            public string Log = "";
        }

        /// <summary>Sum of the roll offsets from contract `from` to contract `to` along the rolls given; null if no chain.</summary>
        public static decimal? Chain(string from, string to, IEnumerable<RollEvent> rolls, List<RollEvent> path = null)
        {
            if (string.IsNullOrEmpty(from) || string.IsNullOrEmpty(to)) return null;
            if (from == to) return 0m;
            var ordered = rolls.OrderBy(r => r.TradingDate).ToList();
            var seen = new HashSet<string>();
            decimal sum = 0; string cur = from;
            while (cur != to)
            {
                if (!seen.Add(cur)) return null;
                var r = ordered.FirstOrDefault(x => x.OldSymbol == cur);
                if (r == null) return null;
                sum += r.Offset; if (path != null) path.Add(r);
                cur = r.NewSymbol;
            }
            return sum;
        }

        /// <summary>
        /// The contract month of a futures symbol (ESZ6, NQH27): year*12+month, the year's last digit(s) read as the
        /// nearest year to `now`. Null if the symbol does not end in a month code and a year.
        /// </summary>
        public static int? ContractMonth(string sym, DateTime now)
        {
            if (string.IsNullOrEmpty(sym) || sym.IndexOf('-') >= 0 || sym.IndexOf(' ') >= 0) return null;   // spreads are not a month
            int i = sym.Length;
            while (i > 0 && char.IsDigit(sym[i - 1])) i--;
            if (i == sym.Length || i < 1 || sym.Length - i > 2) return null;
            int m = "FGHJKMNQUVXZ".IndexOf(char.ToUpperInvariant(sym[i - 1]));
            if (m < 0) return null;
            int digits = int.Parse(sym.Substring(i), CultureInfo.InvariantCulture), mod = sym.Length - i == 1 ? 10 : 100;
            int best = 0, bestGap = int.MaxValue;
            for (int y = now.Year - mod; y <= now.Year + mod; y++)
                if (y % mod == digits && Math.Abs(y - now.Year) < bestGap) { best = y; bestGap = Math.Abs(y - now.Year); }
            return best * 12 + m;
        }

        static void Shift(List<Bar> bars, List<PriceLevelVol[]> levels, decimal adj)
        {
            if (adj == 0) return;
            for (int k = 0; k < bars.Count; k++)
            {
                var b = bars[k]; b.Open += adj; b.High += adj; b.Low += adj; b.Close += adj;
                var lv = levels[k];
                for (int i = 0; i < lv.Length; i++) lv[i] = new PriceLevelVol(lv[i].Price + adj, lv[i].Bid, lv[i].Ask);
            }
        }

        static string Signed(decimal x) { return (x >= 0 ? "+" : "") + x.ToString(CultureInfo.InvariantCulture); }

        /// <param name="hist">the history file as loaded (or null)</param>
        /// <param name="histLast">its last contract (last bar's symbol, or last roll's new symbol)</param>
        /// <param name="cache">the live cache as loaded (or null)</param>
        /// <param name="cacheLast">its last contract</param>
        public static Outcome Merge(BarSeries hist, string histLast, BarSeries cache, string cacheLast, decimal tick, DateTime nowUtc)
        {
            var o = new Outcome();
            hist = hist ?? new BarSeries(); cache = cache ?? new BarSeries();
            bool hasH = hist.Bars.Count > 0, hasC = cache.Bars.Count > 0;
            o.Seed = hasC && !string.IsNullOrEmpty(cacheLast) ? cacheLast : histLast;
            if (string.IsNullOrEmpty(o.Seed)) o.Seed = cacheLast;

            if (hasH && hasC && !string.IsNullOrEmpty(histLast) && !string.IsNullOrEmpty(cacheLast) && histLast != cacheLast)
            {
                var path = new List<RollEvent>();
                decimal? toHist = Chain(cacheLast, histLast, hist.Rolls, path);
                decimal? toCache = toHist.HasValue ? null : Chain(histLast, cacheLast, cache.Rolls);
                if (toHist.HasValue)
                {
                    // the history has rolled past the cache's contract: the cache's candles move to the history's prices
                    o.CacheShift = Math.Round(toHist.Value / tick) * tick;
                    Shift(cache.Bars, cache.Levels, o.CacheShift);
                    o.Seed = histLast;
                    // the roll goes into the cache file from the end of its last candle (an exact time, not a trading date:
                    // a restart in the middle of a trading day appends new-contract candles of that same date after it),
                    // so its next load moves the old candles and none of the new ones
                    var from = cache.Last.AddMinutes(Math.Max(1, cache.Header.Minutes));
                    foreach (var r in path)
                        o.CacheRolls.Add(new RollEvent { TradingDate = BarFile.TradingDate(from), From = from, OldSymbol = r.OldSymbol, NewSymbol = r.NewSymbol, Offset = r.Offset, Method = "history:" + r.Method });
                    o.Log = string.Format(CultureInfo.InvariantCulture, "live cache ({0}) moved to {1}'s prices by {2} (roll{3} from the history file)",
                        cacheLast, histLast, Signed(o.CacheShift), path.Count > 1 ? "s" : "");
                }
                else if (toCache.HasValue)
                {
                    // the live feed rolled after the history was last written: the history moves to the cache's prices
                    o.HistoryShift = Math.Round(toCache.Value / tick) * tick;
                    Shift(hist.Bars, hist.Levels, o.HistoryShift);
                    o.Seed = cacheLast;
                    o.Log = string.Format(CultureInfo.InvariantCulture, "history ({0}) moved to {1}'s prices by {2} (roll from the live cache)",
                        histLast, cacheLast, Signed(o.HistoryShift));
                }
                else
                {
                    int? mh = ContractMonth(histLast, nowUtc), mc = ContractMonth(cacheLast, nowUtc);
                    o.Seed = mh.HasValue && mc.HasValue && mh.Value > mc.Value ? histLast : cacheLast;
                    o.Note = "history ends on " + histLast + " and the live cache on " + cacheLast + ", and neither file has the roll between them: "
                             + "older profiles may be off by the roll spread (update the history: laya/ib_history.py)";
                }
            }

            // the cache's candles, and history wherever the cache has none (minute by minute, so different bar sizes never overlap)
            int cm = Math.Max(1, cache.Header.Minutes), hm = Math.Max(1, hist.Header.Minutes);
            var covered = new HashSet<DateTime>();
            for (int i = 0; i < cache.Bars.Count; i++)
            {
                var t0 = cache.Bars[i].Time;
                for (int k = 0; k < cm; k++) covered.Add(t0.AddMinutes(k));
                o.Bars.Add(new AggBar { Bar = cache.Bars[i], Levels = cache.Levels[i] });
            }
            o.FromCache = cache.Bars.Count;
            for (int i = 0; i < hist.Bars.Count; i++)
            {
                var t0 = hist.Bars[i].Time;
                bool clash = false;
                for (int k = 0; k < hm && !clash; k++) clash = covered.Contains(t0.AddMinutes(k));
                if (clash) continue;
                o.Bars.Add(new AggBar { Bar = hist.Bars[i], Levels = hist.Levels[i] });
                o.FromHistory++;
            }
            o.Bars.Sort((x, y) => x.Bar.Time.CompareTo(y.Bar.Time));
            return o;
        }
    }
}
