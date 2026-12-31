using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Threading;
using FabioOrderflow.Core;

// fabio-live: Fabio's engine on a LIVE market-data feed (Databento CME Globex), instead of ATAS.
// It serves the same bridge on localhost:8766 as the ATAS strategy, so Laya, the dashboard and the fabio-atas MCP server
// work unchanged.
//
//   fabio-live [options] -- python3 laya/databento_live.py [feed options]
//
// The feed command writes one JSON event per line on its stdout (see laya/databento_live.py):
//   {"e":"trade","ts":<UTC ns>,"px":5012.25,"sz":3,"side":"B","sym":"ESZ6"}     side: B = buyer aggressor, A = seller, N = unknown
//   {"e":"book","ts":<ns>,"sym":"ESZ6","b":[[px,size],...],"a":[[px,size],...]}   top of book (MBP-10)
//   {"e":"live"}  the replay of earlier trades is over: from here on, data is real time
//   {"e":"info","msg":"..."}   {"e":"error","msg":"...","fatal":true}
//
// What it does:
//  * front month chosen and rolled like the backtest importer (prior day's volume; offset measured on the same day)
//  * 5-minute (or --minutes) candles with footprint, delta and big trades built from every trade's aggressor side
//  * candles CLOSE ON THE CLOCK at the time boundary (+ --close-grace-ms, default 250 ms) once the feed is live, so
//    Laya's read starts at the close and not at the next trade
//  * the forming candle, VWAP, levels and zones are published 4 times a second (--state-ms 250)
//  * every closed candle gets the order book (walls, pulled / traded through) from MBP-10
//  * history: --history <bars.gz> (from ./backtest.sh import) plus the live cache it writes (data/live/<instrument>.live.bars),
//    and the feed's intraday replay (up to 24 h) fills the gap since the last cached candle
//  * the feed is restarted when it stops (network drop, daily CME break), resuming where it left off
//
// Options: --instrument ES --tick-size 0.25 --minutes 5 --rth 09:30-16:00 --tz America/New_York --port 8766 --token X
//          --timeout 90 --history FILE --cache-dir data/live --days 95 --close-grace-ms 250 --state-ms 250
//          --quiet-seconds 20 --source "label shown on the dashboard" --live-ms 100 --heat-ms 1000 --heat-minutes 45
//          --settings "EnableMomentumTrend=true;UseDeltaLevels=true"  (engine settings, as in the backtest's settings line)
//          --exit-when-feed-ends (tests)
//
// GET /live?after=<unix ms> (besides the bridge's own endpoints): the forming candle with its footprint ladder, the best
// bid and offer, the big trades, and the heatmap: one column per --heat-ms with every resting level of the book and the
// volume bought and sold at the offer and the bid in that interval. Rebuilt every --live-ms (100 ms).
namespace FabioOrderflow.LiveFeed
{
    internal static class Program
    {
        static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
        static readonly DateTime Epoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);

        static int Main(string[] args)
        {
            try { return new Live().Run(args); }
            catch (Exception e)
            {
                Console.Error.WriteLine("error: " + e.Message);
                if (!(e is ArgumentException || e is IOException)) Console.Error.WriteLine(e.StackTrace);   // not a wrong option or file: where it happened
                return 2;
            }
        }

        internal static void Log(string s) { Console.WriteLine(DateTime.Now.ToString("HH:mm:ss.fff", Inv) + "  " + s); }

        internal static DateTime FromNs(decimal ns) { return Epoch.AddTicks((long)(ns / 100m)); }
        internal static decimal ToNs(DateTime utc) { return (utc - Epoch).Ticks * 100m; }

        sealed class Live
        {
            FabioParams _p;
            TimeZoneInfo _zone;
            string _instrument = "ES";
            int _minutes = 5;
            TimeSpan _grace = TimeSpan.FromMilliseconds(250);
            int _stateMs = 250, _quietSeconds = 20, _liveMs = 100, _heatMs = 1000, _heatMinutes = 45;
            string _source = "Databento CME Globex (GLBX.MDP3): trades + MBP-10";

            // real-time view for the dashboard (GET /live)
            readonly object _heatLock = new object();
            readonly List<Dictionary<string, object>> _heat = new List<Dictionary<string, object>>();
            readonly List<object[]> _bigs = new List<object[]>();          // [unix ms, price, size, side, seq]
            long _bigSeq;                                                     // the dashboard asks for big trades after the last seq it has
            decimal _hBuy, _hSell, _lastPx;
            volatile string _liveJson = "{}";
            long _liveVer;                                                    // +1 at each /live snapshot (long-poll: ?v=<last seen>&wait=ms)
            readonly object _liveSig = new object();
            bool _exitWhenFeedEnds;

            LayaBridge _bridge;
            FabioEngine _engine;
            TickAggregator _agg;
            FrontMonthStitcher _stitch;
            readonly LiquidityBook _book = new LiquidityBook();
            readonly List<AggBar> _bars = new List<AggBar>();             // every bar the engine has seen, back-adjusted to the current contract
            int _idx;                                                      // engine index of the forming bar
            DateTime _closedUntil = DateTime.MinValue;                     // exchange time: later trades before this go into the next bar
            string _cachePath;
            string _bigsPath;                                              // every live big trade, so a restart keeps the day's bubbles
            bool _sided;                                                   // the feed names the aggressor of its trades (B / A), replayed ones included
            const int MaxBigs = 1200;
            EngineState _st;
            // what the engine was loaded with, for laya/verify_chart.py (it recomputes every level from the same files)
            string _historyFull = "", _settingsLine = "", _rthText = "", _tzId = "";
            DateTime _historyFrom;

            // feed health
            bool _live;
            string _feedSymbol = "";
            decimal _lastTs, _resumeAfterTs;
            DateTime _lastTradeUtc = DateTime.MinValue, _lastBookUtc = DateTime.MinValue, _lastEventLocal = DateTime.MinValue, _lastTradeLocal = DateTime.MinValue, _lastBookLocal = DateTime.MinValue;
            double _lagMs = double.NaN;
            long _trades, _ignored;
            long _formingTrades = -1;                                      // _trades when the engine last saw the forming candle
            string _feedError = "", _feedNote = "", _feedInfo = ""; bool _feedTest;   // _feedInfo: the feed's own last info line (a test feed says so here)
            bool _histSynthetic; string _histSource = "";   // the history / cache header: synthetic=true means made-up candles under the levels
            readonly List<double> _closeDelays = new List<double>();
            int _restarts;
            bool _skewWarned, _priceChecked;

