"""
A stand-in for the ib_async package in tests: the calls laya/ib_live.py makes, answered by a small simulated ES market
in real time. Not IB and not market data.

It keeps IB's documented limits for tick-by-tick data, so the tests catch a feed that breaks them:
  * no more than 1 tick-by-tick request for the same instrument within 15 seconds (refused: error 10189)
  * at most 5 tick-by-tick streams at once (refused: error 10190)
  * a stream delivers only what was asked for: trades with "AllLast", the bid/offer with "BidAsk", the book with depth
  * asking again for a stream that is still registered does nothing (as ib_async 3), so a retry must cancel first
The contracts are real quarterly ES contracts around today (third-Friday expiries), outside their roll window.

  FAKE_IB_TRUTH=file          writes each trade's real aggressor side (to measure the classifier)
  FAKE_IB_LOG=file            writes every tick-by-tick request, cancel and refusal (to check the feed keeps the limits)
  FAKE_IB_RUN_SECONDS=n       the "connection" drops after n seconds (default: 4 s after the next minute boundary)
  FAKE_IB_DOWN=1              Gateway not running          FAKE_IB_NOT_SUBSCRIBED=1   error 354
  FAKE_IB_NO_L2=1             depth refused (10092)
  FAKE_IB_REFUSE=BidAsk       the first request of that kind on each contract is refused (10190), as when another
                              program holds the tick-by-tick lines
  FAKE_IB_OLD_API=1           no streamErrorEvent (ib_async before 3): errors name the contract only
Trades pause from 1 s before to 1.5 s after each minute boundary, so the candle has to close on the clock.
"""
import datetime as dt
import json
import os
import random
import time
from types import SimpleNamespace as NS

__fake__ = True          # laya/ib_live.py tells fabio-live this is test data, not a market
StartupFetchNONE = 0
UTC = dt.timezone.utc
RULE_SECONDS = 15.0      # IB: one tick-by-tick request per instrument per 15 s
MAX_TBT = 5              # IB: tick-by-tick streams at once (5 % of the 100 base market data lines)


class Event(list):
    def __iadd__(self, fn):
        self.append(fn)
        return self

    def emit(self, *a):
        for fn in list(self):
            fn(*a)


class Future:
    def __init__(self, symbol="", exchange="", currency="", **kw):
        self.symbol, self.exchange, self.currency = symbol, exchange, currency


class TickByTickAllLast(NS):
    pass


class TickByTickBidAsk(NS):
    pass


class DOMLevel(NS):
    pass


def _third_friday(y: int, m: int) -> dt.date:
    d = dt.date(y, m, 15)
    return d + dt.timedelta(days=(4 - d.weekday()) % 7)


def _contracts(today: dt.date):
    """The quarterly ES contracts: the last expired one, and the next two outside their 8-day roll window."""
    q = sorted((_third_friday(y, m), f"ES{code}{y % 10}")
               for y in range(today.year - 1, today.year + 3) for m, code in ((3, "H"), (6, "M"), (9, "U"), (12, "Z")))
    live = [x for x in q if x[0] - dt.timedelta(days=8) > today]
    old = [x for x in q if x[0] < today][-1]
    mk = lambda e, s, i: NS(localSymbol=s, lastTradeDateOrContractMonth=f"{e:%Y%m%d}", tradingClass="ES", conId=i)  # noqa: E731
    return [mk(*live[0], 1), mk(*live[1], 2)], mk(*old, 0)


CONTRACTS, EXPIRED = _contracts(dt.date.today())


