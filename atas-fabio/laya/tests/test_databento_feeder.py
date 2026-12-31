#!/usr/bin/env python3
"""
laya/databento_live.py with Databento's real record classes (databento_dbn) and a stand-in for the network session:
trades become JSON lines with the right aggressor side and contract, spreads are dropped, the MBP-10 book is sent,
the end of the replay switches the feed to live, and a refused key exits with code 3.
Skipped (not failed) when the databento client is not installed.  python3 laya/tests/test_databento_feeder.py
"""
import contextlib
import io
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
try:
    import databento as db
    import databento_dbn as dbn
except ImportError:
    print("SKIPPED: pip3 install databento to run this test")
    sys.exit(0)
import databento_live as feed  # noqa: E402

fails = 0


def ok(c, what):
    global fails
    print(("  ok   " if c else "  FAIL ") + what)
    fails += 0 if c else 1


NOW = time.time_ns()
P = lambda x: int(round(x * 1e9))  # noqa: E731


def records(auth_fail=False):
    if auth_fail:
        yield dbn.ErrorMsg(NOW, "Authentication failed.", code=dbn.ErrorCode.AUTH_FAILED)
        return
    yield dbn.SymbolMappingMsg(1, 101, NOW, dbn.SType.PARENT, "ES.FUT", dbn.SType.RAW_SYMBOL, "ESZ6", NOW, NOW)
    yield dbn.SymbolMappingMsg(1, 202, NOW, dbn.SType.PARENT, "ES.FUT", dbn.SType.RAW_SYMBOL, "ESZ6-ESH7", NOW, NOW)
    old = NOW - 600 * 10**9
    yield dbn.TradeMsg(1, 101, old, P(6000.25), 3, dbn.Action.TRADE, dbn.Side.BID, 0, old)
    yield dbn.TradeMsg(1, 202, old, P(52.25), 5, dbn.Action.TRADE, dbn.Side.ASK, 0, old)            # spread: dropped
    yield dbn.TradeMsg(1, 101, old + 1, P(6000.00), 7, dbn.Action.TRADE, dbn.Side.ASK, 0, old + 1)
    yield dbn.SystemMsg(NOW, "Finished trades replay", code=dbn.SystemCode.REPLAY_COMPLETED)
    lv = [dbn.BidAskPair(bid_px=P(5999.75 - 0.25 * i), ask_px=P(6000.0 + 0.25 * i), bid_sz=900 if i == 3 else 40, ask_sz=30)
          for i in range(10)]
    yield dbn.MBP10Msg(1, 101, NOW, P(6000.0), 1, dbn.Action.ADD, dbn.Side.BID, 0, NOW, levels=lv)
    yield dbn.TradeMsg(1, 101, NOW, P(6000.00), 120, dbn.Action.TRADE, dbn.Side.BID, 0, NOW)
    time.sleep(0.3)                                                          # let the book pump send


class FakeLive:
    auth_fail = False

    def __init__(self, key=None, **kw):
        self.subs = []

    def subscribe(self, **kw):
        self.subs.append(kw)

    def __iter__(self):
        FakeLive.last = self
        return records(FakeLive.auth_fail)


def run(auth_fail=False):
    FakeLive.auth_fail = auth_fail
    db.Live = FakeLive
    os.environ["DATABENTO_API_KEY"] = "db-test"
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = feed.run(type("A", (), {"product": "ES", "start": str(NOW - 700 * 10**9), "book_ms": 50, "no_book": False})())
    return code, [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]


def main():
    print("Databento feeder (real record classes, stand-in network)")
    code, ev = run()
    subs = FakeLive.last.subs
    ok(any(s["schema"] == "trades" and s["stype_in"] == "parent" and s["symbols"] == ["ES.FUT"] and s["start"] for s in subs),
       "subscribes to trades of every ES contract, replayed from --start")
    ok(any(s["schema"] == "mbp-10" and not s.get("start") for s in subs), "subscribes to the MBP-10 book (live only)")
    trades = [e for e in ev if e["e"] == "trade"]
    ok(len(trades) == 3 and all(t["sym"] == "ESZ6" for t in trades), "outright trades pass with their contract; the spread is dropped")
    ok([t["side"] for t in trades] == ["B", "A", "B"], "the aggressor side is kept (B = buyer lifted the offer, A = seller hit the bid)")
    ok(trades[0]["px"] == 6000.25 and trades[2]["sz"] == 120, "prices are converted from Databento's 1e-9 fixed point")
    kinds = [e["e"] for e in ev]
    ok("live" in kinds and kinds.index("live") > kinds.index("trade"), "the end of the replay switches the feed to live")
    books = [e for e in ev if e["e"] == "book"]
    ok(books and len(books[0]["b"]) == 10 and [5999.0, 900] in books[0]["b"], "the 10-level book is sent with its sizes")
    ok(code == 1, "when Databento ends the session the feeder exits 1 (fabio-live restarts it)")
    code, ev = run(auth_fail=True)
    ok(code == 3 and any(e["e"] == "error" for e in ev), "a refused key exits 3 with a plain message")
    from test_ib_feeder import leaves_with_its_engine
    quiet = ("import sys, time, databento as db\nclass Quiet:\n    def __init__(self, key): pass\n    def subscribe(self, **k): pass\n"
             "    def __iter__(self):\n        while True:\n            time.sleep(1); yield None\n"
             "db.Live = Quiet\nsys.path.insert(0, sys.argv.pop(1))\nimport databento_live\nsys.exit(databento_live.main())")
    ok(leaves_with_its_engine([sys.executable, "-c", quiet, str(HERE.parent)], dict(os.environ, DATABENTO_API_KEY="db-test")),
       "the engine is killed in a quiet market: its feed leaves too")
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