            // feed process
            string[] _feedCmd;
            Process _proc;
            readonly BlockingCollection<string> _q = new BlockingCollection<string>(200000);
            DateTime _restartAt = DateTime.MaxValue;
            int _backoff = 2;
            volatile bool _stop;

            public int Run(string[] args)
            {
                var opt = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                int dd = Array.IndexOf(args, "--");
                _feedCmd = dd >= 0 ? args.Skip(dd + 1).ToArray() : new string[0];
                var own = dd >= 0 ? args.Take(dd).ToArray() : args;
                for (int i = 0; i < own.Length; i++)
                {
                    if (own[i] == "--exit-when-feed-ends") { _exitWhenFeedEnds = true; continue; }
                    if (own[i] == "--help" || own[i] == "-h") { Console.WriteLine("see the comment at the top of tools/LiveFeed/Program.cs and DATABENTO_GUIDE.md"); return 0; }
                    if (!own[i].StartsWith("--") || i + 1 >= own.Length) throw new ArgumentException("bad argument " + own[i]);
                    opt[own[i]] = own[++i];
                }
                if (_feedCmd.Length == 0) throw new ArgumentException("give the feed command after --, e.g.  fabio-live -- python3 laya/databento_live.py");
                Func<string, string, string> get = (k, d) => opt.ContainsKey(k) ? opt[k] : d;

                _p = new FabioParams { TickSize = decimal.Parse(get("--tick-size", "0.25"), Inv) };
                _p.ApplyInstrument(get("--instrument", "ES"));       // NQ / MNQ tick distances; --settings below still win
                _settingsLine = get("--settings", "");
                _rthText = get("--rth", "09:30-16:00");
                _tzId = get("--tz", "America/New_York");
                var settingsErr = BarBacktest.ApplySettingsLine(_p, get("--settings", ""));
                if (settingsErr != null) throw new ArgumentException("--settings: " + settingsErr);
                var rth = get("--rth", "09:30-16:00").Split('-');
                _p.RthStart = TimeSpan.Parse(rth[0], Inv); _p.RthEnd = TimeSpan.Parse(rth[1], Inv);
                _zone = ExchangeTime.Find(get("--tz", "America/New_York")) ?? throw new ArgumentException("unknown time zone " + get("--tz", ""));
                _instrument = get("--instrument", "ES").ToUpperInvariant();
                _minutes = int.Parse(get("--minutes", "5"), Inv);
                _grace = TimeSpan.FromMilliseconds(int.Parse(get("--close-grace-ms", "250"), Inv));
                _stateMs = Math.Max(50, int.Parse(get("--state-ms", "250"), Inv));
                _quietSeconds = int.Parse(get("--quiet-seconds", "20"), Inv);
                _liveMs = Math.Max(50, int.Parse(get("--live-ms", "100"), Inv));
                _heatMs = Math.Max(250, int.Parse(get("--heat-ms", "1000"), Inv));
                _heatMinutes = Math.Max(1, int.Parse(get("--heat-minutes", "45"), Inv));
                _source = get("--source", _source);
                int days = int.Parse(get("--days", "95"), Inv);
                string cacheDir = get("--cache-dir", "data/live");
                Directory.CreateDirectory(cacheDir);
                _cachePath = Path.Combine(cacheDir, _instrument + ".live.bars");
                _bigsPath = Path.Combine(cacheDir, _instrument + ".live.bigs");

                _bridge = new LayaBridge { ApprovalTimeoutSeconds = int.Parse(get("--timeout", "90"), Inv) };
                _bridge.JournalPath = Path.Combine(cacheDir, "journal-" + _instrument + ".jsonl");
                _bridge.History = new SignalHistory(Path.Combine(cacheDir, "history"), _instrument, _p);   // the QA history (laya/history_report.py)
                using (var server = new BridgeServer(_bridge, int.Parse(get("--port", "8766"), Inv), get("--token", "")))
                {
                    server.ExtraGet = LiveEndpoint;
                    if (!server.Start()) { Console.Error.WriteLine(server.LastError); return 1; }
                    Log("Bridge for Laya on " + server.Url + " (live feed; approval timeout " + _bridge.ApprovalTimeoutSeconds + " s)");

                    string seed = LoadHistory(get("--history", ""), days);
                    _stitch = new FrontMonthStitcher(_zone) { AutoPickVolume = 500 };
                    _stitch.Seed(seed);
                    _agg = new TickAggregator(_p, _minutes);
                    // the day carries on: Laya's reads, her plan, the set-ups and the signal history of before the restart
                    var day = BarFile.TradingDate(ExchangeTime.FromUtc(DateTime.UtcNow, _zone));
                    string back = _bridge.RestoreFromJournal(ToUtc(day.AddHours(-6)));
                    if (back != "") Log("back from before the restart: " + back);
                    _bridge.History.LoadSession(day);
                    PublishState();

                    Console.CancelKeyPress += (s, e) => { e.Cancel = true; _stop = true; };
                    AppDomain.CurrentDomain.ProcessExit += (s, e) => { _stop = true; Kill(); };

                    StartFeed();
                    Loop();
                    Kill();
                }
                return 0;
            }

            // ------------------------------------------------------------------ history

