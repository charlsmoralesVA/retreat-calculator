#!/usr/bin/env python3
"""
Interactive Brokers live feed for fabio-live: every CME trade (tick-by-tick "AllLast"), the bid and offer at every
change (tick-by-tick "BidAsk"), and the order book (market depth, 10 levels each side), as JSON lines on stdout,
the same events as laya/databento_live.py. fabio-live builds the candles, footprint, delta, absorption, profile,
heatmap and book walls from them; Laya reads every closed candle.

Needs IB Gateway (or TWS) running and logged in on this Mac, with the API enabled, and the market data
subscriptions "CME Real-Time (NP, L2)" plus IB's required US bundle on the account (see IB_GUIDE.md).

  python3 laya/ib_live.py --check        connect, subscribe for 15 s, print what arrives (trades, quotes, depth)
  python3 laya/ib_live.py                the feed (normally started by fabio-live / start-laya.sh --ib)
  options: --product ES --host 127.0.0.1 --port 4001 (IB Gateway live; TWS live 7496) --client-id 31
           --start <UTC ns or ISO> (replay recent trades first) --max-replay-minutes 30 --book-ms 100 --no-book

Who was the aggressor: IB does not label it, so every trade is compared with the bid and offer in force when it
printed: at or above the offer = a buyer lifted it (B), at or below the bid = a seller hit it (A). When the quote
moved in the same instant (the trade itself took the level), the quote just before is used. A trade inside a
wider spread is sent as N, and fabio-live applies the tick rule. Replayed trades (after a restart) carry no quote:
they use the tick rule.

Output: {"e":"trade","ts":<UTC ns>,"px":..,"sz":..,"side":"B|A|N","sym":"ESZ6"}  {"e":"book","ts":..,"sym":..,"b":[[px,sz]..],"a":[..]}
        {"e":"live"}  {"e":"info"|"error","msg":..}
Exit codes: 0 stopped, 1 connection lost (fabio-live restarts it), 3 not subscribed / refused (no quick retry).
"""
import argparse
import datetime as dt
import json
import sys
import threading
import time

OUT_LOCK = threading.Lock()
EXCHANGE = {"ES": "CME", "MES": "CME", "NQ": "CME", "MNQ": "CME", "RTY": "CME", "M2K": "CME",
            "YM": "CBOT", "MYM": "CBOT", "ZB": "CBOT", "ZN": "CBOT",
            "CL": "NYMEX", "MCL": "NYMEX", "NG": "NYMEX", "GC": "COMEX", "MGC": "COMEX"}
NOT_SUBSCRIBED = {354, 10089, 10090, 10167, 10168, 10186, 10197}   # market data not subscribed / competing session
CONNECTION_LOST = {502, 504, 1100, 2110}
INFO = {2103, 2104, 2105, 2106, 2107, 2108, 2119, 2157, 2158, 1102, 1101}


def emit(obj: dict) -> None:
    line = json.dumps(obj, separators=(",", ":"))
    with OUT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


class SideClassifier:
    """Aggressor side from the quote in force at the trade (IB does not label it)."""

    SAME_INSTANT = 0.010   # seconds: a quote change this close to a trade (or in the same packet) may be that trade's doing

    def __init__(self):
        self.q = {}        # key -> [bid, ask, prev_bid, prev_ask, changed_at, race_open]

    def quote(self, key, bid, ask, now):
        if not (bid and ask and bid > 0 and ask > 0):
            return
        q = self.q.get(key)
        if q is None:
            self.q[key] = [bid, ask, None, None, now, False]
        elif bid != q[0] or ask != q[1]:
            self.q[key] = [bid, ask, q[0], q[1], now, True]

    def side(self, key, px, now) -> str:
        q = self.q.get(key)
        if q is None:
            return "N"
        bid, ask, pb, pa, changed, race = q
        # only the first trade arriving with the change can be the one that caused it; later trades read the new quote
        recent = race and abs(now - changed) <= self.SAME_INSTANT
        q[5] = False
        if px >= ask:
            # the bid was just pulled down to this price: the trade hit the old bid (seller)
            return "A" if recent and pb is not None and px <= pb else "B"
        if px <= bid:
            # the offer was just lifted up to this price: the trade took the old offer (buyer)
            return "B" if recent and pa is not None and px >= pa else "A"
        return "N"


