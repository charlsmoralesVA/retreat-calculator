#!/usr/bin/env python3
"""
A simulated NQ tape at the real market's scale, for tests and the dashboard's design. NOT market data.

ES-sized test data (20-tick candles) hides problems that only show on NQ: a 5-minute NQ candle spans 100-400 ticks with a
few contracts at each price, orders sweep several prices at once, and a session prints hundreds of thousands of trades.

The tape comes from a small order-book model: a thin queue at the best bid and offer, aggressor orders (most of 1-3 contracts,
a few of 60-250) that sweep the book and print once per price level with one time stamp, as on CME, a drifting order-flow
regime, and now and then an absorption: heavy selling (or buying) into a refilled level that holds, then the other side.

  as a history file (prior sessions, 5-minute bars with their footprint):
      python3 laya/tests/nq_sim.py --history out.bars.gz --sessions 12 --tz Etc/GMT+5 --until 2026-12-30T09:30
  as a live feed for fabio-live (the same JSON lines as laya/databento_live.py): replays the session so far, then real time
      fabio-live ... -- python3 laya/tests/nq_sim.py --feed --open-utc 2026-12-30T14:30:00 [--start <ns>]
  Environment: NQ_SIM_SECONDS (stop after n seconds of real time), NQ_SIM_SPEED (trades a second x n, load test),
               NQ_SIM_SEED, NQ_SIM_TRUTH (file: every trade sent, for the accuracy check)
"""
import argparse
import datetime as dt
import gzip
import json
import math
import os
import random
import sys
import time
from zoneinfo import ZoneInfo

TICK = 0.25
UTC = dt.timezone.utc
START_PRICE = 25400.0


class Market:
    """One continuous tape. Prices in ticks; best bid = p, best offer = p + 1."""

    def __init__(self, seed: int, price: float):
        self.r = random.Random(seed)
        self.p = int(round(price / TICK))
        self.qb, self.qa = self._q(), self._q()
        self.flow = 0.0                                   # -1 .. +1, slow order-flow regime
        self.absorb = None                                # (side being absorbed, level in ticks, contracts left, then-push)
        self.push = 0.0
        self.walls = {}                                   # resting size by price (ticks), for the book

    def _q(self):
        return 1 + int(self.r.expovariate(1 / 9.0))

    def size(self):
        x = self.r.random()
        if x < 0.56: return 1
        if x < 0.74: return 2
        if x < 0.90: return self.r.randint(3, 5)
        if x < 0.985: return self.r.randint(6, 20)
        if x < 0.9993: return self.r.randint(21, 58)
        return self.r.randint(60, 260)

    def step(self, seconds: float):
        """Moves the regime by `seconds` of market time."""
        k = seconds / 420.0
        self.flow += -self.flow * k + self.r.gauss(0, 0.62) * math.sqrt(2 * k)
        self.flow = max(-1.0, min(1.0, self.flow))
        self.push *= math.exp(-seconds / 150.0)
        if self.absorb is None and self.r.random() < seconds / 2700.0:
            side = "A" if self.flow < 0 else "B"
            self.absorb = [side, self.p + (-2 if side == "A" else 3), self.r.randint(1800, 3600)]

    def order(self):
        """One aggressor order: [(price in ticks, contracts)], side. Sweeps print once per price."""
        bias = 0.5 + 0.11 * self.flow + 0.10 * self.push
        if self.absorb:
            bias += -0.17 if self.absorb[0] == "A" else 0.17
        buy = self.r.random() < bias
        left, fills = self.size(), []
        if self.absorb and left < 40 and self.r.random() < 0.006:
            left = self.r.randint(60, 180) if (self.absorb[0] == "B") == buy else left
        while left > 0:
            if buy:
                px = self.p + 1
                if self.absorb and self.absorb[0] == "B" and px >= self.absorb[1]:
                    fills.append((px, left)); self._eat(left); left = 0          # the refilled level holds
                    break
                n = min(left, self.qa); left -= n; self.qa -= n; fills.append((px, n))
                if self.qa <= 0: self.p += 1; self.qa, self.qb = self._q(), self._q()
            else:
                px = self.p
                if self.absorb and self.absorb[0] == "A" and px <= self.absorb[1]:
                    fills.append((px, left)); self._eat(left); left = 0
                    break
                n = min(left, self.qb); left -= n; self.qb -= n; fills.append((px, n))
                if self.qb <= 0: self.p -= 1; self.qa, self.qb = self._q(), self._q()
        return fills, "B" if buy else "A"

    def _eat(self, n):
        self.absorb[2] -= n
        if self.absorb[2] <= 0:                                                  # the aggressors gave up: the other side takes over
            self.push = 1.0 if self.absorb[0] == "A" else -1.0
            self.flow = 0.5 * self.push
            self.absorb = None

    def book(self, depth=10):
        """Resting levels around the price, sizes that stay put for a while (so the heatmap shows real shelves)."""
        for side, rng in (("b", range(self.p, self.p - depth, -1)), ("a", range(self.p + 1, self.p + 1 + depth))):
            for t in rng:
                if t not in self.walls or self.r.random() < 0.002:               # now and then a level is quoted anew
                    w = self.r.random()
                    self.walls[t] = self.r.randint(55, 160) if w < 0.035 else self.r.randint(18, 50) if w < 0.14 else self.r.randint(2, 14)
                elif self.r.random() < 0.10:
                    self.walls[t] = min(180, max(1, round(self.walls[t] * self.r.uniform(0.82, 1.2)) + self.r.choice((-1, 0, 1))))
        if len(self.walls) > 4000:
            for t in sorted(self.walls, key=lambda x: -abs(x - self.p))[:1500]:
                del self.walls[t]
        lv = lambda t: [t * TICK, self.walls[t]]                                  # noqa: E731
        return [lv(self.p - i) for i in range(depth)], [lv(self.p + 1 + i) for i in range(depth)]


