using System;
using System.Collections.Generic;
using System.Linq;

namespace FabioOrderflow.Core
{
    /// <summary>
    /// Everything about ONE closed candle that Laya needs to read it the way the Fabio skill reads the tape:
    /// the bar itself (effort vs result), its footprint extremes and big prints, where it sits against the zones,
    /// how price approached the nearest zone, the context (bias, value, VWAP, IB) and the engine's own checklist.
    /// Built by the engine when a bar closes; published on the bridge for Laya to review.
    /// </summary>
    public sealed class CandleCard
    {
        public int Seq;                      // chart bar index (monotonic)
        public DateTime Time;                // bar open, exchange time
        public DateTime PublishedUtc;        // when the bridge got the closed candle (set by LayaBridge.PublishCandle)
        public DateTime Session;
        public decimal Open, High, Low, Close, Volume, Delta;
        public decimal DeltaVsAvg, RangeVsAvg, VolumeVsAvg;   // 1.0 = typical recent bar
        public decimal BodyFraction, ClosePosition;           // close position: 0 = at the low, 1 = at the high
        public int BigBuys = -1, BigSells = -1;
        public bool HasFlow = true;
        public string PathOfLeastResistance = "";   // "up" / "down" / "none" (deep effort reading over the last bars)
        public decimal PathRatio;                    // price per contract of aggression, up / down
        public bool InCompression;                   // the last SqueezeBars bars balance in a narrow range ("don't diddle in the middle")
        /// <summary>Switched-off models / zones whose rules are met (all rules met) on this candle: shown, never traded.</summary>
        public List<SetupEvaluation> Watch;
        /// <summary>Every evaluation of the switched-on models on this closed candle (for the signal history; not sent to Laya).</summary>
        public List<SetupEvaluation> Considered;
        /// <summary>"signal", "blocked: ..." when the best evaluation met every rule but a discipline rule held it back, or "".</summary>
        public string Gate = "";
        /// <summary>Closed in real time (false: rebuilt from replayed trades or history after a start). Set by the host.</summary>
        public bool? Live;
        /// <summary>Rebuilt from the history / live cache when the live feed started (a restart mid-session): on the tape and
        /// the chart for context, never a set-up, and not recorded again in the signal history.</summary>
        public bool FromHistory;
        // footprint
        public decimal BarPoc, MaxAskPrice, MaxAskVolume, MaxBidPrice, MaxBidVolume;
        public decimal BidShareAtLow, AskShareAtHigh;         // share of the bar's selling printed in the bottom rows / buying in the top rows
        public decimal DeltaAtHigh, DeltaAtLow;
        /// <summary>The bar's full footprint: bid (sellers hitting) and ask (buyers lifting) volume at every price.</summary>
        public PriceLevelVol[] Ladder;
        public decimal ImbalanceRatio = 3m;                   // [Assumed] diagonal imbalance threshold for the summary below
        // context
        public string Bias = "", BiasNote = "", Location = "", AuctionVs3Month = "";
        public decimal PriorPoc, PriorVah, PriorVal, Vwap, VwapSd, IbHigh, IbLow;
        public decimal DevPoc, DevVah, DevVal, SessionCvd;
        public int SessionCvdMissing;                         // candles of the session without order flow so far (see MarketMap.CvdNote)
        public string NearestZone = ""; public decimal NearestZonePrice; public string NearestZoneSide = ""; public decimal NearestZoneTicks;   // nearest TRADE zone
        public string NearestLevel = ""; public decimal NearestLevelPrice;                                                                   // nearest level of any kind
        public string ApproachState = ""; public decimal ApproachEfficiency;
        public bool EngineSignal;            // the engine fired a set-up on this candle
        /// <summary>The set-ups the engine fired on this candle (side, model, entry, stop, target, ticket): drawn on the chart.</summary>
        public List<SetupEvaluation> Signals;
        public SetupEvaluation Checklist;    // engine checklist of the most relevant zone at this candle