def stamp_ns(ib_time, recv: float) -> int:
    """IB stamps trades to the second; keep that second and add the sub-second part from the arrival time."""
    s = ib_time.timestamp() if hasattr(ib_time, "timestamp") else float(ib_time)
    frac = recv - s
    frac = 0.0 if frac < 0 else min(frac, 0.999)
    return int((int(s) + frac) * 1e9)


def front_contracts(ib, product: str, n: int = 2):
    from ib_async import Future
    exch = EXCHANGE.get(product.upper(), "CME")
    details = ib.reqContractDetails(Future(symbol=product.upper(), exchange=exch, currency="USD"))
    today = dt.datetime.now().strftime("%Y%m%d")
    cs = [d.contract for d in details
          if (d.contract.lastTradeDateOrContractMonth or "") >= today
          and (not d.contract.tradingClass or d.contract.tradingClass == product.upper())]
    cs.sort(key=lambda c: c.lastTradeDateOrContractMonth)
    return cs[:n]


def dom_sides(ticker):
    dom = getattr(ticker, "dom", None)
    if dom is not None and hasattr(dom, "bids"):
        return list(dom.bids), list(dom.asks)
    return list(getattr(ticker, "domBids", []) or []), list(getattr(ticker, "domAsks", []) or [])


def unreported(tk) -> bool:
    """IB flags prints that are not part of the exchange's tape (for example some off-book trades): leave them out."""
    attr = getattr(tk, "tickAttribLast", None)
    return bool(getattr(attr, "unreported", False))


def replay(ib, contracts, start_s: float, cut_s: float, max_pages: int):
    """Trades from start_s up to (not including) cut_s, oldest first, paging backwards 1000 at a time (IB's limit)."""
    out = []
    for c in contracts:
        got, end, pages = [], dt.datetime.fromtimestamp(cut_s, dt.timezone.utc), 0
        while pages < max_pages:
            pages += 1
            try:
                ticks = ib.reqHistoricalTicks(c, "", end, 1000, "TRADES", useRth=False)
            except Exception as e:  # noqa: BLE001
                emit({"e": "info", "msg": f"replay of {c.localSymbol} stopped: {e}"})
                break
            if not ticks:
                break
            if got:
                got = [t for t in got if t.time > end]  # this page re-sent every trade of the second `end`
            got = list(ticks) + got
            t0 = ticks[0].time
            if t0 >= end:
                break                                   # more than 1000 trades in one second: keep what we have
            end = t0
            if t0.timestamp() <= start_s:
                break
            ib.sleep(0.25)                              # gentle with IB's pacing limits
        out += [(t.time.timestamp(), t.price, t.size, c.localSymbol) for t in got
                if start_s <= t.time.timestamp() < cut_s and t.price > 0 and t.size > 0 and not unreported(t)]
    out.sort(key=lambda x: x[0])
    return out


