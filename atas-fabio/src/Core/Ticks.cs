using System;
using System.Collections.Generic;

namespace FabioOrderflow.Core
{
    /// <summary>A big trade: one aggressor order (its prints added up), at the average price of its fills.</summary>
    public sealed class BigPrint
    {
        public DateTime Time;
        public decimal Price, Volume;
        public Side Side;
    }

    /// <summary>One executed trade. Aggressor: Long = buyer lifted the offer, Short = seller hit the bid, None = unknown.</summary>
    public sealed class Tick
    {
        public DateTime Time;
        public decimal Price, Volume;
        public Side Aggressor;
    }

    public sealed class AggBar
    {
        public Bar Bar;
        public PriceLevelVol[] Levels;
        public int BigMin;               // the big-trade filter that applied on this bar (it adapts after the bar closes)
    }

    /// <summary>
    /// Builds time bars with footprint levels (bid/ask volume per price), delta and big-trade counts from raw trades.
    /// This is what lets the engine run on real data outside ATAS.
    ///  * Unknown aggressor: tick rule (up-tick = buy, down-tick = sell, unchanged = previous side); if still unknown the
    ///    volume is split evenly (delta-neutral).
    ///  * Big trades: one aggressor order at or above the filter (SKILL.md: ~60-75 contracts on the 5-minute chart, no more
    ///    than ~3 per candle, otherwise the filter scales up). An order that sweeps the book prints once per price level, so
    ///    the prints with the same time stamp and the same (feed-given) aggressor, at prices moving the aggressor's way, are
    ///    added up first, like ATAS's cumulative trades. Exact with exchange time stamps (Databento: all fills of one order
    ///    share the match time); with IB it is the prints that arrive together. Prints without a feed aggressor stay alone.
    ///  * Bars only exist for windows that contain trades.
    /// </summary>
    public sealed class TickAggregator
    {
        private readonly FabioParams _p;
        private readonly int _minutes;
        public readonly BigTradeFilter Big;

        private bool _open;
        private DateTime _start;
        private decimal _o, _h, _l, _c, _vol, _delta;
        private int _bigBuy, _bigSell;
        private readonly SortedDictionary<decimal, decimal[]> _lv = new SortedDictionary<decimal, decimal[]>();
        private decimal _lastPrice;
        private bool _hasLast;
        private Side _lastSide = Side.None;
        // the aggressor order being added up (cumulative trade)
        private bool _cumOpen;
        private Side _cumSide;
        private DateTime _cumTime;
        private decimal _cumLast, _cumVol, _cumPv;
        private readonly List<BigPrint> _bigOut = new List<BigPrint>();

        public TickAggregator(FabioParams p, int barMinutes)
        {
            if (barMinutes <= 0) throw new ArgumentException("barMinutes must be positive");
            _p = p; _minutes = barMinutes; Big = new BigTradeFilter(p);
        }

        public DateTime WindowStart(DateTime t)
        {
            int m = (int)(t.TimeOfDay.TotalMinutes / _minutes) * _minutes;
            return t.Date.AddMinutes(m);
        }

        /// <summary>Returns the bar(s) completed by this tick (zero or one).</summary>
        public List<AggBar> Add(Tick t)
        {
            var done = new List<AggBar>();
            var ws = WindowStart(t.Time);
            if (_open && ws > _start) done.Add(CloseBar());
            if (!_open) Begin(ws);
            Apply(t);                       // an out-of-order tick is folded into the current bar
            return done;
        }

        /// <summary>The bar that is still forming (a copy), or null. Used by live feeds to show the candle as it builds.</summary>
        public AggBar Current()
        {
            if (!_open || _o == decimal.MinValue) return null;
            var levels = new PriceLevelVol[_lv.Count];
            int i = 0;
            foreach (var kv in _lv) levels[i++] = new PriceLevelVol(kv.Key, kv.Value[0], kv.Value[1]);
            int pb = _cumOpen && Big.IsBig(_cumVol) && _cumSide == Side.Long ? 1 : 0, ps = _cumOpen && Big.IsBig(_cumVol) && _cumSide == Side.Short ? 1 : 0;
            return new AggBar
            {
                Bar = new Bar { Time = _start, Open = _o, High = _h, Low = _l, Close = _c, Volume = _vol, Delta = _delta, BigBuys = _bigBuy + pb, BigSells = _bigSell + ps },
                Levels = levels
            };
        }

