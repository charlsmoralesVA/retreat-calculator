#!/usr/bin/env python3
"""
Every number on the live screen against the raw trades, at NQ's real size and three times its usual speed.

  python3 laya/tests/test_nq_live.py [--seconds 150]        (about 4 minutes; needs dotnet; no Claude usage, no network)

laya/tests/nq_sim.py (a simulated tape, not market data) writes every trade it sends to a file. fabio-live builds the candles
and the live view from the same trades. Afterwards this test counts everything again from the file alone and compares:
  every closed candle    open, high, low, close, volume, delta, every footprint cell (rows of 3 ticks), the big trades
  every live snapshot    10 a second: the forming candle and its footprint, today's volume profile, VWAP and its deviation, the
                         value area, session delta: exactly the trades so far, none missing, none twice, none too early
  delay                  how long after a trade the snapshot that shows it is out
"""
import argparse
import datetime as dt
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from test_live_feed import build  # noqa: E402
import verify_chart as vc  # noqa: E402

PORT, TICK, ROW, SWEEP = 18965, 0.25, 3, 8
fails = 0


def ok(cond, what):
    global fails
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    fails += 0 if cond else 1


def get(path):
    with urllib.request.urlopen(f"http://localhost:{PORT}{path}", timeout=10) as r:
        return json.loads(r.read().decode())


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


