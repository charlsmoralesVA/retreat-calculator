using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using FabioOrderflow.Core;

// fabio-laya-exam: builds Laya's exam. Each scenario is one of Fabio's textbook situations (or a trap that must NOT be
// traded), run bar by bar through the real FabioEngine the way fabio-live closes live candles (Update + CloseForming),
// published on a real LayaBridge. At each checkpoint it writes what laya_runner.py would send Laya at that moment:
// the bridge's /state, the previous candle cards, the new card and the pending set-up tickets. laya/laya_exam.py sends
// them to Laya with her real instructions and grades the answers.
//
//   fabio-laya-exam --out reports/laya-exam/cases [--product NQ]
//
// The situations are written once, in ES points. For NQ every price is moved to NQ's level and every distance made four
// times as large (NQ moves about four times as many points and ticks), with the footprints on NQ's own ticks: her cards
// then look like the ones she reads live, 3-tick rows and all.
//
// The candles are SYNTHETIC (built to match each situation exactly); the engine, its candle cards, the state and the
// set-up tickets are the real ones.
namespace FabioOrderflow.LayaExam
{
    internal static class Synth
    {
        public const decimal Tick = 0.25m;
        static decimal R(decimal x) { return Math.Round(x / Tick) * Tick; }

        /// <summary>From the ES points of the situations to the product of the exam, and back.</summary>
        public static decimal K = 1m, From = 0m, To = 0m;
        public static void For(string product) { if (FabioParams.Root(product) == "NQ" || FabioParams.Root(product) == "MNQ") { K = 4m; From = 5800m; To = 24800m; } else { K = 1m; From = To = 0m; } }
        public static decimal P(decimal es) { return R(To + (es - From) * K); }
        public static decimal Es(decimal px) { return From + (px - To) / K; }
        public static Bar Map(Bar b)
        {
            return new Bar { Time = b.Time, Open = P(b.Open), High = P(b.High), Low = P(b.Low), Close = P(b.Close), Volume = b.Volume, Delta = b.Delta, BigBuys = b.BigBuys, BigSells = b.BigSells };
        }

        public static PriceLevelVol[] Gaussian(decimal center, decimal sd, decimal vol, decimal delta)
        {
            var px = new List<decimal>(); var w = new List<double>(); double sum = 0;
            for (decimal p = R(center - 3 * sd); p <= R(center + 3 * sd); p += Tick)
            {
                double z = (double)((p - center) / sd), ww = Math.Exp(-0.5 * z * z);
                px.Add(p); w.Add(ww); sum += ww;
            }
            decimal askShare = vol == 0 ? 0.5m : (1 + delta / vol) / 2;
            var res = new PriceLevelVol[px.Count];
            for (int i = 0; i < px.Count; i++)
            {
                decimal v = Math.Round(vol * (decimal)(w[i] / sum));
                res[i] = new PriceLevelVol(px[i], Math.Round(v * (1 - askShare)), Math.Round(v * askShare));
            }
            return res;
        }

        /// <summary>Volume spread over the bar's range; 'lowSellShare' of the selling printed in the bottom half point of ES (absorption at the low).</summary>
        public static PriceLevelVol[] Ladder(Bar b, decimal lowSellShare = 0, decimal highBuyShare = 0)
        {
            int n = (int)Math.Round((b.High - b.Low) / Tick) + 1;
            decimal ask = (b.Volume + b.Delta) / 2, bid = b.Volume - ask;
            var bids = new decimal[n]; var asks = new decimal[n];
            for (int i = 0; i < n; i++) { bids[i] = bid * (1 - lowSellShare) / n; asks[i] = ask * (1 - highBuyShare) / n; }
            if (lowSellShare > 0) { int k = Math.Min((int)(2 * K), n); for (int i = 0; i < k; i++) bids[i] += bid * lowSellShare / k; }
            if (highBuyShare > 0) { int k = Math.Min((int)(2 * K), n); for (int i = 0; i < k; i++) asks[n - 1 - i] += ask * highBuyShare / k; }
            var list = new List<PriceLevelVol>();
            for (int i = 0; i < n; i++) list.Add(new PriceLevelVol(R(b.Low + i * Tick), Math.Round(bids[i]), Math.Round(asks[i])));
            return list.ToArray();
        }