        /// <summary>The big trades completed since the last call (live feeds: the chart's bubbles), oldest first.</summary>
        public List<BigPrint> TakeBigTrades()
        {
            var r = new List<BigPrint>(_bigOut);
            _bigOut.Clear();
            return r;
        }

        /// <summary>Ends the order being added up (live feeds call it when no print came for a moment, so its bubble shows
        /// without waiting for the next trade).</summary>
        public void SealPending()
        {
            if (!_cumOpen) return;
            _cumOpen = false;
            if (_cumSide == Side.None || !Big.IsBig(_cumVol)) return;
            if (_cumSide == Side.Long) _bigBuy++; else _bigSell++;
            _bigOut.Add(new BigPrint { Time = _cumTime, Price = Round(_cumPv / _cumVol), Volume = _cumVol, Side = _cumSide });
            if (_bigOut.Count > 1000) _bigOut.RemoveAt(0);
        }

        public bool HasPending { get { return _cumOpen; } }

        public bool IsOpen { get { return _open; } }
        public DateTime OpenWindow { get { return _start; } }
        public int Minutes { get { return _minutes; } }

        public List<AggBar> Flush()
        {
            var done = new List<AggBar>();
            if (_open) done.Add(CloseBar());
            return done;
        }

        private decimal Round(decimal price) { return Math.Round(price / _p.TickSize) * _p.TickSize; }

        private void Begin(DateTime ws)
        {
            _open = true; _start = ws; _vol = 0; _delta = 0; _bigBuy = 0; _bigSell = 0; _lv.Clear();
            _o = decimal.MinValue;
        }

        private void Apply(Tick t)
        {
            decimal px = Round(t.Price);
            Side side = t.Aggressor;
            if (side == Side.None)
            {
                if (_hasLast && px > _lastPrice) side = Side.Long;
                else if (_hasLast && px < _lastPrice) side = Side.Short;
                else side = _lastSide;
            }
            if (t.Aggressor != Side.None || side != Side.None) _lastSide = side;
            _lastPrice = px; _hasLast = true;

            if (_o == decimal.MinValue) { _o = px; _h = px; _l = px; }
            _h = Math.Max(_h, px); _l = Math.Min(_l, px); _c = px;

            decimal[] lv;
            if (!_lv.TryGetValue(px, out lv)) { lv = new decimal[2]; _lv[px] = lv; }   // [0] = bid (sells), [1] = ask (buys)
            if (side == Side.Long) { lv[1] += t.Volume; _delta += t.Volume; }
            else if (side == Side.Short) { lv[0] += t.Volume; _delta -= t.Volume; }
            else { lv[0] += t.Volume / 2; lv[1] += t.Volume / 2; }
            _vol += t.Volume;

            bool sweep = _cumOpen && _p.SweepTicks > 0 && t.Aggressor != Side.None && t.Aggressor == _cumSide && t.Time == _cumTime
                         && (side == Side.Long ? px >= _cumLast : px <= _cumLast) && Math.Abs(px - _cumLast) <= _p.SweepTicks * _p.TickSize;
            if (sweep) { _cumVol += t.Volume; _cumPv += px * t.Volume; _cumLast = px; }
            else
            {
                SealPending();
                _cumOpen = true; _cumSide = side; _cumTime = t.Time; _cumLast = px; _cumVol = t.Volume; _cumPv = px * t.Volume;
                if (t.Aggressor == Side.None || _p.SweepTicks <= 0) SealPending();          // no feed aggressor: the print stays alone
            }
        }

        private AggBar CloseBar()
        {
            SealPending();                                                              // an order belongs to the candle it printed in
            var levels = new PriceLevelVol[_lv.Count];
            int i = 0;
            foreach (var kv in _lv) levels[i++] = new PriceLevelVol(kv.Key, kv.Value[0], kv.Value[1]);
            var bar = new Bar
            {
                Time = _start, Open = _o, High = _h, Low = _l, Close = _c,
                Volume = _vol, Delta = _delta, BigBuys = _bigBuy, BigSells = _bigSell
            };
            int bigMin = Big.Threshold;
            Big.Adapt(_bigBuy + _bigSell);
            _open = false;
            return new AggBar { Bar = bar, Levels = levels, BigMin = bigMin };
        }
    }
}