            string LoadHistory(string historyPath, int days)
            {
                var cutoff = DateTime.UtcNow.AddDays(-days);
                _historyFrom = cutoff.Date;
                _historyFull = string.IsNullOrEmpty(historyPath) ? "" : Path.GetFullPath(historyPath);
                BarSeries hs = null, cs = null;
                string histLast = null, cacheLast = null;
                if (!string.IsNullOrEmpty(historyPath))
                {
                    if (!File.Exists(historyPath)) throw new FileNotFoundException("history file not found: " + historyPath);
                    try { hs = BarFile.Load(historyPath, false, _p.RthStart, _p.RthEnd, cutoff); histLast = LastSymbol(historyPath); }
                    catch (Exception e) when (e is IOException || e is InvalidDataException || e is FormatException)
                    {
                        hs = null; histLast = null;
                        _feedNote = "the history file is damaged and was left out (" + e.Message + "): download it again (./setup-ib.sh), or the levels and the bias are incomplete";
                        Log("WARNING: " + _feedNote);
                    }
                }
                if (hs != null)
                {
                    _histSource = hs.Header.Source ?? "";
                    if (hs.Header.Synthetic) { _histSynthetic = true; Log("WARNING: the history file says synthetic=true: the levels would come from made-up candles"); }
                    var hz = ExchangeTime.Find(hs.Header.TimeZone);
                    if (hs.Header.Minutes != _minutes || (hz != null && hz.Id != _zone.Id))
                        Log(string.Format(Inv, "WARNING: the history file has {0}-minute candles in {1}, this feed builds {2}-minute candles in {3}: "
                            + "the history's candle times and the levels from it would be off", hs.Header.Minutes, hs.Header.TimeZone, _minutes, _zone.Id));
                    Log(string.Format(Inv, "history: {0} bars, {1} sessions from {2} (ends on {3})", hs.Bars.Count, hs.Sessions, historyPath, histLast ?? "?"));
                }
                if (File.Exists(_cachePath))
                {
                    string mended = BarFile.Mend(_cachePath, false);
                    if (File.Exists(_cachePath))
                        try { cs = BarFile.Load(_cachePath, false, _p.RthStart, _p.RthEnd, cutoff); }
                        catch (InvalidDataException) { mended = BarFile.Mend(_cachePath, true) ?? mended; }
                    if (mended != null) Log("WARNING: the live cache was damaged (the computer stopped while writing?): " + mended);
                }
                if (File.Exists(_cachePath))
                {
                    if (cs == null) cs = BarFile.Load(_cachePath, false, _p.RthStart, _p.RthEnd, cutoff);
                    cacheLast = LastSymbol(_cachePath);
                    if (cs.Header.Synthetic) { _histSynthetic = true; Log("WARNING: the live cache says synthetic=true"); }
                    Log(string.Format(Inv, "live cache: {0} bars, {1} sessions ({2}, ends on {3})", cs.Bars.Count, cs.Sessions, _cachePath, cacheLast ?? "-"));
                }
                else
                {
                    File.WriteAllText(_cachePath, BarFile.HeaderText(new BarFileHeader
                    { Instrument = _instrument, TickSize = _p.TickSize, Minutes = _minutes, TimeZone = _zone.Id, Source = _source }));
                }
                // one series on one contract's prices: the cache's candles, history wherever the cache has none
                var m = HistoryMerge.Merge(hs, histLast, cs, cacheLast, _p.TickSize, DateTime.UtcNow);
                foreach (var r in m.CacheRolls) File.AppendAllText(_cachePath, BarFile.RollLine(r) + "\n");
                if (m.Log != "") Log(m.Log);
                if (m.Note != "") { _feedNote = _feedNote == "" ? m.Note : _feedNote + "; " + m.Note; Log("note: " + m.Note); }
                if (hs != null && cs != null && cs.Bars.Count > 0)
                    Log(string.Format(Inv, "candles: {0} from the live cache, {1} from the history where the cache has none", m.FromCache, m.FromHistory));
                _bars.AddRange(m.Bars);
                LoadBigs();
                Rebuild(true);
                if (_bars.Count > 0)
                {
                    var last = _bars[_bars.Count - 1].Bar.Time.AddMinutes(_minutes);
                    _closedUntil = last;
                    Log(string.Format(Inv, "engine warmed with {0} bars ({1} prior sessions); last candle ended {2:yyyy-MM-dd HH:mm} exchange time",
                        _bars.Count, _engine.CompletedSessions, last));
                }
                else Log("no history: the engine needs at least one finished cash session before it gives a bias (see DATABENTO_GUIDE.md: history)");
                return m.Seed;
            }

            static string LastSymbol(string path)
            {
                string sym = null;
                using (var r = BarFile.OpenText(path))
                    foreach (var o in BarFile.ReadAll(r, h => { }))
                    {
                        var rec = o as BarRecord; if (rec != null && !string.IsNullOrEmpty(rec.Symbol)) sym = rec.Symbol;
                        var roll = o as RollEvent; if (roll != null) sym = roll.NewSymbol;
                    }
                return sym;
            }

            /// <summary>Cash sessions before today that go to the chart at start (the bridge keeps 300 candles).</summary>
            const int ChartSessions = 3;

            /// <summary>A fresh engine, fed every known bar (quietly: no tickets). At start (publish) the cash-session candles of
            /// today and of the last ChartSessions sessions go to the tape and the chart as history (FromHistory, not live, not
            /// recorded again, never a set-up): the chart has context and settled EMAs before the open, and a restart
            /// mid-session keeps the day on screen and gives Laya her recent candles.</summary>
            void Rebuild(bool publish = false, bool replace = false)
            {
                _engine = new FabioEngine(_p);
                _idx = 0; _st = null;
                var today = BarFile.TradingDate(ExchangeTime.FromUtc(DateTime.UtcNow, _zone));
                var from = today;
                if (publish)
                    from = _bars.Where(b => b.Bar.Time.TimeOfDay >= _p.RthStart && b.Bar.Time.TimeOfDay < _p.RthEnd).Select(b => BarFile.TradingDate(b.Bar.Time))
                                .Where(d => d < today).Distinct().OrderByDescending(d => d).Take(ChartSessions).DefaultIfEmpty(today).Last();
                var cards = new List<CandleCard>();
                for (int i = 0; i < _bars.Count; i++)
                {
                    var b = _bars[i];
                    // the days before that only feed the sessions, the profiles and the bias: no cards, market map or display zones for
                    // them (the backtester's lean mode, same results), or a restart would take minutes with NQ's wide candles
                    _engine.Lean = i < _bars.Count - 1 && BarFile.TradingDate(b.Bar.Time) < from;
                    var st = _engine.Update(_idx, b.Bar, b.Levels, false);
                    var st2 = _engine.CloseForming();
                    _st = st2 ?? st;
                    _idx++;
                    if (publish && BarFile.TradingDate(b.Bar.Time) >= from)
                        cards.AddRange(st.ClosedCandles.Concat(st2 == null ? Enumerable.Empty<CandleCard>() : st2.ClosedCandles));
                }
                _engine.Lean = false;
                if (cards.Count == 0) return;
                int known = replace ? -1 : _bridge.LastCandleSeq;
                var had = replace ? _bridge.Candles(-1, int.MaxValue).ToDictionary(c => c.Seq) : new Dictionary<int, CandleCard>();
                foreach (var c in cards)
                {
                    if (c.Seq <= known) continue;
                    CandleCard old; had.TryGetValue(c.Seq, out old);
                    c.Live = old == null ? false : old.Live; c.FromHistory = old == null || old.FromHistory;
                    lock (_heatLock) { var l = BigsOf(c.Time); if (l.Count > 0) c.BigTrades = l; }
                    if (old != null) c.BigTradeMin = old.BigTradeMin;
                    _bridge.PublishCandle(c, false);
                }
                Log(string.Format(Inv, "{0} candle(s) from the history are on the tape and the chart ({1:yyyy-MM-dd HH:mm} to {2:yyyy-MM-dd HH:mm}, {3} of them today's)",
                    cards.Count, cards[0].Time, cards[cards.Count - 1].Time, cards.Count(c => BarFile.TradingDate(c.Time) >= today)));
            }