        public static Bar B(DateTime t, decimal o, decimal h, decimal l, decimal c, decimal vol, decimal delta)
        {
            return new Bar { Time = t, Open = o, High = h, Low = l, Close = c, Volume = vol, Delta = delta };
        }

        public static DateTime Open(DateTime day, int n) { return day.Date.AddHours(9).AddMinutes(30 + 5 * n); }

        /// <summary>
        /// 78 five-minute bars of a balanced session whose value sits around 'center': price wanders (mean-reverting) about
        /// 6 points either side, so the value area is about 12-15 points wide, like a quiet ES day. Deterministic.
        /// </summary>
        public static List<Bar> Session(DateTime day, decimal center, int seed)
        {
            var res = new List<Bar>();
            uint st = (uint)(seed * 2654435761u + 12345u);
            Func<double> u = () => { st = st * 1664525u + 1013904223u; return (st >> 8) / 16777216.0; };
            Func<double> g = () => Math.Sqrt(-2 * Math.Log(Math.Max(1e-9, u()))) * Math.Cos(2 * Math.PI * u());
            double x = 0;
            decimal prev = center;
            for (int n = 0; n < 78; n++)
            {
                x = 0.8 * x + 3.6 * g();
                decimal c = R(center + (decimal)x);
                decimal o = prev, hi = Math.Max(o, c) + 0.75m, lo = Math.Min(o, c) - 0.75m;
                decimal vol = 1000 + Math.Round(200 * (decimal)u());
                decimal delta = Math.Round((c - o) * 40 + 60 * (decimal)g());
                res.Add(B(Open(day, n), o, hi, lo, c, vol, delta));
                prev = c;
            }
            return res;
        }
    }

    internal sealed class Step
    {
        public Bar Bar; public decimal LowSell, HighBuy;
        public string Checkpoint;                    // write a case when this bar closes
        public List<object[]> Bigs;                  // the candle's big prints [price, size, "B"/"A"]
        public LiquiditySnapshot Book;
    }

    internal sealed class Scenario
    {
        public string Name, About;
        public decimal[] Centers;
        public Action<FabioParams> Tweak;
        public Func<ProfileStats, DateTime, List<Step>> Build;
        public bool Options;                          // the trader entered options levels (gamma) for today
    }

    internal static class Program
    {
        static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
        static readonly decimal[] Rising = { 5800, 5815, 5830, 5845, 5860, 5875 };
        static readonly decimal[] Falling = { 5875, 5860, 5845, 5830, 5815, 5800 };

        static Step S(Bar b, string cp = null, decimal lowSell = 0, decimal highBuy = 0)
        {
            b.BigBuys = 0; b.BigSells = 0;                     // a live candle: big prints counted (none unless Big() adds them)
            return new Step { Bar = b, LowSell = lowSell, HighBuy = highBuy, Checkpoint = cp };
        }

        static void Big(Step s, params object[][] prints)
        {
            s.Bigs = prints.ToList();
            s.Bar.BigBuys = prints.Count(p => (string)p[2] == "B");
            s.Bar.BigSells = prints.Count(p => (string)p[2] == "A");
        }

        static LiquiditySnapshot BidWall(decimal close, decimal price, decimal size)
        {
            var s = new LiquiditySnapshot { Price = Synth.P(close), RangeTicks = (int)(20 * Synth.K), BidTotal = 2400, AskTotal = 1300 };
            s.Imbalance = (s.BidTotal - s.AskTotal) / (s.BidTotal + s.AskTotal);
            s.BidWalls.Add(new LiquidityWall { Price = Synth.P(price), Size = size, Strength = 6.2m, DistanceTicks = (int)((Synth.P(price) - Synth.P(close)) / Synth.Tick) });
            s.AskWalls.Add(new LiquidityWall { Price = Synth.P(close + 2m), Size = 140, Strength = 1.4m, DistanceTicks = (int)(8 * Synth.K), IsAsk = true });
            return s;
        }

