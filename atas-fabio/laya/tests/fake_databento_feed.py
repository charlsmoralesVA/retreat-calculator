#!/usr/bin/env python3
"""
A stand-in for laya/databento_live.py in tests: the same JSON-lines events, made up on the spot.
  1. replay: 150 s of trades stamped in the past (two outright contracts and a spread), as fast as possible
  2. {"e":"live"}, then real-time trades every 40 ms and the book every 100 ms, until 4 s after the next minute boundary
     (at least 15 s away), with a big buyer, a resting bid wall, and one late trade stamped before the boundary
Writes its own arguments to FAKE_FEED_ARGS (a file) when set. Not market data.
"""
import json
import os
import random
import sys
import time

rnd = random.Random(7)
if os.environ.get("FAKE_FEED_ARGS"):
    with open(os.environ["FAKE_FEED_ARGS"], "a") as f:
        f.write(json.dumps(sys.argv[1:]) + "\n")


def out(o):
    sys.stdout.write(json.dumps(o) + "\n")
    sys.stdout.flush()


def ns(t):
    return int(t * 1e9)


price = 6000.00
now = time.time()
t = now - 150
out({"e": "info", "msg": "fake feed (test data, not a market)"})
while t < now - 0.5:
    price += rnd.choice((-0.25, 0, 0.25))
    out({"e": "trade", "ts": ns(t), "px": price, "sz": rnd.randint(1, 8), "side": rnd.choice("AB"), "sym": "ESZ6"})
    if rnd.random() < 0.1:
        out({"e": "trade", "ts": ns(t), "px": price + 52.25, "sz": 1, "side": "B", "sym": "ESH7"})
        out({"e": "trade", "ts": ns(t), "px": 52.25, "sz": 5, "side": "B", "sym": "ESZ6-ESH7"})
    t += 0.2
out({"e": "live"})

start = time.time()
boundary = (int(start // 60) + 1) * 60
if boundary - start < 15:
    boundary += 60
end = boundary + 4
late_sent = False
next_book = 0.0
wall = price - 2.0
while time.time() < end:
    tn = time.time()
    if boundary - 1.0 <= tn < boundary + 1.5:
        time.sleep(0.02)        # no trades around the boundary: the candle must close on the clock, not on the next trade
        continue
    price += rnd.choice((-0.25, 0, 0, 0.25))
    big = rnd.random() < 0.02
    out({"e": "trade", "ts": ns(tn), "px": price, "sz": 120 if big else rnd.randint(1, 8),
         "side": "B" if big else rnd.choice("AAB"), "sym": "ESZ6"})
    if not late_sent and tn > boundary + 1.5:
        late_sent = True        # a trade that belongs to the closed candle arriving late: must go into the next one
        out({"e": "trade", "ts": ns(boundary - 0.2), "px": price, "sz": 2, "side": "A", "sym": "ESZ6"})
    if tn >= next_book:
        next_book = tn + 0.1
        if not (price - 2.5 - 1e-9 <= wall <= price - 0.25 + 1e-9):
            wall = price - 1.0          # the wall stays in every book sent (it moves before the book is built)
        bids = [[round(price - 0.25 * i, 2), 900 if abs(price - 0.25 * i - wall) < 0.01 else rnd.randint(20, 80)] for i in range(1, 11)]
        asks = [[round(price + 0.25 * i, 2), rnd.randint(20, 80)] for i in range(1, 11)]
        out({"e": "book", "ts": ns(tn), "sym": "ESZ6", "b": bids, "a": asks})
    time.sleep(0.04)