        /// <summary>Order book around price at the candle's close (live only; null when ATAS sends no market depth).</summary>
        public LiquiditySnapshot Liquidity;
        /// <summary>Absorption on this candle (BattleOfOrders.IsAbsorption at each trade zone): Side = the side the zone trades.</summary>
        public List<AbsorptionMark> Absorption = new List<AbsorptionMark>();
        /// <summary>Live only: every big trade of this candle (price, size, aggressor "B" bought at the offer / "A" sold at the bid).</summary>
        public List<object[]> BigTrades;
        public int BigTradeMin;            // the big-trade filter (contracts) that applied on this candle, live only

        public Dictionary<string, object> ToJson(bool withChecklist = true)
        {
            var d = new Dictionary<string, object>
            {
                { "seq", Seq }, { "time", Time }, { "session", Session.ToString("yyyy-MM-dd") },
                { "published_utc", PublishedUtc == default(DateTime) ? null : (object)PublishedUtc },
                { "bar", new Dictionary<string, object> {
                    { "open", Open }, { "high", High }, { "low", Low }, { "close", Close }, { "volume", Volume }, { "delta", Delta },
                    { "delta_vs_avg", R(DeltaVsAvg) }, { "range_vs_avg", R(RangeVsAvg) }, { "volume_vs_avg", R(VolumeVsAvg) },
                    { "body_fraction", R(BodyFraction) }, { "close_position", R(ClosePosition) },
                    { "big_buys", BigBuys < 0 ? null : (object)BigBuys }, { "big_sells", BigSells < 0 ? null : (object)BigSells } } },
                { "footprint", new Dictionary<string, object> {
                    { "bar_poc", BarPoc }, { "max_ask", new Dictionary<string, object> { { "price", MaxAskPrice }, { "volume", R(MaxAskVolume) } } },
                    { "max_bid", new Dictionary<string, object> { { "price", MaxBidPrice }, { "volume", R(MaxBidVolume) } } },
                    { "bid_share_at_low", R(BidShareAtLow) }, { "ask_share_at_high", R(AskShareAtHigh) },
                    { "delta_at_high", R(DeltaAtHigh) }, { "delta_at_low", R(DeltaAtLow) } } },
                { "context", new Dictionary<string, object> {
                    { "bias", Bias }, { "bias_note", BiasNote }, { "vs_3_month_value", AuctionVs3Month }, { "location_vs_prior_value", Location },
                    { "prior_poc", PriorPoc }, { "prior_vah", PriorVah }, { "prior_val", PriorVal },
                    { "vwap", R(Vwap) }, { "price_vs_vwap", Vwap <= 0 ? "" : Close >= Vwap ? "above" : "below" },
                    { "vwap_sd", R(VwapSd) }, { "vwap_position_sd", VwapSd > 0 ? R((Close - Vwap) / VwapSd) : 0m },
                    { "developing_poc", DevPoc }, { "developing_vah", DevVah }, { "developing_val", DevVal },
                    { "session_cumulative_delta", R(SessionCvd) },
                    { "ib_high", IbHigh }, { "ib_low", IbLow },
                    { "nearest_zone", NearestZone }, { "nearest_zone_price", NearestZonePrice }, { "nearest_zone_trade_side", NearestZoneSide },
                    { "distance_to_zone_ticks", R(NearestZoneTicks) },
                    { "nearest_level", NearestLevel }, { "nearest_level_price", NearestLevelPrice },
                    { "approach", ApproachState }, { "approach_efficiency", R(ApproachEfficiency) },
                    { "path_of_least_resistance", PathOfLeastResistance }, { "path_efficiency_up_vs_down", R(PathRatio) },
                    { "in_compression", InCompression } } },
                { "engine_signal", EngineSignal }
            };
            if (SessionCvdMissing > 0) ((Dictionary<string, object>)d["context"])["session_cvd_note"] = MarketMap.CvdNote(SessionCvdMissing);
            if (Signals != null && Signals.Count > 0)
                d["engine_setups"] = Signals.Select(x => (object)new Dictionary<string, object>
                {
                    { "ticket", x.TicketId ?? "" }, { "model", x.Model }, { "tag", x.Tag }, { "side", x.Side.ToString() },
                    { "zone", x.Zone == null ? "" : x.Zone.Label }, { "zone_price", x.Zone == null ? 0m : x.Zone.Price },
                    { "entry", x.Entry }, { "stop", x.Stop }, { "target", x.Target }, { "rr", R(x.Rr) }
                }).ToList();
            if (!HasFlow) d["order_flow"] = "none: history candle built from 1-minute bars; delta, footprint and big trades are unknown (not balanced)";
            if (FromHistory) d["from_history"] = "rebuilt from the history when the feed started: closed before this run, not in real time";
            if (withChecklist && Checklist != null)
                d["engine_checklist"] = new Dictionary<string, object>
                {
                    { "model", Checklist.Model }, { "tag", Checklist.Tag }, { "side", Checklist.Side.ToString() },
                    { "required_met", Checklist.RequiredMetCount }, { "required_total", Checklist.RequiredCount },
                    { "confluence_met", Checklist.ConfluenceMet }, { "confluence_total", Checklist.ConfluenceCount },
                    { "checks", Checklist.Checks.Select(c => (object)(c.State == CheckState.Met ? "[x] " : c.State == CheckState.NotMet ? "[ ] " : "[?] ") + c.Name + (string.IsNullOrEmpty(c.Detail) ? "" : " - " + c.Detail)).ToList() }
                };
            if (Watch != null && Watch.Count > 0)
                d["model_watch"] = Watch.Select(w => (object)new Dictionary<string, object>
                {
                    { "model", w.Model }, { "tag", w.Tag }, { "side", w.Side.ToString() }, { "level", w.Zone == null ? 0 : w.Zone.Price },
                    { "status", "all rules met" },
                    { "entry", w.Entry }, { "stop", w.Stop }, { "target", w.Target }, { "rr", R(w.Rr) },
                    { "traded", false }, { "note", "switched off in the engine until backtested; your read decides" }
                }).ToList();
            if (Liquidity != null) d["liquidity"] = Liquidity.ToJson();
            if (BigTrades != null)
            {
                d["big_trades"] = BigTrades.OrderByDescending(x => (decimal)x[1]).Take(30)
                    .Select(x => (object)new List<object> { x[0], x[1], x[2] }).ToList();
                if (BigTradeMin > 0) d["big_trade_min"] = BigTradeMin;      // the filter on this candle (raised after a busy one)
            }
            d["absorption"] = Absorption.Select(x => (object)new Dictionary<string, object>
            {
                { "trade_side", x.Side.ToString() }, { "absorbed", x.Side == Side.Long ? "sellers" : "buyers" },
                { "zone", x.Zone }, { "price", x.Price }, { "delta_vs_avg", R(x.DeltaVsAvg) }
            }).ToList();
            if (Ladder != null && Ladder.Length > 0) d["footprint_ladder"] = LadderJson();
            return d;
        }