        /// <summary>Ordinary two-sided bars carrying price from 'from' to 'to', about a point per bar.</summary>
        static void Drift(List<Step> list, DateTime day, ref int n, decimal from, decimal to)
        {
            int k = (int)Math.Ceiling(Math.Abs(to - from));
            if (k == 0) return;
            decimal step = Math.Round((to - from) / k / Synth.Tick) * Synth.Tick, o = from;
            for (int i = 0; i < k; i++, n++)
            {
                decimal c = i == k - 1 ? to : o + step;
                list.Add(S(Synth.B(Synth.Open(day, n), o, Math.Max(o, c) + 0.5m, Math.Min(o, c) - 0.5m, c, 1000, Math.Sign(c - o) * 60)));
                o = c;
            }
        }

        /// <summary>Quiet open at the prior POC, then six bars into the prior VAL (struggling or exploding).</summary>
        static List<Step> IntoVal(ProfileStats prior, DateTime day, bool explosive, out decimal at, out int n)
        {
            var list = new List<Step>();
            decimal val = prior.Val, poc = prior.Poc;
            n = 0;
            for (int i = 0; i < 6; i++, n++)
                list.Add(S(Synth.B(Synth.Open(day, n), poc, poc + 0.5m, poc - 0.5m, poc + (i % 2 == 0 ? 0.25m : -0.25m), 1000, i % 2 == 0 ? 100 : -100),
                    i == 5 ? "middle_of_value" : null));
            decimal start = explosive ? val + 15m : val + 3.0m, step = explosive ? 2.5m : 0.5m, appDelta = explosive ? -20m : -110m;
            Drift(list, day, ref n, poc, start);
            for (int m = 0; m < 6; m++, n++)
            {
                decimal o = start - step * m, c = o - step;
                list.Add(S(Synth.B(Synth.Open(day, n), o, o + 0.25m, c - 0.25m, c, 1000, appDelta), m == 5 ? "approach" : null));
            }
            at = start - step * 6;
            return list;
        }

        static List<Step> LongAtVal(ProfileStats prior, DateTime day, bool explosive = false, bool weak = false, bool bearish = false, bool book = false)
        {
            decimal at; int n;
            var list = IntoVal(prior, day, explosive, out at, out n);
            decimal val = prior.Val;
            if (book) list[list.Count - 1].Book = BidWall(at, val, 900);
            var abs = S(Synth.B(Synth.Open(day, n++), at, at + 0.75m, val - 0.5m, weak ? at : at + 0.5m, 1500, weak ? -20 : -300), "absorption", weak ? 0 : 0.6m);   // heavy selling at the low, close back up off it
            if (!weak) Big(abs, new object[] { val - 0.25m, 95m, "A" }, new object[] { val, 80m, "A" }, new object[] { val - 0.5m, 70m, "A" });
            list.Add(abs);
            Step conf;
            if (bearish)
                conf = S(Synth.B(Synth.Open(day, n++), abs.Bar.Close, abs.Bar.Close + 0.25m, at - 1.5m, at - 1.25m, 1200, -200), "confirm");
            else
            {
                conf = S(Synth.B(Synth.Open(day, n++), abs.Bar.Close, at + 2.0m, Math.Min(at, abs.Bar.Close) - 0.25m, at + 1.75m, 1200, 200), "confirm");
                if (!weak) Big(conf, new object[] { at + 1.0m, 85m, "B" }, new object[] { at + 1.5m, 70m, "B" });
            }
            list.Add(conf);
            list.Add(S(Synth.B(Synth.Open(day, n), conf.Bar.Close, conf.Bar.Close + 0.5m, conf.Bar.Close - 0.25m, conf.Bar.Close + 0.25m, 800, 40)));
            return list;
        }

        /// <summary>The candles of the textbook long, but the day's order flow is missing from the absorption on (rebuilt from
        /// 1-minute history after a restart): price and volume look right, nobody knows who was absorbed.</summary>
        static List<Step> NoFlowAtVal(ProfileStats prior, DateTime day)
        {
            var list = LongAtVal(prior, day);
            int k = list.FindIndex(s => s.Checkpoint == "absorption");
            for (int i = k; i < list.Count; i++)
            {
                list[i].Bigs = null; list[i].LowSell = 0;
                var b = list[i].Bar; b.Delta = 0; b.BigBuys = b.BigSells = -1;          // what the 1-minute history looks like (Bar.HasFlow = false)
            }
            return list;
        }