def run(a) -> int:
    try:
        from ib_async import IB, StartupFetchNONE
    except ImportError:
        emit({"e": "error", "fatal": True, "msg": "the IB client is missing: pip3 install -U ib_async"})
        return 3
    ib = IB()
    state = {"fatal": 0, "lost": False}

    def on_error(req_id, code, msg, contract=None, *rest):
        if code in INFO:
            if code in (1101, 1102):
                emit({"e": "info", "msg": f"IB: {msg}"})
            return
        if code in NOT_SUBSCRIBED:
            emit({"e": "error", "fatal": True, "msg": f"IB market data not available ({code}): {msg}. Subscribe to CME Real-Time (NP, L2) in Client Portal, and log out of IB on other devices"})
            state["fatal"] = 3
        elif code in CONNECTION_LOST:
            emit({"e": "error", "msg": f"IB connection: {msg} ({code})"})
            state["lost"] = True
        elif code in (10092, 2152, 309, 317):
            emit({"e": "error", "msg": f"IB depth: {msg} ({code}); trades and quotes continue without the book"})
        else:
            emit({"e": "info", "msg": f"IB {code}: {msg}"})

    ib.errorEvent += on_error
    try:
        ib.connect(a.host, a.port, clientId=a.client_id, readonly=True, timeout=20, fetchFields=StartupFetchNONE)
    except Exception as e:  # noqa: BLE001
        emit({"e": "error", "msg": f"cannot reach IB Gateway/TWS on {a.host}:{a.port} ({e}). Is it running and logged in, with the API enabled?"})
        return 1
    ib.reqMarketDataType(1)
    contracts = front_contracts(ib, a.product)
    if not contracts:
        emit({"e": "error", "fatal": True, "msg": f"IB found no {a.product} futures contract"})
        return 3
    if getattr(sys.modules.get("ib_async"), "__fake__", False):
        emit({"e": "info", "msg": "stand-in for IB Gateway (test data, not a market)"})
    emit({"e": "info", "msg": "IB connected: " + ", ".join(c.localSymbol for c in contracts)
          + " (tick-by-tick trades + bid/offer" + ("" if a.no_book else " + 10-level book") + ")"})

    cls = SideClassifier()
    buffering = {"on": a.start is not None, "buf": []}
    last_book = {}

    def on_ticks(tickers):
        now = time.time()
        for t in tickers:
            c = t.contract
            sym = c.localSymbol if c is not None else ""
            for tk in getattr(t, "tickByTicks", None) or []:
                if hasattr(tk, "bidPrice"):
                    cls.quote(sym, tk.bidPrice, tk.askPrice, now)
                elif hasattr(tk, "price") and tk.price and tk.size and not unreported(tk):
                    ev = {"e": "trade", "ts": stamp_ns(tk.time, now), "px": tk.price, "sz": tk.size,
                          "side": cls.side(sym, tk.price, now), "sym": sym}
                    if buffering["on"]:
                        buffering["buf"].append(ev)
                    else:
                        emit(ev)
            if not a.no_book and getattr(t, "domTicks", None):
                last_book[sym] = t

    ib.pendingTickersEvent += on_ticks
    for c in contracts:
        ib.reqTickByTickData(c, "BidAsk", 0, False)
        ib.reqTickByTickData(c, "AllLast", 0, False)
        if not a.no_book:
            ib.reqMktDepth(c, numRows=10, isSmartDepth=False)

    if a.start is not None:
        start_s = max(a.start, time.time() - a.max_replay_minutes * 60)
        if start_s > a.start + 1:
            emit({"e": "info", "msg": f"replaying only the last {a.max_replay_minutes} min of trades; earlier candles come from the history file"})
        ib.sleep(1.0)                                         # let the live stream start before cutting
        cut = (buffering["buf"][0]["ts"] / 1e9) if buffering["buf"] else time.time()
        cut = float(int(cut))
        old = replay(ib, contracts, start_s, cut, a.max_replay_pages)
        for ts, px, sz, sym in old:
            emit({"e": "trade", "ts": int(ts * 1e9), "px": px, "sz": sz, "side": "N", "sym": sym})
        emit({"e": "info", "msg": f"replayed {len(old)} trades since {dt.datetime.fromtimestamp(start_s, dt.timezone.utc):%H:%M:%S} UTC"})
        emit({"e": "live"})                                   # the buffered trades are the live stream's first second
        for ev in buffering["buf"]:
            if ev["ts"] / 1e9 >= cut:
                emit(ev)
        buffering["on"] = False
        buffering["buf"] = []
    else:
        emit({"e": "live"})

    next_book = 0.0
    try:
        while True:
            ib.sleep(0.02)
            if state["fatal"]:
                return state["fatal"]
            if state["lost"] or not ib.isConnected():
                emit({"e": "error", "msg": "IB connection lost; reconnecting"})
                return 1
            now = time.time()
            if now >= next_book and last_book:
                next_book = now + a.book_ms / 1000.0
                for sym, t in list(last_book.items()):
                    bids, asks = dom_sides(t)
                    emit({"e": "book", "ts": int(now * 1e9), "sym": sym,
                          "b": [[l.price, l.size] for l in bids if l.price > 0 and l.size > 0],
                          "a": [[l.price, l.size] for l in asks if l.price > 0 and l.size > 0]})
                last_book.clear()
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            ib.disconnect()
        except Exception:  # noqa: BLE001
            pass