        /// <summary>
        /// Rows from the high to the low: [price, bid, ask, delta], at most 48 rows (wider bars are grouped by a few ticks),
        /// plus diagonal imbalances (ask at a price vs bid one tick lower, and the mirror) of at least ImbalanceRatio and
        /// the runs of 3 or more stacked ones. Raw data for Laya's footprint read; the ratio is an Assumed convention.
        /// </summary>
        public Dictionary<string, object> LadderJson()
        {
            var rows = Ladder.OrderByDescending(l => l.Price).ToList();
            decimal tick = rows.Count > 1 ? rows.Zip(rows.Skip(1), (a, b) => a.Price - b.Price).Where(x => x > 0).DefaultIfEmpty(0.25m).Min() : 0.25m;
            var bid = rows.ToDictionary(l => l.Price, l => l.Bid);
            var buyImb = new List<decimal>(); var sellImb = new List<decimal>();
            var ask = rows.ToDictionary(l => l.Price, l => l.Ask);
            decimal hiP = rows[0].Price, loP = rows[rows.Count - 1].Price;
            // diagonal: the offer lifted at a price against the bid hit one tick lower (buy), the bid hit against the offer
            // lifted one tick higher (sell). A price inside the candle with no trade counts as 0; the price below the low
            // and above the high are not compared (nothing can trade there, so the candle's ends are not imbalances by default)
            foreach (var l in rows)
            {
                decimal below, above;
                if (l.Price - tick >= loP) { bid.TryGetValue(l.Price - tick, out below); if (l.Ask > 0 && l.Ask >= ImbalanceRatio * Math.Max(below, 1)) buyImb.Add(l.Price); }
                if (l.Price + tick <= hiP) { ask.TryGetValue(l.Price + tick, out above); if (l.Bid > 0 && l.Bid >= ImbalanceRatio * Math.Max(above, 1)) sellImb.Add(l.Price); }
            }
            int group = Math.Max(1, (int)Math.Ceiling(rows.Count / 48.0));
            var outRows = new List<object>();
            for (int i = 0; i < rows.Count; i += group)
            {
                var g = rows.Skip(i).Take(group).ToList();
                decimal b = g.Sum(x => x.Bid), a = g.Sum(x => x.Ask);
                outRows.Add(new List<object> { g[0].Price, b, a, a - b });
            }
            return new Dictionary<string, object>
            {
                { "rows_high_to_low", outRows }, { "ticks_per_row", group },
                { "buy_imbalances", buyImb }, { "sell_imbalances", sellImb },
                { "stacked_buy_imbalances", Stacked(buyImb, tick) }, { "stacked_sell_imbalances", Stacked(sellImb, tick) },
                { "imbalance_ratio", ImbalanceRatio }
            };
        }

