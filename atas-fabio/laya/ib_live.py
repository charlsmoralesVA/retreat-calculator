#!/usr/bin/env python3
"""
Interactive Brokers live feed for fabio-live: every CME trade (tick-by-tick "AllLast"), the bid and offer at every
change (tick-by-tick "BidAsk"), and the order book (market depth, 10 levels each side), as JSON lines on stdout,
the same events as laya/databento_live.py. fabio-live builds the candles, footprint, delta, absorption, profile,
heatmap and book walls from them; Laya reads every closed candle.

Needs IB Gateway (or TWS) running and logged in on this Mac, with the API enabled, and the market data
subscriptions "CME Real-Time (NP, L2)" plus IB's required US bundle on the account (see IB_GUIDE.md).

  python3 laya/ib_live.py --check        connect, listen ~35 s, print the contracts and what arrives (trades, quotes, depth);
                                         only while Laya's feed is not running (it holds 4 of IB's 5 tick-by-tick streams)
  python3 laya/ib_live.py                the feed (normally started by fabio-live / start-laya.sh --ib)
  options: --product ES --host 127.0.0.1 --port 4001 (IB Gateway live; TWS live 7496) --client-id 31
           --start <UTC ns or ISO> (replay recent trades first) --max-replay-minutes 30 --book-ms 100 --no-book

IB's limits (https://www.interactivebrokers.com/docs/tws-api/doc/md/live-ticks): one tick-by-tick request per contract
every 15 seconds, and 5 tick-by-tick streams at once with the base 100 market data lines. So the trades (AllLast) are
asked for first, on both contracts, and the bid/offer (BidAsk) 16 s later: 4 streams. Until the bid/offer arrives (or if
IB refuses it), the book's best bid and offer classify the trades. A stream IB refuses, or one that stays silent while
the others on its contract deliver, is cancelled and asked for again later.

Who was the aggressor: IB does not label it, so every trade is compared with the bid and offer in force when it
printed: at or above the offer = a buyer lifted it (B), at or below the bid = a seller hit it (A). When the quote
moved in the same instant (the trade itself took the level), the quote just before is used. A trade inside a
wider spread is sent as N, and fabio-live applies the tick rule. Replayed trades (after a restart) carry no quote:
they use the tick rule.

Output: {"e":"trade","ts":<UTC ns>,"px":..,"sz":..,"side":"B|A|N","sym":"ESZ6"}  {"e":"book","ts":..,"sym":..,"b":[[px,sz]..],"a":[..]}
        {"e":"contracts","syms":["ESZ6","ESH7"],"front":"ESZ6","expiry":{"ESZ6":"20261218",..}}  (front: the roll rule of
        laya/ib_history.py, nearest contract until 8 days before its expiry; fabio-live follows the volume)
        {"e":"live"}  {"e":"info"|"error","msg":..}
Exit codes: 0 stopped, 1 connection lost (fabio-live restarts it), 3 not subscribed / refused (no quick retry);
            --check: 2 when IB refused a tick-by-tick request (the feed is probably running).
"""
import argparse
import datetime as dt
import json
import math
import sys
import threading
import time

from with_engine import leave_with_engine

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001  pragma: no cover
    NY = None

OUT_LOCK = threading.Lock()
EXCHANGE = {"ES": "CME", "MES": "CME", "NQ": "CME", "MNQ": "CME", "RTY": "CME", "M2K": "CME",
            "YM": "CBOT", "MYM": "CBOT", "ZB": "CBOT", "ZN": "CBOT",
            "CL": "NYMEX", "MCL": "NYMEX", "NG": "NYMEX", "GC": "COMEX", "MGC": "COMEX"}