class IB:
    def __init__(self):
        self.errorEvent = Event()
        if not os.environ.get("FAKE_IB_OLD_API"):
            self.streamErrorEvent = Event()
        self.pendingTickersEvent = Event()
        self.tickers = {}
        self.depth = set()
        self.registered = set()      # (symbol, kind) asked for and not cancelled (ib_async keeps a refused one registered)
        self.streaming = set()       # (symbol, kind) IB accepted
        self.last_req = {}           # symbol -> time of its last tick-by-tick request (accepted or not)
        self.refuse_once = set(k for k in os.environ.get("FAKE_IB_REFUSE", "").split(",") if k)
        self.refused_once = set()
        self.req_id = 100
        self.log = open(os.environ["FAKE_IB_LOG"], "a") if os.environ.get("FAKE_IB_LOG") else None
        self.rnd = random.Random(5)
        self.bid, self.ask = 5999.75, 6000.0
        self.connected = False
        self.started = time.time()
        b = (int(self.started // 60) + 1) * 60
        if b - self.started < 15:
            b += 60
        self.until = self.started + float(os.environ.get("FAKE_IB_RUN_SECONDS", b + 4 - self.started))
        self.truth = open(os.environ["FAKE_IB_TRUTH"], "a") if os.environ.get("FAKE_IB_TRUTH") else None
        self.next_trade = 0.0
        self.wall = self.bid - 1.0
        # history for replays: a trade every 0.3 s over the last 3 hours, per contract
        self.hist = {}
        for c in CONTRACTS:
            r, t, px, h = random.Random(c.conId), self.started - 3 * 3600, 5990.0 + (52.0 if c.conId == 2 else 0), []
            while t < self.started:
                px += r.choice((-0.25, 0, 0.25))
                h.append(NS(time=dt.datetime.fromtimestamp(int(t), UTC), price=px, size=r.randint(1, 6) if c.conId == 1 else 1))
                t += 0.3 if c.conId == 1 else 9.0
            self.hist[c.localSymbol] = h

    def _log(self, **kw):
        if self.log:
            self.log.write(json.dumps(dict(t=time.time(), **kw)) + "\n")
            self.log.flush()

    def connect(self, host="127.0.0.1", port=7497, clientId=1, readonly=False, timeout=4, fetchFields=0, **kw):
        if os.environ.get("FAKE_IB_DOWN"):
            raise ConnectionRefusedError("Connect call failed")
        self.connected = True
        return self

    def isConnected(self):
        return self.connected and time.time() < self.until

    def disconnect(self):
        self.connected = False

    def reqMarketDataType(self, n):
        pass

    def reqContractDetails(self, fut):
        extra = [EXPIRED] if getattr(fut, "includeExpired", False) else []
        return [NS(contract=c) for c in extra + CONTRACTS]

    def reqHistoricalData(self, c, end, duration, bar, what, useRTH=False, formatDate=1, timeout=60, **kw):
        """1-minute bars for the 23 hours before `end`; each contract trades 25 points above the one before it."""
        self.hist_requests = getattr(self, "hist_requests", 0) + 1
        order = [EXPIRED.localSymbol] + [x.localSymbol for x in CONTRACTS]
        base = 5900.0 + 25.0 * (order.index(c.localSymbol) if c.localSymbol in order else 0)
        r = random.Random(hash((c.localSymbol, end.date().isoformat())) & 0xffffffff)
        t = end - dt.timedelta(hours=23)
        px, out = base + r.randint(-80, 80) * 0.25, []
        while t < end and t < dt.datetime.now(UTC):
            o = px
            px += r.choice((-0.5, -0.25, 0, 0.25, 0.5))
            hi, lo = max(o, px) + 0.25 * r.randint(0, 2), min(o, px) - 0.25 * r.randint(0, 2)
            out.append(NS(date=t, open=o, high=hi, low=lo, close=px, volume=r.randint(50, 900)))
            t += dt.timedelta(minutes=1)
        return out

    def _ticker(self, c):
        return self.tickers.setdefault(c.localSymbol, NS(contract=c, tickByTicks=[], domTicks=[], dom=NS(bids=[], asks=[])))

    def _refuse(self, c, kind, rid, code, msg):
        self._log(ev="refused", sym=c.localSymbol, kind=kind, code=code)
        self.errorEvent.emit(rid, code, msg, c)
        if hasattr(self, "streamErrorEvent"):
            self.streamErrorEvent.emit(NS(reqId=rid, contract=c, tickType=kind), code, msg, False)

    def reqTickByTickData(self, c, kind, n=0, ignore=False):
        key = (c.localSymbol, kind)
        if key in self.registered:
            self._log(ev="dedup", sym=c.localSymbol, kind=kind)       # ib_async: the existing Ticker, no new request
            return self._ticker(c)
        now = time.time()
        self.req_id += 1
        self.registered.add(key)
        last = self.last_req.get(c.localSymbol)
        self.last_req[c.localSymbol] = now
        self._log(ev="request", sym=c.localSymbol, kind=kind)
        if os.environ.get("FAKE_IB_NOT_SUBSCRIBED"):
            self.registered.discard(key)
            self.errorEvent.emit(self.req_id, 354, "Requested market data is not subscribed.", c)
        elif last is not None and now - last < RULE_SECONDS:
            self._refuse(c, kind, self.req_id, 10189, "Failed to request tick-by-tick data.: only one tick-by-tick request "
                         "per instrument every 15 seconds (stand-in for IB's rule)")
        elif len(self.streaming) >= MAX_TBT:
            self._refuse(c, kind, self.req_id, 10190, "Max number of tick-by-tick requests has been reached.")
        elif kind in self.refuse_once and key not in self.refused_once:
            self.refused_once.add(key)
            self._refuse(c, kind, self.req_id, 10190, "Max number of tick-by-tick requests has been reached.")
        else:
            self.streaming.add(key)
        return self._ticker(c)

    def cancelTickByTickData(self, c, kind):
        key = (c.localSymbol, kind)
        self._log(ev="cancel", sym=c.localSymbol, kind=kind)
        found = key in self.registered
        self.registered.discard(key)
        self.streaming.discard(key)
        return found

    def reqMktDepth(self, c, numRows=5, isSmartDepth=False):
        if os.environ.get("FAKE_IB_NO_L2"):
            self.errorEvent.emit(8, 10092, "Deep market data is not supported for this combination of security type/exchange", c)
            return self._ticker(c)
        self.depth.add(c.localSymbol)
        return self._ticker(c)

    def cancelMktDepth(self, c, isSmartDepth=False):
        self.depth.discard(c.localSymbol)

    def reqHistoricalTicks(self, c, start, end, n, what, useRth=False, **kw):
        h = [t for t in self.hist[c.localSymbol] if t.time <= end]
        return h[-n:]

    # ------------------------------------------------------------------ the simulated market
    def _step(self, now):
        c = CONTRACTS[0]
        t = self._ticker(c)
        trades_on = (c.localSymbol, "AllLast") in self.streaming
        quotes_on = (c.localSymbol, "BidAsk") in self.streaming
        batch = []
        b = (now // 60 + 1) * 60
        quiet = (b - now) <= 1.0 or (now - (b - 60)) < 1.5
        if not quiet and now >= self.next_trade:
            self.next_trade = now + 0.05
            buyer = self.rnd.random() < 0.55
            px = self.ask if buyer else self.bid
            size = 110 if self.rnd.random() < 0.02 else self.rnd.randint(1, 6)
            takes_level = self.rnd.random() < 0.3
            trade = TickByTickAllLast(tickType=1, time=dt.datetime.fromtimestamp(int(now), UTC), price=px, size=size,
                                      tickAttribLast=None, exchange="CME", specialConditions="")
            if takes_level:            # the trade empties the level: the quote moves, and often arrives FIRST
                self.bid, self.ask = (self.bid + 0.25, self.ask + 0.25) if buyer else (self.bid - 0.25, self.ask - 0.25)
                q = TickByTickBidAsk(time=trade.time, bidPrice=self.bid, askPrice=self.ask, bidSize=40, askSize=40, tickAttribBidAsk=None)
                batch += [q, trade] if self.rnd.random() < 0.5 else [trade, q]
            else:
                batch.append(trade)
            if self.truth and trades_on:
                self.truth.write(json.dumps([trade.time.timestamp(), px, size, "B" if buyer else "A"]) + "\n")
                self.truth.flush()
        if not batch and self.rnd.random() < 0.02:
            batch.append(TickByTickBidAsk(time=dt.datetime.fromtimestamp(int(now), UTC), bidPrice=self.bid, askPrice=self.ask,
                                          bidSize=50, askSize=50, tickAttribBidAsk=None))
        # each stream delivers only what was asked for
        t.tickByTicks = [x for x in batch if (trades_on if isinstance(x, TickByTickAllLast) else quotes_on)]
        t.domTicks = []
        if c.localSymbol in self.depth:
            if not (self.bid - 2.25 <= self.wall <= self.bid - 0.25):
                self.wall = self.bid - 1.0
            t.dom.bids = [DOMLevel(price=self.bid - 0.25 * i, size=900 if abs(self.bid - 0.25 * i - self.wall) < 1e-9 else 30 + i, marketMaker="") for i in range(10)]
            t.dom.asks = [DOMLevel(price=self.ask + 0.25 * i, size=30 + i, marketMaker="") for i in range(10)]
            t.domTicks = [1]
        if t.tickByTicks or t.domTicks:
            self.pendingTickersEvent.emit([t])

    def sleep(self, secs=0.02):
        end = time.time() + secs
        while True:
            now = time.time()
            if self.connected:
                self._step(now)
            if now >= end:
                return True
            time.sleep(min(0.02, max(0.0, end - now)))