        private static List<object> Stacked(List<decimal> prices, decimal tick)
        {
            var res = new List<object>();
            var p = prices.OrderBy(x => x).ToList();
            int start = 0;
            for (int i = 1; i <= p.Count; i++)
            {
                if (i < p.Count && p[i] - p[i - 1] == tick) continue;
                if (i - start >= 3) res.Add(new List<object> { p[start], p[i - 1] });
                start = i;
            }
            return res;
        }

        private static decimal R(decimal v) { return decimal.Round(v, 2); }

        /// <summary>Footprint summary of one bar.</summary>
        public static void FillFootprint(CandleCard c, Bar b, PriceLevelVol[] levels, FabioParams p)
        {
            if (levels == null || levels.Length == 0) return;
            c.Ladder = levels;
            decimal edge = p.FootprintEdgeTicks * p.TickSize, maxVol = -1, bidLow = 0, bidAll = 0, askHigh = 0, askAll = 0;
            c.MaxAskVolume = -1; c.MaxBidVolume = -1;
            foreach (var l in levels)
            {
                decimal v = l.Bid + l.Ask;
                if (v > maxVol) { maxVol = v; c.BarPoc = l.Price; }
                if (l.Ask > c.MaxAskVolume) { c.MaxAskVolume = l.Ask; c.MaxAskPrice = l.Price; }
                if (l.Bid > c.MaxBidVolume) { c.MaxBidVolume = l.Bid; c.MaxBidPrice = l.Price; }
                bidAll += l.Bid; askAll += l.Ask;
                if (l.Price <= b.Low + edge) { bidLow += l.Bid; c.DeltaAtLow += l.Ask - l.Bid; }
                if (l.Price >= b.High - edge) { askHigh += l.Ask; c.DeltaAtHigh += l.Ask - l.Bid; }
            }
            c.BidShareAtLow = bidAll > 0 ? bidLow / bidAll : 0;
            c.AskShareAtHigh = askAll > 0 ? askHigh / askAll : 0;
        }
    }

    /// <summary>One absorption read on a candle: the zone, and the side a trade there would take (Long = sellers absorbed).</summary>
    public sealed class AbsorptionMark
    {
        public Side Side;
        public decimal Price, DeltaVsAvg;
        public string Zone = "";
    }
}