            /// <summary>The big trades of the last sessions, as they were recorded live: a restart keeps the bubbles on the chart and on
            /// Laya's candles. One that does not fit its candle (another contract's price, a damaged line) is left out.</summary>
            void LoadBigs()
            {
                var at = new Dictionary<DateTime, Bar>();
                foreach (var b in _bars.Skip(Math.Max(0, _bars.Count - 6 * 1440 / _minutes))) at[b.Bar.Time] = b.Bar;
                var end = _bars.Count > 0 ? _bars[_bars.Count - 1].Bar.Time.AddMinutes(_minutes) : DateTime.MinValue;
                lock (_heatLock)
                {
                    foreach (var line in LayaBridge.TailLines(_bigsPath, 512 * 1024))
                    {
                        var f = line.Split(','); decimal t, px, sz;
                        if (f.Length != 4 || (f[3] != "B" && f[3] != "A") || !decimal.TryParse(f[0], NumberStyles.Number, Inv, out t)
                            || !decimal.TryParse(f[1], NumberStyles.Number, Inv, out px) || !decimal.TryParse(f[2], NumberStyles.Number, Inv, out sz)) continue;
                        var time = ExchangeTime.FromUtc(Epoch.AddMilliseconds((double)t), _zone); Bar bar;
                        if (time < end && (!at.TryGetValue(CandleOf(time), out bar) || px < bar.Low || px > bar.High)) continue;
                        _bigs.Add(new object[] { t, px, sz, f[3], ++_bigSeq });
                    }
                    if (_bigs.Count > MaxBigs) _bigs.RemoveRange(0, _bigs.Count - MaxBigs);
                    if (_bigs.Count > 0) Log(_bigs.Count + " big trades from before the restart are back on the chart");
                }
            }

            DateTime CandleOf(DateTime exchange) { return exchange.Date.AddMinutes((int)(exchange.TimeOfDay.TotalMinutes / _minutes) * _minutes); }

            /// <summary>The big trades of one candle, [price, size, side] (call it with _heatLock held).</summary>
            List<object[]> BigsOf(DateTime candle)
            {
                decimal t0 = UnixMs(ToUtc(candle)), t1 = UnixMs(ToUtc(candle.AddMinutes(_minutes)));
                return _bigs.Where(x => (decimal)x[0] >= t0 && (decimal)x[0] < t1).Select(x => new object[] { x[1], x[2], x[3] }).ToList();
            }

            // ------------------------------------------------------------------ the feed process

            void StartFeed()
            {
                var psi = new ProcessStartInfo(_feedCmd[0]) { UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true };
                foreach (var a in _feedCmd.Skip(1)) psi.ArgumentList.Add(a);
                // resume: the trade after the last one seen; else the end of the last cached candle (intraday replay, up to 24 h)
                decimal startNs = _lastTs > 0 ? _lastTs + 1 : _bars.Count > 0 ? ToNs(ToUtc(_closedUntil)) : 0;
                if (startNs > ToNs(DateTime.UtcNow)) startNs = ToNs(DateTime.UtcNow.AddSeconds(-1));
                if (startNs > 0)
                {
                    decimal earliest = ToNs(DateTime.UtcNow.AddHours(-23.5));
                    if (startNs < earliest)
                    {
                        _feedNote = "gap in history: candles between " + FromNs(startNs).ToString("yyyy-MM-dd HH:mm", Inv) + " UTC and the last 23.5 h are missing (live replay goes back 24 h only)";
                        Log("note: " + _feedNote);
                        startNs = earliest;
                    }
                    psi.ArgumentList.Add("--start"); psi.ArgumentList.Add(startNs.ToString("0", Inv));
                }
                _resumeAfterTs = _lastTs;
                _live = false;
                _proc = new Process { StartInfo = psi, EnableRaisingEvents = true };
                if (!_proc.Start()) throw new InvalidOperationException("could not start the feed: " + _feedCmd[0]);
                Log("feed started: " + string.Join(" ", _feedCmd) + (startNs > 0 ? " (replaying from " + FromNs(startNs).ToString("yyyy-MM-dd HH:mm:ss", Inv) + " UTC)" : ""));
                var p = _proc;
                new Thread(() =>
                {
                    string line;
                    try { while ((line = p.StandardOutput.ReadLine()) != null) _q.Add(line); } catch (Exception) { }
                    p.WaitForExit();
                    _q.Add("{\"e\":\"exit\",\"code\":" + p.ExitCode.ToString(Inv) + "}");
                }) { IsBackground = true, Name = "feed-out" }.Start();
                new Thread(() =>
                {
                    string line;
                    try { while ((line = p.StandardError.ReadLine()) != null) Log("feed: " + line); } catch (Exception) { }
                }) { IsBackground = true, Name = "feed-err" }.Start();
            }

            void Kill()
            {
                try { if (_proc != null && !_proc.HasExited) _proc.Kill(true); } catch (Exception) { }
            }

            DateTime ToUtc(DateTime exchange)
            {
                return TimeZoneInfo.ConvertTimeToUtc(DateTime.SpecifyKind(exchange, DateTimeKind.Unspecified), _zone);
            }

            // ------------------------------------------------------------------ main loop