NOT_SUBSCRIBED = {354, 10089, 10090, 10167, 10168, 10186, 10197}   # market data not subscribed / competing session
CONNECTION_LOST = {502, 504, 1100, 2110}
INFO = {2103, 2104, 2105, 2106, 2107, 2108, 2119, 2157, 2158, 1102, 1101}
TBT_REFUSED = {10189, 10190, 101}   # tick-by-tick refused: failed / too many tick-by-tick streams / too many tickers
DEPTH_REFUSED = {10092, 2152, 309, 317}
TBT_GAP = 16.0       # IB: "no more than 1 tick-by-tick request can be made for the same instrument within 15 seconds"
SILENT_S = 60.0      # nothing 60 s after its request while the contract's other stream delivers: asked again
MAX_TRIES = 6        # first request + 5 retries (16, 32, 64, 128, 256 s apart)
ROLL_DAYS = 8        # as laya/ib_history.py: the nearest contract is the front until 8 days before its expiry
LABEL = {"AllLast": "trades", "BidAsk": "bid/offer"}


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


def num(x):
    """A real, positive number from IB, else None (IB sends a missing price as -1; empty values can be None or NaN)."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


class Streams:
    """When to ask IB for each tick-by-tick stream, within IB's limits: one tick-by-tick request per contract every
    15 s, so the trades (AllLast) of every contract are asked for first and the bid/offer (BidAsk) 16 s later. A stream
    IB refused, or one silent SILENT_S after its request while the contract's other stream delivers, is cancelled and
    asked for again 16, 32, 64 .. 256 s after its previous request, at most MAX_TRIES requests in a row without data.
    Times are passed in (testable)."""

    KINDS = ("AllLast", "BidAsk")

    def __init__(self, syms, now: float):
        self.syms = list(syms)
        self.last_req = {}
        self.st = {(s, k): {"req": None, "got": 0, "tot": 0, "sib0": 0, "bad": False, "tries": 0, "next": now, "why": ""}
                   for k in self.KINDS for s in self.syms}

    def _sib(self, s, k):
        return self.st[(s, "BidAsk" if k == "AllLast" else "AllLast")]

    def due(self, now: float):
        """The streams to request now, as (symbol, kind, cancel_first)."""
        out = []
        for k in self.KINDS:
            for s in self.syms:
                st = self.st[(s, k)]
                if st["req"] is not None and not st["bad"]:
                    if st["got"] == 0 and now - st["req"] >= SILENT_S and self._sib(s, k)["tot"] - st["sib0"] >= 20:
                        self.refused(s, k, now, "silent")
                    else:
                        continue
                if st["tries"] >= MAX_TRIES or now < st["next"] or now - self.last_req.get(s, -1e18) < TBT_GAP:
                    continue
                out.append((s, k, st["req"] is not None))
                self.last_req[s] = now
                st.update(req=now, got=0, bad=False, tries=st["tries"] + 1, sib0=self._sib(s, k)["tot"])
        return out

    def refused(self, s, k, now: float, why=""):
        st = self.st.get((s, k))
        if st is None or st["req"] is None or st["bad"]:
            return
        # counted from its last request: a refusal (which comes at once) waits 16 s, a silent stream goes again now
        st.update(bad=True, why=str(why), next=st["req"] + min(256.0, TBT_GAP * 2 ** (st["tries"] - 1)))

    def refused_contract(self, s, now: float, why=""):
        """An error that names only the contract (ib_async before 3): every stream on it that has not delivered."""
        for k in self.KINDS:
            st = self.st.get((s, k))
            if st and st["req"] is not None and not st["bad"] and st["got"] == 0:
                self.refused(s, k, now, why)

    def delivered(self, s, k) -> bool:
        """Count a delivery; True on the stream's first one since it was (re)requested."""
        st = self.st.get((s, k))
        if st is None:
            return False
        st["got"] += 1
        st["tot"] += 1
        if st["got"] == 1:
            st["tries"] = 1                                   # it works: a later refusal starts the retries afresh
        return st["got"] == 1

    def live(self, s, k) -> bool:
        st = self.st.get((s, k))
        return bool(st and st["req"] is not None and not st["bad"] and st["got"] > 0)

    def given_up(self):
        return [(s, k) for (s, k), st in self.st.items() if st["bad"] and st["tries"] >= MAX_TRIES]

    def status(self) -> str:
        parts = []
        for s in self.syms:
            bits = []
            for k in self.KINDS:
                st = self.st[(s, k)]
                bits.append(LABEL[k] + (" ok" if self.live(s, k) else " refused, retrying" if st["bad"] and st["tries"] < MAX_TRIES
                                         else " refused" if st["bad"] else " waiting" if st["req"] is not None else " not asked yet"))
            parts.append(s + ": " + ", ".join(bits))
        return "; ".join(parts)