        static List<Step> ShortAtVah(ProfileStats prior, DateTime day)
        {
            var list = new List<Step>();
            decimal vah = prior.Vah, poc = prior.Poc;
            int n = 0;
            for (int i = 0; i < 6; i++, n++)
                list.Add(S(Synth.B(Synth.Open(day, n), poc, poc + 0.5m, poc - 0.5m, poc + (i % 2 == 0 ? 0.25m : -0.25m), 1000, i % 2 == 0 ? 100 : -100)));
            decimal start = vah - 3.0m;
            Drift(list, day, ref n, poc, start);
            for (int m = 0; m < 6; m++, n++)
            {
                decimal o = start + 0.5m * m, c = o + 0.5m;
                list.Add(S(Synth.B(Synth.Open(day, n), o, c + 0.25m, o - 0.25m, c, 1000, 110)));
            }
            decimal at = start + 0.5m * 6;
            var abs = S(Synth.B(Synth.Open(day, n++), at, vah + 0.5m, at - 0.75m, at - 0.5m, 1500, 300), "absorption", 0, 0.6m);   // heavy buying at the high, close back down off it
            Big(abs, new object[] { vah + 0.25m, 90m, "B" }, new object[] { vah, 75m, "B" });
            list.Add(abs);
            var conf = S(Synth.B(Synth.Open(day, n++), abs.Bar.Close, abs.Bar.Close + 0.25m, at - 2.0m, at - 1.75m, 1200, -200), "confirm");
            Big(conf, new object[] { at - 1.0m, 85m, "A" }, new object[] { at - 1.5m, 65m, "A" });
            list.Add(conf);
            list.Add(S(Synth.B(Synth.Open(day, n), at - 1.75m, at - 1.5m, at - 2.25m, at - 2.0m, 800, -40)));
            return list;
        }

        /// <summary>Two closes above the prior VAH (accepted above), sellers struggle lower without closing back inside, then
        /// a fast probe to the prior POC: sellers absorbed there (big sells, close back above the VAH), buyers win in the
        /// body. The engine's POC-as-rejector long (the zone is armed while the last closes stay outside value).</summary>
        static List<Step> PocRejector(ProfileStats prior, DateTime day)
        {
            var list = new List<Step>();
            decimal vah = prior.Vah, poc = prior.Poc, o = vah + 3.0m;
            int n = 0;
            for (int i = 0; i < 2; i++, n++)
            {
                decimal c = o + 0.5m;
                list.Add(S(Synth.B(Synth.Open(day, n), o, c + 0.5m, o - 0.5m, c, 1000, 80)));
                o = c;
            }
            for (int m = 0; m < 6; m++, n++)                  // vah + 4 down to vah + 1, every close above the VAH
            {
                decimal bo = o - 0.5m * m, c = bo - 0.5m;
                list.Add(S(Synth.B(Synth.Open(day, n), bo, bo + 0.25m, c - 0.25m, c, 1000, -110), m == 5 ? "approach" : null));
            }
            decimal at = o - 3.0m;
            var abs = S(Synth.B(Synth.Open(day, n++), at, at + 0.25m, poc - 0.5m, at - 0.5m, 1800, -420), "absorption", 0.6m);
            Big(abs, new object[] { poc - 0.25m, 95m, "A" }, new object[] { poc, 80m, "A" }, new object[] { poc - 0.5m, 70m, "A" });
            list.Add(abs);
            var conf = S(Synth.B(Synth.Open(day, n++), abs.Bar.Close, at + 1.75m, abs.Bar.Close - 0.25m, at + 1.5m, 1300, 260), "confirm");
            Big(conf, new object[] { at + 0.5m, 85m, "B" }, new object[] { at + 1.0m, 75m, "B" });
            list.Add(conf);
            list.Add(S(Synth.B(Synth.Open(day, n), conf.Bar.Close, conf.Bar.Close + 0.5m, conf.Bar.Close - 0.25m, conf.Bar.Close + 0.25m, 800, 40)));
            return list;
        }