            void Loop()
            {
                var nextState = DateTime.UtcNow;
                var nextLive = DateTime.UtcNow;
                var nextHeat = DateTime.UtcNow;
                while (!_stop)
                {
                    string line;
                    int n = 0;
                    if (_q.TryTake(out line, 20))
                    {
                        do { Handle(line); n++; } while (n < 20000 && _q.TryTake(out line));
                    }
                    if (_stop) break;
                    ClockClose();
                    if (DateTime.UtcNow >= nextState) { FormingUpdate(); PublishState(); nextState = DateTime.UtcNow.AddMilliseconds(_stateMs); }
                    if (DateTime.UtcNow >= nextHeat) { HeatSample(); nextHeat = nextHeat.AddMilliseconds(_heatMs); if (nextHeat < DateTime.UtcNow) nextHeat = DateTime.UtcNow.AddMilliseconds(_heatMs); }
                    if (DateTime.UtcNow >= nextLive) { BuildLive(); nextLive = DateTime.UtcNow.AddMilliseconds(_liveMs); }
                    if (_proc != null && _proc.HasExited && DateTime.UtcNow >= _restartAt)
                    {
                        _restartAt = DateTime.MaxValue; _restarts++;
                        StartFeed();
                    }
                }
            }

            void Handle(string line)
            {
                Dictionary<string, object> d;
                try { d = Json.Parse(line) as Dictionary<string, object>; }
                catch (FormatException) { Log("feed sent a bad line: " + (line.Length > 120 ? line.Substring(0, 120) : line)); return; }
                if (d == null || !d.ContainsKey("e")) return;
                _lastEventLocal = DateTime.UtcNow;
                switch (Convert.ToString(d["e"], Inv))
                {
                    case "trade": Trade(d); break;
                    case "book": Book(d); break;
                    case "live":
                        if (!_live) Log("feed is LIVE (real time): candles now close on the clock at each " + _minutes + "-minute boundary");
                        _live = true; _feedError = ""; _backoff = 2;
                        break;
                    case "contracts": Contracts(d); break;
                    case "info":
                        _feedInfo = Convert.ToString(d.GetValueOrDefault("msg"), Inv) ?? "";
                        if (_feedInfo.IndexOf("not a market", StringComparison.OrdinalIgnoreCase) >= 0) _feedTest = true;   // sticky: test / stand-in feeds say so
                        Log("feed: " + _feedInfo); break;
                    case "error":
                        _feedError = Convert.ToString(d.GetValueOrDefault("msg"), Inv);
                        Log("FEED ERROR: " + _feedError);
                        break;
                    case "exit":
                        int code = Convert.ToInt32(d["code"], Inv);
                        _live = false;
                        if (_exitWhenFeedEnds)
                        {
                            CloseAll(true);
                            PublishState(); _stop = true; return;
                        }
                        int wait = code == 3 ? 300 : _backoff;           // 3 = bad API key / not licensed: no point retrying quickly
                        _backoff = Math.Min(60, _backoff * 2);
                        Log(string.Format(Inv, "feed stopped (exit code {0}); restarting in {1} s", code, wait));
                        _restartAt = DateTime.UtcNow.AddSeconds(wait);
                        break;
                }
            }

            /// <summary>
            /// The contracts the feed subscribed to, and the front month by the date rule. With no front month yet, start
            /// from it. If the contract the history ends on is not offered any more (it expired while the Mac was off and the
            /// history could not be updated), follow the feed's front month: the older candles then stay on the old
            /// contract's prices, which the dashboard says.
            /// </summary>
            void Contracts(Dictionary<string, object> d)
            {
                var offered = (d.GetValueOrDefault("syms") as List<object> ?? new List<object>())
                    .Select(o => Convert.ToString(o, Inv)).Where(x => !string.IsNullOrEmpty(x)).ToList();
                string front = Convert.ToString(d.GetValueOrDefault("front"), Inv);
                if (string.IsNullOrEmpty(front) && offered.Count > 0) front = offered[0];
                if (string.IsNullOrEmpty(front)) return;
                Log("feed contracts: " + string.Join(", ", offered) + " (front by the roll rule: " + front + "; following " + (_stitch.Front ?? "-") + ")");
                if (_stitch.Front == null) { _stitch.Seed(front); Log("front month: " + front + " (from the feed)"); }
                else if (offered.Count > 0 && !offered.Contains(_stitch.Front))
                {
                    string old = _stitch.Front;
                    _stitch.Reseed(front);
                    _feedNote = old + " is no longer offered by the feed; following " + front + ". Older candles are on " + old
                                + "'s prices (off by the roll spread) until the history is updated (laya/ib_history.py, run at each start)";
                    Log("note: " + _feedNote);
                }
            }

            static decimal Dec(Dictionary<string, object> d, string k)
            {
                object v; return d.TryGetValue(k, out v) && v is decimal ? (decimal)v : 0m;
            }

            void Trade(Dictionary<string, object> d)
            {
                decimal ts = Dec(d, "ts");
                if (ts <= _resumeAfterTs) return;                            // already seen before the feed restarted
                if (ts > _lastTs) _lastTs = ts;
                var utc = FromNs(ts);
                string side = Convert.ToString(d.GetValueOrDefault("side"), Inv);
                var raw = new RawTrade
                {
                    Utc = utc, Price = Dec(d, "px"), Size = Dec(d, "sz"), Symbol = Convert.ToString(d.GetValueOrDefault("sym"), Inv),
                    Aggressor = side == "B" ? Side.Long : side == "A" ? Side.Short : Side.None
                };
                if (raw.Price <= 0 || raw.Size <= 0 || string.IsNullOrEmpty(raw.Symbol) || raw.Symbol.IndexOf('-') >= 0) return;
                _sided = raw.Aggressor != Side.None;
                RollEvent roll; string sym;
                var tick = _stitch.Add(raw, out roll, out sym);
                if (roll != null) Roll(roll);
                if (tick == null) { _ignored++; return; }
                _feedSymbol = sym;
                if (!_priceChecked)
                {
                    // the history must be this market's: its last price and the first trade can only be a normal move apart
                    _priceChecked = true;
                    decimal last = _bars.Count > 0 ? _bars[_bars.Count - 1].Bar.Close : 0m;
                    if (last > 0 && Math.Abs(tick.Price / last - 1) > 0.10m)
                    {
                        string n = string.Format(Inv, "the history ends at {0} but {1} trades at {2}: these are not the same market's prices, the levels from the history are wrong (delete data/{3}.ib.bars.gz, data/ib/{3} and data/live/{3}.live.bars, then run ./setup-ib.sh)", last, sym, tick.Price, _instrument);
                        _feedNote = _feedNote == "" ? n : n + "; " + _feedNote;
                        Log("WARNING: " + n);
                    }
                }
                _trades++;
                _lastTradeUtc = utc;
                if (_live)
                {
                    _lagMs = (DateTime.UtcNow - utc).TotalMilliseconds;
                    if (_lagMs < -1000 && !_skewWarned) { _skewWarned = true; Log("warning: trades are stamped ahead of this computer's clock; turn on 'Set time automatically' (candles close by the clock)"); }
                }
                if (tick.Time < _closedUntil) tick.Time = _closedUntil;       // a late trade of a closed candle counts in the next one
                _lastPx = tick.Price;
                _lastTradeLocal = DateTime.UtcNow;
                if (_live)
                {
                    if (tick.Aggressor == Side.Long) _hBuy += tick.Volume; else if (tick.Aggressor == Side.Short) _hSell += tick.Volume;
                }
                var done = _agg.Add(tick);
                TakeBigs();                                                     // before the candle closes: its card lists them
                foreach (var b in done) CloseBar(b, false);
            }