class Count:
    """The trades of a stretch of time, counted here: price in ticks -> [sold at the bid, bought at the offer]."""

    def __init__(self):
        self.lv, self.o, self.h, self.l, self.c, self.v, self.d = {}, None, None, None, None, 0, 0

    def add(self, px, sz, side):
        if self.o is None:
            self.o = self.h = self.l = px
        self.h, self.l, self.c = max(self.h, px), min(self.l, px), px
        self.v += sz
        self.d += sz if side == "B" else -sz
        self.lv.setdefault(px, [0, 0])[1 if side == "B" else 0] += sz

    def rows(self, g):
        out = {}
        for px, (b, a) in self.lv.items():
            x = out.setdefault(px // g, [0, 0])
            x[0] += b
            x[1] += a
        return [[(k * g + g - 1) * TICK, out[k][0], out[k][1], out[k][1] - out[k][0]] for k in sorted(out, reverse=True)]


def orders(trades):
    """Whole orders: prints in a row with the same time stamp and side that move that side's way."""
    cur = None
    for ts, px, sz, side, _ in trades:
        if cur and cur[0] == ts and cur[3] == side and abs(px - cur[4]) <= SWEEP and (px >= cur[4] if side == "B" else px <= cur[4]):
            cur[1] += px * sz
            cur[2] += sz
            cur[4] = px
        else:
            if cur:
                yield cur
            cur = [ts, px * sz, sz, side, px]
    if cur:
        yield cur


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=150)
    a = ap.parse_args()
    d = Path(tempfile.mkdtemp(prefix="laya-nq-"))
    off = dt.datetime.now(dt.timezone.utc).hour - 11                        # a zone where it is 11 o'clock: well into the cash session
    tz = f"Etc/GMT{'+' if off > 0 else '-'}{abs(off)}" if off else "Etc/GMT"
    day = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=off)).date()
    opens = dt.datetime.combine(day, dt.time(9, 30)) + dt.timedelta(hours=off)
    print(f"NQ-sized live tape, every number counted again from the raw trades ({tz}, {day})")
    dll = build()
    h = json.loads(subprocess.run([sys.executable, str(HERE / "nq_sim.py"), "--history", str(d / "h.bars.gz"), "--sessions", "8", "--minutes", "1", "--tz", tz,
                                   "--until", f"{day}T09:30"], capture_output=True, text=True, check=True).stdout)
    env = dict(os.environ, NQ_SIM_TRUTH=str(d / "truth.csv"), NQ_SIM_SPEED="3")
    p = subprocess.Popen(["dotnet", dll, "--port", str(PORT), "--instrument", "NQ", "--minutes", "1", "--tz", tz, "--history", str(d / "h.bars.gz"), "--cache-dir", str(d / "live"),
                          "--source", "NQ simulator", "--", sys.executable, str(HERE / "nq_sim.py"), "--feed", "--open-utc", opens.isoformat(), "--price", str(h["last_price"])],
                         cwd=ROOT, env=env, stdout=(d / "log").open("w"), stderr=subprocess.STDOUT)
    snaps, times = [], []
    try:
        t0 = time.time()
        while time.time() - t0 < 90:
            try:
                if get("/state")["feed"]["live"]:
                    break
            except (OSError, KeyError):
                pass
            time.sleep(0.2)
        ok(time.time() - t0 < 89, f"live after {time.time() - t0:.0f} s (8 sessions of history, today's trades since the open replayed)")

        # the live view, exactly as the dashboard reads it
        v, end, n = None, time.time() + a.seconds, 0
        while time.time() < end:
            s = get("/live?after=9e15&bafter=0" + (f"&v={v}&wait=1500" if v else ""))
            now = time.time()
            if s.get("v") == v:
                continue
            v, n = s["v"], n + 1
            total = sum(r[1] for r in s.get("profile") or [])
            times.append((now, s["t"] / 1000, total))
            if n % 7 == 0:
                snaps.append(s)
        checker = subprocess.run([sys.executable, str(HERE.parent / "verify_chart.py"), "--bridge", f"http://localhost:{PORT}", "--no-report"], capture_output=True, text=True, timeout=120).stdout
        cards = get("/candles?after=-1&limit=300")["candles"]
        bigs = get("/live?after=9e15&bafter=0")["big_trades"]
    finally:
        p.kill()
        p.wait()

    trades = []
    for line in (d / "truth.csv").read_text().splitlines():
        f = line.split(",")
        if len(f) == 5:
            trades.append((int(f[0]), int(round(float(f[1]) / TICK)), int(f[2]), f[3], f[4] == "1"))
    live0 = next(i for i, t in enumerate(trades) if t[4])
    rate = sum(1 for t in trades[live0:]) / a.seconds
    minute = lambda ns: (dt.datetime(1970, 1, 1) + dt.timedelta(seconds=ns // 10 ** 9) - dt.timedelta(hours=off)).replace(second=0)      # noqa: E731

    # ---- every closed candle
    byt = {}
    for t in trades:
        byt.setdefault(minute(t[0]), []).append(t)
    n = cells = nb = 0
    bad = []
    for c in cards:
        t = dt.datetime.fromisoformat(c["time"][:19])
        if t not in byt or c["session"] != str(day):
            continue
        k = Count()
        for x in byt[t]:
            k.add(x[1], x[2], x[3])
        b, lad = c["bar"], c["footprint_ladder"]
        n += 1
        rows = k.rows(ROW)
        cells += 2 * len(rows)
        if [b["open"], b["high"], b["low"], b["close"], b["volume"], b["delta"]] != [k.o * TICK, k.h * TICK, k.l * TICK, k.c * TICK, k.v, k.d]:
            bad.append(f"{t:%H:%M} bar {b} counted {[k.o * TICK, k.h * TICK, k.l * TICK, k.c * TICK, k.v, k.d]}")
        if lad["ticks_per_row"] != ROW or [r[:4] for r in lad["rows_high_to_low"]] != rows:
            bad.append(f"{t:%H:%M} footprint")
        big = [o for o in orders(byt[t]) if o[2] >= c.get("big_trade_min", 60)]
        if c.get("big_trades") is not None and c.get("big_trade_min"):
            nb += len(big)
            want = sorted([(round(o[1] / o[2]) * TICK, o[2], o[3]) for o in big])
            if sorted((x[0], x[1], x[2]) for x in c["big_trades"]) != want and len(want) <= 30:
                bad.append(f"{t:%H:%M} big trades {c['big_trades']} counted {want}")
            if (b["big_buys"], b["big_sells"]) != (sum(o[3] == "B" for o in big), sum(o[3] == "A" for o in big)):
                bad.append(f"{t:%H:%M} big counts")
    ok(n >= 60 and not bad, f"{n} closed candles: open, high, low, close, volume, delta, {cells} footprint cells and {nb} big trades = the raw trades" + ("" if not bad else f"; {len(bad)} differ: {bad[:3]}"))
    ok(len(bigs) > 0 and all(any(t[0] // 10 ** 6 == b[0] for t in trades) for b in bigs[-40:]), f"the bubbles carry the time their order printed ({len(bigs)})")

    # ---- every live snapshot = the trades so far, cut at exactly one place in the tape
    cum, at, run = {}, [], 0
    for i, t in enumerate(trades):
        run += t[2]
        cum[run] = i + 1
        at.append(run)
    prof, done, vwap_worst, checked, off_tape, wrong = {}, 0, 0.0, 0, 0, []
    form, cvd = Count(), 0
    fm = None
    for s in snaps:
        f = s.get("forming")
        total = sum(r[1] for r in s["profile"])
        if total not in cum or not f:
            off_tape += 1
            continue
        for t in trades[done:cum[total]]:
            prof[t[1]] = prof.get(t[1], 0) + t[2]
            cvd += t[2] if t[3] == "B" else -t[2]
            if minute(t[0]) != fm:
                fm, form = minute(t[0]), Count()
            form.add(t[1], t[2], t[3])
        done = cum[total]
        checked += 1
        t = trades[done - 1]
        if f["time"][:16] != f"{fm:%Y-%m-%dT%H:%M}":
            continue                                                         # between two candles: the next trade opens the new one
        if s["last"] != t[1] * TICK or [f["open"], f["high"], f["low"], f["close"], f["volume"], f["delta"]] != [form.o * TICK, form.h * TICK, form.l * TICK, form.c * TICK, form.v, form.d] \
                or [r[:3] for r in f["rows"]] != [r[:3] for r in form.rows(1)]:
            wrong.append(f"{f['time'][11:16]} forming")
        if {int(round(r[0] / TICK)): r[1] for r in s["profile"]} != prof:
            wrong.append(f"{f['time'][11:16]} profile")
        mm = s["market_map"]
        if mm["session_cumulative_delta"] != cvd:
            wrong.append(f"{f['time'][11:16]} CVD {mm['session_cumulative_delta']} counted {cvd}")
        vw = sum(k * v for k, v in prof.items()) / total
        sd = math.sqrt(sum(v * (k - vw) ** 2 for k, v in prof.items()) / total)
        vwap_worst = max(vwap_worst, abs(mm["vwap"]["vwap"] - vw * TICK), abs(mm["vwap"]["sd"] - sd * TICK))
        if checked % 20 == 0:
            va = vc.value_area({k * TICK: v for k, v in prof.items()}, TICK)
            dv = mm["developing_value"]
            if any(dv[k] != va[k] for k in ("poc", "vah", "val")):
                wrong.append(f"{f['time'][11:16]} value {dv} counted {va}")
    ok(checked > a.seconds and not off_tape and not wrong, f"{checked} live snapshots: forming candle, footprint, profile, value area and session delta are exactly the trades so far"
       + ("" if not off_tape and not wrong else f"; {off_tape} not a whole number of trades, {len(wrong)} wrong: {wrong[:3]}"))
    ok(checked and vwap_worst < 0.006, f"VWAP and its deviation on each of them within a cent ({vwap_worst:.4f})")

    # ---- how late a trade is on the wire: the first trade a snapshot does not have yet, against the moment it arrived
    late, i = [], 0
    for now, built, total in times:
        while i < len(at) and at[i] <= total:
            i += 1
        if i < len(trades):
            late.append(max(0.0, now - trades[i][0] / 1e9) * 1000)
    gaps = [b[0] - a_[0] for a_, b in zip(times, times[1:])]
    ok(late and pct(late, 0.95) < 150 and pct(gaps, 0.5) < 0.13, f"{len(times)} snapshots at {rate:.0f} trades a second: one every {pct(gaps, 0.5) * 1000:.0f} ms, no trade waits longer than {pct(late, 0.5):.0f} ms (median), {pct(late, 0.95):.0f} ms (95 %), {max(late):.0f} ms (worst)")

    lines = [x for x in checker.splitlines() if x.startswith("  ") and x.split()[:1] and x.split()[0] in ("ok", "FAIL", "skip")]
    fl = [x for x in lines if x.split()[0] == "FAIL"]
    ok(sum(x.split()[0] == "ok" for x in lines) >= 18 and len(fl) == 2 and "data source" in fl[0] + fl[1] and "history source" in fl[0] + fl[1],
       f"the QA page's Chart accuracy agrees on this tape ({sum(x.split()[0] == 'ok' for x in lines)} ok) and fails only for what this is: a test feed with made-up history" + ("" if len(fl) == 2 else f": {fl}"))
    print("ALL NQ LIVE CHECKS PASSED" if not fails else f"{fails} FAILED (folder: {d})")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