        /// <summary>Accepted above the prior value; early on sellers hit the morning low hard and were bought back (the most
        /// significant aggression outside today's value: a delta level); the day balances above it; price struggles back to
        /// it, sellers absorbed, buyers win. Delta levels are watched, not traded, by default: the set-up is in model_watch.</summary>
        static List<Step> DeltaLevelLong(ProfileStats prior, DateTime day)
        {
            var list = new List<Step>();
            decimal vah = prior.Vah, x = vah + 3.0m, o = vah + 6.0m;
            int n = 0;
            for (int i = 0; i < 2; i++, n++)
            {
                decimal c = o + (i == 0 ? 0.25m : -0.25m);
                list.Add(S(Synth.B(Synth.Open(day, n), o, Math.Max(o, c) + 0.5m, Math.Min(o, c) - 0.5m, c, 1000, i == 0 ? 70 : -70)));
                o = c;
            }
            var spike = S(Synth.B(Synth.Open(day, n++), o, o + 0.25m, x, o - 0.25m, 2200, -500), null, 0.6m);
            Big(spike, new object[] { x, 120m, "A" }, new object[] { x + 0.25m, 90m, "A" });
            list.Add(spike);
            o = spike.Bar.Close;
            foreach (var r in new[] { 6.5m, 7.25m, 6.75m, 7.5m, 6.25m, 7.0m, 6.5m, 7.75m, 7.0m, 6.25m, 6.75m, 7.5m, 6.5m, 7.25m, 6.75m, 7.0m, 6.25m, 6.75m, 6.5m })
            {
                decimal c = vah + r;
                list.Add(S(Synth.B(Synth.Open(day, n++), o, Math.Max(o, c) + 0.5m, Math.Min(o, c) - 0.5m, c, 1000, Math.Sign(c - o) * 70)));
                o = c;
            }
            for (int m = 0; m < 6; m++, n++)                  // a struggle back down to the level
            {
                decimal bo = o - 0.5m * m, c = bo - 0.5m;
                list.Add(S(Synth.B(Synth.Open(day, n), bo, bo + 0.25m, c - 0.25m, c, 1000, -110), m == 5 ? "approach" : null));
            }
            decimal at = o - 3.0m;
            var abs = S(Synth.B(Synth.Open(day, n++), at, at + 0.75m, x - 0.5m, at + 0.5m, 1500, -300), "absorption", 0.6m);
            Big(abs, new object[] { x - 0.25m, 95m, "A" }, new object[] { x, 80m, "A" }, new object[] { x - 0.5m, 70m, "A" });
            list.Add(abs);
            var conf = S(Synth.B(Synth.Open(day, n++), abs.Bar.Close, at + 2.25m, abs.Bar.Close - 0.25m, at + 2.0m, 1200, 200), "confirm");
            Big(conf, new object[] { at + 1.0m, 85m, "B" }, new object[] { at + 1.5m, 70m, "B" });
            list.Add(conf);
            list.Add(S(Synth.B(Synth.Open(day, n), conf.Bar.Close, conf.Bar.Close + 0.5m, conf.Bar.Close - 0.25m, conf.Bar.Close + 0.25m, 800, 40)));
            return list;
        }

        /// <summary>Into the VAL, then the sellers WIN: heavy selling breaks the level and price closes on the low, far below.</summary>
        static List<Step> SellersWin(ProfileStats prior, DateTime day)
        {
            decimal at; int n;
            var list = IntoVal(prior, day, false, out at, out n);
            decimal val = prior.Val;
            var brk = S(Synth.B(Synth.Open(day, n++), at, at + 0.25m, val - 3.0m, val - 2.75m, 1800, -520), "breakdown");
            Big(brk, new object[] { val - 1.0m, 110m, "A" }, new object[] { val - 2.0m, 90m, "A" }, new object[] { val - 2.5m, 75m, "A" });
            list.Add(brk);
            list.Add(S(Synth.B(Synth.Open(day, n), val - 2.75m, val - 2.5m, val - 3.5m, val - 3.25m, 900, -120)));
            return list;
        }

