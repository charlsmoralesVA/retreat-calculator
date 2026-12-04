#!/usr/bin/env python3
"""
Is the order flow Laya reads from Interactive Brokers accurate? Compare it, candle by candle, with the exchange's own
aggressor flags for the same session.

IB does not say who was the aggressor on a trade: ib_live.py infers it from the bid and offer at that instant, and
the quote and trade streams arrive separately. In a busy NQ market a few milliseconds of skew between them can flip
many trades, which would blur delta, the footprint and the battle of orders. A simulation cannot tell how big that
skew is on your connection; this comparison can.

  1. Run Laya on IB for one regular session (it records data/live/NQ.live.bars).
  2. Buy that one day of NQ trades from Databento (pay as you go; one NQ day costs a few dollars, the price is shown
     before you buy) and import it in the same time zone and candle size:
       python3 tools/databento_fetch.py --symbol NQ --start 2026-12-07 --end 2026-12-08 --buy
       ./backtest.sh import --databento data/databento/NQ --instrument NQ --out data/NQ.check.bars.gz
  3. python3 tools/compare_flow.py data/live/NQ.live.bars data/NQ.check.bars.gz [--day 2026-12-07] [--rth]

Prints, over the candles both files have: volume match, delta correlation, delta sign agreement, delta error vs the
average delta, footprint agreement (share of bid / ask volume at the same prices), big trades, and a verdict.
"""
import argparse
import gzip
import math
import sys


def read_bars(path):
    op = gzip.open if open(path, "rb").read(2) == b"\x1f\x8b" else open
    head, bars = {}, {}
    with op(path, "rt") as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("#instrument"):
                head = dict(kv.split("=", 1) for kv in line[1:].split(" ") if "=" in kv)
            if not line.startswith("B,"):
                continue
            main, _, fp = line.partition("|")
            x = main.split(",")
            b = {"time": x[1], "sym": x[2], "o": float(x[3]), "h": float(x[4]), "l": float(x[5]), "c": float(x[6]),
                 "vol": float(x[7]), "delta": float(x[8]), "bigb": int(float(x[9])), "bigs": int(float(x[10])), "fp": {}}
            if fp:
                first, _, cells = fp.partition("|")
                tick = float(head.get("tick", "0.25"))
                p0 = float(first)
                for i, cell in enumerate(cells.split(",")):
                    if ":" in cell:
                        bid, ask = cell.split(":")
                        b["fp"][round(p0 + i * tick, 6)] = (float(bid or 0), float(ask or 0))
            bars[x[1]] = b
    return head, bars


def corr(a, b):
    n = len(a)
    if n < 3:
        return float("nan")
    ma, mb = sum(a) / n, sum(b) / n
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb) if sa and sb else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser(description="Compare IB-inferred order flow with exchange-flagged order flow, per candle.")
    ap.add_argument("ib", help="bar file recorded from IB (data/live/NQ.live.bars)")
    ap.add_argument("truth", help="bar file imported from exchange-flagged trades (Databento) for the same session")
    ap.add_argument("--day", default="", help="only candles of this date (YYYY-MM-DD)")
    ap.add_argument("--rth", action="store_true", help="only 09:30-16:00 candles")
    a = ap.parse_args()

    hi, ib = read_bars(a.ib)
    ht, tr = read_bars(a.truth)
    for k in ("tz", "minutes", "tick"):
        if hi.get(k) and ht.get(k) and hi[k] != ht[k]:
            print(f"The files differ in {k}: {hi[k]} vs {ht[k]}. Import the truth file with the same setting.")
            return 2
    keys = sorted(set(ib) & set(tr))
    if a.day:
        keys = [k for k in keys if k.startswith(a.day)]
    if a.rth:
        keys = [k for k in keys if "09:30" <= k[11:16] < "16:00"]
    keys = [k for k in keys if ib[k]["vol"] > 0 and tr[k]["vol"] > 0]
    if len(keys) < 10:
        print(f"Only {len(keys)} candles in both files: record and import the same session (same time zone, candle size).")
        return 2

    # the truth file may be back-adjusted across a roll: align prices on the candle closes
    shift = sorted(ib[k]["c"] - tr[k]["c"] for k in keys)[len(keys) // 2]

    vol_ratio = sum(ib[k]["vol"] for k in keys) / sum(tr[k]["vol"] for k in keys)
    di = [ib[k]["delta"] for k in keys]
    dt_ = [tr[k]["delta"] for k in keys]
    avg_abs = sum(abs(x) for x in dt_) / len(dt_)
    err = sorted(abs(x - y) for x, y in zip(di, dt_))
    clear = [(x, y) for x, y, k in zip(di, dt_, keys) if abs(y) >= 0.10 * tr[k]["vol"]]
    sign = sum(1 for x, y in clear if (x > 0) == (y > 0)) / len(clear) if clear else float("nan")
    rel_vol = []
    fp_match = []
    for k in keys:
        rel_vol.append(ib[k]["vol"] / tr[k]["vol"])
        same = tot = 0.0
        for p, (bt, at) in tr[k]["fp"].items():
            bi, ai = ib[k]["fp"].get(round(p + shift, 6), (0.0, 0.0))
            same += min(bi, bt) + min(ai, at)
            tot += bt + at
        if tot:
            fp_match.append(same / tot)
    c = corr(di, dt_)
    big_i = sum(ib[k]["bigb"] + ib[k]["bigs"] for k in keys)
    big_t = sum(tr[k]["bigb"] + tr[k]["bigs"] for k in keys)

    print(f"{len(keys)} candles compared ({keys[0]} .. {keys[-1]}, {hi.get('minutes', '?')}-minute, {hi.get('tz', '?')})")
    print(f"  volume IB / exchange             {vol_ratio * 100:6.1f} %   (per candle {min(rel_vol) * 100:.0f}-{max(rel_vol) * 100:.0f} %)")
    print(f"  delta correlation                {c:6.2f}")
    print(f"  delta sign agrees                {sign * 100:6.1f} %   (candles where |delta| >= 10 % of volume: {len(clear)})")
    print(f"  delta error, median              {err[len(err) // 2]:6.0f}     (average |delta| {avg_abs:.0f})")
    print(f"  footprint agreement              {sum(fp_match) / len(fp_match) * 100:6.1f} %   (bid/ask volume at the same prices)")
    print(f"  big trades                       IB {big_i}, exchange {big_t}")
    ok_vol = 0.97 <= vol_ratio <= 1.03
    if ok_vol and c >= 0.90 and sign >= 0.90:
        print("VERDICT: IB's order flow matches the exchange closely enough for Fabio's battle of orders.")
        return 0
    if ok_vol and c >= 0.75 and sign >= 0.80:
        print("VERDICT: usable with care. Strong deltas and absorption are reliable; weigh small imbalances lightly.")
        return 0
    print("VERDICT: not reliable enough for Fabio's battle of orders on this connection. Use a feed with the exchange's "
          "aggressor flag (Databento, or ATAS with a Rithmic / CQG feed) for live reads.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