            /// <summary>The big trades (whole aggressor orders, see TickAggregator) the aggregator completed: the chart's bubbles.</summary>
            void TakeBigs()
            {
                var bp = _agg.TakeBigTrades();
                // replayed trades count only when the feed names their aggressor (Databento does; IB's history does not)
                if ((!_live && !_sided) || bp.Count == 0) return;
                var lines = new System.Text.StringBuilder();
                lock (_heatLock)
                    foreach (var x in bp)
                    {
                        decimal t = UnixMs(ToUtc(x.Time)); string side = x.Side == Side.Long ? "B" : "A";
                        // a replay after a restart sends again what was recorded live
                        if (!_live && _bigs.Any(y => (decimal)y[0] == t && (decimal)y[1] == x.Price && (decimal)y[2] == x.Volume && (string)y[3] == side)) continue;
                        _bigs.Add(new object[] { t, x.Price, x.Volume, side, ++_bigSeq });
                        lines.Append(string.Format(Inv, "{0},{1},{2},{3}\n", t, x.Price, x.Volume, side));
                        if (_bigs.Count > MaxBigs) _bigs.RemoveAt(0);
                    }
                if (lines.Length == 0) return;
                try { File.AppendAllText(_bigsPath, lines.ToString()); } catch (Exception e) { Log("could not store a big trade: " + e.Message); }
            }

            /// <summary>Closes the forming candle (clock, roll, end of feed), with its last big trade.</summary>
            void CloseAll(bool byClock)
            {
                var done = _agg.Flush();
                TakeBigs();
                foreach (var b in done) CloseBar(b, byClock);
            }

            void Book(Dictionary<string, object> d)
            {
                string sym = Convert.ToString(d.GetValueOrDefault("sym"), Inv);
                if (_stitch.Front != null && sym != _stitch.Front) return;
                Func<string, List<KeyValuePair<decimal, decimal>>> side = k =>
                {
                    var res = new List<KeyValuePair<decimal, decimal>>();
                    var l = d.GetValueOrDefault(k) as List<object>;
                    if (l != null)
                        foreach (var o in l)
                        {
                            var pr = o as List<object>;
                            if (pr != null && pr.Count >= 2 && pr[0] is decimal && pr[1] is decimal) res.Add(new KeyValuePair<decimal, decimal>((decimal)pr[0], (decimal)pr[1]));
                        }
                    return res;
                };
                _book.Replace(side("b"), side("a"));
                _lastBookUtc = FromNs(Dec(d, "ts"));
                _lastBookLocal = DateTime.UtcNow;
            }

            /// <summary>A new front month: the old contract's last candle ends here, and all history moves by the roll offset.</summary>
            void Roll(RollEvent r)
            {
                CloseAll(false);
                try { File.AppendAllText(_cachePath, BarFile.RollLine(r) + "\n"); }
                catch (Exception e) { Log("could not write the live cache: " + e.Message); }
                decimal adj = Math.Round(r.Offset / _p.TickSize) * _p.TickSize;
                foreach (var ab in _bars)
                {
                    var b = ab.Bar; b.Open += adj; b.High += adj; b.Low += adj; b.Close += adj;
                    for (int i = 0; i < ab.Levels.Length; i++) ab.Levels[i] = new PriceLevelVol(ab.Levels[i].Price + adj, ab.Levels[i].Bid, ab.Levels[i].Ask);
                }
                _book.Clear();
                // the chart moves too: its candles, bubbles and heatmap were on the old contract's prices
                lock (_heatLock) { _heat.Clear(); foreach (var x in _bigs) { x[1] = (decimal)x[1] + adj; x[4] = ++_bigSeq; } }
                _bridge.NewRun();
                Rebuild(true, true);
                Log(string.Format(Inv, "ROLL {0} -> {1}: history moved by {2} ({3})", r.OldSymbol, r.NewSymbol, adj, r.Method));
                _feedNote = "rolled " + r.OldSymbol + " -> " + r.NewSymbol + " on " + r.TradingDate.ToString("yyyy-MM-dd", Inv);
            }

            /// <summary>Live: close the forming candle as soon as the clock passes its end (plus a short grace for trades in flight).</summary>
            void ClockClose()
            {
                if (!_live || !_agg.IsOpen) return;
                var end = _agg.OpenWindow.AddMinutes(_minutes);
                var nowEx = ExchangeTime.FromUtc(DateTime.UtcNow, _zone);
                if (nowEx < end + _grace) return;
                CloseAll(true);
            }

            void FormingUpdate()
            {
                var cur = _agg.Current();
                _formingTrades = _trades;
                if (cur == null) return;
                _st = _engine.Update(_idx, cur.Bar, cur.Levels, true);
            }