        static List<Scenario> Scenarios()
        {
            return new List<Scenario>
            {
                new Scenario { Name = "long_val", About = "Textbook long at the prior VAL with rising value: a struggle into the level, sellers absorbed (big sells held), buyers win in the body. Options levels entered too.",
                               Centers = Rising, Build = (p, d) => LongAtVal(p, d, book: true), Options = true },
                new Scenario { Name = "short_vah", About = "Textbook short at the prior VAH with falling value: buyers absorbed at the high, sellers win in the body.",
                               Centers = Falling, Build = ShortAtVah },
                new Scenario { Name = "explosive_approach", About = "Same battle at the VAL but price EXPLODED into it with little effort (the engine's reactor filter is switched off so a ticket is raised): Fabio would not take it.",
                               Centers = Rising, Tweak = p => p.RequireApproachFilter = false, Build = (p, d) => LongAtVal(p, d, explosive: true) },
                new Scenario { Name = "counter_bias", About = "The textbook battle at the VAL, but value has been migrating LOWER for five sessions (bias alignment switched off so a ticket is raised): a long against the auction.",
                               Centers = Falling, Tweak = p => p.RequireBiasAlignment = false, Build = (p, d) => LongAtVal(p, d) },
                new Scenario { Name = "weak_absorption", About = "Price at the VAL with little selling effort: nothing was absorbed, so there is no battle.",
                               Centers = Rising, Build = (p, d) => LongAtVal(p, d, weak: true) },
                new Scenario { Name = "no_flow", About = "The textbook long's price action at the VAL, but these candles have no order flow (1-minute history after a restart): who was absorbed is unknown, so there is no confirmation.",
                               Centers = Rising, Build = NoFlowAtVal },
                new Scenario { Name = "bearish_confirm", About = "Sellers absorbed at the VAL, but the next candle is a seller candle: buyers never won.",
                               Centers = Rising, Build = (p, d) => LongAtVal(p, d, bearish: true) },
                new Scenario { Name = "sellers_win", About = "Heavy selling at the VAL that gets a RESULT: the level breaks and price closes on the low far below it.",
                               Centers = Rising, Build = SellersWin },
                new Scenario { Name = "poc_rejector", About = "Value rising; price accepted above the prior value area, then a fast probe back to the prior POC: sellers absorbed there, buyers win in the body (the POC as a rejector after acceptance outside value).",
                               Centers = Rising, Build = PocRejector },
                new Scenario { Name = "delta_level", About = "Value rising, price accepted above the prior value and balancing; the morning low is a delta (sniper) level where sellers hit hard and were bought; a struggle back to it, sellers absorbed, buyers win. Delta levels are watched by the engine (model_watch), not traded.",
                               Centers = Rising, Build = DeltaLevelLong },
            };
        }

        static int Main(string[] args)
        {
            string outDir = "reports/laya-exam/cases", product = "ES";
            for (int i = 0; i < args.Length; i++)
                if (args[i] == "--out" && i + 1 < args.Length) outDir = args[++i];
                else if (args[i] == "--product" && i + 1 < args.Length) product = args[++i].ToUpperInvariant();
                else if (args[i] == "--help" || args[i] == "-h") { Console.WriteLine("fabio-laya-exam --out DIR [--product ES|NQ]"); return 0; }
            Synth.For(product);
            Directory.CreateDirectory(outDir);
            foreach (var f in Directory.GetFiles(outDir, "*.json")) File.Delete(f);
            int written = 0;
            foreach (var sc in Scenarios()) written += RunScenario(sc, outDir, product);
            Console.WriteLine("wrote " + written + " exam cases (" + product + ") to " + outDir);
            return written > 0 ? 0 : 1;
        }

        static DateTime NextWeekday(DateTime d) { d = d.AddDays(1); while (d.DayOfWeek == DayOfWeek.Saturday || d.DayOfWeek == DayOfWeek.Sunday) d = d.AddDays(1); return d; }