def rate(minutes_from_open: float, rth: bool) -> float:
    """Orders a second: busy at the open and into the close, thin overnight."""
    if not rth:
        return 1.6
    m = minutes_from_open
    return 9.0 + 26.0 * math.exp(-max(0.0, m) / 22.0) + 9.0 * math.exp(-max(0.0, 390.0 - m) / 25.0)


def d(x) -> str:
    s = f"{x:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def write_history(a) -> int:
    """Prior sessions (18:00-16:00 local time) as a 5-minute bar file with a real footprint."""
    until = dt.datetime.fromisoformat(a.until)
    mk = Market(a.seed + 1000, a.price)
    days, day = [], until.date()
    while len(days) < a.sessions + 1:
        if day.weekday() < 5:
            days.append(day)
        day -= dt.timedelta(days=1)
    lines, first = [], True
    for day in reversed(days):
        t = dt.datetime.combine(day - dt.timedelta(days=1), dt.time(18, 0))
        end = min(dt.datetime.combine(day, dt.time(17, 0)), until)
        op = dt.datetime.combine(day, dt.time(9, 30))
        while t < end:
            rth = op <= t < op + dt.timedelta(minutes=390)
            n = mk.r.gauss(1.0, 0.18) * rate((t - op).total_seconds() / 60.0, rth) * 60 * a.minutes
            lv, o, h, l, c, vol, delta, bb, bs = {}, None, None, None, None, 0, 0, 0, 0
            for i in range(max(3, int(n))):
                if i % 40 == 0:
                    mk.step(60.0 * a.minutes * 40 / max(3, n))
                fills, side = mk.order()
                tot = 0
                for px, sz in fills:
                    o = px if o is None else o
                    h = px if h is None else max(h, px); l = px if l is None else min(l, px); c = px
                    cell = lv.setdefault(px, [0, 0]); cell[1 if side == "B" else 0] += sz
                    vol += sz; delta += sz if side == "B" else -sz; tot += sz
                if tot >= 60:
                    bb += side == "B"; bs += side == "A"
            cells = ",".join(f"{lv[p][0]}:{lv[p][1]}" if p in lv else "" for p in range(l, h + 1))
            lines.append(f"B,{t:%Y-%m-%dT%H:%M:%S},NQH7,{d(o * TICK)},{d(h * TICK)},{d(l * TICK)},{d(c * TICK)},{vol},{delta},{bb},{bs}|{d(l * TICK)}|{cells}")
            t += dt.timedelta(minutes=a.minutes)
    with gzip.open(a.history, "wt") as f:
        f.write(f"#FABIO-BARS 1\n#instrument=NQ tick=0.25 minutes={a.minutes} tz={a.tz} source=nq-simulator synthetic=true\n")
        f.write("\n".join(lines) + "\n")
    print(json.dumps({"bars": len(lines), "last_price": mk.p * TICK}))
    return 0