            void CloseBar(AggBar b, bool byClock)
            {
                var end = b.Bar.Time.AddMinutes(_minutes);
                if (end > _closedUntil) _closedUntil = end;
                _bars.Add(b);
                try { File.AppendAllText(_cachePath, BarFile.Line(new BarRecord { Bar = b.Bar, Levels = b.Levels, Symbol = _feedSymbol }, _p.TickSize) + "\n"); }
                catch (Exception e) { Log("could not write the live cache: " + e.Message); }

                var st1 = _engine.Update(_idx, b.Bar, b.Levels, false);
                var st2 = _engine.CloseForming();
                _idx++;
                _st = st2 ?? st1;
                var signals = st1.NewSignals.Concat(st2 == null ? Enumerable.Empty<SetupEvaluation>() : st2.NewSignals).ToList();
                var cards = st1.ClosedCandles.Concat(st2 == null ? Enumerable.Empty<CandleCard>() : st2.ClosedCandles).ToList();
                PublishState();

                double delay = (DateTime.UtcNow - ToUtc(end)).TotalSeconds;
                bool today = BarFile.TradingDate(b.Bar.Time) >= BarFile.TradingDate(ExchangeTime.FromUtc(DateTime.UtcNow, _zone));
                if (_live)
                {
                    _closeDelays.Add(delay); if (_closeDelays.Count > 50) _closeDelays.RemoveAt(0);
                    Log(string.Format(Inv, "candle {0:HH:mm} closed {1:0.00} s after its end ({2}): O {3} H {4} L {5} C {6}  vol {7}  delta {8:+0;-0;0}",
                        b.Bar.Time, delay, byClock ? "clock" : "next trade", b.Bar.Open, b.Bar.High, b.Bar.Low, b.Bar.Close, b.Bar.Volume, b.Bar.Delta));
                }
                // set-ups only in real time: a set-up found while replaying earlier trades is history, not a trade
                if (_live)
                    foreach (var s in signals)
                    {
                        var tk = _bridge.Publish(s, _instrument, DateTime.UtcNow, true);
                        Log("SET-UP " + tk.Id + " - waiting for Laya's decision");
                    }
                foreach (var c in cards)
                {
                    if (!today) continue;                                   // only today's candles go to Laya and the tape
                    bool bookFresh = _book.HasData && _live && (DateTime.UtcNow - _lastBookUtc).TotalSeconds < 10;
                    if (bookFresh) c.Liquidity = _book.Snapshot(c.Close, _p.TickSize, 20, 3, c.Low, c.High);
                    c.Live = _live;
                    if (_live || _sided)
                    {
                        // the candle's big trades with their price (the same prints as the chart's bubbles), for Laya
                        lock (_heatLock) c.BigTrades = BigsOf(c.Time);
                        if (c.Time == b.Bar.Time) c.BigTradeMin = b.BigMin;     // the filter that applied on this candle
                    }
                    _bridge.PublishCandle(c);
                }
            }

            static decimal UnixMs(DateTime utc) { return (decimal)(long)(utc - Epoch).TotalMilliseconds; }

            /// <summary>One heatmap column: every resting level now, and what traded at the offer / bid since the last column.</summary>
            void HeatSample()
            {
                if (!_live || !_book.HasData) { _hBuy = 0; _hSell = 0; return; }
                var bids = new List<KeyValuePair<decimal, decimal>>(); var asks = new List<KeyValuePair<decimal, decimal>>();
                _book.CopyTo(bids, asks);
                Func<List<KeyValuePair<decimal, decimal>>, List<object>> lv = l => l.Select(kv => (object)new List<object> { kv.Key, kv.Value }).ToList();
                var col = new Dictionary<string, object>
                {
                    { "t", UnixMs(DateTime.UtcNow) }, { "px", _lastPx }, { "b", lv(bids) }, { "a", lv(asks) }, { "bv", _hBuy }, { "sv", _hSell }
                };
                _hBuy = 0; _hSell = 0;
                lock (_heatLock)
                {
                    _heat.Add(col);
                    int max = _heatMinutes * 60000 / _heatMs;
                    if (_heat.Count > max) _heat.RemoveRange(0, _heat.Count - max);
                }
            }

            /// <summary>The forming candle with its footprint ladder, the best bid / offer and the feed status, for GET /live.</summary>
            void BuildLive()
            {
                var now = DateTime.UtcNow;
                // an aggressor order's prints arrive together: once none came for a moment the order is complete, so its
                // bubble shows now rather than at the next trade
                if (_agg != null && _agg.HasPending && (now - _lastTradeLocal).TotalMilliseconds > 30) { _agg.SealPending(); TakeBigs(); }
                var d = new Dictionary<string, object>
                {
                    { "t", UnixMs(now) }, { "run", _bridge.Run }, { "source", _source }, { "contract", _feedSymbol }, { "live", _live }, { "last", _lastPx },
                    { "lag_ms", double.IsNaN(_lagMs) ? null : (object)(decimal)Math.Round(_lagMs) }, { "tick", _p.TickSize },
                    { "row_ticks", Math.Max(1, _p.FootprintRowTicks) },       // ticks per footprint row (3 on NQ), as on the candle cards
                    { "heat_ms", _heatMs }, { "candle_minutes", _minutes },
                    { "big_trade_min", _agg == null ? _p.BigTradeMin : _agg.Big.Threshold },     // the filter now (60 for NQ, scaled up above 3 a candle)
                    { "big_trade_base", _p.BigTradeMin }
                };
                var bids = new List<KeyValuePair<decimal, decimal>>(); var asks = new List<KeyValuePair<decimal, decimal>>();
                _book.CopyTo(bids, asks);
                if (bids.Count > 0) { d["bid"] = bids[0].Key; d["bid_size"] = bids[0].Value; }
                if (asks.Count > 0) { d["ask"] = asks[0].Key; d["ask_size"] = asks[0].Value; }
                // the whole book as of now (the heatmap keeps one sample a second): the dashboard's order book ladder
                if (_live && _book.HasData)
                {
                    Func<List<KeyValuePair<decimal, decimal>>, List<object>> lv = l => l.Select(kv => (object)new List<object> { kv.Key, kv.Value }).ToList();
                    d["book"] = new Dictionary<string, object> { { "b", lv(bids) }, { "a", lv(asks) }, { "age_ms", Math.Max(0, UnixMs(now) - UnixMs(_lastBookLocal)) } };
                }
                // the engine's market map including the forming candle (VWAP and bands, developing value, CVD, delta levels):
                // the same object /state publishes, here every 250 ms so the chart's forming candle never lags the engine
                // one snapshot: the profile, VWAP and developing value include exactly the trades the forming candle shows
                // (the engine otherwise sees the forming candle every --state-ms, and /live is rebuilt every --live-ms)
                if (_formingTrades != _trades) FormingUpdate();
                if (_st != null && _st.Map != null) d["market_map"] = _st.Map.ToJson();
                bool rth = _st != null && _st.InRth;
                d["rth"] = rth;                                                 // false: the overnight session (the chart keeps it apart)
                if (_engine != null && rth) d["profile"] = _engine.DevelopingProfileRows();
                var cur = _agg == null ? null : _agg.Current();
                if (cur != null)
                {
                    var b = cur.Bar;
                    d["forming"] = new Dictionary<string, object>
                    {
                        { "time", b.Time }, { "session", rth ? (object)b.Time.ToString("yyyy-MM-dd", Inv) : null }, { "open", b.Open }, { "high", b.High }, { "low", b.Low }, { "close", b.Close },
                        { "volume", b.Volume }, { "delta", b.Delta }, { "big_buys", b.BigBuys }, { "big_sells", b.BigSells },
                        { "closes_in_s", Math.Round((decimal)(ToUtc(b.Time.AddMinutes(_minutes)) - now).TotalSeconds, 1) },
                        // footprint ladder, high to low: [price, sold at the bid, bought at the offer]
                        { "rows", cur.Levels.OrderByDescending(l => l.Price).Select(l => (object)new List<object> { l.Price, decimal.Round(l.Bid, 2), decimal.Round(l.Ask, 2) }).ToList() }
                    };
                }
                lock (_liveSig) { _liveVer++; d["v"] = _liveVer; _liveJson = Json.Write(d); Monitor.PulseAll(_liveSig); }
            }