def expiry(c) -> dt.date:
    s = c.lastTradeDateOrContractMonth or ""
    return dt.date(int(s[:4]), int(s[4:6]), int(s[6:8]) if len(s) >= 8 else 15)


def trading_date(now: dt.datetime = None) -> dt.date:
    """CME trading date: after 18:00 New York it is the next day's session."""
    now = now or dt.datetime.now(dt.timezone.utc)
    ny = now.astimezone(NY) if NY else now
    return (ny + dt.timedelta(hours=6)).date()


def roll_front(contracts, day: dt.date):
    """The front month by the roll rule of laya/ib_history.py: the nearest contract until 8 days before its expiry."""
    for c in contracts:
        if day <= expiry(c) - dt.timedelta(days=ROLL_DAYS):
            return c
    return contracts[-1] if contracts else None


def stamp_ns(ib_time, recv: float, batch: int = 0) -> int:
    """IB stamps trades to the second; keep that second and add the sub-second part from the arrival time.
    The prints of one network batch share a stamp (an order sweeping several prices arrives together, and fabio-live
    adds such prints up into one order); different batches never do. When the arrival falls outside IB's second
    (more than a second late, or this clock behind IB's), the sub-second part is pinned to that edge of the second
    plus the batch number in microseconds, so separate batches stay separate orders."""
    s = int(ib_time.timestamp() if hasattr(ib_time, "timestamp") else float(ib_time))
    frac = recv - s
    if frac < 0:
        us = batch % 1000
    elif frac >= 0.999:
        us = 999_000 + batch % 1000
    else:
        us = int(frac * 1e6)
    return s * 1_000_000_000 + us * 1000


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
    streams = None
    by_sym = {}
    precise = hasattr(ib, "streamErrorEvent")          # ib_async 3: an error names the stream it is about

    def on_error(req_id, code, msg, contract=None, *rest):
        sym = getattr(contract, "localSymbol", "") if contract is not None else ""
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
        elif code in DEPTH_REFUSED:
            emit({"e": "error", "msg": f"IB depth: {msg} ({code}); trades and quotes continue without the book"})
        elif code in TBT_REFUSED:
            emit({"e": "info", "msg": f"IB refused a tick-by-tick stream{' for ' + sym if sym else ''} ({code}: {msg}); asking again shortly"})
            if not precise and streams is not None and sym in by_sym:
                streams.refused_contract(sym, time.time(), code)
        else:
            emit({"e": "info", "msg": f"IB {code}: {msg}"})

    def on_stream_error(stream, code, msg, ended=False):
        kind = getattr(stream, "tickType", "")
        sym = getattr(getattr(stream, "contract", None), "localSymbol", "")
        if streams is None or kind not in Streams.KINDS or sym not in by_sym:
            return
        if code in TBT_REFUSED or (ended and code not in NOT_SUBSCRIBED and code not in CONNECTION_LOST):
            streams.refused(sym, kind, time.time(), code)

    ib.errorEvent += on_error
    if precise:
        ib.streamErrorEvent += on_stream_error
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
    front = roll_front(contracts, trading_date())
    emit({"e": "contracts", "syms": [c.localSymbol for c in contracts], "front": front.localSymbol if front else "",
          "expiry": {c.localSymbol: c.lastTradeDateOrContractMonth for c in contracts}})
    emit({"e": "info", "msg": "IB connected: " + ", ".join(c.localSymbol for c in contracts)
          + " (tick-by-tick trades now, bid/offer in 16 s" + ("" if a.no_book else ", 10-level book") + ")"})

    by_sym.update({c.localSymbol: c for c in contracts})
    streams = Streams(list(by_sym), time.time())
    cls = SideClassifier()
    buffering = {"on": a.start is not None, "buf": []}
    last_book = {}

    batches = {"n": 0}

    def on_ticks(tickers):
        now = time.time()
        batches["n"] += 1                                     # one network batch: its prints share a stamp
        for t in tickers:
            c = t.contract
            sym = c.localSymbol if c is not None else ""
            dom = getattr(t, "domTicks", None)
            if dom and not streams.live(sym, "BidAsk"):
                bids, asks = dom_sides(t)                     # until the bid/offer stream delivers: the book's best
                if bids and asks:
                    cls.quote(sym, num(bids[0].price), num(asks[0].price), now)
            for tk in getattr(t, "tickByTicks", None) or []:
                if hasattr(tk, "bidPrice"):
                    if streams.delivered(sym, "BidAsk"):
                        emit({"e": "info", "msg": f"IB {sym}: bid/offer streaming"})
                    cls.quote(sym, num(tk.bidPrice), num(tk.askPrice), now)
                elif hasattr(tk, "price"):
                    if streams.delivered(sym, "AllLast"):
                        emit({"e": "info", "msg": f"IB {sym}: trades streaming"})
                    px, sz = num(tk.price), num(tk.size)
                    if px is None or sz is None or unreported(tk):
                        continue
                    ev = {"e": "trade", "ts": stamp_ns(tk.time, now, batches["n"]), "px": px, "sz": sz,
                          "side": cls.side(sym, px, now), "sym": sym}
                    if buffering["on"]:
                        buffering["buf"].append(ev)
                    else:
                        emit(ev)
            if not a.no_book and dom:
                last_book[sym] = t

    def ask_streams():
        for sym, kind, again in streams.due(time.time()):
            c = by_sym[sym]
            if again:
                try:
                    ib.cancelTickByTickData(c, kind)           # ib_async keeps a refused stream registered
                except Exception:  # noqa: BLE001
                    pass
                st = streams.st[(sym, kind)]
                emit({"e": "info", "msg": f"asking IB again for {sym} {LABEL[kind]} (request {st['tries']} of {MAX_TRIES}; last: {st['why'] or 'refused'})"})
            ib.reqTickByTickData(c, kind, 0, False)

    ib.pendingTickersEvent += on_ticks
    ask_streams()                                             # the trades of every contract (different instruments)
    if not a.no_book:
        for c in contracts:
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

    next_book, next_status, reported = 0.0, time.time() + 40.0, set()
    try:
        while True:
            ib.sleep(0.02)
            if state["fatal"]:
                return state["fatal"]
            if state["lost"] or not ib.isConnected():
                emit({"e": "error", "msg": "IB connection lost; reconnecting"})
                return 1
            ask_streams()
            now = time.time()
            for sym, kind in streams.given_up():
                if (sym, kind) not in reported:
                    reported.add((sym, kind))
                    emit({"e": "error", "msg": f"IB keeps refusing the {sym} {LABEL[kind]} stream after {MAX_TRIES} requests"
                          + (": trades are classified with the book's best bid/offer" if kind == "BidAsk" else
                             ": no trades from this contract. Close other programs using IB market data (TWS windows, other API apps)")})
            if now >= next_status:
                next_status = now + 600.0
                emit({"e": "info", "msg": "IB streams: " + streams.status()})
            if now >= next_book and last_book:
                next_book = now + a.book_ms / 1000.0
                for sym, t in list(last_book.items()):
                    bids, asks = dom_sides(t)
                    emit({"e": "book", "ts": int(now * 1e9), "sym": sym,
                          "b": [[l.price, l.size] for l in bids if num(l.price) and num(l.size)],
                          "a": [[l.price, l.size] for l in asks if num(l.price) and num(l.size)]})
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
    cs = front_contracts(ib, a.product, 2)
    if not cs:
        print(f"IB found no {a.product} futures contract.")
        return 3
    day = trading_date()
    c = roll_front(cs, day)
    print("IB offers " + ", ".join(f"{x.localSymbol} (expires {expiry(x):%Y-%m-%d})" for x in cs)
          + f"; the front month for {day:%Y-%m-%d} is {c.localSymbol} (rolls 8 days before expiry, on {expiry(c) - dt.timedelta(days=ROLL_DAYS + 1):%Y-%m-%d} after the close)")
    got = {"trades": 0, "quotes": 0, "depth": 0, "sides": [], "first_quote": None}
    cls = SideClassifier()
    streams = Streams([c.localSymbol], time.time())
    t0 = time.time()

    def on_ticks(tickers):
        now = time.time()
        for t in tickers:
            if getattr(t, "domTicks", None):
                got["depth"] += len(t.domTicks)
                if not streams.live(c.localSymbol, "BidAsk"):
                    bids, asks = dom_sides(t)
                    if bids and asks:
                        cls.quote("x", num(bids[0].price), num(asks[0].price), now)
            for tk in getattr(t, "tickByTicks", None) or []:
                if hasattr(tk, "bidPrice"):
                    got["quotes"] += 1
                    streams.delivered(c.localSymbol, "BidAsk")
                    got["first_quote"] = got["first_quote"] or now - t0
                    cls.quote("x", num(tk.bidPrice), num(tk.askPrice), now)
                elif hasattr(tk, "price") and num(tk.price) and num(tk.size):
                    got["trades"] += 1
                    streams.delivered(c.localSymbol, "AllLast")
                    got["sides"].append(cls.side("x", num(tk.price), now))

    ib.pendingTickersEvent += on_ticks
    if not a.no_book:
        ib.reqMktDepth(c, numRows=10, isSmartDepth=False)
    print(f"Listening to {c.localSymbol} for about 35 s (IB allows one tick-by-tick request per contract every 15 s, "
          "so the bid/offer is asked for 16 s after the trades) ...", flush=True)
    while time.time() - t0 < 40:
        for sym, kind, again in streams.due(time.time()):
            if again:
                try:
                    ib.cancelTickByTickData(c, kind)
                except Exception:  # noqa: BLE001
                    pass
            ib.reqTickByTickData(c, kind, 0, False)
        ib.sleep(0.05)
        if got["first_quote"] and time.time() - t0 >= got["first_quote"] + 15:
            break
    ib.disconnect()
    for code, msg in errs:
        print(f"  IB {code}: {msg}")
    known = sum(1 for x in got["sides"] if x in "AB")
    print(f"  trades {got['trades']} ({known} classified buyer/seller), bid/offer changes {got['quotes']}, book updates {got['depth']}, "
          f"sides seen {sorted(set(got['sides']))}")
    if any(code in NOT_SUBSCRIBED for code, _ in errs):
        print("Market data is not subscribed on this account: Client Portal > Settings > Market Data Subscriptions > CME Real-Time (NP, L2).")
        return 3
    if got["trades"] == 0:
        if any(code in TBT_REFUSED for code, _ in errs):
            print("IB refused the tick-by-tick request. If Laya's feed (fabio-live) is running, it already holds 4 of the 5 "
                  "tick-by-tick streams IB allows: this check is for when the feed is not running.")
            return 2
        print("No trades in 35 s: the market is probably closed (CME Globex: Sunday 18:00 to Friday 17:00 New York, break 17:00-18:00).")
        return 0
    print("IB live data works." + ("" if got["depth"] or a.no_book else " No book updates: check the L2 (depth) subscription.")
          + ("" if got["quotes"] else " No bid/offer changes yet."))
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
    if a.check:
        return check(a)
    leave_with_engine()
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