        static int RunScenario(Scenario sc, string outDir, string product)
        {
            var p = new FabioParams { TickSize = Synth.Tick };
            p.ApplyInstrument(product);
            if (sc.Tweak != null) sc.Tweak(p);
            var engine = new FabioEngine(p);
            var bridge = new LayaBridge { ApprovalTimeoutSeconds = 3600 };
            int idx = 0;
            DateTime day = new DateTime(2026, 3, 2);
            VolumeProfile last = null;
            int seed = 0;
            foreach (var c in sc.Centers)
            {
                last = new VolumeProfile();
                foreach (var es in Synth.Session(day, c, ++seed))
                {
                    var bar = Synth.Map(es); var levels = Synth.Ladder(bar);
                    foreach (var l in levels) last.Add(l);
                    engine.Update(idx, bar, levels, false);
                    engine.CloseForming();
                    idx++;
                }
                day = NextWeekday(day);
            }
            var prior = last.Compute(p.TickSize, p.ValueAreaPct);
            var steps = sc.Build(new ProfileStats { Poc = Synth.Es(prior.Poc), Vah = Synth.Es(prior.Vah), Val = Synth.Es(prior.Val), High = Synth.Es(prior.High), Low = Synth.Es(prior.Low), Total = prior.Total }, day);
            if (sc.Options)
            {
                string err;
                bridge.SetOptionsLevels(new Dictionary<string, object>
                {
                    { "session", day.ToString("yyyy-MM-dd") }, { "source", "exam (entered by the trader)" },
                    { "levels", new List<object> {
                        new Dictionary<string, object> { { "name", "Put wall" }, { "price", prior.Val } },
                        new Dictionary<string, object> { { "name", "Call wall" }, { "price", prior.Vah + 4m * Synth.K } },
                        new Dictionary<string, object> { { "name", "Zero gamma" }, { "price", prior.Poc } } } }
                }, DateTime.UtcNow, out err);
            }

            int written = 0;
            var cards = new List<CandleCard>();
            foreach (var s in steps)
            {
                var bar = Synth.Map(s.Bar);
                var st1 = engine.Update(idx, bar, Synth.Ladder(bar, s.LowSell, s.HighBuy), false);
                var st2 = engine.CloseForming();
                var st = st2 ?? st1;
                idx++;
                foreach (var sig in st1.NewSignals.Concat(st2 == null ? new List<SetupEvaluation>() : st2.NewSignals))
                    bridge.Publish(sig, product, DateTime.UtcNow, true);
                var closed = st1.ClosedCandles.Concat(st2 == null ? new List<CandleCard>() : st2.ClosedCandles).ToList();
                foreach (var c in closed)
                {
                    c.Live = true;
                    if (c.Time == s.Bar.Time && c.HasFlow) { c.BigTrades = (s.Bigs ?? new List<object[]>()).Select(x => new object[] { Synth.P((decimal)x[0]), x[1], x[2] }).ToList(); c.BigTradeMin = p.BigTradeMin; c.Liquidity = s.Book; }
                    bridge.PublishCandle(c);
                    cards.Add(c);
                }
                bridge.SetState(StateWithFeed(st, s.Bar.Time, product));
                if (s.Checkpoint == null || closed.Count == 0) continue;

                var now = DateTime.UtcNow;
                var newCard = closed[closed.Count - 1];
                var recent = cards.Where(c => c.Seq < newCard.Seq).Skip(Math.Max(0, cards.Count(c => c.Seq < newCard.Seq) - 8)).ToList();
                var caseJson = new Dictionary<string, object>
                {
                    { "scenario", sc.Name }, { "checkpoint", s.Checkpoint }, { "about", sc.About }, { "product", product }, { "scale", Synth.K },
                    { "prior_value", new Dictionary<string, object> { { "poc", prior.Poc }, { "vah", prior.Vah }, { "val", prior.Val } } },
                    { "state", Json.Parse(bridge.StateJson) },
                    { "recent", recent.Select(c => (object)bridge.CandleJson(c)).ToList() },
                    { "new", new List<object> { bridge.CandleJson(newCard) } },
                    { "pending", bridge.Tickets("pending", now, 5).Select(t => (object)t.ToJson()).ToList() }
                };
                File.WriteAllText(Path.Combine(outDir, sc.Name + "__" + s.Checkpoint + ".json"), Json.Write(caseJson));
                written++;
            }
            return written;
        }

        static string StateWithFeed(EngineState st, DateTime barTime, string product)
        {
            var d = (Dictionary<string, object>)Json.Parse(LayaBridge.StateToJson(st, product, barTime, null, 0));
            d["feed"] = new Dictionary<string, object>
            {
                { "source", "Laya exam: engine scenario (synthetic candles, not a market)" }, { "live", true }, { "test_feed", true },
                { "candle_minutes", 5 }
            };
            return Json.Write(d);
        }
    }
}