            string LiveEndpoint(string path, System.Collections.Specialized.NameValueCollection q)
            {
                if (path != "/live") return null;
                decimal after; decimal.TryParse(q["after"] ?? "0", NumberStyles.Number, Inv, out after);
                // long-poll: a dashboard that has seen snapshot v waits (at most `wait` ms, 2 s cap) for the next one, so each
                // snapshot reaches the screen as soon as it is built (every --live-ms) instead of at the next timed poll
                long seen; int wait;
                if (long.TryParse(q["v"] ?? "", NumberStyles.Integer, Inv, out seen) && int.TryParse(q["wait"] ?? "0", NumberStyles.Integer, Inv, out wait) && wait > 0)
                {
                    var until = DateTime.UtcNow.AddMilliseconds(Math.Min(wait, 2000));
                    lock (_liveSig)
                        while (_liveVer <= seen)
                        {
                            int left = (int)(until - DateTime.UtcNow).TotalMilliseconds;
                            if (left <= 0) break;
                            Monitor.Wait(_liveSig, left);
                        }
                }
                // the snapshot is already JSON: only this reader's new heatmap columns and big trades are added to it
                string snap;
                lock (_liveSig) snap = _liveJson;
                var d = new Dictionary<string, object>();
                lock (_heatLock)
                {
                    d["heat"] = _heat.Where(c => (decimal)c["t"] > after).Cast<object>().ToList();
                    // big trades by their own sequence (?bafter=): they are stamped with the exchange's trade time and reach
                    // us late, so "newer than the last heat column" (our clock) could skip one
                    long bafter;
                    bool bySeq = long.TryParse(q["bafter"] ?? "", NumberStyles.Integer, Inv, out bafter);
                    d["big_trades"] = _bigs.Where(x => bySeq ? (long)x[4] > bafter : (decimal)x[0] > after).Select(x => (object)x.ToList()).ToList();
                    d["big_seq"] = _bigSeq;
                }
                string mine = Json.Write(d);
                return snap.Length > 2 ? snap.Substring(0, snap.Length - 1) + "," + mine.Substring(1) : mine;
            }

            void PublishState()
            {
                var lastBar = _bars.Count > 0 ? _bars[_bars.Count - 1].Bar.Time : (DateTime?)null;
                var cur = _agg == null ? null : _agg.Current();
                var json = LayaBridge.StateToJson(_st, _instrument, cur != null ? cur.Bar.Time : lastBar, null, 0);
                var d = Json.Parse(json) as Dictionary<string, object>;
                if (d == null) { _bridge.SetState(json); return; }
                var now = DateTime.UtcNow;
                bool quiet = _live && _lastTradeUtc != DateTime.MinValue && (now - _lastTradeUtc).TotalSeconds > _quietSeconds;
                var feed = new Dictionary<string, object>
                {
                    { "source", _source },
                    { "contract", _feedSymbol }, { "live", _live }, { "running", _proc != null && !_proc.HasExited },
                    { "last_trade_utc", _lastTradeUtc == DateTime.MinValue ? null : (object)_lastTradeUtc },
                    { "seconds_since_trade", _lastTradeUtc == DateTime.MinValue ? null : (object)Math.Round((decimal)(now - _lastTradeUtc).TotalSeconds, 1) },
                    { "lag_ms", double.IsNaN(_lagMs) ? null : (object)(decimal)Math.Round(_lagMs) },
                    { "trades", _trades }, { "book_levels", _book.Levels },
                    { "close_delay_s_median", _closeDelays.Count == 0 ? null : (object)(decimal)Math.Round(_closeDelays.OrderBy(x => x).ElementAt(_closeDelays.Count / 2), 2) },
                    { "restarts", _restarts }, { "quiet", quiet }, { "error", _feedError }, { "note", _feedNote }, { "info", _feedInfo }, { "test_feed", _feedTest },
                    { "history_synthetic", _histSynthetic }, { "history_source", _histSource },
                    { "candle_minutes", _minutes }, { "history_bars", _bars.Count },
                    { "history_file", _historyFull }, { "cache_file", _cachePath == null ? "" : Path.GetFullPath(_cachePath) },
                    { "history_from", _historyFrom.ToString("yyyy-MM-dd", Inv) }, { "rth", _rthText }, { "tz", _tzId },
                    { "tick_size", _p.TickSize }, { "engine_settings", _settingsLine }
                };
                if (cur != null)
                {
                    var b = cur.Bar;
                    feed["forming_candle"] = new Dictionary<string, object>
                    {
                        { "time", b.Time }, { "open", b.Open }, { "high", b.High }, { "low", b.Low }, { "close", b.Close },
                        { "volume", b.Volume }, { "delta", b.Delta }, { "big_buys", b.BigBuys }, { "big_sells", b.BigSells },
                        { "closes_in_s", Math.Round((decimal)(ToUtc(b.Time.AddMinutes(_minutes)) - now).TotalSeconds, 1) }
                    };
                }
                d["feed"] = feed;
                _bridge.SetState(Json.Write(d));
            }
        }
    }

    internal static class DictExt
    {
        public static object GetValueOrDefault(this Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) ? v : null; }
    }
}