def feed(a) -> int:
    out = sys.stdout
    truth = open(os.environ["NQ_SIM_TRUTH"], "w") if os.environ.get("NQ_SIM_TRUTH") else None
    speed = float(os.environ.get("NQ_SIM_SPEED", "1"))
    run_s = float(os.environ.get("NQ_SIM_SECONDS", "1e9"))
    emit = lambda o: out.write(json.dumps(o, separators=(",", ":")) + "\n")      # noqa: E731
    emit({"e": "info", "msg": "NQ simulator (test data, not a market)"})
    emit({"e": "contracts", "syms": ["NQH7"], "front": "NQH7"})
    op = dt.datetime.fromisoformat(a.open_utc).replace(tzinfo=UTC).timestamp()
    mk = Market(int(os.environ.get("NQ_SIM_SEED", a.seed)), a.price)
    t, now, sent = op, time.time(), 0
    skip_until = a.start / 1e9 if a.start else 0.0                                # fabio-live's replay start (history covers the rest)

    def trade(ts, live):
        nonlocal sent
        fills, side = mk.order()
        ns = int(ts * 1e9)
        if ts >= skip_until:
            for px, sz in fills:
                emit({"e": "trade", "ts": ns, "px": px * TICK, "sz": sz, "side": side, "sym": "NQH7"})
                sent += 1
                if truth:
                    truth.write(f"{ns},{px * TICK},{sz},{side},{int(live)}\n")

    last_step = t
    while t < now - 0.2:                                                          # the session so far, as a replay
        t += mk.r.expovariate(rate((t - op) / 60.0, True))
        if t - last_step > 2:
            mk.step(t - last_step); last_step = t
        if t < now - 0.2:
            trade(t, False)
    emit({"e": "info", "msg": f"replayed {sent} trades (NQ simulator, test data, not a market)"})
    emit({"e": "live"})
    out.flush()
    begin, next_book, last_step = time.time(), 0.0, time.time()
    next_t = begin
    while True:
        now = time.time()
        if now - begin > run_s:
            break
        if now - last_step > 1:
            mk.step(now - last_step); last_step = now
        lam = rate((now - op) / 60.0, True) * speed
        n = 0
        while next_t <= now:
            if mk.r.random() < 0.02:                                              # bursts: a handful of orders within milliseconds
                for _ in range(mk.r.randint(5, 25)):
                    trade(now, True)
            trade(now, True)
            next_t += mk.r.expovariate(lam); n += 1
        if now >= next_book:
            next_book = now + 0.1
            b, s = mk.book()
            emit({"e": "book", "ts": int(now * 1e9), "sym": "NQH7", "b": b, "a": s})
        out.flush()
        if truth and n:
            truth.flush()
        time.sleep(0.01)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--history"); ap.add_argument("--sessions", type=int, default=12)
    ap.add_argument("--until", default=""); ap.add_argument("--tz", default="America/New_York")
    ap.add_argument("--feed", action="store_true"); ap.add_argument("--open-utc", default="")
    ap.add_argument("--start", type=int, default=0); ap.add_argument("--price", type=float, default=START_PRICE)
    ap.add_argument("--seed", type=int, default=11); ap.add_argument("--minutes", type=int, default=5)
    a, _ = ap.parse_known_args()
    if a.history:
        if not a.until:
            a.until = dt.datetime.now(ZoneInfo(a.tz)).strftime("%Y-%m-%dT09:30")
        return write_history(a)
    return feed(a)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
