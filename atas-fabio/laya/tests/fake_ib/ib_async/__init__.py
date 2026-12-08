"""
A stand-in for the ib_async package in tests: the calls laya/ib_live.py makes, answered by a small simulated ES market
in real time. Not IB and not market data.
  FAKE_IB_TRUTH=file      writes each trade's real aggressor side (to measure the classifier)
  FAKE_IB_RUN_SECONDS=n   the "connection" drops after n seconds (default: 4 s after the next minute boundary)
  FAKE_IB_DOWN=1          Gateway not running          FAKE_IB_NOT_SUBSCRIBED=1   error 354
  FAKE_IB_NO_L2=1         depth refused (10092)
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


CONTRACTS = [NS(localSymbol="ESZ6", lastTradeDateOrContractMonth="20261218", tradingClass="ES", conId=1),
             NS(localSymbol="ESH7", lastTradeDateOrContractMonth="20270319", tradingClass="ES", conId=2)]


class IB:
    def __init__(self):
        self.errorEvent = Event()
        self.pendingTickersEvent = Event()
        self.tickers = {}
        self.depth = set()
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
        extra = [NS(localSymbol="ESU6", lastTradeDateOrContractMonth="20260918", tradingClass="ES", conId=0)] if getattr(fut, "includeExpired", False) else []
        return [NS(contract=c) for c in extra + CONTRACTS]

    def reqHistoricalData(self, c, end, duration, bar, what, useRTH=False, formatDate=1, timeout=60, **kw):
        """1-minute bars for the 23 hours before `end`; each contract trades 25 points above the one before it."""
        self.hist_requests = getattr(self, "hist_requests", 0) + 1
        base = {"ESU6": 5900.0, "ESZ6": 5925.0, "ESH7": 5950.0}.get(c.localSymbol, 5900.0)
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

    def reqTickByTickData(self, c, kind, n=0, ignore=False):
        if os.environ.get("FAKE_IB_NOT_SUBSCRIBED"):
            self.errorEvent.emit(7, 354, "Requested market data is not subscribed.", c)
        return self._ticker(c)

    def reqMktDepth(self, c, numRows=5, isSmartDepth=False):
        if os.environ.get("FAKE_IB_NO_L2"):
            self.errorEvent.emit(8, 10092, "Deep market data is not supported for this combination of security type/exchange", c)
            return self._ticker(c)
        self.depth.add(c.localSymbol)
        return self._ticker(c)

    def reqHistoricalTicks(self, c, start, end, n, what, useRth=False, **kw):
        h = [t for t in self.hist[c.localSymbol] if t.time <= end]
        return h[-n:]

    # ------------------------------------------------------------------ the simulated market
    def _step(self, now):
        t = self._ticker(CONTRACTS[0])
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
            if self.truth:
                self.truth.write(json.dumps([trade.time.timestamp(), px, size, "B" if buyer else "A"]) + "\n")
                self.truth.flush()
        if not batch and self.rnd.random() < 0.02:
            batch.append(TickByTickBidAsk(time=dt.datetime.fromtimestamp(int(now), UTC), bidPrice=self.bid, askPrice=self.ask,
                                          bidSize=50, askSize=50, tickAttribBidAsk=None))
        t.tickByTicks = batch
        t.domTicks = []
        if "ESZ6" in self.depth:
            if not (self.bid - 2.25 <= self.wall <= self.bid - 0.25):
                self.wall = self.bid - 1.0
            t.dom.bids = [DOMLevel(price=self.bid - 0.25 * i, size=900 if abs(self.bid - 0.25 * i - self.wall) < 1e-9 else 30 + i, marketMaker="") for i in range(10)]
            t.dom.asks = [DOMLevel(price=self.ask + 0.25 * i, size=30 + i, marketMaker="") for i in range(10)]
            t.domTicks = [1]
        if batch or t.domTicks:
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