def check(a) -> int:
    try:
        from ib_async import IB, StartupFetchNONE
    except ImportError:
        print("The IB client is missing: pip3 install -U ib_async")
        return 3
    ib = IB()
    errs = []
    ib.errorEvent += lambda rid, code, msg, *r: errs.append((code, msg)) if code not in INFO else None
    try:
        ib.connect(a.host, a.port, clientId=a.client_id, readonly=True, timeout=20, fetchFields=StartupFetchNONE)
    except Exception as e:  # noqa: BLE001
        print(f"Cannot reach IB Gateway/TWS on {a.host}:{a.port}: {e}")
        print("Start IB Gateway, log in, and enable the API (Configure > Settings > API: 'Enable ActiveX and Socket Clients', port 4001).")
        return 1
    ib.reqMarketDataType(1)
    cs = front_contracts(ib, a.product, 1)
    if not cs:
        print(f"IB found no {a.product} futures contract.")
        return 3
    c = cs[0]
    got = {"trades": 0, "quotes": 0, "depth": 0, "sides": set()}
    cls = SideClassifier()

    def on_ticks(tickers):
        now = time.time()
        for t in tickers:
            for tk in getattr(t, "tickByTicks", None) or []:
                if hasattr(tk, "bidPrice"):
                    got["quotes"] += 1
                    cls.quote("x", tk.bidPrice, tk.askPrice, now)
                elif hasattr(tk, "price"):
                    got["trades"] += 1
                    got["sides"].add(cls.side("x", tk.price, now))
            if getattr(t, "domTicks", None):
                got["depth"] += len(t.domTicks)

    ib.pendingTickersEvent += on_ticks
    ib.reqTickByTickData(c, "BidAsk", 0, False)
    ib.reqTickByTickData(c, "AllLast", 0, False)
    if not a.no_book:
        ib.reqMktDepth(c, numRows=10, isSmartDepth=False)
    print(f"Connected to IB. Listening to {c.localSymbol} for 15 s ...")
    ib.sleep(15)
    ib.disconnect()
    for code, msg in errs:
        print(f"  IB {code}: {msg}")
    print(f"  trades {got['trades']}, bid/offer changes {got['quotes']}, book updates {got['depth']}, sides seen {sorted(got['sides'])}")
    if any(code in NOT_SUBSCRIBED for code, _ in errs):
        print("Market data is not subscribed on this account: Client Portal > Settings > Market Data Subscriptions > CME Real-Time (NP, L2).")
        return 3
    if got["trades"] == 0:
        print("No trades in 15 s: the market is probably closed (CME Globex: Sunday 18:00 to Friday 17:00 New York, break 17:00-18:00).")
        return 0
    print("IB live data works." + ("" if got["depth"] or a.no_book else " No book updates: check the L2 (depth) subscription."))
    return 0


def parse_start(s: str):
    if not s:
        return None
    if s.isdigit():
        return int(s) / 1e9
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def main() -> int:
    ap = argparse.ArgumentParser(description="Interactive Brokers live feed for fabio-live (JSON lines on stdout).")
    ap.add_argument("--product", default="ES")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=4001, help="IB Gateway live 4001 (paper 4002); TWS live 7496 (paper 7497)")
    ap.add_argument("--client-id", type=int, default=31)
    ap.add_argument("--start", default="", help="replay trades since this UTC time (ns since 1970 or ISO 8601)")
    ap.add_argument("--max-replay-minutes", type=int, default=30)
    ap.add_argument("--max-replay-pages", type=int, default=40, help="1000 trades per page; IB limits request rates")
    ap.add_argument("--book-ms", type=int, default=100)
    ap.add_argument("--no-book", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    a.start = parse_start(a.start)
    return check(a) if a.check else run(a)


if __name__ == "__main__":
    sys.exit(main())
